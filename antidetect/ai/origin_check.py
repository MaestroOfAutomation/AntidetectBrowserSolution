import re
from collections.abc import Callable
from urllib.parse import urlsplit

from antidetect.ai.constants import (
    CODE_FIELD_PATTERN,
    EMAIL_PATTERN,
    FIELD_ROLES,
    MADE_UP_PATTERN,
    PHONE_FIELD_PATTERN,
)
from antidetect.ai.structures import FieldTraits, PageElement, PageView
from antidetect.ai.typing_check import TypingCheck
from antidetect.ai.value_book import ValueBook


class OriginCheck:
    """
    Check that a typed email, phone or password comes from the person or from a page.
    """

    def __init__(self, book: ValueBook, find_given_text: Callable[[], str]):
        self.book: ValueBook = book
        self.find_given_text: Callable[[], str] = find_given_text
        self.hosts: set[str] = set()
        self.page_texts: set[str] = set()
        self.typed_texts: set[str] = set()
        self.is_refused: bool = False
        self.is_answered: bool = False

    def follow(self, view: PageView):
        """
        Remember a page: its site and its words.
        """
        self.hosts.add(urlsplit(view.url).hostname or '')
        # An empty field shows a sample as its name: 'name@example.com'.
        words: set[str] = {
            element.value if element.role in FIELD_ROLES else element.name
            for element in view.elements
        }
        self.page_texts |= words - {''}

    def hear(self):
        """
        Take an answer of the person, after a refusal it says what to type.
        """
        self.is_answered = self.is_answered or self.is_refused

    def keep(self, text: str):
        """
        Remember a typed text.
        """
        self.typed_texts.add(text)

    def _generate_words(self, given_text: str) -> str:
        """
        Return the words of the person, of the values, of the pages and of earlier typing.
        """
        return '\n'.join((
            given_text,
            *self.book.text_by_name.values(),
            *self.page_texts,
            *self.typed_texts,
        )).casefold()

    @staticmethod
    def is_code_field(element: PageElement, traits: FieldTraits) -> bool:
        """
        Check if a field takes a code that a site sends, or one character of it.
        """
        label: str = f'{element.name or element.nearby} {element.placeholder}'

        return (
            traits.max_length == 1
            or traits.purpose == 'one-time-code'
            or bool(re.search(CODE_FIELD_PATTERN, label, re.IGNORECASE))
        )

    def is_known_code(self, code: str) -> bool:
        """
        Check if a code was given or stands on a page, '482 193' for '482193' too.
        """
        words: str = re.sub(
            r'(?<=\d)[ -](?=\d)',
            '',
            self._generate_words(self.book.fill(self.find_given_text())),
        )

        return bool(re.search(rf'{re.escape(code.casefold())}(?!\d)', words))

    def _is_own_mailbox(self, name: str, host: str) -> bool:
        """
        Check if an address is a mailbox that the run has made at 'account.mail.example'.
        """
        logins: set[str] = {
            text.casefold()
            for text in (*self.typed_texts, *self.book.text_by_name.values())
        }
        # 'Ines' was typed as a first name: that does not make 'ines@mail.example' hers.
        is_here: bool = any(f'.{own_host}'.endswith(f'.{host}') for own_host in self.hosts)

        return is_here and name in logins

    def _is_given_email(self, email: str, words: str) -> bool:
        """
        Check if an address was given, 'ann+shop@mail.example' for 'ann@mail.example' too.
        """
        name, _, host = email.partition('@')
        known_emails: set[str] = set(re.findall(EMAIL_PATTERN, words))

        return (
            email in known_emails
            or f'{name.partition("+")[0]}@{host}' in known_emails
            or self._is_own_mailbox(name=name, host=host)
        )

    def _is_known_email(self, email: str, words: str) -> bool:
        """
        Check if an address was given, or only its host: 'any address at @shop.example'.
        """
        host: str = email.partition('@')[2]
        has_host: bool = bool(
            re.search(rf'(?<![\w.+-])@{re.escape(host)}(?![\w.-]*\w)', words),
        )

        return has_host or self._is_given_email(email=email, words=words)

    def is_given_contact(self, text: str) -> bool:
        """
        Check if a text is an email or a phone that was given or stands on a page.
        """
        email: str = text.strip().casefold()
        given_text: str = self.book.fill(self.find_given_text())
        words: str = self._generate_words(given_text)
        if re.fullmatch(EMAIL_PATTERN, email):
            return self._is_given_email(email=email, words=words)

        return TypingCheck.is_number(text) and TypingCheck.is_in_words(
            text=text,
            words=words,
        )

    def _find_invented(
        self,
        text: str,
        element: PageElement,
        traits: FieldTraits,
        words: str,
    ) -> str | None:
        """
        Return what a text makes up: 'email', 'phone number' or 'password'.
        """
        for email in re.findall(EMAIL_PATTERN, text.casefold()):
            if not self._is_known_email(email=email, words=words):
                return 'email'

        label: str = f'{element.name} {element.placeholder}'
        is_phone: bool = TypingCheck.is_phone(text) and bool(
            traits.purpose.startswith('tel')
            or re.search(PHONE_FIELD_PATTERN, label, re.IGNORECASE),
        )
        if is_phone and not TypingCheck.is_in_words(text=text, words=words):
            return 'phone number'

        # A site gives a new account the password of the model, an old one has its own.
        has_own: bool = traits.purpose == 'current-password' or any(
            self.book.is_secret(name) and not self.book.is_card_name(name)
            for name in self.book.text_by_name
        )
        if traits.kind == 'password' and has_own and text.casefold() not in words:
            return 'password'

        return None

    def _is_own(self, name: str, invented: str) -> bool:
        """
        Check if a value of the task is what a text makes up.
        """
        value: str = self.book.text_by_name[name]
        if invented == 'email':
            return bool(re.fullmatch(EMAIL_PATTERN, value.casefold()))

        if invented == 'phone number':
            return TypingCheck.is_phone(value)

        return self.book.is_secret(name) and not self.book.is_card_name(name)

    def find_refusal(
        self,
        text: str,
        element: PageElement,
        traits: FieldTraits,
    ) -> str | None:
        """
        Return why a text must not be typed: 'this email is made up'.
        """
        given_text: str = self.book.fill(self.find_given_text())
        permission: re.Match | None = re.search(
            MADE_UP_PATTERN,
            given_text,
            re.IGNORECASE,
        )
        if self.is_answered or permission:
            return None

        invented: str | None = self._find_invented(
            text=text,
            element=element,
            traits=traits,
            words=self._generate_words(given_text),
        )
        if not invented:
            return None

        self.is_refused = True
        names: list[str] = [
            f'{{{name}}}'
            for name in self.book.text_by_name
            if self._is_own(name=name, invented=invented)
        ]
        own_text: str = f'Write {" or ".join(names)}, or ask' if names else 'Ask'

        return (
            f'nothing is typed: this {invented} is made up, the person has not given it. '
            f'{own_text} the person for the right one'
        )
