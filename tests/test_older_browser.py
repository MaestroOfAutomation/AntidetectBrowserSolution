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
from antidetect.gui.launch import ProfileStarter
from antidetect.gui.state import GuiState
from antidetect.launcher import Launcher
from antidetect.manager import ProfileManager
from antidetect.structures import BrowserKind, Profile, ProfileStatus, Settings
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


@pytest.mark.parametrize('is_agreed', [True, False])
async def test_window_asks(stand: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, is_agreed: bool):
    """Окно спрашивает и называет обе версии, согласие запускает профиль."""
    monkeypatch.setattr(GuiState, 'is_abs_available', lambda self: True)
    state = GuiState(stand.manager)
    starts: list[bool] = []
    manager_start: Callable = stand.manager.start

    async def start(allow_older_browser: bool, **options):
        starts.append(allow_older_browser)

        return await manager_start(allow_older_browser=allow_older_browser, **options)

    monkeypatch.setattr(stand.manager, 'start', start)
    starter = ProfileStarter(state)

    async with user_simulation(
        lambda: ui.button('Run', on_click=lambda: starter.start(stand.profile.profile_id)),
    ) as user:
        await user.open('/')
        user.find('Run').click()
        await user.should_see('Start Shop in an older browser?')
        await user.should_see('ABS 159.0.8154.113 now, version 160.0.8195.85 before.')
        user.find(kind=ui.button, content='Start' if is_agreed else 'Cancel').click()
        expected = [False, True] if is_agreed else [False]
        await wait_until(lambda: starts == expected, 'Ответ не сработал')
