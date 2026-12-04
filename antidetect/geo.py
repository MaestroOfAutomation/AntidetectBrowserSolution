from time import monotonic

import aiohttp
from aiohttp_socks import ProxyConnector, ProxyError
from loguru import logger

from antidetect.constants import (
    GEO_FAILURE_BY_ERROR,
    GEO_SOURCE_URL_BY_NAME,
    LANGUAGE_BY_COUNTRY,
    PROXY_DOWN_ERRORS,
    PROXY_REFUSAL_ERRORS,
)
from antidetect.structures import GeoInfo, Proxy, ProxyCheck


class GeoLookupError(ConnectionError):
    """
    No geo source answered through the proxy.
    """


class GeoLocator:
    """
    Lookup of the exit IP of a proxy and the location that goes with it.
    """

    def __init__(self):
        self.timeout_s: float = 15.0
        self.connect_timeout_s: float = 10.0

    @staticmethod
    def determine_languages(
        country_code: str | None,
        language: str | None,
    ) -> list[str]:
        """
        Return navigator.languages for a country: 'DE' -> ['de-DE', 'de', 'en-US', 'en'].
        """
        primary: str = language or LANGUAGE_BY_COUNTRY.get((country_code or '').upper(), 'en-US')
        languages: list[str] = [primary, primary.split('-', maxsplit=1)[0]]
        if not primary.startswith('en'):
            languages += ['en-US', 'en']

        return list(dict.fromkeys(languages))

    @staticmethod
    def _parse_ipwho(payload: dict) -> GeoInfo | None:
        """
        Parse {"success": true, "ip": ..., "timezone": {"id": "Europe/Berlin"}, ...}.
        """
        if not payload.get('success'):
            return None

        return GeoInfo(
            ip=payload['ip'],
            country_code=payload['country_code'],
            timezone=payload['timezone']['id'],
            latitude=payload['latitude'],
            longitude=payload['longitude'],
            city=payload['city'],
            source='ipwho.is',
        )

    @staticmethod
    def _parse_ipinfo(payload: dict) -> GeoInfo | None:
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
        )

    @staticmethod
    def _parse_ip_api(payload: dict) -> GeoInfo | None:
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
    def _describe_failure(error: Exception) -> str:
        """
        Return why a lookup failed: ClientHttpProxyError(407) -> 'the proxy refused: 407 …'.
        """
        reason: str = next(
            reason
            for error_type, reason in GEO_FAILURE_BY_ERROR.items()
            if isinstance(error, error_type)
        )
        if isinstance(error, aiohttp.ClientHttpProxyError):
            return f'{reason}: {error.status} {error.message}'

        if isinstance(error, ProxyError):
            return f'{reason}: {error}'

        return reason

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
            connector: ProxyConnector = ProxyConnector.from_url(
                proxy.url,
                rdns=True,
            )

            return aiohttp.ClientSession(
                connector=connector,
                timeout=timeout,
                headers=headers,
            )

        return aiohttp.ClientSession(
            proxy=proxy.url,
            timeout=timeout,
            headers=headers,
        )

    @staticmethod
    async def _fetch_payload(client: aiohttp.ClientSession, url: str) -> dict:
        """
        Fetch the JSON answer of a geo source.
        """
        async with client.get(url) as answer:
            # An HTTP proxy answers a plain http:// request with its own 407 page.
            if answer.status == 407:
                raise aiohttp.ClientHttpProxyError(
                    answer.request_info,
                    answer.history,
                    status=answer.status,
                    message=answer.reason or '',
                )

            payload: object = await answer.json(content_type=None)
            # aiohttp: an empty body b'' -> json() returns None.
            if not isinstance(payload, dict):
                raise ValueError(f'{url} answered without a JSON object')

            return payload

    async def get_geo(self, proxy: Proxy) -> GeoInfo:
        """
        Fetch the exit IP through the proxy from the first geo source that answers.
        """
        failures: list[str] = []
        refusals: list[str] = []
        async with self._generate_session(proxy) as client:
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

                except PROXY_DOWN_ERRORS as error:
                    reason: str = self._describe_failure(error)
                    raise GeoLookupError(reason) from error

                except (
                    aiohttp.ClientError,
                    ProxyError,
                    TimeoutError,
                    ValueError,
                    KeyError,
                ) as error:
                    logger.warning('Geo source failed', source=source, error=repr(error))
                    failure: str = self._describe_failure(error)
                    failures.append(failure)
                    if isinstance(error, PROXY_REFUSAL_ERRORS):
                        refusals.append(failure)
                    continue

                if geo:
                    return geo

                failures.append(f'{source} refused the lookup')

        # A refusal of the proxy explains the failures of the other sources too.
        message: str = refusals[0] if refusals else '; '.join(dict.fromkeys(failures))

        raise GeoLookupError(message)

    async def check_proxy(self, proxy: Proxy) -> ProxyCheck:
        """
        Fetch the location through the proxy and time it.
        """
        started_at: float = monotonic()
        try:
            geo: GeoInfo = await self.get_geo(proxy)

        except GeoLookupError as error:
            return ProxyCheck(is_ok=False, error=str(error))

        latency_ms: int = round((monotonic() - started_at) * 1000)

        return ProxyCheck(is_ok=True, geo=geo, latency_ms=latency_ms)
