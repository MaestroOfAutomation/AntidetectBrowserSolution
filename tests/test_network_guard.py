import asyncio
import socket

import aiohttp
import pytest

from antidetect.geo import GeoLocator
from antidetect.structures import Proxy
from tests.conftest import NetworkGuard


async def open_socket():
    """Соединение по адресу без поиска имени."""
    await asyncio.open_connection('203.0.113.7', 80)


async def fetch_page():
    """Запрос aiohttp по имени."""
    async with aiohttp.ClientSession() as client:
        await client.get('http://proxy.example/')


async def check_http_proxy():
    """Проверка прокси: отказ сети приложение превращает в обычный ответ «не работает»."""
    await GeoLocator().check_proxy(Proxy(scheme='http', host='gate.proxy.example', port=7000))


async def check_socks_proxy():
    """То же для SOCKS5: у него своё соединение."""
    await GeoLocator().check_proxy(Proxy(scheme='socks5', host='gate.proxy.example', port=7000))


async def send_datagram():
    """UDP, как у проверки WebRTC через прокси."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
        sender.sendto(b'ping', ('203.0.113.7', 53))


@pytest.mark.parametrize(
    'go_out',
    [open_socket, fetch_page, check_http_proxy, check_socks_proxy, send_datagram],
)
async def test_way_out_is_closed(network_guard: NetworkGuard, go_out):
    """Любой выход в сеть остановлен и записан, даже когда приложение проглотило отказ."""
    try:
        await go_out()

    except (OSError, aiohttp.ClientError):
        pass
    assert network_guard.attempts
    network_guard.attempts.clear()


async def test_own_computer_is_open(network_guard: NetworkGuard):
    """Сервер самого теста на 127.0.0.1 и localhost доступен."""
    server = await asyncio.start_server(lambda _, writer: writer.close(), '127.0.0.1', 0)
    port = server.sockets[0].getsockname()[1]
    for host in ('127.0.0.1', 'localhost'):
        _, writer = await asyncio.open_connection(host, port)
        writer.close()
    server.close()
    assert not network_guard.attempts
