import re
from collections.abc import Iterable
from urllib.parse import quote, quote_plus

from antidetect.ai.constants import (
    CARD_NAME_PATTERN,
    SECRET_FIELD_PATTERN,
    SECRET_VALUE_PATTERN,
)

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
    ):
        self.text_by_name: dict[str, str] = dict(text_by_name)
        self.secret_names: frozenset[str] = frozenset(secret_names)
        self.open_names: frozenset[str] = frozenset(open_names)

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

    def is_secret(self, name: str) -> bool:
        """
        Check if a model must not see a value: by its name, or because the app has made it.
        """
        if name in self.open_names:
            return False

        return name in self.secret_names or self.is_secret_name(name)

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

    def has_secret(self, text: str) -> bool:
        """
        Check if a text holds a secret value.
        """
        return self.hide(text) != text

    def hide(self, text: str) -> str:
        """
        Put the names back in place of the secret values, spaces inside a number too.
        """
        for name, value in self.text_by_name.items():
            letters: str = value.replace(' ', '')
            if not self.is_secret(name) or len(letters) < 3:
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
            # A form with method="get" puts 'K7&q!' into the address as 'K7%26q%21', the
            # encodeURIComponent() of a script as 'K7%26q!'.
            coded_values: set[str] = {
                quote(value, ''),
                quote_plus(value),
                quote(value, "!'()*"),
            }
            for coded_value in coded_values - {value}:
                text = text.replace(coded_value, f'{{{name}}}')

        return text
