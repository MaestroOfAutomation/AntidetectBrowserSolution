import ast
import json
import os
import platform
import plistlib
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from antidetect import __version__, install
from antidetect.abs_install import AbsInstallation
from antidetect.constants import PAGE_ENV, REOPEN_ENV, UPDATED_TO_ENV, UPDATER_PATH
from antidetect.device import HostDevice
from antidetect.install import Installation, ShortcutError
from antidetect.structures import InstallKind
from antidetect.updater import Updater
from tests.conftest import needs_windows, start_server


@pytest.fixture
def gui_script(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Окружение инструмента с antidetect-gui рядом с Python, как его ставит uv tool install."""
    bin_path = tmp_path / "O'Brien" / 'bin'
    bin_path.mkdir(parents=True)
    for script_name in ('antidetect-gui', 'antidetect-gui.exe'):
        (bin_path / script_name).touch()
    monkeypatch.setattr(sys, 'executable', str(bin_path / 'python'))

    return bin_path / 'antidetect-gui'


def write_receipt(monkeypatch: pytest.MonkeyPatch, prefix_path: Path, requirements: str, entrypoints: str = ''):
    """Кладёт в окружение запись, по которой uv обновляет инструмент."""
    (prefix_path / 'uv-receipt.toml').write_text(
        f'[tool]\nrequirements = [{requirements}]\nentrypoints = [{entrypoints}]\n',
        encoding='utf-8',
    )
    monkeypatch.setattr(sys, 'prefix', str(prefix_path))


@pytest.fixture(autouse=True)
def rosetta_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Rosetta стоит на любой машине, где идут тесты: без неё приложение в Applications называется иначе."""
    rosetta_path = tmp_path / 'libRosettaRuntime'
    rosetta_path.touch()
    monkeypatch.setattr(install, 'ROSETTA_PATH', rosetta_path)

    return rosetta_path


@pytest.mark.parametrize(
    ('prefix', 'marker_path', 'kind'),
    [
        ('venv', 'main.py', InstallKind.CHECKOUT),
        ('venv', '.dockerenv', InstallKind.DOCKER),
        ('uv/tools/antidetect', 'uv/tools/antidetect/uv-receipt.toml', InstallKind.UV_TOOL),
        ('pipx/venvs/antidetect', 'pipx/venvs/antidetect/pipx_metadata.json', InstallKind.PIPX),
        ('uv/archive-v0/Xb3kQ', None, InstallKind.UVX),
        ('venv', None, InstallKind.PIP),
    ],
)
def test_install_kind_by_marker(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    prefix: str,
    marker_path: str | None,
    kind: InstallKind,
):
    """Вид установки виден по файлам, которые оставляют git, Docker, uv и pipx, и по кэшу uvx."""
    (tmp_path / prefix).mkdir(parents=True)
    if marker_path:
        (tmp_path / marker_path).touch()
    monkeypatch.setattr(install, 'ROOT_PATH', tmp_path)
    monkeypatch.setattr(install, 'DOCKER_MARKER_PATH', tmp_path / '.dockerenv')
    monkeypatch.setattr(sys, 'prefix', str(tmp_path / prefix))
    assert Installation.determine_kind() is kind


@pytest.mark.parametrize(
    ('version', 'is_newer'),
    [
        ('2.1.1', True),
        ('2.10.0', True),
        ('3.0', True),
        ('2.1.0', False),
        ('2.0.9', False),
        ('2.2.0rc1', False),
    ],
)
def test_is_newer_compares_numbers(monkeypatch: pytest.MonkeyPatch, version: str, is_newer: bool):
    """Новее только релиз с большим номером: 2.10 новее 2.9, пре-релиз не предлагается."""
    monkeypatch.setattr(install, '__version__', '2.1.0')
    assert Installation().is_newer(version) is is_newer


async def test_latest_version_from_index(monkeypatch: pytest.MonkeyPatch):
    """Предлагается то, что сейчас поставят uv и pip: готовое колесо в индексе PyPI, не снятое и не пре-релиз."""
    yanked_by_file = {
        'antidetect-2.9.0-py3-none-any.whl': False,
        'antidetect-2.10.0-py3-none-any.whl': False,
        'antidetect-2.10.1-py3-none-any.whl': 'Breaks profiles',
        'antidetect-3.0.0rc1-py3-none-any.whl': False,
        'antidetect-3.0.0.tar.gz': False,
    }
    files = [{'filename': name, 'yanked': yanked} for name, yanked in yanked_by_file.items()]
    body = json.dumps({'name': 'antidetect', 'files': files}).encode()
    requests: list[bytes] = []

    async def handle(reader, writer):
        requests.append(await reader.readuntil(b'\r\n\r\n'))
        kind = 'application/vnd.pypi.simple.v1+json'
        head = f'HTTP/1.1 200 OK\r\nContent-Type: {kind}\r\nContent-Length: {len(body)}\r\n\r\n'
        writer.write(head.encode() + body)
        await writer.drain()
        writer.close()

    server, port = await start_server(handle)
    monkeypatch.setattr(install, 'PYPI_INDEX_URL', f'http://127.0.0.1:{port}/simple/antidetect/')
    async with server:
        assert await Installation().fetch_latest_version() == '2.10.0'
    assert b'Accept: application/vnd.pypi.simple.v1+json\r\n' in requests[0]


def test_linux_shortcut_in_app_menu(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, gui_script: Path):
    """На Linux ярлык — .desktop в меню приложений: запускает antidetect-gui без терминала, с иконкой."""
    monkeypatch.setattr(sys, 'platform', 'linux')
    monkeypatch.setenv('XDG_DATA_HOME', str(tmp_path / 'share'))
    installation = Installation()
    entry_path = tmp_path / 'share' / 'applications' / 'antidetect-browser-solution.desktop'
    assert installation.create_shortcuts() == [entry_path]
    entry_by_key = dict(line.split('=', 1) for line in entry_path.read_text(encoding='utf-8').splitlines()[1:])
    assert entry_by_key['Exec'] == f'"{gui_script}"'
    assert entry_by_key['Terminal'] == 'false'
    assert Path(entry_by_key['Icon']).exists()
    assert installation.remove_shortcuts() == [entry_path]
    assert not entry_path.exists()


def test_macos_shortcut_is_app_bundle(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, gui_script: Path):
    """На macOS ярлык — приложение в ~/Applications: Info.plist, иконка и скрипт, который запускает antidetect-gui."""
    monkeypatch.setattr(sys, 'platform', 'darwin')
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    installation = Installation()
    bundle_path = tmp_path / 'Applications' / 'AntidetectBrowserSolution.app'
    assert installation.create_shortcuts() == [bundle_path]
    info = plistlib.loads((bundle_path / 'Contents' / 'Info.plist').read_bytes())
    launcher = (bundle_path / 'Contents' / 'MacOS' / info['CFBundleExecutable']).read_text(encoding='utf-8')
    assert launcher.startswith('#!/bin/sh\n')
    assert shlex.split(launcher.splitlines()[1])[-2:] == [str(gui_script), '$@']
    assert (bundle_path / 'Contents' / 'Resources' / info['CFBundleIconFile']).exists()
    assert installation.remove_shortcuts() == [bundle_path]
    assert installation.remove_shortcuts() == []


@pytest.mark.parametrize(('machine', 'start'), [('arm64', ['/usr/bin/arch', '-arm64']), ('x86_64', [])])
def test_app_bundle_starts_native(monkeypatch: pytest.MonkeyPatch, gui_script: Path, machine: str, start: list[str]):
    """
    macOS 15 открывает скрипт через Rosetta, и Python для ARM от этого уходит сам. На Маке с Intel
    и с Python для Intel arch -arm64 не нашёл бы, что запускать. Первой macOS берёт ту половину
    Python, в которой приложение уже работает: пакеты стоят для неё.
    """
    monkeypatch.setattr(platform, 'machine', lambda: machine)
    launcher = Installation._generate_app_launcher(gui_script)
    assert shlex.split(launcher.splitlines()[1]) == ['exec', *start, str(gui_script), '$@']
    info = plistlib.loads(Installation._generate_info_plist())
    assert info['LSArchitecturePriority'][0] == machine


@pytest.mark.skipif(not Path('/Library/Apple/usr/share/rosetta').exists(), reason='нет Rosetta')
def test_app_bundle_leaves_rosetta(tmp_path: Path):
    """Приложение открыто через Rosetta, как в macOS 15: программы из antidetect-gui всё равно родные."""
    script_path = tmp_path / 'antidetect-gui'
    script_path.write_text('#!/bin/sh\nuname -m\n', encoding='utf-8')
    script_path.chmod(0o755)
    launcher_path = tmp_path / 'launcher'
    launcher_path.write_text(Installation._generate_app_launcher(script_path), encoding='utf-8')
    completed = subprocess.run(
        ['/usr/bin/arch', '-x86_64', '/bin/sh', str(launcher_path)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert completed.stdout.strip() == platform.machine()


@pytest.mark.parametrize('is_own', [True, False])
def test_app_bundle_follows_update(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    gui_script: Path,
    is_own: bool,
):
    """После обновления приложение в ~/Applications получает новую иконку и версию, чужое не трогается."""
    monkeypatch.setattr(sys, 'platform', 'darwin')
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    installation = Installation()
    installation.refresh_app_bundle()
    assert not (tmp_path / 'Applications').exists()
    script_path = gui_script if is_own else tmp_path / 'venv' / 'bin' / 'antidetect-gui'
    contents_path = installation._write_app_bundle(script_path) / 'Contents'
    icon_path = contents_path / 'Resources' / 'antidetect.icns'
    icon_path.write_bytes(b'icon of 2.10')
    (contents_path / 'Info.plist').write_bytes(plistlib.dumps({'CFBundleShortVersionString': '2.10.0'}))
    os.utime(contents_path.parent, (1.0, 1.0))
    installation.refresh_app_bundle()
    info = plistlib.loads((contents_path / 'Info.plist').read_bytes())
    assert (info['CFBundleShortVersionString'] == __version__) is is_own
    assert (icon_path.read_bytes() != b'icon of 2.10') is is_own
    # macOS 15 помнит прежний Info.plist, пока папка приложения не станет новее.
    assert (contents_path.parent.stat().st_mtime > 1.0) is is_own


@pytest.mark.parametrize(
    ('machine', 'macos_version', 'has_rosetta', 'has_app', 'info', 'name'),
    [
        ('arm64', 15, False, True, {}, 'Antidetect Browser Solution.app'),
        ('arm64', 26, False, False, {}, 'Antidetect Browser Solution.app'),
        ('arm64', 15, False, True, {'LSArchitecturePriority': ['arm64']}, 'AntidetectBrowserSolution.app'),
        ('arm64', 15, True, True, {}, 'AntidetectBrowserSolution.app'),
        ('arm64', 27, False, True, {}, 'AntidetectBrowserSolution.app'),
        ('x86_64', 15, False, True, {}, 'AntidetectBrowserSolution.app'),
    ],
)
def test_app_without_rosetta_gets_other_name(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    gui_script: Path,
    rosetta_path: Path,
    machine: str,
    macos_version: int,
    has_rosetta: bool,
    has_app: bool,
    info: dict[str, list[str]],
    name: str,
):
    """
    macOS 15 и 26 без Rosetta не открывают приложение 3.0.1, а потом и любое другое на его месте.
    Новое приложение получает другое имя, старое из Applications уходит, следующее обновление имя
    не меняет. macOS 27 открывает и приложение 3.0.1, другое имя убрало бы его значок из Dock.
    """
    monkeypatch.setattr(sys, 'platform', 'darwin')
    monkeypatch.setattr(platform, 'machine', lambda: machine)
    monkeypatch.setattr(HostDevice, 'determine_macos_version', lambda: (macos_version, 0, 0))
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    monkeypatch.setenv('__CFBundleIdentifier', 'com.maestroofautomation.antidetect')
    applications_path = tmp_path / 'Applications'
    installation = Installation()
    if has_app:
        (installation.create_shortcuts()[0] / 'Contents' / 'Info.plist').write_bytes(plistlib.dumps(info))
    if not has_rosetta:
        rosetta_path.unlink()
    installation.refresh_app_bundle()
    assert installation.create_shortcuts() == [applications_path / name]
    assert [path.name for path in applications_path.iterdir()] == [name]
    written_info = plistlib.loads((applications_path / name / 'Contents' / 'Info.plist').read_bytes())
    assert written_info['LSArchitecturePriority'][0] == machine
    assert installation.determine_start_argv({})[-1] == str(applications_path / name)
    assert installation.remove_shortcuts() == [applications_path / name]


def test_windows_shortcut_quotes_path(monkeypatch: pytest.MonkeyPatch, gui_script: Path):
    """Ярлыки Windows пишет PowerShell: путь в одинарных кавычках, апостроф из имени пользователя удваивается."""
    scripts = []

    def run_powershell(command: list[str], **options) -> subprocess.CompletedProcess:
        scripts.append(command[-1])

        return subprocess.CompletedProcess(command, 0, stdout='C:\\Start\\AntidetectBrowserSolution.lnk\n')

    monkeypatch.setattr(sys, 'platform', 'win32')
    monkeypatch.setattr(subprocess, 'run', run_powershell)
    assert Installation().create_shortcuts() == [Path('C:\\Start\\AntidetectBrowserSolution.lnk')]
    target = str(gui_script.with_name('antidetect-gui.exe')).replace("'", "''")
    assert f"$link.TargetPath = '{target}'" in scripts[0]
    assert "O''Brien" in scripts[0]


@needs_windows
@pytest.mark.parametrize(('answer', 'is_warned'), [('1', True), ('0', False), ('2', False), ("throw 'No value'", False)])
def test_installer_warns_of_app_control(tmp_path: Path, answer: str, is_warned: bool):
    """install.ps1 до uv предупреждает о Smart App Control и идёт дальше, даже когда реестр не прочитался."""
    script = Path('install.ps1').read_text(encoding='ascii')
    start, rest = script.split('if (-not (Get-Command uv', maxsplit=1)
    assert 'uv tool dir' in rest
    script_path = tmp_path / 'start.ps1'
    script_path.write_text('\n'.join([
        "$ErrorActionPreference = 'Stop'",
        'Set-StrictMode -Version Latest',
        f'function Get-ItemPropertyValue {{ {answer} }}',
        start,
        "Write-Host 'goes on'",
    ]), encoding='ascii')
    completed = subprocess.run(
        ['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(script_path)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert ('Smart App Control of Windows is on' in completed.stdout) is is_warned
    assert completed.stdout.rstrip().endswith('goes on')


def test_uvx_gets_no_shortcut(monkeypatch: pytest.MonkeyPatch, gui_script: Path):
    """Из uvx ярлык не делается: uv может удалить свой кэш, и ярлык перестанет работать."""
    monkeypatch.setattr(Installation, 'determine_kind', staticmethod(lambda: InstallKind.UVX))
    with pytest.raises(ShortcutError, match=r'uv tool install "antidetect\[native\]"'):
        Installation().create_shortcuts()


@pytest.mark.parametrize(('kind', 'has_script', 'command'), [
    (InstallKind.CHECKOUT, False, ['python', str(Path(__file__).parents[1] / 'main.py')]),
    (InstallKind.PIPX, True, ['antidetect']),
    (InstallKind.PIP, False, None),
    # uv может удалить свой кэш, а с ним и программу.
    (InstallKind.UVX, True, None),
])
def test_command_for_agent_stays(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: InstallKind, has_script: bool, command: list[str] | None):
    """Агент запускает программу по полному пути: PATH у него свой, а путь в его настройках живёт долго."""
    monkeypatch.setattr(sys, 'executable', str(tmp_path / 'python'))
    monkeypatch.setattr(Installation, 'determine_kind', staticmethod(lambda: kind))
    script_path = tmp_path / ('antidetect.exe' if sys.platform == 'win32' else 'antidetect')
    if has_script:
        script_path.touch()
    if command is None:
        with pytest.raises(ShortcutError, match='uv tool install'):
            Installation().determine_command()
        return

    found = Installation().determine_command()
    assert found[1:] == command[1:]
    assert found[0] == str(tmp_path / 'python' if kind is InstallKind.CHECKOUT else script_path)


def wait_for_file(path: Path) -> str:
    """Ждёт файл, который пишет отвязанный процесс, и возвращает его текст."""
    deadline = time.monotonic() + 15.0
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.1)

    return path.read_text(encoding='utf-8')


def make_marker_argv(marker_path: Path) -> list[str]:
    """Команда вместо запуска GUI: пишет в файл версию из окружения."""
    script = f'import os, pathlib; pathlib.Path({str(marker_path)!r}).write_text(os.environ[{UPDATED_TO_ENV!r}])'

    return [sys.executable, '-c', script]


@pytest.mark.parametrize(
    ('kind', 'program_paths', 'has_pip', 'argv'),
    [
        (InstallKind.UV_TOOL, {'uv': '/opt/bin/uv'}, False, ['/opt/bin/uv', 'tool', 'upgrade', 'antidetect']),
        (InstallKind.UV_TOOL, {}, False, None),
        (InstallKind.PIPX, {'pipx': '/opt/bin/pipx'}, False, ['/opt/bin/pipx', 'upgrade', 'antidetect']),
        (InstallKind.PIPX, {}, True, None),
        (InstallKind.PIP, {}, True, [sys.executable, '-m', 'pip', 'install', '-U', 'antidetect']),
        (InstallKind.PIP, {}, False, None),
        (InstallKind.UVX, {'uv': '/opt/bin/uv'}, True, None),
        (InstallKind.CHECKOUT, {}, True, None),
        (InstallKind.DOCKER, {}, True, None),
    ],
)
def test_update_argv_by_kind(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    kind: InstallKind,
    program_paths: dict[str, str],
    has_pip: bool,
    argv: list[str] | None,
):
    """Само обновляется то, что ставили uv tool, pipx и pip, если их программа нашлась; uvx, git и Docker — нет."""
    write_receipt(monkeypatch, tmp_path, '{ name = "antidetect" }')
    monkeypatch.setattr(Installation, 'determine_kind', staticmethod(lambda: kind))
    monkeypatch.setattr(AbsInstallation, 'determine_machine', staticmethod(install.platform.machine))
    monkeypatch.setattr(install.shutil, 'which', program_paths.get)
    monkeypatch.setattr(install, 'UV_INSTALL_PATH', tmp_path)
    monkeypatch.setattr(install.importlib.util, 'find_spec', lambda name: object() if has_pip else None)
    assert Installation().determine_update_argv() == argv


def test_update_argv_finds_uv_of_installer(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Ярлык запускает приложение без ~/.local/bin в PATH: uv ищется и в папке установщика uv."""
    uv_name = 'uv.exe' if sys.platform == 'win32' else 'uv'
    (tmp_path / uv_name).touch()
    write_receipt(monkeypatch, tmp_path, '{ name = "antidetect" }')
    monkeypatch.setattr(Installation, 'determine_kind', staticmethod(lambda: InstallKind.UV_TOOL))
    monkeypatch.setattr(AbsInstallation, 'determine_machine', staticmethod(install.platform.machine))
    monkeypatch.setattr(install.shutil, 'which', lambda name: None)
    monkeypatch.setattr(install, 'UV_INSTALL_PATH', tmp_path)
    assert Installation().determine_update_argv() == [str(tmp_path / uv_name), 'tool', 'upgrade', 'antidetect']


def make_intel_tool(monkeypatch: pytest.MonkeyPatch, prefix_path: Path, requirements: str) -> Installation:
    """Приложение из uv tool install с Python для Intel на Маке с Apple silicon."""
    write_receipt(monkeypatch, prefix_path, requirements)
    monkeypatch.setattr(install.platform, 'machine', lambda: 'x86_64')
    monkeypatch.setattr(AbsInstallation, 'determine_machine', staticmethod(lambda: 'arm64'))
    monkeypatch.setattr(Installation, 'determine_kind', staticmethod(lambda: InstallKind.UV_TOOL))

    return Installation()


@pytest.mark.parametrize(
    ('requirements', 'package'),
    [
        ('{ name = "antidetect", extras = ["native"] }', 'antidetect[native]'),
        ('{ name = "pandas" }, { name = "antidetect" }', 'antidetect'),
        ('{ name = "antidetect", path = "/tmp/antidetect-3.1.0-py3-none-any.whl" }', None),
        ('{ name = "antidetect", specifier = ">=3.0" }', None),
    ],
)
def test_update_moves_intel_python(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    requirements: str,
    package: str | None,
):
    """Обновление меняет Python для Intel на родной с теми же дополнениями, а поставленное из файла обновляет как раньше."""
    installation = make_intel_tool(monkeypatch, tmp_path, requirements)
    monkeypatch.setattr(install.shutil, 'which', {'uv': '/opt/bin/uv'}.get)
    argv = installation.determine_update_argv()
    if package:
        assert argv[-3:] == ['/opt/bin/uv', 'cpython-3.13-macos-aarch64-none', package]
        assert installation.update_command == 'uv tool upgrade --python cpython-3.13-macos-aarch64-none antidetect'
    else:
        assert argv == ['/opt/bin/uv', 'tool', 'upgrade', 'antidetect']
        assert installation.update_command == 'uv tool upgrade antidetect'


@pytest.mark.parametrize(
    ('requirements', 'command'),
    [
        (
            '{ name = "antidetect", extras = ["native", "http"], specifier = "==3.1.0" }',
            'uv tool install --upgrade "antidetect[native,http]"',
        ),
        ('{ name = "antidetect", specifier = "==3.1.0" }', 'uv tool install --upgrade "antidetect"'),
    ],
)
def test_pinned_version_needs_own_command(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    requirements: str,
    command: str,
):
    """uv tool upgrade закреплённую версию не трогает: кнопки нет, а команда снимает закрепление и хранит дополнения."""
    installation = make_intel_tool(monkeypatch, tmp_path, requirements)
    monkeypatch.setattr(install.shutil, 'which', {'uv': '/opt/bin/uv'}.get)
    assert installation.determine_update_argv() is None
    assert installation.update_command == command


@pytest.mark.skipif(sys.platform == 'win32', reason='на Windows нет /bin/sh, а команда только для macOS')
@pytest.mark.parametrize(
    ('failed_option', 'calls', 'exit_code'),
    [
        ('no failure', ['run --isolated', 'upgrade --offline'], 0),
        ('--isolated', ['run --isolated', 'upgrade antidetect'], 0),
        ('--offline', ['run --isolated', 'upgrade --offline', 'upgrade antidetect'], 0),
        ('tool', ['run --isolated', 'upgrade antidetect'], 1),
    ],
)
def test_move_to_arm_falls_back(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    failed_option: str,
    calls: list[str],
    exit_code: int,
):
    """Новое окружение не скачалось, не запустилось или не встало: приложение обновляется на прежнем Python."""
    uv_path = tmp_path / 'uv'
    uv_path.write_text(
        f'#!/bin/sh\necho "$2 $3" >> "{tmp_path}/calls"\ncase "$*" in *"{failed_option}"*) exit 1 ;; esac\n',
        encoding='utf-8',
    )
    uv_path.chmod(0o755)
    installation = make_intel_tool(monkeypatch, tmp_path, '{ name = "antidetect", extras = ["native"] }')
    monkeypatch.setattr(install.shutil, 'which', {'uv': str(uv_path)}.get)
    log_path = tmp_path / 'update.log'
    plan = {'start': [], 'cwd': str(tmp_path), 'log_path': str(log_path), 'env': {}, 'program_paths': []}
    Updater({'update': installation.determine_update_argv(), **plan}).run_update()
    assert (tmp_path / 'calls').read_text(encoding='utf-8').splitlines() == calls
    assert log_path.read_text(encoding='utf-8').splitlines()[-1] == f'Exit code: {exit_code}'


@pytest.mark.skipif(sys.platform == 'win32', reason='на Windows нет /bin/sh, а команда только для macOS')
def test_move_to_arm_asks_fresh_index(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """uv tool run помнит список версий 10 минут и вернул бы прежнюю, uv tool upgrade такого ключа не знает."""
    uv_path = tmp_path / 'uv'
    uv_path.write_text(f'#!/bin/sh\necho "$*" >> "{tmp_path}/calls"\n', encoding='utf-8')
    uv_path.chmod(0o755)
    installation = make_intel_tool(monkeypatch, tmp_path, '{ name = "antidetect" }')
    monkeypatch.setattr(install.shutil, 'which', {'uv': str(uv_path)}.get)
    subprocess.run(installation.determine_update_argv(), check=True)
    run_call, upgrade_call = (tmp_path / 'calls').read_text(encoding='utf-8').splitlines()
    assert run_call.startswith('tool run ')
    assert ' --refresh-package antidetect ' in run_call
    assert upgrade_call.startswith('tool upgrade ')
    assert '--refresh' not in upgrade_call


@pytest.mark.parametrize(
    ('platform', 'bundle_id', 'has_bundle', 'opens_bundle'),
    [
        ('darwin', 'com.maestroofautomation.antidetect', True, True),
        ('darwin', 'com.apple.Terminal', True, False),
        ('darwin', 'com.maestroofautomation.antidetect', False, False),
        ('linux', 'com.maestroofautomation.antidetect', True, False),
    ],
)
def test_start_argv_reopens_bundle(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    platform: str,
    bundle_id: str,
    has_bundle: bool,
    opens_bundle: bool,
):
    """Запущенное из Applications открывается снова через open, остальное — той же командой, что и сейчас."""
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    monkeypatch.setattr(sys, 'platform', platform)
    monkeypatch.setattr(sys, 'orig_argv', ['python3', '/tools/antidetect/bin/antidetect-gui'])
    monkeypatch.setenv('__CFBundleIdentifier', bundle_id)
    bundle_path = tmp_path / 'Applications' / 'AntidetectBrowserSolution.app'
    if has_bundle:
        bundle_path.mkdir(parents=True)
    argv = Installation().determine_start_argv({UPDATED_TO_ENV: '2.2.0', REOPEN_ENV: '1a2b3c4d'})
    if opens_bundle:
        environment = ['--env', f'{UPDATED_TO_ENV}=2.2.0', '--env', f'{REOPEN_ENV}=1a2b3c4d']
        assert argv == ['open', '-n', *environment, str(bundle_path)]
    else:
        assert argv == [sys.executable, '/tools/antidetect/bin/antidetect-gui']


def test_updater_logs_update_then_starts_gui(tmp_path: Path):
    """Помощник пишет команду, её вывод и код выхода в лог, потом запускает GUI с версией в окружении."""
    log_path = tmp_path / 'logs' / 'update.log'
    updater = Updater({
        'update': [sys.executable, '-c', 'print("upgraded")'],
        'start': make_marker_argv(tmp_path / 'started'),
        'cwd': str(tmp_path),
        'log_path': str(log_path),
        'env': {UPDATED_TO_ENV: '2.2.0'},
        'program_paths': [],
    })
    updater.run_update()
    updater.start_gui()
    assert wait_for_file(tmp_path / 'started') == '2.2.0'
    lines = log_path.read_text(encoding='utf-8').splitlines()
    assert lines[0].startswith('$ ')
    assert lines[1:] == ['upgraded', 'Exit code: 0']


def test_updater_starts_gui_after_failed_update(tmp_path: Path):
    """Обновление не запустилось — приложение всё равно открывается, а причина остаётся в логе."""
    log_path = tmp_path / 'update.log'
    updater = Updater({
        'update': [str(tmp_path / 'missing-uv'), 'tool', 'upgrade', 'antidetect'],
        'start': make_marker_argv(tmp_path / 'started'),
        'cwd': str(tmp_path),
        'log_path': str(log_path),
        'env': {UPDATED_TO_ENV: '2.2.0'},
        'program_paths': [],
    })
    updater.run_update()
    updater.start_gui()
    assert wait_for_file(tmp_path / 'started') == '2.2.0'
    # Windows не пишет имя программы в ошибке запуска, оно есть только в строке команды.
    command_line, error_line = log_path.read_text(encoding='utf-8').splitlines()
    assert 'missing-uv' in command_line
    assert not error_line.startswith('Exit code')


@pytest.mark.parametrize(('busy_count', 'is_updated'), [(3, True), (1000, False)])
def test_update_waits_for_agent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    busy_count: int,
    is_updated: bool,
):
    """Программу держит ИИ-агент: uv оставил бы сломанное приложение, поэтому без неё он не запускается."""
    answers = iter([True] * busy_count)
    monkeypatch.setattr(Updater, 'is_in_use', staticmethod(lambda path: next(answers, False)))
    monkeypatch.setattr(time, 'sleep', lambda pause_s: None)
    log_path = tmp_path / 'update.log'
    updater = Updater({
        'update': [sys.executable, '-c', 'print("upgraded")'],
        'start': [],
        'cwd': str(tmp_path),
        'log_path': str(log_path),
        'env': {},
        'program_paths': [str(tmp_path / 'antidetect.exe')],
    })
    updater.run_update()
    lines = log_path.read_text(encoding='utf-8').splitlines()
    assert lines[1:] == (
        ['upgraded', 'Exit code: 0']
        if is_updated
        else [f'Another program runs {tmp_path / "antidetect.exe"}']
    )


@needs_windows
def test_running_program_is_in_use(tmp_path: Path):
    """Файл запущенной программы Windows не открывает на запись, после её конца открывает."""
    program_path = tmp_path / 'antidetect.exe'
    shutil.copy(Path(os.environ['SYSTEMROOT']) / 'System32' / 'PING.EXE', program_path)
    assert not Updater.is_in_use(program_path)
    program = subprocess.Popen([program_path, '-n', '60', '127.0.0.1'], stdout=subprocess.DEVNULL)
    try:
        assert Updater.is_in_use(program_path)
    finally:
        program.kill()
        program.wait()
    assert not Updater.is_in_use(tmp_path / 'missing.exe')


@pytest.mark.parametrize(('used_name', 'is_in_use'), [('antidetect-gui.exe', False), ('antidetect.exe', True)])
def test_own_program_is_not_foreign(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    used_name: str,
    is_in_use: bool,
):
    """Окно держит свою программу само, чужой остаётся только другая; Python окружения uv не меняет."""
    scripts_path = tmp_path / 'Scripts'
    scripts_path.mkdir()
    for name in ('python.exe', 'antidetect.exe', 'antidetect-gui.exe'):
        (scripts_path / name).touch()
    copy_path = tmp_path / 'bin' / 'antidetect.exe'
    write_receipt(
        monkeypatch,
        tmp_path,
        requirements='{ name = "antidetect" }',
        entrypoints=f"{{ name = 'antidetect', install-path = '{copy_path}' }}",
    )
    monkeypatch.setattr(sys, 'platform', 'win32')
    monkeypatch.setattr(sys, 'orig_argv', ['python.exe', str(scripts_path / 'antidetect-gui.exe')])
    monkeypatch.setattr(Installation, 'determine_kind', staticmethod(lambda: InstallKind.UV_TOOL))
    monkeypatch.setattr(Updater, 'is_in_use', staticmethod(lambda path: path.name == used_name))
    installation = Installation()
    assert {path.relative_to(tmp_path.resolve()).as_posix() for path in installation.program_paths} == {
        'Scripts/antidetect.exe',
        'Scripts/antidetect-gui.exe',
        'bin/antidetect.exe',
    }
    assert installation.is_in_use() is is_in_use


def test_update_waits_for_app_to_quit(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Помощник ждёт, пока приложение закроется: до закрытия его трубы ни обновления, ни запуска."""
    marker_path = tmp_path / 'started'
    log_path = tmp_path / 'update.log'
    monkeypatch.setattr(Installation, 'determine_start_argv', lambda self, env: make_marker_argv(marker_path))
    installation = Installation()
    installation.start_update(
        update_argv=[sys.executable, '-c', 'print("upgraded")'],
        version='2.2.0',
        log_path=log_path,
        profile_ids=[],
        page_address='./',
    )
    time.sleep(1.0)
    assert not log_path.exists()
    installation.update_process.stdin.close()
    assert wait_for_file(marker_path) == '2.2.0'
    assert installation.update_process.wait(timeout=15.0) == 0
    assert 'upgraded' in log_path.read_text(encoding='utf-8')


def test_updater_imports_only_stdlib():
    """На Windows нельзя заменить загруженный модуль: помощник не импортирует ничего, кроме стандартной библиотеки."""
    tree = ast.parse(UPDATER_PATH.read_text(encoding='utf-8'))
    imported = {
        alias.name.split('.')[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    } | {
        node.module.split('.')[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
    }
    assert imported <= sys.stdlib_module_names


def test_update_plan_is_json(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """План помощника уходит одной строкой JSON в аргументах: путь, окружение и обе команды доходят целиком."""
    commands = []

    class FakePopen:
        def __init__(self, command: list[str], **options):
            commands.append(command)

    monkeypatch.setattr(install.subprocess, 'Popen', FakePopen)
    monkeypatch.setattr(Installation, 'determine_start_argv', lambda self, env: ['start', env[UPDATED_TO_ENV]])
    Installation().start_update(
        update_argv=['uv', 'tool', 'upgrade', 'antidetect'],
        version='2.2.0',
        log_path=tmp_path / 'update.log',
        profile_ids=['1a2b3c4d', '5e6f7a8b'],
        page_address='./?page=tasks&tab=results',
    )
    command = commands[0]
    assert command[:3] == [sys.executable, '-I', str(UPDATER_PATH)]
    plan = json.loads(command[3])
    assert plan['update'] == ['uv', 'tool', 'upgrade', 'antidetect']
    assert plan['start'] == ['start', '2.2.0']
    assert plan['env'] == {
        UPDATED_TO_ENV: '2.2.0',
        PAGE_ENV: './?page=tasks&tab=results',
        REOPEN_ENV: '1a2b3c4d,5e6f7a8b',
    }
    assert plan['log_path'] == str(tmp_path / 'update.log')
