import re
import unicodedata
from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import Decimal
from difflib import get_close_matches
from urllib.parse import parse_qsl, urlsplit

from antidetect.ai.constants import (
    CLOCK_PATTERN,
    DATE_DIGIT_PATTERNS,
    DAY_SHIFT_BY_PATTERN,
    EMAIL_PATTERN,
    LATIN_BY_LETTER,
    LINE_ROLES,
    LOGIN_FIELD_PATTERN,
    MONTH_PATTERNS,
    NUMBER_PATTERN,
    NUMBER_WORD_PATTERNS,
    PICTURE_FIELD_PATTERN,
    SEARCH_FIELD_PATTERN,
    SEARCH_KEY_PATTERN,
)
from antidetect.ai.origin_check import OriginCheck
from antidetect.ai.structures import (
    FieldTraits,
    MadeUpValue,
    PageElement,
    PageView,
)
from antidetect.ai.typing_check import TypingCheck


class GivenWords:
    """
    Words and numbers of the person, one form for every spelling of them.
    """

    def __init__(self, text: str):
        self.text: str = text.casefold()
        self.words: list[str] = list(dict.fromkeys(self.list_words(text)))
        self.line: str = self.generate_line(text)
        self.joined_words: str = self.line.replace(' ', '')
        self.initials: str = ''.join(word[0] for word in self.line.split())
        self.numbers: set[Decimal] = self._list_numbers(self.text)
        self.long_numbers: list[str] = [
            # A form takes the phone '447700900123' in parts: '44' and '7700900123'.
            re.sub(r'\D', '', number)
            for number in re.findall(NUMBER_PATTERN, text)
        ]

    @staticmethod
    def list_words(text: str) -> list[str]:
        """
        Return the words of a text as they sound: 'Müller, Алексей' -> ['muler', 'aleksei'].
        """
        letters: str = ''.join(
            letter
            for letter in unicodedata.normalize('NFKD', text.casefold().replace('&', ' and '))
            if not unicodedata.combining(letter) and letter not in "'’"
        )
        sounds: str = letters.translate(LATIN_BY_LETTER).replace('ph', 'f')
        # 'Mueller' for 'Müller', 'Dmitry' for 'Дмитрий'.
        sounds = re.sub(r'([aou])e', r'\1', sounds)
        sounds = re.sub(r'([^\W\d_])\1+', r'\1', sounds)

        return re.findall(r'[^\W_]+', sounds)

    @classmethod
    def generate_line(cls, text: str) -> str:
        """
        Generate the words of a text between spaces, for a search of whole words.
        """
        return f' {" ".join(cls.list_words(text))} '

    @staticmethod
    def _find_month(word: str) -> Decimal | None:
        """
        Return the number of a month: 'march', 'марта', 'märz' -> 3.
        """
        for month, pattern in enumerate(MONTH_PATTERNS, 1):
            if re.fullmatch(pattern, word):
                return Decimal(month)

        return None

    @classmethod
    def _list_numbers(cls, text: str) -> set[Decimal]:
        """
        Return the numbers of a text: '$1,500 for two on 9 june 1996' -> 1500, 2, 9, 6, 1996, 96.
        """
        numbers: set[Decimal | None] = {
            *map(Decimal, re.findall(r'\d+', text)),
            *map(TypingCheck.parse_amount, re.findall(r"\d[\d.,'’\s]*\d", text)),
            *map(cls._find_month, re.findall(r'[^\W\d_]{3,}', text)),
        }
        for number, pattern in enumerate(NUMBER_WORD_PATTERNS, 1):
            if re.search(rf'\b(?:{pattern})\b', text):
                numbers.add(Decimal(number))
        for pattern, day_shift in DAY_SHIFT_BY_PATTERN.items():
            if re.search(rf'\b(?:{pattern})\b', text):
                day: datetime = datetime.now().astimezone() + timedelta(
                    days=day_shift,
                )
                numbers.update(map(Decimal, (day.day, day.month, day.year)))
        known_numbers: set[Decimal] = numbers - {None}
        short_years: set[Decimal] = {
            number % 100
            for number in known_numbers
            if 1900 < number < 2100
        }

        return known_numbers | short_years

    def _has_date(self, digits: str) -> bool:
        """
        Check if a date without its signs was given: '09061996' for '9 June 1996'.
        """
        return any(
            self.numbers.issuperset(map(Decimal, date.groups()))
            for date in (
                re.fullmatch(pattern, digits)
                for pattern in DATE_DIGIT_PATTERNS
            )
            if date
        )

    def _has_number(self, digits: str) -> bool:
        """
        Check if a number was given, as a date, as a year of birth and as a part of a phone too.
        """
        number: Decimal = Decimal(digits)
        birth_year: Decimal = datetime.now().astimezone().year - number
        is_age: bool = number < 120 and not self.numbers.isdisjoint(
            {birth_year, birth_year - 1},
        )

        return (
            is_age
            or number in self.numbers
            or self._has_date(digits)
            or any(
                # '44' of '447700900123' is the code of a country.
                (len(digits) > 1 and other.startswith(digits))
                or (len(digits) > 2 and digits in other)
                for other in self.long_numbers
            )
        )

    def _has_time(self, text: str) -> bool:
        """
        Check if a time was given: '19:00' for '7 pm'.
        """
        clock: re.Match[str] | None = re.fullmatch(
            CLOCK_PATTERN,
            text.casefold().strip(),
        )
        if not clock:
            return False

        hour, minute = map(Decimal, clock.groups())
        is_minute_known: bool = not minute or minute in self.numbers

        return is_minute_known and not self.numbers.isdisjoint(
            {hour, hour - 12, hour + 12},
        )

    def _has_word(self, word: str) -> bool:
        """
        Check if a word was given, in another form or cut too: 'claims', 'manch'.
        """
        if word in self.words:
            return True

        if any(letter.isdecimal() for letter in word):
            return word in self.joined_words

        if len(word) < 4:
            return False

        similar_words: list[str] = [
            other
            for other in self.words
            if other[0] == word[0]
        ]

        return f' {word}' in self.line or bool(
            get_close_matches(word, similar_words, n=1, cutoff=0.8),
        )

    def _has_whole(self, text: str) -> bool:
        """
        Check if a text was given as a whole, 'AnnLee' for 'Ann Lee' too.
        """
        letters: str = ''.join(self.list_words(text))
        # Chinese and Japanese have no spaces between their words: '去北京'.
        is_dense: bool = unicodedata.east_asian_width(letters[0]) == 'W'
        has_letters: bool = any(letter.isalpha() for letter in text)
        is_amount: bool = (
            not has_letters
            and TypingCheck.parse_amount(text) in self.numbers
        )

        return (
            is_amount
            or self.generate_line(text) in self.line
            or ((is_dense or len(letters) > 5) and letters in self.joined_words)
            or self._has_time(text)
        )

    def _list_unknown(self, text: str) -> list[str]:
        """
        Return the words of a text that were not given: '9 June, Leeds' and '09.06' -> ['leeds'].
        """
        # '8,000 miles' is one number and a word.
        text = re.sub(r"(?<=\d)[.,'’](?=\d{3}\b)", '', text.casefold())
        unknown_words: list[str] = []
        for word in re.findall(r'[^\W_]+', text):
            is_known: bool
            if word.isdecimal():
                is_known = self._has_number(word)
            else:
                is_known = self._find_month(word) in self.numbers or all(
                    map(self._has_word, self.list_words(word)),
                )
            if not is_known:
                unknown_words.append(word)

        return unknown_words

    def has_text(self, text: str) -> bool:
        """
        Check if a text says what was given, in other words too: '09.06.1996' for '9 June 1996'.
        """
        if self._has_whole(text):
            return True

        unknown_words: list[str] = self._list_unknown(text)
        if any(word.isdecimal() for word in unknown_words):
            return False

        # 'N. Lindqvist' for 'Nora Lindqvist', but 'M' is a size.
        word_count: int = len(re.findall(r'\d+|[^\W\d_]{2,}', text))
        if word_count:
            unknown_words = [word for word in unknown_words if len(word) > 1]

        # '7 years without a claim' for 'no claims in 7 years', a letter has whole sentences more.
        extra_limit: float = min(word_count / 3, 5)

        return not unknown_words or len(unknown_words) < extra_limit

    @classmethod
    def _is_near_date(cls, text: str) -> bool:
        """
        Check if a text is a day of the next year: 'on Friday' in a task is '01/01/2027' in a form.
        """
        words: list[str] = re.findall(r'\d+|[^\W\d_]+', text.casefold())
        numbers: set[Decimal | None] = {
            Decimal(word) if word.isdecimal() else cls._find_month(word)
            for word in words
        }
        today: datetime = datetime.now().astimezone()
        for day_shift in range(-1, 367):
            day: datetime = today + timedelta(days=day_shift)
            parts: set[int] = {day.day, day.month}
            if (
                parts <= numbers
                and numbers - parts <= {day.year, day.year % 100}
            ):
                return True

        return False

    def may_have(self, text: str) -> bool:
        """
        Check if a text can be words of the person in another form: 2 for 'me and my wife'.
        """
        word: str = ''.join(self.list_words(text))
        if word.isdecimal() and int(word) < 32:
            return True

        # 'UK' for 'United Kingdom', 'Lon' for 'London'.
        is_short: bool = 1 < len(word) < 4 and (f' {word}' in self.line or word in self.initials)
        # '1.65 m' for '165 cm'.
        size: re.Match[str] | None = re.fullmatch(r'(\d+)[.,](\d+)\s?[^\W\d]{0,3}', text.strip())
        has_size: bool = bool(size) and Decimal(''.join(size.groups())) in self.numbers

        return (
            is_short
            or has_size
            or bool(re.fullmatch(CLOCK_PATTERN, text.casefold().strip()))
            or self._is_near_date(text)
        )


class MadeUpBook:
    """
    Texts that a run has typed into forms and that neither the person nor a page has said.
    """

    def __init__(self, origin: OriginCheck):
        self.origin: OriginCheck = origin
        self.find_shown_text: Callable[[], str] = str
        self.values: list[MadeUpValue] = []
        self.line_by_page_text: dict[str, str] = {}
        self.words_by_host: dict[str, set[str]] = {}
        self.own_lines: set[str] = set()
        self.last_view: PageView | None = None
        self.last_value: MadeUpValue | None = None

    def restore(self, values: list[MadeUpValue]):
        """
        Go on with the values of a run, new ones go into the same list.
        """
        self.values = values
        self.own_lines = {
            GivenWords.generate_line(value.text)
            for value in values
        }

    def follow(self, view: PageView):
        """
        Remember the words of a page and forget what its address calls a search: '/?q=red+sofa'.
        """
        host: str = urlsplit(view.url).hostname or ''
        words: set[str] = self.words_by_host.setdefault(host, set())
        for page_text in {element.name for element in view.elements} - {''}:
            if page_text not in self.line_by_page_text:
                self.line_by_page_text[page_text] = GivenWords.generate_line(
                    page_text,
                )
            words.update(self.line_by_page_text[page_text].split())
        searches: set[str] = {
            text
            for key, text in parse_qsl(urlsplit(view.url).query)
            if re.fullmatch(SEARCH_KEY_PATTERN, key, re.IGNORECASE)
        }
        self.values[:] = [
            value
            for value in self.values
            if value.text not in searches
        ]

    def _is_question(self, element: PageElement, traits: FieldTraits) -> bool:
        """
        Check if a field asks for a fact, not for a search, a code or the letters of a picture.
        """
        label: str = f'{element.name or element.nearby} {element.placeholder}'

        return not (
            traits.is_search
            or element.role == 'searchbox'
            or self.origin.is_code_field(element=element, traits=traits)
            or re.search(SEARCH_FIELD_PATTERN, label, re.IGNORECASE)
            or re.search(PICTURE_FIELD_PATTERN, label, re.IGNORECASE)
        )

    def _is_on_page(self, text: str) -> bool:
        """
        Check if a page has shown a text, a text of one or two characters by itself.
        """
        line: str = GivenWords.generate_line(text)
        for page_text in self.origin.page_texts:
            if page_text not in self.line_by_page_text:
                self.line_by_page_text[page_text] = GivenWords.generate_line(
                    page_text,
                )
            page_line: str = self.line_by_page_text[page_text]
            if page_line != line and (len(line) < 5 or line not in page_line):
                continue

            # 'Thank you, Strawberry it is!': a page repeats what the run has made up.
            is_repeated: bool = any(
                own_line in page_line
                for own_line in self.own_lines
            )
            if not is_repeated:
                return True

        return False

    @staticmethod
    def _is_latin(text: str) -> bool:
        """
        Check if a text has no other letters than Latin, 'Купи iPhone' has.
        """
        return all(
            'LATIN' in unicodedata.name(letter, '')
            for letter in text
            if letter.isalpha()
        )

    def _is_same_language(self, text: str, host: str) -> bool:
        """
        Check if a typed text needs no translation: 'Blau' on a German site can be 'blue'.
        """
        given_text: str = self.origin.find_given_text()
        if self._is_latin(text) is not self._is_latin(given_text):
            return False

        given_words: set[str] = set(GivenWords.list_words(given_text))
        page_words: set[str] = self.words_by_host.get(host, set())
        host_words: set[str] = set(GivenWords.list_words(host))
        shared_words: set[str] = {
            word
            for word in (given_words & page_words) - host_words
            if len(word) > 1 and word.isalpha()
        }
        # Measured: a text shares 19% of the words and more with a site in its language, up to 9%
        # for English and German or French.
        limit: float = 0.15 * min(len(given_words), len(page_words))

        return len(shared_words) > 3 and len(shared_words) >= limit

    def _is_made_up(
        self,
        text: str,
        element: PageElement,
        traits: FieldTraits,
        given: GivenWords,
        notes: GivenWords,
    ) -> bool:
        """
        Check if a text has words that neither the person nor a page has said.
        """
        line: str = GivenWords.generate_line(text)
        if (
            not line.strip()
            or not self._is_question(element=element, traits=traits)
        ):
            return False

        is_seen: bool = (
            self._is_on_page(text)
            or self.origin.is_given_contact(text)
        )
        if is_seen and line not in self.own_lines:
            return False

        if re.fullmatch(EMAIL_PATTERN, text.strip()):
            return True

        label: str = f'{element.name} {element.placeholder}'
        # 'nora.lind' has only words of the person, but the person does not know this login.
        if (
            traits.kind == 'password'
            or traits.purpose == 'username'
            or re.search(LOGIN_FIELD_PATTERN, label, re.IGNORECASE)
        ):
            return text.casefold() not in f'{given.text}\n{notes.text}'

        return not given.has_text(text) and (
            len(line) < 5
            or not notes.has_text(text)
        )

    def keep(
        self,
        text: str,
        element: PageElement,
        traits: FieldTraits,
        view: PageView,
    ):
        """
        Remember a typed text when it is made up, in place of what its field held before.
        """
        host: str = urlsplit(view.url).hostname or ''
        label: str = element.name or element.placeholder or element.nearby
        name: str = label.strip(' *:') or 'Field without a name'
        value: MadeUpValue = MadeUpValue(
            field_name=name,
            text=self.origin.book.hide(text),
            host=host,
        )
        given: GivenWords = GivenWords('\n'.join((
            self.origin.book.fill(self.origin.find_given_text()),
            *self.origin.book.text_by_name.values(),
        )))
        # Notes have steps with numbers and 'D.M.' for a date: that gives no seat 7 and no size M.
        notes: GivenWords = GivenWords(self.find_shown_text())
        is_made_up: bool = self._is_made_up(
            text=text,
            element=element,
            traits=traits,
            given=given,
            notes=notes,
        )
        self.values[:] = [
            other
            for other in self.values
            if (other.host, other.field_name) != (host, name)
            or (
                traits.kind != 'password'
                and not TypingCheck.is_kept(
                    text=other.text,
                    kept=element.value or value.text,
                )
            )
        ]
        self.last_view = view
        self.last_value = None
        if not is_made_up:
            return

        has_letters: bool = any(letter.isalpha() for letter in text)
        value.is_maybe_given = (
            given.may_have(text)
            or notes.has_text(text)
            or (
                has_letters
                and not self._is_same_language(text=text, host=host)
            )
        )
        self.last_value = value
        self.own_lines.add(GivenWords.generate_line(text))
        self.values.append(value)

    def _is_line(self, element: PageElement, view: PageView) -> bool:
        """
        Check if an element is a line of the list that the last typed text has opened.
        """
        start: str = GivenWords.generate_line(self.last_value.text).rstrip()
        line: str = GivenWords.generate_line(element.name)
        if element.role in LINE_ROLES:
            return start in line

        # Many sites draw the lines as buttons, 'My account' is none after the size 'M'.
        is_new: bool = element.name not in {
            other.name
            for other in self.last_view.elements
        }

        return (
            is_new
            and view.url == self.last_view.url
            and len(self.last_value.text) > 2
            and line.startswith(start)
        )

    def pick(self, element: PageElement, view: PageView):
        """
        Take the line of a list in place of the letters that were typed to find it: 'Lon'.
        """
        value: MadeUpValue | None = self.last_value
        if (
            value not in self.values
            or not self._is_line(element=element, view=view)
        ):
            return

        self.last_value = None
        value.text = element.name
        if value.is_maybe_given:
            self.values.remove(value)
