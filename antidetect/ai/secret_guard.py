import re
from collections.abc import Callable

from antidetect.ai.constants import HOST_PATTERN, NO_WORDS, YES_WORDS
from antidetect.ai.value_book import ValueBook
from antidetect.logins import LoginBook


class SecretGuard:
    """
    Guard of the passwords of a run: only a site that the task names gets them.
    """

    def __init__(
        self,
        book: ValueBook,
        find_trusted_hosts: Callable[[], list[str]],
        on_trust: Callable[[str, str], None],
        site_by_name: dict[str, str],
    ):
        self.book: ValueBook = book
        self.find_trusted_hosts: Callable[[], list[str]] = find_trusted_hosts
        self.on_trust: Callable[[str, str], None] = on_trust
        # Sites of the values that come from accounts: {'password': 'shop.example'}.
        self.site_by_name: dict[str, str] = site_by_name

    @staticmethod
    def _find_first_word(answer: str) -> str:
        """
        Return the first word of an answer: 'Yes, type it' -> 'yes'.
        """
        words: list[str] = re.findall(r'\w+', answer.casefold())

        return words[0] if words else ''

    @classmethod
    def is_yes(cls, answer: str) -> bool:
        """
        Check if the person agrees: 'Yes, type it' -> True.
        """
        return cls._find_first_word(answer) in YES_WORDS

    @classmethod
    def is_no(cls, answer: str) -> bool:
        """
        Check if the person refuses: 'No, that is enough' -> True.
        """
        return cls._find_first_word(answer) in NO_WORDS

    def list_secrets(self, text: str) -> list[str]:
        """
        Return the secret values that a text asks for.
        """
        return [name for name in self.book.list_names(text) if self.book.is_secret(name)]

    def is_address_named(self, address: str, task_text: str) -> bool:
        """
        Check if a task has an address with a secret value: 'shop.example/?key={token}'.
        """
        path: str = address.rsplit('://', maxsplit=1)[-1]
        # '{password}' as a host would ask the DNS for the password.
        if path.startswith('{') and '://' not in self.book.fill(path):
            return False

        pattern: str = rf'(?:^|[\s"\'(<]|://){re.escape(path)}(?=$|[\s"\')>.,;])'

        return bool(re.search(pattern, task_text))

    def is_trusted(self, host: str, task_text: str) -> bool:
        """
        Check if a site is one of the task: 'accounts.shop.example' for 'log in at shop.example'.
        """
        named_hosts: set[str] = {
            name.casefold().removeprefix('www.')
            for name in re.findall(HOST_PATTERN, self.book.fill(task_text))
        }

        return any(
            host == name or host.endswith(f'.{name}') or name.endswith(f'.{host}')
            for name in named_hosts | set(self.find_trusted_hosts())
        )

    def list_foreign(self, text: str, host: str, task_text: str) -> list[str]:
        """
        Return the secret values of a text that a site gets only after a yes of the person.
        """
        foreign: list[str] = []
        for name in self.list_secrets(text):
            site: str | None = self.site_by_name.get(name)
            if site:
                is_own: bool = (
                    LoginBook.is_for_host(site=site, host=host)
                    or host in self.find_trusted_hosts()
                )
            else:
                is_own = self.is_trusted(host=host, task_text=task_text)
            if not is_own:
                foreign.append(name)

        return foreign
