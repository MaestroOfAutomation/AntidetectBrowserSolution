from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from nicegui import ui
from nicegui.testing import user_simulation

from antidetect import Antidetect, AsyncAntidetect
from antidetect.ai.service import AiService
from antidetect.browser import ChromeSetup, OlderBrowserError
from antidetect.gui.api import LocalApi
from antidetect.gui.constants import NO_REPAIR_TEXT
from antidetect.gui.launch import ProfileStarter
from antidetect.gui.state import GuiState
from antidetect.launcher import Launcher
from antidetect.manager import ProfileManager
from antidetect.structures import (
    BrowserKind,
    HistoryEvent,
    HistoryEventKind,
    Profile,
    ProfileStatus,
    Settings,
    utc_now,
)
from antidetect.warm_up.service import WarmUpService
from tests.conftest import wait_until


class WentOnError(OSError):
    """Запуск прошёл проверку версии."""


@pytest.fixture
def stand(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """ABS 159 и профиль, который открывали в версии 160."""
    monkeypatch.setattr(ChromeSetup, 'check_browser', lambda self, browser: None)
    monkeypatch.setattr(ChromeSetup, 'find_browser_version', lambda self, browser: '159.0.8154.113')
    monkeypatch.setattr(Launcher, 'open_route', AsyncMock(side_effect=WentOnError('went on')))
    manager = ProfileManager(tmp_path)
    profile = manager.store.save_profile(Profile(name='Shop', browser=BrowserKind.ABS))
    browser_path = manager.store.determine_browser_path(profile)
    browser_path.mkdir(parents=True)
    (browser_path / 'Last Version').write_text('160.0.8195.85', encoding='utf-8')

    return SimpleNamespace(manager=manager, profile=profile, path=browser_path)


@pytest.mark.parametrize(('data_version', 'version', 'is_refused'), [
    ('160.0.8195.85', '159.0.8154.113', True),
    ('100.0.1.1', '99.0.1.1', True),
    ('159.0.8154.999', '159.0.8154.113', False),
    ('158.0.8127.108', '159.0.8154.113', False),
    ('160.0.8195.85', None, False),
    ('', '159.0.8154.113', False),
    ('\x00\x00', '159.0.8154.113', False),
    (None, '159.0.8154.113', False),
])
def test_check_data_version(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    data_version: str | None,
    version: str | None,
    is_refused: bool,
):
    """Отказ только тогда, когда обе версии известны и главный номер у данных больше."""
    monkeypatch.setattr(ChromeSetup, 'find_browser_version', lambda self, browser: version)
    if data_version is not None:
        (tmp_path / 'Last Version').write_text(data_version, encoding='utf-8')

    def check():
        ChromeSetup(Settings()).check_data_version(
            profile=Profile(name='Shop', browser=BrowserKind.ABS),
            user_data_dir=tmp_path,
        )

    if not is_refused:
        check()
        return

    with pytest.raises(OlderBrowserError, match=f'Shop was open in version {data_version} .* ABS {version}'):
        check()


@pytest.mark.parametrize('is_allowed', [True, False])
async def test_manager_start(stand: SimpleNamespace, is_allowed: bool):
    """Менеджер отказывает до браузера, с разрешением запуск идёт дальше."""
    with pytest.raises(WentOnError if is_allowed else OlderBrowserError):
        await stand.manager.start(stand.profile.profile_id, allow_older_browser=is_allowed)

    assert stand.manager.determine_status(stand.profile.profile_id) is ProfileStatus.FAILED
    assert (stand.path / 'Last Version').read_text(encoding='utf-8') == '160.0.8195.85'


@pytest.mark.parametrize('is_allowed', [True, False])
async def test_async_library(stand: SimpleNamespace, tmp_path: Path, is_allowed: bool):
    """Библиотека отказывает так же."""
    browser = AsyncAntidetect('Shop', data_path=tmp_path, allow_older_browser=is_allowed)

    with pytest.raises(WentOnError if is_allowed else OlderBrowserError):
        await browser.__aenter__()


@pytest.mark.parametrize('is_allowed', [True, False])
def test_sync_library(stand: SimpleNamespace, tmp_path: Path, is_allowed: bool):
    """Синхронная библиотека отказывает так же."""
    browser = Antidetect('Shop', data_path=tmp_path, allow_older_browser=is_allowed)

    with pytest.raises(WentOnError if is_allowed else OlderBrowserError):
        browser.__enter__()


def test_api_start(stand: SimpleNamespace):
    """У отказа API свой код, параметр запуска его снимает."""
    app = FastAPI()
    LocalApi(
        manager=stand.manager,
        ai=AiService(stand.manager),
        warm_up=WarmUpService(stand.manager),
    ).register(app=app, token=None)
    client = TestClient(app, base_url='http://127.0.0.1:8188')

    refused = client.post('/api/profiles/Shop/start')
    allowed = client.post('/api/profiles/Shop/start', params={'allow_older_browser': 'true'})

    assert (refused.status_code, refused.json()['code']) == (409, 'older_browser')
    assert allowed.json() == {'code': 'disk_error', 'detail': 'went on'}


@pytest.fixture
def window(stand: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Окно, которое запоминает, в каком браузере и с каким согласием стартует профиль."""
    monkeypatch.setattr(GuiState, 'is_abs_available', lambda self: True)
    monkeypatch.setattr(GuiState, 'can_download', lambda self, browser: browser is not BrowserKind.CHROME)
    state = GuiState(stand.manager)
    starts: list[tuple[BrowserKind, bool]] = []
    manager_start: Callable = stand.manager.start

    async def start(profile_id: str, allow_older_browser: bool, **options):
        starts.append((stand.manager.store.get_profile(profile_id).browser, allow_older_browser))

        return await manager_start(profile_id=profile_id, allow_older_browser=allow_older_browser, **options)

    monkeypatch.setattr(stand.manager, 'start', start)
    starter = ProfileStarter(state)

    def render():
        ui.button('Run', on_click=lambda: starter.start(stand.profile.profile_id))

    return SimpleNamespace(state=state, starts=starts, render=render, starter=starter)


def set_versions(monkeypatch: pytest.MonkeyPatch, version_by_browser: dict[BrowserKind, str]):
    """Браузеры этого компьютера, остальных на нём нет."""
    monkeypatch.setattr(ChromeSetup, 'find_browser_version', lambda self, browser: version_by_browser.get(browser))
    monkeypatch.setattr(
        ChromeSetup,
        'check_browser',
        lambda self, browser: None if browser in version_by_browser else 'It is not here',
    )


@pytest.mark.parametrize('button', ['Start anyway', 'Cancel'])
async def test_window_without_repair(stand: SimpleNamespace, window: SimpleNamespace, button: str):
    """Новее ничего нет: яркая кнопка отменяет, тихая запускает, строка профиля остаётся без ошибки."""
    async with user_simulation(window.render) as user:
        await user.open('/')
        user.find('Run').click()
        await user.should_see('Start Shop in an older browser?')
        await user.should_see('ABS 159 now, 160 before.')
        await user.should_see(NO_REPAIR_TEXT)
        assert window.state.find_problem(stand.profile.profile_id) == ''
        [cancel_button] = user.find(kind=ui.button, content='Cancel').elements
        assert 'btn-primary' in cancel_button.classes
        user.find(kind=ui.button, content=button).click()
        expected = [(BrowserKind.ABS, False), (BrowserKind.ABS, True)]
        if button == 'Cancel':
            expected = expected[:1]
        await wait_until(lambda: window.starts == expected, 'Ответ не сработал')


async def test_window_opens_in_newer_browser(
    stand: SimpleNamespace,
    window: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
):
    """Яркая кнопка отдаёт профиль браузеру, который не старше данных, и запускает его там."""
    set_versions(monkeypatch, {BrowserKind.ABS: '160.0.8195.90-1', BrowserKind.CHROMIUM: '159.0.8154.113'})
    profile_id = stand.profile.profile_id
    stand.manager.store.update_profile(profile_id=profile_id, changes={'browser': BrowserKind.CHROMIUM})

    async with user_simulation(window.render) as user:
        await user.open('/')
        user.find('Run').click()
        await user.should_see('Chromium 159 now, 160 before.')
        await user.should_see('ABS 160 keeps them.')
        user.find(kind=ui.button, content='Open in ABS').click()
        await wait_until(
            lambda: window.starts == [(BrowserKind.CHROMIUM, False), (BrowserKind.ABS, False)],
            'Профиль не открылся в ABS',
        )
    assert stand.manager.store.get_profile(profile_id).browser is BrowserKind.ABS


async def test_window_updates_abs(stand: SimpleNamespace, window: SimpleNamespace, monkeypatch: pytest.MonkeyPatch):
    """Для профиля ABS яркая кнопка обновляет ABS, а не меняет ему браузер."""
    set_versions(monkeypatch, {BrowserKind.ABS: '159.0.8154.113-5', BrowserKind.CHROME: '160.0.8195.90'})
    window.state.abs_update_version = '160.0.8195.90-1'

    async def install_latest_abs(state: GuiState):
        set_versions(monkeypatch, {BrowserKind.ABS: '160.0.8195.90-1'})

    monkeypatch.setattr(GuiState, 'install_latest_abs', install_latest_abs)

    async with user_simulation(window.render) as user:
        await user.open('/')
        user.find('Run').click()
        await user.should_see('ABS 160 is out and keeps them.')
        user.find(kind=ui.button, content='Update ABS and open').click()
        await wait_until(lambda: window.starts == [(BrowserKind.ABS, False)] * 2, 'ABS не обновился')


@pytest.mark.parametrize(('browser', 'here', 'last', 'repair'), [
    ('chromium', {'abs': '160.1', 'chrome': '160.1'}, None, ('switch', 'abs')),
    ('chromium', {'abs': '160.1', 'chrome': '160.1'}, ('chrome', '160.1'), ('switch', 'chrome')),
    ('chromium', {'abs': '159.1', 'chrome': '160.1'}, ('abs', '159.1'), ('switch', 'chrome')),
    ('chrome', {'abs': '159.1', 'chrome': '159.1'}, None, ('get_chrome', 'chrome')),
    ('chrome', {'chrome': '159.1', 'chromium': '159.1'}, None, ('download', 'abs')),
    # Другой браузер показал бы сайтам другое устройство.
    ('abs', {'abs': '159.1', 'chrome': '160.1'}, None, None),
    ('abs', {'abs': '159.1', 'chrome': '160.1'}, ('chrome', '160.1'), ('switch', 'chrome')),
])
def test_find_repair(
    stand: SimpleNamespace,
    window: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    browser: str,
    here: dict[str, str],
    last: tuple[str, str] | None,
    repair: tuple[str, str] | None,
):
    """Сначала браузер, в котором профиль был, потом ABS, потом остальные, старые не предлагаются."""
    set_versions(monkeypatch, {BrowserKind(kind): version for kind, version in here.items()})
    window.state.abs_release = SimpleNamespace(version='160.0.8195.90-1')
    if last:
        event = HistoryEvent(event=HistoryEventKind.STARTED, at=utc_now(), browser=last[0], browser_version=last[1])
        monkeypatch.setattr(stand.manager.history, 'list_events', lambda profile_id: [event])

    found = window.starter.browser_repairs.find(
        profile=stand.profile.model_copy(update={'browser': BrowserKind(browser)}),
        data_version='160.0.8195.85',
    )

    assert (found and (found.kind, found.browser)) == repair
