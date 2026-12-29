import asyncio
from collections.abc import AsyncIterator

import pytest
from aiohttp import web

from antidetect import (
    launcher as launcher_module,
    resolver as resolver_module,
)
from antidetect.geo import GeoLocator
from antidetect.launcher import Launcher
from antidetect.relay import SocksRelay
from antidetect.resolver import IPv4Resolver, ResolveError
from antidetect.structures import Proxy, Settings
from tests.conftest import start_echo_server, start_fake_socks5
from tests.test_relay import connect_through_relay

CNAME_RECORD = {'type': 5, 'TTL': 300, 'data': 'edge.example.'}
ANSWERS = {
    'shop.example': [CNAME_RECORD, {'type': 1, 'TTL': 300, 'data': '203.0.113.7'}],
    'v6.example': [CNAME_RECORD],
}


class DnsProxy:
    """SOCKS5 прокси и DNS-сервер за ним: оба помнят, что у них спросили."""

    def __init__(self):
        self.names: list[str] = []
        self.targets: list[tuple[str, int]] = []
        self.proxy: Proxy | None = None

    async def fail(self, _: web.Request) -> web.Response:
        """Сервер, который не отвечает на вопросы."""
        return web.Response(status=500)

    async def answer(self, request: web.Request) -> web.Response:
        """Ответ в формате application/dns-json."""
        self.names.append(request.query['name'])
        records = ANSWERS.get(request.query['name'])

        return web.json_response({'Status': 0} | ({'Answer': records} if records else {}))


@pytest.fixture
async def dns(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[DnsProxy]:
    """Прокси, через который отвечает DNS-сервер."""
    dns = DnsProxy()
    app = web.Application()
    app.router.add_get('/dns-query', dns.answer)
    app.router.add_get('/broken', dns.fail)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, '127.0.0.1', 0)
    await site.start()
    port = runner.addresses[0][1]
    upstream, upstream_port = await start_fake_socks5('bob', 'pw', dns.targets)
    dns.proxy = Proxy(scheme='socks5', host='127.0.0.1', port=upstream_port, username='bob', password='pw')
    urls = (f'http://127.0.0.1:{port}/broken', f'http://127.0.0.1:{port}/dns-query')
    monkeypatch.setattr(resolver_module, 'DNS_URLS', urls)
    yield dns
    upstream.close()
    await runner.cleanup()


async def test_name_is_asked_once(dns: DnsProxy):
    """Страница открывает десять соединений к сайту: вопрос один, первый сломанный сервер не мешает."""
    resolver = IPv4Resolver(dns.proxy)
    ips = await asyncio.gather(*(resolver.resolve('shop.example') for _ in range(10)))
    assert {*ips, await resolver.resolve('shop.example')} == {'203.0.113.7'}
    assert dns.names == ['shop.example']
    assert dns.targets
    await resolver.stop()


@pytest.mark.parametrize('host', ['v6.example', 'unknown.example', '2001:db8::7'])
async def test_site_without_ipv4_is_refused(dns: DnsProxy, host: str):
    """Сайт только с IPv6 не открывается: иначе он увидел бы второй адрес."""
    resolver = IPv4Resolver(dns.proxy)
    with pytest.raises(ResolveError):
        await resolver.resolve(host)
    assert await resolver.resolve('203.0.113.9') == '203.0.113.9'
    await resolver.stop()


@pytest.mark.parametrize(('host', 'is_open'), [('shop.example', True), ('v6.example', False)])
async def test_relay_sends_only_ipv4(dns: DnsProxy, host: str, is_open: bool):
    """Прокси получает адрес IPv4 вместо имени сайта, а сайт без IPv4 не получает ничего."""
    echo, echo_port = await start_echo_server()
    relay = SocksRelay(dns.proxy, resolver=IPv4Resolver(dns.proxy))
    _, writer, status = await connect_through_relay(await relay.start(), host, echo_port)
    assert (status == 0) is is_open
    assert [target for target in dns.targets if target[1] == echo_port] == [('203.0.113.7', echo_port)] * is_open
    writer.close()
    await relay.stop()
    assert relay.resolver.client.closed
    echo.close()


async def test_dead_address_is_asked_again(dns: DnsProxy):
    """Адрес сайта не отвечает: перезагрузка страницы спрашивает заново, а не ждёт конца его срока."""
    relay = SocksRelay(dns.proxy, resolver=IPv4Resolver(dns.proxy))
    url = await relay.start()
    for _ in range(2):
        _, writer, status = await connect_through_relay(url, 'shop.example', 1)
        assert status != 0
        writer.close()
    assert dns.names == ['shop.example'] * 2
    await relay.stop()


@pytest.mark.parametrize(('keeps_ip', 'has_ipv6', 'check_host', 'is_found'), [
    (True, True, 'shop.example', True),
    # Прокси без сессии и выход без IPv6 работают как раньше.
    (False, True, 'shop.example', False),
    (True, False, 'shop.example', False),
    # DNS через прокси не отвечает: профиль всё равно открывается.
    (True, True, 'unknown.example', False),
])
async def test_only_session_with_ipv6_is_resolved(
    dns: DnsProxy,
    monkeypatch: pytest.MonkeyPatch,
    keeps_ip: bool,
    has_ipv6: bool,
    check_host: str,
    is_found: bool,
):
    """Имена сайтов приложение спрашивает само только у сессии, выход которой открывает сайты по IPv6."""

    async def find_ipv6(_: GeoLocator, proxy: Proxy) -> bool:
        return has_ipv6

    monkeypatch.setattr(launcher_module.GeoLocator, 'has_ipv6', find_ipv6)
    launcher = Launcher(Settings())
    launcher.resolver_check_host = check_host
    resolver = await launcher.find_resolver(proxy=dns.proxy, keeps_ip=keeps_ip, tunnel=None)
    assert bool(resolver) is is_found
    if resolver:
        await resolver.stop()
