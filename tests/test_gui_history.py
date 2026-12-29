from datetime import datetime, timedelta
from pathlib import Path

import pytest
from nicegui import ui
from nicegui.testing.user_simulation import user_simulation

from antidetect.browser import ChromeProcess
from antidetect.gui.constants import HISTORY_EMPTY_TEXT, HISTORY_HINT, HISTORY_NO_END_TITLE
from antidetect.gui.history import HistoryDialog
from antidetect.gui.state import GuiState
from antidetect.manager import ProfileManager
from antidetect.structures import (
    BrowserKind,
    GeoInfo,
    HistoryChange,
    HistoryChangeCode,
    HistoryEvent,
    HistoryEventKind,
    Profile,
    utc_now,
)
from tests.test_gui_cookies import wait_for

BERLIN = GeoInfo(ip='198.51.100.4', country_code='DE', timezone='Europe/Berlin', city='Berlin')
BERLIN_CELLS = {'country_code': 'DE', 'city': 'Berlin', 'ip': '198.51.100.4', 'full_ip': '198.51.100.4'}


@pytest.fixture
def manager(tmp_path: Path) -> ProfileManager:
    """Менеджер с одним профилем."""
    profile_manager = ProfileManager(tmp_path)
    profile_manager.store.save_profile(Profile(profile_id='shop', name='Shop DE'))

    return profile_manager


def make_start(at: datetime, **fields: object) -> HistoryEvent:
    """Запуск с окном за прокси, выход в Берлине."""
    return HistoryEvent.model_validate({
        'event': HistoryEventKind.STARTED,
        'at': at,
        'browser': BrowserKind.ABS,
        'browser_version': '159.0.8154.113-1',
        'headless': False,
        'device': 'Windows · Laptop · Core i7-13650HX',
        'has_proxy': True,
        'geo': BERLIN,
    } | fields)


async def list_rows(manager: ProfileManager, *events: HistoryEvent) -> list[dict]:
    """Строки окна с этими событиями, новые сверху."""
    lines = [event.model_dump_json() for event in events]
    (manager.store.profiles_path / 'shop' / 'history.jsonl').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    dialog = HistoryDialog(GuiState(manager))
    async with user_simulation(lambda: dialog.show('shop')) as user:
        await user.open('/')
        await user.should_see('History of Shop DE')
        await user.should_see(HISTORY_HINT)

        return user.find(ui.table).elements.pop().rows


async def test_window_before_first_start(manager: ProfileManager):
    """Пока профиль не запускали, вместо пустой таблицы одна фраза."""
    dialog = HistoryDialog(GuiState(manager))
    async with user_simulation(lambda: dialog.show('shop')) as user:
        await user.open('/')
        await user.should_see(HISTORY_EMPTY_TEXT)
        await user.should_not_see(ui.table)


async def test_open_window_follows_browser(manager: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """Окно открыто: первый запуск появляется в нём сам, а «Open now» уходит, когда браузер закрыли."""
    monkeypatch.setattr(ChromeProcess, 'is_running', lambda _: True)
    dialog = HistoryDialog(GuiState(manager))
    dialog.refresh_interval_s = 0.02
    path = manager.store.profiles_path / 'shop' / 'history.jsonl'
    start = make_start(utc_now() - timedelta(minutes=50))
    async with user_simulation(lambda: dialog.show('shop')) as user:
        await user.open('/')
        await user.should_see(HISTORY_EMPTY_TEXT)
        path.write_text(f'{start.model_dump_json()}\n', encoding='utf-8')
        await user.should_see(HISTORY_HINT)
        await user.should_not_see(HISTORY_EMPTY_TEXT)
        [table] = user.find(ui.table).elements
        assert [row['length'] for row in table.rows] == ['Open now']
        closed = start.model_copy(update={'stopped_at': start.at + timedelta(minutes=40)})
        path.write_text(f'{closed.model_dump_json()}\n', encoding='utf-8')
        await wait_for(lambda: [row['length'] for row in table.rows] == ['40 min'])


@pytest.mark.parametrize(('fields', 'cells'), [
    ({}, BERLIN_CELLS | {'browser': 'ABS 159.0.8154.113-1', 'mode': ''}),
    ({'geo': None}, {'exit_text': 'The proxy did not answer', 'exit_class': 'bad'}),
    ({'geo': None, 'has_proxy': False}, {'exit_text': 'Your own IP'}),
    ({'ip_changes': True}, {'exit_changes': ['changes with each request']}),
    ({'headless': True}, {'mode': 'No window'}),
    ({'browser': 'chrome', 'browser_version': '159.0.8154.110'}, {'browser': 'Chrome 159.0.8154.110'}),
])
async def test_row_of_start(manager: ProfileManager, fields: dict, cells: dict):
    """В строке запуска выход или почему его нет, устройство и браузер с версией."""
    [row] = await list_rows(manager, make_start(utc_now(), **fields))
    assert {name: row[name] for name in cells} == cells
    assert row['device'] == 'Windows · Laptop · Core i7-13650HX'


@pytest.mark.parametrize(('code', 'before', 'cell', 'text'), [
    (HistoryChangeCode.COUNTRY, 'PL Warsaw', 'exit_changes', 'before: PL Warsaw'),
    (HistoryChangeCode.PROXY, 'your own IP', 'exit_changes', 'before: your own IP'),
    (HistoryChangeCode.OWN_IP, 'PL Warsaw', 'exit_changes', 'before: PL Warsaw'),
    (HistoryChangeCode.DEVICE, 'This Mac', 'device_changes', 'before: This Mac'),
    (HistoryChangeCode.FINGERPRINT, None, 'device_changes', 'another fingerprint'),
    (HistoryChangeCode.BROWSER, 'Chrome', 'browser_changes', 'before: Chrome'),
    (HistoryChangeCode.WINDOW, 'with a window', 'browser_changes', 'before: with a window'),
    (HistoryChangeCode.EXTENSIONS, 'no extensions', 'extension_changes', 'before: no extensions'),
])
async def test_change_is_under_its_cell(
    manager: ProfileManager,
    code: HistoryChangeCode,
    before: str | None,
    cell: str,
    text: str,
):
    """Перемена стоит под тем, что поменялось: страна под выходом, устройство под устройством."""
    change = HistoryChange(code=code, before=before)
    [row] = await list_rows(manager, make_start(utc_now(), changes=[change], extension_names=['wallet', 'vpn']))
    assert {name: texts for name, texts in row.items() if name.endswith('_changes')} == {cell: [text]}
    assert row['extensions'] == 'Extensions: wallet, vpn'


@pytest.mark.parametrize(('fields', 'text'), [
    ({'event': HistoryEventKind.RESET}, 'Browser data deleted: cookies, logins and tabs'),
    ({'event': HistoryEventKind.COOKIES_IMPORTED, 'cookie_count': 1}, '1 cookie imported'),
    ({'event': HistoryEventKind.COOKIES_IMPORTED, 'cookie_count': 1240}, '1,240 cookies imported'),
    ({'event': HistoryEventKind.VISITS_IMPORTED, 'visit_count': 1}, '1 visit of another browser imported'),
    ({'event': HistoryEventKind.VISITS_IMPORTED, 'visit_count': 4120}, '4,120 visits of another browser imported'),
    (
        {'event': HistoryEventKind.WARMED_UP, 'search_count': 4, 'site_count': 1, 'video_count': 0, 'cookie_count': 143},
        'Warmed up: 4 searches, 1 site, 143 new cookies',
    ),
])
async def test_row_without_browser_is_one_phrase(manager: ProfileManager, fields: dict, text: str):
    """Сброс, импорт cookies или истории и прогрев это одна фраза, без выхода и устройства."""
    [row] = await list_rows(manager, HistoryEvent(at=utc_now(), **fields))
    assert row['text'] == text
    assert not row.keys() & {'ip', 'exit_text', 'device', 'browser', 'length'}


async def test_new_ip_of_open_browser_has_own_row(manager: ProfileManager):
    """Новый IP у открытого браузера: место и фраза, запуск под ним остаётся открытым."""
    started_at = utc_now() - timedelta(minutes=5)
    warsaw = GeoInfo(ip='198.51.100.7', country_code='PL', timezone='Europe/Warsaw', city='Warsaw')
    moved = HistoryEvent(
        event=HistoryEventKind.EXIT_CHANGED,
        at=utc_now(),
        has_proxy=True,
        geo=warsaw,
        changes=[HistoryChange(code=HistoryChangeCode.COUNTRY, before='DE Berlin')],
    )
    exit_row, start_row = await list_rows(manager, make_start(started_at), moved)
    assert (exit_row['ip'], exit_row['exit_changes']) == ('198.51.100.7', ['before: DE Berlin'])
    assert exit_row['text'] == 'The IP changed while the browser was open'
    assert (start_row['ip'], start_row['text']) == ('198.51.100.4', '')


@pytest.mark.parametrize(('is_running', 'length'), [(True, 'Open now'), (False, 'Not known')])
async def test_only_newest_start_can_be_open(
    manager: ProfileManager,
    monkeypatch: pytest.MonkeyPatch,
    is_running: bool,
    length: str,
):
    """Без времени закрытия открыт только последний запуск, и только пока браузер живёт в приложении или в скрипте."""
    monkeypatch.setattr(ChromeProcess, 'is_running', lambda _: is_running)
    now = utc_now()
    closed = make_start(now - timedelta(hours=3), stopped_at=now - timedelta(minutes=50))
    rows = await list_rows(manager, make_start(now - timedelta(hours=4)), closed, make_start(now))
    assert [row['length'] for row in rows] == [length, '2 h 10 min', 'Not known']
    assert rows[2]['length_title'] == HISTORY_NO_END_TITLE


async def test_day_stands_once(manager: ProfileManager):
    """День назван только над первой строкой этого дня."""
    midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    moments = [(midnight + timedelta(minutes=minutes)).astimezone() for minutes in (-90, -30, 30, 31)]
    rows = await list_rows(manager, *(make_start(moment) for moment in moments))
    assert [row.get('day') for row in rows] == ['Today', None, 'Yesterday', None]
    assert [row['time'] for row in rows] == ['00:31', '00:30', '23:30', '22:30']
