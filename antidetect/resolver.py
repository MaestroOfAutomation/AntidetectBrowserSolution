import asyncio
from ipaddress import ip_address
from time import monotonic
from typing import NamedTuple

import aiohttp
from aiohttp_socks import ProxyConnector, ProxyError
from loguru import logger

from antidetect.constants import (
    DNS_IPV4_RECORD,
    DNS_URLS,
    PROXY_DOWN_ERRORS,
)
from antidetect.structures import Proxy


class ResolveError(ConnectionError):
    """
    Site without an IPv4 address, or no answer about it.
    """


class ResolvedHost(NamedTuple):
    """
    IPv4 address of a site with its last second on the monotonic clock.
    """
    ip: str
    expires_at: float


class IPv4Resolver:
    """
    IPv4 addresses of sites, asked through the proxy that opens the sites.
    """

    def __init__(self, proxy: Proxy):
        self.proxy: Proxy = proxy
        self.timeout_s: float = 8.0
        self.keepalive_s: float = 240.0
        self.max_connections: int = 6
        self.min_lifetime_s: int = 60
        self.max_lifetime_s: int = 60 * 60  # 1 hour
        self.host_by_name: dict[str, ResolvedHost] = {}
        self.lookup_by_name: dict[str, asyncio.Task[str]] = {}
        self.client: aiohttp.ClientSession = self._generate_client()

    def _generate_client(self) -> aiohttp.ClientSession:
        """
        Generate an HTTP client that keeps its connections through the proxy.
        """
        timeout: aiohttp.ClientTimeout = aiohttp.ClientTimeout(
            total=self.timeout_s,
        )
        headers: dict[str, str] = {'Accept': 'application/dns-json'}
        if self.proxy.scheme == 'socks5':
            socks_connector: ProxyConnector = ProxyConnector.from_url(
                self.proxy.url,
                rdns=True,
                limit=self.max_connections,
                keepalive_timeout=self.keepalive_s,
            )

            return aiohttp.ClientSession(
                connector=socks_connector,
                timeout=timeout,
                headers=headers,
            )

        connector: aiohttp.TCPConnector = aiohttp.TCPConnector(
            limit=self.max_connections,
            keepalive_timeout=self.keepalive_s,
        )

        return aiohttp.ClientSession(
            connector=connector,
            proxy=self.proxy.url,
            timeout=timeout,
            headers=headers,
        )

    def _parse_answer(self, name: str, payload: dict) -> ResolvedHost:
        """
        Parse {'Status': 0, 'Answer': [{'type': 1, 'TTL': 300, 'data': '203.0.113.7'}]}.
        """
        for record in payload.get('Answer', []):
            if record['type'] != DNS_IPV4_RECORD:
                continue

            lifetime_s: int = min(
                max(record['TTL'], self.min_lifetime_s),
                self.max_lifetime_s,
            )

            return ResolvedHost(
                ip=record['data'],
                expires_at=monotonic() + lifetime_s,
            )

        raise ResolveError(f'{name} has no IPv4 address')

    async def _request_ip(self, name: str) -> str:
        """
        Request the address of a site from the first DNS server that answers.
        """
        question: dict[str, str] = {'name': name, 'type': 'A'}
        for url in DNS_URLS:
            try:
                async with self.client.get(url, params=question) as answer:
                    answer.raise_for_status()
                    payload: dict = await answer.json(content_type=None)

            except (
                *PROXY_DOWN_ERRORS,
                aiohttp.ClientError,
                ProxyError,
                TimeoutError,
                ValueError,
            ) as error:
                # repr() of an aiohttp error prints the proxy address with its password.
                logger.warning(
                    'DNS server did not answer',
                    url=url,
                    proxy=self.proxy.masked,
                    error=type(error).__name__,
                )
                continue

            host: ResolvedHost = self._parse_answer(name=name, payload=payload)
            self.host_by_name[name] = host

            return host.ip

        raise ResolveError(f'No DNS server answered about {name}')

    async def resolve(self, host: str) -> str:
        """
        Return the IPv4 address of a site, one request serves all who wait for the same name.
        """
        try:
            address_version: int = ip_address(host).version

        except ValueError:
            address_version = 0

        if address_version == 4:
            return host

        if address_version == 6:
            raise ResolveError(f'{host} is not an IPv4 address')

        known_host: ResolvedHost | None = self.host_by_name.get(host)
        if known_host and monotonic() < known_host.expires_at:
            return known_host.ip

        lookup: asyncio.Task[str] | None = self.lookup_by_name.get(host)
        if not lookup:
            lookup = asyncio.create_task(self._request_ip(host))
            self.lookup_by_name[host] = lookup
            lookup.add_done_callback(lambda _: self.lookup_by_name.pop(host))

        return await asyncio.shield(lookup)

    def forget(self, host: str):
        """
        Forget the address of a site that did not open, the next request can get another one.
        """
        self.host_by_name.pop(host, None)

    async def stop(self):
        """
        Stop the lookups and close the connections.
        """
        lookups: list[asyncio.Task[str]] = list(self.lookup_by_name.values())
        for lookup in lookups:
            lookup.cancel()
        await asyncio.gather(*lookups, return_exceptions=True)
        await self.client.close()
