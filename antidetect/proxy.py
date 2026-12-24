import re
from functools import lru_cache
from urllib.parse import unquote, urlsplit

from patchright.sync_api import ProxySettings

from antidetect.constants import (
    LOCAL_HOSTS,
    LOGIN_SIGN_CODES,
    PLAIN_LOGIN_PATTERN,
    PORT_RANGE_PATTERN,
    PROXY_SCHEME_BY_ALIAS,
    PROXY_SCHEMES,
    ROTATE_LINK_PATTERN,
)
from antidetect.structures import PastedProxy, Proxy


class ProxyFormatError(ValueError):
    """
    Proxy string in no known format.
    """


class ProxyParser:
    """
    Parser of proxy strings in the formats providers hand out.
    """

    @staticmethod
    def _is_port(text: str) -> bool:
        """
        Check if a part of a proxy string is a TCP port: '1080', not '123456'.
        """
        # '²'.isdigit() is true, int('²') raises ValueError.
        is_number: bool = text.isascii() and text.isdigit()

        return is_number and 0 < int(text) < 65536

    def _parse_port(self, raw_port: str) -> int:
        """
        Parse a TCP port: '1080' -> 1080.
        """
        if not self._is_port(raw_port):
            raise ProxyFormatError('The port of a proxy is a number from 1 to 65535')

        return int(raw_port)

    @staticmethod
    def _is_port_range(text: str) -> bool:
        """
        Check if a part of a proxy string is a range of ports: '10000-10099'.
        """
        return bool(re.fullmatch(PORT_RANGE_PATTERN, text))

    def _parse_ports(self, raw_ports: str) -> tuple[int, int | None]:
        """
        Parse a port or a range of ports: '1080' -> (1080, None), '1080-1089' -> (1080, 1089).
        """
        if not self._is_port_range(raw_ports):
            return self._parse_port(raw_ports), None

        first_port, last_port = [
            self._parse_port(raw_port)
            for raw_port in raw_ports.split('-')
        ]
        if first_port >= last_port:
            raise ProxyFormatError('The first port of a range is the lowest one: 10000-10099')

        return first_port, last_port

    @staticmethod
    def _parse_scheme(raw_scheme: str) -> str:
        """
        Parse a scheme to the one Chrome gets: 'socks5h' -> 'socks5', 'https' -> 'http'.
        """
        scheme: str = raw_scheme.lower()

        return PROXY_SCHEME_BY_ALIAS.get(scheme, scheme)

    @staticmethod
    def mask_line(line: str) -> str:
        """
        Cut a line that is no proxy where its password can start: 'http://bob:s3[@a' -> 'http://bob***'.
        """
        shown: str = re.match(PLAIN_LOGIN_PATTERN, line)[0]

        return line if shown == line else f'{shown}***'

    @staticmethod
    def _has_login_last(address: str) -> bool:
        """
        Check if the login goes after the port: 'proxy.example:1080:user:p@ss'.
        """
        if ':' in address.rpartition('@')[2] and '@' in address:
            return False

        ports_and_login: str = address
        if address.startswith('['):
            ports_and_login = address.partition(']')[2]

        return ports_and_login.count(':') > 1

    def _parse_url(self, text: str) -> Proxy:
        """
        Parse scheme://user:pass@host:port.
        """
        try:
            split = urlsplit(text)

        except ValueError:
            # A '[' or a full-width colon in the login. The error of urlsplit has the password.
            raise ProxyFormatError(
                f'Unknown proxy format: {self.mask_line(text)}',
            ) from None

        if split.scheme.lower() not in PROXY_SCHEMES:
            raise ProxyFormatError(f'Unsupported proxy type {split.scheme}: use http or socks5')

        if not split.hostname:
            raise ProxyFormatError(f'Unknown proxy format: {self.mask_line(text)}')

        # `urlsplit().port` raises ValueError on a range.
        address: str = split.netloc.rpartition('@')[2]
        port, last_port = self._parse_ports(address.rpartition(':')[2])

        return Proxy(
            scheme=self._parse_scheme(split.scheme),
            host=split.hostname,
            port=port,
            username=unquote(split.username) if split.username else None,
            password=unquote(split.password) if split.password else None,
            last_port=last_port,
        )

    def _is_host_first(self, parts: list[str]) -> bool:
        """
        Check if four parts are host:port:user:pass and not user:pass:host:port.
        """
        if not parts[1].isdigit() and not self._is_port_range(parts[1]):
            return False

        if parts[0] in LOCAL_HOSTS:
            return True

        # The password of 'bob:1234:proxy.example:8080' looks like a port, '100-200' like a range.
        is_name_first: bool = not re.search(r'[.:]', parts[0])
        is_host_last: bool = is_name_first and '.' in parts[2]

        return not (is_host_last and self._is_port(parts[3]))

    def _parse_colon_form(self, scheme: str, parts: list[str]) -> Proxy:
        """
        Parse host:port, host:port:user:pass and user:pass:host:port.
        """
        if len(parts) == 2:
            port, last_port = self._parse_ports(parts[1])

            return Proxy(
                scheme=scheme,
                host=parts[0],
                port=port,
                last_port=last_port,
            )

        if len(parts) == 4 and self._is_host_first(parts):
            port, last_port = self._parse_ports(parts[1])

            return Proxy(
                scheme=scheme,
                host=parts[0],
                port=port,
                username=parts[2],
                password=parts[3],
                last_port=last_port,
            )

        if (
                len(parts) == 4
                and (parts[3].isdigit() or self._is_port_range(parts[3]))
        ):
            port, last_port = self._parse_ports(parts[3])

            return Proxy(
                scheme=scheme,
                host=parts[2],
                port=port,
                username=parts[0],
                password=parts[1],
                last_port=last_port,
            )

        raise ProxyFormatError(
            f'Unknown proxy format: {self.mask_line(":".join(parts))}',
        )

    def _parse_plain_form(self, scheme: str, text: str) -> Proxy:
        """
        Parse host:port:user:pass, [IPv6]:port and [IPv6]:port:user:pass.
        """
        if not text.startswith('['):
            return self._parse_colon_form(scheme=scheme, parts=text.split(':'))

        host, separator, rest = text[1:].partition(']:')
        if not separator:
            raise ProxyFormatError(f'Unknown proxy format: {self.mask_line(text)}')

        return self._parse_colon_form(
            scheme=scheme,
            parts=[host, *rest.split(':')],
        )

    def _parse_at_form(self, text: str) -> Proxy:
        """
        Parse user:pass@host:port.
        """
        auth, _, address = text.rpartition('@')
        username, _, password = auth.partition(':')
        host, _, raw_port = address.rpartition(':')
        if not host:
            raise ProxyFormatError(f'Unknown proxy format: {self.mask_line(text)}')

        port, last_port = self._parse_ports(raw_port)

        return Proxy(
            scheme='http',
            host=host.strip('[]'),
            port=port,
            username=username,
            password=password,
            last_port=last_port,
        )

    def _parse_form(self, text: str) -> Proxy:
        """
        Parse a proxy in the form that its text has.
        """
        raw_scheme, _, rest = text.partition(':')
        address: str = rest.removeprefix('//')
        is_url: bool = '://' in text
        is_known: bool = raw_scheme.lower() in PROXY_SCHEMES
        if is_known and (not is_url or self._has_login_last(address)):
            return self._parse_plain_form(
                scheme=self._parse_scheme(raw_scheme),
                text=address,
            )

        if is_url:
            login, separator, host_and_port = address.rpartition('@')
            quoted_login: str = login.translate(LOGIN_SIGN_CODES)

            return self._parse_url(
                f'{raw_scheme}://{quoted_login}{separator}{host_and_port}',
            )

        is_plain: bool = (
            '@' not in text
            or text.startswith('[')
            or self._has_login_last(text)
        )
        if is_plain:
            return self._parse_plain_form(scheme='http', text=text)

        return self._parse_at_form(text)

    @lru_cache(maxsize=4096)
    def parse(self, text: str) -> Proxy:
        """
        Parse one proxy: '1.2.3.4:8080:user:pass' -> Proxy('http', '1.2.3.4', 8080, 'user', 'pass').
        """
        # The store keeps the URL: 'GW.example:80:bob:' has to equal its 'http://bob:@gw.example:80'.
        proxy: Proxy = self._parse_form(text.strip())

        return self._parse_url(proxy.url)

    def parse_settings(self, settings: ProxySettings) -> Proxy:
        """
        Parse the proxy dict of Playwright and Camoufox: {'server': 'http://1.2.3.4:8080'} -> Proxy.
        """
        server_proxy: Proxy = self.parse(settings['server'])

        return server_proxy._replace(
            username=settings.get('username') or server_proxy.username,
            password=settings.get('password') or server_proxy.password,
        )

    def parse_optional(self, text: str | None) -> Proxy | None:
        """
        Parse a proxy or return None for an empty string.
        """
        if not text or not text.strip():
            return None

        return self.parse(text)

    def parse_line(self, line: str) -> PastedProxy:
        """
        Parse a proxy with the link that changes its IP: '1.2.3.4:80:user:pass https://a.example/x'.
        """
        found: re.Match[str] | None = re.fullmatch(
            ROTATE_LINK_PATTERN,
            line.strip(),
        )
        if not found:
            return PastedProxy(proxy=self.parse(line))

        return PastedProxy(proxy=self.parse(found[1]), rotate_url=found[2])

    def parse_lines(self, text: str) -> tuple[list[PastedProxy], list[str]]:
        """
        Parse a pasted list, skipping blank lines and # comments, and return proxies and bad lines.
        """
        pasted: list[PastedProxy] = []
        bad_lines: list[str] = []
        for line in text.splitlines():
            stripped: str = line.strip()
            if not stripped or stripped.startswith('#'):
                continue

            try:
                pasted.append(self.parse_line(stripped))

            except ProxyFormatError:
                bad_lines.append(stripped)
                continue

        return pasted, bad_lines
