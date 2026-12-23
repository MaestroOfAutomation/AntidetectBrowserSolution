import re
import unicodedata
from decimal import Decimal
from difflib import SequenceMatcher

from antidetect.ai.constants import (
    AMOUNT_PATTERN,
    COUNTRY_CODE_PATTERN,
    DATE_PATTERN,
    NUMBER_PATTERN,
    PHONE_PATTERN,
)
from antidetect.ai.structures import FieldState


class TypingCheck:
    """
    Comparison of a text with a value of the task and with what a field holds.
    """

    @staticmethod
    def is_number(text: str) -> bool:
        """
        Check if a text is a phone or another long number: '+44 (0)7700 900-123'.
        """
        has_letters: bool = any(letter.isalpha() for letter in text)

        return not has_letters and len(re.sub(r'\D', '', text)) >= 7

    @classmethod
    def is_phone(cls, text: str) -> bool:
        """
        Check if a number stays the same without its signs, '12345.67' does not.
        """
        return cls.is_number(text) and bool(re.fullmatch(PHONE_PATTERN, text.strip()))

    @staticmethod
    def _parse_amount(text: str) -> Decimal | None:
        """
        Parse a number of any country: '$1,234.50' -> 1234.5, '1.234,50 €' -> 1234.5.
        """
        found: re.Match[str] | None = re.fullmatch(AMOUNT_PATTERN, text.replace('−', '-').strip())
        if not found:
            return None

        sign, whole, decimals = found.groups(default='')

        return Decimal(f'{sign}{re.sub(r"[^0-9]", "", whole)}.{decimals or 0}')

    @staticmethod
    def _normalize(text: str) -> str:
        """
        Return a text without spaces and capital letters, a number without its signs too.
        """
        text = unicodedata.normalize('NFKC', text).casefold()
        if any(letter.isalpha() for letter in text):
            return ''.join(text.split())

        return re.sub(r'\D', '', text) or text.strip()

    @staticmethod
    def _generate_forms(text: str) -> list[str]:
        """
        Generate the digits of a phone as sites want them: '+44 77…' -> '4477…', '77…', '077…'.
        """
        digits: str = re.sub(r'\D', '', text)
        if text.strip().startswith('00'):
            digits = digits[2:]
        code: str = ''
        is_national: bool = digits.startswith('0') or len(digits) <= 10
        if text.strip().startswith(('+', '00')) or not is_national:
            code = re.match(COUNTRY_CODE_PATTERN, digits).group()
        national: str = digits.removeprefix(code).lstrip('0')

        return [digits, national, f'0{national}', f'{code}{national}']

    @classmethod
    def _is_part(cls, text: str, value: str) -> bool:
        """
        Check if a text is a value or a part of it, a phone with or without its country too.
        """
        typed: str = cls._normalize(text)
        whole: str = cls._normalize(value)
        if not cls.is_number(text) or not cls.is_number(value):
            return typed == whole or (typed in whole and len(whole) - len(typed) > 1)

        forms: list[str] = cls._generate_forms(value)
        # The last seven digits go into a field of their own, nine of ten are a slip.
        is_tail: bool = typed in whole and len(typed) < 8

        return is_tail or typed in forms or typed.endswith(forms[1])

    @classmethod
    def is_in_words(cls, text: str, words: str) -> bool:
        """
        Check if a number stands in a text, with or without the code of its country.
        """
        return any(
            cls._is_part(text=text, value=number)
            for number in re.findall(NUMBER_PATTERN, words)
        )

    @classmethod
    def _is_slip(cls, text: str, value: str) -> bool:
        """
        Check if a text is a value with a wrong or a lost letter.
        """
        typed: str = cls._normalize(text)
        forms: list[str] = [cls._normalize(value)]
        if cls.is_number(text) and cls.is_number(value):
            forms += cls._generate_forms(value)
        elif forms[0] in typed:
            # 'annsmith1' for a taken 'annsmith' is no slip.
            return False

        # One lost digit of ten gives 0.95, one wrong digit 0.9, another number under 0.8.
        return any(SequenceMatcher(None, form, typed).ratio() >= 0.88 for form in forms)

    @classmethod
    def find_slip(cls, text: str, text_by_name: dict[str, str]) -> str | None:
        """
        Return the value that a model has copied with a slip: '770900123' of '7700900123'.
        """
        values: dict[str, str] = {
            name: value
            for name, value in text_by_name.items()
            if len(cls._normalize(value)) >= 7
            and (cls.is_number(value) or ' ' not in value.strip())
        }
        if len(cls._normalize(text)) < 6:
            return None

        if any(cls._is_part(text=text, value=value) for value in values.values()):
            return None

        for name, value in values.items():
            if cls._is_slip(text=text, value=value):
                return name

        return None

    @classmethod
    def is_kept(cls, text: str, kept: str) -> bool:
        """
        Check if a field holds a text, written its own way too: '+44 7700 900123' for '7700900123'.
        """
        if re.fullmatch(DATE_PATTERN, text) and re.fullmatch(DATE_PATTERN, kept):
            # A field for '01/02/1990' turns the keys of '1/2/1990' into '12/19/90'.
            return [int(part) for part in re.findall(r'\d+', text)] == [
                int(part)
                for part in re.findall(r'\d+', kept)
            ]

        if cls.is_phone(text) and cls.is_number(kept):
            forms: list[str] = cls._generate_forms(text)
            if not set(forms).isdisjoint(cls._generate_forms(kept)):
                return True

        has_letters: bool = any(letter.isalpha() for letter in text)
        amount: Decimal | None = None
        # A code keeps the zero in front of it: '02134' is not 2134.
        if not has_letters and not re.match(r'\D*0\d', text):
            amount = cls._parse_amount(text)
        shown_amount: Decimal | None = cls._parse_amount(kept)
        if amount is not None and shown_amount is not None:
            return amount == shown_amount

        # A field completes a word by itself: 'Lon' -> 'London'.
        return cls._normalize(kept).startswith(cls._normalize(text))

    @classmethod
    def is_in_row(cls, text: str, state: FieldState) -> bool:
        """
        Check if a text is spread over the fields of a code, a digit in each.
        """
        row_text: str = cls._normalize(state.row_text)

        return not state.has_focus and row_text.startswith(cls._normalize(text))

    @classmethod
    def is_safe_to_repeat(cls, text: str, state: FieldState) -> bool:
        """
        Check if a field has lost letters and takes the whole text in place of the rest.
        """
        # A page takes 'ann@mail.example, bob@mail.example' out of its field and makes labels of it,
        # a terminal takes every text. Typed again, it would be there twice.
        is_whole: bool = cls.is_phone(text) or not re.search(r'[\s,;]', text)

        return bool(state.text) and state.has_focus and is_whole
