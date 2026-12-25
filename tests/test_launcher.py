import asyncio
import json
import os
import re
import socket
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from patchright.async_api import Error as PlaywrightError

from antidetect import Antidetect, AsyncAntidetect
from antidetect.abs_install import AbsInstallation
from antidetect.browser import (
    BrowserUnavailableError,
    ChromeProcess,
    ChromeSetup,
    FingerprintConfigError,
    OpenInContainerError,
    OpenInProgramError,
)
from antidetect.constants import CHECK_PROXY
from antidetect.display import VirtualDisplay
from antidetect.driver import DriverPatcher
from antidetect.geo import GeoLocator, GeoLookupError
from antidetect.launcher import LAUNCH_ERRORS, Launcher, ProxyRoute
from antidetect.library import LaunchTarget, LoopThread
from antidetect.manager import ProfileManager, ProfileOpenElsewhereError
from antidetect.profile_check import KnownLocation
from antidetect.relay import RelayError, SocksRelay
from antidetect.store import Store
from antidetect.structures import (
    AbsBuild,
    BrowserKind,
    GeoInfo,
    HeadlessDisplay,
    LaunchPlan,
    Profile,
    Proxy,
    ProxyCheck,
    Settings,
    WebRtcPolicy,
)
from tests.conftest import run_program
from tests.test_browser import open_databases
from tests.test_manager import make_session

EXIT_IP = '203.0.113.7'
RELAY_URL = 'socks5://127.0.0.1:50001'


@pytest.fixture(autouse=True)
def original_driver(monkeypatch: pytest.MonkeyPatch):
    """Драйвер patchright остаётся как есть: его копия в домашней папке занимает десятки мегабайт."""
    monkeypatch.setattr(DriverPatcher, 'install', lambda _: None)


class FakePage:
    """Вкладка с адресом."""

    def __init__(self, url: str):
        self.url = url

    async def bring_to_front(self):
        """Вкладку закрыли раньше, чем она получила фокус."""
        raise PlaywrightError('Target page, context or browser has been closed')


class FakeDevtools:
    """DevTools браузера, который взял из ключа только папку own, а broken не грузит и командой."""

    def __init__(self, own_path: Path, has_commands: bool):
        self.own_path = own_path
        self.has_commands = has_commands
        self.is_detached = False

    def new_browser_cdp_session(self):
        """Сам себе браузер."""
        return self

    def send(self, method: str, parameters: dict | None = None) -> dict:
        """Отвечает на команды про расширения, как Chrome."""
        if not self.has_commands:
            raise PlaywrightError(f'CDPSession.send: Protocol error ({method}): Method not available.')

        if method == 'Extensions.getExtensions':
            return {'extensions': [{'path': str(self.own_path)}]}

        if parameters['path'].endswith('broken'):
            raise PlaywrightError(f'CDPSession.send: Protocol error ({method}): Manifest is not valid JSON.')

        return {'id': 'mdhk'}

    def detach(self):
        """Запоминает, что сессию закрыли."""
        self.is_detached = True


def make_plan(
    tmp_path: Path,
    browser: BrowserKind = BrowserKind.CHROMIUM,
    headless: bool = False,
    extension_names: tuple[str, ...] = (),
) -> LaunchPlan:
    """План запуска без прокси."""
    return ChromeSetup(Settings()).generate_plan(
        profile=Profile(name='Shop', browser=browser),
        user_data_dir=tmp_path,
        proxy=None,
        browser_proxy=None,
        geo=None,
        headless=headless,
        cdp=False,
        extension_paths=[str(tmp_path / name) for name in extension_names],
    )


class FakePlaywright:
    """patchright, который запускает готовый контекст и помнит, что его остановили."""

    def __init__(self):
        self.pages = [FakePage('about:blank')]
        self.chromium = self
        self.is_stopped = False
        self.start_s = 0.0

    async def start(self):
        """Сам себе драйвер."""
        await asyncio.sleep(self.start_s)

        return self

    async def launch_persistent_context(self, **_):
        """Сам себе контекст."""
        return self

    async def stop(self):
        """Запоминает остановку."""
        self.is_stopped = True


def test_failed_tab_keeps_wanted_address():
    """Сайт не открылся: сохраняется адрес, который просили, а не chrome-error://."""
    failed_page = FakePage('chrome-error://chromewebdata/')
    pages = [FakePage('https://a.example/'), failed_page, FakePage('chrome://settings/')]
    tabs = Launcher.list_tabs(pages=pages, failed_url_by_page={failed_page: 'https://b.example/'})
    assert tabs == ['https://a.example/', 'https://b.example/']


@pytest.mark.parametrize(
    ('url', 'expected'),
    [
        ('example.com/login', 'https://example.com/login'),
        ('localhost:3000', 'http://localhost:3000'),
        ('http://example.com', 'http://example.com'),
        ('about:blank', 'about:blank'),
        ('data:text/html,hi', 'data:text/html,hi'),
    ],
)
def test_address_without_scheme_completed(url: str, expected: str):
    """Стартовая страница example.com открывается по https, локальный сервер — по http."""
    assert Launcher.complete_url(url) == expected


@pytest.mark.skipif(sys.platform == 'win32', reason='abs здесь — скрипт sh')
@pytest.mark.parametrize(
    ('output', 'error_type', 'message'),
    [
        (
            'abs does not start without its identity: "/p/fingerprint.json" is not a JSON object',
            FingerprintConfigError,
            'ABS did not take the identity of this profile: "/p/fingerprint.json" is not a JSON object. '
            'Fix the identity keys of the profile',
        ),
        ('Trace/BPT trap: 5', PlaywrightError, 'Trace/BPT trap: 5'),
    ],
)
async def test_refused_identity_explained(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    output: str,
    error_type: type[Exception],
    message: str,
):
    """abs без личности выходит с кодом 78 и строкой в stderr, пользователь видит причину, а не журнал patchright."""
    abs_path = tmp_path / 'abs'
    abs_path.write_text(f"#!/bin/sh\necho '{output}' >&2\nexit 78\n", encoding='utf-8')
    abs_path.chmod(0o755)
    launcher = Launcher(Settings(abs_path=str(abs_path)))
    with pytest.raises(error_type, match=re.escape(message)):
        await launcher.launch(
            profile=Profile(name='Shop', browser=BrowserKind.ABS),
            user_data_dir=tmp_path / 'profile',
            proxy=None,
            last_geo=None,
            headless=True,
            cdp=False,
            extension_paths=[],
        )
    assert issubclass(error_type, LAUNCH_ERRORS)


@pytest.mark.skipif(sys.platform == 'win32', reason='abs здесь — скрипт sh')
async def test_wrong_platform_refused_before_start(tmp_path: Path):
    """Старый abs с неизвестной ОС показал бы сам компьютер, поэтому браузер не запускается вообще."""
    started_path = tmp_path / 'started'
    abs_path = tmp_path / 'abs'
    abs_path.write_text(f'#!/bin/sh\ntouch "{started_path}"\n', encoding='utf-8')
    abs_path.chmod(0o755)
    store = Store(tmp_path / 'data')
    store.save_settings(Settings(abs_path=str(abs_path)))
    store.save_profile(
        Profile(name='Shop', browser=BrowserKind.ABS, fingerprint_config={'platform': 'windws'}),
    )
    with pytest.raises(FingerprintConfigError, match='unknown platform "windws"'):
        async with AsyncAntidetect('Shop', data_path=tmp_path / 'data', headless=True):
            pass
    with pytest.raises(FingerprintConfigError, match='unknown platform "windws"'):
        await asyncio.to_thread(Antidetect('Shop', data_path=tmp_path / 'data', headless=True).__enter__)
    assert not started_path.exists()


async def test_virtual_screen_has_window(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """На экране Xvfb окно настоящее: ключа, который пропускает ввод до первой отрисовки, у него нет."""
    launched = []

    async def start(display: VirtualDisplay):
        display.name = ':100'

    async def launch_context(_: Launcher, plan: LaunchPlan, options: dict):
        launched.append(options)
        raise PlaywrightError('Browser closed')

    monkeypatch.setattr(VirtualDisplay, 'start', start)
    monkeypatch.setattr(Launcher, '_launch_context', launch_context)
    monkeypatch.setattr(ChromeSetup, 'check_browser', lambda *_: None)
    with pytest.raises(PlaywrightError):
        await Launcher(Settings()).launch(
            profile=Profile(name='Shop', browser=BrowserKind.CHROMIUM),
            user_data_dir=tmp_path,
            proxy=None,
            last_geo=None,
            headless='virtual',
            cdp=False,
            extension_paths=[],
        )
    assert launched[0]['env']['DISPLAY'] == ':100'
    assert not launched[0]['headless']
    assert '--allow-pre-commit-input' not in launched[0]['args']


@pytest.fixture
def udp_proxy(monkeypatch: pytest.MonkeyPatch) -> Callable:
    """Прокси SOCKS5 с заданными IP выхода и ABS заданной сборки, которые отвечают без сети."""

    def set_up(
        udp_ip: str | None,
        tcp_ip: str | None = EXIT_IP,
        refuses_udp: bool = False,
        abs_version: str = '160.0.8195.45-1',
        udp_s: float = 0.0,
        location_s: float = 0.0,
        is_located: bool = True,
    ):
        async def check_udp(relay: SocksRelay):
            relay.refuses_udp = refuses_udp
            await asyncio.sleep(udp_s)
            relay.udp_exit_ip = udp_ip

        async def check_location(*_: object, **__: object) -> ProxyCheck:
            await asyncio.sleep(location_s)

            return ProxyCheck(is_ok=is_located, geo=GeoInfo(ip=EXIT_IP, country_code='DE', timezone='Europe/Berlin'))

        build = AbsBuild(version=abs_version, path=Path('/abs'), binary_path=Path('/abs/abs'))
        get_exit_ip = AsyncMock(return_value=tcp_ip)
        if not tcp_ip:
            get_exit_ip = AsyncMock(side_effect=GeoLookupError('no answer'))
        monkeypatch.setattr(AbsInstallation, 'find_newest_build', lambda self: build)
        monkeypatch.setattr(GeoLocator, 'get_exit_ip', get_exit_ip)
        monkeypatch.setattr(SocksRelay, 'check_udp', check_udp)
        monkeypatch.setattr(SocksRelay, 'start', AsyncMock(return_value=RELAY_URL))
        monkeypatch.setattr(Launcher, 'check_location', check_location)
        monkeypatch.setattr(Launcher, 'find_resolver', AsyncMock(return_value=None))

    return set_up


async def open_route(
    launcher: Launcher | None = None,
    browser: BrowserKind = BrowserKind.ABS,
    keeps_ip: bool = False,
    scheme: str = 'socks5',
    webrtc: WebRtcPolicy = WebRtcPolicy.PROXY_ONLY,
) -> ProxyRoute:
    """Путь запуска к прокси с паролем."""
    return await (launcher or Launcher(Settings())).open_route(
        profile=Profile(name='Shop', browser=browser, webrtc=webrtc),
        proxy=Proxy(scheme=scheme, host='198.51.100.1', port=1080, username='bob', password='pw'),
        last_geo=None,
        keeps_ip=keeps_ip,
    )


@pytest.mark.parametrize(('browser', 'keeps_ip', 'has_udp', 'has_relay'), [
    (BrowserKind.CHROMIUM, True, False, True),
    (BrowserKind.CHROMIUM, False, False, True),
    # abs сам входит в SOCKS5 с паролем: ретранслятор ему нужен только ради одного IP.
    (BrowserKind.ABS, True, False, True),
    (BrowserKind.ABS, False, False, False),
    # UDP через прокси умеет только сам abs: ретранслятор его отнял бы.
    (BrowserKind.ABS, True, True, False),
])
async def test_relay_serves_profile_with_one_ip(
    udp_proxy: Callable,
    browser: BrowserKind,
    keeps_ip: bool,
    has_udp: bool,
    has_relay: bool,
):
    """Ретранслятор встаёт там, где он нужен, и знает про сессию: сайты такого профиля он открывает по очереди."""
    udp_proxy(udp_ip=EXIT_IP if has_udp else None, refuses_udp=not has_udp)
    route = await open_route(browser=browser, keeps_ip=keeps_ip)
    assert route.browser_proxy == (RELAY_URL if has_relay else 'socks5://198.51.100.1:1080')
    assert bool(route.relay) is has_relay
    if has_relay:
        assert bool(route.relay.queue) is keeps_ip


@pytest.mark.parametrize('scheme', ['http', 'socks5'])
@pytest.mark.parametrize(('port', 'username', 'has_relay'), [
    (1080, None, False),
    (1080, 'bob', True),
    # Прокси на таком порту Chrome 160 не открывает: net::ERR_PROXY_CONNECTION_FAILED.
    (10080, None, True),
    (6667, None, True),
])
def test_relay_serves_port_that_chrome_refuses(scheme: str, port: int, username: str | None, has_relay: bool):
    """Порт, закрытый в Chrome, браузер не видит: он идёт в ретранслятор, а тот уже в прокси."""
    proxy = Proxy(scheme=scheme, host='203.0.113.7', port=port, username=username, password=username)
    assert Launcher(Settings()).need_relay(proxy, BrowserKind.CHROME) is has_relay


@pytest.mark.parametrize(('tcp_ip', 'udp_ip', 'has_quic', 'has_webrtc'), [
    (EXIT_IP, EXIT_IP, True, True),
    # Сайт увидел бы два IP, один у страницы, другой у WebRTC.
    (EXIT_IP, '198.51.100.9', False, False),
    # Дома бывают сразу IPv4 и IPv6: для WebRTC это один дом, для HTTP/3 нет.
    ('2001:db8::7', EXIT_IP, False, True),
    ('2001:db8::7', '2001:db8::7', True, True),
    ('2001:db8::7', '2001:db8::9', False, False),
    (EXIT_IP, '2001:db8::7', False, True),
    # Серверы STUN молчат или прокси отвечает поздно: чей IP увидит сайт, неизвестно.
    (EXIT_IP, None, False, False),
    (None, EXIT_IP, False, True),
])
async def test_sites_see_one_exit_ip(
    udp_proxy: Callable,
    tcp_ip: str | None,
    udp_ip: str | None,
    has_quic: bool,
    has_webrtc: bool,
):
    """HTTP/3 и WebRTC идут через UDP прокси, только если его IP тот же, что у страниц. Иначе UDP прячет ретранслятор."""
    udp_proxy(udp_ip=udp_ip, tcp_ip=tcp_ip)
    route = await open_route()
    assert (route.proxied_quic, route.proxied_udp) == (has_quic, has_webrtc)
    assert bool(route.relay) is not has_webrtc


async def test_old_place_is_no_exit_ip(udp_proxy: Callable):
    """Проверка места не прошла, взято прошлое место: IP страниц неизвестен, и UDP прокси спрятан."""
    udp_proxy(udp_ip=EXIT_IP, tcp_ip=None, is_located=False)
    route = await open_route()
    assert (route.proxied_quic, route.proxied_udp) == (False, False)
    assert route.relay


@pytest.mark.parametrize(('options', 'abs_version', 'has_quic', 'has_webrtc'), [
    # У липкой сессии каждый ретранслятор UDP может получить другой дом.
    ({'keeps_ip': True}, '160.0.8195.45-1', False, True),
    ({'scheme': 'http'}, '160.0.8195.45-1', False, False),
    ({}, '159.0.8154.113-7', False, True),
    ({'webrtc': WebRtcPolicy.DISABLED}, '160.0.8195.45-1', True, False),
])
async def test_udp_of_proxy_needs_right_launch(
    udp_proxy: Callable,
    options: dict,
    abs_version: str,
    has_quic: bool,
    has_webrtc: bool,
):
    """HTTP/3 не включается у липкой сессии, у прокси HTTP и у старой ABS, а выключенный WebRTC ему не мешает."""
    udp_proxy(udp_ip=EXIT_IP, abs_version=abs_version)
    route = await open_route(**options)
    assert (route.proxied_quic, route.proxied_udp) == (has_quic, has_webrtc)


@pytest.mark.parametrize(('location_s', 'udp_s', 'is_in_time'), [
    (0.0, 0.0, True),
    # Пока идёт проверка места, ответа про UDP можно ждать дольше.
    (0.6, 0.4, True),
    (0.0, 5.0, False),
])
async def test_silent_udp_does_not_hold_start(
    udp_proxy: Callable,
    location_s: float,
    udp_s: float,
    is_in_time: bool,
):
    """Проверка UDP держит запуск не дольше отведённого. Без ответа UDP прячет ретранслятор: ABS спросит прокси сам."""
    udp_proxy(udp_ip=EXIT_IP, udp_s=udp_s, location_s=location_s)
    launcher = Launcher(Settings())
    launcher.udp_wait_s = 0.2
    async with asyncio.timeout(2.0):
        route = await open_route(launcher)
    assert (route.proxied_quic, route.proxied_udp) == (is_in_time, is_in_time)
    assert bool(route.relay) is not is_in_time


@pytest.mark.parametrize(('udp_ip', 'refuses_udp', 'udp_s', 'has_webrtc'), [
    (EXIT_IP, False, 0.0, True),
    ('198.51.100.9', False, 0.0, False),
    (None, False, 0.0, False),
    (None, True, 0.0, False),
    # Прокси ответит, но уже после запуска.
    ('198.51.100.9', False, 5.0, False),
])
async def test_check_says_what_launch_does(
    udp_proxy: Callable,
    udp_ip: str | None,
    refuses_udp: bool,
    udp_s: float,
    has_webrtc: bool,
):
    """«Check» спрашивает прокси про UDP по тем же правилам и с тем же пределом времени, что и запуск."""
    udp_proxy(udp_ip=udp_ip, refuses_udp=refuses_udp, udp_s=udp_s)
    launcher = Launcher(Settings())
    launcher.udp_wait_s = 0.2
    route = await open_route(launcher)
    is_carried = await launcher.check_proxied_udp(
        profile=Profile(name='Shop', browser=BrowserKind.ABS),
        proxy=Proxy(scheme='socks5', host='198.51.100.1', port=1080, username='bob', password='pw'),
        exit_ip=EXIT_IP,
    )
    assert (route.proxied_udp, is_carried) == (has_webrtc, has_webrtc)
    assert route.hides_udp is not (has_webrtc or refuses_udp)


@pytest.mark.parametrize('is_async', [True, False])
async def test_route_reaches_plan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, is_async: bool):
    """Приложение и библиотека передают путь к прокси в план запуска."""
    seen: list[tuple] = []

    def generate_plan(*_: object, browser_proxy: str, proxied_udp: bool, proxied_quic: bool, **__: object):
        seen.append((browser_proxy, proxied_udp, proxied_quic))
        raise RelayError('The plan is not needed further')

    route = ProxyRoute(check=ProxyCheck(is_ok=True), browser_proxy=RELAY_URL, proxied_udp=True, proxied_quic=True)
    monkeypatch.setattr(ChromeSetup, 'generate_plan', generate_plan)
    monkeypatch.setattr(ChromeSetup, 'check_browser', lambda *_: None)
    monkeypatch.setattr(Launcher, 'open_route', AsyncMock(return_value=route))
    target = LaunchTarget(
        profile=Profile(name='Shop', browser=BrowserKind.ABS),
        user_data_dir=tmp_path,
        proxy=Proxy(scheme='socks5', host='203.0.113.7', port=1080),
        last_geo=None,
        extension_paths=[],
        keeps_ip=False,
    )
    if is_async:
        launch = Launcher(Settings()).launch(**target._asdict(), headless=True, cdp=False)
    else:
        session = Antidetect(browser='chromium', user_data_dir=tmp_path)
        session.loop_thread = LoopThread()
        session.loop_thread.start()
        launch = asyncio.to_thread(session._prepare_plan, setup=ChromeSetup(Settings()), target=target)
    with pytest.raises(RelayError):
        await launch
    assert seen == [(RELAY_URL, True, True)]
    if not is_async:
        session.loop_thread.stop()


async def test_closed_profile_opens_without_place():
    """Cookies закрытого профиля и «Check» открывают копию без сети: места выхода нет, и запуск из-за пояса не отказывает."""
    launcher = Launcher(Settings())
    launcher.locator = KnownLocation(None)
    check = await launcher.check_location(proxy=CHECK_PROXY, last_geo=None)
    assert check.is_ok
    assert check.geo is None


@pytest.mark.parametrize('is_async', [True, False])
@pytest.mark.parametrize(('is_proxy_ok', 'timezone', 'failure'), [
    (True, None, GeoLookupError),
    (True, 'Europe/Berlin', RelayError),
    # Прокси не отвечает, а пояса нет и в месте, которое сохранил прошлый запуск.
    (False, None, GeoLookupError),
])
async def test_start_without_timezone_of_exit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    is_async: bool,
    is_proxy_ok: bool,
    timezone: str | None,
    failure: type[Exception],
):
    """Пояса выхода никто не знает: профиль без своего пояса не открывается, иначе сайт увидит пояс компьютера."""
    geo = GeoInfo(ip='203.0.113.7', country_code='DE', timezone='')
    check = ProxyCheck(is_ok=is_proxy_ok, geo=geo if is_proxy_ok else None)
    monkeypatch.setattr(GeoLocator, 'check_proxy', AsyncMock(return_value=check))
    monkeypatch.setattr(Launcher, 'find_resolver', AsyncMock(side_effect=RelayError('The start goes on')))
    monkeypatch.setattr(ChromeSetup, 'check_browser', lambda *_: None)
    target = LaunchTarget(
        profile=Profile(name='Shop', browser=BrowserKind.CHROMIUM, timezone=timezone),
        user_data_dir=tmp_path,
        proxy=Proxy(scheme='http', host='203.0.113.7', port=8080, username='bob', password='secret'),
        last_geo=geo,
        extension_paths=[],
        keeps_ip=False,
    )
    if is_async:
        launch = Launcher(Settings()).launch(**target._asdict(), headless=True, cdp=False)
    else:
        session = Antidetect(browser='chromium', user_data_dir=tmp_path)
        session.loop_thread = LoopThread()
        session.loop_thread.start()
        launch = asyncio.to_thread(session._prepare_plan, setup=ChromeSetup(Settings()), target=target)
    with pytest.raises(failure) as error:
        await launch
    if failure is GeoLookupError:
        assert str(error.value) == (
            'Proxy http://bob:***@203.0.113.7:8080 does not work: '
            'no service knows the time zone of its IP, set one in the profile'
        )
    if not is_async:
        session.loop_thread.stop()


@pytest.mark.parametrize('is_async', [True, False])
@pytest.mark.parametrize('output', [
    "Chromium sandboxing failed!\nTo avoid the sandboxing issue, use 'chromiumSandbox: false' option",
    '[7:7:1222/161607.1:FATAL:content/browser/zygote_host/zygote_host_impl_linux.cc:130] No usable sandbox! If you are running',
    'Failed to move to new namespace: PID namespaces supported, Network namespace supported, but failed: errno = Operation not permitted',
    'The SUID sandbox helper binary was found, but is not configured correctly.',
])
@pytest.mark.parametrize(('browser', 'advice'), [('chromium', 'let the browser make its sandbox.*Google Chrome'), ('abs', 'let ABS make its sandbox.*#install-on-linux')])
async def test_forbidden_sandbox_explained(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, is_async: bool, output: str, browser: str, advice: str,
):
    """Ubuntu и Docker не дают Chromium песочницу. Совет драйвера, поменять опцию patchright, пользователю не выполнить."""
    playwright = MagicMock(stop=AsyncMock() if is_async else MagicMock())
    playwright.chromium.launch_persistent_context.side_effect = PlaywrightError(
        f'BrowserType.launch_persistent_context: Failed to launch the browser process.\nBrowser logs:\n{output}',
    )
    monkeypatch.setattr('antidetect.launcher.async_playwright', lambda: MagicMock(start=AsyncMock(return_value=playwright)))
    monkeypatch.setattr('antidetect.library.sync_playwright', lambda: MagicMock(start=MagicMock(return_value=playwright)))
    monkeypatch.setattr(ChromeSetup, 'check_browser', lambda *_: None)
    library = AsyncAntidetect if is_async else Antidetect
    session = library(browser=browser, user_data_dir=tmp_path)
    with pytest.raises(PlaywrightError, match=f'^This system does not {advice}.*ANTIDETECT_NO_SANDBOX=1$'):
        await (session.__aenter__() if is_async else asyncio.to_thread(session.__enter__))


@pytest.mark.parametrize('is_async', [True, False])
async def test_missing_library_explained(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, is_async: bool):
    """На сервере без рабочего стола нет библиотек Chrome. Из 20 строк драйвера не понять, что ставить."""
    playwright = MagicMock(stop=AsyncMock() if is_async else MagicMock())
    playwright.chromium.launch_persistent_context.side_effect = PlaywrightError(
        'BrowserType.launch_persistent_context: Target page, context or browser has been closed\nBrowser logs:\n'
        '[pid=28][err] /home/user/abs/chrome: error while loading shared libraries: libnspr4.so: '
        'cannot open shared object file: No such file or directory',
    )
    monkeypatch.setattr('antidetect.launcher.async_playwright', lambda: MagicMock(start=AsyncMock(return_value=playwright)))
    monkeypatch.setattr('antidetect.library.sync_playwright', lambda: MagicMock(start=MagicMock(return_value=playwright)))
    monkeypatch.setattr(ChromeSetup, 'check_browser', lambda *_: None)
    library = AsyncAntidetect if is_async else Antidetect
    session = library(browser='chromium', user_data_dir=tmp_path)
    advice = f'has no libnspr4.so.* sudo {re.escape(sys.executable)} -m patchright install-deps chromium'
    with pytest.raises(BrowserUnavailableError, match=advice):
        await (session.__aenter__() if is_async else asyncio.to_thread(session.__enter__))


@pytest.mark.parametrize('has_started', [False, True])
@pytest.mark.parametrize('is_async', [True, False])
async def test_dead_driver_explained(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, is_async: bool, has_started: bool):
    """
    На старой системе node драйвера не запускается, а patchright отвечает голым Exception: из командной
    строки выходило 50 строк Python, в окне и API непонятная фраза.
    """
    end = Exception('Connection closed while reading from the driver')
    playwright = MagicMock(stop=AsyncMock() if is_async else MagicMock())
    playwright.chromium.launch_persistent_context.side_effect = end
    answer = {'return_value': playwright} if has_started else {'side_effect': end}
    monkeypatch.setattr('antidetect.launcher.async_playwright', lambda: MagicMock(start=AsyncMock(**answer)))
    monkeypatch.setattr('antidetect.library.sync_playwright', lambda: MagicMock(start=MagicMock(**answer)))
    monkeypatch.setattr(ChromeSetup, 'check_browser', lambda *_: None)
    library = AsyncAntidetect if is_async else Antidetect
    session = library(browser='chromium', user_data_dir=tmp_path)
    with pytest.raises(PlaywrightError, match='^The Playwright driver ended during the start. It needs macOS'):
        await (session.__aenter__() if is_async else asyncio.to_thread(session.__enter__))


async def test_busy_port_file_read_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Chrome в Windows ещё ставит файл порта на место, и чтение отвечает отказом: запуск ждёт, а не падает."""
    (tmp_path / 'DevToolsActivePort').write_text('9222\n/devtools/browser/1')
    read_text = Path.read_text
    refusals = [PermissionError(13, 'Permission denied'), FileNotFoundError(2, 'No such file or directory')]

    def read_busy(port_path: Path, encoding: str) -> str:
        if refusals:
            raise refusals.pop()

        return read_text(port_path, encoding=encoding)

    monkeypatch.setattr(Path, 'read_text', read_busy)
    cdp_url = await Launcher(Settings()).read_cdp_url(tmp_path)
    assert cdp_url == 'ws://127.0.0.1:9222/devtools/browser/1'


@pytest.mark.filterwarnings('ignore:Sites can still notice')
@pytest.mark.parametrize('is_async', [True, False])
async def test_display_known_before_preferences(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, is_async: bool):
    """Место и размер окна лежат в настройках браузера, поэтому экран браузера без окна известен до их записи."""
    display = HeadlessDisplay(width=1920, height=1080, scale=1.0, menu_bar_height=0, taskbar_height=48)

    def add_display(_: ChromeSetup, plan: LaunchPlan) -> LaunchPlan:
        return plan._replace(headless_display=display, window=(1100, 700))

    monkeypatch.setattr(ChromeSetup, 'add_headless_display', add_display)
    monkeypatch.setattr(ChromeSetup, 'check_browser', lambda *_: None)
    monkeypatch.setattr('antidetect.launcher.async_playwright', MagicMock(side_effect=PlaywrightError('No browser')))
    monkeypatch.setattr('antidetect.library.sync_playwright', MagicMock(side_effect=PlaywrightError('No browser')))
    library = AsyncAntidetect if is_async else Antidetect
    session = library(browser='chromium', user_data_dir=tmp_path, headless=True)
    with pytest.raises(PlaywrightError, match='No browser'):
        await (session.__aenter__() if is_async else asyncio.to_thread(session.__enter__))
    preferences = json.loads((tmp_path / 'Default' / 'Preferences').read_text(encoding='utf-8'))
    placement = preferences['browser']['window_placement']
    assert (placement['right'] - placement['left'], placement['bottom'] - placement['top']) == (1100, 700)


@pytest.mark.skipif(sys.platform == 'win32', reason='abs здесь — скрипт sh')
async def test_folder_of_live_container_untouched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Профиль открыт в соседнем контейнере: его Chrome ещё пишет в папку, и мы не пишем туда ни файла."""

    def refuse(process: ChromeProcess, profile_name: str):
        raise OpenInContainerError(str(process.browser_path))

    monkeypatch.setattr(ChromeProcess, 'take_over_lock', refuse)
    abs_path = tmp_path / 'abs'
    abs_path.write_text('#!/bin/sh\n', encoding='utf-8')
    abs_path.chmod(0o755)
    store = Store(tmp_path / 'data')
    store.save_settings(Settings(abs_path=str(abs_path)))
    profile = store.save_profile(Profile(name='Shop', browser=BrowserKind.ABS))
    browser_path = store.determine_browser_path(profile)
    with pytest.raises(OpenInContainerError, match=re.escape(str(browser_path))):
        async with AsyncAntidetect('Shop', data_path=tmp_path / 'data', headless=True):
            pass
    with pytest.raises(OpenInContainerError, match=re.escape(str(browser_path))):
        await asyncio.to_thread(Antidetect('Shop', data_path=tmp_path / 'data', headless=True).__enter__)
    assert not list(browser_path.glob('**/*'))


@pytest.mark.skipif(sys.platform == 'win32', reason='SingletonLock Chrome ставит на macOS и Linux')
async def test_folder_of_other_program_untouched(tmp_path: Path):
    """
    Профиль уже открыт в другой программе: ошибка говорит это словами, а файлы живого браузера целы.
    Второй запуск стирал его вкладки и порт, переписывал настройки, и только потом Chrome отказывал.
    """
    abs_path = tmp_path / 'abs'
    abs_path.write_text('#!/bin/sh\n', encoding='utf-8')
    abs_path.chmod(0o755)
    store = Store(tmp_path / 'data')
    store.save_settings(Settings(abs_path=str(abs_path)))
    profile = store.save_profile(Profile(name='Shop', browser=BrowserKind.ABS))
    browser_path = store.determine_browser_path(profile)
    text_by_name = {
        'DevToolsActivePort': '9222\n/devtools/browser/1',
        'Default/Preferences': '{"browser": {}}',
        'Default/Sessions/Session_1': 'tabs',
        'Default/Extension State/LOCK': '',
    }
    for name, text in text_by_name.items():
        path = browser_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
    manager = ProfileManager(tmp_path / 'data')
    with (
        run_program(f'--user-data-dir={browser_path.resolve()}') as pid,
        open_databases(browser_path),
    ):
        os.symlink(f'{socket.gethostname()}-{pid}', browser_path / 'SingletonLock')
        with pytest.raises(OpenInProgramError, match='close it there first'):
            await AsyncAntidetect('Shop', data_path=tmp_path / 'data', headless=True).__aenter__()
        with pytest.raises(OpenInProgramError, match='close it there first'):
            await asyncio.to_thread(Antidetect('Shop', data_path=tmp_path / 'data', headless=True).__enter__)
        with pytest.raises(ProfileOpenElsewhereError, match='close it there first'):
            await manager.start(profile.profile_id, headless=True)
    files = {path for path in browser_path.glob('**/*') if path.is_file()}
    assert files == {browser_path / name for name in text_by_name}
    assert all((browser_path / name).read_text(encoding='utf-8') == text for name, text in text_by_name.items())


async def test_close_survives_repeated_cancel(tmp_path: Path):
    """
    Stop нажали дважды, пока браузер закрывается: закрытие всё равно доходит до конца. Раньше вторая
    отмена бросала драйвер, реле и экран работать до выхода из приложения.
    """
    session = make_session(tmp_path, Profile(name='Shop'), pages=[], headless=True)
    closed = asyncio.Event()
    session.context.close = AsyncMock(side_effect=closed.wait)
    session.playwright = AsyncMock()
    session.relay = AsyncMock()
    session.display = MagicMock()
    closing = asyncio.create_task(Launcher.close(session))
    for _ in range(3):
        await asyncio.sleep(0.01)
        closing.cancel()
    closed.set()
    with pytest.raises(asyncio.CancelledError):
        await closing
    session.playwright.stop.assert_awaited_once()
    session.relay.stop.assert_awaited_once()
    session.display.stop.assert_called_once()


async def test_lost_first_tab_stops_driver(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Браузер запустился, а первая вкладка умерла: драйвер с браузером не остаётся работать."""
    playwright = FakePlaywright()
    monkeypatch.setattr('antidetect.launcher.async_playwright', lambda: playwright)
    monkeypatch.setattr('antidetect.launcher.FocusGuard.attach', lambda context, has_real_focus: None)
    with pytest.raises(PlaywrightError):
        await Launcher(Settings())._launch_context(plan=make_plan(tmp_path), options={'focus_control': True})
    assert playwright.is_stopped


@pytest.mark.parametrize(
    ('browser', 'headless', 'has_sandbox', 'replaced'),
    [
        (BrowserKind.CHROME, False, True, 1),
        (BrowserKind.CHROME, True, False, 0),
        (BrowserKind.CHROMIUM, False, False, 0),
        (BrowserKind.ABS, False, True, 0),
        (BrowserKind.ABS, False, False, 1),
        (BrowserKind.ABS, True, False, 0),
    ],
)
async def test_tab_with_bar_replaced(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    browser: BrowserKind,
    headless: bool,
    has_sandbox: bool,
    replaced: int,
):
    """Плашка о ключе забирает у страниц первой вкладки 56 точек высоты. У abs она есть только в Docker, где Chrome работает без песочницы."""
    context = AsyncMock()
    playwright = FakePlaywright()
    playwright.launch_persistent_context = AsyncMock(return_value=context)
    replace_first_tab = AsyncMock()
    monkeypatch.setattr('antidetect.launcher.async_playwright', lambda: playwright)
    monkeypatch.setattr(Launcher, '_replace_first_tab', replace_first_tab)
    monkeypatch.setattr(ChromeSetup, 'is_sandbox_allowed', staticmethod(lambda: has_sandbox))
    plan = make_plan(tmp_path, browser=browser, headless=headless)
    options = {'focus_control': False}
    assert await Launcher(Settings())._launch_context(plan=plan, options=options) == (playwright, context)
    assert replace_first_tab.await_count == replaced


class FakeTab:
    """Вкладка Chrome: о новой странице драйвер узнаёт раньше, чем сам браузер отвечает о ней."""

    def __init__(self, answers: list[str | Exception]):
        self.answers = answers
        self.commands: list[str] = []

    def send(self, command: str, _params: dict | None = None) -> dict | None:
        self.commands.append(command)
        if command != 'Page.getNavigationHistory':
            return None

        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer

        return {'entries': [{'userTypedURL': url} for url in answer.split()]}


@pytest.mark.parametrize('is_async', [True, False])
@pytest.mark.parametrize(('error', 'answers', 'resets'), [
    (None, ['chrome://newtab/'], 1),
    (None, ['about:blank', 'about:blank chrome://newtab/', 'chrome://newtab/'], 3),
    (None, [PlaywrightError('Protocol error: Not attached to an active page'), 'chrome://newtab/'], 2),
    (PlaywrightError('Page.goto: net::ERR_BLOCKED_BY_ADMINISTRATOR'), [], 0),
])
async def test_own_tab_leaves_no_record(
    tmp_path: Path, is_async: bool, error: Exception | None, answers: list[str | Exception], resets: int,
):
    """Chrome хранит в меню «История» каждую закрытую вкладку, кроме той, что показала только страницу новой вкладки. Если политика компании её запретила, вкладка закрывается как обычно."""
    tab = FakeTab(list(answers))
    page = AsyncMock() if is_async else MagicMock()
    page.goto.side_effect = error
    page.context.new_cdp_session.return_value.send.side_effect = tab.send
    launcher = Launcher(Settings()) if is_async else Antidetect('shop', data_path=tmp_path)
    closing = launcher._close_own_tab(page)
    if is_async:
        await closing
    assert tab.commands.count('Page.resetNavigationHistory') == resets
    assert not tab.answers
    page.close.assert_called_once()


class FakeWindow:
    """Окно Chrome с первой вкладкой. Пока DevTools браузера открывает ещё одну, расширение открывает свою."""

    def __init__(self, is_async: bool, error: Exception | None):
        self.mock_class: type[MagicMock] = AsyncMock if is_async else MagicMock
        self.error = error
        self.context = self.mock_class()
        self.context.pages = [self.open_tab('first')]
        self.context.new_page.side_effect = lambda: self.context.pages.append(self.open_tab('plain'))
        self.context.new_cdp_session.side_effect = lambda tab: tab.devtools
        self.context.browser.new_browser_cdp_session.return_value.send.side_effect = self.create_target
        self.shown_when_first_closed = ''

    def close_tab(self, tab: MagicMock):
        """Убирает вкладку: вперёд выходит последняя."""
        self.context.pages.remove(tab)
        self.shown_when_first_closed = self.context.pages[-1].url

    def open_tab(self, target_id: str) -> MagicMock:
        """Открывает about:blank, адрес которой меняют goto и go_back."""
        tab = self.mock_class(url='about:blank', context=self.context, target_id=target_id)
        tab.goto.side_effect = self.error or (lambda url, **_: setattr(tab, 'url', url))
        tab.go_back.side_effect = lambda **_: setattr(tab, 'url', 'about:blank')
        tab.close.side_effect = lambda: self.close_tab(tab)
        tab.devtools = self.mock_class()
        tab.devtools.send.side_effect = lambda *_: {
            'targetInfo': {'targetId': target_id},
            'entries': [{'userTypedURL': tab.url}],
        }

        return tab

    def show_tabs(self, first_tab: MagicMock):
        """Меняет вкладку, которую расширение тут же закрыло, на его страницу и вкладку браузера."""
        self.context.pages[:] = [first_tab, self.open_tab('extension'), self.open_tab('own')]

    def create_target(self, command: str, params: dict) -> dict[str, str]:
        """Открывает вкладку позади остальных."""
        assert (command, params) == ('Target.createTarget', {'url': 'about:blank', 'background': True})
        closing_tab = self.open_tab('closing')
        closing_tab.devtools.send.side_effect = PlaywrightError('Target page, context or browser has been closed')
        first_tab = self.context.pages[0]
        first_tab.wait_for_timeout.side_effect = lambda _: self.show_tabs(first_tab)
        self.context.pages.append(closing_tab)

        return {'targetId': 'own'}


@pytest.mark.parametrize('is_async', [True, False])
@pytest.mark.parametrize(('error', 'shown', 'goes_back', 'target_ids'), [
    (None, 'chrome://newtab/', 1, ['extension', 'own']),
    (PlaywrightError('Page.goto: net::ERR_BLOCKED_BY_ADMINISTRATOR'), 'about:blank', 0, ['extension', 'plain']),
])
async def test_replaced_tab_has_cursor_in_address_bar(
    tmp_path: Path, is_async: bool, error: Exception | None, shown: str, goes_back: int, target_ids: list[str],
):
    """Chrome ставит курсор в адресную строку вкладки, которая вышла вперёд со страницей новой вкладки, иначе набранный адрес уходит в пустую страницу. Обратно вкладка идёт по своей истории: страница после goto('about:blank') не получает ничего с localhost. Если политика компании запретила страницу новой вкладки, профиль открывается без курсора."""
    window = FakeWindow(is_async=is_async, error=error)
    if is_async:
        await Launcher(Settings())._replace_first_tab(window.context)
    else:
        library = Antidetect('shop', data_path=tmp_path)
        library.context = window.context
        library._replace_first_tab()
    tab = window.context.pages[-1]
    assert (window.shown_when_first_closed, tab.url) == (shown, 'about:blank')
    assert [each.target_id for each in window.context.pages] == target_ids
    assert (tab.go_back.call_count, tab.goto.call_count) == (goes_back, goes_back)


async def test_new_tab_is_alone_in_history():
    """Страница новой вкладки открывается в пустой первой вкладке, и about:blank перед ней в истории не остаётся."""
    tab = FakeTab(['about:blank chrome://newtab/', 'chrome://newtab/'])
    context = AsyncMock(pages=[AsyncMock(url='about:blank'), AsyncMock(url='about:blank')])
    context.new_cdp_session.return_value.send.side_effect = tab.send
    await Launcher(Settings()).open_new_tab(SimpleNamespace(context=context))
    assert context.pages[0].goto.await_args.args == ('chrome://newtab/',)
    assert (tab.commands.count('Page.resetNavigationHistory'), tab.answers) == (2, [])
    context.pages[1].goto.assert_not_awaited()


@pytest.mark.parametrize('cancels', [1, 2])
async def test_cancelled_start_stops_driver(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cancels: int):
    """Stop нажали (или нажали дважды), пока поднимался драйвер: node не остаётся работать."""
    playwright = FakePlaywright()
    playwright.start_s = 0.1
    monkeypatch.setattr('antidetect.launcher.async_playwright', lambda: playwright)
    launch = asyncio.create_task(Launcher(Settings())._launch_context(plan=make_plan(tmp_path), options={}))
    for _ in range(cancels):
        await asyncio.sleep(0.03)
        launch.cancel()
    with pytest.raises(asyncio.CancelledError):
        await launch
    await asyncio.sleep(0.1)
    assert playwright.is_stopped


@pytest.mark.parametrize(
    ('has_commands', 'folder_names', 'warnings'),
    [
        (
            True,
            ['own', 'a,b'],
            ['The extension broken did not load, fix its folder or delete it. Chrome says: Manifest is not valid JSON.'],
        ),
        (False, ['own', 'a,b', 'broken'], []),
    ],
)
@pytest.mark.parametrize('is_async', [True, False])
async def test_extensions_left_go_through_devtools(
    tmp_path: Path,
    is_async: bool,
    has_commands: bool,
    folder_names: list[str],
    warnings: list[str],
):
    """Папки, которые ключ не загрузил, грузит DevTools. Причина отказа — в предупреждении, а Chrome без этих команд запускается как раньше."""
    devtools = FakeDevtools(own_path=tmp_path / 'own', has_commands=has_commands)
    plan = make_plan(tmp_path, extension_names=('own', 'a,b', 'broken'))
    caught = []
    if is_async:
        browser = SimpleNamespace(new_browser_cdp_session=AsyncMock(return_value=SimpleNamespace(
            send=AsyncMock(side_effect=devtools.send),
            detach=AsyncMock(side_effect=devtools.detach),
        )))
        session = SimpleNamespace(plan=plan, context=SimpleNamespace(browser=browser), warnings=caught)
        await Launcher(Settings())._load_extensions(session)
    else:
        session = Antidetect(browser='chromium', user_data_dir=tmp_path)
        session.plan, session.context = plan, SimpleNamespace(browser=devtools)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(session, '_warn_about_browser', caught.extend)
            session._load_extensions(ChromeSetup(Settings()))
    assert [Path(path).name for path in session.plan.extension_paths] == folder_names
    assert caught == warnings
    assert devtools.is_detached is has_commands


async def test_warning_as_error_closes_browser(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Предупреждения включены как ошибки: браузер, который уже открыт, закрывается."""
    session = SimpleNamespace(plan=None, warnings=[])
    closed = []

    async def launch(*_, **__):
        return session

    async def close(closed_session):
        closed.append(closed_session)

    def warn(*_):
        raise UserWarning('Device is ignored')

    monkeypatch.setattr(Launcher, 'launch', launch)
    monkeypatch.setattr(Launcher, 'close', close)
    monkeypatch.setattr(AsyncAntidetect, '_warn_about_browser', warn)
    with pytest.raises(UserWarning):
        await AsyncAntidetect(browser='chromium', user_data_dir=tmp_path).__aenter__()
    assert closed == [session]
