import asyncio
import base64
import json
import re
import struct
from collections import Counter
from time import monotonic
from typing import NamedTuple

from antidetect.relay import SocksRelay

PLACE_BY_NETWORK = {
    '203.0.113': ('DE', 'Europe/Berlin', 52.52, 13.4, 'Berlin'),
    '192.0.2': ('DE', 'Europe/Berlin', 48.14, 11.58, 'Munich'),
    '198.51.100': ('US', 'America/New_York', 40.71, -74.0, 'New York'),
}


class SeenRequest(NamedTuple):
    """Запрос, который прошёл через прокси: логин, пароль, хост и адрес выхода."""
    username: str
    password: str
    host: str
    exit_ip: str


class Exit:
    """Выход одной сессии: адрес, начало и последний запрос."""

    def __init__(self, ip: str):
        self.ip: str = ip
        self.started_at: float = monotonic()
        self.used_at: float = self.started_at


class ProviderProxy:
    """
    Прокси, который ведёт себя как провайдер: выход выбирает id сессии из логина.

    Без id сессии каждый запрос получает новый адрес. Отвечает сам за сайты: сервисам места —
    их JSON, остальным — страницу с адресом выхода. С диапазоном портов сессия — это порт, модем
    (is_modem) даёт всем один адрес, пока не вызвали ссылку http://127.0.0.1:<порт>/change?key=token.
    """

    def __init__(self, session_pattern: str = '$^', password_pattern: str = '^secret'):
        self.session_pattern = session_pattern
        self.password_pattern = password_pattern
        self.username_pattern: str = ''
        self.refused_logins: list[str] = []
        self.lifetime_s: float | None = None
        self.networks: list[str] = ['203.0.113']
        self.exit_by_session: dict[str, Exit] = {}
        self.dead_sessions: set[str] = set()
        self.moving_count: int = 0  # столько первых сессий получают новый адрес на каждом запросе
        self.moving_sessions: set[str] = set()
        self.address_count: int = 0
        self.requests: list[SeenRequest] = []
        self.byte_count: int = 0
        self.server: asyncio.Server | None = None
        self.port_servers: list[asyncio.Server] = []
        self.is_modem: bool = False
        self.stock: list[str] = []  # кончились адреса — раздаёт их по второму кругу
        self.refusal: tuple[int, dict[str, str]] | None = None  # (402, {'x-reason': 'traffic'})
        self.busy_count: int = 0  # столько первых запросов каждой сессии получают 429
        self.busy_count_by_session: Counter[str | None] = Counter()
        self.change_interval_s: float = 0.0
        self.changed_at: float = 0.0
        self.link_statuses: list[int] = []

    @property
    def port(self) -> int:
        """Порт прокси на 127.0.0.1."""
        return self.server.sockets[0].getsockname()[1]

    @property
    def rotate_url(self) -> str:
        """Ссылка, которая меняет адрес модема."""
        return f'http://127.0.0.1:{self.port}/change?key=token'

    def make_exit(self) -> Exit:
        """Следующий адрес запаса или первой сети."""
        self.address_count += 1
        if self.stock:
            return Exit(self.stock[(self.address_count - 1) % len(self.stock)])

        return Exit(f'{self.networks[0]}.{self.address_count % 250 + 1}')

    def is_login_ok(self, username: str, password: str) -> bool:
        """Проверяет вид имени и пароль, отказы помнит."""
        is_ok = bool(re.search(self.username_pattern, username) and re.search(self.password_pattern, password))
        if not is_ok:
            self.refused_logins.append(username)

        return is_ok

    def find_session(self, username: str, password: str, port: int) -> str | None:
        """Id сессии из логина или пароля, порт диапазона, один на всех у модема."""
        if self.is_modem:
            return 'modem'

        if self.port_servers:
            return str(port)

        found = re.search(self.session_pattern, f'{username}:{password}')

        return found[1] if found else None

    def is_busy(self, session: str | None) -> bool:
        """Считает запросы сессии: первым нет места среди одновременных соединений."""
        if self.busy_count_by_session[session] >= self.busy_count:
            return False

        self.busy_count_by_session[session] += 1

        return True

    def change_modem(self) -> tuple[int, dict[str, str]]:
        """Меняет адрес модема, чаще срока — отказ с ожиданием, как у Coronium."""
        wait_s = self.changed_at + self.change_interval_s - monotonic()
        if self.changed_at and wait_s > 0:
            return 429, {'Retry-After': str(max(1, round(wait_s)))}

        self.changed_at = monotonic()
        self.exit_by_session.pop('modem', None)

        return 200, {}

    def expire(self, session: str):
        """Провайдер забрал адрес у сессии: следующий запрос получит другой."""
        self.exit_by_session.pop(session)

    def choose_exit(self, username: str, password: str, port: int) -> str | None:
        """Адрес выхода для запроса, None — устройство сессии не отвечает."""
        session = self.find_session(username, password, port)
        if not session:
            return self.make_exit().ip

        if session in self.dead_sessions:
            return None

        if session not in self.exit_by_session and len(self.moving_sessions) < self.moving_count:
            self.moving_sessions.add(session)
        if session in self.moving_sessions:
            return self.make_exit().ip

        current = self.exit_by_session.get(session)
        is_over = bool(
            current and self.lifetime_s and monotonic() - current.started_at > self.lifetime_s,
        )
        if not current or is_over:
            current = self.exit_by_session[session] = self.make_exit()
        current.used_at = monotonic()

        return current.ip

    @staticmethod
    def make_body(host: str, exit_ip: str) -> tuple[str, str]:
        """Ответ сайта, который видит адрес выхода: тип и тело."""
        if host in ('api.ipify.org', 'ip-api.com'):
            return 'text/plain', exit_ip

        country, timezone, latitude, longitude, city = PLACE_BY_NETWORK[exit_ip.rpartition('.')[0]]
        if host == 'ipwho.is':
            return 'application/json', json.dumps({
                'success': True,
                'ip': exit_ip,
                'country_code': country,
                'timezone': {'id': timezone},
                'latitude': latitude,
                'longitude': longitude,
                'city': city,
            })

        return 'text/html', f'<title>{exit_ip}</title><body>{exit_ip}</body>'

    async def answer_site(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        host: str,
        login: tuple[str, str],
    ):
        """Отвечает вместо сайта на один запрос HTTP."""
        exit_ip = self.choose_exit(*login, port=writer.get_extra_info('sockname')[1])
        self.requests.append(SeenRequest(*login, host=host, exit_ip=exit_ip or ''))
        if not exit_ip:
            writer.write(b'HTTP/1.1 502 Proxy Error\r\nContent-Length: 0\r\nConnection: close\r\n\r\n')
            return

        content_type, body = self.make_body(host, exit_ip)
        writer.write((
            f'HTTP/1.1 200 OK\r\nContent-Type: {content_type}\r\nContent-Length: {len(body)}\r\n'
            f'Cache-Control: no-store\r\nConnection: close\r\n\r\n{body}'
        ).encode())

    @staticmethod
    def write_status(writer: asyncio.StreamWriter, status: int, headers: dict[str, str]):
        """Ответ самого прокси без тела."""
        lines = ''.join(f'{name}: {value}\r\n' for name, value in headers.items())
        writer.write(f'HTTP/1.1 {status} Proxy\r\n{lines}Content-Length: 0\r\n\r\n'.encode())

    async def serve_http(self, first: bytes, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        """HTTP прокси: CONNECT и запрос с полным адресом."""
        head = (first + await reader.readuntil(b'\r\n\r\n')).decode()
        method, target = head.split()[:2]
        if target.startswith('/change'):
            status, headers = self.change_modem()
            self.link_statuses.append(status)
            self.write_status(writer, status, headers)
            return

        token = re.search(r'Proxy-Authorization: Basic (\S+)', head, re.IGNORECASE)
        login = ('', '')
        if token:
            username, _, password = base64.b64decode(token[1]).decode().partition(':')
            login = (username, password)
        if not self.is_login_ok(*login):
            writer.write(b'HTTP/1.1 407 Proxy Authentication Required\r\nContent-Length: 0\r\n\r\n')
            return

        if self.refusal:
            self.write_status(writer, *self.refusal)
            return

        if self.is_busy(self.find_session(*login, port=writer.get_extra_info('sockname')[1])):
            self.write_status(writer, 429, {})
            return

        if method != 'CONNECT':
            host = re.match(r'http://([^/:]+)', target)[1]
            await self.answer_site(reader, writer, host, login)
            return

        writer.write(b'HTTP/1.1 200 Connection established\r\n\r\n')
        await writer.drain()
        # 0x16 — начало TLS: сертификата у провайдера нет.
        if await reader.readexactly(1) == b'\x16':
            return

        await reader.readuntil(b'\r\n\r\n')
        await self.answer_site(reader, writer, target.partition(':')[0], login)

    async def serve_socks(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        """SOCKS5 прокси с логином и паролем, без UDP."""
        await reader.readexactly((await reader.readexactly(1))[0])
        writer.write(b'\x05\x02')
        await reader.readexactly(1)
        username = (await reader.readexactly((await reader.readexactly(1))[0])).decode()
        password = (await reader.readexactly((await reader.readexactly(1))[0])).decode()
        is_ok = self.is_login_ok(username, password)
        writer.write(b'\x01' + (b'\x00' if is_ok else b'\x01'))
        if not is_ok:
            return

        _, command, _, address_type = await reader.readexactly(4)
        host = await SocksRelay.read_address(reader=reader, address_type=address_type)
        struct.unpack('!H', await reader.readexactly(2))
        if command != 1:
            writer.write(b'\x05\x07\x00\x01' + bytes(6))
            return

        writer.write(b'\x05\x00\x00\x01' + bytes(6))
        await writer.drain()
        await reader.readuntil(b'\r\n\r\n')
        await self.answer_site(reader, writer, host, (username, password))

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        """Узнаёт протокол по первому байту."""
        try:
            first = await reader.readexactly(1)
            if first == b'\x05':
                await self.serve_socks(reader, writer)
            else:
                await self.serve_http(first, reader, writer)
            await writer.drain()

        except (ConnectionError, asyncio.IncompleteReadError):
            return

        finally:
            writer.close()

    async def start(self):
        """Начинает слушать 127.0.0.1."""
        self.server = await asyncio.start_server(self.serve, '127.0.0.1', 0)

    async def start_ports(self, count: int) -> range:
        """Слушает диапазон портов подряд, у каждого порта свой адрес."""
        while len(self.port_servers) < count:
            self.stop()
            await self.start()
            self.port_servers = [self.server]
            try:
                for port in range(self.port + 1, self.port + count):
                    server = await asyncio.start_server(self.serve, '127.0.0.1', port)
                    self.port_servers.append(server)

            except (OSError, OverflowError):
                continue

        return range(self.port, self.port + count)

    def stop(self):
        """Перестаёт слушать."""
        for server in self.port_servers or [self.server]:
            if server:
                server.close()
        self.port_servers = []
