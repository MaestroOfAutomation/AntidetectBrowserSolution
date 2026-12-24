import json
import random
import secrets
import string
from collections.abc import Callable

from pydantic import ConfigDict, JsonValue, TypeAdapter, ValidationError

from antidetect.ai.constants import VALUES_PROMPT
from antidetect.ai.model import ModelClient, ModelError
from antidetect.ai.structures import ModelReply, TalkEntry, TalkKind, ValueSource
from antidetect.ai.value_book import ValueBook
from antidetect.structures import replace_half_emoji

# Models write an age and a postcode without quotes: {"age": 25}.
SETS_ADAPTER: TypeAdapter[list[dict[str, str]]] = TypeAdapter(
    list[dict[str, str]],
    config=ConfigDict(coerce_numbers_to_str=True),
)


class PasswordMaker:
    """
    Maker of random passwords on this computer, a model never gets one.
    """

    @staticmethod
    def make(source: ValueSource) -> str:
        """
        Make a password with small and big letters, digits and the symbols of the person.
        """
        groups: list[str] = [string.ascii_lowercase, string.ascii_uppercase, string.digits]
        if source.symbols:
            groups.append(source.symbols)
        shortest, longest = sorted((source.length, source.max_length))
        length: int = secrets.choice(range(shortest, longest + 1))
        letters: list[str] = [secrets.choice(group) for group in groups]
        while len(letters) < length:
            letters.append(secrets.choice(''.join(groups)))
        secrets.SystemRandom().shuffle(letters)
        # Excel takes a cell of a .csv that starts with '-' for a formula: '-4i2mA.#2IM6o#'.
        first: int = next(index for index, letter in enumerate(letters) if letter.isalpha())
        letters[0], letters[first] = letters[first], letters[0]

        return ''.join(letters)


class ValueMaker:
    """
    Maker of values by the wish of the person: 'a random address in London'.
    """

    def __init__(self, model: ModelClient):
        self.model: ModelClient = model
        self.max_tries: int = 3
        self.talk: list[TalkEntry] = []

    @staticmethod
    def _generate_question(
        wish_by_name: dict[str, str],
        book: ValueBook,
        used_texts: list[str],
    ) -> str:
        """
        Generate the wishes with random letters: a model alone makes the same values each time.
        """
        letters: str = ', '.join(random.sample(string.ascii_uppercase, 6))
        known: dict[str, str] = {
            name: text
            for name, text in book.text_by_name.items()
            if not book.is_secret(name)
        }

        return book.hide(
            f'FIELDS:\n{json.dumps(wish_by_name, ensure_ascii=False)}\n\n'
            f'KNOWN VALUES OF THE SAME PERSON:\n{json.dumps(known, ensure_ascii=False)}\n\n'
            f'USED ALREADY, never again:\n{json.dumps(used_texts[:60], ensure_ascii=False)}\n\n'
            f'For variety prefer names of streets and people that start with: {letters}',
        )

    @staticmethod
    def _parse_sets(text: str, names: set[str]) -> list[dict[str, str]]:
        """
        Parse {"sets": [{"address": "..."}, ...]} and leave out sets with a missing field.
        """
        start: int = text.find('{')
        raw_answer, _ = json.JSONDecoder(strict=False).raw_decode(text, max(start, 0))
        raw_sets: JsonValue = replace_half_emoji(raw_answer['sets'])

        return [
            {name: made[name].strip() for name in names}
            for made in SETS_ADAPTER.validate_python(raw_sets)
            if names <= made.keys() and all(made[name].strip() for name in names)
        ]

    async def make(
        self,
        wish_by_name: dict[str, str],
        book: ValueBook,
        list_used_texts: Callable[[], list[str]],
    ) -> dict[str, str]:
        """
        Make a text for each name, one that a run had before only if the wish allows no other.
        """
        repeated_sets: list[dict[str, str]] = []
        for _ in range(self.max_tries):
            question: str = self._generate_question(
                wish_by_name=wish_by_name,
                book=book,
                used_texts=list_used_texts(),
            )
            reply: ModelReply = await self.model.ask(prompt=VALUES_PROMPT, text=question)
            self.talk.append(
                TalkEntry(
                    kind=TalkKind.VALUES,
                    question=question,
                    answer=reply.text,
                    cost_usd=reply.cost_usd,
                ),
            )
            try:
                sets: list[dict[str, str]] = self._parse_sets(
                    text=reply.text,
                    names=set(wish_by_name),
                )

            except (KeyError, TypeError, ValueError, ValidationError):
                continue

            # Runs of one start ask at once and get the same '1 Old Road'.
            used_texts: list[str] = list_used_texts()
            fresh_sets: list[dict[str, str]] = [
                made
                for made in sets
                if not set(used_texts) & set(made.values())
            ]
            if fresh_sets:
                return random.choice(fresh_sets)

            repeated_sets.extend(sets)

        # 'London or Leeds' has two values for any number of runs.
        if repeated_sets:
            random.shuffle(repeated_sets)
            return min(
                repeated_sets,
                key=lambda made: sum(used_texts.count(text) for text in made.values()),
            )

        raise ModelError(f'{self.model.model} made no values for {", ".join(wish_by_name)}')
