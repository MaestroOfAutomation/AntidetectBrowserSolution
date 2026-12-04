import base64
import socket

import pytest

from antidetect.constants import GEO_SOURCE_URL_BY_NAME
from antidetect.geo import GeoLocator, GeoLookupError
from antidetect.structures import Proxy
from tests.conftest import start_empty_http_server, start_fake_http_proxy, start_fake_socks5


def find_free_port() -> int:
    """Порт, на котором никто не слушает."""
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))

        return probe.getsockname()[1]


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


async def test_socks5_refusal_named_in_error():
    """SOCKS5 не принял пароль: в ошибке его ответ."""
    upstream, port = await start_fake_socks5('bob', 'secret', [])
    proxy = Proxy(scheme='socks5', host='127.0.0.1', port=port, username='bob', password='wrong')
    with pytest.raises(GeoLookupError) as failure:
        await GeoLocator().get_geo(proxy)
    assert str(failure.value) == 'the proxy refused: Username and password authentication failure'
    upstream.close()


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
