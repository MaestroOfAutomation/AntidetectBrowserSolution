"""Первый экран: форма профиля и другие дороги."""
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from nicegui.testing import UserInteraction, user_simulation

from antidetect.gui.launch import ProfileStarter
from antidetect.gui.profiles import FirstRun
from antidetect.gui.state import GuiState
from antidetect.manager import ProfileManager
from antidetect.structures import BrowserKind
from tests.conftest import wait_until


@pytest.fixture
def state(tmp_path: Path) -> GuiState:
    """Окно без профилей."""
    return GuiState(ProfileManager(tmp_path))


async def test_ways_open_their_windows(state: GuiState):
    """Каждая карточка открывает своё окно и ничего больше."""
    ways = {'Bring your profiles': Mock(), 'Use with your AI agent': Mock(), 'Paste a list of proxies': Mock()}
    first_run = FirstRun(
        state=state,
        starter=ProfileStarter(state),
        open_proxies=ways['Paste a list of proxies'],
        open_import=ways['Bring your profiles'],
        open_agent_connection=ways['Use with your AI agent'],
    )
    async with user_simulation(first_run.render) as user:
        await user.open('/')
        for title, way in ways.items():
            label = next(iter(user.find(title).elements))
            UserInteraction(user=user, elements={label.parent_slot.parent}, target=None).click()
            way.assert_called_once()


async def test_way_without_window_is_hidden(state: GuiState):
    """Дорога без окна не обещает ничего: карточки нет."""
    first_run = FirstRun(state=state, starter=ProfileStarter(state), open_proxies=Mock(), open_import=Mock())
    async with user_simulation(first_run.render) as user:
        await user.open('/')
        await user.should_see('Paste a list of proxies')
        await user.should_not_see('Use with your AI agent')


async def test_picked_browser_is_remembered(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Браузер первого профиля человек выбрал сам: следующие профили получают его же."""
    starter = ProfileStarter(state)
    monkeypatch.setattr(starter, 'start', AsyncMock())
    store = state.manager.store
    store.update_settings({'default_browser': BrowserKind.ABS})
    monkeypatch.setattr(state, 'is_download_needed', lambda browser: False)
    first_run = FirstRun(state=state, starter=starter, open_proxies=Mock(), open_import=Mock())
    async with user_simulation(first_run.render) as user:
        await user.open('/')
        user.find('Chromium').click()
        user.find('Create and start').click()
        await wait_until(lambda: starter.start.called, 'Профиль не запущен')
    assert [profile.browser for profile in store.list_profiles()] == [BrowserKind.CHROMIUM]
    assert (store.settings.default_browser, store.settings.is_browser_chosen) == (BrowserKind.CHROMIUM, True)
