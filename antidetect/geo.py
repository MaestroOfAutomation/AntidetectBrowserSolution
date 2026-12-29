import asyncio
import re
import sys
import zoneinfo
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from ipaddress import ip_address
from time import monotonic

import aiohttp
from aiohttp_socks import ProxyConnector, ProxyError
from loguru import logger

from antidetect.constants import (
    BRIGHT_DATA_CODE_HEADER,
    BRIGHT_DATA_USED_UP_CODE,
    EXIT_FAILURE_BY_STATUS,
    EXIT_IP_URLS,
    GEO_FAILURE_BY_ERROR,
    GEO_SOURCE_URL_BY_NAME,
    IPV6_EXIT_URL,
    LANGUAGE_BY_COUNTRY,
    LANGUAGES_TABLE,
    LOGIN_NEEDED_TEXT,
    MAC_AMERICAN_COUNTRIES,
    MAC_ENGLISH_TABLE,
    NEW_LANGUAGE_BY_COUNTRY,
    PROXY_DOWN_ERRORS,
    PROXY_REFUSAL_ERRORS,
    PROXY_REFUSAL_STATUSES,
    SCHEME_PROBE_BY_SCHEME,
    START_LANGUAGES,
    TUNNEL_SILENT_TEXT,
    WRONG_LOGIN_TEXT,
)
from antidetect.device import DeviceCatalog
from antidetect.structures import (
    BrowserKind,
    ExitFailure,
    ExitProbe,
    FingerprintPlatform,
    GeoInfo,
    Profile,
    Proxy,
    ProxyCheck,
    SchemeProbe,
)
from antidetect.tunnel import TunnelError, TunnelMissingError, TunnelPool


class GeoLookupError(ConnectionError):
    """
    No geo source answered through the proxy.
    """

    def __init__(self, message: str, failure: ExitFailure = ExitFailure.DEAD):
        super().__init__(message)
        self.failure: ExitFailure = failure


class SocksLogin(str):
    """
    Username or password of a SOCKS5 proxy that python_socks sends in UTF-8, an empty one too.
    """

    def encode(self, *encodings: str) -> bytes:
        """
        Encode in UTF-8 whatever encoding is asked, as Chrome gets it: 'ключ' -> 8 bytes.
        """
        return super().encode()

    # Trap: 'python_socks' offers no login without a password, encodes both as ASCII and counts
    # letters, not bytes.
    def __bool__(self) -> bool:
        return True

    def __len__(self) -> int:
        return len(self.encode())


class GeoLocator:
    """
    Lookup of the exit IP of a proxy and the location that goes with it.
    """

    def __init__(self):
        self.timeout_s: float = 15.0
        self.connect_timeout_s: float = 10.0
        self.ipv6_timeout_s: float = 5.0
        self.probe_size: int = 6
        self.scheme_connect_s: float = 1.0
        self.scheme_timeout_s: float = 3.0

    @staticmethod
    def determine_display_language(
        profile: Profile,
        country_code: str | None,
    ) -> str:
        """
        Return the language of the computer that sites see: 'MX' -> 'es-MX'.
        """
        if profile.language:
            return profile.language

        country: str = (country_code or '').upper()
        platform: FingerprintPlatform = DeviceCatalog.determine_platform(
            profile=profile,
        )
        is_new_mac: bool = (
            platform is FingerprintPlatform.MACOS
            and profile.device_table >= MAC_ENGLISH_TABLE
        )
        if is_new_mac and country in MAC_AMERICAN_COUNTRIES:
            return 'en-US'

        is_new: bool = profile.device_table >= LANGUAGES_TABLE
        if is_new and country in NEW_LANGUAGE_BY_COUNTRY:
            return NEW_LANGUAGE_BY_COUNTRY[country]

        return LANGUAGE_BY_COUNTRY.get(country, 'en-US')

    @classmethod
    def determine_languages(
        cls,
        profile: Profile,
        country_code: str | None,
    ) -> list[str]:
        """
        Return navigator.languages for a country: 'DE' -> ['de-DE', 'de', 'en-US', 'en'].
        """
        language: str = cls.determine_display_language(
            profile=profile,
            country_code=country_code,
        )
        prefix: str = language.split('-', maxsplit=1)[0]
        languages: list[str] = [language, prefix]
        is_new: bool = profile.device_table >= LANGUAGES_TABLE
        if is_new and not profile.language:
            start_languages: str = (
                START_LANGUAGES.get(language)
                or START_LANGUAGES.get(prefix)
                or START_LANGUAGES['en-US']
            )
            languages = start_languages.split(',')
            # Chrome on macOS stays in the language of the system: Intl says 'en-US' in a profile
            # with 'cs-CZ,cs' too.
            if sys.platform != 'darwin' or profile.browser is BrowserKind.ABS:
                return languages

        if not language.startswith('en'):
            languages += ['en-US', 'en']

        return list(dict.fromkeys(languages))

    @staticmethod
    def _parse_network(text: str | None) -> dict[str, int | str]:
        """
        Parse 'AS64500 Example Hosting' -> {'asn': 64500, 'network': 'Example Hosting'}.
        """
        # 'AS0 …' is an address that no network announces.
        owner: re.Match[str] | None = re.match(r'AS([1-9]\d*) (.+)', text or '')
        if not owner:
            return {}

        return {'asn': int(owner[1]), 'network': owner[2]}

    def _parse_ipwho(self, payload: dict) -> GeoInfo | None:
        """
        Parse {"success": true, "ip": ..., "timezone": {"id": "Europe/Berlin"}, ...}.
        """
        if not payload.get('success'):
            return None

        connection: dict | None = payload.get('connection')
        owner: str | None = None
        if connection and connection.get('isp'):
            owner = f'AS{connection.get("asn")} {connection["isp"]}'

        return GeoInfo(
            ip=payload['ip'],
            country_code=payload['country_code'],
            timezone=payload['timezone']['id'],
            latitude=payload['latitude'],
            longitude=payload['longitude'],
            city=payload['city'],
            source='ipwho.is',
            **self._parse_network(owner),
        )

    def _parse_ipinfo(self, payload: dict) -> GeoInfo | None:
        """
        Parse {"ip": ..., "country": "DE", "loc": "52.52,13.40", "timezone": ...}.
        """
        if 'timezone' not in payload:
            return None

        latitude, _, longitude = payload.get('loc', '').partition(',')

        return GeoInfo(
            ip=payload['ip'],
            country_code=payload['country'],
            timezone=payload['timezone'],
            latitude=float(latitude) if latitude else None,
            longitude=float(longitude) if longitude else None,
            city=payload.get('city'),
            source='ipinfo.io',
            **self._parse_network(payload.get('org')),
        )

    def _parse_ip_api(self, payload: dict) -> GeoInfo | None:
        """
        Parse {"status": "success", "query": ip, "countryCode": "DE", "lat": ..., ...}.
        """
        if payload['status'] != 'success':
            return None

        return GeoInfo(
            ip=payload['query'],
            country_code=payload['countryCode'],
            timezone=payload['timezone'],
            latitude=payload['lat'],
            longitude=payload['lon'],
            city=payload['city'],
            source='ip-api.com',
            **self._parse_network(payload.get('as')),
        )

    def _parse_geo(self, source: str, payload: dict) -> GeoInfo | None:
        """
        Parse the answer of one geo source.
        """
        if source == 'ipwho.is':
            return self._parse_ipwho(payload)

        if source == 'ipinfo.io':
            return self._parse_ipinfo(payload)

        return self._parse_ip_api(payload)

    @staticmethod
    def _is_complete(geo: GeoInfo) -> bool:
        """
        Check if an answer has an IPv4 address with its country, coordinates and time zone.
        """
        address_version: int = ip_address(geo.ip).version
        try:
            zoneinfo.ZoneInfo(geo.timezone)

        except (zoneinfo.ZoneInfoNotFoundError, ValueError):
            return False

        return (
            address_version == 4
            and len(geo.country_code) == 2
            and geo.latitude is not None
            and geo.longitude is not None
        )

    @staticmethod
    def _is_login_refused(error: Exception) -> bool:
        """
        Check if a proxy refused the login itself, its 403 can be a rule for one site.
        """
        if isinstance(error, aiohttp.ClientHttpProxyError):
            return error.status == 407

        return isinstance(error, ProxyError) and 'authentication' in str(error)

    @classmethod
    def _describe_failure(cls, proxy: Proxy, error: Exception) -> str:
        """
        Return why a lookup failed: ClientHttpProxyError(502) -> 'the proxy refused: 502 …'.
        """
        reason: str = next(
            reason
            for error_type, reason in GEO_FAILURE_BY_ERROR.items()
            if isinstance(error, error_type)
        )
        is_login: bool = cls._is_login_refused(error)
        if is_login:
            reason = WRONG_LOGIN_TEXT if proxy.has_auth else LOGIN_NEEDED_TEXT
        if isinstance(error, aiohttp.ClientHttpProxyError):
            return f'{reason}: {error.status} {error.message}'

        if isinstance(error, ProxyError) and not is_login:
            return f'{reason}: {error}'

        return reason

    @staticmethod
    def _determine_failure(error: Exception) -> ExitFailure:
        """
        Return what broke by the answer of a proxy: ClientHttpProxyError(402) -> no traffic.
        """
        if isinstance(error, PROXY_DOWN_ERRORS):
            return ExitFailure.DOWN

        if isinstance(error, ProxyError):
            is_login: bool = 'authentication' in str(error)

            return ExitFailure.BAD_LOGIN if is_login else ExitFailure.DEAD

        if not isinstance(error, aiohttp.ClientHttpProxyError):
            return ExitFailure.DEAD

        code: str = (error.headers or {}).get(BRIGHT_DATA_CODE_HEADER, '')
        if code == BRIGHT_DATA_USED_UP_CODE:
            return ExitFailure.NO_TRAFFIC

        if error.status in EXIT_FAILURE_BY_STATUS:
            return EXIT_FAILURE_BY_STATUS[error.status]

        return (
            ExitFailure.DEAD
            if error.status >= 500
            else ExitFailure.BAD_LOGIN
        )

    def _generate_session(self, proxy: Proxy) -> aiohttp.ClientSession:
        """
        Generate an HTTP session that goes through the proxy.
        """
        timeout: aiohttp.ClientTimeout = aiohttp.ClientTimeout(
            total=self.timeout_s,
            sock_connect=self.connect_timeout_s,
        )
        headers: dict[str, str] = {'Accept': 'application/json'}
        if proxy.scheme == 'socks5':
            # Chrome sends host names to a SOCKS5 proxy and lets it resolve them.
            connector: ProxyConnector = ProxyConnector(
                host=proxy.host,
                port=proxy.port,
                username=SocksLogin(proxy.username) if proxy.has_auth else None,
                password=SocksLogin(proxy.password or ''),
                rdns=True,
            )

            return aiohttp.ClientSession(
                connector=connector,
                timeout=timeout,
                headers=headers,
            )

        # Trap: aiohttp sends the login of a proxy as Latin-1, 'ключ' raises UnicodeEncodeError.
        spelled_proxy: Proxy = proxy._replace(
            username=(proxy.username or '').encode().decode('latin-1'),
            password=(proxy.password or '').encode().decode('latin-1'),
        )

        return aiohttp.ClientSession(
            proxy=spelled_proxy.url,
            timeout=timeout,
            headers=headers,
        )

    @asynccontextmanager
    async def _open_session(
        self,
        proxy: Proxy,
    ) -> AsyncIterator[aiohttp.ClientSession]:
        """
        Open an HTTP session through the proxy, for a server link through its tunnel.
        """
        try:
            async with TunnelPool.current().reach(proxy) as local_proxy:
                async with self._generate_session(local_proxy) as client:
                    yield client

        except TunnelMissingError as error:
            raise GeoLookupError(
                str(error),
                failure=ExitFailure.NO_TUNNEL,
            ) from error

        except TunnelError as error:
            raise GeoLookupError(
                str(error),
                failure=ExitFailure.DOWN,
            ) from error

    @staticmethod
    def _raise_refusal(answer: aiohttp.ClientResponse):
        """
        Raise when the proxy has answered a plain http:// request itself, with its own 407 page.
        """
        if answer.status not in PROXY_REFUSAL_STATUSES:
            return

        raise aiohttp.ClientHttpProxyError(
            answer.request_info,
            answer.history,
            status=answer.status,
            message=answer.reason or '',
            headers=answer.headers,
        )

    async def _fetch_payload(
        self,
        client: aiohttp.ClientSession,
        url: str,
    ) -> dict:
        """
        Fetch the JSON answer of a geo source.
        """
        async with client.get(url) as answer:
            self._raise_refusal(answer)
            payload: object = await answer.json(content_type=None)
            # aiohttp: an empty body b'' -> json() returns None.
            if not isinstance(payload, dict):
                raise ValueError(f'{url} answered without a JSON object')

            return payload

    async def get_exit_ip(
        self,
        proxy: Proxy,
        urls: tuple[str, ...] = EXIT_IP_URLS,
    ) -> str:
        """
        Fetch the exit IP alone through the proxy, without its location.
        """
        failures: list[str] = []
        failure_kind: ExitFailure = ExitFailure.DEAD
        async with self._open_session(proxy) as client:
            for url in urls:
                try:
                    async with client.get(url) as answer:
                        self._raise_refusal(answer)
                        raw_ip: str = await answer.text()

                    return str(ip_address(raw_ip.strip()))

                except (
                    *PROXY_DOWN_ERRORS,
                    aiohttp.ClientError,
                    ProxyError,
                    TimeoutError,
                    ValueError,
                ) as error:
                    failures.append(
                        self._describe_failure(proxy=proxy, error=error),
                    )
                    failure_kind = self._determine_failure(error)
                    if self._is_login_refused(error):
                        break

                    continue

        raise GeoLookupError('; '.join(dict.fromkeys(failures)), failure=failure_kind)

    async def probe_exit(self, proxy: Proxy, timeout_s: float) -> ExitProbe:
        """
        Fetch the exit IP on several connections at once, as a browser opens a page.
        """
        lookups: list[asyncio.Task[str]] = [
            asyncio.create_task(self.get_exit_ip(proxy))
            for _ in range(self.probe_size)
        ]
        try:
            answered, _ = await asyncio.wait(lookups, timeout=timeout_s)

        finally:
            for lookup in lookups:
                lookup.cancel()
            await asyncio.gather(*lookups, return_exceptions=True)
        failures: list[BaseException] = [
            lookup.exception()
            for lookup in answered
            if lookup.exception()
        ]
        if len(failures) == self.probe_size:
            raise failures[0]

        return ExitProbe(
            ips=frozenset(
                lookup.result()
                for lookup in answered
                if not lookup.exception()
            ),
            missing_count=self.probe_size - len(answered) + len(failures),
        )

    async def has_ipv6(self, proxy: Proxy) -> bool:
        """
        Check if the exit of a proxy opens sites by IPv6.
        """
        try:
            async with (
                asyncio.timeout(self.ipv6_timeout_s),
                self._open_session(proxy) as client,
                client.get(IPV6_EXIT_URL) as answer,
            ):
                exit_ip: str = await answer.text()

            return ip_address(exit_ip.strip()).version == 6

        except (*PROXY_DOWN_ERRORS, TimeoutError):
            # A slow home of ProxyEmpire says nothing in time and can still have an IPv6.
            return True

        except (aiohttp.ClientError, ProxyError, ValueError):
            return False

    async def get_geo(self, proxy: Proxy) -> GeoInfo:
        """
        Fetch the exit IP through the proxy from the first geo source that answers, IPv4 first.
        """
        spare_geo: GeoInfo | None = None
        failures: list[str] = []
        refusals: list[str] = []
        failure_kind: ExitFailure = ExitFailure.DEAD
        async with self._open_session(proxy) as client:
            for source, url in GEO_SOURCE_URL_BY_NAME.items():
                try:
                    payload: dict = await self._fetch_payload(
                        client=client,
                        url=url,
                    )
                    geo: GeoInfo | None = self._parse_geo(
                        source=source,
                        payload=payload,
                    )
                    is_complete: bool = bool(geo) and self._is_complete(geo)

                except PROXY_DOWN_ERRORS as error:
                    if spare_geo:
                        break

                    reason: str = self._describe_failure(
                        proxy=proxy,
                        error=error,
                    )
                    raise GeoLookupError(
                        reason,
                        failure=ExitFailure.DOWN,
                    ) from error

                except (
                    aiohttp.ClientError,
                    ProxyError,
                    TimeoutError,
                    ValueError,
                    KeyError,
                    TypeError,
                    AttributeError,
                ) as error:
                    # repr() of an aiohttp error prints the proxy address with its password.
                    failure: str = self._describe_failure(
                        proxy=proxy,
                        error=error,
                    )
                    logger.warning('Geo source failed', source=source, error=failure)
                    failures.append(failure)
                    if isinstance(error, PROXY_REFUSAL_ERRORS) and not refusals:
                        refusals.append(failure)
                        failure_kind = self._determine_failure(error)
                    is_silent: bool = (
                        isinstance(error, TimeoutError)
                        and failures.count(failure) > 1
                    )
                    if is_silent or self._is_login_refused(error):
                        break

                    continue

                if is_complete:
                    return geo

                if not geo:
                    failures.append(f'{source} refused the lookup')
                elif not spare_geo or geo.timezone:
                    # ipwho.is has both addresses, the other sources only IPv4, as many sites.
                    spare_geo = geo

        if spare_geo:
            return spare_geo

        # A refusal of the proxy explains the failures of the other sources too.
        message: str = refusals[0] if refusals else '; '.join(dict.fromkeys(failures))

        raise GeoLookupError(message, failure=failure_kind)

    async def _find_ip_change(self, proxy: Proxy, exit_ip: str) -> bool | None:
        """
        Find if the next connection has another exit IP, None when nothing tells it.
        """
        for _ in range(2):
            try:
                async with asyncio.timeout(self.connect_timeout_s):
                    next_ip: str = await self.get_exit_ip(proxy)

            except (GeoLookupError, TimeoutError):
                return None

            # An exit with both shows its IPv4 to one site and its IPv6 to another.
            if ip_address(next_ip).version == ip_address(exit_ip).version:
                return next_ip != exit_ip

        return None

    async def _find_other_scheme(
        self,
        proxy: Proxy,
        failure: ExitFailure,
    ) -> str | None:
        """
        Find why a proxy failed when it answers the first bytes of the other scheme.
        """
        probe: SchemeProbe | None = SCHEME_PROBE_BY_SCHEME.get(proxy.scheme)
        if not probe or failure not in probe.failures:
            return None

        try:
            # A dead proxy takes no connection: a long list of them waits no longer than this.
            async with asyncio.timeout(self.scheme_connect_s):
                reader, writer = await asyncio.open_connection(
                    host=proxy.host,
                    port=proxy.port,
                )
            try:
                writer.write(probe.greeting)
                async with asyncio.timeout(self.scheme_timeout_s):
                    answer: bytes = await reader.read(len(probe.answer_start))

            finally:
                writer.close()

        except (OSError, TimeoutError, UnicodeError):
            # UnicodeError: 'gw..example' has an empty label.
            return None

        return probe.reason if answer == probe.answer_start else None

    async def check_proxy(self, proxy: Proxy) -> ProxyCheck:
        """
        Fetch the location through the proxy and time it.
        """
        started_at: float = monotonic()
        try:
            geo: GeoInfo = await self.get_geo(proxy)

        except GeoLookupError as error:
            cause: str | None = TunnelPool.current().find_reason(
                proxy=proxy,
                since=started_at,
            )
            # A server drops a connection with a wrong id without a word.
            if proxy.link and not cause and error.failure is ExitFailure.DEAD:
                cause = TUNNEL_SILENT_TEXT
            if not cause:
                cause = await self._find_other_scheme(
                    proxy=proxy,
                    failure=error.failure,
                )

            return ProxyCheck(
                is_ok=False,
                error=cause or str(error),
                failure=error.failure,
            )

        latency_ms: int = round((monotonic() - started_at) * 1000)

        return ProxyCheck(is_ok=True, geo=geo, latency_ms=latency_ms)

    async def watch_proxy(self, proxy: Proxy) -> ProxyCheck:
        """
        Check a proxy and find if its exit IP changes by itself.
        """
        check: ProxyCheck = await self.check_proxy(proxy)
        if check.is_ok:
            check.ip_changes = await self._find_ip_change(
                proxy=proxy,
                exit_ip=check.geo.ip,
            )

        return check
