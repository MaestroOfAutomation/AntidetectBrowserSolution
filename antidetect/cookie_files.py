import json
import re
from datetime import datetime
from ipaddress import ip_address
from math import isfinite
from pathlib import Path
from time import time

from pydantic import JsonValue

from antidetect.constants import (
    COOKIE_DATE_KEYS,
    COOKIE_HEADER_PATTERN,
    COOKIE_HOST_PATTERN,
    COOKIE_PATH_SIZE_LIMIT,
    COOKIE_REFUSED_PATTERN,
    COOKIE_SIZE_LIMIT,
    COOKIE_TEXT_PATTERN,
    EXTENSION_SAME_SITE_BY_NAME,
    HOST_COOKIE_PREFIX,
    HTTP_ONLY_COOKIE_PREFIXES,
    NETSCAPE_COLUMN_COUNT,
    NETSCAPE_HEADER,
    NETSCAPE_HTTP_ONLY_MARK,
    NETSCAPE_LINE_PATTERN,
    SAME_SITE_BY_NAME,
    SECURE_COOKIE_PREFIXES,
)
from antidetect.structures import (
    CookieFormat,
    ParsedCookies,
    ProfileCookies,
    RawCookie,
    SiteCookie,
    SkippedCookie,
    StateCookie,
    StorageState,
)


class CookieFormatError(ValueError):
    """
    Text that is no cookies in a known format, or no site.
    """


class BadCookieError(ValueError):
    """
    Cookie of a file that no browser takes.
    """


class CookieFileParser:
    """
    Parser of cookies that extensions, Playwright, Selenium and curl save.
    """

    def __init__(self):
        self.now_s: float = time()

    @staticmethod
    def _find_host(domain: str) -> str | None:
        """
        Find the host in a domain: '.Shop.example' -> 'shop.example', None for 'shop.example:80'.
        """
        try:
            host: str = domain.strip().lower().removeprefix('.').encode('idna').decode()

        except UnicodeError:
            return None

        return host if re.fullmatch(COOKIE_HOST_PATTERN, host) else None

    def parse_site(self, text: str) -> str:
        """
        Parse the host of a site: 'https://shop.example/login' -> 'shop.example'.
        """
        address: str = text.rpartition('://')[2]
        host: str | None = self._find_host(re.split(r'[/:?#]', address)[0])
        if not host:
            raise CookieFormatError(
                f'"{text}" is not a site. Write one like shop.example.',
            )

        return host

    @staticmethod
    def _is_ip(host: str) -> bool:
        """
        Check if a host is an address: '192.0.2.10'.
        """
        try:
            ip_address(host)

        except ValueError:
            return False

        return True

    @staticmethod
    def _parse_date(raw_date: JsonValue) -> float:
        """
        Parse 1800532535.5, '1800532535' or '01/21/2027 11:55:35' of ZennoPoster, 0 and '' -> -1.
        """
        if raw_date in (None, ''):
            return -1.0

        try:
            if '/' in str(raw_date):
                date: float = datetime.strptime(
                    f'{raw_date} +0000',
                    '%m/%d/%Y %H:%M:%S %z',
                ).timestamp()
            else:
                date = float(raw_date)

        except (TypeError, ValueError, OverflowError):
            raise BadCookieError('its date is not a number') from None

        if not isfinite(date):
            raise BadCookieError('its date is not a number')

        return date if date > 0 else -1.0

    @staticmethod
    def _parse_partition(
        raw_cookie: RawCookie,
        host: str,
    ) -> tuple[str | None, bool]:
        """
        Parse 'https://news.example' or {'topLevelSite': ..., 'hasCrossSiteAncestor': true}.
        """
        site: JsonValue = raw_cookie.partition
        has_ancestor: bool | None = raw_cookie.has_cross_site_ancestor
        if isinstance(site, dict):
            has_ancestor = site.get('hasCrossSiteAncestor')
            # Puppeteer: {'sourceOrigin': 'https://news.example'}.
            site = site.get('topLevelSite') or site.get('sourceOrigin')
        if not site:
            return None, False

        if (
                not isinstance(site, str)
                or '://' not in site
                or re.search(COOKIE_REFUSED_PATTERN, site)
        ):
            raise BadCookieError('its partition key is not a site')

        site = site.rstrip('/')
        if has_ancestor is None:
            top_host: str = site.partition('://')[2].partition(':')[0]
            has_ancestor = host != top_host and not host.endswith(f'.{top_host}')

        return site, bool(has_ancestor)

    @staticmethod
    def _check_text(name: str, value: str, path: str):
        """
        Raise for a text that Chrome refuses: 'Storage.setCookies' drops the other cookies with it.
        """
        if not name and not value:
            raise BadCookieError('it has no name and no value')

        is_refused: bool = (
            name != name.strip(' \t')
            or value != value.strip(' \t')
            or '=' in name
            # Chrome sends a cookie without a name as its value alone: 'a=b' reads as another one.
            or (not name and '=' in value)
            or bool(re.search(COOKIE_REFUSED_PATTERN, f'{name}{value}{path}'))
        )
        if is_refused:
            raise BadCookieError('it has a character that browsers refuse')

        if len(f'{name}{value}'.encode()) > COOKIE_SIZE_LIMIT:
            raise BadCookieError(f'it is longer than {COOKIE_SIZE_LIMIT} bytes')

        if not path.startswith('/'):
            raise BadCookieError('its path does not start with /')

        if len(path.encode()) > COOKIE_PATH_SIZE_LIMIT:
            raise BadCookieError(f'its path is longer than {COOKIE_PATH_SIZE_LIMIT} bytes')

    def _parse_cookie(self, raw_cookie: RawCookie) -> SiteCookie:
        """
        Parse a cookie and give it the fields that its prefix or partition leaves no choice of.
        """
        name: JsonValue = raw_cookie.name
        value: JsonValue = raw_cookie.value
        if not isinstance(name, str) or not isinstance(value, str):
            raise BadCookieError('its name or value is not a text')

        prefixed_name: str = name.lower()
        is_host_prefixed: bool = prefixed_name.startswith(HOST_COOKIE_PREFIX)
        raw_domain: str = str(raw_cookie.domain or '')
        host: str | None = self._find_host(raw_domain)
        if not host:
            raise BadCookieError('its domain is not a host name')

        is_host_only: bool | None = raw_cookie.is_host_only
        if is_host_only is None:
            is_host_only = not raw_domain.strip().startswith('.')
        if is_host_prefixed or self._is_ip(host):
            is_host_only = True
        path: str = '/' if is_host_prefixed else str(raw_cookie.path or '/')
        self._check_text(name=name, value=value, path=path)
        partition_site, has_ancestor = self._parse_partition(
            raw_cookie=raw_cookie,
            host=host,
        )
        is_secure: bool = (
            raw_cookie.is_secure
            or bool(partition_site)
            or prefixed_name.startswith(SECURE_COOKIE_PREFIXES)
        )
        same_site: str | None = SAME_SITE_BY_NAME.get(
            str(raw_cookie.same_site or '').lower(),
        )
        # Firefox exports 'no_restriction' for a cookie without SameSite, and Chrome drops one
        # without Secure.
        if same_site == 'None' and not is_secure:
            same_site = None
        expires: float = self._parse_date(raw_cookie.date)
        if 0 < expires <= self.now_s:
            raise BadCookieError('it has expired')

        return SiteCookie(
            name=name,
            value=value,
            domain=host if is_host_only else f'.{host}',
            path=path,
            expires=expires,
            is_http_only=(
                raw_cookie.is_http_only
                or prefixed_name.startswith(HTTP_ONLY_COOKIE_PREFIXES)
            ),
            is_secure=is_secure,
            same_site=same_site,
            partition_site=partition_site,
            has_cross_site_ancestor=has_ancestor,
        )

    @staticmethod
    def _generate_shown_text(raw_text: JsonValue) -> str:
        """
        Generate the text that names a cookie, half of an emoji '\\ud83d' has no place in an answer.
        """
        return str(raw_text or '')[:80].encode(errors='replace').decode()

    def _parse_cookies(
        self,
        raw_cookies: list[RawCookie],
        cookie_format: CookieFormat,
        storage_count: int = 0,
    ) -> ParsedCookies:
        """
        Parse the cookies of a file, the last one wins when a cookie is there twice.
        """
        cookie_by_key: dict[tuple, SiteCookie] = {}
        item_by_key: dict[tuple, int] = {}
        skipped: list[SkippedCookie] = []
        for raw_cookie in raw_cookies:
            try:
                cookie: SiteCookie = self._parse_cookie(raw_cookie)

            except BadCookieError as error:
                skipped.append(SkippedCookie(
                    item=raw_cookie.item,
                    name=self._generate_shown_text(raw_cookie.name),
                    domain=self._generate_shown_text(raw_cookie.domain),
                    reason=str(error),
                ))
                continue

            cookie_by_key[cookie.key] = cookie
            item_by_key[cookie.key] = raw_cookie.item

        return ParsedCookies(
            cookie_format=cookie_format,
            cookies=list(cookie_by_key.values()),
            skipped=skipped,
            item_by_key=item_by_key,
            storage_count=storage_count,
        )

    @staticmethod
    def _extract_item(item_number: int, item: JsonValue) -> RawCookie:
        """
        Extract {"name": "sid", "value": "a1", "domain": ".shop.example", "sameSite": "lax", ...}.
        """
        if (
                not isinstance(item, dict)
                or 'name' not in item
                or not item.keys() & {'domain', 'value'}
        ):
            raise CookieFormatError(
                f'Item {item_number} of this JSON is not a cookie.',
            )

        dates: list[JsonValue] = [
            item[key]
            for key in COOKIE_DATE_KEYS
            if item.get(key) is not None
        ]

        return RawCookie(
            item=item_number,
            name=item['name'],
            value=item.get('value', ''),
            domain=item.get('domain'),
            path=item.get('path'),
            date=dates[0] if dates else None,
            is_http_only=bool(item.get('httpOnly')),
            is_secure=bool(item.get('secure')),
            same_site=item.get('sameSite'),
            is_host_only=item.get('hostOnly'),
            partition=item.get('partitionKey'),
            has_cross_site_ancestor=item.get('_crHasCrossSiteAncestor'),
        )

    def parse_items(
        self,
        items: list[JsonValue],
        cookie_format: CookieFormat = CookieFormat.JSON,
        storage_count: int = 0,
    ) -> ParsedCookies:
        """
        Parse a list of cookies as extensions, Playwright, Puppeteer and Selenium write them.
        """
        return self._parse_cookies(
            raw_cookies=[
                self._extract_item(item_number=number, item=item)
                for number, item in enumerate(items, start=1)
            ],
            cookie_format=cookie_format,
            storage_count=storage_count,
        )

    def _parse_content(
        self,
        content: list[JsonValue] | dict[str, JsonValue],
    ) -> ParsedCookies:
        """
        Parse [{...}] of an extension or {"cookies": [...], "origins": [...]} of Playwright.
        """
        items: JsonValue = content
        cookie_format: CookieFormat = CookieFormat.JSON
        storage_count: int = 0
        if isinstance(content, dict):
            items = content.get('cookies')
            if 'origins' in content:
                cookie_format = CookieFormat.PLAYWRIGHT
                origins: JsonValue = content['origins']
                storage_count = len(origins) if isinstance(origins, list) else 0
        if not isinstance(items, list):
            raise CookieFormatError('There are no cookies in this JSON.')

        return self.parse_items(
            items=items,
            cookie_format=cookie_format,
            storage_count=storage_count,
        )

    def _parse_json(self, text: str) -> ParsedCookies:
        """
        Parse the JSON of a file, one without cookies is a wrong file.
        """
        try:
            content: list[JsonValue] | dict[str, JsonValue] = json.loads(text)

        except json.JSONDecodeError as error:
            raise CookieFormatError(
                f'This JSON is broken at line {error.lineno}, column {error.colno}. '
                'Export it again.',
            ) from None

        except (RecursionError, ValueError):
            # Trap: json has no JSONDecodeError for 200 000 '[' and for a number of 5000 digits.
            raise CookieFormatError('There are no cookies in this JSON.') from None

        parsed: ParsedCookies = self._parse_content(content)
        if not parsed.cookies and not parsed.skipped:
            raise CookieFormatError('There are no cookies in this JSON.')

        return parsed

    @staticmethod
    def _extract_line(line_number: int, line: str) -> RawCookie:
        """
        Extract '#HttpOnly_.shop.example TRUE / TRUE 1800532535 sid a1' with tabs between columns.
        """
        shown_line: str = line.removeprefix(NETSCAPE_HTTP_ONLY_MARK)
        columns: list[str] = (
            shown_line.split('\t')
            if '\t' in shown_line
            else shown_line.split(maxsplit=6)
        )
        if len(columns) < 6 or columns[1].upper() not in ('TRUE', 'FALSE'):
            raise CookieFormatError(
                f'Line {line_number} is not a line of cookies.txt. Export it again.',
            )

        # ZennoPoster adds HttpOnly, session, SameSite and priority: 'TRUE FALSE Lax Medium'.
        columns += [''] * (NETSCAPE_COLUMN_COUNT - len(columns))

        return RawCookie(
            item=line_number,
            name=columns[5],
            value=columns[6],
            domain=columns[0],
            path=columns[2],
            date=columns[4],
            is_http_only=shown_line != line or columns[7].upper() == 'TRUE',
            is_secure=columns[3].upper() == 'TRUE',
            same_site=columns[9],
            is_host_only=columns[1].upper() == 'FALSE',
        )

    @staticmethod
    def _is_cookie_line(line: str) -> bool:
        """
        Check that a line of cookies.txt is not blank and not a comment.
        """
        shown_line: str = line.removeprefix(NETSCAPE_HTTP_ONLY_MARK)

        return bool(shown_line.strip()) and not shown_line.startswith('#')

    def _parse_netscape(self, text: str) -> ParsedCookies:
        """
        Parse cookies.txt, tell a Cookie header and other texts from it.
        """
        lines: list[tuple[int, str]] = [
            (number, line.removesuffix('\r'))
            for number, line in enumerate(text.split('\n'), start=1)
            if self._is_cookie_line(line)
        ]
        if not lines:
            raise CookieFormatError('There are no cookies in this cookies.txt.')

        first_line: str = lines[0][1].removeprefix(NETSCAPE_HTTP_ONLY_MARK)
        if re.match(NETSCAPE_LINE_PATTERN, first_line, re.IGNORECASE):
            return self._parse_cookies(
                raw_cookies=[
                    self._extract_line(line_number=number, line=line)
                    for number, line in lines
                ],
                cookie_format=CookieFormat.NETSCAPE,
            )

        if re.match(COOKIE_HEADER_PATTERN, first_line, re.IGNORECASE):
            raise CookieFormatError(
                'This is a Cookie header: it does not say which site a cookie belongs to. Export '
                'JSON or cookies.txt.',
            )

        raise CookieFormatError('This is not a file with cookies.')

    def parse_text(self, text: str) -> ParsedCookies:
        """
        Parse pasted cookies in any known format.
        """
        shown_text: str = text.removeprefix('\ufeff')
        first_character: str = shown_text.lstrip()[:1]
        if not first_character:
            raise CookieFormatError('There are no cookies in an empty text.')

        if first_character in '[{':
            return self._parse_json(shown_text)

        return self._parse_netscape(shown_text)

    def parse_file(self, content: bytes) -> ParsedCookies:
        """
        Parse the bytes of a file, PowerShell 5.1 writes UTF-16 with '>'.
        """
        if not content.strip():
            raise CookieFormatError('The file is empty. Export the cookies again.')

        try:
            text: str = content.decode(json.detect_encoding(content))

        except UnicodeDecodeError:
            raise CookieFormatError(
                'This file is not a text in UTF-8. Save it as UTF-8 or choose another file.',
            ) from None

        return self.parse_text(text)

    def parse_source(
        self,
        source: str | Path | list[JsonValue] | dict[str, JsonValue],
    ) -> ParsedCookies:
        """
        Parse a list, a storage_state, a text or the path of a file.
        """
        if isinstance(source, (list, dict)):
            return self._parse_content(source)

        if isinstance(source, str) and re.search(COOKIE_TEXT_PATTERN, source):
            return self.parse_text(source)

        return self.parse_file(Path(source).read_bytes())


class CookieFileWriter:
    """
    Writer of cookies in the formats that other browsers and scripts take.
    """

    @staticmethod
    def describe_count(count: int) -> str:
        """
        Return a number of cookies with its noun: '1 cookie', '41 cookies'.
        """
        return f'{count} {"cookie" if count == 1 else "cookies"}'

    @staticmethod
    def _generate_state_cookie(cookie: SiteCookie) -> StateCookie:
        """
        Generate a cookie as storage_state of Playwright has it.
        """
        return StateCookie(
            name=cookie.name,
            value=cookie.value,
            domain=cookie.domain,
            path=cookie.path,
            expires=cookie.expires,
            http_only=cookie.is_http_only,
            secure=cookie.is_secure,
            same_site=cookie.same_site,
            partition_key=cookie.partition_site,
            has_cross_site_ancestor=(
                cookie.has_cross_site_ancestor
                if cookie.partition_site
                else None
            ),
        )

    def generate_state(self, read_cookies: ProfileCookies) -> StorageState:
        """
        Generate the storage_state of a profile.
        """
        return StorageState(
            cookies=[
                self._generate_state_cookie(cookie)
                for cookie in read_cookies.cookies
            ],
            bound_sites=read_cookies.bound_sites,
            unreadable_count=read_cookies.unreadable_count,
        )

    @staticmethod
    def _generate_extension_item(cookie: SiteCookie) -> dict[str, JsonValue]:
        """
        Generate a cookie as Cookie-Editor and EditThisCookie export it.
        """
        item: dict[str, JsonValue] = {
            'domain': cookie.domain,
            'hostOnly': not cookie.domain.startswith('.'),
            'httpOnly': cookie.is_http_only,
            'name': cookie.name,
            'path': cookie.path,
            'sameSite': EXTENSION_SAME_SITE_BY_NAME[cookie.same_site],
            'secure': cookie.is_secure,
            'session': cookie.expires < 0,
            'storeId': None,
            'value': cookie.value,
        }
        if cookie.expires > 0:
            item['expirationDate'] = cookie.expires
        if cookie.partition_site:
            item['partitionKey'] = {
                'topLevelSite': cookie.partition_site,
                'hasCrossSiteAncestor': cookie.has_cross_site_ancestor,
            }

        return item

    @staticmethod
    def _generate_netscape_line(cookie: SiteCookie) -> str:
        """
        Generate a line of cookies.txt: '#HttpOnly_.shop.example TRUE / TRUE 1800532535 sid a1'.
        """
        mark: str = NETSCAPE_HTTP_ONLY_MARK if cookie.is_http_only else ''
        columns: list[str] = [
            f'{mark}{cookie.domain}',
            str(cookie.domain.startswith('.')).upper(),
            cookie.path,
            str(cookie.is_secure).upper(),
            str(max(int(cookie.expires), 0)),
            cookie.name,
            cookie.value,
        ]

        return '\t'.join(columns)

    @staticmethod
    def count_left_out(
        cookies: list[SiteCookie],
        cookie_format: CookieFormat,
    ) -> int:
        """
        Count the partitioned cookies, cookies.txt has no place for them.
        """
        if cookie_format is not CookieFormat.NETSCAPE:
            return 0

        return sum(bool(cookie.partition_site) for cookie in cookies)

    def write(
        self,
        cookies: list[SiteCookie],
        cookie_format: CookieFormat,
    ) -> str:
        """
        Write the text of a file, cookies.txt has no partitioned cookies.
        """
        if cookie_format is CookieFormat.NETSCAPE:
            lines: list[str] = [
                self._generate_netscape_line(cookie)
                for cookie in cookies
                if not cookie.partition_site
            ]

            return '\n'.join([NETSCAPE_HEADER, *lines, ''])

        content: JsonValue = [
            self._generate_extension_item(cookie)
            for cookie in cookies
        ]
        if cookie_format is CookieFormat.PLAYWRIGHT:
            state: StorageState = self.generate_state(
                ProfileCookies(cookies=cookies, bound_sites=[]),
            )
            content = state.model_dump(
                by_alias=True,
                exclude_none=True,
                include={'cookies', 'origins'},
            )

        return f'{json.dumps(content, ensure_ascii=False, indent=2)}\n'
