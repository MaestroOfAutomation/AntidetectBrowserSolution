import asyncio
import base64
import gc
import socket
import struct
import sys
import warnings
from asyncio.proactor_events import _ProactorBasePipeTransport
from collections.abc import Callable, Coroutine
from contextlib import suppress
from ipaddress import ip_address
from unittest.mock import AsyncMock, Mock

import pytest
from loguru import logger

from antidetect.constants import CHECK_PROXY, SOCKS_REPLY_FAILURE, STUN_SERVERS
from antidetect.relay import RelayProtocol, SocksRelay, TunnelQueue
from antidetect.structures import Proxy
from tests.conftest import start_echo_server, start_fake_http_proxy, start_fake_socks5, start_server

if sys.platform != 'win32':
    import uvloop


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


@pytest.mark.parametrize('proxy_host', ['127.0.0.1', 'localhost'])
async def test_relay_logs_in_to_socks5_upstream(proxy_host: str):
    """Ретранслятор входит в SOCKS5 прокси по логину и паролю, Chrome пароль не нужен."""
    echo, echo_port = await start_echo_server()
    seen: list = []
    upstream, upstream_port = await start_fake_socks5('alice', 's3cret', seen)
    relay = SocksRelay(Proxy(scheme='socks5', host=proxy_host, port=upstream_port, username='alice', password='s3cret'))
    url = await relay.start()
    reader, writer, status = await connect_through_relay(url, 'shop.example', echo_port)
    assert status == 0
    writer.write(b'ping')
    assert await reader.readexactly(9) == b'echo:ping'
    assert seen == [('shop.example', echo_port)]
    writer.close()
    await relay.stop()
    upstream.close()
    echo.close()


async def test_relay_reports_wrong_socks5_password():
    """Неверный пароль прокси приходит в Chrome отказом SOCKS, а не зависанием."""
    echo, echo_port = await start_echo_server()
    upstream, upstream_port = await start_fake_socks5('alice', 's3cret', [])
    relay = SocksRelay(Proxy(scheme='socks5', host='127.0.0.1', port=upstream_port, username='alice', password='wrong'))
    relay.on_doubt = Mock()
    url = await relay.start()
    _, writer, status = await connect_through_relay(url, 'shop.example', echo_port)
    assert status != 0
    relay.on_doubt.assert_called_once_with()
    writer.close()
    await relay.stop()
    upstream.close()
    echo.close()


@pytest.mark.parametrize('proxy_host', ['127.0.0.1', 'localhost'])
async def test_relay_logs_in_to_http_upstream(proxy_host: str):
    """HTTP прокси с паролем получает CONNECT с Basic-авторизацией."""
    echo, echo_port = await start_echo_server()
    seen: list = []
    token = base64.b64encode(b'bob:pw').decode()
    upstream, upstream_port = await start_fake_http_proxy(token, seen)
    relay = SocksRelay(Proxy(scheme='http', host=proxy_host, port=upstream_port, username='bob', password='pw'))
    url = await relay.start()
    reader, writer, status = await connect_through_relay(url, 'shop.example', echo_port)
    assert status == 0
    writer.write(b'hi')
    assert await reader.readexactly(7) == b'echo:hi'
    assert seen[0].startswith(f'CONNECT shop.example:{echo_port} HTTP/1.1')
    writer.close()
    await relay.stop()
    upstream.close()
    echo.close()


@pytest.mark.parametrize('scheme', ['http', 'socks5'])
@pytest.mark.parametrize('host', ['xn--e1afmkfd.xn--p1ai', 'xn--strae-oqa.de'])
async def test_relay_keeps_name_of_browser(scheme: str, host: str):
    """Имя с нелатинскими буквами (пример.рф, straße.de) доходит до прокси таким, каким его назвал браузер."""
    echo, echo_port = await start_echo_server()
    seen: list = []
    if scheme == 'http':
        upstream, upstream_port = await start_fake_http_proxy(base64.b64encode(b'bob:pw').decode(), seen)
    else:
        upstream, upstream_port = await start_fake_socks5('bob', 'pw', seen)
    relay = SocksRelay(Proxy(scheme=scheme, host='127.0.0.1', port=upstream_port, username='bob', password='pw'))
    url = await relay.start()
    _, writer, status = await connect_through_relay(url, host, echo_port)
    assert status == 0
    asked = seen[0].split()[1] if scheme == 'http' else ':'.join(map(str, seen[0]))
    assert asked == f'{host}:{echo_port}'
    writer.close()
    await relay.stop()
    upstream.close()
    echo.close()


@pytest.mark.skipif(sys.platform == 'win32', reason='uvloop does not run on Windows')
@pytest.mark.parametrize('proxy_host', ['127.0.0.1', 'localhost'])
@pytest.mark.parametrize('open_site', [test_relay_logs_in_to_socks5_upstream, test_relay_logs_in_to_http_upstream])
def test_relay_works_on_loop_of_app(open_site: Callable[[str], Coroutine[None, None, None]], proxy_host: str):
    """Окно и API живут на uvloop, а тесты на asyncio: сайт за прокси с паролем открывается и там."""
    uvloop.run(open_site(proxy_host))


async def check_keep_alive(proxy_host: str):
    """Система сама проверяет тихое соединение с прокси через 45 секунд, как у Chrome."""
    server, port = await start_echo_server()
    relay = SocksRelay(Proxy(scheme='http', host=proxy_host, port=port))
    _, writer = await relay._reach_proxy()
    connection = writer.get_extra_info('socket')
    assert connection.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE)
    option = socket.TCP_KEEPALIVE if sys.platform == 'darwin' else socket.TCP_KEEPIDLE
    assert connection.getsockopt(socket.IPPROTO_TCP, option) == 45
    writer.close()
    server.close()


@pytest.mark.parametrize('proxy_host', ['127.0.0.1', 'localhost'])
async def test_quiet_tunnel_is_kept_alive(proxy_host: str):
    """Тихая вкладка: роутер забывал соединение без проверок, и страница ждала ответа вечно."""
    await check_keep_alive(proxy_host)


async def test_old_windows_has_no_idle_option(monkeypatch: pytest.MonkeyPatch):
    """Windows Server 2016: Python убирает TCP_KEEPIDLE из socket, соединение с прокси открывается и без него."""
    monkeypatch.setattr(sys, 'platform', 'win32')
    monkeypatch.delattr(socket, 'TCP_KEEPIDLE', raising=False)
    with socket.socket() as connection:
        SocksRelay._keep_alive(connection)
        assert connection.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE)


@pytest.mark.skipif(sys.platform == 'win32', reason='uvloop does not run on Windows')
@pytest.mark.parametrize('proxy_host', ['127.0.0.1', 'localhost'])
def test_quiet_tunnel_on_loop_of_app(proxy_host: str):
    """То же на цикле событий, с которым живёт окно."""
    uvloop.run(check_keep_alive(proxy_host))


@pytest.mark.parametrize(('upstream', 'level'), [
    (CHECK_PROXY, 'DEBUG'),
    (Proxy(scheme='http', host='127.0.0.1', port=1, username='bob', password='pw'), 'WARNING'),
])
async def test_closed_proxy_of_check_is_no_warning(upstream: Proxy, level: str):
    """Копия для «Check» и cookies нарочно без сети: удачный экспорт печатал пять предупреждений о прокси."""
    levels: list[str] = []
    logger.enable('antidetect')
    sink_id = logger.add(lambda message: levels.append(message.record['level'].name), level='DEBUG')
    relay = SocksRelay(upstream)
    _, writer, status = await connect_through_relay(await relay.start(), 'example.com', 443)
    logger.remove(sink_id)
    logger.disable('antidetect')
    assert (status, levels) == (SOCKS_REPLY_FAILURE, [level])
    writer.close()
    await relay.stop()


async def test_copy_without_network_asks_no_proxy(monkeypatch: pytest.MonkeyPatch):
    """Windows отвечает «порт закрыт» через 2 с: браузер копии закрывался раньше, и импорт печатал трассировку asyncio."""
    monkeypatch.setattr(SocksRelay, '_reach_proxy', lambda relay: asyncio.sleep(30))
    relay = SocksRelay(CHECK_PROXY)
    _, writer, status = await asyncio.wait_for(connect_through_relay(await relay.start(), 'example.com', 443), 5)
    assert status == SOCKS_REPLY_FAILURE
    writer.close()
    await relay.stop()


@pytest.mark.parametrize('error', [None, ConnectionResetError(10054, 'reset')])
async def test_reset_socket_is_closed_on_windows(monkeypatch: pytest.MonkeyPatch, error: Exception | None):
    """Windows: shutdown() сброшенного соединения бросал ошибку, в консоли была трассировка, а закрытие профиля длилось на 2 с дольше."""
    monkeypatch.setattr(sys, 'platform', 'win32')
    connection, server = Mock(), Mock()
    connection.fileno.side_effect = lambda: -1 if connection.close.called else 5
    connection.shutdown.side_effect = ConnectionResetError(10054, 'reset')
    protocol = RelayProtocol(asyncio.StreamReader())
    transport = Mock(_sock=connection, _protocol=protocol, _server=server, _called_connection_lost=False)
    protocol.connection_made(transport)
    # Настоящий код asyncio для Windows, он есть и на других системах.
    _ProactorBasePipeTransport._call_connection_lost(transport, error)
    assert (connection.shutdown.call_count, transport._called_connection_lost) == (1, True)
    assert server._detach.call_count == 1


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
    # Мусор прошлых тестов сборщик уносит раньше.
    gc.collect()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always', ResourceWarning)
        _, writer, status = await connect_through_relay(url, 'shop.example', 9)
        await asyncio.wait_for(closed.wait(), 2)
        gc.collect()
    assert status != 0
    assert [str(warning.message) for warning in caught if warning.category is ResourceWarning] == []
    writer.close()
    await relay.stop()
    upstream.close()


async def start_udp_answering_socks5(reply: int | None, relay_port: int = 0) -> tuple[asyncio.Server, int]:
    """SOCKS5 прокси с паролем: на UDP ASSOCIATE отвечает кодом reply и адресом 0.0.0.0, а без кода закрывает соединение."""

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        _, count = await reader.readexactly(2)
        await reader.readexactly(count)
        writer.write(b'\x05\x02')
        await reader.readexactly(1)
        await reader.readexactly((await reader.readexactly(1))[0])
        await reader.readexactly((await reader.readexactly(1))[0])
        writer.write(b'\x01\x00')
        assert (await reader.readexactly(10))[:2] == b'\x05\x03'
        if reply is not None:
            writer.write(bytes([5, reply, 0, 1]) + bytes(4) + struct.pack('!H', relay_port))
            await writer.drain()
            await reader.read()
        writer.close()

    return await start_server(handle)


class StunRelay(asyncio.DatagramProtocol):
    """Ретранслятор UDP прокси с серверами STUN за ним: первые вопросы теряет, потом называет IP выхода."""

    def __init__(self, exit_ip: str, lost_count: int):
        self.exit_ip = ip_address(exit_ip)
        self.lost_count = lost_count
        self.asked: list[str] = []

    def connection_made(self, transport: asyncio.DatagramTransport):
        """Запоминает, через что отвечать."""
        self.transport = transport

    def datagram_received(self, datagram: bytes, address: tuple[str, int]):
        """Отвечает, как coturn: сначала поле с именем программы, потом адрес под маской."""
        assert datagram[:4] == b'\x00\x00\x00\x03'
        head_size = 5 + datagram[4] + 2
        self.asked.append(datagram[5:head_size - 2].decode())
        if len(self.asked) <= self.lost_count:
            return

        question = datagram[head_size:]
        assert question[:8] == b'\x00\x01\x00\x00\x21\x12\xa4\x42'
        mask = question[4:]
        masked_ip = bytes(byte ^ key for byte, key in zip(self.exit_ip.packed, mask, strict=False))
        fields = b'\x80\x22\x00\x03abc\x00' + struct.pack('!HHHH', 0x20, 4 + len(masked_ip), 1, 0) + masked_ip
        self.transport.sendto(datagram[:head_size] + struct.pack('!HH', 0x101, len(fields)) + mask + fields, address)


async def check_udp(exit_ip: str, lost_count: int) -> tuple[str | None, list[str]]:
    """Спрашивает прокси с UDP: какой IP видят сайты и до каких серверов дошли вопросы."""
    transport, stun = await asyncio.get_running_loop().create_datagram_endpoint(
        lambda: StunRelay(exit_ip=exit_ip, lost_count=lost_count),
        local_addr=('127.0.0.1', 0),
    )
    server, port = await start_udp_answering_socks5(reply=0, relay_port=transport.get_extra_info('sockname')[1])
    relay = SocksRelay(Proxy(scheme='socks5', host='127.0.0.1', port=port, username='alice', password='s3cret'))
    relay.stun_interval_s = 0.05
    await relay.check_udp()
    server.close()
    transport.close()

    assert not relay.refuses_udp

    return relay.udp_exit_ip, stun.asked


async def check_udp_exits():
    """IP выхода приходит по IPv4, по IPv6 и после потерянных вопросов. Прокси, который всё теряет, IP не называет."""
    servers = [name for name, _ in STUN_SERVERS]
    assert await check_udp(exit_ip='203.0.113.7', lost_count=0) == ('203.0.113.7', servers)
    assert await check_udp(exit_ip='2001:db8::7', lost_count=0) == ('2001:db8::7', servers)
    assert await check_udp(exit_ip='203.0.113.7', lost_count=2) == ('203.0.113.7', servers * 2)
    assert await check_udp(exit_ip='203.0.113.7', lost_count=99) == (None, servers * 4)


async def test_udp_exit_ip_comes_from_stun():
    """Каким IP сайты видят UDP прокси, говорит сервер STUN: его имя ищет прокси, а не этот компьютер."""
    await check_udp_exits()


@pytest.mark.skipif(sys.platform == 'win32', reason='uvloop does not run on Windows')
def test_udp_exit_ip_on_loop_of_app():
    """Окно и API живут на uvloop: IP выхода по UDP узнаётся и там."""
    uvloop.run(check_udp_exits())


@pytest.mark.parametrize(('reply', 'refuses_udp'), [
    (7, True),
    # Соединение закрыто вместо ответа.
    (None, True),
    # Ретранслятор открыт, а его порт UDP закрыт: Windows отвечает на это ошибкой сокета.
    (0, False),
])
async def test_proxy_without_udp(unused_udp_port: int, reply: int | None, refuses_udp: bool):
    """Отказ прокси отличается от молчания: после отказа ABS спросит прокси сам и тоже получит отказ."""
    server, port = await start_udp_answering_socks5(reply=reply, relay_port=unused_udp_port)
    relay = SocksRelay(Proxy(scheme='socks5', host='127.0.0.1', port=port, username='alice', password='s3cret'))
    relay.stun_interval_s = 0.05
    await relay.check_udp()
    server.close()
    assert (relay.refuses_udp, relay.udp_exit_ip) == (refuses_udp, None)


async def test_unreachable_proxy_refuses_nothing(unused_tcp_port: int):
    """Прокси не пустил к себе: про его UDP ничего не известно, и запуск не падает."""
    relay = SocksRelay(Proxy(scheme='socks5', host='127.0.0.1', port=unused_tcp_port))
    await relay.check_udp()
    assert (relay.refuses_udp, relay.udp_exit_ip) == (False, None)


async def ask_relay(relay: SocksRelay, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """Просит у ретранслятора туннель и не ждёт ответа."""
    reader, writer = await asyncio.open_connection('127.0.0.1', relay.server.sockets[0].getsockname()[1])
    writer.write(b'\x05\x01\x00\x05\x01\x00\x01\xcb\x00\x71\x07' + struct.pack('!H', port))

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

    async def connect(self: SocksRelay) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        reader, writer = await connect_proxy(self)
        upstream_writers.append(writer)

        return reader, writer

    _, upstream_port = await start_server(handle)
    connect_proxy = SocksRelay._connect_proxy
    monkeypatch.setattr(SocksRelay, '_connect_proxy', connect)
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
        tunnels = await asyncio.gather(*(connect_through_relay(url, 'shop.example', echo_port) for _ in range(100)))
        assert [status for _, _, status in tunnels] == [0] * 100
        for _, writer, _ in tunnels:
            writer.close()
        await relay.stop()

    finally:
        resource.setrlimit(resource.RLIMIT_NOFILE, limits)
        upstream.close()
        echo.close()


SOCKS_YES = b'\x05\x00\x05\x00\x00\x01' + bytes(6)
SOCKS_NO = b'\x05\x00\x05\x01\x00\x01' + bytes(6)
TLS_HELLO = b'\x16\x03\x01\x00\x05hello'
TLS_ANSWER = b'\x16\x03\x03\x00\x05world'
GREETINGS: set[asyncio.Task] = set()


class FakeHome:
    """Прокси, который отвечает на CONNECT сразу, а сайты за ним тогда, когда скажет тест."""

    def __init__(self, accept_delays_s: tuple[float, ...] = ()):
        self.accept_delays_s = accept_delays_s  # столько первые CONNECT ждут согласия, остальные нисколько
        self.asked_count = 0
        self.waiting: list[asyncio.StreamWriter] = []
        self.received: list[bytes] = []

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        """Подтверждает туннель и держит его, пока его не закроют."""
        await reader.readuntil(b'\r\n\r\n')
        delays_s = self.accept_delays_s[self.asked_count:]
        self.asked_count += 1
        with suppress(TimeoutError):
            async with asyncio.timeout(delays_s[0] if delays_s else 0.0):
                self.received.append(await reader.read())
                return

        writer.write(b'HTTP/1.1 200 Connection established\r\n\r\n')
        self.waiting.append(writer)
        self.received.append(await reader.read())

    async def start(self, keeps_ip: bool = True) -> SocksRelay:
        """Запускает прокси и ретранслятор к нему."""
        _, port = await start_server(self.handle)
        relay = SocksRelay(Proxy(scheme='http', host='127.0.0.1', port=port), keeps_ip=keeps_ip)
        await relay.start()

        return relay

    async def wait_tunnels(self) -> int:
        """Ждёт, пока новые туннели перестанут приходить, и возвращает их число."""
        count = 0
        while not count or count != len(self.waiting):
            count = len(self.waiting)
            await asyncio.sleep(0.05)

        return count

    def answer(self):
        """Сайты отвечают всем, кто ждёт."""
        for writer in self.waiting:
            writer.write(TLS_ANSWER)
        self.waiting = []


async def greet_site(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
    """Здоровается с сайтом, как Chrome: только после согласия ретранслятора."""
    with suppress(asyncio.IncompleteReadError, ConnectionError):
        await reader.readexactly(len(SOCKS_YES))
        writer.write(TLS_HELLO)


async def ask_sites(relay: SocksRelay, count: int, port: int = 443) -> list[asyncio.StreamWriter]:
    """Просит у ретранслятора много сайтов разом, как страница."""
    streams = await asyncio.gather(*(ask_relay(relay, port=port) for _ in range(count)))
    for reader, writer in streams:
        greeting = asyncio.create_task(greet_site(reader, writer))
        GREETINGS.add(greeting)
        greeting.add_done_callback(GREETINGS.discard)

    return [writer for _, writer in streams]


@pytest.mark.parametrize(('keeps_ip', 'is_slow', 'port', 'waves'), [
    # Дом отвечает с задержкой: лишние соединения шлюз отдал бы другому дому.
    (True, True, 443, [8, 4, 4, 4]),
    (True, True, 80, [8, 4, 4, 4]),
    # Дом отвечает сразу: очередь растёт до 32, больше Chrome и сам не откроет.
    (True, False, 443, [8, 16, 32, 32, 12]),
    # Прокси без сессии открывает всё сразу.
    (False, False, 443, [100]),
])
async def test_session_opens_sites_by_queue(keeps_ip: bool, is_slow: bool, port: int, waves: list[int]):
    """Страница просит много сайтов разом: сколько из них одновременно ждут ответа через один дом."""
    home = FakeHome()
    relay = await home.start(keeps_ip=keeps_ip)
    if keeps_ip:
        relay.queue.max_delay_s = -10.0 if is_slow else 10.0
        relay.queue.slow_answer_s = 0.0
    writers = await ask_sites(relay, count=sum(waves), port=port)
    seen: list[int] = []
    async with asyncio.timeout(10.0):
        while sum(seen) < sum(waves):
            seen.append(await home.wait_tunnels())
            home.answer()
    assert seen == waves
    if keeps_ip:
        assert relay.queue.best_answer_s < 10.0
    for writer in writers:
        writer.close()
    await relay.stop()


@pytest.mark.parametrize(('is_full', 'answers_s', 'size'), [
    (True, [0.1] * 4, 12),
    (True, [0.1] * 40, 32),
    # Дом далеко: 1,2 с для него обычное время.
    (True, [1.2, 1.3, 1.6], 11),
    # Далёкий сайт отвечает позже близкого, дом тут ни при чём.
    (True, [0.1] + [0.7] * 20, 9),
    # Сайты ждут друг друга.
    (True, [0.1, 1.1, 1.3, 1.5], 6),
    (True, [0.1] + [2.0] * 20, 4),
    # Сайты открываются по одному: сколько дом потянет разом, это не говорит.
    (False, [0.1] * 40, 8),
])
async def test_queue_follows_delay_of_home(is_full: bool, answers_s: list[float], size: int):
    """Очередь растёт, пока дом отвечает как в лучший раз, и сжимается, когда ответы ждут друг друга."""
    queue = TunnelQueue()
    for answer_s in answers_s:
        if not is_full:
            await queue.places.acquire()
        while is_full and not queue.places.locked():
            await queue.places.acquire()
        queue.take_answer(answer_s)
    assert queue.size == size


@pytest.mark.parametrize('ending', ['silent site', 'closed tab', 'dead proxy', 'answer and end'])
async def test_ended_tunnel_frees_one_place(ending: str):
    """Сайт молчит, вкладку закрыли, прокси пропал или соединение кончилось: место достаётся следующему, и только одно."""
    home = FakeHome()
    relay = await home.start()
    relay.queue.max_size = 8
    relay.answer_timeout_s = 0.2 if ending == 'silent site' else 60.0
    proxy = relay.upstream
    if ending == 'dead proxy':
        relay.upstream = proxy._replace(port=1)
    writers = await ask_sites(relay, count=8)
    if ending != 'dead proxy':
        assert await home.wait_tunnels() == 8
    if ending == 'answer and end':
        for _ in range(2):
            for writer in home.waiting:
                writer.write(TLS_ANSWER)
            await asyncio.sleep(0.05)
    if ending in {'closed tab', 'answer and end'}:
        for writer in writers:
            writer.close()
    if ending != 'silent site':
        while relay.tunnels:
            await asyncio.sleep(0.01)
    relay.upstream = proxy
    relay.answer_timeout_s = 60.0
    home.waiting = []
    async with asyncio.timeout(5.0):
        writers += await ask_sites(relay, count=20)
        await asyncio.sleep(0.3)
        assert await home.wait_tunnels() == 8
    for writer in writers:
        writer.close()
    await relay.stop()


async def test_closed_tab_leaves_the_queue():
    """Вкладку закрыли, пока её соединения ждали очереди: к прокси за ними никто не идёт."""
    home = FakeHome()
    relay = await home.start()
    writers = await ask_sites(relay, count=20)
    assert await home.wait_tunnels() == 8
    home.waiting = []
    for writer in writers:
        writer.close()
    async with asyncio.timeout(5.0):
        writers = await ask_sites(relay, count=1)
        assert await home.wait_tunnels() == 1
    writers[0].close()
    await relay.stop()


@pytest.mark.parametrize(('best_answer_s', 'silent', 'opened'), [
    # Дом не успел открыть сайт: шлюз отдал бы соединение другому дому, поэтому оно открывается заново.
    (0.01, 1, 2),
    (0.01, 2, 3),
    # Дом далеко, для него это обычное время.
    (1.0, 1, 1),
])
async def test_waiting_tunnel_opens_again(best_answer_s: float, silent: int, opened: int):
    """Сайт молчит почти столько, сколько ждёт шлюз: браузер этого не видит, а сайт получает то же приветствие."""
    home = FakeHome()
    relay = await home.start()
    relay.reroute_after_s = 0.2
    relay.queue.best_answer_s = best_answer_s
    reader, writer = await ask_relay(relay, port=443)
    writer.write(TLS_HELLO)
    async with asyncio.timeout(5.0):
        while len(home.waiting) < opened:
            await asyncio.sleep(0.01)
        if silent >= opened:
            await asyncio.sleep(0.5)
        assert len(home.waiting) == opened
        home.waiting[-1].write(TLS_ANSWER)
        assert await reader.readexactly(len(SOCKS_YES + TLS_ANSWER)) == SOCKS_YES + TLS_ANSWER
        writer.write(b'GET /')
        await asyncio.sleep(0.05)
        writer.close()
        while len(home.received) < opened:
            await asyncio.sleep(0.01)
    assert home.received == [TLS_HELLO] * (opened - 1) + [TLS_HELLO + b'GET /']
    await relay.stop()


async def test_silent_site_ends_after_third_try():
    """Сайт не отвечает совсем: третье соединение не ждёт другого дома, браузер видит закрытое соединение."""
    home = FakeHome()
    relay = await home.start()
    relay.reroute_after_s = 0.1
    relay.queue.best_answer_s = 0.01
    reader, writer = await ask_relay(relay, port=443)
    writer.write(TLS_HELLO)
    async with asyncio.timeout(5.0):
        assert await reader.read() == SOCKS_YES
        while relay.tunnels:
            await asyncio.sleep(0.01)
    assert (home.asked_count, home.received) == (3, [TLS_HELLO] * 3)
    writer.close()
    await relay.stop()


@pytest.mark.parametrize(('is_known_gateway', 'accept_delays_s', 'asked_count', 'answer'), [
    # Шлюз молчит: через 10 секунд он взял бы другой дом, поэтому рядом идёт второй запрос.
    (True, (9.0, 9.0), 3, SOCKS_YES),
    (True, (9.0, 9.0, 9.0), 3, SOCKS_NO),
    # Первый запрос дождался согласия раньше второго.
    (True, (0.15, 9.0, 9.0), 2, SOCKS_YES),
    # У других провайдеров медленное согласие ничего не значит.
    (False, (9.0,), 1, SOCKS_NO),
])
async def test_silent_gateway_is_asked_again(
    is_known_gateway: bool, accept_delays_s: tuple[float, ...], asked_count: int, answer: bytes,
):
    """Сколько раз ретранслятор просит туннель, на который шлюз не отвечает, и что видит браузер."""
    home = FakeHome(accept_delays_s)
    relay = await home.start()
    relay.reroute_after_s = 1.0 if is_known_gateway else None
    relay.accept_timeouts_s = (0.1, 0.1, 0.1)
    relay.connect_timeout_s = 0.3
    reader, writer = await ask_relay(relay, port=443)
    async with asyncio.timeout(5.0):
        assert await reader.readexactly(len(answer)) == answer
        assert home.asked_count == asked_count
        writer.close()
        await relay.stop()
        while len(home.received) < asked_count:
            await asyncio.sleep(0.01)
    assert not any(home.received)


@pytest.mark.parametrize('accept_timeouts_s', [None, (0.1, 0.1)])
async def test_silent_proxy_keeps_no_connection(accept_timeouts_s: tuple[float, ...] | None):
    """Прокси молчит: после отказа браузеру соединения с ним закрываются, а не копятся до остановки профиля."""
    home = FakeHome((9.0, 9.0))
    relay = await home.start()
    relay.connect_timeout_s = 0.1
    if accept_timeouts_s:
        relay.reroute_after_s = 1.0
        relay.accept_timeouts_s = accept_timeouts_s
    reader, writer = await ask_relay(relay, port=443)
    async with asyncio.timeout(3.0):
        assert await reader.readexactly(len(SOCKS_NO)) == SOCKS_NO
        while relay.tunnels or len(home.received) < home.asked_count:
            await asyncio.sleep(0.01)
    assert not any(home.received)
    writer.close()
    await relay.stop()


@pytest.mark.parametrize(
    'host',
    [
        '127.0.0.1', '127.8.8.8', '0.0.0.0', '::1', '::', '::ffff:0:0', '::ffff:127.0.0.1',
        'localhost', 'localhost.', 'app.localhost.',
    ],
)
async def test_own_computer_is_refused_at_once(host: str):
    """Обычный Chrome отвечает на закрытый порт 127.0.0.1 за 1-3 мс: по ответу через время прокси сайт узнал бы о прокси."""
    home = FakeHome((9.0,))
    relay = await home.start()
    async with asyncio.timeout(1.0):
        _, writer, status = await connect_through_relay(relay.server_url, host, 54321)
    assert (status, home.asked_count) == (1, 0)
    writer.close()
    await relay.stop()


async def test_dead_address_of_proxy_is_skipped(monkeypatch: pytest.MonkeyPatch):
    """У имени прокси два адреса, первый молчит: второй пробуется сразу, а не после отказа системы через минуту."""
    home = FakeHome()
    relay = await home.start()
    port = relay.upstream.port
    relay.upstream = relay.upstream._replace(host='gate.example')
    loop = asyncio.get_running_loop()
    look_up, connect = loop.getaddrinfo, loop.sock_connect

    async def resolve(host: str, *options: object, **more: object) -> list[tuple]:
        if host != 'gate.example':
            return await look_up(host, *options, **more)

        return [
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', (ip, port))
            for ip in ('203.0.113.7', '127.0.0.1')
        ]

    async def connect_alive(client: socket.socket, address: tuple[str, int]):
        if address[0] == '203.0.113.7':
            await asyncio.sleep(60.0)
        await connect(client, address)

    monkeypatch.setattr(loop, 'getaddrinfo', resolve)
    monkeypatch.setattr(loop, 'sock_connect', connect_alive)
    reader, writer = await ask_relay(relay, port=443)
    async with asyncio.timeout(3.0):
        assert (await reader.readexactly(4))[3] == 0
    writer.close()
    await relay.stop()


async def test_late_tunnel_is_closed():
    """Шлюз согласился на первый запрос, когда сайт уже открыт через второй: лишний туннель закрывается пустым."""
    home = FakeHome((0.2,))
    relay = await home.start()
    relay.accept_timeouts_s = (0.1, 9.0)
    relay.reroute_after_s = 9.0
    writers = await ask_sites(relay, count=1)
    async with asyncio.timeout(5.0):
        while not home.received:
            await asyncio.sleep(0.01)
    assert (home.received, len(home.waiting), len(relay.tunnels)) == ([b''], 2, 1)
    writers[0].close()
    await relay.stop()


async def test_proxy_dies_before_second_try():
    """Прокси пропал, пока соединение ждало сайт: браузер видит закрытое соединение, а в журнал не падает необработанная ошибка."""
    home = FakeHome()
    relay = await home.start()
    relay.reroute_after_s = 0.2
    relay.queue.best_answer_s = 0.01
    failures: list[dict] = []
    asyncio.get_running_loop().set_exception_handler(lambda _, context: failures.append(context))
    reader, writer = await ask_relay(relay, port=443)
    writer.write(TLS_HELLO)
    await home.wait_tunnels()
    relay._open_upstream = AsyncMock(side_effect=OSError(65, 'No route to host'))
    async with asyncio.timeout(5.0):
        assert await reader.read() == SOCKS_YES
    writer.close()
    await relay.stop()
    assert relay._open_upstream.await_count == 1
    assert failures == []


async def test_page_without_tls_goes_out_once():
    """Запрос без TLS второй раз не отправляется: сайт получил бы заказ или комментарий дважды."""
    home = FakeHome()
    relay = await home.start()
    relay.reroute_after_s = 0.1
    relay.queue.best_answer_s = 0.01
    _, writer = await ask_relay(relay, port=443)
    writer.write(b'POST /order')
    await asyncio.sleep(0.4)
    assert len(home.waiting) == 1
    writer.close()
    await relay.stop()


@pytest.mark.parametrize('ending', [b'HTTP/1.1 502 Bad Gateway\r\n\r\nno IPv4 addresses found', b''])
async def test_gateway_without_home_raises_doubt(ending: bytes):
    """Шлюз согласился, а вместо TLS прислал отказ: в браузер он не попадает, а приложение проверит IP."""
    home = FakeHome()
    relay = await home.start()
    doubts: list[bool] = []
    relay.on_doubt = lambda: doubts.append(True)
    reader, writer = await ask_relay(relay, port=443)
    writer.write(TLS_HELLO)
    await home.wait_tunnels()
    home.waiting[0].write(ending)
    home.waiting[0].close()
    async with asyncio.timeout(5.0):
        assert await reader.read() == SOCKS_YES
    assert doubts == [True]
    writer.close()
    await relay.stop()


async def test_stopped_pages_do_not_reach_the_proxy():
    """Провайдер сменил IP: новые соединения получают отказ, открытые закрываются."""
    home = FakeHome()
    relay = await home.start()
    writers = await ask_sites(relay, count=2)
    assert await home.wait_tunnels() == 2

    async def refuse() -> bool:
        return False

    relay.allow_tunnel = refuse
    relay.close_tunnels()
    async with asyncio.timeout(5.0):
        while relay.tunnels:
            await asyncio.sleep(0.01)
        reader, writer = await ask_relay(relay, port=443)
        assert (await reader.read())[3] != 0
    assert len(home.waiting) == 2
    for closed_writer in [*writers, writer]:
        closed_writer.close()
    await relay.stop()
