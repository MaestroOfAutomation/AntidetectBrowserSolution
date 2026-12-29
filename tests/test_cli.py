import importlib.util
import io
import json
import os
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from unittest.mock import Mock

import pytest
from loguru import logger

from antidetect import __version__
from antidetect.__main__ import main_gui
from antidetect.abs_install import AbsInstallation
from antidetect.browser import ChromeSetup
from antidetect.cli import Cli
from antidetect.constants import APP_CONTROL_WARNING, ENGINE_VERSION, TRANSFER_PASSWORD_ENV
from antidetect.gui.constants import OTHER_SYSTEM_TEXT
from antidetect.manager import ProfileManager
from antidetect.store import Store
from antidetect.structures import AbsBuild, EngineFile, GoogleParts, SubscriptionChange
from antidetect.subscription import Subscriptions
from antidetect.tunnel_engine import TunnelEngine
from tests.cookie_browser import SECRET, FakeBrowser, fake_launches, make_cookie
from tests.transfer_files import PASSWORD, quicken_keys
from tests.visit_browser import make_visit, read_pages, write_chrome

# Команда start, у которой браузер подменён, а после запуска или во время него приходит SIGTERM.
START_WITH_SIGTERM = """
import asyncio, os, signal, sys
from types import SimpleNamespace
from antidetect.cli import Cli
from antidetect.manager import ProfileManager


async def start(self, **_):
    asyncio.get_running_loop().call_later(float(sys.argv[3]), os.kill, os.getpid(), signal.SIGTERM)
    await asyncio.sleep(float(sys.argv[2]))
    plan = SimpleNamespace(timezone=None, headless=True)
    cdp_url = 'http://127.0.0.1:9222'
    return SimpleNamespace(closed=asyncio.Event(), proxy_check=None, cdp_url=cdp_url, plan=plan)


async def stop(self, profile_id):
    await asyncio.sleep(0.05)
    print('browser closed')


ProfileManager.start, ProfileManager.stop = start, stop
Cli().run(['--data', sys.argv[1], 'start', 'Shop'])
"""


def run_cli(monkeypatch: pytest.MonkeyPatch, data_path: Path, *argv: str, stdin: str = '') -> str:
    """Запускает команду CLI с отдельной папкой данных и возвращает её вывод."""
    output = io.StringIO()
    monkeypatch.setattr('sys.stdin', io.TextIOWrapper(io.BytesIO(stdin.encode()), encoding='utf-8'))
    monkeypatch.setattr('sys.stdout', output)
    Cli().run(['--data', str(data_path), *argv])

    return output.getvalue()


def run_cookies(monkeypatch: pytest.MonkeyPatch, data_path: Path, *argv: str, stdin: bytes = b'') -> bytes:
    """Запускает команду cookies с настоящими байтами на входе и выходе."""
    output = io.TextIOWrapper(io.BytesIO(), encoding='ascii')
    monkeypatch.setattr('sys.stdin', io.TextIOWrapper(io.BytesIO(stdin), encoding='ascii'))
    monkeypatch.setattr('sys.stdout', output)
    Cli().run(['--data', str(data_path), 'cookies', *argv])
    output.flush()

    return output.buffer.getvalue()


@pytest.fixture
def browser(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeBrowser:
    """Профили shop-1 и shop-2 и подставной браузер для них."""
    for name in ('shop-1', 'shop-2'):
        run_cli(monkeypatch, tmp_path, 'create', name)

    return fake_launches(monkeypatch)


def read_session_id(data_path: Path) -> str:
    """Id сессии профиля Shop, с которым он запустится."""
    manager = ProfileManager(data_path)

    return manager.sticky.determine_login(manager.store.get_profile('Shop')).session_id


def test_cli_adds_proxies_and_creates_profiles(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """proxies add читает список из stdin, create привязывает прокси, list показывает его без пароля."""
    added = run_cli(monkeypatch, tmp_path, 'proxies', 'add', '-', stdin='socks5://u:secret@1.2.3.4:1080\nbroken\n')
    assert 'Saved 1 proxies, skipped 1 lines' in added
    run_cli(monkeypatch, tmp_path, 'create', 'Shop', '--proxy', 'socks5://u:secret@1.2.3.4:1080', '--tag', 'shop')
    listed = run_cli(monkeypatch, tmp_path, 'list')
    assert 'Shop' in listed
    assert 'socks5://u:***@1.2.3.4:1080' in listed
    assert 'secret' not in listed
    proxies = run_cli(monkeypatch, tmp_path, 'proxies')
    assert proxies.count('1.2.3.4:1080') == 1


def test_created_profile_takes_default_browser(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, abs_state):
    """create без --browser даёт скачанный abs, а без него Google Chrome, как в 2.10."""
    for has_abs, browser in {False: 'chrome', True: 'abs'}.items():
        abs_state(has_abs=has_abs)
        run_cli(monkeypatch, tmp_path / browser, 'create', 'Shop')
        assert f' {browser} ' in run_cli(monkeypatch, tmp_path / browser, 'list')


@pytest.mark.parametrize(('has_abs', 'argv', 'line', 'has_hint'), [
    (False, (), 'on Google Chrome', True),
    (False, ('--browser', 'chrome'), 'on Google Chrome', False),
    (True, (), 'on ABS', False),
])
def test_create_names_browser(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, abs_state, capsys: pytest.CaptureFixture,
    has_abs: bool, argv: tuple[str, ...], line: str, has_hint: bool,
):
    """Профили Google Chrome показывают один компьютер: команда говорит это сразу, если браузер выбрала сама."""
    abs_state(has_abs=has_abs)
    created = run_cli(monkeypatch, tmp_path, 'create', 'Shop', *argv)
    assert created.endswith(f') {line}\n')
    assert ('antidetect abs install' in capsys.readouterr().err) is has_hint


def test_create_takes_color(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Цвет из команды сохраняется, без него профиль получает свой."""
    run_cli(monkeypatch, tmp_path, 'create', 'Shop', '--color', 'red')
    run_cli(monkeypatch, tmp_path, 'create', 'Mail')
    store = Store(tmp_path)
    assert [store.get_profile(name).color for name in ('Shop', 'Mail')] == ['red', 'teal']


@pytest.mark.skipif(sys.platform == 'win32', reason='в Windows chmod не закрывает папку от записи')
def test_closed_data_folder_explained(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture):
    """
    `docker compose up` на Linux создаёт docker-data от root, а приложение в образе работает от
    пользователя 1000. Вместо строк Python команда говорит, как отдать ему папку.
    """
    data_path = tmp_path / 'docker-data'
    data_path.mkdir(mode=0o500)
    with pytest.raises(SystemExit, match='1'):
        run_cli(monkeypatch, data_path, 'list')
    error = capsys.readouterr().err
    assert error.startswith('error: The data folder does not open')
    assert str(data_path) in error
    assert 'sudo chown 1000 docker-data' in error


def test_full_disk_has_no_advice_about_owner(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture,
):
    """Диск полный: команда называет причину, а совет сменить хозяина папки тут не помог бы."""
    full_disk = Mock(side_effect=OSError(28, 'No space left on device'))
    monkeypatch.setattr('antidetect.cli.ProfileManager', full_disk)
    with pytest.raises(SystemExit, match='1'):
        run_cli(monkeypatch, tmp_path, 'list')
    assert capsys.readouterr().err == 'error: [Errno 28] No space left on device\n'


@pytest.mark.skipif(sys.platform == 'win32', reason='os.kill ends the process at once on Windows')
@pytest.mark.parametrize(
    ('shell', 'start_s', 'is_closed'),
    [
        ((), 0.0, True),
        ((), 30.0, False),
        # Программе после & sh велит не замечать SIGINT.
        (('sh', '-c', '"$@" & wait $!', 'sh'), 0.0, True),
    ],
)
def test_start_closes_browser_on_sigterm(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, shell: tuple[str, ...], start_s: float, is_closed: bool,
):
    """docker stop шлёт SIGTERM: команда закрывает браузер, как по Ctrl+C, и запуск на полпути тоже обрывает."""
    run_cli(monkeypatch, tmp_path, 'create', 'Shop')
    process = subprocess.run(
        [*shell, sys.executable, '-c', START_WITH_SIGTERM, str(tmp_path), str(start_s), '0.1'],
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert ('browser closed' in process.stdout) is is_closed, process.stderr
    assert (process.returncode, 'Traceback' in process.stderr) == (130, False)


def test_script_reads_address_of_running_browser(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Адрес CDP приходит в трубу сразу, пока браузер открыт, а не когда он закроется."""
    run_cli(monkeypatch, tmp_path, 'create', 'Shop')
    command = [sys.executable, '-c', START_WITH_SIGTERM, str(tmp_path), '0', '60']
    with subprocess.Popen(command, stdout=subprocess.PIPE, text=True) as process:
        killer = threading.Timer(15.0, process.kill)
        killer.start()
        lines = [process.stdout.readline() for _ in range(2)]
        killer.cancel()
        process.kill()

    assert lines[1] == 'CDP: http://127.0.0.1:9222\n'


def test_subscription_is_added_and_updated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """proxies add берёт адрес подписки рядом с прокси, proxies update загружает её снова, секрета в выводе нет."""
    loaded: list[tuple[str, list[str]]] = []

    async def load(subscriptions: Subscriptions, url: str, tags: list[str]) -> SubscriptionChange:
        loaded.append((url, tags))
        servers = subscriptions.store.parser.parse_lines('trojan://s3cret@203.0.113.7:443#Berlin')[0]

        return subscriptions.store.take_subscription(url=url, servers=servers, tags=tags)

    monkeypatch.setattr(Subscriptions, 'load', load)
    lines = '203.0.113.9:8080\nhttps://sub.example/s/k3y\n'
    added = run_cli(monkeypatch, tmp_path, 'proxies', 'add', '--tag', 'vpn', stdin=lines)
    assert added.splitlines() == [
        'Saved 1 proxies, skipped 0 lines',
        'sub.example: 1 new servers, 0 changed, 0 removed, skipped 0 lines',
    ]
    updated = run_cli(monkeypatch, tmp_path, 'proxies', 'update')
    assert updated == 'sub.example: 0 new servers, 0 changed, 0 removed, skipped 0 lines\n'
    assert loaded == [('https://sub.example/s/k3y', ['vpn']), ('https://sub.example/s/k3y', [])]
    listed = run_cli(monkeypatch, tmp_path, 'proxies')
    assert 'trojan://***@203.0.113.7:443' in listed
    assert 's3cret' not in listed
    assert 'k3y' not in listed


def test_tunnel_installs_once(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """tunnel говорит, чего не хватает, tunnel install скачивает и показывает, куда."""
    monkeypatch.setattr(TunnelEngine, 'file', EngineFile(name='mihomo.gz', size_bytes=23_000_000, sha256=''))
    assert 'a free program of 23 MB' in run_cli(monkeypatch, tmp_path, 'tunnel')

    async def install(engine: TunnelEngine):
        engine.folder_path.mkdir(parents=True)
        engine.path.write_bytes(b'program')

    monkeypatch.setattr(TunnelEngine, 'install', install)
    installed = run_cli(monkeypatch, tmp_path, 'tunnel', 'install')
    assert installed == f'Mihomo {ENGINE_VERSION}  {TunnelEngine().path}\n'
    assert run_cli(monkeypatch, tmp_path, 'tunnel') == installed


def test_proxies_add_reads_file_not_stdin(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """proxies add с файлом берёт прокси из файла и не читает stdin."""
    proxies_path = tmp_path / 'proxies.txt'
    proxies_path.write_text('socks5://u:p@1.2.3.4:1080\n', encoding='utf-8')
    run_cli(monkeypatch, tmp_path / 'data', 'proxies', 'add', str(proxies_path), stdin='http://5.6.7.8:8080\n')
    listed = run_cli(monkeypatch, tmp_path / 'data', 'proxies')
    assert '1.2.3.4:1080' in listed
    assert '5.6.7.8' not in listed


@pytest.mark.parametrize('content', [
    '# мои прокси\nsocks5://u:p@203.0.113.10:1080\n'.encode('cp1251'),
    'socks5://u:p@203.0.113.10:1080\r\n'.encode('utf-16'),
    b'\xef\xbb\xbfsocks5://u:p@203.0.113.10:1080\n',
])
def test_proxies_add_reads_any_encoding(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, content: bytes):
    """Блокнот пишет комментарий в windows-1251, PowerShell 5.1 пишет UTF-16: прокси всё равно читаются."""
    proxies_path = tmp_path / 'proxies.txt'
    proxies_path.write_bytes(content)
    added = run_cli(monkeypatch, tmp_path / 'data', 'proxies', 'add', str(proxies_path))
    assert added == 'Saved 1 proxies, skipped 0 lines\n'


@pytest.mark.parametrize(('code_page', 'passwords'), [('cp1251', ['pass', 'ключ']), ('utf-8', ['pass'])])
def test_proxy_password_letters_are_not_lost(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, code_page: str, passwords: list[str],
):
    """Пароль кириллицей из файла Блокнота: на русской Windows он верный, а где букв не прочитать, строка пропущена."""
    monkeypatch.setattr('locale.getencoding', lambda: code_page)
    proxies_path = tmp_path / 'proxies.txt'
    proxies_path.write_bytes('203.0.113.10:1080:ann:pass\n203.0.113.11:1080:bob:ключ\n'.encode('cp1251'))
    added = run_cli(monkeypatch, tmp_path / 'data', 'proxies', 'add', str(proxies_path))
    assert f'Saved {len(passwords)} proxies, skipped {2 - len(passwords)} lines' in added
    store = ProfileManager(tmp_path / 'data').store
    assert sorted(store.parse_proxy(entry).password for entry in store.list_proxies()) == passwords


def test_list_without_proxies_exits_1(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture,
):
    """Ни одна строка не подошла: код 1 и верные формы, как у cookies import."""
    with pytest.raises(SystemExit, match='1'):
        run_cli(monkeypatch, tmp_path, 'proxies', 'add', stdin='nonsense\n')
    assert 'Write socks5://user:pass@host:port' in capsys.readouterr().err


def test_name_outside_code_page_written(tmp_path: Path):
    """Вывод в файл на английской Windows идёт в cp1252: list падал на имени кириллицей с трейсбэком."""
    command = [sys.executable, '-m', 'antidetect', '--data', str(tmp_path)]
    env = os.environ | {'PYTHONIOENCODING': 'cp1252'}
    created = subprocess.run([*command, 'create', 'Магазин'], env=env, capture_output=True, check=True)
    listed = subprocess.run([*command, 'list'], env=env, capture_output=True, check=True)
    escaped = 'Магазин'.encode('cp1252', errors='backslashreplace')
    assert escaped in created.stdout
    assert escaped in listed.stdout


@pytest.mark.skipif(sys.platform == 'win32', reason='в Windows закрытая труба даёт другую ошибку')
def test_closed_pipe_makes_no_noise(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """antidetect list | head закрывает трубу раньше конца списка: ни трейсбэка, ни кода 120."""
    run_cli(monkeypatch, tmp_path, 'create', 'Shop')
    read_end, write_end = os.pipe()
    os.close(read_end)
    process = subprocess.run(
        [sys.executable, '-m', 'antidetect', '--data', str(tmp_path), 'list'],
        stdout=write_end,
        stderr=subprocess.PIPE,
    )
    os.close(write_end)
    assert (process.returncode, process.stderr) == (0, b'')


def test_create_takes_what_window_takes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """create понимает proxy_id и адрес со ссылкой смены IP, --os выбирает компьютер для сайтов."""
    address = '203.0.113.10:1080:u:p[https://provider.example/rotate]'
    run_cli(monkeypatch, tmp_path, 'create', 'shop-1', '--proxy', address)
    [entry] = ProfileManager(tmp_path).store.list_proxies()
    run_cli(monkeypatch, tmp_path, 'create', 'shop-2', '--proxy', entry.proxy_id, '--os', 'windows')
    store = ProfileManager(tmp_path).store
    profile = store.get_profile('shop-2')
    assert entry.rotate_url == 'https://provider.example/rotate'
    assert (profile.proxy_id, profile.fingerprint_platform, profile.browser) == (entry.proxy_id, 'windows', 'abs')
    assert len(store.list_proxies()) == 1


@pytest.mark.parametrize(
    ('argv', 'error'),
    [
        (('create', ''), 'error: Give the profile a name\n'),
        (('create', 'Shop', '--proxy', 'http://u:***@203.0.113.10:80'), 'hidden behind ***'),
        (('create', 'Shop', '--browser', 'chrome', '--os', 'windows'), 'error: '),
        (('start', 'missing'), 'error: No profile missing\n'),
        (('create', 'Shop', '--proxy', 'socks4://1.2.3.4:1080'), 'Unsupported proxy type socks4: use http or socks5'),
        (('sticky', 'missing'), 'error: No profile missing\n'),
    ],
)
def test_cli_error_exits_1_without_traceback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    argv: tuple[str, ...],
    error: str,
):
    """Ошибка команды — строка error: в stderr и код 1, без трейсбэка."""
    stderr = io.StringIO()
    monkeypatch.setattr('sys.stderr', stderr)
    with pytest.raises(SystemExit) as stop:
        run_cli(monkeypatch, tmp_path, *argv)
    assert stop.value.code == 1
    assert error in stderr.getvalue()
    assert 'Traceback' not in stderr.getvalue()


def test_sticky_command_shows_and_switches(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """sticky показывает состояние, включает сессию с шаблоном и не печатает пароль."""
    run_cli(monkeypatch, tmp_path, 'create', 'Shop', '--sticky', '--proxy', 'http://bob:secret@proxy.example:80')
    assert run_cli(monkeypatch, tmp_path, 'sticky', 'Shop').startswith('unknown ')
    template = '{user}:{password}_s-{session}'
    turned_on = run_cli(monkeypatch, tmp_path, 'sticky', 'Shop', 'on', '--template', template)
    assert turned_on.startswith('active ')
    assert 'secret' not in turned_on + run_cli(monkeypatch, tmp_path, 'list')
    assert run_cli(monkeypatch, tmp_path, 'sticky', 'Shop', 'on', '--template', '').startswith('unknown ')
    assert run_cli(monkeypatch, tmp_path, 'sticky', 'Shop', 'off').startswith('off ')


def test_reset_command_tells_about_ip(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """reset чистит несколько профилей и говорит про адрес каждого, --keep-ip оставляет сессию."""
    stderr = io.StringIO()
    monkeypatch.setattr('sys.stderr', stderr)
    run_cli(monkeypatch, tmp_path, 'create', 'Shop', '--sticky', '--proxy', 'http://customer-bob:secret@pr.oxylabs.io:7777')
    run_cli(monkeypatch, tmp_path, 'create', 'Ads')
    login = read_session_id(tmp_path)
    kept = run_cli(monkeypatch, tmp_path, 'reset', 'Shop', '--keep-ip')
    assert kept == 'Reset Shop. No new exit IP: it stays as you asked.\n'
    assert read_session_id(tmp_path) == login
    lines = run_cli(monkeypatch, tmp_path, 'reset', 'Shop', 'Ads').splitlines()
    assert lines == [
        'Reset Shop. New exit IP at the next start: a new session of http://pr.oxylabs.io:7777.',
        'Reset Ads. No proxy: sites see the IP of this computer.',
    ]
    assert read_session_id(tmp_path) != login
    with pytest.raises(SystemExit):
        run_cli(monkeypatch, tmp_path, 'reset', 'Shop', 'missing')
    assert 'error: No profile missing' in stderr.getvalue()


def test_create_taken_name_adds_no_proxy(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Профиль с занятым именем не создаётся, и его прокси не остаётся в пуле."""
    run_cli(monkeypatch, tmp_path, 'create', 'Shop')
    monkeypatch.setattr('sys.stderr', io.StringIO())
    with pytest.raises(SystemExit):
        run_cli(monkeypatch, tmp_path, 'create', 'Shop', '--proxy', 'socks5://1.2.3.4:1080')
    assert '1.2.3.4' not in run_cli(monkeypatch, tmp_path, 'proxies')


def test_version_prints_package_version(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """--version печатает версию пакета: по ней сборка проверяет, что собрана нужная версия."""
    with pytest.raises(SystemExit) as stop:
        run_cli(monkeypatch, tmp_path, '--version')
    assert stop.value.code == 0
    assert sys.stdout.getvalue() == f'AntidetectBrowserSolution {__version__}\n'


@pytest.mark.parametrize(
    ('is_frozen', 'platform', 'is_native'),
    [
        (True, 'win32', True),
        (True, 'darwin', True),
        (True, 'linux', False),
        (False, 'darwin', False),
    ],
)
def test_native_window_only_in_built_app(monkeypatch, is_frozen: bool, platform: str, is_native: bool):
    """Своё окно без команды открывает только собранное приложение на Windows и macOS: на Linux у сборки нет pywebview."""
    if is_frozen:
        monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setattr(sys, 'platform', platform)
    assert Cli.is_native_default() is is_native


@pytest.mark.parametrize('custom_path', [None, '/srv/browsers'])
def test_built_app_browsers_in_user_cache(monkeypatch: pytest.MonkeyPatch, custom_path: str | None):
    """Собранное приложение ищет браузеры в кэше пользователя, куда их качает Download, а свой путь не трогает."""
    if custom_path is None:
        monkeypatch.delenv('PLAYWRIGHT_BROWSERS_PATH', raising=False)
    else:
        monkeypatch.setenv('PLAYWRIGHT_BROWSERS_PATH', custom_path)
    expected_path: str = custom_path or str(ChromeSetup.determine_browsers_path())
    monkeypatch.setenv('LD_LIBRARY_PATH', '/opt/app/_internal')
    Cli.prepare_frozen_env()
    assert os.environ['PLAYWRIGHT_BROWSERS_PATH'] == expected_path


@pytest.mark.parametrize('original_path', [None, '/usr/local/lib'])
def test_built_app_restores_library_path(monkeypatch: pytest.MonkeyPatch, original_path: str | None):
    """Chrome, запущенный собранным приложением на Linux, получает LD_LIBRARY_PATH, который был до загрузчика."""
    monkeypatch.setenv('PLAYWRIGHT_BROWSERS_PATH', '/srv/browsers')
    monkeypatch.setenv('LD_LIBRARY_PATH', '/opt/app/_internal')
    if original_path is None:
        monkeypatch.delenv('LD_LIBRARY_PATH_ORIG', raising=False)
    else:
        monkeypatch.setenv('LD_LIBRARY_PATH_ORIG', original_path)
    Cli.prepare_frozen_env()
    assert os.environ.get('LD_LIBRARY_PATH') == original_path


def test_shortcut_command_writes_paths(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """shortcut пишет путь ярлыка, shortcut --remove удаляет его и пишет тот же путь."""
    bin_path = tmp_path / 'tool' / 'bin'
    bin_path.mkdir(parents=True)
    (bin_path / 'antidetect-gui').touch()
    monkeypatch.setattr(sys, 'executable', str(bin_path / 'python'))
    monkeypatch.setattr(sys, 'platform', 'linux')
    monkeypatch.setenv('XDG_DATA_HOME', str(tmp_path / 'share'))
    entry_path = tmp_path / 'share' / 'applications' / 'antidetect-browser-solution.desktop'
    assert run_cli(monkeypatch, tmp_path / 'data', 'shortcut') == f'{entry_path}\n'
    assert entry_path.exists()
    assert run_cli(monkeypatch, tmp_path / 'data', 'shortcut', '--remove') == f'{entry_path}\n'
    assert not entry_path.exists()


def test_run_without_console_writes_to_devnull(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Ярлык Windows запускает приложение без консоли, sys.stdout = None: CLI пишет в devnull и не падает."""
    monkeypatch.setattr('sys.stdout', None)
    monkeypatch.setattr('sys.stderr', None)
    with pytest.raises(SystemExit) as stop:
        Cli().run(['--data', str(tmp_path), '--version'])
    assert stop.value.code == 0
    assert sys.stdout.name == os.devnull
    assert sys.stderr.name == os.devnull
    logger.remove()
    sys.stdout.close()
    sys.stderr.close()


@pytest.mark.parametrize(
    ('platform', 'has_pywebview', 'argv'),
    [
        ('darwin', True, ['gui', '--native']),
        ('win32', True, ['gui', '--native']),
        ('darwin', False, ['gui']),
        ('linux', True, ['gui']),
    ],
)
def test_gui_script_native_with_pywebview(
    monkeypatch: pytest.MonkeyPatch,
    platform: str,
    has_pywebview: bool,
    argv: list[str],
):
    """Ярлык открывает своё окно, когда pywebview стоит на Windows или macOS, иначе вкладку браузера."""
    find_spec = importlib.util.find_spec
    runs = []
    monkeypatch.setattr(sys, 'platform', platform)
    monkeypatch.setattr(
        importlib.util,
        'find_spec',
        lambda name: (object() if has_pywebview else None) if name == 'webview' else find_spec(name),
    )
    monkeypatch.setattr(Cli, 'run', lambda cli, arguments: runs.append(arguments))
    main_gui()
    assert runs == [argv]


@pytest.mark.parametrize('port', ['99999', '0', 'app'])
def test_wrong_port_explained(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture, port: str):
    """gui --port 99999 отвечает одной строкой, а не OverflowError с трейсбэком."""
    with pytest.raises(SystemExit, match='2'):
        run_cli(monkeypatch, tmp_path, 'gui', '--no-show', '--port', port)
    assert 'a port is a number from 1 to 65535' in capsys.readouterr().err


def test_open_host_needs_token(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """--host 0.0.0.0 без токена открыл бы профили всей сети: команда отказывает и называет --token."""
    stderr = io.StringIO()
    monkeypatch.setattr('sys.stderr', stderr)
    monkeypatch.setattr('antidetect.cli.CONTAINER_MARK_PATHS', ())
    monkeypatch.delenv('ANTIDETECT_TOKEN', raising=False)
    with pytest.raises(SystemExit) as stop:
        run_cli(monkeypatch, tmp_path, 'gui', '--host', '0.0.0.0', '--no-show')
    assert stop.value.code == 1
    assert '--token' in stderr.getvalue()


def test_list_survives_missing_proxy(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Прокси профиля пропал из пула: список профилей работает и говорит об этом."""
    run_cli(monkeypatch, tmp_path, 'create', 'Shop', '--proxy', 'socks5://203.0.113.5:1080')
    (tmp_path / 'proxies.json').write_text('[]', encoding='utf-8')
    assert 'proxy is gone' in run_cli(monkeypatch, tmp_path, 'list')


@pytest.mark.parametrize(('file_name', 'options', 'start'), [
    ('cookies.json', [], b'[\n  {'),
    ('cookies.txt', [], b'# Netscape HTTP Cookie File\n'),
    ('state', ['--format', 'playwright'], b'{\n  "cookies"'),
])
def test_cookies_move_through_file(monkeypatch, tmp_path: Path, browser: FakeBrowser, file_name: str, options: list[str], start: bytes):
    """Имя файла выбирает формат, файл виден только хозяину, даже если лежал открытым всем, другой профиль берёт из него всё."""
    run_cookies(monkeypatch, tmp_path, 'import', 'shop-1', '-', stdin=json.dumps([make_cookie('имя', value='знач=1')]).encode())
    path = tmp_path / file_name
    path.touch(mode=0o644)
    assert run_cookies(monkeypatch, tmp_path, 'export', 'shop-1', str(path), *options) == b''
    assert path.read_bytes().startswith(start)
    assert b'\r' not in path.read_bytes()
    if sys.platform != 'win32':
        assert path.stat().st_mode & 0o777 == 0o600
    answer = run_cli(monkeypatch, tmp_path, 'cookies', 'import', 'shop-2', str(path))
    assert answer == 'Saved 1 cookie in shop-2, skipped 0\n'
    left, right = (run_cookies(monkeypatch, tmp_path, 'export', name, '-') for name in ('shop-1', 'shop-2'))
    assert left == right


def test_exported_stdout_is_only_json(monkeypatch, tmp_path: Path, browser: FakeBrowser, capsys: pytest.CaptureFixture):
    """В stdout только JSON в UTF-8 при любой кодировке консоли, заметки и логи в stderr и без значений."""
    cookies = [make_cookie('sid', value='вход'), make_cookie('chat', 'widget.example', partitionKey='https://shop.example')]
    run_cookies(monkeypatch, tmp_path, 'import', 'shop-1', '-', stdin=json.dumps(cookies).encode())
    browser.bound_answer = [{'key': {'site': 'https://bank.example', 'id': 'a1'}}]
    browser_path = next(tmp_path.glob('profiles/*/browser'))
    (browser_path / 'Default' / 'Device Bound Sessions').write_bytes(b'sessions')
    browser.foreign_domains = {'widget.example'}
    exported = run_cookies(monkeypatch, tmp_path, 'export', 'shop-1', '-', '--format', 'playwright')
    assert [cookie['value'] for cookie in json.loads(exported)['cookies']] == ['вход']
    notes = capsys.readouterr().err
    assert 'Cookies of shop-1 that Chrome cannot read: 1. Another computer' in notes
    assert 'Tied to this profile: the login of bank.example.' in notes
    assert 'вход' not in notes


def test_export_of_unknown_site_exits_1(monkeypatch, tmp_path: Path, browser: FakeBrowser, capsys: pytest.CaptureFixture):
    """Сайта в профиле нет: ошибка и код 1, пустой файл не появляется, а прежний остаётся как был."""
    run_cookies(monkeypatch, tmp_path, 'import', 'shop-1', '-', stdin=json.dumps([make_cookie('sid')]).encode())
    path = tmp_path / 'cookies.txt'
    for old_text in (None, 'old export'):
        if old_text:
            path.write_text(old_text)
        capsys.readouterr()
        with pytest.raises(SystemExit) as stop:
            Cli().run(['--data', str(tmp_path), 'cookies', 'export', 'shop-1', str(path), '--site', 'nothing.example'])
        captured = capsys.readouterr()
        assert (stop.value.code, captured.out) == (1, '')
        assert 'error: shop-1 has no cookies of nothing.example.\n' in captured.err
        assert (path.read_text() if path.exists() else None) == old_text


def test_partitioned_cookies_left_out_of_txt(monkeypatch, tmp_path: Path, browser: FakeBrowser, capsys: pytest.CaptureFixture):
    """В cookies.txt нет места для раздельных cookies: их число названо, а не потеряно молча."""
    cookies = [make_cookie('sid'), make_cookie('chat', 'widget.example', partitionKey='https://shop.example')]
    run_cookies(monkeypatch, tmp_path, 'import', 'shop-1', '-', stdin=json.dumps(cookies).encode())
    capsys.readouterr()
    run_cookies(monkeypatch, tmp_path, 'export', 'shop-1', str(tmp_path / 'cookies.txt'))
    notes = capsys.readouterr().err
    assert 'Saved 1 cookie of shop-1 in ' in notes
    assert 'Left out: 1. cookies.txt has no place for partitioned cookies, JSON has.' in notes


@pytest.mark.parametrize(('content', 'text'), [
    (f'Cookie: sid={SECRET}', 'error: This is a Cookie header'),
    ('', 'error: The file is empty. Export the cookies again.'),
    (json.dumps([make_cookie('late', expires=5)]), 'Saved 0 cookies in shop-1, skipped 1\n  ? 1: late of shop.example: it has expired\n'),
])
def test_failed_import_exits_1(monkeypatch, tmp_path: Path, browser: FakeBrowser, capsys: pytest.CaptureFixture, content: str, text: str):
    """Ничего не сохранено: причина и код 1, значения в тексте нет."""
    path = tmp_path / 'cookies.txt'
    path.write_text(content, encoding='utf-8')
    capsys.readouterr()
    with pytest.raises(SystemExit) as stop:
        Cli().run(['--data', str(tmp_path), 'cookies', 'import', 'shop-1', str(path)])
    captured = capsys.readouterr()
    assert stop.value.code == 1
    assert text in captured.out + captured.err
    assert SECRET not in captured.out + captured.err


@pytest.mark.parametrize(('argv', 'text'), [
    (['export', 'shop-9', '-'], 'error: No profile shop-9'),
    (['export', 'shop-1', '-', '--site', 'my shop'], 'error: "my shop" is not a site. Write one like shop.example.'),
    (['import', 'shop-1', 'no-such-file.json'], 'no-such-file.json'),
])
def test_wrong_cookie_command_explained(monkeypatch, tmp_path: Path, browser: FakeBrowser, capsys: pytest.CaptureFixture, argv: list[str], text: str):
    """Нет профиля, сайта или файла: строка с причиной вместо следа ошибки."""
    with pytest.raises(SystemExit) as stop:
        Cli().run(['--data', str(tmp_path), 'cookies', *argv])
    assert stop.value.code == 1
    assert text in capsys.readouterr().err


@pytest.fixture
def pages_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Файл истории профиля shop-1, пока пустой."""
    run_cli(monkeypatch, tmp_path, 'create', 'shop-1')
    manager = ProfileManager(tmp_path)
    path = manager.store.determine_browser_path(manager.store.find_profile('shop-1')) / 'Default' / 'History'
    write_chrome(path, [])

    return path


def test_history_of_other_browser(monkeypatch, tmp_path: Path, pages_path: Path):
    """Команда пишет, сколько посещений в профиле и почему не взяты остальные, повторный импорт не ошибка."""
    write_chrome(tmp_path / 'History', [
        make_visit('https://shop.example/', 'Shop'),
        make_visit('https://news.example/', 'News'),
        make_visit('https://old.example/', days=95.0),
        make_visit('chrome://settings/'),
    ])
    argv = ('browsing-history', 'import', 'shop-1', str(tmp_path / 'History'))
    left_out = '  left out 1: older than 90 days, the browser keeps nothing older\n  left out 1: without a web address or a time\n'
    assert run_cli(monkeypatch, tmp_path, *argv) == f'Saved 2 visits in shop-1\n{left_out}'
    assert run_cli(monkeypatch, tmp_path, *argv) == f'Saved 0 visits in shop-1\n  left out 2: known already\n{left_out}'
    assert list(read_pages(pages_path)) == ['https://shop.example/', 'https://news.example/']


@pytest.mark.parametrize(('name', 'content', 'text'), [
    ('shop-1', 'sid=1', 'error: There is no browsing history in this file. Choose the file History of Chrome'),
    ('shop-1', None, 'History.json'),
    ('shop-1', '{"Browser History": []}', 'Saved 0 visits in shop-1'),
    ('shop-9', '{"Browser History": []}', 'error: No profile shop-9'),
])
@pytest.mark.usefixtures('pages_path')
def test_failed_history_import_exits_1(tmp_path: Path, capsys: pytest.CaptureFixture, name: str, content: str | None, text: str):
    """Ничего не сохранено: строка с причиной и код 1."""
    path = tmp_path / 'History.json'
    if content is not None:
        path.write_text(content, encoding='utf-8')
    capsys.readouterr()
    with pytest.raises(SystemExit) as stop:
        Cli().run(['--data', str(tmp_path), 'browsing-history', 'import', name, str(path)])
    captured = capsys.readouterr()
    assert stop.value.code == 1
    assert text in captured.out + captured.err


def test_replace_deletes_old_cookies_of_site(monkeypatch, tmp_path: Path, browser: FakeBrowser):
    """--replace оставляет от сайта файла только то, что в файле, остальные сайты не трогает."""
    old = [make_cookie('sid'), make_cookie('way'), make_cookie('other', 'mail.example')]
    run_cookies(monkeypatch, tmp_path, 'import', 'shop-1', '-', stdin=json.dumps(old).encode())
    run_cookies(monkeypatch, tmp_path, 'import', 'shop-1', '-', '--replace', stdin=json.dumps([make_cookie('sid')]).encode())
    exported = json.loads(run_cookies(monkeypatch, tmp_path, 'export', 'shop-1', '-'))
    assert {cookie['name'] for cookie in exported} == {'sid', 'other'}


@pytest.fixture
def no_google_parts(monkeypatch: pytest.MonkeyPatch):
    """abs без частей Google Chrome: его папки на диске нет."""
    parts = GoogleParts(widevine_version=None, has_model_library=False)
    monkeypatch.setattr(AbsInstallation, 'determine_google_parts', lambda *_: parts)


@pytest.mark.usefixtures('no_google_parts')
@pytest.mark.parametrize('app_control', [1, 2])
def test_abs_status_names_app_control(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    abs_state: Callable,
    app_control: int,
):
    """Команда abs предупреждает о Smart App Control, только когда он блокирует программы без подписи."""

    async def find_no_release(_: AbsInstallation) -> None:
        return None

    abs_state(has_abs=True)
    monkeypatch.setattr(AbsInstallation, 'fetch_latest_release', find_no_release)
    monkeypatch.setattr(AbsInstallation, 'find_app_control_state', lambda _: app_control)
    assert (APP_CONTROL_WARNING in run_cli(monkeypatch, tmp_path, 'abs')) is (app_control == 1)


@pytest.mark.usefixtures('no_google_parts')
@pytest.mark.parametrize('app_control', [1, 2])
def test_app_control_is_named_before_install(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    abs_state: Callable,
    app_control: int,
):
    """Предупреждение стоит до установки: после неё человек уже скачал то, что Windows не запустит."""

    def install_archive(installation: AbsInstallation, **_: object) -> AbsBuild:
        print('unpacks')

        return installation.find_newest_build()

    abs_state(has_abs=True)
    monkeypatch.setattr(AbsInstallation, 'install_archive', install_archive)
    monkeypatch.setattr(AbsInstallation, 'find_app_control_state', lambda _: app_control)
    archive_path = tmp_path / 'abs-159.0.8154.113-1-macos-arm64.tar.xz'
    archive_path.touch()
    before, after = run_cli(monkeypatch, tmp_path, 'abs', 'install', str(archive_path)).split('unpacks')
    assert (APP_CONTROL_WARNING in before) is (app_control == 1)
    assert APP_CONTROL_WARNING not in after


def test_deleted_profile_comes_back_by_command(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
):
    """delete пишет, как вернуть профиль, эта команда работает, empty и --forever стирают навсегда."""
    created = run_cli(monkeypatch, tmp_path, 'create', 'shop-1')
    profile_id = created.partition('(')[2].partition(')')[0]
    assert run_cli(monkeypatch, tmp_path, 'delete', 'shop-1') == 'Deleted shop-1\n'
    assert f'antidetect trash restore {profile_id}' in capsys.readouterr().err
    assert f'{profile_id}  shop-1 ' in run_cli(monkeypatch, tmp_path, 'trash')
    run_cli(monkeypatch, tmp_path, 'create', 'shop-1')
    assert run_cli(monkeypatch, tmp_path, 'trash', 'restore', profile_id) == 'Restored shop-1 2\n'
    assert 'Another profile is called shop-1 now' in capsys.readouterr().err
    run_cli(monkeypatch, tmp_path, 'delete', 'shop-1')
    assert run_cli(monkeypatch, tmp_path, 'trash', 'empty') == 'Deleted for good: 1\n'
    run_cli(monkeypatch, tmp_path, 'delete', 'shop-1 2', '--forever')
    assert run_cli(monkeypatch, tmp_path, 'trash') == 'The trash is empty\n'


@pytest.mark.parametrize('argv', [('trash',), ('delete', 'shop-2')])
def test_commands_clean_trash(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, argv: tuple[str, ...]):
    """Без окна просроченный профиль стирают сами команды."""
    run_cli(monkeypatch, tmp_path, 'create', 'shop-1')
    run_cli(monkeypatch, tmp_path, 'create', 'shop-2')
    run_cli(monkeypatch, tmp_path, 'delete', 'shop-1')
    [mark_path] = tmp_path.glob('profiles/*/*/trash.json')
    mark_path.write_text('{"deleted_at": "2020-01-01T00:00:00Z"}', encoding='utf-8')
    run_cli(monkeypatch, tmp_path, *argv)
    assert not mark_path.parent.exists()


@pytest.mark.parametrize(('argv', 'code'), [(['restore'], 2), (['restore', 'shop-9'], 1)])
def test_restore_of_unknown_profile(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, argv: list[str], code: int):
    """Вернуть нечего: код ошибки, а не след в консоли."""
    with pytest.raises(SystemExit) as stopped:
        run_cli(monkeypatch, tmp_path, 'trash', *argv)
    assert stopped.value.code == code


@pytest.fixture
def quick_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, browser: FakeBrowser) -> Path:
    """Место для файла с профилями, пароль в переменной окружения."""
    quicken_keys(monkeypatch)
    monkeypatch.setenv(TRANSFER_PASSWORD_ENV, PASSWORD)

    return tmp_path / 'shops.absprofiles'


def test_profiles_move_with_logins(monkeypatch, tmp_path: Path, quick_file: Path, capsys: pytest.CaptureFixture):
    """Два профиля одной командой уходят в файл и приходят в другую папку данных, пароля в выводе нет."""
    run_cookies(monkeypatch, tmp_path, 'import', 'shop-1', '-', stdin=json.dumps([make_cookie('sid', value='вход')]).encode())
    sent = run_cli(monkeypatch, tmp_path, 'profiles', 'export', str(quick_file), 'shop-1', 'shop-2', 'shop-1')
    taken = run_cli(monkeypatch, tmp_path / 'new', 'profiles', 'import', str(quick_file))
    assert [line for line in sent.splitlines() if not line.startswith(' ')] == ['shop-1', 'shop-2']
    assert [line for line in taken.splitlines() if not line.startswith(' ')] == ['shop-1', 'shop-2']
    assert json.loads(run_cookies(monkeypatch, tmp_path / 'new', 'export', 'shop-1', '-'))[0]['value'] == 'вход'
    notes = capsys.readouterr().err
    assert 'one computer at a time' in notes
    assert OTHER_SYSTEM_TEXT not in notes
    assert PASSWORD not in sent + taken + notes


@pytest.mark.parametrize(('typed', 'problem'), [
    ([PASSWORD, 'another one'], 'The two passwords are not the same.'),
    (['short', 'short'], 'Take a password of 8 characters or more'),
    (None, f'Put the password of the file into {TRANSFER_PASSWORD_ENV}'),
])
def test_password_of_file_is_typed_twice(monkeypatch, tmp_path: Path, quick_file: Path, capsys, typed: list[str] | None, problem: str):
    """Без переменной пароль спрашивают дважды, а без терминала говорят, куда его положить."""
    monkeypatch.delenv(TRANSFER_PASSWORD_ENV)
    monkeypatch.setattr('sys.stdin', Mock(isatty=lambda: typed is not None))
    monkeypatch.setattr('antidetect.cli.getpass.getpass', Mock(side_effect=typed))
    with pytest.raises(SystemExit):
        Cli().run(['--data', str(tmp_path), 'profiles', 'export', str(quick_file), 'shop-1'])
    assert problem in capsys.readouterr().err
    assert not quick_file.exists()


def test_old_file_is_not_overwritten(monkeypatch, tmp_path: Path, quick_file: Path, capsys: pytest.CaptureFixture):
    """В прежнем файле могут быть единственные входы: команда называет его и не трогает."""
    quick_file.write_bytes(b'old')
    with pytest.raises(SystemExit):
        Cli().run(['--data', str(tmp_path), 'profiles', 'export', str(quick_file), 'shop-1'])
    assert f'error: {quick_file} is there already' in capsys.readouterr().err
    assert quick_file.read_bytes() == b'old'


@pytest.mark.parametrize(('password', 'content', 'problem'), [
    ('wrong password', None, 'password'),
    (PASSWORD, b'{"settings": {}}', 'This is not a file of Export with logins.'),
    (PASSWORD, None, 'The file is damaged or not whole'),
])
def test_wrong_file_of_profiles(monkeypatch, tmp_path: Path, quick_file: Path, capsys, password: str, content: bytes | None, problem: str):
    """Неверный пароль, чужой или обрезанный файл: одна строка о причине, профилей не прибавилось."""
    run_cli(monkeypatch, tmp_path, 'profiles', 'export', str(quick_file), 'shop-1')
    if content:
        quick_file.write_bytes(content)
    elif password == PASSWORD:
        quick_file.write_bytes(quick_file.read_bytes()[:-5])
    monkeypatch.setenv(TRANSFER_PASSWORD_ENV, password)
    with pytest.raises(SystemExit):
        Cli().run(['--data', str(tmp_path / 'new'), 'profiles', 'import', str(quick_file)])
    [error] = [line for line in capsys.readouterr().err.splitlines() if line.startswith('error: ')]
    assert problem in error
    assert not ProfileManager(tmp_path / 'new').store.profile_by_id


def test_file_of_other_system_is_named(monkeypatch, tmp_path: Path, quick_file: Path, capsys: pytest.CaptureFixture):
    """Файл с другой системы: команда предупреждает, что сайт может попросить подтвердить вход."""
    with monkeypatch.context() as other_system:
        other_system.setattr('antidetect.profile_export.sys', Mock(platform='haiku'))
        run_cli(other_system, tmp_path, 'profiles', 'export', str(quick_file), 'shop-1')
    run_cli(monkeypatch, tmp_path / 'new', 'profiles', 'import', str(quick_file))
    assert OTHER_SYSTEM_TEXT in capsys.readouterr().err


def test_logins_come_from_table_and_file(monkeypatch, tmp_path: Path, capsys: pytest.CaptureFixture):
    """Таблица паролей входит с командой, повтор ничего не меняет, общий файл открывается паролем на другом компьютере."""
    monkeypatch.setenv(TRANSFER_PASSWORD_ENV, PASSWORD)
    table_path = tmp_path / 'passwords.csv'
    table_path.write_text(
        'url,username,password\nhttps://shop.example/login,ann,Kq7-violet\nhttps://forum.example/,bob,x\nandroid://a@b/,eve,x\n',
        encoding='utf-8-sig',
    )
    outputs = [run_cli(monkeypatch, tmp_path, 'logins', 'import', str(table_path)) for _ in range(2)]
    assert outputs == ['2 added, 0 changed, 0 here already\n', '0 added, 0 changed, 2 here already\n']
    error = capsys.readouterr().err
    assert 'Line 4: ' in error
    file_path = tmp_path / 'logins.json'
    assert run_cli(monkeypatch, tmp_path, 'logins', 'export', str(file_path)) == 'Exported 2 logins\n'
    taken = run_cli(monkeypatch, tmp_path / 'new', 'logins', 'import', str(file_path))
    assert taken == '2 added, 0 united with those here\n'
    passwords = {login.password for login in ProfileManager(tmp_path / 'new').logins.list_logins()}
    assert passwords == {'Kq7-violet', 'x'}
    assert 'Kq7-violet' not in error + taken + file_path.read_text(encoding='utf-8')


@pytest.mark.parametrize(('arguments', 'problem'), [
    (('export', 'known'), 'is there already: choose another name'),
    (('import', 'picture'), 'is not a text: export a CSV file'),
    (('import', 'missing'), 'missing'),
    (('import', 'wrong'), 'damaged, or it is not a file with logins'),
])
def test_wrong_file_of_logins(monkeypatch, tmp_path: Path, capsys, arguments: tuple[str, str], problem: str):
    """Чужой или занятый файл: одна строка о причине, прежний файл цел."""
    monkeypatch.setenv(TRANSFER_PASSWORD_ENV, PASSWORD)
    # Кодировка Windows: в ней картинка читается без ошибки.
    monkeypatch.setattr('antidetect.ai.text_decoder.locale.getencoding', lambda: 'cp1251')
    for name, content in (('known', b'old'), ('picture', b'\x89PNG\r\n\x1a\n\x00\xff\xfe\x00'), ('wrong', b'{"settings": {}}')):
        (tmp_path / name).write_bytes(content)
    action, name = arguments
    with pytest.raises(SystemExit):
        Cli().run(['--data', str(tmp_path), 'logins', action, str(tmp_path / name)])
    assert problem in capsys.readouterr().err
    assert (tmp_path / 'known').read_bytes() == b'old'
