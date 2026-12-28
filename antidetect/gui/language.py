import json
import re
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path

from antidetect.gui.constants import (
    LANGUAGE_TITLE_BY_CODE,
    LANGUAGES_WITHOUT_PLURAL,
    SLAVIC_LANGUAGES,
    TEXT_HINT_MARK,
)


class Catalog:
    """
    Texts of the window in one language, English texts are the keys.
    """

    def __init__(self, code: str):
        self.code: str = code
        self.path: Path = Path(__file__).with_name('languages') / f'{code}.json'
        self.text_by_english: dict[str, str | dict[str, str]] = {}
        self.patterns: list[tuple[re.Pattern, str]] = []
        self.read()

    @staticmethod
    def _is_sentence(english: str) -> bool:
        """
        Check if a text has a field and enough words around it: '{count} {noun}' fits any text.
        """
        words: str = re.sub(r'\{\w+\}', '', english)

        return words != english and len(re.findall(r'\w', words)) >= 8

    @staticmethod
    def _generate_pattern(english: str) -> re.Pattern:
        """
        Generate the pattern of a finished text: 'Port {port} is busy' -> 'Port (?P<port>.+?) is…'.
        """
        parts: list[str] = re.split(r'\{(\w+)\}', english)
        names: set[str] = set()
        pattern: str = ''
        for index, part in enumerate(parts):
            if index % 2 == 0:
                pattern += re.escape(part)
            elif part in names:
                pattern += f'(?P={part})'
            else:
                names.add(part)
                pattern += f'(?P<{part}>.+?)'

        return re.compile(pattern, re.DOTALL)

    def read(self):
        """
        Read the texts from the file of the language.
        """
        self.text_by_english = json.loads(self.path.read_text(encoding='utf-8'))
        self.patterns = [
            (self._generate_pattern(english), english)
            for english in sorted(self.text_by_english, key=len, reverse=True)
            if self._is_sentence(english)
        ]

    def determine_plural(self, count: int) -> str:
        """
        Return the plural form of a number: 1 -> 'one', in Russian 3 -> 'few' and 5 -> 'many'.
        """
        if self.code in LANGUAGES_WITHOUT_PLURAL:
            return 'other'

        if self.code not in SLAVIC_LANGUAGES:
            return 'one' if count == 1 else 'other'

        if count % 10 == 1 and count % 100 != 11:
            return 'one'

        if count % 10 in (2, 3, 4) and count % 100 not in (12, 13, 14):
            return 'few'

        return 'many'

    def find(self, english: str, count: object) -> str:
        """
        Return the translation of a text, the text itself when there is none.
        """
        found: str | dict[str, str] = self.text_by_english.get(english, english)
        if not isinstance(found, dict):
            return found

        # '1.5 GB' and '10+' have no form of their own.
        form: str = self.determine_plural(count) if isinstance(count, int) else 'other'

        return found[form]


class Language:
    """
    Language that the window speaks now.
    """

    def __init__(self):
        self.catalog: Catalog = self.load('en')

    @staticmethod
    @lru_cache
    def load(code: str) -> Catalog:
        """
        Return the texts of a language.
        """
        return Catalog(code)

    @staticmethod
    def find_code(accepted: str) -> str:
        """
        Return the first language of a browser that the window speaks: 'de,ru;q=0.9' -> 'ru'.
        """
        for wanted in accepted.lower().split(','):
            name: str = wanted.partition(';')[0].strip()
            for code in LANGUAGE_TITLE_BY_CODE:
                if name and name.partition('-')[0] == code.lower().partition('-')[0]:
                    return code

        return 'en'

    def choose(self, code: str):
        """
        Speak a language from now on.
        """
        self.catalog = self.load(code)

    def say(self, english: str, **values: object) -> str:
        """
        Return a text in the chosen language: '{count} profiles', count=2 -> '2 профиля'.
        """
        text: str = self.catalog.find(english=english, count=values.get('count'))
        if text == english:
            text = english.rpartition(TEXT_HINT_MARK)[2]
        # Texts without values have braces of their own: 'The AI gets only the name {password}'.
        if not values:
            return text

        return text.format(**values)

    def _say_by_pattern(self, text: str) -> str | None:
        """
        Return the translation of the known text that has made this one: 'Port 8188 is busy'.
        """
        for pattern, english in self.catalog.patterns:
            found: re.Match[str] | None = pattern.fullmatch(text)
            if not found:
                continue

            values: dict[str, object] = {}
            for name, value in found.groupdict().items():
                values[name] = self.catalog.find(english=value, count=None)
                if value.isdecimal():
                    values[name] = int(value)

            return self.say(english, **values)

        return None

    def say_finished(self, text: str) -> str:
        """
        Return an English message of the program in the chosen language, sentence by sentence.
        """
        if self.catalog.code == 'en' or not text:
            return text

        if text in self.catalog.text_by_english:
            return self.catalog.find(english=text, count=None)

        translated: str | None = self._say_by_pattern(text)
        if translated is not None:
            return translated

        sentences: list[str] = re.split(r'(?<=[.?!]) (?=[A-Z])', text)
        if len(sentences) == 1:
            return text

        return ' '.join(self.say_finished(sentence) for sentence in sentences)


LANGUAGE: Language = Language()
say: Callable[..., str] = LANGUAGE.say
say_finished: Callable[[str], str] = LANGUAGE.say_finished
