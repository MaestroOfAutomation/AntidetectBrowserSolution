import asyncio
import struct

import pytest

from antidetect.relay import SocksRelay
from antidetect.store import Store


@pytest.fixture
def store(tmp_path) -> Store:
    """Пустое хранилище во временной папке."""
    data_store = Store(tmp_path)
    data_store.load()

    return data_store


async def pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
    """Копирует байты из одного сокета в другой до конца потока."""
    while chunk := await reader.read(1024):
        writer.write(chunk)
        await writer.drain()
    writer.close()


async def start_server(handler) -> tuple[asyncio.Server, int]:
    """Запускает TCP-сервер на свободном порту и возвращает его порт."""
    server = await asyncio.start_server(handler, '127.0.0.1', 0)

    return server, server.sockets[0].getsockname()[1]


async def start_echo_server() -> tuple[asyncio.Server, int]:
    """Сервер, который отвечает echo: и тем, что получил."""

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        while chunk := await reader.read(1024):
            writer.write(b'echo:' + chunk)
            await writer.drain()
        writer.close()

    return await start_server(handle)


async def start_empty_http_server() -> tuple[asyncio.Server, int]:
    """HTTP-сервер, который отвечает 200 с пустым телом."""

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        await reader.readuntil(b'\r\n\r\n')
        writer.write(b'HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n')
        await writer.drain()
        writer.close()

    return await start_server(handle)


async def start_fake_socks5(username: str, password: str, seen: list) -> tuple[asyncio.Server, int]:
    """SOCKS5 прокси, который требует логин и пароль и соединяет с целью."""

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        _, count = await reader.readexactly(2)
        assert 2 in await reader.readexactly(count)
        writer.write(b'\x05\x02')
        await reader.readexactly(1)
        user = await reader.readexactly((await reader.readexactly(1))[0])
        secret = await reader.readexactly((await reader.readexactly(1))[0])
        is_ok = user.decode() == username and secret.decode() == password
        writer.write(b'\x01' + (b'\x00' if is_ok else b'\x01'))
        if not is_ok:
            writer.close()
            return

        _, _, _, address_type = await reader.readexactly(4)
        host = await SocksRelay.read_address(reader=reader, address_type=address_type)
        port = struct.unpack('!H', await reader.readexactly(2))[0]
        seen.append((host, port))
        target_reader, target_writer = await asyncio.open_connection('127.0.0.1', port)
        writer.write(b'\x05\x00\x00\x01' + bytes(6))
        await writer.drain()
        await asyncio.gather(pipe(reader, target_writer), pipe(target_reader, writer))

    return await start_server(handle)


async def start_fake_http_proxy(token: str, seen: list) -> tuple[asyncio.Server, int]:
    """HTTP прокси с CONNECT и Basic-авторизацией."""

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        head = (await reader.readuntil(b'\r\n\r\n')).decode()
        seen.append(head)
        if f'Proxy-Authorization: Basic {token}' not in head:
            writer.write(b'HTTP/1.1 407 Proxy Authentication Required\r\n\r\n')
            writer.close()
            return

        port = int(head.split()[1].rsplit(':', 1)[1])
        target_reader, target_writer = await asyncio.open_connection('127.0.0.1', port)
        writer.write(b'HTTP/1.1 200 Connection established\r\n\r\n')
        await writer.drain()
        await asyncio.gather(pipe(reader, target_writer), pipe(target_reader, writer))

    return await start_server(handle)
