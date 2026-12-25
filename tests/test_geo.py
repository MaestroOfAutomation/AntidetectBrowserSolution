import asyncio
import base64
import socket
from time import monotonic
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
from loguru import logger

from antidetect.constants import GEO_SOURCE_URL_BY_NAME
from antidetect.geo import GeoLocator, GeoLookupError
from antidetect.resolver import IPv4Resolver, ResolveError
from antidetect.structures import ExitFailure, GeoInfo, Proxy
from tests.conftest import start_empty_http_server, start_fake_http_proxy, start_fake_socks5


def find_free_port() -> int:
    """Порт, на котором никто не слушает."""
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))

        return probe.getsockname()[1]


def generate_answer(source: str) -> dict:
    """Ответ источника о выходе в Берлине, без владельца сети."""
    return {
        'success': True, 'status': 'success', 'ip': '198.51.100.7', 'query': '198.51.100.7',
        'country_code': 'DE', 'country': 'DE', 'countryCode': 'DE',
        'timezone': {'id': 'Europe/Berlin'} if source == 'ipwho.is' else 'Europe/Berlin',
        'latitude': 52.52, 'longitude': 13.4, 'loc': '52.52,13.4', 'lat': 52.52, 'lon': 13.4, 'city': 'Berlin',
    }


@pytest.mark.parametrize('scheme', ['http', 'socks5'])
async def test_dead_proxy_fails_at_once(scheme: str):
    """Прокси не принимает соединение: одна понятная причина, остальные источники не опрашиваются."""
    proxy = Proxy(scheme=scheme, host='127.0.0.1', port=find_free_port())
    with pytest.raises(GeoLookupError) as failure:
        await GeoLocator().get_geo(proxy)
    assert str(failure.value) == 'cannot connect to the proxy'


async def test_impossible_host_is_failed_check(monkeypatch: pytest.MonkeyPatch):
    """Опечатка 'gw..example' в имени прокси: проверка кончается отказом, а не исключением, и остальные прокси списка проверяются."""
    locator = GeoLocator()
    failure = GeoLookupError('unexpected answer', failure=ExitFailure.DEAD)
    monkeypatch.setattr(locator, 'get_geo', AsyncMock(side_effect=failure))
    monkeypatch.setattr(asyncio, 'open_connection', AsyncMock(side_effect=UnicodeError('label empty or too long')))
    check = await locator.check_proxy(Proxy(scheme='http', host='gw..example', port=80))
    assert (check.is_ok, check.error) == (False, 'unexpected answer')


@pytest.mark.parametrize('scheme', ['http', 'socks5'])
async def test_dead_proxy_fails_other_lookups(scheme: str):
    """Прокси отвалился между проверкой места и следующей: понятный отказ, а запуск профиля идёт дальше."""
    proxy = Proxy(scheme=scheme, host='127.0.0.1', port=find_free_port())
    with pytest.raises(GeoLookupError, match='^cannot connect to the proxy$') as failure:
        await GeoLocator().get_exit_ip(proxy)
    assert failure.value.failure is ExitFailure.DOWN
    assert await GeoLocator().has_ipv6(proxy)
    with pytest.raises(ResolveError):
        await IPv4Resolver(proxy).resolve('shop.example')


async def test_refusing_proxy_named_in_error():
    """Прокси отвечает 407: в ошибке его отказ, а не сбои отдельных источников."""
    upstream, port = await start_fake_http_proxy('expected-token', [])
    proxy = Proxy(scheme='http', host='127.0.0.1', port=port, username='bob', password='wrong')
    with pytest.raises(GeoLookupError) as failure:
        await GeoLocator().get_geo(proxy)
    assert str(failure.value) == 'wrong login or password: 407 Proxy Authentication Required'
    upstream.close()


async def test_refusal_logs_no_password():
    """Прокси отказал в CONNECT: в логе причина без пароля и без заголовка Basic."""
    lines = []
    logger.enable('antidetect')
    sink_id = logger.add(lines.append, format='{message} {extra}')
    upstream, port = await start_fake_http_proxy('expected-token', [])
    proxy = Proxy(scheme='http', host='127.0.0.1', port=port, username='bob', password='Secret123')
    check = await GeoLocator().check_proxy(proxy)
    logger.remove(sink_id)
    logger.disable('antidetect')
    upstream.close()
    assert not check.is_ok
    assert 'wrong login or password: 407' in ''.join(lines)
    assert 'Secret123' not in ''.join(lines)
    assert base64.b64encode(b'bob:Secret123').decode() not in ''.join(lines)


async def test_socks5_refusal_named_in_error():
    """SOCKS5 не принял пароль: в ошибке его ответ."""
    upstream, port = await start_fake_socks5('bob', 'secret', [])
    proxy = Proxy(scheme='socks5', host='127.0.0.1', port=port, username='bob', password='wrong')
    with pytest.raises(GeoLookupError) as failure:
        await GeoLocator().get_geo(proxy)
    assert str(failure.value) == 'wrong login or password'
    upstream.close()


@pytest.mark.parametrize('method_name', ['get_geo', 'get_exit_ip'])
@pytest.mark.parametrize(('status', 'is_asked_once'), [('407 Proxy Authentication Required', True), ('403 Forbidden', False)])
async def test_refused_login_is_sent_once(method_name: str, status: str, is_asked_once: bool):
    """Неверный логин уходит провайдеру один раз, а 403 может касаться одного сайта: спрашиваем следующий."""
    requests = []

    async def refuse(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        """Прокси, который отвечает отказом на любой запрос."""
        requests.append(await reader.readuntil(b'\r\n\r\n'))
        writer.write(f'HTTP/1.1 {status}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n'.encode())
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(refuse, '127.0.0.1', 0)
    port = server.sockets[0].getsockname()[1]
    proxy = Proxy(scheme='http', host='127.0.0.1', port=port, username='bob', password='wrong')
    with pytest.raises(GeoLookupError):
        await getattr(GeoLocator(), method_name)(proxy)
    server.close()
    assert (len(requests) == 1) is is_asked_once


@pytest.mark.parametrize('scheme', ['http', 'socks5'])
async def test_login_forgotten_in_address(scheme: str):
    """Прокси просит логин, а в адресе его нет: причина говорит, чего не хватает."""

    async def refuse(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        """Прокси, который без логина никого не пускает."""
        await reader.readexactly(3)
        writer.write(b'\x05\xff' if scheme == 'socks5' else b'HTTP/1.1 407 No\r\nConnection: close\r\n\r\n')
        writer.close()

    server = await asyncio.start_server(refuse, '127.0.0.1', 0)
    proxy = Proxy(scheme=scheme, host='127.0.0.1', port=server.sockets[0].getsockname()[1])
    check = await GeoLocator().check_proxy(proxy)
    server.close()
    assert check.error.startswith('it needs a login and password')
    assert check.failure is ExitFailure.BAD_LOGIN


@pytest.mark.parametrize('scheme', ['http', 'socks5'])
@pytest.mark.parametrize(('username', 'password'), [('bob', None), ('боб', 'ключ')])
async def test_unusual_login_reaches_proxy(
    monkeypatch: pytest.MonkeyPatch,
    scheme: str,
    username: str,
    password: str | None,
):
    """Логин без пароля и не латиницей проверка шлёт так же, как браузер: в UTF-8."""
    site, site_port = await start_empty_http_server()
    monkeypatch.setattr('antidetect.geo.GEO_SOURCE_URL_BY_NAME', {'ipwho.is': f'http://geo.example:{site_port}/'})
    seen = []
    if scheme == 'socks5':
        upstream, port = await start_fake_socks5(username, password or '', seen)
    else:
        upstream, port = await start_fake_http_proxy('', seen)
    proxy = Proxy(scheme=scheme, host='127.0.0.1', port=port, username=username, password=password)
    with pytest.raises(GeoLookupError):
        await GeoLocator().get_geo(proxy)
    upstream.close()
    site.close()
    token = base64.b64encode(f'{username}:{password or ""}'.encode()).decode()
    assert ('geo.example', site_port) in seen or f'Basic {token}\r\n' in seen[0]


@pytest.mark.parametrize(('scheme', 'answer', 'reason'), [
    ('http', b'\x05\xff', 'write socks5:// before the address, this is a SOCKS5 proxy'),
    ('socks5', b'HTTP/1.1 407 No\r\n\r\n', 'write http:// before the address, this is an HTTP proxy'),
    ('http', b'SSH-2.0-OpenSSH\r\n', 'connection broke'),
])
async def test_wrong_scheme_named_in_error(scheme: str, answer: bytes, reason: str):
    """Продавец не сказал, что это SOCKS5: проверка называет настоящий вид прокси и что дописать."""

    async def answer_own(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        """Прокси, который отвечает только на первые байты своего протокола."""
        head = await reader.read(4)
        is_known = head[:1] == b'\x05' if answer[:1] == b'\x05' else head == b'CONN'
        writer.write(answer if is_known or answer.startswith(b'SSH') else b'')
        writer.close()

    server = await asyncio.start_server(answer_own, '127.0.0.1', 0)
    proxy = Proxy(scheme=scheme, host='127.0.0.1', port=server.sockets[0].getsockname()[1])
    check = await GeoLocator().check_proxy(proxy)
    server.close()
    assert check.error == reason


async def test_dead_host_does_not_wait_for_scheme(monkeypatch: pytest.MonkeyPatch):
    """Мёртвый SOCKS5 не принимает соединение: подсказка о типе не держит длинный список по три секунды на строку."""

    async def hang(**_: object):
        await asyncio.sleep(30.0)

    monkeypatch.setattr(asyncio, 'open_connection', hang)
    locator = GeoLocator()
    locator.scheme_connect_s = 0.05
    started_at = monotonic()
    reason = await locator._find_other_scheme(
        proxy=Proxy(scheme='socks5', host='203.0.113.7', port=1080), failure=ExitFailure.DOWN,
    )
    assert reason is None
    assert monotonic() - started_at < locator.scheme_timeout_s


async def test_unknown_name_of_proxy(monkeypatch: pytest.MonkeyPatch):
    """Опечатка в имени HTTP-прокси: он недоступен, а не «connection broke»."""

    async def find_nothing(*options: object, **more: object) -> list:
        """DNS, который не знает имени."""
        raise socket.gaierror(8, 'nodename nor servname provided, or not known')

    monkeypatch.setattr(asyncio.get_running_loop(), 'getaddrinfo', find_nothing)
    check = await GeoLocator().check_proxy(Proxy(scheme='http', host='gate.example', port=8080))
    assert (check.error, check.failure) == ('cannot connect to the proxy', ExitFailure.DOWN)


async def test_socks5_gets_password_and_host_name():
    """Пароль с @ / # ? % доходит до SOCKS5 как есть, имя сайта резолвит сам прокси, как у Chrome."""
    seen = []
    upstream, port = await start_fake_socks5('bob', 'p@ss/w#rd?%41', seen)
    proxy = Proxy(scheme='socks5', host='127.0.0.1', port=port, username='bob', password='p@ss/w#rd?%41')
    with pytest.raises(GeoLookupError):
        await GeoLocator().get_geo(proxy)
    assert ('ipwho.is', 443) in seen
    upstream.close()


async def test_empty_answers_fail_every_source(monkeypatch: pytest.MonkeyPatch):
    """Источники отвечают пустым телом: каждый считается сбоем, проверка падает с понятной причиной."""
    site, site_port = await start_empty_http_server()
    upstream, port = await start_fake_socks5('bob', 'secret', [])
    monkeypatch.setattr(
        'antidetect.geo.GEO_SOURCE_URL_BY_NAME',
        dict.fromkeys(GEO_SOURCE_URL_BY_NAME, f'http://geo.example:{site_port}/'),
    )
    proxy = Proxy(scheme='socks5', host='127.0.0.1', port=port, username='bob', password='secret')
    with pytest.raises(GeoLookupError) as failure:
        await GeoLocator().get_geo(proxy)
    assert str(failure.value) == 'unexpected answer'
    upstream.close()
    site.close()


@pytest.mark.parametrize(
    ('ip', 'country_code', 'is_moved'),
    [
        ('198.51.100.2', 'PL', True),
        ('198.51.100.2', 'DE', False),
        # Два сервиса места спорят об одном адресе: выход тот же.
        ('198.51.100.1', 'PL', False),
    ],
)
def test_exit_moves_with_its_ip(ip: str, country_code: str, is_moved: bool):
    """Другая страна это другой адрес в другой стране, а не другой ответ сервиса о том же адресе."""
    berlin = GeoInfo(ip='198.51.100.1', country_code='DE', timezone='Europe/Berlin')
    geo = GeoInfo(ip=ip, country_code=country_code, timezone='Europe/Warsaw')
    assert geo.is_moved_from(berlin) is is_moved


@pytest.mark.parametrize(('source', 'owner', 'asn', 'network'), [
    ('ipwho.is', {'connection': {'asn': 24940, 'org': 'Hetzner', 'isp': 'Hetzner Online GmbH'}}, 24940, 'Hetzner Online GmbH'),
    ('ipwho.is', {'connection': {'asn': 0, 'org': 'M247 Europe SRL', 'isp': 'M247 Europe SRL'}}, None, None),
    ('ipwho.is', {}, None, None),
    ('ipwho.is', {'connection': None}, None, None),
    ('ipwho.is', {'connection': {'asn': 64500}}, None, None),
    ('ipwho.is', {'connection': {'asn': 64500, 'isp': None}}, None, None),
    ('ipinfo.io', {'org': 'AS14061 DigitalOcean, LLC'}, 14061, 'DigitalOcean, LLC'),
    ('ipinfo.io', {}, None, None),
    ('ipinfo.io', {'org': None}, None, None),
    ('ip-api.com', {'as': 'AS16509 Amazon.com, Inc.'}, 16509, 'Amazon.com, Inc.'),
    ('ip-api.com', {'as': ''}, None, None),
    ('ip-api.com', {'as': None}, None, None),
])
def test_owner_of_network(source: str, owner: dict, asn: int | None, network: str | None):
    """Владелец сети приходит в том же ответе, а без него место прокси всё равно известно."""
    geo = GeoLocator()._parse_geo(source=source, payload=generate_answer(source) | owner)
    assert (geo.ip, geo.city) == ('198.51.100.7', 'Berlin')
    assert (geo.asn, geo.network) == (asn, network)


async def test_silent_proxy_is_not_asked_thrice(monkeypatch: pytest.MonkeyPatch):
    """Прокси принимает соединение и молчит: третий источник ждал бы ещё 15 секунд впустую."""
    asked_urls: list[str] = []

    async def stay_silent(_: GeoLocator, client: object, url: str) -> dict:
        asked_urls.append(url)

        raise TimeoutError

    monkeypatch.setattr(GeoLocator, '_fetch_payload', stay_silent)
    with pytest.raises(GeoLookupError, match='^timed out$'):
        await GeoLocator().get_geo(Proxy(scheme='http', host='127.0.0.1', port=1))
    assert len(asked_urls) == 2


@pytest.mark.parametrize('odd', [
    {'timezone': None},
    {'timezone': 'Europe/Berlin'},
    # Chrome с TZ='' показывает сайту пояс компьютера, с TZ='Foo/Bar' никакого.
    {'timezone': {'id': ''}},
    {'timezone': {'id': 'Foo/Bar'}},
    {'connection': ['AS64500']},
    {'country_code': ''},
    {'latitude': None, 'longitude': None},
    {'latitude': 'north'},
    {'ip': 'unknown'},
    {'success': False},
])
async def test_odd_answer_leads_to_next_source(monkeypatch: pytest.MonkeyPatch, odd: dict):
    """Ответ не той формы не роняет запуск: место говорит следующий источник."""

    async def answer(_: GeoLocator, client: object, url: str) -> dict:
        source = next(name for name, source_url in GEO_SOURCE_URL_BY_NAME.items() if source_url == url)

        return generate_answer(source) | (odd if source == 'ipwho.is' else {})

    monkeypatch.setattr(GeoLocator, '_fetch_payload', answer)
    geo = await GeoLocator().get_geo(Proxy(scheme='http', host='127.0.0.1', port=1))
    assert (geo.source, geo.ip) == ('ipinfo.io', '198.51.100.7')


@pytest.mark.parametrize(('first', 'others', 'ip', 'timezone'), [
    # Debian 13 не знает старых имён поясов, а Chrome знает: прокси работает и там.
    ({'timezone': {'id': 'Foo/Bar'}}, {'timezone': 'Foo/Bar'}, '198.51.100.7', 'Foo/Bar'),
    ({'ip': '2001:db8::7'}, {'timezone': ''}, '2001:db8::7', 'Europe/Berlin'),
    ({'timezone': {'id': ''}}, {'timezone': ''}, '198.51.100.7', ''),
])
async def test_best_of_incomplete_answers(
    monkeypatch: pytest.MonkeyPatch, first: dict, others: dict, ip: str, timezone: str,
):
    """Полного ответа нет ни у кого: остаётся лучший, ответ с поясом нужнее ответа без него."""

    async def answer(_: GeoLocator, client: object, url: str) -> dict:
        source = next(name for name, source_url in GEO_SOURCE_URL_BY_NAME.items() if source_url == url)

        return generate_answer(source) | (first if source == 'ipwho.is' else others)

    monkeypatch.setattr(GeoLocator, '_fetch_payload', answer)
    geo = await GeoLocator().get_geo(Proxy(scheme='http', host='127.0.0.1', port=1))
    assert (geo.ip, geo.timezone) == (ip, timezone)


@pytest.mark.parametrize(('has_ipv4', 'source', 'ip'), [
    (True, 'ipinfo.io', '198.51.100.7'),
    (False, 'ipwho.is', '2001:db8::7'),
])
async def test_ipv4_exit_goes_first(monkeypatch: pytest.MonkeyPatch, has_ipv4: bool, source: str, ip: str):
    """У выхода с обоими адресами приложение показывает IPv4, его видит большинство сайтов."""

    async def answer(_: GeoLocator, client: object, url: str) -> dict:
        name = next(name for name, source_url in GEO_SOURCE_URL_BY_NAME.items() if source_url == url)
        if name == 'ipwho.is':
            return generate_answer(name) | {'ip': '2001:db8::7'}

        if not has_ipv4:
            raise TimeoutError

        return generate_answer(name)

    monkeypatch.setattr(GeoLocator, '_fetch_payload', answer)
    geo = await GeoLocator().get_geo(Proxy(scheme='http', host='127.0.0.1', port=1))
    assert (geo.source, geo.ip) == (source, ip)


@pytest.mark.parametrize(
    ('failure', 'has_ipv6'),
    [
        # Медленный дом не успел ответить: сайт с IPv6 всё равно может увидеть другой адрес.
        (TimeoutError(), True),
        (aiohttp.ClientConnectionError('No route'), False),
    ],
)
async def test_slow_exit_can_have_ipv6(monkeypatch: pytest.MonkeyPatch, failure: Exception, has_ipv6: bool):
    """Выход без IPv6 отвечает отказом, а молчание ничего не доказывает."""
    client = MagicMock()
    client.__aenter__.return_value = client
    client.__aexit__.return_value = False
    client.get.side_effect = failure
    monkeypatch.setattr(GeoLocator, '_generate_session', lambda self, proxy: client)
    assert await GeoLocator().has_ipv6(Proxy(scheme='http', host='203.0.113.7', port=80)) is has_ipv6


@pytest.mark.parametrize(
    ('answers', 'ips', 'missing_count'),
    [
        (['203.0.113.1'] * 6, {'203.0.113.1'}, 0),
        (['203.0.113.1'] * 5 + ['203.0.113.2'], {'203.0.113.1', '203.0.113.2'}, 0),
        # Дом открывает соединения по одному: последние ждут дольше срока шлюза.
        (['203.0.113.1'] * 4 + [None] * 2, {'203.0.113.1'}, 2),
        (['203.0.113.1'] * 5 + [GeoLookupError('no answer')], {'203.0.113.1'}, 1),
        ([None] * 6, set(), 6),
    ],
)
async def test_probe_counts_ips_and_slow_answers(
    monkeypatch: pytest.MonkeyPatch, answers: list, ips: set[str], missing_count: int,
):
    """Шесть соединений разом: какие адреса пришли в срок и скольких ответов нет."""
    left = iter(answers)

    async def answer(self: GeoLocator, proxy: Proxy) -> str:
        found = next(left)
        if found is None:
            await asyncio.sleep(60)
        if isinstance(found, Exception):
            raise found

        return found

    monkeypatch.setattr(GeoLocator, 'get_exit_ip', answer)
    probe = await GeoLocator().probe_exit(Proxy(scheme='http', host='203.0.113.7', port=80), timeout_s=0.05)
    assert (probe.ips, probe.missing_count) == (ips, missing_count)


async def test_probe_names_refusal_of_proxy(monkeypatch: pytest.MonkeyPatch):
    """Прокси отказал всем шести соединениям: причина уходит вверх, а не считается медленным домом."""
    monkeypatch.setattr(GeoLocator, 'get_exit_ip', AsyncMock(side_effect=GeoLookupError('no money')))
    with pytest.raises(GeoLookupError, match='no money'):
        await GeoLocator().probe_exit(Proxy(scheme='http', host='203.0.113.7', port=80), timeout_s=5)


async def test_http_proxy_gets_password_as_is():
    """Пароль с @ / # ? % уходит HTTP-прокси в Proxy-Authorization без искажений."""
    token = base64.b64encode(b'bob:p@ss/w#rd?%41').decode()
    seen = []
    upstream, port = await start_fake_http_proxy(token, seen)
    proxy = Proxy(scheme='http', host='127.0.0.1', port=port, username='bob', password='p@ss/w#rd?%41')
    with pytest.raises(GeoLookupError):
        await GeoLocator().get_geo(proxy)
    assert seen
    assert f'Proxy-Authorization: Basic {token}' in seen[0]
    upstream.close()
