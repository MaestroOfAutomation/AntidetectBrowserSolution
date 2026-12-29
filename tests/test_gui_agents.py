"""Окно Connect an AI agent: найденные программы, кнопка каждой, свой адрес для приложения на другом компьютере."""
from pathlib import Path

import pytest
from nicegui import ui
from nicegui.testing import user_simulation

from antidetect.agents.connector import AgentConnector, ConnectError
from antidetect.agents.structures import AgentKind, AgentState
from antidetect.gui.agents_dialog import AgentsDialog
from antidetect.gui.constants import AGENT_AWAY_TEXT, AGENT_PHRASE
from antidetect.gui.state import GuiState
from antidetect.install import Installation
from antidetect.manager import ProfileManager
from tests.conftest import needs_posix


class Programs:
    """Программы компьютера: что нажали и какой будет ошибка."""

    def __init__(self):
        self.calls: list[tuple[str, AgentKind]] = []
        self.problem: str = ''
        self.states: list[AgentState] = [
            AgentState(AgentKind.CLAUDE, 'Claude Code', is_found=True, is_connected=False),
            AgentState(AgentKind.CURSOR, 'Cursor', is_found=False, is_connected=False),
        ]

    def change(self, action: str, kind: AgentKind):
        """Подключает программу или отключает."""
        self.calls.append((action, kind))
        if self.problem:
            raise ConnectError(self.problem)

        self.states = [
            state._replace(is_connected=action == 'connect') if state.kind is kind else state
            for state in self.states
        ]


@pytest.fixture
def programs(monkeypatch: pytest.MonkeyPatch) -> Programs:
    """Настоящих настроек Claude Code, Codex и Cursor окно в тесте не видит."""
    programs = Programs()
    monkeypatch.setattr(Installation, 'determine_command', lambda _: ['/opt/antidetect'])
    monkeypatch.setattr(AgentConnector, 'list_states', lambda _: programs.states)
    monkeypatch.setattr(AgentConnector, 'connect', lambda _, kind: programs.change('connect', kind))
    monkeypatch.setattr(AgentConnector, 'disconnect', lambda _, kind: programs.change('disconnect', kind))

    return programs


def add_page(tmp_path: Path, token: str | None = None, is_local: bool = True):
    """Страница с одной кнопкой, которая открывает окно."""
    state = GuiState(ProfileManager(tmp_path))
    state.is_local = is_local
    dialog = AgentsDialog(state=state, api_port=8188, api_token=token)
    ui.button('Open', on_click=dialog.show)


@needs_posix
async def test_button_connects_and_back(tmp_path: Path, programs: Programs):
    """Одно нажатие подключает программу, строка сразу говорит об этом и даёт отключить. Чего нет, то без кнопки."""
    async with user_simulation(lambda: add_page(tmp_path)) as user:
        await user.open('/')
        user.find('Open').click()
        for text in ('Found on this computer', 'Not on this computer', AGENT_PHRASE):
            await user.should_see(text)
        user.find(kind=ui.button, content='Connect').click()
        await user.should_see('Can use your profiles')
        await user.should_see('Claude Code is connected. Start it again, then ask it.')
        user.find(kind=ui.button, content='Disconnect').click()
        await user.should_see('Claude Code has no access any more')
        await user.should_see('Found on this computer')
    assert programs.calls == [('connect', AgentKind.CLAUDE), ('disconnect', AgentKind.CLAUDE)]


@needs_posix
async def test_problem_is_shown_in_place(tmp_path: Path, programs: Programs):
    """Битые настройки видно до нажатия, отказ программы приходит уведомлением, кнопка остаётся."""
    programs.states[0] = programs.states[0]._replace(problem='config.toml has a mistake')
    programs.problem = 'it did not work'
    async with user_simulation(lambda: add_page(tmp_path)) as user:
        await user.open('/')
        user.find('Open').click()
        await user.should_see('config.toml has a mistake')
        user.find(kind=ui.button, content='Connect').click()
        await user.should_see('it did not work')
        await user.should_see('Connect')


@needs_posix
async def test_far_app_gives_its_address(tmp_path: Path, programs: Programs):
    """Приложение на сервере не трогает настройки сервера: окно показывает команду с адресом и токеном."""
    async with user_simulation(lambda: add_page(tmp_path, token='s3cret', is_local=False)) as user:
        await user.open('/')
        user.find('Open').click()
        await user.should_see(AGENT_AWAY_TEXT)
        await user.should_not_see('Found on this computer')
        codes = [code.content for code in user.find(ui.code).elements]
    assert len(codes) == 2
    for code in codes:
        assert '/mcp' in code
        assert 'X-Token' in code
        assert 's3cret' in code
