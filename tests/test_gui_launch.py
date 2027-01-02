import asyncio
import logging
import multiprocessing
import re
import sys
import time
from collections.abc import Callable
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from nicegui import Client, app, ui
from nicegui.testing import UserInteraction, user_simulation

from antidetect import __version__
from antidetect.abs_install import AbsInstallation, AbsInstallError
from antidetect.browser import BrowserUnavailableError, ChromeSetup
from antidetect.constants import DISPLAY_ENVS, HEADLESS_ABS_WARNING, PAGE_ENV
from antidetect.geo import GeoLookupError
from antidetect.gui.app import GuiServer, GuiShell, SideItem
from antidetect.gui.constants import (
    DARK_MODE_BY_THEME,
    DARK_SIDE_COLOR,
    HELP_LINKS,
    OLD_LOGS_TEXT,
    OWN_IP_PLACE,
    RISK_TEXT_BY_NAME,
)
from antidetect.gui.language import LANGUAGE
from antidetect.gui.launch import ProfileStarter
from antidetect.gui.native_menu import set_menu_titles
from antidetect.gui.rows import RowGenerator
from antidetect.gui.state import GuiState
from antidetect.gui.structures import StartRisk
from antidetect.gui.widgets import Toast
from antidetect.launcher import ExitMovedError
from antidetect.manager import ProfileManager
from antidetect.proxy import ProxyParser
from antidetect.store import ProfileNotFoundError, ProxyNotFoundError, Store
from antidetect.structures import (
    BrowserKind,
    ExitFailure,
    GeoInfo,
    GuiTheme,
    HeadlessMode,
    InstallKind,
    Profile,
    ProfileStatus,
    Proxy,
    ProxyCheck,
    StickyExit,
    utc_now,
)
from tests.conftest import add_browser_data, needs_posix, needs_windows, wait_until

PROXY_URL = 'socks5://user:secret@203.0.113.7:1080'
BERLIN = GeoInfo(ip='198.51.100.1', country_code='DE', city='Berlin', timezone='Europe/Berlin')
WARSAW = GeoInfo(ip='198.51.100.2', country_code='PL', city='Warsaw', timezone='Europe/Warsaw')


class FakeManager(ProfileManager):
    """Менеджер без браузеров: записывает запуски и остановки, запуск падает с заданной ошибкой."""

    def __init__(self, data_path: Path):
        super().__init__(data_path)
        self.calls: list[str] = []
        self.modes: list[HeadlessMode] = []
        self.exit_geo: GeoInfo = BERLIN
        self.warnings: list[str] = []
        self.start_error: Exception | None = None
        self.is_stop_slow: bool = False
        self.is_start_slow: bool = False

    async def start(
        self,
        profile_id: str,
        headless: HeadlessMode,
        known_geo: GeoInfo | None,
        allow_own_ip: bool,
        allow_older_browser: bool,
    ) -> SimpleNamespace:
        has_proxy = bool(self.store.get_profile(profile_id).proxy_id)
        if has_proxy and known_geo and self.exit_geo.is_moved_from(known_geo):
            raise ExitMovedError(known_geo=known_geo, geo=self.exit_geo)

        self.calls.append('start')
        self.modes.append(headless)
        if self.is_start_slow:
            await asyncio.sleep(0.05)
        if self.start_error:
            raise self.start_error

        return SimpleNamespace(
            warnings=self.warnings,
            plan=SimpleNamespace(headless=True),
            profile=self.store.get_profile(profile_id),
            relay=None,
        )

    async def stop(self, profile_id: str, is_restarting: bool = False):
        self.calls.append('stop')
        if self.is_stop_slow:
            await asyncio.sleep(0.05)
        runtime = self.determine_state(profile_id)
        if runtime.session:
            runtime.session.closed.set()
        if runtime.tracker:
            await asyncio.shield(runtime.tracker)


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> GuiState:
    """Состояние GUI на Маке, где abs ещё не скачан."""
    monkeypatch.setattr(AbsInstallation, 'determine_target', lambda self: 'macos-arm64')
    monkeypatch.setattr(ChromeSetup, 'find_abs_path', lambda self: None)

    return GuiState(FakeManager(tmp_path))


def add_profile(state: GuiState, name: str = 'Shop', **fields) -> Profile:
    """Профиль, по умолчанию с abs."""
    return state.manager.store.save_profile(Profile(name=name, **{'browser': BrowserKind.ABS} | fields))


def replace_download(state: GuiState, monkeypatch: pytest.MonkeyPatch, error: Exception | None = None) -> list[str]:
    """Подмена скачивания abs: оно длится 50 мс и кончается сборкой или ошибкой."""
    downloads: list[str] = []

    async def install():
        downloads.append('abs')
        await asyncio.sleep(0.05)
        if error:
            raise error

        monkeypatch.setattr(ChromeSetup, 'check_browser', lambda self, browser: None)

    monkeypatch.setattr(state, 'install_latest_abs', install)

    return downloads


async def test_start_downloads_abs_first(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Запуск без abs сначала скачивает его, для двух профилей один раз, и потом стартует."""
    downloads = replace_download(state, monkeypatch)
    first = add_profile(state)
    second = state.manager.store.save_profile(Profile(name='Mail', browser=BrowserKind.ABS))
    starter = ProfileStarter(state)
    starts = asyncio.gather(starter.start(first.profile_id), starter.start(second.profile_id))
    await asyncio.sleep(0.01)
    assert state.is_busy(first.profile_id)
    assert state.manager.calls == []
    assert await starts == [True, True]
    assert (downloads, state.manager.calls) == (['abs'], ['start', 'start'])


@pytest.mark.parametrize(('error', 'reason'), [
    (AbsInstallError('GitHub does not answer'), 'GitHub does not answer'),
    (OSError(28, 'No space left on device', '/abs/x.zip'), 'The disk is full, free some space'),
])
async def test_failed_download_gives_reason(
    state: GuiState,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    reason: str,
):
    """Если abs не скачался, профиль не стартует, а причина остаётся под ним до следующей правки."""
    replace_download(state, monkeypatch, error=error)
    profile = add_profile(state)
    assert not await ProfileStarter(state).start(profile.profile_id)
    assert state.find_problem(profile.profile_id) == f'ABS did not download: {reason}'
    assert state.manager.calls == []
    state.forget_problem(profile.profile_id)
    assert state.find_problem(profile.profile_id) == ''


async def test_cancel_while_abs_downloads(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Отмена запуска во время скачивания: abs докачивается, но профиль сам не открывается."""
    replace_download(state, monkeypatch)
    profile = add_profile(state)
    starter = ProfileStarter(state)
    start = asyncio.create_task(starter.start(profile.profile_id))
    await asyncio.sleep(0.01)
    await starter.stop(profile.profile_id)
    assert not await start
    assert 'start' not in state.manager.calls


async def test_download_after_stop_waits_for_unpacking(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Stop во время распаковки её не прерывает: новый запуск ждёт готовую ABS, а не получает ошибку «stopped»."""
    unpacked = asyncio.Event()
    installs: list[str] = []

    async def install() -> None:
        installs.append('abs')
        try:
            await unpacked.wait()

        except asyncio.CancelledError:
            await unpacked.wait()
            raise

    monkeypatch.setattr(state, 'install_latest_abs', install)
    monkeypatch.setattr(state, 'is_download_needed', lambda browser: not unpacked.is_set())
    first = asyncio.create_task(state.ensure_browser(BrowserKind.ABS))
    await asyncio.sleep(0.01)
    state.cancel_download(BrowserKind.ABS)
    second = asyncio.create_task(state.ensure_browser(BrowserKind.ABS))
    await asyncio.sleep(0.01)
    assert not second.done()
    unpacked.set()
    await second
    with pytest.raises(BrowserUnavailableError, match='was stopped'):
        await first
    assert installs == ['abs']


@pytest.mark.parametrize(('is_stopped', 'calls'), [(False, ['stop', 'start']), (True, ['stop', 'stop'])])
async def test_stop_during_restart_wins(state: GuiState, monkeypatch: pytest.MonkeyPatch, is_stopped: bool, calls: list[str]):
    """Stop, нажатый пока браузер перезапускается, оставляет его закрытым."""
    monkeypatch.setattr(ChromeSetup, 'check_browser', lambda self, browser: None)
    state.manager.is_stop_slow = True
    profile = add_profile(state)
    starter = ProfileStarter(state)
    restart = asyncio.create_task(starter.restart(profile.profile_id))
    await asyncio.sleep(0.01)
    if is_stopped:
        await starter.stop(profile.profile_id)
    await restart
    assert state.manager.calls == calls


def open_browser(state: GuiState, profile: Profile, exit_s: float = 0.25, headless: HeadlessMode = False):
    """Работающий браузер профиля, который после команды закрыться ещё пишет куки."""
    runtime = state.manager.determine_state(profile.profile_id)
    runtime.status = ProfileStatus.RUNNING
    runtime.session = SimpleNamespace(
        closed=asyncio.Event(),
        started_at=utc_now(),
        cdp_url=None,
        profile=profile,
        plan=SimpleNamespace(proxy=None, headless=headless is True, abs_build=None),
        display=object() if headless == 'virtual' else None,
    )

    async def close():
        await runtime.session.closed.wait()
        runtime.session = None
        await asyncio.sleep(exit_s)
        runtime.status = ProfileStatus.STOPPED

    runtime.tracker = asyncio.create_task(close())


def make_row(state: GuiState, profile: Profile) -> dict:
    """Строка профиля в таблице."""
    return RowGenerator(state).generate_profile_row(profile=profile, new_profile_id=None)


async def test_stopping_lasts_until_browser_is_gone(state: GuiState):
    """От нажатия Stop до конца процесса строка говорит Stopping и не предлагает ни Stop, ни Start, потом снова Start."""
    profile = add_profile(state)
    open_browser(state, profile)
    assert not state.is_stopping(profile.profile_id)
    stop = asyncio.create_task(ProfileStarter(state).stop(profile.profile_id))
    # Первый взгляд — сразу после команды, второй — когда окна уже нет, а процесс ещё пишет куки.
    for pause_s in (0.0, 0.02):
        await asyncio.sleep(pause_s)
        row = make_row(state, profile)
        assert (row['action'], row['state_text']) == ('stopping', 'Stopping')
        assert state.list_stopping_ids() == [profile.profile_id]
    await stop
    assert (make_row(state, profile)['action'], state.list_stopping_ids()) == ('start', [])


@pytest.mark.parametrize(
    ('headless', 'end'),
    [(False, 'just now'), (True, 'no window'), ('virtual', 'no window')],
)
async def test_row_says_no_window(state: GuiState, headless: HeadlessMode, end: str):
    """Браузер без окна, в том числе запущенный скриптом, назван в строке, а кнопка у него обычная: Stop."""
    profile = add_profile(state)
    open_browser(state, profile, headless=headless)
    row = make_row(state, profile)
    assert (row['state_text'], row['action']) == ('Open', 'stop')
    assert row['state_note'].endswith(end)
    stop = asyncio.create_task(ProfileStarter(state).stop(profile.profile_id))
    await asyncio.sleep(0)
    row = make_row(state, profile)
    assert row['state_text'] == 'Stopping'
    await stop


@pytest.mark.parametrize(
    ('is_linux', 'browser', 'headless', 'kept'),
    [
        (False, BrowserKind.ABS, False, False),
        (False, BrowserKind.ABS, True, True),
        # Chrome на Маке без окна оставляет сайту следы: после смены браузера окно возвращается.
        (False, BrowserKind.CHROME, True, False),
        (False, BrowserKind.CHROME, 'virtual', 'virtual'),
        (True, BrowserKind.CHROME, True, True),
        (True, BrowserKind.CHROMIUM, True, True),
    ],
)
async def test_restart_keeps_window_mode(
    state: GuiState,
    monkeypatch: pytest.MonkeyPatch,
    host_mac: Callable,
    host_linux: Callable,
    is_linux: bool,
    browser: BrowserKind,
    headless: HeadlessMode,
    kept: HeadlessMode,
):
    """Перезапуск открывает профиль так же, как он работал: с окном или без."""
    if is_linux:
        host_linux()
    monkeypatch.setattr(ChromeSetup, 'find_abs_path', lambda self: '/abs/abs')
    monkeypatch.setattr(ChromeSetup, 'check_browser', lambda self, browser: None)
    profile = add_profile(state)
    open_browser(state, profile, headless=headless)
    state.manager.store.update_profile(profile_id=profile.profile_id, changes={'browser': browser})
    await ProfileStarter(state).restart(profile.profile_id)
    assert (state.manager.calls, state.manager.modes) == (['stop', 'start'], [kept])


async def test_restart_on_server_keeps_guard(state: GuiState, monkeypatch: pytest.MonkeyPatch, host_linux: Callable):
    """В Docker у каждого окна свой Xvfb: перезапуск просит обычное окно, иначе защита от смены IP пропала бы."""
    host_linux()
    for name in DISPLAY_ENVS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(ChromeSetup, 'check_browser', lambda self, browser: None)
    profile = add_profile(state, browser=BrowserKind.CHROME)
    open_browser(state, profile, headless='virtual')
    await ProfileStarter(state).restart(profile.profile_id)
    assert state.manager.modes == [False]


async def test_cancelled_start_is_stopping(state: GuiState):
    """Отменённый запуск закрывает уже открытый браузер: строка говорит Stopping, а не предлагает отменить ещё раз."""
    profile = add_profile(state)
    runtime = state.manager.determine_state(profile.profile_id)
    runtime.status = ProfileStatus.STARTING

    async def launch():
        try:
            await asyncio.sleep(5.0)

        except asyncio.CancelledError:
            await asyncio.sleep(0.02)
            raise

    runtime.launch = asyncio.create_task(launch())
    await asyncio.sleep(0)
    assert state.is_busy(profile.profile_id)
    runtime.launch.cancel()
    await asyncio.sleep(0.01)
    assert (state.is_busy(profile.profile_id), state.is_stopping(profile.profile_id)) == (False, True)
    await asyncio.wait([runtime.launch])


async def test_restart_is_not_stopping(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """При перезапуске строка говорит Restarting и даёт его отменить: после отмены остаётся Stopping."""
    monkeypatch.setattr(ChromeSetup, 'check_browser', lambda self, browser: None)
    profile = add_profile(state)
    open_browser(state, profile)
    restart = asyncio.create_task(ProfileStarter(state).restart(profile.profile_id))
    await asyncio.sleep(0.01)
    row = make_row(state, profile)
    assert (row['state_text'], row['action']) == ('Restarting', 'cancel')
    state.cancel_starts([profile.profile_id])
    assert make_row(state, profile)['action'] == 'stopping'
    await restart
    assert 'start' not in state.manager.calls


@pytest.fixture
def toasts(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Что приложение сказало после массового запуска."""
    texts: list[str] = []
    monkeypatch.setattr(Toast, 'show', texts.append)

    return texts


async def test_warning_names_no_command(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Chromium без окна запущен из GUI: совет скачать ABS в настройках, без команды для терминала."""
    notify = Mock()
    monkeypatch.setattr(ui, 'notify', notify)
    monkeypatch.setattr(ChromeSetup, 'check_browser', lambda self, browser: None)
    state.manager.warnings = [HEADLESS_ABS_WARNING]
    profile = add_profile(state, browser=BrowserKind.CHROMIUM)
    assert await ProfileStarter(state).start(profile_id=profile.profile_id, headless=True)
    [text] = notify.call_args.args
    assert 'download ABS in Settings and give the profile the browser ABS' in text


async def test_theme_changed_in_another_tab(state: GuiState):
    """Тему сменили в одной вкладке: вторая берёт её сама."""
    shells = [GuiShell(state=state, api_port=8188, api_token=None) for _ in range(2)]

    def render():
        for shell in shells:
            shell.render()

    async with user_simulation(render) as user:
        await user.open('/')
        with user:
            shells[0].settings_page.theme_segments._pick(GuiTheme.DARK)
            shells[1]._show_state()
            shells[1].settings_page._refresh()
    assert state.manager.store.settings.theme is GuiTheme.DARK
    assert shells[0].dark.value is shells[1].dark.value is DARK_MODE_BY_THEME[GuiTheme.DARK]
    assert [shell.settings_page.theme_segments.value for shell in shells] == [GuiTheme.DARK] * 2


async def test_bulk_stop_ends_bulk_start(state: GuiState, monkeypatch: pytest.MonkeyPatch, toasts: list[str]):
    """Пять профилей запускаются по три, и нажат Stop: четвёртый и пятый уже не стартуют и не считаются упавшими."""
    monkeypatch.setattr(ChromeSetup, 'check_browser', lambda self, browser: None)
    monkeypatch.setattr(GuiState, 'is_abs_available', lambda self: True)
    state.manager.is_start_slow = True
    profile_ids = [add_profile(state, name=f'Shop {index}').profile_id for index in range(5)]
    starter = ProfileStarter(state)
    start = asyncio.create_task(starter.start_many(profile_ids))
    await asyncio.sleep(0.01)
    assert state.queued_profile_ids == set(profile_ids[3:])
    assert all(state.is_busy(profile_id) for profile_id in profile_ids[3:])
    await starter.stop_many(profile_ids)
    await start
    assert state.manager.calls.count('start') == 3
    assert toasts == ['Started 3 of 5. 2 canceled.']


async def test_bulk_stop_reports_gone_browsers(state: GuiState, toasts: list[str]):
    """Число остановленных названо, когда браузеров уже нет, и без тех, кого снова запустили, пока остальные закрывались."""
    profiles = [add_profile(state, name=f'Shop {index}') for index in range(3)]
    for profile in profiles:
        open_browser(state, profile)
    add_profile(state, name='Never started')
    stop = asyncio.create_task(ProfileStarter(state).stop_many(list(state.manager.store.profile_by_id)))
    await asyncio.sleep(0.02)
    assert (toasts, len(state.list_stopping_ids()), state.count_open_browsers()) == ([], 3, 3)
    await state.manager.determine_state(profiles[0].profile_id).tracker
    state.manager.determine_state(profiles[0].profile_id).status = ProfileStatus.RUNNING
    await stop
    assert toasts == ['Stopped 2 of 3.']


async def test_bulk_start_waits_for_stopping(state: GuiState, monkeypatch: pytest.MonkeyPatch, toasts: list[str]):
    """Start, нажатый пока браузеры закрываются, ждёт их конца и запускает профили, а не молча пропускает."""
    monkeypatch.setattr(ChromeSetup, 'check_browser', lambda self, browser: None)
    monkeypatch.setattr(GuiState, 'is_abs_available', lambda self: True)
    profiles = [add_profile(state, name=f'Shop {index}') for index in range(2)]
    for profile in profiles:
        open_browser(state, profile)
    profile_ids = [profile.profile_id for profile in profiles]
    starter = ProfileStarter(state)
    stop = asyncio.create_task(starter.stop_many(profile_ids))
    await asyncio.sleep(0.02)
    start = asyncio.create_task(starter.start_many(profile_ids))
    await asyncio.sleep(0.01)
    assert make_row(state, profiles[0])['state_text'] == 'Waiting'
    assert 'start' not in state.manager.calls
    await asyncio.gather(stop, start)
    assert state.manager.calls.count('start') == 2
    assert 'Started 2 of 2.' in toasts


async def test_idle_window_sends_nothing(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Ничего не изменилось: странице не уходит ни одного обновления, от каждого она рисует все свои таблицы заново."""
    sent_elements: list[ui.element] = []
    shell = GuiShell(state=state, api_port=8188, api_token=None)
    async with user_simulation(shell.render) as user:
        await user.open('/')
        monkeypatch.setattr(ui.element, 'update', lambda element: sent_elements.append(element))
        with user:
            shell._show_state()
        assert not sent_elements


@pytest.mark.parametrize(('error', 'text'), [
    (OSError(28, 'No space left on device'), 'This did not work. The disk is full, free some space.'),
    (PermissionError(13, 'Permission denied', '/data/.tmp-1x'), f'This did not work. Permission denied: {Path("/data")}.'),
    (ProfileNotFoundError('No profile 959dcc35'), 'This profile is deleted already.'),
    (ProxyNotFoundError('No proxy 959dcc35'), 'This proxy is deleted already.'),
    (TimeoutError('JavaScript did not respond within 1.0 s'), ''),
])
async def test_error_of_button_is_told(state: GuiState, monkeypatch: pytest.MonkeyPatch, error: Exception, text: str):
    """Диск не взял запись или профиль удалён в другой вкладке: окно говорит, а не молчит. Чужая ошибка так не называется."""
    shell = GuiShell(state=state, api_port=8188, api_token=None)
    async with user_simulation(shell.render) as user:
        await user.open('/')
        monkeypatch.setattr(state.manager.store, 'save_settings', Mock(side_effect=error))
        theme_button = shell.settings_page.theme_segments.button_by_value[GuiTheme.DARK]
        UserInteraction(user, {theme_button}, None).click()
        assert user.notify.messages == [text] * bool(text)


async def test_logs_open_from_menu_of_app(state: GuiState):
    """Слева разделы для работы, а справка, журнал и выход под именем приложения: оно и отмечено, пока журнал на экране."""
    shell = GuiShell(state=state, api_port=8188, api_token=None)
    async with user_simulation(shell.render) as user:
        await user.open('/')
        titles = [item.props['title'] for item in user.find(kind=SideItem).elements if 'sub' not in item.classes]
        assert sorted(titles) == [
            'AI agents', 'AI automation', 'Extensions', 'Find', 'Logins', 'Profiles', 'Proxies', 'Settings',
        ]
        item_by_title = {
            element.text: element.parent_slot.parent
            for element in shell.brand_menu.descendants()
            if getattr(element, 'text', '')
        }
        assert list(item_by_title) == [
            'What is new…', 'Guide', 'Telegram group', 'Source code', 'Problem report…', 'Logs', 'Quit',
        ]
        UserInteraction(user, {item_by_title['Logs']}, None).click()
        assert shell.panels.value == 'logs'
        assert [name for name, item in shell.item_by_page.items() if 'active' in item.classes] == ['logs']


async def test_pages_of_ai_stand_in_menu(state: GuiState):
    """Страницы ИИ видны в меню слева только в его разделе, отмечена открытая, и открывает их то же меню."""
    shell = GuiShell(state=state, api_port=8188, api_token=None)
    async with user_simulation(shell.render) as user:
        await user.open('/')
        assert not any(item.visible for item in shell.item_by_tab.values())
        with user:
            shell._open_page('tasks')
        assert all(item.visible for item in shell.item_by_tab.values())
        UserInteraction(user, {shell.item_by_tab['results']}, None).click()
        assert [tab for tab, item in shell.item_by_tab.items() if 'active' in item.classes] == ['results']
        assert shell.tasks_page.title_label.text == 'Results'
        assert shell.tasks_page.read_place()['tab'] == 'results'
        with user:
            shell.tasks_page.open_tab('lists')
            assert shell.item_by_tab['lists'].props['aria-current'] == 'page'
            shell._open_page('profiles')
        assert not any(item.visible for item in shell.item_by_tab.values())


async def test_quit_counts_every_open_browser(state: GuiState):
    """Вопрос о выходе считает работающие, стартующие и закрывающиеся браузеры, а без них молчит."""
    shell = GuiShell(state=state, api_port=8188, api_token=None)
    assert shell._generate_running_text() == ''
    profiles = [add_profile(state, name=f'Shop {index}') for index in range(3)]
    open_browser(state, profiles[0])
    assert shell._generate_running_text() == '1 open browser will close.'
    open_browser(state, profiles[1])
    state.manager.determine_state(profiles[1].profile_id).session.closed.set()
    state.manager.determine_state(profiles[2].profile_id).status = ProfileStatus.STARTING
    assert shell._generate_running_text() == '3 open browsers will close.'
    await state.manager.determine_state(profiles[1].profile_id).tracker
    assert shell._generate_running_text() == '2 open browsers will close.'


async def test_quit_names_vanishing_profiles(state: GuiState):
    """Открытый одноразовый профиль исчезнет вместе с окном: вопрос о выходе называет его."""
    shell = GuiShell(state=state, api_port=8188, api_token=None)
    profiles = [add_profile(state, name=f'One-time {index}', throwaway=True) for index in range(1, 4)]
    open_browser(state, profiles[0])
    assert shell._generate_running_text() == (
        '1 open browser will close. One-time 1 vanishes with everything in it.'
    )
    open_browser(state, profiles[1])
    assert shell._generate_running_text() == (
        '2 open browsers will close. One-time 1, One-time 2 vanish with everything in them.'
    )


async def test_window_marks_its_starts(state: GuiState, ready_abs: None):
    """Профиль, который открыл человек, не закрывается вместе со скриптом."""
    profile = add_profile(state, throwaway=True)
    await ProfileStarter(state).start(profile.profile_id)
    assert state.manager.determine_state(profile.profile_id).is_opened_by_person


async def test_quit_names_running_import(state: GuiState):
    """Выход обрывает импорт cookies или истории: вопрос называет профиль, а когда их несколько, говорит сколько."""
    shell = GuiShell(state=state, api_port=8188, api_token=None)
    profiles = [add_profile(state, name=f'Wallet {index}') for index in range(1, 3)]
    state.manager.importing_ids = [profiles[0].profile_id]
    assert shell._generate_running_text() == 'An import into Wallet 1 is not finished. Quitting stops it.'
    open_browser(state, profiles[1])
    state.manager.importing_ids.append(profiles[1].profile_id)
    assert shell._generate_running_text() == (
        '1 open browser will close. An import into 2 profiles is not finished. Quitting stops it.'
    )


async def test_update_reopens_visible_browsers(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """После обновления снова открываются профили, у которых было окно, кроме удалённых за это время и тех, что грелись."""
    monkeypatch.setattr(ChromeSetup, 'check_browser', lambda self, browser: None)
    monkeypatch.setattr(GuiState, 'is_abs_available', lambda self: True)
    shell = GuiShell(state=state, api_port=8188, api_token=None)
    visible, headless, virtual, warming, stopped = [add_profile(state, name=f'Shop {index}') for index in range(5)]
    for profile in (visible, headless, virtual, warming):
        open_browser(state, profile)
    monkeypatch.setattr(state.warm_up, 'is_busy', lambda profile_id: profile_id == warming.profile_id)
    state.manager.get_session(headless.profile_id).plan.headless = True
    state.manager.get_session(virtual.profile_id).display = SimpleNamespace(name=':99')
    assert shell._list_visible_ids() == [visible.profile_id]
    state.reopen_ids = ['deadbeef', stopped.profile_id]
    async with user_simulation(shell._reopen_profiles) as user:
        await user.open('/')
        await wait_until(lambda: state.manager.calls, 'Профиль не открылся')
        await asyncio.sleep(0.05)
    assert state.manager.calls == ['start']
    assert state.reopen_ids == []


async def test_reopening_outlives_closed_page(state: GuiState, ready_abs: None):
    """После обновления страницу сразу закрыли: профили, которые ждали своей очереди, всё равно открываются."""
    state.manager.is_start_slow = True
    state.reopen_ids = [add_profile(state, name=f'Shop {index}').profile_id for index in range(5)]
    shell = GuiShell(state=state, api_port=8188, api_token=None)
    async with user_simulation(lambda: ui.timer(0.01, shell._reopen_profiles, once=True)) as user:
        await user.open('/')
        await wait_until(lambda: state.manager.calls.count('start') >= 3, 'Первые три профиля не открылись')
        user.client.delete()
        await wait_until(lambda: state.manager.calls.count('start') == 5, 'Остальные два профиля не открылись')


async def test_page_closed_at_news_reopens_profiles(state: GuiState, ready_abs: None, monkeypatch: pytest.MonkeyPatch):
    """Вкладку закрыли, едва она сказала об обновлении: профили, которые оно закрыло, всё равно открываются."""
    notices: list[str] = []
    monkeypatch.setattr(Toast, 'show_button', lambda text, **_: notices.append(text))
    state.updated_to = __version__
    state.reopen_ids = [add_profile(state).profile_id]
    shell = GuiShell(state=state, api_port=8188, api_token=None)
    async with user_simulation(shell.render) as user:
        await user.open('/')
        await wait_until(lambda: notices, 'Страница не сказала об обновлении')
        user.client.delete()
        await wait_until(lambda: state.manager.calls == ['start'], 'Профиль не открылся')


async def test_update_outlives_closed_page(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Страницу закрыли, пока браузеры ещё закрываются: приложение всё равно выходит, и обновление ставится."""
    open_counts: list[int] = []
    monkeypatch.setattr(state.installation, 'determine_update_argv', lambda: ['uv', 'tool', 'upgrade', 'antidetect'])
    monkeypatch.setattr(state.installation, 'start_update', lambda **fields: None)
    monkeypatch.setattr(app, 'shutdown', lambda: open_counts.append(state.count_open_browsers()))
    open_browser(state, add_profile(state), exit_s=0.3)
    state.latest_version = '99.0.0'
    shell = GuiShell(state=state, api_port=8188, api_token=None)
    shell.update_pause_s = shell.end_pause_s = 0.01
    async with user_simulation(shell._show_update) as user:
        await user.open('/')
        user.find('Update and restart').click()
        await user.should_see('Waiting for 1 browser')
        user.client.delete()
        await asyncio.sleep(0.4)
    assert open_counts == [0]


@pytest.mark.parametrize('is_update', [False, True])
async def test_page_says_that_app_is_closed(state: GuiState, monkeypatch: pytest.MonkeyPatch, is_update: bool):
    """Вкладка остаётся открытой без приложения: последним словом она говорит, закрыто оно или обновляется."""
    scripts: list[str] = []
    monkeypatch.setattr(state.installation, 'determine_update_argv', lambda: ['uv', 'tool', 'upgrade', 'antidetect'])
    monkeypatch.setattr(state.installation, 'start_update', lambda **fields: None)
    monkeypatch.setattr(Client, 'run_javascript', lambda client, code: scripts.append(code))
    monkeypatch.setattr(app, 'shutdown', lambda: scripts.append('shutdown'))
    state.latest_version = '99.0.0'
    shell = GuiShell(state=state, api_port=8188, api_token=None)
    shell.update_pause_s = shell.end_pause_s = 0.01
    async with user_simulation(shell._show_update if is_update else shell._confirm_quit) as user:
        await user.open('/')
        user.find(kind=ui.button, content='Update and restart' if is_update else 'Quit').click()
        await wait_until(lambda: 'shutdown' in scripts, 'Приложение не закрылось')
    text = 'ABS updates itself. This page opens again in a minute.' if is_update else 'ABS is closed. You can close this tab.'
    assert text in scripts[-2]
    assert scripts[-1] == 'shutdown'


def test_window_ends_with_server():
    """SIGTERM обрывает приложение без уборки Python, поэтому процесс окна оно завершает само."""
    window = multiprocessing.get_context('spawn').Process(target=time.sleep, args=(30.0,), daemon=True)
    window.start()
    GuiServer._close_window()
    window.join(timeout=5.0)
    assert window.exitcode


async def test_help_opens_links(state: GuiState):
    """Меню Help ведёт на сайты настоящими ссылками: окно приложения на Маке не слушает window.open()."""
    async with user_simulation(lambda: GuiShell(state=state, api_port=8188, api_token=None).render()) as user:
        await user.open('/')
        items = [item for item in user.find(kind=ui.menu_item).elements if 'href' in item.props]
        assert {(item.props['href'], item.props['target']) for item in items} == {(url, '_blank') for _, url in HELP_LINKS}


async def test_double_click_updates_once(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Двойной щелчок по «Update and restart» запускает обновление один раз."""
    updates: list[str] = []
    monkeypatch.setattr(state.installation, 'determine_update_argv', lambda: ['uv', 'tool', 'upgrade', 'antidetect'])
    monkeypatch.setattr(state.installation, 'start_update', lambda **fields: updates.append(fields['version']))
    state.latest_version = '99.0.0'
    state.is_local = True
    shell = GuiShell(state=state, api_port=8188, api_token=None)
    async with user_simulation(shell._show_update) as user:
        await user.open('/')
        user.find('Update and restart').click().click()
        await wait_until(lambda: updates, 'Обновление не началось')
        await asyncio.sleep(0.05)
    assert updates == ['99.0.0']


async def test_update_asks_to_quit_agent(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """ИИ-агент держит программу: браузеры не закрываются, окно говорит, что закрыть, и обновляет потом."""
    updates: list[str] = []
    errors: list[str] = []
    monkeypatch.setattr(Toast, 'error', errors.append)
    monkeypatch.setattr(state.installation, 'determine_update_argv', lambda: ['uv', 'tool', 'upgrade', 'antidetect'])
    monkeypatch.setattr(state.installation, 'start_update', lambda **fields: updates.append(fields['version']))
    monkeypatch.setattr(state.installation, 'is_in_use', lambda: not errors)
    state.latest_version = '99.0.0'
    shell = GuiShell(state=state, api_port=8188, api_token=None)
    async with user_simulation(shell._show_update) as user:
        await user.open('/')
        user.find('Update and restart').click()
        await wait_until(lambda: errors, 'Окно не сказало об агенте')
        assert 'Quit the AI agents, such as Claude Code or Codex' in errors[0]
        assert updates == []
        user.find('Update and restart').click()
        await wait_until(lambda: updates, 'Обновление не началось')
    assert updates == ['99.0.0']


def test_failed_update_names_agent(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Обновление не встало, потому что программу держали: вместо «подождите» сказано, что закрыть."""
    errors: list[str] = []
    monkeypatch.setattr(Toast, 'error', errors.append)
    monkeypatch.setattr(state.installation, 'is_in_use', lambda: True)
    state.updated_to = '99.0.0'
    GuiShell(state=state, api_port=8188, api_token=None)._show_update_result()
    [error] = errors
    assert 'Quit the AI agents' in error
    assert 'press Update to 99.0.0' in error


async def test_update_names_move_to_arm(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """С Python для Intel на Apple silicon окно обновления говорит, что приложение переедет на родной Python."""
    monkeypatch.setattr(state.installation, 'kind', InstallKind.UV_TOOL)
    monkeypatch.setattr(state.installation, 'arm_package', 'antidetect[native]')
    state.latest_version = '99.0.0'
    async with user_simulation(GuiShell(state=state, api_port=8188, api_token=None)._show_update) as user:
        await user.open('/')
        await user.should_see('gets one for Apple silicon')
        await user.should_see('uv tool upgrade --python cpython-3.13-macos-aarch64-none antidetect')


def test_failed_update_says_what_to_do(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Обновление не встало: сообщение говорит, что делать, а вывод программы остаётся в журнале."""
    errors: list[str] = []
    monkeypatch.setattr(Toast, 'error', errors.append)
    monkeypatch.setattr(state.installation, 'kind', InstallKind.UV_TOOL)
    state.update_log_path.parent.mkdir(parents=True)
    state.update_log_path.write_text('$ uv tool upgrade antidetect\nNothing to upgrade\n', encoding='utf-8')
    state.updated_to = '99.0.0'
    GuiShell(state=state, api_port=8188, api_token=None)._show_update_result()
    assert errors == [
        f'Version 99.0.0 did not install, the app is still {__version__}. Wait a few minutes and press Update to '
        '99.0.0 on the left again. If that does not help, quit the app and run this in a terminal: '
        f'uv tool upgrade antidetect. The output of the update is in {state.update_log_path}.',
    ]


def test_update_is_announced_once(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Новая версия называет себя один раз и предлагает список изменений, как бы её ни поставили."""
    notices: list[str] = []
    monkeypatch.setattr(Toast, 'show_button', lambda text, button_title, on_click: notices.append(f'{text} {button_title}'))
    state.manager.store._save_version(is_announced=False, old_version='5.0.0')
    state.updated_to = __version__
    GuiShell(state=state, api_port=8188, api_token=None)._show_update_result()
    assert notices == [f'Updated to {__version__}. What is new…']
    assert not state.manager.store.is_updated()
    assert not Store(state.manager.store.data_path).is_updated()


def test_newer_version_is_named_once(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Папку открывала версия новее: приложение называет её один раз за запуск."""
    errors: list[str] = []
    monkeypatch.setattr(Toast, 'error', errors.append)
    state.newer_version = '99.0.0'
    shell = GuiShell(state=state, api_port=8188, api_token=None)
    shell._show_newer_version()
    shell._show_newer_version()
    assert len(errors) == 1
    assert errors[0].startswith('Version 99.0.0 has opened this data folder')


def test_damaged_files_are_named_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Файлы сломаны, и профиля нет в списке, а прокси в пуле: приложение один раз называет эти файлы."""
    errors: list[str] = []
    monkeypatch.setattr(Toast, 'error', errors.append)
    for name in ('profiles/af99ce59/profile.json', 'proxies.json'):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(bytes(900))
    shell = GuiShell(state=GuiState(ProfileManager(tmp_path)), api_port=8188, api_token=None)
    shell._show_broken_files()
    shell._show_broken_files()
    assert len(errors) == 1
    assert re.match(r'Damaged files did not load: profiles/af99ce59/profile\.json, proxies\.json\.broken-\w{8}\. ', errors[0])


@pytest.mark.parametrize('log_name', ['gui.log', 'app.log'])
def test_update_offers_to_delete_logs(state: GuiState, monkeypatch: pytest.MonkeyPatch, log_name: str):
    """После обновления приложение один раз предлагает удалить логи прошлых версий, а без них молчит."""
    offers: list[str] = []
    monkeypatch.setattr(Toast, 'show_button', lambda text, button_title, on_click: offers.append(text))
    logs_path = state.update_log_path.parent
    logs_path.mkdir(parents=True)
    logs_path.joinpath(log_name).touch()
    state.updated_to = __version__
    shell = GuiShell(state=state, api_port=8188, api_token=None)
    shell._show_update_result()
    shell._show_update_result()
    assert offers == [f'Updated to {__version__}.'] + [OLD_LOGS_TEXT] * (log_name == 'gui.log')


async def test_bulk_start_counts_failures(state: GuiState, monkeypatch: pytest.MonkeyPatch, toasts: list[str]):
    """Профиль, который не запустился, назван упавшим, а не отменённым."""
    monkeypatch.setattr(ChromeSetup, 'check_browser', lambda self, browser: None)
    monkeypatch.setattr(GuiState, 'is_abs_available', lambda self: False)
    profile_ids = [add_profile(state, name=f'Shop {index}').profile_id for index in range(2)]
    await ProfileStarter(state).start_many(profile_ids)
    assert toasts == ['Started 0 of 2. 2 profiles did not start.']


@pytest.mark.parametrize(('count', 'is_offered'), [(1, False), (2, True)])
async def test_failed_starts_are_shown(
    state: GuiState,
    monkeypatch: pytest.MonkeyPatch,
    toasts: list[str],
    count: int,
    is_offered: bool,
):
    """После запуска пачки кнопка «Show» открывает именно тех, кто не запустился. У одного профиля причина и так в строке."""
    shown: list[list[str]] = []
    buttons: list[tuple[str, str, Callable[[], None]]] = []
    monkeypatch.setattr(ChromeSetup, 'check_browser', lambda self, browser: None)
    monkeypatch.setattr(GuiState, 'is_abs_available', lambda self: False)
    monkeypatch.setattr(
        Toast, 'show_button', lambda text, button_title, on_click: buttons.append((text, button_title, on_click)),
    )
    profile_ids = [add_profile(state, name=f'Shop {index}').profile_id for index in range(count)]
    await ProfileStarter(state=state, show_failed=shown.append).start_many(profile_ids)
    assert (bool(buttons), toasts) == (is_offered, [])
    for text, button_title, show in buttons:
        assert (text, button_title) == ('Started 0 of 2. 2 profiles did not start.', 'Show')
        show()
    assert shown == [profile_ids] * is_offered


async def test_deleted_profile_leaves_line(state: GuiState, monkeypatch: pytest.MonkeyPatch, toasts: list[str]):
    """Профиль удалили, пока он ждал своей очереди: остальные запускаются дальше."""
    monkeypatch.setattr(ChromeSetup, 'check_browser', lambda self, browser: None)
    monkeypatch.setattr(GuiState, 'is_abs_available', lambda self: True)
    state.manager.is_start_slow = True
    profile_ids = [add_profile(state, name=f'Shop {index}').profile_id for index in range(5)]
    start = asyncio.create_task(ProfileStarter(state).start_many(profile_ids))
    await asyncio.sleep(0.01)
    state.cancel_starts(profile_ids[3:4])
    state.manager.store.delete_profile(profile_ids[3])
    await start
    assert state.manager.calls.count('start') == 4
    assert toasts == ['Started 4 of 5. 1 canceled.']


@pytest.mark.parametrize(
    ('template', 'is_proxy_ok'),
    [(None, False), ('{user}-session-{session}', True)],
)
async def test_dead_start_marks_proxy(
    state: GuiState,
    monkeypatch: pytest.MonkeyPatch,
    template: str | None,
    is_proxy_ok: bool,
):
    """Запуск, упавший на прокси, виден и на странице прокси, но конец чужой сессии прокси не портит."""
    monkeypatch.setattr(ChromeSetup, 'check_browser', lambda self, browser: None)
    store = state.manager.store
    entry = store.add_proxies(proxies=[store.parser.parse(PROXY_URL)], tags=[])[0]
    store.save_proxy_check(proxy_id=entry.proxy_id, check=ProxyCheck(is_ok=True, geo=BERLIN))
    if template:
        store.update_proxy(proxy_id=entry.proxy_id, changes={'sticky_template': template})
    profile = add_profile(state, proxy_id=entry.proxy_id, sticky_session=bool(template))
    state.manager.start_error = GeoLookupError('Proxy socks5://user:***@203.0.113.7:1080 does not work: Timed out')
    assert not await ProfileStarter(state).start(profile.profile_id)
    check = store.get_proxy(entry.proxy_id).check
    assert check.is_ok is is_proxy_ok
    assert is_proxy_ok or check.error == 'Timed out'


async def test_report_of_start_survives_deletion(state: GuiState, ready_abs: None):
    """Профили удалили во время запуска пачки: её итог всё равно виден на странице."""
    profile_ids = [add_profile(state, name=f'Shop {index}').profile_id for index in range(2)]
    state.manager.start_error = ProfileNotFoundError(f'No profile {profile_ids[0]}')
    starter = ProfileStarter(state)
    async with user_simulation(lambda: ui.button('Run', on_click=lambda: starter.start_many(profile_ids))) as user:
        await user.open('/')
        user.find('Run').click()
        await wait_until(lambda: user.notify.messages, 'Итога нет')
        assert user.notify.messages == ['Started 0 of 2. 2 canceled.']


async def test_start_of_profile_deleted_elsewhere(state: GuiState, ready_abs: None, toasts: list[str]):
    """Профиль удалили, пока он ждал запуска: сказано его имя, а не номер папки."""
    profile = add_profile(state)
    state.manager.start_error = ProfileNotFoundError(f'No profile {profile.profile_id}')
    assert not await ProfileStarter(state).start(profile.profile_id)
    assert toasts == [f'{profile.name} was deleted before it opened.']


def add_seen_profile(state: GuiState, name: str, **fields) -> Profile:
    """Профиль, который сайты уже видели из Берлина."""
    seen_fields = {
        'proxy_id': 'proxy',
        'sticky_exit': StickyExit(login_id='', geo=BERLIN),
        'last_started_at': utc_now(),
    }
    profile = add_profile(state, name=name, **seen_fields | fields)
    add_browser_data(store=state.manager.store, profile=profile)

    return profile


@pytest.fixture
def ready_abs(monkeypatch: pytest.MonkeyPatch):
    """abs стоит на месте, скачивать его не нужно."""
    monkeypatch.setattr(ChromeSetup, 'check_browser', lambda self, browser: None)
    monkeypatch.setattr(GuiState, 'is_abs_available', lambda self: True)


@pytest.mark.parametrize(
    ('proxy_id', 'title', 'place', 'text'),
    [
        ('proxy', 'from another country', 'PL Warsaw', RISK_TEXT_BY_NAME[StartRisk.COUNTRY]),
        (None, 'without a proxy', OWN_IP_PLACE, RISK_TEXT_BY_NAME[StartRisk.OWN_IP]),
    ],
)
@pytest.mark.parametrize('names', [['Shop'], ['A', 'B', 'C', 'D']])
@pytest.mark.parametrize('is_agreed', [True, False])
async def test_start_from_another_place_asks_once(
    state: GuiState,
    ready_abs: None,
    toasts: list[str],
    proxy_id: str | None,
    title: str,
    place: str,
    text: str,
    names: list[str],
    is_agreed: bool,
):
    """Прокси переехал или его убрали: до браузера один вопрос на всех, и двойной щелчок второго не даёт."""
    state.manager.exit_geo = WARSAW
    profile_ids = [add_seen_profile(state, name=name, proxy_id=proxy_id).profile_id for name in names]
    # Этот профиль сайты ещё не видели: о нём не спрашиваем.
    profile_ids.append(add_profile(state, name='New', sticky_exit=StickyExit(login_id='', geo=BERLIN)).profile_id)
    line = f'{place} now, DE Berlin before.'
    lines = [line] if len(names) == 1 else [f'A: {line}', f'B: {line}', f'C: {line}', 'And 1 more.']
    question = f'Start {"Shop" if len(names) == 1 else "4 profiles"} {title}?'
    starter = ProfileStarter(state)
    async with user_simulation(lambda: ui.button('Run', on_click=lambda: starter.start_many(profile_ids, headless=True))) as user:
        await user.open('/')
        user.find('Run').click().click()
        await user.should_see(question)
        await user.should_see('\n'.join([*lines, text]))
        await wait_until(lambda: state.manager.modes, 'Новый профиль не открылся без вопроса')
        await asyncio.sleep(0.05)
        assert len(user.find(question).elements) == 1
        assert (state.manager.modes, toasts) == ([True], [])
        user.find(kind=ui.button, content='Start' if is_agreed else 'Cancel').click().click()
        messages = ['Started 4 of 4.'] if is_agreed and len(names) > 1 else []
        modes = [True] * (len(profile_ids) if is_agreed else 1)
        await wait_until(lambda: (state.manager.modes, toasts) == (modes, messages), 'Профили не открылись')
        await asyncio.sleep(0.05)
        assert (state.manager.modes, toasts) == (modes, messages)
        user.find('Run').click()
        await user.should_see(question)


@pytest.mark.parametrize('browser', [BrowserKind.CHROME, BrowserKind.ABS])
@pytest.mark.parametrize('headless', [True, False])
async def test_other_way_of_start_asks_nothing(
    state: GuiState,
    host_linux: Callable,
    ready_abs: None,
    browser: BrowserKind,
    headless: bool,
):
    """Раньше профиль открывали с окном, теперь без него, или наоборот: запуск не спрашивает."""
    host_linux()
    profile = add_seen_profile(state, name='Shop', browser=browser, last_started_headless=not headless)
    assert await ProfileStarter(state).start(profile.profile_id, headless=headless)


async def test_questions_come_one_after_another(state: GuiState, ready_abs: None):
    """У группы разные причины: второй вопрос ждёт ответа на первый, даже если это отказ."""
    state.manager.exit_geo = WARSAW
    lost = add_seen_profile(state, name='Lost', proxy_id=None)
    moved = add_seen_profile(state, name='Moved')
    starter = ProfileStarter(state)
    profile_ids = [lost.profile_id, moved.profile_id]
    async with user_simulation(lambda: ui.button('Run', on_click=lambda: starter.start_many(profile_ids, headless=True))) as user:
        await user.open('/')
        user.find('Run').click()
        await user.should_see('Start Lost without a proxy?')
        await user.should_not_see('Start Moved from another country?')
        user.find('Cancel').click()
        await user.should_see('Start Moved from another country?')
        assert state.manager.modes == []


async def test_question_outlives_closed_editor(state: GuiState, ready_abs: None):
    """Редактор закрыли сразу после Start: вопрос всё равно виден, он лежит на странице, а не внутри панели."""
    state.manager.exit_geo = WARSAW
    profile = add_seen_profile(state, name='Shop')

    def render():
        with ui.dialog(value=True) as editor:
            ui.button('Run', on_click=lambda: (editor.close(), ProfileStarter(state).start(profile.profile_id))[1])

    async with user_simulation(render) as user:
        await user.open('/')
        user.find('Run').click()
        await user.should_see('Start Shop from another country?')
        user.find(kind=ui.button, content='Start').click()
        await wait_until(lambda: state.manager.modes == [False], 'Профиль не открылся')


async def test_abs_profile_without_build(state: GuiState):
    """Профиль с abs на системе без сборки не стартует и говорит, что сделать."""
    state.abs_target = None
    profile = add_profile(state)
    assert not await ProfileStarter(state).start(profile.profile_id)
    assert 'Pick another browser' in state.find_problem(profile.profile_id)


@pytest.mark.parametrize(('message', 'logged'), [
    (
        'http://127.0.0.1:8188/cpd?proxy=http://bob:s3cret@203.0.113.10:80&token=t0ken not found',
        'http://127.0.0.1:8188/cpd not found',
    ),
    ('Why? The page is slow', 'Why? The page is slow'),
])
def test_log_has_no_parameters_of_address(message: str, logged: str):
    """NiceGUI пишет неизвестный адрес в журнал: логина прокси и токена из него там нет."""
    record = logging.LogRecord('nicegui', logging.WARNING, 'x.py', 1, message, None, None)
    assert GuiServer.cut_parameters(record)
    assert record.getMessage() == logged


@pytest.mark.parametrize(('name', 'value'), [
    # Иначе fetch no-cors чужого сайта удаётся, а на закрытом порту падает.
    ('headers', [('Cross-Origin-Resource-Policy', 'same-site')]),
    # Скрипт отдаёт странице файл на 13 МБ из памяти: с 16 МБ uvicorn его соединение рвалось.
    ('ws_max_size', 100 * 1024 * 1024),
    # С 3 секундами NiceGUI страница, замершая на 6 с при запуске двадцати профилей, грузилась заново без открытого редактора.
    ('reconnect_timeout', 30.0),
])
def test_server_of_window(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, value: object):
    """Ответы сервера закрыты для чужих сайтов, а по вебсокету он берёт столько же, сколько сам Chrome."""
    fake_ui = MagicMock()
    monkeypatch.setattr('antidetect.gui.app.ui', fake_ui)
    for module_name in ('app', 'LocalApi'):
        monkeypatch.setattr(f'antidetect.gui.app.{module_name}', MagicMock())
    server = GuiServer(ProfileManager(tmp_path))
    server.run(host='127.0.0.1', port=1, native=False, show=False, token=None)
    assert fake_ui.run.call_args.kwargs[name] == value


def test_quit_ends_queues_before_browsers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Выход и Ctrl+C: сначала кончаются очереди прогрева и AI, иначе вместо закрытого браузера открылся бы следующий."""
    fake_app = MagicMock()
    monkeypatch.setattr('antidetect.gui.app.app', fake_app)
    for name in ('ui', 'LocalApi'):
        monkeypatch.setattr(f'antidetect.gui.app.{name}', MagicMock())
    server = GuiServer(ProfileManager(tmp_path))
    server.run(host='127.0.0.1', port=1, native=False, show=False, token=None)
    ends = [call.args[0] for call in fake_app.on_shutdown.call_args_list]
    assert max(map(ends.index, (server.state.warm_up.stop_all, server.state.ai.stop_all))) < ends.index(server.manager.stop_all)


def test_silent_page_waits_for_days(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Свёрнутое окно молчит минутами: сервер забывал его через 30 с, и с возвратом открывались профили."""
    fake_ui = MagicMock()
    monkeypatch.setattr('antidetect.gui.app.ui', fake_ui)
    for module_name in ('app', 'LocalApi'):
        monkeypatch.setattr(f'antidetect.gui.app.{module_name}', MagicMock())
    GuiServer(ProfileManager(tmp_path)).run(host='127.0.0.1', port=1, native=False, show=False, token=None)
    [call] = fake_ui.page.call_args_list
    assert call.args == ('/',)
    assert call.kwargs['reconnect_timeout'] >= 60 * 60 * 24  # 1 day


@pytest.fixture(autouse=True)
def keep_language(monkeypatch: pytest.MonkeyPatch):
    """Язык, который окно взяло у этого Мака, не достаётся другим тестам."""
    monkeypatch.setattr(LANGUAGE, 'catalog', LANGUAGE.catalog)


def run_window(monkeypatch: pytest.MonkeyPatch, manager: ProfileManager) -> dict[str, object]:
    """Аргументы, с которыми приложение открывает своё окно."""
    window_args: dict[str, object] = {}
    fake_app = MagicMock()
    fake_app.native.window_args = window_args
    monkeypatch.setattr('antidetect.gui.app.app', fake_app)
    for name in ('ui', 'LocalApi'):
        monkeypatch.setattr(f'antidetect.gui.app.{name}', MagicMock())
    GuiServer(manager).run(host='127.0.0.1', port=1, native=True, show=False, token=None)

    return window_args


def test_updated_app_opens_same_place(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Приложение обновилось и открылось само: его окно показывает то место, где человек нажал «Update»."""
    monkeypatch.setenv(PAGE_ENV, './?page=tasks&tab=results')
    assert run_window(monkeypatch, ProfileManager(tmp_path))['url'] == 'http://127.0.0.1:1/?page=tasks&tab=results'
    assert 'url' not in run_window(monkeypatch, ProfileManager(tmp_path))


@pytest.mark.parametrize(('theme', 'system', 'is_system_dark', 'is_dark'), [
    (GuiTheme.DARK, 'linux', False, True),
    (GuiTheme.LIGHT, 'darwin', True, False),
    (GuiTheme.SYSTEM, 'darwin', True, True),
    (GuiTheme.SYSTEM, 'darwin', False, False),
    pytest.param(GuiTheme.SYSTEM, 'linux', True, False, marks=needs_posix),
])
def test_dark_window_opens_dark(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    theme: GuiTheme,
    system: str,
    is_system_dark: bool,
    is_dark: bool,
):
    """Окно pywebview белое, пока страницы нет: тёмное приложение открывалось белой вспышкой."""
    manager = ProfileManager(tmp_path)
    manager.store.settings.theme = theme
    monkeypatch.setattr('sys.platform', system)
    monkeypatch.setattr(
        'antidetect.gui.app.subprocess.run',
        lambda command, **options: SimpleNamespace(returncode=0 if is_system_dark else 1, stdout=''),
    )
    assert run_window(monkeypatch, manager).get('background_color') == (DARK_SIDE_COLOR if is_dark else None)


async def test_new_picture_shows_at_once():
    """QImg убирал прежнюю картинку и проявлял новую из пустоты: на каждом шаге задачи страница запуска темнела."""
    images: list[ui.image] = []

    def render():
        GuiServer._set_default_props()
        images.append(ui.image('/run-pictures/r1/001.jpg'))

    async with user_simulation(render) as user:
        await user.open('/')
    assert {'no-transition', 'no-spinner'} <= set(images[0].props)


@needs_windows
@pytest.mark.parametrize(('answer', 'is_dark'), [
    ((0, 4), True),
    ((1, 4), False),
    (FileNotFoundError(2, 'No such value'), False),
])
def test_dark_windows_opens_dark(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    answer: tuple[int, int] | FileNotFoundError,
    is_dark: bool,
):
    """Тему Windows знает её реестр, а без записи в нём Windows светлая."""
    monkeypatch.setattr('antidetect.gui.app.winreg.QueryValueEx', Mock(side_effect=[answer]))
    window_args = run_window(monkeypatch, ProfileManager(tmp_path))
    assert window_args.get('background_color') == (DARK_SIDE_COLOR if is_dark else None)


def test_app_window_works_as_browser_tab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Окно pywebview само по себе молча бросает файл от Download и не даёт выделить текст: код не скопировать частью."""
    settings: dict[str, bool] = {}
    window_args: dict[str, bool] = {}
    fake_app = MagicMock()
    fake_app.native.settings = settings
    fake_app.native.window_args = window_args
    monkeypatch.setattr('antidetect.gui.app.app', fake_app)
    for name in ('ui', 'LocalApi'):
        monkeypatch.setattr(f'antidetect.gui.app.{name}', MagicMock())
    server = GuiServer(ProfileManager(tmp_path))
    server.run(host='127.0.0.1', port=1, native=True, show=False, token=None)
    assert settings == {'ALLOW_DOWNLOADS': True}
    assert window_args['text_select'] is True


@pytest.mark.parametrize(('chosen', 'system_languages', 'titles'), [
    ('', '(\n    "de-DE",\n    "en-US"\n)\n', ['Über ABS', 'ABS ausblenden', 'ABS beenden', 'Bearbeiten']),
    ('', '(\n    ja,\n    en\n)\n', ['ABSについて', 'ABSを非表示', 'ABSを終了', '編集']),
    ('ru', '(\n    "de-DE"\n)\n', ['О приложении ABS', 'Скрыть ABS', 'Завершить ABS', 'Правка']),
    ('', '(\n    pl,\n    ru\n)\n', ['About ABS', 'Hide ABS', 'Quit ABS', 'Edit']),
    ('', '', ['About ABS', 'Hide ABS', 'Quit ABS', 'Edit']),
])
def test_mac_menu_speaks_language_of_window(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    chosen: str,
    system_languages: str,
    titles: list[str],
):
    """Меню на Маке на языке страницы: из настроек или первом языке системы. Второй язык страница не просит."""
    manager = ProfileManager(tmp_path)
    manager.store.settings.language = chosen
    manager.store.settings.theme = GuiTheme.LIGHT
    monkeypatch.setattr('sys.platform', 'darwin')
    monkeypatch.setattr('antidetect.gui.app.subprocess.run', Mock(return_value=SimpleNamespace(stdout=system_languages)))
    run_window(monkeypatch, manager)
    native = sys.modules['antidetect.gui.app'].app.native
    [call] = native.start_args.update.call_args_list
    place_path, title_by_action = call.kwargs['args']
    [(_, text_by_name)] = [call.args for call in native.start_args.__setitem__.call_args_list]
    assert [*title_by_action.values(), text_by_name['cocoa.menu.edit']] == titles
    assert place_path == str(tmp_path / 'window-place.json')


def test_mac_menu_gets_titles(monkeypatch: pytest.MonkeyPatch):
    """К «Выйти» pywebview приклеивает имя программы, и выходит «Quit Python»: пункты получают имя ABS, остальные не тронуты."""
    items = [
        Mock(**{'action.return_value': 'terminate:'}),
        Mock(**{'action.return_value': None}),
        Mock(**{'action.return_value': 'unhideAllApplications:'}),
    ]
    fake_app = MagicMock()
    fake_app.mainMenu().itemAtIndex_().submenu().itemArray.return_value = items
    helper = SimpleNamespace(callAfter=lambda call, *values: call(*values))
    for name, parts in (
        ('AppKit', {'NSApp': fake_app}),
        ('PyObjCTools', {'AppHelper': helper}),
        ('webview', {'windows': [MagicMock()]}),
    ):
        module = ModuleType(name)
        vars(module).update(parts)
        monkeypatch.setitem(sys.modules, name, module)
    set_menu_titles({'terminate:': 'ABS beenden'})
    assert [item.setTitle_.call_args_list for item in items] == [[(('ABS beenden',),)], [], []]


@pytest.mark.parametrize('last_failure', [None, ExitFailure.BAD_LOGIN, ExitFailure.NO_TRAFFIC])
async def test_dead_proxy_of_open_profile_is_asked_again(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    last_failure: ExitFailure | None,
):
    """Прокси открытого профиля спрашивают, пока он молчит: ожил или отказал в логине, и вопросы кончились."""
    manager = ProfileManager(tmp_path)
    entries = manager.store.add_proxies(
        [ProxyParser().parse(f'socks5://198.51.100.{index}:1080') for index in (1, 2)],
        tags=[],
    )
    profiles = [
        manager.store.save_profile(Profile(name=f'Shop {index}', proxy_id=entry.proxy_id))
        for index, entry in enumerate(entries)
    ]
    for entry in entries:
        manager.store.save_proxy_check(proxy_id=entry.proxy_id, check=ProxyCheck(is_ok=False, error='timeout'))
    monkeypatch.setattr(manager, 'is_running', lambda profile_id: profile_id == profiles[0].profile_id)
    checks = [
        ProxyCheck(is_ok=not failure, error=failure or '', failure=failure)
        for failure in (last_failure, ExitFailure.DOWN)
    ]
    asked_hosts: list[str] = []

    async def check_proxy(proxy: Proxy) -> ProxyCheck:
        asked_hosts.append(proxy.host)

        return checks.pop()

    monkeypatch.setattr(manager.locator, 'check_proxy', check_proxy)
    server = GuiServer(manager)
    server.dead_proxy_interval_s = 0.01
    worker = asyncio.create_task(server.dead_proxy_worker())
    while checks:
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.1)
    worker.cancel()
    assert asked_hosts == ['198.51.100.1'] * 2
    assert [manager.store.get_proxy(entry.proxy_id).check.is_ok for entry in entries] == [not last_failure, False]


@pytest.mark.parametrize(('screen', 'place'), [
    ((1280, 649), {'maximized': True}),
    ((1600, 829), {'maximized': True}),
    ((1366, 953), {'x': 43, 'y': 46}),
    ((1920, 1009), {'x': 320, 'y': 74}),
])
def test_app_window_on_windows(
    screen: tuple[int, int],
    place: dict[str, int],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Окно в Windows целиком на экране и со своим значком: край с Save уходил за экран ноутбука, а с .svg значок у Python."""
    fake_app, fake_ui, fake_windll = MagicMock(), MagicMock(), MagicMock()
    fake_app.native.window_args = {}
    fake_windll.user32.GetSystemMetrics = {16: screen[0], 17: screen[1]}.__getitem__
    monkeypatch.setattr('antidetect.gui.app.app', fake_app)
    monkeypatch.setattr('antidetect.gui.app.ui', fake_ui)
    monkeypatch.setattr('antidetect.gui.app.LocalApi', MagicMock())
    monkeypatch.setattr('ctypes.windll', fake_windll, raising=False)
    server = GuiServer(ProfileManager(tmp_path))
    server.manager.store.settings.theme = GuiTheme.LIGHT
    monkeypatch.setattr('sys.platform', 'win32')
    server.run(host='127.0.0.1', port=1, native=True, show=False, token=None)
    assert fake_app.native.window_args == {'text_select': True} | place
    favicon_path: Path = fake_ui.run.call_args.kwargs['favicon']
    assert favicon_path.suffix == '.ico'
    assert favicon_path.is_file()
