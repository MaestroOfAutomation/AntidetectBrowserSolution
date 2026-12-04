from urllib.parse import unquote, urlsplit

from patchright.sync_api import ProxySettings

from antidetect.constants import PROXY_SCHEME_BY_ALIAS, PROXY_SCHEMES
from antidetect.structures import Proxy


class ProxyFormatError(ValueError):
    """
    Proxy string in no known format.
    """


class ProxyParser:
    """
    Parser of proxy strings in the formats providers hand out.
    """

    @staticmethod
    def _parse_port(raw_port: str) -> int:
        """
        Parse a TCP port: '1080' -> 1080.
        """
        if not raw_port.isdigit() or not 0 < int(raw_port) < 65536:
            raise ProxyFormatError(f'Bad proxy port: {raw_port}')

        return int(raw_port)

    @staticmethod
    def _parse_scheme(raw_scheme: str) -> str:
        """
        Parse a scheme to the one Chrome gets: 'socks5h' -> 'socks5', 'https' -> 'http'.
        """
        scheme: str = raw_scheme.lower()

        return PROXY_SCHEME_BY_ALIAS.get(scheme, scheme)

    def _parse_url(self, text: str) -> Proxy:
        """
        Parse scheme://user:pass@host:port.
        """
        split = urlsplit(text)
        if split.scheme.lower() not in PROXY_SCHEMES:
            raise ProxyFormatError(f'Unsupported proxy type {split.scheme}: use http or socks5')

        if not split.hostname:
            raise ProxyFormatError(f'Unknown proxy format: {text}')

        try:
            raw_port: str = str(split.port or '')

        except ValueError as error:
            raise ProxyFormatError(f'Bad proxy port: {text}') from error

        return Proxy(
            scheme=self._parse_scheme(split.scheme),
            host=split.hostname,
            port=self._parse_port(raw_port),
            username=unquote(split.username) if split.username else None,
            password=unquote(split.password) if split.password else None,
        )

    def _parse_colon_form(self, scheme: str, parts: list[str]) -> Proxy:
        """
        Parse host:port, host:port:user:pass and user:pass:host:port.
        """
        if len(parts) == 2:
            return Proxy(
                scheme=scheme,
                host=parts[0],
                port=self._parse_port(parts[1]),
            )

        if len(parts) == 4 and parts[1].isdigit():
            return Proxy(
                scheme=scheme,
                host=parts[0],
                port=self._parse_port(parts[1]),
                username=parts[2],
                password=parts[3],
            )

        if len(parts) == 4 and parts[3].isdigit():
            return Proxy(
                scheme=scheme,
                host=parts[2],
                port=self._parse_port(parts[3]),
                username=parts[0],
                password=parts[1],
            )

        raise ProxyFormatError(f'Unknown proxy format: {":".join(parts)}')

    def _parse_at_form(self, text: str) -> Proxy:
        """
        Parse user:pass@host:port.
        """
        auth, _, address = text.rpartition('@')
        username, _, password = auth.partition(':')
        host, _, raw_port = address.rpartition(':')
        if not host:
            raise ProxyFormatError(f'Unknown proxy format: {text}')

        return Proxy(
            scheme='http',
            host=host.strip('[]'),
            port=self._parse_port(raw_port),
            username=username,
            password=password,
        )

    def parse(self, text: str) -> Proxy:
        """
        Parse one proxy: '1.2.3.4:8080:user:pass' -> Proxy('http', '1.2.3.4', 8080, 'user', 'pass').
        """
        stripped: str = text.strip()
        if '://' in stripped:
            return self._parse_url(stripped)

        parts: list[str] = stripped.split(':')
        if parts[0].lower() in PROXY_SCHEMES:
            return self._parse_colon_form(
                scheme=self._parse_scheme(parts[0]),
                parts=parts[1:],
            )

        if '@' in stripped:
            return self._parse_at_form(stripped)

        return self._parse_colon_form(scheme='http', parts=parts)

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

    def parse_lines(self, text: str) -> tuple[list[Proxy], list[str]]:
        """
        Parse a pasted list, skipping blank lines and # comments, and return proxies and bad lines.
        """
        proxies: list[Proxy] = []
        bad_lines: list[str] = []
        for line in text.splitlines():
            stripped: str = line.strip()
            if not stripped or stripped.startswith('#'):
                continue

            try:
                proxies.append(self.parse(stripped))

            except ProxyFormatError:
                bad_lines.append(stripped)
                continue

        return proxies, bad_lines
