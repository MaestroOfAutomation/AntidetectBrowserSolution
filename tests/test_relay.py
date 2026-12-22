import asyncio
import base64
import gc
import socket
import struct
import sys
import warnings

import pytest

from antidetect.relay import SocksRelay
from antidetect.structures import Proxy
from tests.conftest import start_echo_server, start_fake_http_proxy, start_fake_socks5, start_server


async def connect_through_relay(
    relay_url: str,
    host: str,
    port: int,
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter, int]:
    """Подключается к ретранслятору как Chrome: SOCKS5 без пароля, адрес доменом."""
    relay_port = int(relay_url.rsplit(':', 1)[1])
    reader, writer = await asyncio.open_connection('127.0.0.1', relay_port)
    writer.write(b'\x05\x01\x00')
    assert await reader.readexactly(2) == b'\x05\x00'
    encoded = host.encode()
    writer.write(b'\x05\x01\x00\x03' + bytes([len(encoded)]) + encoded + struct.pack('!H', port))
    reply = await reader.readexactly(10)

    return reader, writer, reply[1]


async def test_relay_logs_in_to_socks5_upstream():
    """Ретранслятор входит в SOCKS5 прокси по логину и паролю, Chrome пароль не нужен."""
    echo, echo_port = await start_echo_server()
    seen: list = []
    upstream, upstream_port = await start_fake_socks5('alice', 's3cret', seen)
    relay = SocksRelay(Proxy(scheme='socks5', host='127.0.0.1', port=upstream_port, username='alice', password='s3cret'))
    url = await relay.start()
    reader, writer, status = await connect_through_relay(url, 'localhost', echo_port)
    assert status == 0
    writer.write(b'ping')
    assert await reader.readexactly(9) == b'echo:ping'
    assert seen == [('localhost', echo_port)]
    writer.close()
    await relay.stop()
    upstream.close()
    echo.close()


async def test_relay_reports_wrong_socks5_password():
    """Неверный пароль прокси приходит в Chrome отказом SOCKS, а не зависанием."""
    echo, echo_port = await start_echo_server()
    upstream, upstream_port = await start_fake_socks5('alice', 's3cret', [])
    relay = SocksRelay(Proxy(scheme='socks5', host='127.0.0.1', port=upstream_port, username='alice', password='wrong'))
    url = await relay.start()
    _, writer, status = await connect_through_relay(url, 'localhost', echo_port)
    assert status != 0
    writer.close()
    await relay.stop()
    upstream.close()
    echo.close()


async def test_relay_logs_in_to_http_upstream():
    """HTTP прокси с паролем получает CONNECT с Basic-авторизацией."""
    echo, echo_port = await start_echo_server()
    seen: list = []
    token = base64.b64encode(b'bob:pw').decode()
    upstream, upstream_port = await start_fake_http_proxy(token, seen)
    relay = SocksRelay(Proxy(scheme='http', host='127.0.0.1', port=upstream_port, username='bob', password='pw'))
    url = await relay.start()
    reader, writer, status = await connect_through_relay(url, 'localhost', echo_port)
    assert status == 0
    writer.write(b'hi')
    assert await reader.readexactly(7) == b'echo:hi'
    assert seen[0].startswith(f'CONNECT localhost:{echo_port} HTTP/1.1')
    writer.close()
    await relay.stop()
    upstream.close()
    echo.close()


async def test_relay_closes_upstream_after_refusal():
    """Прокси отказал в туннеле: ретранслятор сам закрывает соединение с ним, не оставляя его сборщику мусора."""
    closed = asyncio.Event()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        await reader.readuntil(b'\r\n\r\n')
        writer.write(b'HTTP/1.1 502 Bad Gateway\r\n\r\n')
        await writer.drain()
        await reader.read()
        writer.close()
        closed.set()

    upstream, upstream_port = await start_server(handle)
    relay = SocksRelay(Proxy(scheme='http', host='127.0.0.1', port=upstream_port, username='bob', password='pw'))
    url = await relay.start()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always', ResourceWarning)
        _, writer, status = await connect_through_relay(url, 'localhost', 9)
        await asyncio.wait_for(closed.wait(), 2)
        gc.collect()
    assert status != 0
    assert [str(warning.message) for warning in caught if warning.category is ResourceWarning] == []
    writer.close()
    await relay.stop()
    upstream.close()


async def start_udp_answering_socks5(reply: int) -> tuple[asyncio.Server, int]:
    """SOCKS5 прокси с паролем, который отвечает на UDP ASSOCIATE кодом reply."""

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        _, count = await reader.readexactly(2)
        await reader.readexactly(count)
        writer.write(b'\x05\x02')
        await reader.readexactly(1)
        await reader.readexactly((await reader.readexactly(1))[0])
        await reader.readexactly((await reader.readexactly(1))[0])
        writer.write(b'\x01\x00')
        assert (await reader.readexactly(10))[:2] == b'\x05\x03'
        writer.write(bytes([5, reply, 0, 1]) + bytes(6))
        await writer.drain()
        await reader.read()

    return await start_server(handle)


async def test_udp_check_follows_proxy_answer():
    """Проверка UDP узнаёт, открывает ли SOCKS5 прокси ретранслятор UDP для WebRTC abs."""
    for reply, expected in ((0, True), (7, False)):
        server, port = await start_udp_answering_socks5(reply)
        proxy = Proxy(scheme='socks5', host='127.0.0.1', port=port, username='alice', password='s3cret')
        assert await SocksRelay(proxy).check_udp() is expected
        server.close()
    http = Proxy(scheme='http', host='127.0.0.1', port=1, username='alice', password='s3cret')
    assert await SocksRelay(http).check_udp() is False


async def ask_relay(relay: SocksRelay, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """Просит у ретранслятора туннель и не ждёт ответа."""
    reader, writer = await asyncio.open_connection('127.0.0.1', relay.server.sockets[0].getsockname()[1])
    writer.write(b'\x05\x01\x00\x05\x01\x00\x01\x7f\x00\x00\x01' + struct.pack('!H', port))

    return reader, writer


@pytest.mark.parametrize('proxy_kind', ['silent', 'idle', 'stalled'])
async def test_stop_ends_open_tunnels(monkeypatch: pytest.MonkeyPatch, proxy_kind: str):
    """Прокси не дозвонился до сайта, соединение простаивает или не берёт данные: stop() не ждёт и ничего не оставляет."""
    asked = asyncio.Event()
    upstream_writers: list[asyncio.StreamWriter] = []

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        await reader.readuntil(b'\r\n\r\n')
        if proxy_kind != 'silent':
            writer.write(b'HTTP/1.1 200 Connection established\r\n\r\n')
        if proxy_kind == 'stalled':
            writer.transport.pause_reading()
        asked.set()
        await asyncio.sleep(60.0)

    async def connect(host: str, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        reader, writer = await open_connection(host, port)
        if port == upstream_port:
            upstream_writers.append(writer)

        return reader, writer

    _, upstream_port = await start_server(handle)
    open_connection = asyncio.open_connection
    monkeypatch.setattr(asyncio, 'open_connection', connect)
    relay = SocksRelay(Proxy(scheme='http', host='127.0.0.1', port=upstream_port))
    await relay.start()
    before = asyncio.all_tasks()
    reader, writer = await ask_relay(relay, port=443)
    await asked.wait()
    if proxy_kind != 'silent':
        await reader.readexactly(12)
    if proxy_kind == 'stalled':
        writer.write(bytes(20_000_000))
        await asyncio.sleep(0.2)
    await asyncio.wait_for(relay.stop(), 1.0)
    left = [task for task in asyncio.all_tasks() - before if 'SocksRelay' in repr(task)]
    assert not left
    transport = upstream_writers[0].transport
    assert (transport.is_closing(), transport.get_write_buffer_size()) == (True, 0)


async def test_stop_with_proxy_answer_ends_tunnel(monkeypatch: pytest.MonkeyPatch):
    """Остановка пришла вместе с ответом прокси: stop() не ждёт, пока браузер сам закроет соединение."""
    answered = asyncio.Event()
    request_tunnel = SocksRelay._request_http_tunnel

    async def request(self: SocksRelay, **options: object):
        await request_tunnel(self, **options)
        answered.set()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        await reader.readuntil(b'\r\n\r\n')
        writer.write(b'HTTP/1.1 200 Connection established\r\n\r\n')
        await asyncio.sleep(60.0)

    monkeypatch.setattr(SocksRelay, '_request_http_tunnel', request)
    _, upstream_port = await start_server(handle)
    relay = SocksRelay(Proxy(scheme='http', host='127.0.0.1', port=upstream_port))
    await relay.start()
    _, writer = await ask_relay(relay, port=443)
    await answered.wait()
    await asyncio.wait_for(relay.stop(), 1.0)
    writer.close()


async def test_dropped_request_closes_upstream():
    """Браузер оборвал соединение, пока прокси дозванивался: соединение с прокси не остаётся открытым."""
    asked, dropped, closed = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        await reader.readuntil(b'\r\n\r\n')
        asked.set()
        await dropped.wait()
        writer.write(b'HTTP/1.1 200 Connection established\r\n\r\n')
        assert await reader.read() == b''
        closed.set()

    _, upstream_port = await start_server(handle)
    relay = SocksRelay(Proxy(scheme='http', host='127.0.0.1', port=upstream_port))
    await relay.start()
    _, writer = await ask_relay(relay, port=443)
    await asked.wait()
    writer.get_extra_info('socket').setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack('ii', 1, 0))
    writer.close()
    await asyncio.sleep(0.1)
    dropped.set()
    await asyncio.wait_for(closed.wait(), 1.0)
    await relay.stop()


@pytest.mark.skipif(sys.platform == 'win32', reason='Windows has no such limit')
async def test_page_with_many_connections_on_macos():
    """macOS даёт приложению 256 файлов: сотня соединений страницы всё равно открывается."""
    import resource

    echo, echo_port = await start_echo_server()
    upstream, upstream_port = await start_fake_socks5('alice', 's3cret', [])
    relay = SocksRelay(Proxy(scheme='socks5', host='127.0.0.1', port=upstream_port, username='alice', password='s3cret'))
    limits = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (256, limits[1]))
    try:
        url = await relay.start()
        tunnels = await asyncio.gather(*(connect_through_relay(url, 'localhost', echo_port) for _ in range(100)))
        assert [status for _, _, status in tunnels] == [0] * 100
        for _, writer, _ in tunnels:
            writer.close()
        await relay.stop()

    finally:
        resource.setrlimit(resource.RLIMIT_NOFILE, limits)
        upstream.close()
        echo.close()
