import json
import re
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

from antidetect.constants import ABS_COMMAND_HINT, ENGINE_COMMAND_HINT
from antidetect.gui.constants import (
    COMMA_LANGUAGES,
    COUNTRIES_PATH,
    DECIMAL_VALUES,
    LANGUAGE_TITLE_BY_CODE,
    LANGUAGES_PATH,
    LANGUAGES_WITHOUT_PLURAL,
    MESSAGE_HINT,
    PLACE_VALUES,
    SAID_VALUES,
    SLAVIC_LANGUAGES,
    TEMPLATE_TEXT_PATTERN,
    TEXT_HINT_MARK,
    TRADITIONAL_CHINESE_TAGS,
    WIDE_SENTENCE_ENDS,
    ZERO_IS_ONE_LANGUAGES,
)


class MessagePattern(NamedTuple):
    """
    Text with values that finds its finished message, and its longest piece without values.
    """
    english: str
    words: str
    regex: re.Pattern


class Catalog:
    """
    Texts of the window in one language, English texts are the keys.
    """

    def __init__(self, code: str):
        self.code: str = code
        self.path: Path = LANGUAGES_PATH / f'{code}.json'
        self.text_by_english: dict[str, str | dict[str, str]] = {}
        self.patterns: list[MessagePattern] = []
        self.country_by_code: dict[str, str] = {}
        self.read()

    @staticmethod
    def _is_message(english: str) -> bool:
        """
        Check if a text finds a finished message: 'Delete {name}' would find sentences of people,
        a short text of the program needs the hint: 'message|{status} from GitHub'.
        """
        words: str = re.sub(r'\{\w+\}', '', english)
        if words == english:
            return False

        return english.startswith(MESSAGE_HINT) or len(re.findall(r'\w', words)) >= 12

    @staticmethod
    def _generate_pattern(english: str) -> MessagePattern:
        """
        Generate the pattern of a finished text: 'Port {port} is busy' -> 'Port (?P<port>.+?) is…'.
        """
        parts: list[str] = re.split(r'\{(\w+)\}', english.removeprefix(MESSAGE_HINT))
        names: set[str] = set()
        pattern: str = ''
        for index, part in enumerate(parts):
            if index % 2 == 0:
                pattern += re.escape(part)
            elif part in names:
                pattern += f'(?P={part})'
            else:
                names.add(part)
                pattern += f'(?P<{part}>\\d+)' if part == 'count' else f'(?P<{part}>.+?)'

        return MessagePattern(
            english=english,
            words=max(parts[::2], key=len),
            regex=re.compile(pattern, re.DOTALL),
        )

    def read(self):
        """
        Read the texts from the file of the language, a language without one speaks English.
        """
        if not self.path.is_file():
            return

        self.text_by_english = json.loads(self.path.read_text(encoding='utf-8'))
        self.patterns = [
            self._generate_pattern(english)
            for english in sorted(self.text_by_english, key=len, reverse=True)
            if self._is_message(english)
        ]
        countries: dict[str, dict[str, str]] = json.loads(
            COUNTRIES_PATH.read_text(encoding='utf-8'),
        )
        self.country_by_code = countries.get(self.code, {})

    def name_place(self, place: str) -> str:
        """
        Return a place with the name of its country: 'DE Berlin' -> 'Berlin, Deutschland'.
        """
        country_code, _, city = place.partition(' ')
        country: str | None = self.country_by_code.get(country_code)
        if not country:
            return place

        # 'MC Monaco' -> 'Monaco'
        return f'{city}, {country}' if city and city != country else country

    def determine_plural(self, count: int) -> str:
        """
        Return the plural form of a number: 1 -> 'one', in Russian 3 -> 'few' and 5 -> 'many'.
        """
        if self.code in LANGUAGES_WITHOUT_PLURAL:
            return 'other'

        if self.code in ZERO_IS_ONE_LANGUAGES:
            return 'one' if count in (0, 1) else 'other'

        if self.code not in SLAVIC_LANGUAGES:
            return 'one' if count == 1 else 'other'

        if count % 10 == 1 and count % 100 != 11:
            return 'one'

        if count % 10 in (2, 3, 4) and count % 100 not in (12, 13, 14):
            return 'few'

        return 'many'

    def find(self, english: str, count: object) -> str | None:
        """
        Return the translation of a text, None when there is none yet.
        """
        found: str | dict[str, str] | None = self.text_by_english.get(english)
        if isinstance(found, dict):
            # '1.5 GB' and '10+' have no form of their own.
            form: str = self.determine_plural(count) if isinstance(count, int) else 'other'
            found = found.get(form)

        return found or None


class Language:
    """
    Language that the window speaks now.
    """

    def __init__(self):
        self.catalog: Catalog = self.load('en')
        self.title_by_code: dict[str, str] = self._find_titles()
        self.finished_by_text: dict[str, str] = {}
        self.finished_limit: int = 5000
        self.longest_message: int = 600

    @staticmethod
    @lru_cache
    def load(code: str) -> Catalog:
        """
        Return the texts of a language.
        """
        return Catalog(code)

    @staticmethod
    def _find_titles() -> dict[str, str]:
        """
        Return the languages that have a file with texts.
        """
        codes: set[str] = {path.stem for path in LANGUAGES_PATH.glob('*.json')}

        return {
            code: title
            for code, title in LANGUAGE_TITLE_BY_CODE.items()
            if code in codes
        }

    def find_code(self, accepted: str) -> str:
        """
        Return the first language of a browser that the window speaks: 'it,pt;q=0.9' -> 'pt-BR'.
        """
        for wanted in accepted.lower().split(','):
            tag: str = wanted.partition(';')[0].strip()
            if tag.startswith(TRADITIONAL_CHINESE_TAGS) and 'zh-TW' in self.title_by_code:
                return 'zh-TW'

            for code in self.title_by_code:
                if tag and tag.partition('-')[0] == code.partition('-')[0]:
                    return code

        return 'en'

    def choose(self, code: str):
        """
        Speak a language from now on.
        """
        self.catalog = self.load(code)
        self.finished_by_text = {}

    @contextmanager
    def speak_english(self) -> Iterator[None]:
        """
        Speak English for a moment: scripts compare what the local API answers.
        """
        catalog: Catalog = self.catalog
        self.catalog = self.load('en')
        try:
            yield

        finally:
            self.catalog = catalog

    def say(self, english: str, **values: object) -> str:
        """
        Return a text in the chosen language: '{count} profiles', count=2 -> '2 профиля'.
        """
        count: object = values.get('count')
        text: str = (
            self.catalog.find(english=english, count=count)
            or self.load('en').find(english=english, count=count)
            or english.rpartition(TEXT_HINT_MARK)[2]
        )
        # Texts without values have braces of their own: 'The AI gets only the name {password}'.
        if not values:
            return text

        return text.format(**values)

    @staticmethod
    def hide_commands(text: str) -> str:
        """
        Return a message without the terminal commands that the window has buttons for.
        """
        for hint in (ABS_COMMAND_HINT, ENGINE_COMMAND_HINT):
            text = text.replace(hint, '')

        return text

    @staticmethod
    def join_sentences(texts: Iterable[str]) -> str:
        """
        Return sentences in one line, the empty ones left out: 'It is open. Close it first.'.
        """
        line: str = ''
        for text in filter(None, texts):
            # Chinese and Japanese have no space after '。'.
            space: str = '' if not line or line.endswith(WIDE_SENTENCE_ENDS) else ' '
            line += f'{space}{text}'

        return line

    def say_decimal(self, number: str) -> str:
        """
        Return a number with the decimal mark of the chosen language: '2.2 %' -> '2,2 %'.
        """
        return number.replace('.', ',') if self.catalog.code in COMMA_LANGUAGES else number

    def say_titles(self, titles: dict) -> dict:
        """
        Return the titles of buttons or options in the chosen language, their values stay.
        """
        return {value: self.say(title) for value, title in titles.items()}

    def say_columns(self, columns: list[dict]) -> list[dict]:
        """
        Return the columns of a table with their titles in the chosen language.
        """
        return [column | {'label': self.say(column['label'])} for column in columns]

    def say_template(self, template: str) -> str:
        """
        Return a template with its marked texts in the chosen language: '[[Stop]]' -> 'Остановить'.
        """
        return re.sub(
            TEMPLATE_TEXT_PATTERN,
            lambda mark: self.say(mark['text']),
            template,
        )

    def _say_value(self, name: str, value: str) -> str:
        """
        Return a value of a message: 'timed out' is translated, a profile 'Desktop' keeps its name.
        """
        if name in SAID_VALUES:
            return self.say_finished(value)

        if name in PLACE_VALUES:
            return self.catalog.name_place(value)

        if name in DECIMAL_VALUES:
            return self.say_decimal(value)

        # 'Shop 1, Shop 2 and 7 more'
        return self._say_by_pattern(text=value, takes_sentences=False) or value

    def _say_by_pattern(self, text: str, takes_sentences: bool) -> str | None:
        """
        Return the translation of the known text that has made this one: 'Port 8188 is busy'.
        """
        for pattern in self.catalog.patterns:
            if pattern.words not in text:
                continue

            found: re.Match[str] | None = pattern.regex.fullmatch(text)
            if not found:
                continue

            has_sentences: bool = any(re.search(r'[.?!] ', value) for value in found.groups())
            if has_sentences and not takes_sentences:
                continue

            values: dict[str, object] = {
                name: self._say_value(name=name, value=value)
                for name, value in found.groupdict().items()
            }
            if 'count' in values:
                values['count'] = int(values['count'])

            return self.say(pattern.english, **values)

        return None

    def _find_whole(
        self,
        text: str,
        takes_sentences: bool = False,
    ) -> str | None:
        """
        Return the translation of a finished message that is one text of the catalog.
        """
        for english in (f'{MESSAGE_HINT}{text}', text):
            if english in self.catalog.text_by_english:
                return self.catalog.find(english=english, count=None)

        return self._say_by_pattern(text=text, takes_sentences=takes_sentences)

    def _translate(self, text: str) -> str:
        """
        Return the translation of a finished message, or of the known texts it is made of.
        """
        whole: str | None = self._find_whole(text)
        if whole is not None:
            return whole

        # 'The IP of Shop does not change. Shop keeps 203.0.113.7.', the longest known start first.
        ends: list[int] = [mark.start() for mark in re.finditer(r'(?<=[.?!]) (?=\S)', text)]
        for end in reversed(ends):
            start: str | None = self._find_whole(text[:end])
            if start is not None:
                return self.join_sentences([start, self.say_finished(text[end + 1:])])

        # 'Profile St. Pauli is running already'
        whole = self._find_whole(text=text, takes_sentences=True)
        if whole is not None:
            return whole

        if ends:
            return f'{text[:ends[0]]} {self.say_finished(text[ends[0] + 1:])}'

        # 'OpenRouter has no money left: Insufficient credits'
        title, mark, details = text.partition(': ')
        if not mark:
            return text

        return self.say(
            '{title}: {details}',
            title=self.say_finished(title),
            details=self.say_finished(details),
        )

    def say_finished(self, text: str) -> str:
        """
        Return a message of the program in the chosen language, in English '1 runs' -> '1 run'.
        """
        # A model can write 4000 letters: they would stop the window, and no message has so many.
        if not text or len(text) > self.longest_message:
            return text

        if text not in self.finished_by_text:
            if len(self.finished_by_text) >= self.finished_limit:
                self.finished_by_text = {}
            self.finished_by_text[text] = self._translate(
                self.hide_commands(text),
            )

        return self.finished_by_text[text]


LANGUAGE: Language = Language()
say: Callable[..., str] = LANGUAGE.say
say_finished: Callable[[str], str] = LANGUAGE.say_finished
say_decimal: Callable[[str], str] = LANGUAGE.say_decimal
say_titles: Callable[[dict], dict] = LANGUAGE.say_titles
say_columns: Callable[[list[dict]], list[dict]] = LANGUAGE.say_columns
say_template: Callable[[str], str] = LANGUAGE.say_template
