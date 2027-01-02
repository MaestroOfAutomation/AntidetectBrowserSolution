import asyncio
import json
import os
import platform
import socket
import struct
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from ipaddress import ip_address
from pathlib import Path
from typing import NamedTuple
from unittest.mock import AsyncMock

import aiohttp
import pytest
import uvicorn
from fastapi import FastAPI
from loguru import logger
from nicegui.testing import User

from antidetect.abs_install import AbsInstallation
from antidetect.browser import ChromeSetup
from antidetect.constants import (
    CHROME_PATHS_BY_PLATFORM,
    FIELDS_OF_2_10_BY_FILE,
    LOGINS_PASSWORD_ENV,
)
from antidetect.device import HostDevice
from antidetect.gui.changelog import Changelog
from antidetect.gui.editor import ProfileEditor
from antidetect.relay import SocksRelay
from antidetect.sleep_guard import SleepGuard
from antidetect.store import Store
from antidetect.structures import AbsBuild, DisplayCard, HostDisplay, KeyPlace, Profile
from antidetect.vault_keys import ComputerKeys, KeyFile
from tests.provider_proxy import ProviderProxy

# NiceGUI на старте заводит пул процессов, и multiprocessing под подменённой darwin ищет _posixsubprocess, которого на Windows нет.
needs_posix = pytest.mark.skipif(sys.platform == 'win32', reason='the faked macOS host breaks the process pool of NiceGUI on Windows')
needs_windows = pytest.mark.skipif(sys.platform != 'win32', reason='the faked Windows host breaks the process pool of NiceGUI elsewhere')


class WindowsVersion(NamedTuple):
    """Ответ sys.getwindowsversion(): platform в Python 3.11 читает его и по именам, и срезами."""

    major: int = 10
    minor: int = 0
    build: int = 26100
    service_pack_major: int = 0
    platform_version: tuple[int, int, int] = (10, 0, 26100)


def show_editor(editor: ProfileEditor, profile_id: str | None):
    """Профиль, открытый на странице, где он живёт."""
    editor.render()
    editor.show(profile_id)


def rewrite_as_2_10(path: Path):
    """Переписывает файлы папки так, как это делает 2.10: без полей, которых она не знает."""
    for file_path in path.rglob('*.json'):
        known_fields = FIELDS_OF_2_10_BY_FILE.get(file_path.name)
        if not known_fields:
            continue

        saved = json.loads(file_path.read_text(encoding='utf-8'))
        records = saved if isinstance(saved, list) else [saved]
        kept = [{name: value for name, value in record.items() if name in known_fields} for record in records]
        file_path.write_text(json.dumps(kept if isinstance(saved, list) else kept[0]), encoding='utf-8')


def add_browser_data(store: Store, profile: Profile) -> Path:
    """Папка браузера, какой она остаётся у профиля после запуска."""
    browser_path = store.determine_browser_path(profile)
    for name in ('Last Version', 'Local State', 'Default/Preferences'):
        file_path = browser_path / name
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text('{}', encoding='utf-8')

    return browser_path


@contextmanager
def run_program(argument: str) -> Iterator[int]:
    """Программа с таким доводом в командной строке, как --user-data-dir у браузера."""
    command = [sys.executable, '-c', 'print(flush=True); input()', argument]
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as program:
        # В Linux /proc/<pid>/cmdline первое мгновение после запуска пуст: 34 раза из 400.
        program.stdout.readline()
        yield program.pid
        program.communicate(b'\n')


class NetworkGuard:
    """
    Сеть теста: соединения и поиск имён только внутри этого компьютера, остальное запрещено и записано.
    """

    def __init__(self):
        self.attempts: list[str] = []

    @staticmethod
    def is_local(host: str | bytes | None) -> bool:
        """Проверяет, что адрес не выводит за пределы компьютера."""
        if isinstance(host, bytes):
            host = host.decode()
        if not host or host == 'localhost':
            return True

        try:
            address = ip_address(host.partition('%')[0])

        except ValueError:
            return False

        return address.is_loopback or address.is_unspecified

    @staticmethod
    def is_address(host: str | bytes | None) -> bool:
        """Проверяет, что это готовый адрес: его не ищут в DNS."""
        try:
            ip_address((host.decode() if isinstance(host, bytes) else host).partition('%')[0])

        except ValueError:
            return False

        return True

    def refuse(self, action: str, host: object):
        """Записывает попытку и не пускает её в сеть."""
        self.attempts.append(f'{action} {host}')
        raise ConnectionRefusedError(f'A test tried to {action} {host}')

    def guard_socket(self, owner: type, name: str, monkeypatch: pytest.MonkeyPatch):
        """Проверяет адрес перед методом сокета: connect, connect_ex, sendto."""
        original = getattr(owner, name)

        def checked(sock: object, *values):
            # У сокета AF_UNIX адрес — путь файла, у sendto он последний.
            address = values[-1]
            if isinstance(address, tuple) and not self.is_local(address[0]):
                self.refuse(action='reach', host=address[0])

            return original(sock, *values)

        monkeypatch.setattr(owner, name, checked)

    def guard_lookup(self, name: str, monkeypatch: pytest.MonkeyPatch):
        """Не пускает имена в DNS: getaddrinfo, gethostbyname."""
        original = getattr(socket, name)

        def checked(host, *values, **options):
            if not self.is_local(host) and not self.is_address(host):
                self.refuse(action='look up', host=host)

            return original(host, *values, **options)

        monkeypatch.setattr(socket, name, checked)


@pytest.fixture(autouse=True)
def forgotten_log_readers() -> Iterator[None]:
    """
    Каждое окно приложения подписывается на журнал навсегда. Без отписки журнал держит окна всех прошлых тестов вместе с их
    страницами, и следующие тесты идут в несколько раз дольше.
    """
    known_ids = set(logger._core.handlers)
    yield
    for sink_id in set(logger._core.handlers) - known_ids:
        logger.remove(sink_id)


@pytest.fixture(autouse=True)
def network_guard(monkeypatch: pytest.MonkeyPatch) -> Iterator[NetworkGuard]:
    """Роняет тест, который вышел в сеть, даже если код проглотил отказ: так ни один не дойдёт до провайдера."""
    guard = NetworkGuard()
    for name in ('connect', 'connect_ex', 'sendto'):
        guard.guard_socket(owner=socket.socket, name=name, monkeypatch=monkeypatch)
    if sys.platform == 'win32':
        # asyncio в Windows соединяет сокет сам, мимо socket.connect.
        guard.guard_socket(owner=asyncio.IocpProactor, name='connect', monkeypatch=monkeypatch)
    for name in ('getaddrinfo', 'gethostbyname', 'gethostbyname_ex', 'gethostbyaddr'):
        guard.guard_lookup(name=name, monkeypatch=monkeypatch)
    yield guard
    assert not guard.attempts, f'The test left this computer: {guard.attempts}'


@pytest.fixture(autouse=True)
def sleep_requests(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Просьбы к Windows не засыпать. Программы других систем, которые держат их на ногах, тесты не запускают."""
    requests: list[bool] = []
    monkeypatch.setattr('antidetect.sleep_guard.AWAKE_COMMANDS_BY_PLATFORM', {})
    monkeypatch.setattr(SleepGuard, '_request_windows', requests.append)

    return requests


@pytest.fixture(autouse=True)
def silent_changelog(monkeypatch: pytest.MonkeyPatch):
    """GitHub не отвечает журналу изменений: окно обновления спрашивает его само в любом тесте."""
    monkeypatch.setattr(Changelog, '_request', AsyncMock(side_effect=aiohttp.ClientConnectionError))


@pytest.fixture(autouse=True)
def no_installed_abs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Прячет сборки abs этого компьютера: от их версии зависят ключи и свитчи."""
    for name in ('ANTIDETECT_ABS_HOME', 'ANTIDETECT_ABS_DOWNLOADS'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr('antidetect.abs_install.ABS_INSTALL_PATH', tmp_path / 'no-abs')
    monkeypatch.setattr('antidetect.browser.ABS_PATHS_BY_PLATFORM', {})


class FakeKeychain:
    """Хранилище ключей системы в памяти: настоящее тесты не читают и ничего туда не пишут."""
    place = KeyPlace.KEYCHAIN

    def __init__(self):
        self.key_by_id: dict[str, bytes] = {}
        self.is_broken = False
        self.load_count = 0

    def save(self, vault_id: str, key: bytes) -> str:
        """Хранит ключ."""
        if self.is_broken:
            raise OSError('The keychain is locked')

        self.key_by_id[vault_id] = key

        return ''

    def load(self, vault_id: str, sealed_key: str) -> bytes:
        """Отдаёт ключ, которого может и не быть."""
        self.load_count += 1
        if self.is_broken or vault_id not in self.key_by_id:
            raise OSError('The item could not be found')

        return self.key_by_id[vault_id]


@pytest.fixture(autouse=True)
def keychain(monkeypatch: pytest.MonkeyPatch) -> FakeKeychain:
    """Подменяет Keychain, DPAPI и Secret Service: настоящие хранилища тестам закрыты."""
    fake = FakeKeychain()
    monkeypatch.setattr(ComputerKeys, '_list_holders', lambda keys: [fake, KeyFile(keys.folder)])
    monkeypatch.delenv(LOGINS_PASSWORD_ENV, raising=False)

    return fake


@pytest.fixture(autouse=True)
def no_installed_engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Mihomo этого компьютера тестам не виден: ссылки серверов ждут загрузки."""
    home = str(tmp_path / 'engine-home')
    monkeypatch.setattr('antidetect.tunnel_engine.HOME_DATA_DIR', home)
    # В образе ANTIDETECT_HOME=/data: движок одного теста остался бы там для всех следующих.
    if os.environ.get('ANTIDETECT_HOME'):
        monkeypatch.setenv('ANTIDETECT_HOME', home)


@pytest.fixture(autouse=True)
def no_own_card(monkeypatch: pytest.MonkeyPatch):
    """Прячет видеокарту этого ПК: от неё на Windows зависят компьютеры новых профилей."""
    monkeypatch.setattr(HostDevice, 'find_main_card', lambda: None)


@pytest.fixture(autouse=True)
def installed_chrome(monkeypatch: pytest.MonkeyPatch):
    """Google Chrome найден на любой машине: без него новые профили получают Chromium."""
    paths_by_platform = dict.fromkeys(CHROME_PATHS_BY_PLATFORM, (sys.executable,))
    monkeypatch.setattr('antidetect.browser.CHROME_PATHS_BY_PLATFORM', paths_by_platform)


@pytest.fixture(autouse=True)
def no_chrome_version(monkeypatch: pytest.MonkeyPatch):
    """Прячет версию Google Chrome этого компьютера: от неё зависят свитчи."""
    monkeypatch.setattr(ChromeSetup, '_find_chrome_version', lambda _: None)


@pytest.fixture(autouse=True)
def patient_user(monkeypatch: pytest.MonkeyPatch):
    """NiceGUI ждёт надпись 0,3 с, а на занятой машине страница меняется позже."""
    for check in (User.should_see, User.should_not_see):
        monkeypatch.setitem(check.__kwdefaults__, 'retries', 50)


@pytest.fixture
def abs_state(monkeypatch: pytest.MonkeyPatch) -> Callable[[bool], None]:
    """Мак с Apple silicon и Google Chrome, на котором abs скачан или ещё нет."""

    def set_state(has_abs: bool):
        build = AbsBuild(version='159.0.8154.113-1', path=Path('/abs'), binary_path=Path(sys.executable))
        monkeypatch.setattr(AbsInstallation, 'determine_target', lambda _: 'macos-arm64')
        monkeypatch.setattr(AbsInstallation, 'find_newest_build', lambda _: build if has_abs else None)
        monkeypatch.setattr(ChromeSetup, 'find_chrome_path', lambda _: '/opt/chrome')

    return set_state


@pytest.fixture
def store(tmp_path) -> Store:
    """Пустое хранилище во временной папке."""
    data_store = Store(tmp_path)
    data_store.load()

    return data_store


@pytest.fixture
def logs() -> Iterator[list[str]]:
    """Строки журнала."""
    lines: list[str] = []
    logger.enable('antidetect')
    sink_id = logger.add(lines.append, format='{message} {extra}')
    yield lines
    logger.remove(sink_id)
    logger.disable('antidetect')


@pytest.fixture
async def provider(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[ProviderProxy]:
    """
    Провайдер прокси на 127.0.0.1. Как в жизни, первый сервис места идёт через CONNECT и показывает
    отказ прокси, но TLS провайдер не умеет, и место даёт второй, по http.
    """
    urls = {'ipinfo.io': 'https://ipinfo.io/json', 'ipwho.is': 'http://ipwho.is/'}
    monkeypatch.setattr('antidetect.geo.GEO_SOURCE_URL_BY_NAME', urls)
    proxy = ProviderProxy(r'-s-([a-z0-9]{12}):secret$')
    await proxy.start()
    yield proxy
    proxy.stop()


def make_host_display(display: str, is_built_in: bool) -> HostDisplay:
    """Монитор Мака: свой экран с масштабом 2 или внешний на 144 Гц."""
    width, height = (int(side) for side in display.split('x'))

    return HostDisplay(
        width=width,
        height=height,
        scale=2.0 if is_built_in else 1.0,
        refresh_rate=120 if is_built_in else 144,
        is_built_in=is_built_in,
        is_wide_gamut=True,
    )


@pytest.fixture
def host_mac(monkeypatch: pytest.MonkeyPatch) -> Callable:
    """Подменяет Мак, на котором идёт тест, и версию установленного abs."""

    def set_host(
        chip: str | None = 'Apple M4 Pro',
        model: str | None = 'MacBook Pro 16',
        cores: int = 14,
        memory_mb: int = 48 * 1024,
        macos: tuple[int, int, int] = (27, 3, 0),
        abs_version: str = '159.0.8154.113-6',
        display: str = '1728x1117',
        is_built_in: bool = True,
    ):
        build = AbsBuild(version=abs_version, path=Path('/abs'), binary_path=Path('/abs/abs'))
        monkeypatch.setattr(sys, 'platform', 'darwin')
        monkeypatch.setattr(platform, 'machine', lambda: 'arm64')
        monkeypatch.setattr(HostDevice, 'find_apple_chip', lambda: chip)
        monkeypatch.setattr(HostDevice, 'find_mac_model', lambda: model)
        monkeypatch.setattr(HostDevice, 'determine_cores', lambda: cores)
        monkeypatch.setattr(HostDevice, 'determine_memory_mb', lambda: memory_mb)
        monkeypatch.setattr(HostDevice, 'determine_macos_version', lambda: macos)
        monkeypatch.setattr(HostDevice, 'determine_main_display', lambda: display)
        monkeypatch.setattr(HostDevice, 'find_host_display', lambda: make_host_display(display=display, is_built_in=is_built_in))
        monkeypatch.setattr(AbsInstallation, 'find_newest_build', lambda _: build)

    set_host()

    return set_host


@pytest.fixture
def linux_server(monkeypatch: pytest.MonkeyPatch):
    """Сервер с Linux без видеокарты, 4 ядра и 8 ГБ, с новой сборкой abs."""
    build = AbsBuild(version='159.0.8154.113-4', path=Path('/abs'), binary_path=Path('/abs/chrome'))
    monkeypatch.setattr(sys, 'platform', 'linux')
    monkeypatch.setattr(platform, 'machine', lambda: 'x86_64')
    monkeypatch.setattr(HostDevice, 'find_apple_chip', lambda: None)
    monkeypatch.setattr(HostDevice, 'has_gpu', lambda: False)
    monkeypatch.setattr(HostDevice, 'determine_cores', lambda: 4)
    monkeypatch.setattr(HostDevice, 'determine_memory_mb', lambda: 8 * 1024)
    monkeypatch.setattr(AbsInstallation, 'find_newest_build', lambda _: build)


@pytest.fixture
def host_pc(monkeypatch: pytest.MonkeyPatch) -> Callable:
    """Компьютер с Windows, его видеокарта, язык системы и версия установленного abs."""

    def set_host(
        vendor: str = 'NVIDIA',
        language: str = 'ru-RU',
        abs_version: str = '159.0.8154.113-6',
        card_id: str = '2882',
        cores: int = 16,
        memory_mb: int = 32 * 1024 - 150,
        card_name: str = 'NVIDIA GeForce RTX 4060',
        is_laptop: bool = False,
    ):
        card = DisplayCard(vendor=vendor, card_id=card_id, name=card_name)
        build = AbsBuild(version=abs_version, path=Path('/abs'), binary_path=Path('/abs/chrome.exe'))
        monkeypatch.setattr(sys, 'platform', 'win32')
        # Вне Windows в sys нет этой функции.
        monkeypatch.setattr(sys, 'getwindowsversion', WindowsVersion, raising=False)
        # Настоящий Мак запомнил бы свой чип до подмены.
        monkeypatch.setattr(HostDevice, 'find_apple_chip', lambda: None)
        monkeypatch.setattr(HostDevice, 'determine_cores', lambda: cores)
        monkeypatch.setattr(HostDevice, 'determine_memory_mb', lambda: memory_mb)
        monkeypatch.setattr(HostDevice, 'find_display_cards', lambda: frozenset({(vendor, card_id)}))
        monkeypatch.setattr(HostDevice, 'find_main_card', lambda: card if card_id else None)
        monkeypatch.setattr(HostDevice, 'is_laptop', lambda: is_laptop)
        monkeypatch.setattr(HostDevice, 'determine_display_language', lambda: language)
        monkeypatch.setattr(AbsInstallation, 'find_newest_build', lambda _: build)

    set_host()

    return set_host


@pytest.fixture
def host_linux(monkeypatch: pytest.MonkeyPatch) -> Callable[[tuple[int, ...]], None]:
    """Компьютер с Linux и версия его Google Chrome."""

    def set_host(version: tuple[int, ...] = (159, 0, 8154, 110)):
        monkeypatch.setattr(sys, 'platform', 'linux')
        monkeypatch.setattr(ChromeSetup, '_find_chrome_version', lambda _: version)

    return set_host


async def pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
    """Копирует байты из одного сокета в другой до конца потока."""
    while chunk := await reader.read(1024):
        writer.write(chunk)
        await writer.drain()
    writer.close()


async def wait_until(condition: Callable[[], object], message: str):
    """Ждёт условия до десяти секунд: на занятой машине ответ приходит позже."""
    # Шаги здесь не считают: в Windows часы asyncio до Python 3.13 ходят по 15,6 мс, и паузы по 10 мс проскакивают.
    deadline = time.monotonic() + 10.0
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError(message)

        await asyncio.sleep(0.01)


@asynccontextmanager
async def serve(app: FastAPI, ws: str = 'wsproto') -> AsyncIterator[int]:
    """Отдаёт приложение на свободном порту тем же сервером, что и NiceGUI."""
    config = uvicorn.Config(app, host='127.0.0.1', port=0, log_level='critical', lifespan='off', ws=ws)
    server = uvicorn.Server(config)
    serving = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    yield server.servers[0].sockets[0].getsockname()[1]
    server.should_exit = True
    await serving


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
