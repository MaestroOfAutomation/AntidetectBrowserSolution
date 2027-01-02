import re
from collections.abc import Iterable

from antidetect.ai.constants import (
    CARD_NAME_PATTERN,
    SECRET_FIELD_PATTERN,
    SECRET_VALUE_PATTERN,
    VALUE_END_PATTERN,
    VALUE_JOINT_PATTERN,
    WRITE_DOWN_PATTERN,
    WRITTEN_DOWN_PATTERN,
)
from antidetect.ai.structures import AiTask, ValueKind, ValueSource
from antidetect.secret_text import list_coded_forms

PLACEHOLDER_PATTERN: re.Pattern = re.compile(r'\{([^{}\s][^{}]*)\}')


class ValueBook:
    """
    Values of a run: a model gets the names of the secret ones, never their texts.
    """

    def __init__(
        self,
        text_by_name: dict[str, str],
        secret_names: Iterable[str] = (),
        open_names: Iterable[str] = (),
        two_factor_names: Iterable[str] = (),
        vault_names: Iterable[str] = (),
    ):
        self.text_by_name: dict[str, str] = dict(text_by_name)
        self.secret_names: frozenset[str] = frozenset(secret_names)
        self.open_names: frozenset[str] = frozenset(open_names)
        self.two_factor_names: frozenset[str] = frozenset(two_factor_names)
        self.vault_names: frozenset[str] = frozenset(vault_names)
        self.kept_secrets: dict[str, str] = {}

    @staticmethod
    def list_names(prompt: str) -> list[str]:
        """
        Return the values that a prompt asks for: 'Log in with {email}' -> ['email'].
        """
        return list(dict.fromkeys(PLACEHOLDER_PATTERN.findall(prompt)))

    @staticmethod
    def is_card_name(name: str) -> bool:
        """
        Check if a value is a part of a card by its name.
        """
        return bool(re.search(CARD_NAME_PATTERN, name, re.IGNORECASE))

    @staticmethod
    def is_secret_field(label: str) -> bool:
        """
        Check if a field of a page is for a password by its label.
        """
        return bool(re.search(SECRET_FIELD_PATTERN, label, re.IGNORECASE))

    @classmethod
    def is_secret_name(cls, name: str) -> bool:
        """
        Check if a value is a password or a key by its name.
        """
        return cls.is_secret_field(name) or bool(
            re.search(SECRET_VALUE_PATTERN, name, re.IGNORECASE),
        )

    @staticmethod
    def is_found_name(prompt: str, name: str) -> bool:
        """
        Check if a run finds a value itself: 'Write down {price}' -> True.
        """
        before, _, after = prompt.partition(f'{{{name}}}')
        is_verb_before: bool = bool(
            re.search(
                f'{WRITE_DOWN_PATTERN}{VALUE_JOINT_PATTERN}$',
                before,
                re.IGNORECASE,
            ),
        )
        if is_verb_before:
            return bool(re.match(VALUE_END_PATTERN, after, re.IGNORECASE))

        return bool(
            re.match(
                rf'(?:{VALUE_JOINT_PATTERN}(?<=\}}))?{WRITTEN_DOWN_PATTERN}',
                after,
                re.IGNORECASE,
            ),
        )

    @classmethod
    def is_left_to_run(cls, task: AiTask, name: str) -> bool:
        """
        Check if nobody has typed a value that the text asks a run to write down.
        """
        return (
            not task.has_typed_text(name)
            and not cls.is_secret_name(name)
            and cls.is_found_name(prompt=task.prompt, name=name)
        )

    @classmethod
    def list_old_found(cls, task: AiTask) -> list[str]:
        """
        Return the values of a task of 6.2 that a run finds now: {price} of 'Write down {price}'.
        """
        # 6.2 wrote 'I type it' for each new value.
        sources: dict[str, ValueSource] = {
            name: task.source_by_name.get(name, ValueSource())
            for name in cls.list_names(task.prompt)
        }

        return [
            name
            for name, source in sources.items()
            if source.kind is ValueKind.OWN
            and cls.is_left_to_run(task=task, name=name)
        ]

    def is_secret(self, name: str) -> bool:
        """
        Check if a model must not see a value: by its name, or because the app has made it.
        """
        if name in self.open_names:
            return False

        return name in self.secret_names or self.is_secret_name(name)

    def is_password(self, name: str) -> bool:
        """
        Check if a value can be the password of an account, a part of a card and a 2FA code cannot.
        """
        return (
            self.is_secret(name)
            and not self.is_card_name(name)
            and name not in self.two_factor_names
        )

    def keep_secret(self, name: str, text: str):
        """
        Hide a text under the name of a value to the end of the run, such as a used 2FA code.
        """
        self.kept_secrets[text] = name

    def fill(self, text: str) -> str:
        """
        Put the values into a text: '{email}' -> 'ann@mail.example'.
        """
        for name, value in self.text_by_name.items():
            text = text.replace(f'{{{name}}}', value)

        return text

    def generalize(self, text: str) -> str:
        """
        Put the names in place of all values: 'ann@mail.example' -> '{email}'.
        """
        text = self.hide(text)
        names: list[str] = sorted(
            self.text_by_name,
            key=lambda name: len(self.text_by_name[name]),
            reverse=True,
        )
        for name in names:
            if len(self.text_by_name[name]) > 2:
                text = text.replace(self.text_by_name[name], f'{{{name}}}')

        return text

    def shares_word(self, text: str) -> bool:
        """
        Check if a text has a word of a value: 'Express delivery' and {delivery} = express.
        """
        words: set[str] = set(re.findall(r'\w{2,}', text.casefold()))

        return any(
            words & set(re.findall(r'\w{2,}', value.casefold()))
            for value in self.text_by_name.values()
        )

    def hide(self, text: str) -> str:
        """
        Put the names back in place of the secret values, spaces inside a number too.
        """
        if not text:
            return text

        secrets: list[tuple[str, str]] = [
            (name, value)
            for name, value in self.text_by_name.items()
            if self.is_secret(name)
        ]
        secrets += [(name, value) for value, name in self.kept_secrets.items()]
        for name, value in secrets:
            letters: str = value.replace(' ', '')
            if len(letters) < 3:
                continue

            pattern: str = r'[\s-]?'.join(re.escape(letter) for letter in letters)
            if letters.isdigit():
                # A PIN is no part of a price or of the number of an order.
                pattern = rf'(?<!\d){pattern}(?!\d)'
            elif len(letters) < 8 and letters.isalpha():
                # The password 'test' is no part of 'latest'.
                pattern = rf'(?<!\w){pattern}(?!\w)'
            shown_name: str = f'{{{name}}}'.replace('\\', r'\\')
            text = re.sub(pattern, shown_name, text)
            for coded_value in list_coded_forms(value) - {value}:
                text = text.replace(coded_value, f'{{{name}}}')

        return text
