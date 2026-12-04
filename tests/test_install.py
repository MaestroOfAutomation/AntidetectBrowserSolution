import plistlib
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from antidetect import install
from antidetect.install import Installation, ShortcutError
from antidetect.structures import InstallKind
from tests.conftest import start_server


@pytest.fixture
def gui_script(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Окружение инструмента с antidetect-gui рядом с Python, как его ставит uv tool install."""
    bin_path = tmp_path / "O'Brien" / 'bin'
    bin_path.mkdir(parents=True)
    for script_name in ('antidetect-gui', 'antidetect-gui.exe'):
        (bin_path / script_name).touch()
    monkeypatch.setattr(sys, 'executable', str(bin_path / 'python'))

    return bin_path / 'antidetect-gui'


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


async def test_latest_version_from_pypi(monkeypatch: pytest.MonkeyPatch):
    """Последняя версия — поле info.version JSON-ответа PyPI."""
    body = b'{"info": {"name": "antidetect", "version": "2.2.0"}, "releases": {}}'

    async def handle(reader, writer):
        await reader.readuntil(b'\r\n\r\n')
        head = f'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n'
        writer.write(head.encode() + body)
        await writer.drain()
        writer.close()

    server, port = await start_server(handle)
    monkeypatch.setattr(install, 'PYPI_JSON_URL', f'http://127.0.0.1:{port}/pypi/antidetect/json')
    async with server:
        assert await Installation().fetch_latest_version() == '2.2.0'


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
    assert shlex.split(launcher.splitlines()[1]) == ['exec', str(gui_script), '$@']
    assert (bundle_path / 'Contents' / 'Resources' / info['CFBundleIconFile']).exists()
    assert installation.remove_shortcuts() == [bundle_path]
    assert installation.remove_shortcuts() == []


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


def test_uvx_gets_no_shortcut(monkeypatch: pytest.MonkeyPatch, gui_script: Path):
    """Из uvx ярлык не делается: uv может удалить свой кэш, и ярлык перестанет работать."""
    monkeypatch.setattr(Installation, 'determine_kind', staticmethod(lambda: InstallKind.UVX))
    with pytest.raises(ShortcutError, match='uv tool install antidetect'):
        Installation().create_shortcuts()
