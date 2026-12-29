"""Первый экран: форма профиля и другие дороги."""
from pathlib import Path
from unittest.mock import Mock

import pytest
from nicegui.testing import UserInteraction, user_simulation

from antidetect.gui.launch import ProfileStarter
from antidetect.gui.profiles import FirstRun
from antidetect.gui.state import GuiState
from antidetect.manager import ProfileManager


@pytest.fixture
def state(tmp_path: Path) -> GuiState:
    """Окно без профилей."""
    return GuiState(ProfileManager(tmp_path))


async def test_ways_open_their_windows(state: GuiState):
    """Каждая карточка открывает своё окно и ничего больше."""
    ways = {'Bring your profiles': Mock(), 'Connect your AI agent': Mock(), 'Paste a list of proxies': Mock()}
    first_run = FirstRun(
        state=state,
        starter=ProfileStarter(state),
        open_proxies=ways['Paste a list of proxies'],
        open_profile_import=ways['Bring your profiles'],
        open_agent_connection=ways['Connect your AI agent'],
    )
    async with user_simulation(first_run.render) as user:
        await user.open('/')
        for title, way in ways.items():
            label = next(iter(user.find(title).elements))
            UserInteraction(user=user, elements={label.parent_slot.parent}, target=None).click()
            way.assert_called_once()


async def test_way_without_window_is_hidden(state: GuiState):
    """Дорога без окна не обещает ничего: карточки нет."""
    first_run = FirstRun(state=state, starter=ProfileStarter(state), open_proxies=Mock())
    async with user_simulation(first_run.render) as user:
        await user.open('/')
        await user.should_see('Paste a list of proxies')
        await user.should_not_see('Bring your profiles')
        await user.should_not_see('Connect your AI agent')
