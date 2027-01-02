"""Первый экран: форма профиля и другие дороги."""
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from nicegui.testing import UserInteraction, user_simulation

from antidetect.gui.constants import SAME_COMPUTER_TEXT
from antidetect.gui.launch import ProfileStarter
from antidetect.gui.profiles import FirstRun
from antidetect.gui.state import GuiState
from antidetect.manager import ProfileManager
from antidetect.proxy import ProxyParser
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


async def test_cards_say_what_sites_will_see(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Карточки первого экрана идут за прокси и браузером, а созданный профиль получает показанное устройство."""
    starter = ProfileStarter(state)
    monkeypatch.setattr(starter, 'start', AsyncMock())
    store = state.manager.store
    store.update_settings({'default_browser': BrowserKind.CHROMIUM})
    first_run = FirstRun(state=state, starter=starter, open_proxies=Mock(), open_import=Mock())
    async with user_simulation(first_run.render) as user:
        await user.open('/')
        assert first_run.place_card.card.value == 'This computer'
        assert any(line.text == SAME_COMPUTER_TEXT for line in first_run.device_card.card.lines)
        seed = first_run.profile.seed
        [entry] = store.add_proxies(proxies=[ProxyParser().parse('socks5://203.0.113.20:1080')], tags=[])
        first_run.form.proxy_id = entry.proxy_id
        first_run.form.browser = BrowserKind.ABS
        first_run.refresh()
        assert first_run.place_card.card.value == 'Not checked'
        assert not any(line.text == SAME_COMPUTER_TEXT for line in first_run.device_card.card.lines)
        with user:
            await first_run._create()
    [profile] = store.list_profiles()
    assert (profile.browser, profile.proxy_id, profile.seed) == (BrowserKind.ABS, entry.proxy_id, seed)
