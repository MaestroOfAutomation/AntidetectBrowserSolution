"""Подставной Mihomo: читает настройки из stdin и открывает SOCKS5 с паролем, как настоящий.

Имя сервера в ссылке говорит, как себя вести: 'dies.example' падает сразу, 'busy.example' говорит,
что порт занят, 'silent.example' не открывает ни одного сайта.
"""
import asyncio
import json
import sys


def write_log(level: str, message: str):
    print(f'time="2026-12-29T03:04:16+02:00" level={level} msg="{message}"', flush=True)


async def serve(settings: dict):
    [listener] = settings['listeners']
    [login] = listener['users']
    server = settings['proxies'][0]['server']
    if server == 'dies.example':
        write_log('fatal', 'Parse config error: proxy 0: unsupported security type')
        return

    if server == 'busy.example':
        write_log('error', 'Start socks failed: listen tcp 127.0.0.1:6083: bind: address already in use')
        await asyncio.Event().wait()

    async def pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        while piece := await reader.read(65536):
            writer.write(piece)
            await writer.drain()
        writer.close()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            _, count = await reader.readexactly(2)
            await reader.readexactly(count)
            writer.write(b'\x05\x02')
            username = await reader.readexactly((await reader.readexactly(2))[1])
            password = await reader.readexactly((await reader.readexactly(1))[0])
            is_known = [username.decode(), password.decode()] == [login['username'], login['password']]
            writer.write(b'\x01\x00' if is_known else b'\x01\x01')
            kind = (await reader.readexactly(4))[3]
            size = 4 if kind == 1 else (await reader.readexactly(1))[0]
            host = await reader.readexactly(size)
            name = '.'.join(map(str, host)) if kind == 1 else host.decode()
            port = int.from_bytes(await reader.readexactly(2), 'big')
            if server == 'silent.example':
                write_log(
                    'warning',
                    f'[TCP] dial server (match Match/) 127.0.0.1:1 --> {name}:{port} error: silent.example:443 '
                    'connect error: dial tcp: i/o timeout',
                )
                writer.close()
                return

            writer.write(b'\x05\x00\x00\x01' + bytes(6))
            site_reader, site_writer = await asyncio.open_connection('127.0.0.1', port)
            await asyncio.gather(pipe(reader, site_writer), pipe(site_reader, writer))

        except (ConnectionError, asyncio.IncompleteReadError):
            writer.close()

    async with await asyncio.start_server(handle, listener['listen'], listener['port']) as listening:
        await listening.serve_forever()


if __name__ == '__main__':
    asyncio.run(serve(json.loads(sys.stdin.read())))
