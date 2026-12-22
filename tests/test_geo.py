import asyncio
import base64
import socket

import pytest
from loguru import logger

from antidetect.constants import GEO_SOURCE_URL_BY_NAME
from antidetect.geo import GeoLocator, GeoLookupError
from antidetect.structures import GeoInfo, Proxy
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


async def test_refusing_proxy_named_in_error():
    """Прокси отвечает 407: в ошибке его отказ, а не сбои отдельных источников."""
    upstream, port = await start_fake_http_proxy('expected-token', [])
    proxy = Proxy(scheme='http', host='127.0.0.1', port=port, username='bob', password='wrong')
    with pytest.raises(GeoLookupError) as failure:
        await GeoLocator().get_geo(proxy)
    assert str(failure.value) == 'the proxy refused: 407 Proxy Authentication Required'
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
    assert 'the proxy refused: 407' in ''.join(lines)
    assert 'Secret123' not in ''.join(lines)
    assert base64.b64encode(b'bob:Secret123').decode() not in ''.join(lines)


async def test_socks5_refusal_named_in_error():
    """SOCKS5 не принял пароль: в ошибке его ответ."""
    upstream, port = await start_fake_socks5('bob', 'secret', [])
    proxy = Proxy(scheme='socks5', host='127.0.0.1', port=port, username='bob', password='wrong')
    with pytest.raises(GeoLookupError) as failure:
        await GeoLocator().get_geo(proxy)
    assert str(failure.value) == 'the proxy refused: Username and password authentication failure'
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


@pytest.mark.parametrize('odd', [{'timezone': None}, {'timezone': 'Europe/Berlin'}, {'connection': ['AS64500']}])
async def test_odd_answer_leads_to_next_source(monkeypatch: pytest.MonkeyPatch, odd: dict):
    """Ответ не той формы не роняет запуск: место говорит следующий источник."""

    async def answer(_: GeoLocator, client: object, url: str) -> dict:
        source = next(name for name, source_url in GEO_SOURCE_URL_BY_NAME.items() if source_url == url)

        return generate_answer(source) | (odd if source == 'ipwho.is' else {})

    monkeypatch.setattr(GeoLocator, '_fetch_payload', answer)
    geo = await GeoLocator().get_geo(Proxy(scheme='http', host='127.0.0.1', port=1))
    assert (geo.source, geo.ip) == ('ipinfo.io', '198.51.100.7')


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
