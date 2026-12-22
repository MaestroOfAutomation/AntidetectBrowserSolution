import json
import platform
import sys
from pathlib import Path

import pytest
from patchright.sync_api import Error as PlaywrightError

from antidetect.device import HostDevice
from antidetect.display import ClientHintsReader, DisplayPicker
from antidetect.structures import ClientHints, HeadlessDisplay

CHROME = {'channel': 'chrome'}
SCREEN_INFO = '--screen-info={1920x1080}'


@pytest.fixture
def asked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Версии браузеров, которых по-настоящему спросили о подсказках. Файл с ответами лежит в папке теста."""
    versions = []

    def ask_browser(reader: ClientHintsReader) -> ClientHints:
        versions.append(reader.version)

        return ClientHints(version=reader.version, system=reader.system, user_agent='Chrome', metadata={'model': ''})

    monkeypatch.setattr('antidetect.display.CLIENT_HINTS_PATH', tmp_path / 'client-hints.json')
    monkeypatch.setattr(ClientHintsReader, '_ask_browser', ask_browser)

    return versions


def find_hints(version: str = '159.0.8154.110', target: dict[str, str] | None = None) -> ClientHints | None:
    return ClientHintsReader(browser_target=target or CHROME, version=version, screen_info=SCREEN_INFO).find()


@pytest.mark.parametrize('system', ['win32', 'darwin', 'linux'])
def test_display_has_room_for_window(monkeypatch: pytest.MonkeyPatch, system: str):
    """Seed всегда даёт один и тот же монитор, и своё окно профиля помещается на нём между панелями системы."""
    monkeypatch.setattr(sys, 'platform', system)
    monkeypatch.setattr(DisplayPicker, '_determine_taskbar_height', lambda _: 48)
    monkeypatch.setattr(HostDevice, 'determine_macos_version', lambda: (27, 3, 0))
    displays: set[HeadlessDisplay] = set()
    for seed in range(200):
        display = DisplayPicker(seed).pick(window=(1600, 850))
        assert display == DisplayPicker(seed).pick(window=(1600, 850))
        assert display.width >= 1600
        assert display.height - display.menu_bar_height - display.taskbar_height >= 850
        displays.add(display)
    assert len(displays) > 2


@pytest.mark.parametrize('system', ['win32', 'darwin', 'linux'])
def test_display_for_huge_window(monkeypatch: pytest.MonkeyPatch, system: str):
    """Окно больше любого монитора: берётся самый широкий, а размер окна уменьшит сам Chrome."""
    monkeypatch.setattr(sys, 'platform', system)
    monkeypatch.setattr(DisplayPicker, '_determine_taskbar_height', lambda _: 48)
    monkeypatch.setattr(HostDevice, 'determine_macos_version', lambda: (27, 3, 0))
    widths = {DisplayPicker(seed).pick(window=(0, 0)).width for seed in range(500)}
    assert DisplayPicker(1).pick(window=(9000, 9000)).width >= max(widths)


def test_hints_asked_once_for_version(asked: list[str]):
    """Браузер запускается за подсказками один раз на версию, у каждого браузера своя запись."""
    assert find_hints() == find_hints()
    assert find_hints(target={'executable_path': '/opt/abs'}).version == '159.0.8154.110'
    assert find_hints() is not None
    assert asked == ['159.0.8154.110', '159.0.8154.110']
    find_hints(version='160.0.8200.1')
    find_hints(version='160.0.8200.1')
    assert asked[2:] == ['160.0.8200.1']


def test_hints_asked_after_system_update(asked: list[str], monkeypatch: pytest.MonkeyPatch):
    """После обновления системы подсказка platformVersion другая."""
    find_hints()
    monkeypatch.setattr(platform, 'platform', lambda: 'macOS-28.0-arm64')
    assert find_hints().system == 'macOS-28.0-arm64'
    assert len(asked) == 2


@pytest.mark.parametrize('text', ['', '{"channel', '[]', '{"chrome": {"version": 1}}'])
def test_hints_from_broken_file(tmp_path: Path, asked: list[str], text: str):
    """Испорченный файл подсказок не мешает старту, браузер спрашивают заново."""
    (tmp_path / 'client-hints.json').write_text(text, encoding='utf-8')
    assert find_hints() is not None
    assert len(asked) == 1
    assert json.loads((tmp_path / 'client-hints.json').read_text(encoding='utf-8'))['chrome']['version'] == '159.0.8154.110'


def test_hints_without_place_for_file(tmp_path: Path, asked: list[str], monkeypatch: pytest.MonkeyPatch):
    """Файл не записать, например домашняя папка только для чтения: старт продолжается с прочитанными подсказками."""
    (tmp_path / 'file').write_text('')
    monkeypatch.setattr('antidetect.display.CLIENT_HINTS_PATH', tmp_path / 'file' / 'client-hints.json')
    assert find_hints() is not None
    assert len(asked) == 1


def test_hints_of_silent_browser(tmp_path: Path, asked: list[str], monkeypatch: pytest.MonkeyPatch):
    """Браузер не ответил: подсказок нет, и в файл ничего не попадает."""

    def ask_browser(_: ClientHintsReader) -> ClientHints:
        raise PlaywrightError('Timeout 20000ms exceeded.')

    monkeypatch.setattr(ClientHintsReader, '_ask_browser', ask_browser)
    assert find_hints() is None
    assert not (tmp_path / 'client-hints.json').exists()
