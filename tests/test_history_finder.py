"""История браузеров этого компьютера: где её искать на трёх системах. Домашняя папка подставная."""
import json
import os
import sys
import time
from pathlib import Path

import pytest

from antidetect.history_finder import HistoryFinder


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Пустая домашняя папка человека."""
    for name in ('HOME', 'USERPROFILE'):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'AppData' / 'Local'))
    monkeypatch.setenv('APPDATA', str(tmp_path / 'AppData' / 'Roaming'))

    return tmp_path


def add_file(home: Path, name: str, hours: float = 1.0) -> Path:
    """Файл, который меняли столько часов назад."""
    path = home / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    changed_at = time.time() - hours * 60 * 60  # 1 h в секундах
    os.utime(path, (changed_at, changed_at))

    return path


@pytest.mark.parametrize(
    ('platform', 'names', 'found'),
    [
        (
            'darwin',
            [
                'Library/Application Support/Google/Chrome/Default/History',
                'Library/Application Support/Firefox/Profiles/x1y2z3a4.default-release/places.sqlite',
                'Library/Application Support/com.operasoftware.Opera/Default/History',
                'Library/Application Support/Arc/User Data/Default/History',
            ],
            [('Google Chrome', 'Default'), ('Firefox', 'default-release'), ('Opera', 'Default')],
        ),
        (
            'linux',
            [
                '.config/google-chrome/Profile 2/History',
                '.mozilla/firefox/x1y2z3a4.default/places.sqlite',
                'snap/firefox/common/.mozilla/firefox/b5c6d7e8.default/places.sqlite',
                '.config/BraveSoftware/Brave-Browser/Default/History',
                'snap/chromium/common/chromium/Default/History',
            ],
            [
                ('Google Chrome', 'Profile 2'),
                ('Firefox', 'default'),
                ('Firefox', 'default'),
                ('Brave', 'Default'),
                ('Chromium (snap)', 'Default'),
            ],
        ),
        (
            'win32',
            [
                'AppData/Local/Microsoft/Edge/User Data/Default/History',
                'AppData/Local/Google/Chrome/User Data/Default/History',
                'AppData/Roaming/Opera Software/Opera Stable/History',
                'AppData/Roaming/Mozilla/Firefox/Profiles/x1y2z3a4.default-release/places.sqlite',
            ],
            [('Microsoft Edge', 'Default'), ('Google Chrome', 'Default'), ('Opera', 'Opera Stable'), ('Firefox', 'default-release')],
        ),
    ],
)
def test_browsers_of_computer(
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    platform: str,
    names: list[str],
    found: list[tuple[str, str]],
):
    """Находятся истории известных браузеров системы, первым идёт тот, которым пользовались последним."""
    monkeypatch.setattr(sys, 'platform', platform)
    paths = [add_file(home, name, hours=float(hours)) for hours, name in enumerate(names, start=1)]
    histories = HistoryFinder().find_all()
    assert [(history.browser, history.person) for history in histories] == found
    assert [history.path for history in histories] == paths[:len(found)]


def test_people_of_one_browser(home: Path, monkeypatch: pytest.MonkeyPatch):
    """Люди Chrome названы так, как в самом Chrome, а его служебных профилей в списке нет."""
    monkeypatch.setattr(sys, 'platform', 'linux')
    for hours, folder in enumerate(('Default', 'Profile 1', 'Profile 7', 'Guest Profile', 'System Profile'), start=1):
        add_file(home, f'.config/google-chrome/{folder}/History', hours=float(hours))
    people = {'Default': {'name': 'Анна'}, 'Profile 1': {'name': 'Work'}}
    state = json.dumps({'profile': {'info_cache': people}}, ensure_ascii=False)
    (home / '.config/google-chrome/Local State').write_text(state, encoding='utf-8')
    assert [history.person for history in HistoryFinder().find_all()] == ['Анна', 'Work', 'Profile 7']


@pytest.mark.parametrize('state', ['', '[]', '{"profile": {}}', '{"profile": {"info_cache": [1]}}'])
def test_names_of_people_unreadable(home: Path, monkeypatch: pytest.MonkeyPatch, state: str):
    """Имён в Local State нет: человек назван папкой, история на месте."""
    monkeypatch.setattr(sys, 'platform', 'linux')
    add_file(home, '.config/google-chrome/Profile 1/History')
    (home / '.config/google-chrome/Local State').write_text(state, encoding='utf-8')
    assert [history.person for history in HistoryFinder().find_all()] == ['Profile 1']


@pytest.mark.parametrize('platform', ['darwin', 'freebsd15', 'linux', 'win32'])
@pytest.mark.usefixtures('home')
def test_computer_without_browsers(monkeypatch: pytest.MonkeyPatch, platform: str):
    """Браузеров нет или система незнакома: список пуст."""
    monkeypatch.setattr(sys, 'platform', platform)
    assert HistoryFinder().find_all() == []
