import re
from functools import lru_cache
from urllib.parse import unquote, urlsplit

from patchright.sync_api import ProxySettings

from antidetect.constants import (
    FOREIGN_LINK_SCHEMES,
    HIDDEN_KEY_TEXT,
    INVISIBLE_SIGNS,
    LINK_TYPE_TEXT,
    LOCAL_HOSTS,
    LOGIN_SIGN_CODES,
    NEXT_LINK_PATTERN,
    NOTED_PROXY_PATTERN,
    PLAIN_LOGIN_PATTERN,
    PORT_RANGE_PATTERN,
    PROXY_CELL_PATTERN,
    PROXY_HOST_PATTERN,
    PROXY_LINE_LIMIT,
    PROXY_NOTE_PATTERN,
    PROXY_SCHEME_BY_ALIAS,
    PROXY_SCHEMES,
    QUOTED_PROXY_PATTERN,
    ROTATE_LINK_PATTERN,
    SUBSCRIPTION_ADDRESS_TEXT,
    SUBSCRIPTION_PATTERN,
    WIREGUARD_LINE_PATTERN,
)
from antidetect.copied_proxy import CopiedProxy
from antidetect.links import LinkError, LinkParser
from antidetect.structures import PastedProxy, Proxy, ServerLink


class ProxyFormatError(ValueError):
    """
    Proxy string in no known format.
    """


class ProxyPartError(ProxyFormatError):
    """
    Port or type that no proxy of the app can have.
    """


class ProxyListError(ProxyFormatError):
    """
    Several proxies in place of one.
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
            raise ProxyPartError('The port of a proxy is a number from 1 to 65535')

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
            raise ProxyPartError('The first port of a range is the lowest one: 10000-10099')

        return first_port, last_port

    @staticmethod
    def _parse_scheme(raw_scheme: str) -> str:
        """
        Parse a scheme to the one Chrome gets: 'socks5h' -> 'socks5', 'https' -> 'http'.
        """
        scheme: str = raw_scheme.lower()

        return PROXY_SCHEME_BY_ALIAS.get(scheme, scheme)

    @staticmethod
    def is_subscription(text: str) -> bool:
        """
        Check if a text is the address of a list of servers: 'https://sub.example/s/4f2c1b'.
        """
        return bool(re.fullmatch(SUBSCRIPTION_PATTERN, text.strip()))

    @staticmethod
    def mask_line(line: str) -> str:
        """
        Cut a line that is no proxy where its password can start: 'http://bob:s3[@a' -> 'http://bob***'.
        """
        # 'vless://<id>@…', 'ssr://<all in base64>': the key of a server comes first.
        scheme, separator, _ = line.strip().partition('://')
        is_proxy: bool = (
            scheme.lower() in PROXY_SCHEMES | PROXY_SCHEME_BY_ALIAS.keys()
        )
        if separator and not is_proxy:
            return f'{scheme}://***'

        if re.fullmatch(SUBSCRIPTION_PATTERN, line.strip()):
            return f'{"/".join(line.split("/")[:3])}/***'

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

        if split.scheme.lower() in FOREIGN_LINK_SCHEMES:
            raise ProxyPartError(LINK_TYPE_TEXT.format(scheme=split.scheme))

        # '{"server":"http://1.2.3.4:80"}' has '://' and no scheme.
        if split.scheme and split.scheme.lower() not in PROXY_SCHEMES:
            raise ProxyPartError(f'Unsupported proxy type {split.scheme}: use http or socks5')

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

    def _parse_checked(self, text: str) -> Proxy:
        """
        Parse a proxy as it comes back from the store.
        """
        proxy: Proxy = self._parse_form(text)
        # urlsplit() takes '- 1.2.3.4' and '"1.2.3.4' for the name of a host too.
        if ':' not in proxy.host and not re.fullmatch(PROXY_HOST_PATTERN, proxy.host):
            raise ProxyFormatError(f'Unknown proxy format: {self.mask_line(text)}')

        # The store keeps the URL: 'GW.example:80:bob:' has to equal its 'http://bob:@gw.example:80'.
        saved_url: str = proxy.url

        return self._parse_url(saved_url)

    def _is_list(self, text: str) -> bool:
        """
        Check if a text is several proxies: '1.2.3.4:80 203.0.113.5:80', not '1.2.3.4:80 bob:1234'.
        """
        pieces: list[str] = re.split(PROXY_CELL_PATTERN, text)
        try:
            hosts: list[str] = [
                self._parse_checked(piece).host
                for piece in pieces
            ]

        except ProxyFormatError:
            return False

        return len(hosts) > 1 and all(re.search(r'[.:]', host) for host in hosts)

    def _parse_cells(self, text: str) -> Proxy:
        """
        Parse the cells of a table in the order of any form: 'socks5,1.2.3.4,80,user,pass'.
        """
        cells: list[str] = [
            cell.strip('"')
            for cell in re.split(PROXY_CELL_PATTERN, text)
            if cell
        ]
        schemes: list[str] = [
            cell
            for cell in cells
            if cell.lower() in PROXY_SCHEMES
        ]
        address: str = ':'.join(cell for cell in cells if cell not in schemes)
        if '://' not in address:
            address = f'{(schemes or ["http"])[0]}:{address}'
        elif '@' in address:
            # The space is in the password then: 'http://user:pa ss@1.2.3.4:80'.
            raise ProxyFormatError(f'Unknown proxy format: {self.mask_line(text)}')

        proxy: Proxy = self._parse_checked(address)
        if re.fullmatch(PROXY_NOTE_PATTERN, proxy.username or ''):
            raise ProxyFormatError(f'Unknown proxy format: {self.mask_line(text)}')

        return proxy

    def _parse_spaced(self, text: str) -> Proxy:
        """
        Parse a proxy from a text with spaces or other separators.
        """
        noted: re.Match[str] | None = re.fullmatch(NOTED_PROXY_PATTERN, text)
        if noted:
            return self._parse_cells(noted[1])

        if self._is_list(text):
            raise ProxyListError('These are several proxies, one is needed here')

        try:
            return self._parse_cells(text)

        except ProxyFormatError as error:
            # A password can have a space or a semicolon, a tab comes only from a table: '\tuser\t'.
            if '\t' in text:
                raise

            try:
                return self._parse_checked(text)

            except ProxyFormatError:
                # '8080 US elite' is no port, and the port is not what is wrong.
                raise error from None

    @staticmethod
    def _clean(text: str) -> str:
        """
        Take invisible signs and the quotes of a list away: '"http://1.2.3.4:80",' -> its address.
        """
        address: str = CopiedProxy.fold(text.translate(INVISIBLE_SIGNS)).strip()
        quoted: re.Match[str] | None = re.fullmatch(
            QUOTED_PROXY_PATTERN,
            address,
        )

        return quoted[2] if quoted else address

    def find_link(self, text: str) -> ServerLink | None:
        """
        Parse the link or the WireGuard file of a server, None for the address of a proxy.
        """
        address: str = text.translate(INVISIBLE_SIGNS).strip()
        try:
            if LinkParser.is_wireguard_config(address):
                address = LinkParser.generate_wireguard_link(address)
            else:
                address = self._clean(address)
            scheme: str | None = LinkParser.find_scheme(address)
            if not scheme:
                return None

            if address.startswith(f'{address.partition("://")[0]}://***@'):
                raise ProxyPartError(HIDDEN_KEY_TEXT)

            if re.search(NEXT_LINK_PATTERN, address):
                raise ProxyListError('These are several proxies, one is needed here')

            return LinkParser(scheme).parse(address)

        except LinkError as error:
            raise ProxyPartError(str(error)) from None

    @lru_cache(maxsize=4096)
    def parse(self, text: str) -> Proxy:
        """
        Parse one proxy: '1.2.3.4:8080:user:pass' -> Proxy('http', '1.2.3.4', 8080, 'user', 'pass').
        """
        link: ServerLink | None = self.find_link(text)
        if link:
            return link.proxy

        address: str = self._clean(text)
        if self.is_subscription(address):
            raise ProxyPartError(SUBSCRIPTION_ADDRESS_TEXT)

        try:
            proxy: Proxy = self._parse_checked(address)

        except ProxyFormatError:
            if not re.search(PROXY_CELL_PATTERN, address):
                raise

            return self._parse_spaced(address)

        # 'bob:pw@1.2.3.4:80 bob:pw@203.0.113.5:80' has the password 'pw@1.2.3.4:80 bob:pw' then.
        is_spaced: bool = bool(re.search(r'\s', address))

        return self._parse_spaced(address) if is_spaced else proxy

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
        # The name of a server can have an address too: 'vless://…#News: https://a.example/news'.
        server: ServerLink | None = self.find_link(line)
        if server:
            return PastedProxy(proxy=server.proxy, label=server.label)

        # Python refuses `int()` of over 4300 digits, and 16 000 colons take 2 s here.
        if len(line) > PROXY_LINE_LIMIT:
            raise ProxyFormatError(
                f'Unknown proxy format: {self.mask_line(line[:80])}',
            )

        address: str = CopiedProxy.fold(line).strip()
        found: re.Match[str] | None = re.fullmatch(
            ROTATE_LINK_PATTERN,
            address,
        )
        if not found:
            return PastedProxy(proxy=self.parse(address))

        return PastedProxy(proxy=self.parse(found[1]), rotate_url=found[2])

    @staticmethod
    def _cut_configs(text: str) -> tuple[list[str], list[str]]:
        """
        Return the WireGuard files in a pasted list and the lines that belong to none of them.
        """
        configs: list[list[str]] = []
        other_lines: list[str] = []
        is_inside: bool = False
        for line in text.splitlines():
            if LinkParser.is_wireguard_config(line):
                configs.append([])
                is_inside = True
            elif not re.fullmatch(WIREGUARD_LINE_PATTERN, line):
                is_inside = False
            lines: list[str] = configs[-1] if is_inside else other_lines
            lines.append(line.strip())

        return ['\n'.join(lines) for lines in configs], other_lines

    def split_subscriptions(self, text: str) -> tuple[list[str], str]:
        """
        Return the addresses of subscriptions in a pasted list, and the text of the other lines.
        """
        configs, plain_lines = self._cut_configs(text)
        # The page behind a copied 'curl -x 1.2.3.4:80 https://a.example/ip' is no subscription.
        lines: list[str] = CopiedProxy.fold('\n'.join(plain_lines)).splitlines()
        urls: list[str] = [
            self._clean(line)
            for line in lines
            if self.is_subscription(self._clean(line))
        ]
        other_lines: list[str] = [
            line
            for line in lines
            if self._clean(line) not in urls
        ]

        return list(dict.fromkeys(urls)), '\n'.join([*other_lines, *configs])

    def parse_lines(self, text: str) -> tuple[list[PastedProxy], list[str]]:
        """
        Parse a pasted list, skipping blank lines and # comments, and return proxies and bad lines.
        """
        pasted: list[PastedProxy] = []
        bad_lines: list[str] = []
        configs, other_lines = self._cut_configs(text)
        for config in configs:
            try:
                pasted.append(self.parse_line(config))

            except ProxyFormatError:
                bad_lines.append(config.splitlines()[0])
                continue

        list_text: str = CopiedProxy.fold('\n'.join(other_lines))
        for line in list_text.splitlines():
            stripped: str = line.strip()
            if not stripped or stripped.startswith('#'):
                continue

            try:
                pasted_proxy: PastedProxy = self.parse_line(stripped)

            except ProxyFormatError:
                bad_lines.append(stripped)
                continue

            proxy: Proxy = pasted_proxy.proxy
            if '\ufffd' in f'{proxy.username}{proxy.password}':
                # Python reads the password 'ключ' of a windows-1251 file as four '\ufffd'.
                bad_lines.append(stripped)
                continue

            pasted.append(pasted_proxy)

        return pasted, bad_lines
