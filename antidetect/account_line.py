import re
from itertools import pairwise

from antidetect.constants import (
    LOCAL_HOSTS,
    PACKED_CELL_PATTERN,
    PACKED_COOKIES_PATTERN,
    PACKED_LINE_TEXT,
    PACKED_NAME_END_PATTERN,
    PACKED_PROXY_PATTERN,
    PACKED_SITE_PATTERN,
    PROXY_SCHEME_PATTERN,
)
from antidetect.proxy import ProxyFormatError, ProxyParser
from antidetect.structures import PackedAccount, Proxy


class PackedLineError(ValueError):
    """
    Line with a proxy, a password or cookies in it that has no order the app knows.
    """


class AccountLine:
    """
    Account and its proxy in one cell, as sellers write them: 'ann:pass:1.2.3.4:80:bob:pw'.
    """

    def __init__(self, parser: ProxyParser):
        self.parser: ProxyParser = parser

    def is_proxy(self, text: str) -> bool:
        """
        Check if a text is only a proxy: not 'ann@mail.example:12345' and not 'ann:12345'.
        """
        try:
            proxy: Proxy = self.parser.parse_line(text).proxy

        except ProxyFormatError:
            return False

        # 'ann|pass|bob:pw@1.2.3.4:80' has the login 'ann|pass|bob' then.
        if re.search(r'[\s|;,]', proxy.username or ''):
            return False

        if '://' in text:
            return True

        # 'ann:pass:bob:pw@1.2.3.4:80' is an account before the proxy 'bob:pw@1.2.3.4:80'.
        has_account: bool = ':' in (proxy.password or '')
        is_email: bool = '@' in text and not proxy.password
        is_host: bool = (
            proxy.host in LOCAL_HOSTS
            or bool(re.search(r'[.:]', proxy.host))
        )

        return is_host and not has_account and not is_email

    @staticmethod
    def shorten(text: str) -> str:
        """
        Cut a line where its password can start: 'ann:pass:1.2.3.4' -> 'ann'.
        """
        return re.split(PACKED_NAME_END_PATTERN, text.strip(), maxsplit=1)[0]

    @staticmethod
    def has_proxy_signs(text: str) -> bool:
        """
        Check if a text has something like a proxy, a port over 65535 too.
        """
        if re.fullmatch(PACKED_SITE_PATTERN, text):
            return bool(re.match(r'(?:https?://)?[\d.]+(?:/|$)', text))

        return bool(re.search(PACKED_PROXY_PATTERN, text, re.IGNORECASE))

    def has_proxy_cells(self, cells: list[str]) -> bool:
        """
        Check if cells have something like a proxy, also in parts: 'gw.example', '8000'.
        """
        return any(map(self.has_proxy_signs, cells)) or any(
            re.search(r'(?:^|[\s:|;])[\w-]+(?:\.[\w-]+)+$', host)
            and re.match(r'\d{2,5}(?:-\d{2,5})?(?!\w)', port)
            for host, port in pairwise(cells)
        )

    @staticmethod
    def has_cookie_signs(text: str) -> bool:
        """
        Check if a text has something like cookies, a piece of their JSON too.
        """
        return bool(re.search(PACKED_COOKIES_PATTERN, text))

    def _find_end(self, text: str, tokens: list[str]) -> int:
        """
        Return how many tokens at the end of a line are its proxy, 0 for none.
        """
        # 'ann:pass:bob:pw:1.2.3.4:80' can have the login of an email in place of the proxy login.
        is_host_first: bool = (
            len(tokens) > 3
            and '.' in tokens[-4]
            and tokens[-3][:1].isdigit()
        )
        if is_host_first and self.is_proxy(':'.join(tokens[-4:])):
            return 4

        # 'ann:bob:pw@1.2.3.4:80' can be a password with a colon, '2FA|ann@mail.example|1990' is no
        # proxy.
        login_first: str = ':'.join(tokens[-3:])
        has_login_first: bool = (
            len(tokens) > 4
            and '@' in tokens[-2]
            and text.endswith(login_first)
        )

        return 3 if has_login_first and self.is_proxy(login_first) else 0

    def find_proxy(self, text: str) -> PackedAccount | None:
        """
        Return the account and the proxy of a line that ends with it, None for another order.
        """
        if self.is_proxy(text):
            return PackedAccount(name='', proxy=text, has_rest=False)

        # 'ann:pass:socks5://bob:pw@1.2.3.4:80'
        found: re.Match[str] | None = re.fullmatch(
            PROXY_SCHEME_PATTERN,
            text,
            re.IGNORECASE,
        )
        if found:
            account_text, proxy = found.groups()
            if '://' in account_text or not self.is_proxy(proxy):
                return None

            tokens: list[str] = re.split(r'[:|;,\s]+', account_text)

            return PackedAccount(
                name=tokens[0].strip(),
                proxy=proxy,
                has_rest=len(tokens) > 1,
            )

        for separator in (r'[:|;]', r'[:|;\s]+'):
            tokens = re.split(separator, text)
            size: int = self._find_end(text=text, tokens=tokens)
            if not size:
                continue

            account_tokens: list[str] = tokens[:-size]

            return PackedAccount(
                name=account_tokens[0].strip() if account_tokens else '',
                proxy=':'.join(tokens[-size:]),
                has_rest=len(account_tokens) > 1,
            )

        return None

    def is_packed(self, text: str) -> bool:
        """
        Check if a cell is more than a name: 'ann:pass', not 'Shop Berlin' and not 'shop.example/a'.
        """
        is_site: bool = bool(re.fullmatch(PACKED_SITE_PATTERN, text))
        has_signs: bool = bool(re.search(PACKED_CELL_PATTERN, text))

        return bool(
            (has_signs and not is_site)
            or self.has_proxy_signs(text)
            or self.has_cookie_signs(text)
            or self.find_proxy(text),
        )

    def parse(self, text: str) -> PackedAccount:
        """
        Parse a line into the login of its account and its proxy.
        """
        found: PackedAccount | None = self.find_proxy(text)
        if found:
            return found

        tokens: list[str] = re.split(r'[:|;]', text)
        # 'ann:pass:gateway:8000' has a proxy without a dot, or a password of digits.
        has_port: bool = any(
            token.isascii() and token.isdigit() and 1 < len(token) < 6
            for token in tokens[1:]
        )
        is_unclear: bool = (
            has_port
            or len(tokens) < 2
            or not tokens[0]
            or bool(re.search(r'\s', text))
            or self.has_proxy_signs(text)
            or self.has_cookie_signs(text)
        )
        if is_unclear:
            raise PackedLineError(PACKED_LINE_TEXT)

        return PackedAccount(name=tokens[0], proxy='', has_rest=True)
