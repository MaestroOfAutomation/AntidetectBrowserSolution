import asyncio
import time
from collections.abc import Callable

from antidetect.ai.value_book import ValueBook
from antidetect.structures import TwoFactorCode, TwoFactorKey
from antidetect.two_factor import TwoFactorMaker


class TwoFactorValues:
    """
    2FA codes of a run, each made at the moment when the model types its name.
    """

    def __init__(
        self,
        book: ValueBook,
        key_by_name: dict[str, TwoFactorKey],
        get_key: Callable[[str], TwoFactorKey],
    ):
        self.book: ValueBook = book
        self.key_by_name: dict[str, TwoFactorKey] = key_by_name
        self.get_key: Callable[[str], TwoFactorKey] = get_key
        self.maker: TwoFactorMaker = TwoFactorMaker()
        self.used_codes: set[tuple[str, int]] = set()
        self.min_left_s: float = 10.0
        self.border_pause_s: float = 0.5
        for name in book.two_factor_names:
            book.text_by_name[name] = ''
        for name, key in key_by_name.items():
            self._hide_key(name=name, key=key)

    def _hide_key(self, name: str, key: TwoFactorKey):
        """
        Keep a key away from the model, a site shows it in small letters too when 2FA is set up.
        """
        for text in (key.secret, key.secret.lower()):
            self.book.keep_secret(name=name, text=text)

    def _is_fresh(self, key: TwoFactorKey, code: TwoFactorCode) -> bool:
        """
        Check if a site still takes a code after the next step of the model.
        """
        return (
            code.left_s >= min(self.min_left_s, key.period_s / 3)
            # RFC 6238: a site takes each code once.
            and (key.secret, code.period_index) not in self.used_codes
        )

    async def _make(self, name: str, key: TwoFactorKey):
        """
        Make the code of a key, the next one when this one is used or ends soon.
        """
        code: TwoFactorCode = self.maker.generate_code(
            key=key,
            at_s=time.time(),
        )
        while not self._is_fresh(key=key, code=code):
            pause_s: float = code.left_s + self.border_pause_s
            await asyncio.sleep(pause_s)
            code = self.maker.generate_code(key=key, at_s=time.time())
        self.used_codes.add((key.secret, code.period_index))
        self.book.text_by_name[name] = code.text
        self.book.keep_secret(name=name, text=code.text)

    async def prepare(self, text: str, host: str):
        """
        Make the codes that a text for a site has.
        """
        for name in ValueBook.list_names(text):
            if name not in self.book.two_factor_names:
                continue

            key: TwoFactorKey = self.key_by_name.get(name) or self.get_key(host)
            self._hide_key(name=name, key=key)
            await self._make(name=name, key=key)
