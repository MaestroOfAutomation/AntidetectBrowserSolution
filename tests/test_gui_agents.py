"""Окно Use with your AI agent: программы и кнопка каждой, свой адрес для чужого компьютера, просьбы агента к человеку."""
from pathlib import Path

import pytest
from nicegui import ui
from nicegui.testing import user_simulation

from antidetect.agents.connector import AgentConnector, ConnectError
from antidetect.agents.structures import AgentKind, AgentState
from antidetect.gui.agent_settings import AgentSettings
from antidetect.gui.agents_dialog import AgentsDialog
from antidetect.gui.constants import (
    AGENT_AWAY_TEXT,
    AGENT_PHRASE,
    AGENTS_FOUND_TEXT,
    NO_AGENT_FOUND_TEXT,
)
from antidetect.gui.handover_bar import HandoverBar
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import FolderOpener
from antidetect.install import Installation
from antidetect.manager import ProfileManager
from antidetect.structures import Profile
from tests.conftest import needs_posix


class Programs:
    """Программы компьютера: что нажали и какой будет ошибка."""

    def __init__(self):
        self.calls: list[tuple[str, AgentKind]] = []
        self.problem: str = ''
        self.states: list[AgentState] = [
            AgentState(AgentKind.CLAUDE, 'Claude Code', 'https://claude.example', is_found=True, is_connected=False),
            AgentState(AgentKind.CURSOR, 'Cursor', 'https://cursor.example', is_found=False, is_connected=False),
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
    monkeypatch.setattr(AgentConnector, 'list_shown_states', lambda _: programs.states)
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
        for text in ('Found on this computer', 'Not on this computer', 'Get it', AGENTS_FOUND_TEXT):
            await user.should_see(text)
        await user.should_not_see(AGENT_PHRASE)
        user.find(kind=ui.button, content='Connect').click()
        await user.should_see('Can use your profiles')
        await user.should_see(AGENT_PHRASE)
        await user.should_see('Claude Code is connected. Start it again, then ask it.')
        user.find(kind=ui.button, content='Disconnect').click()
        await user.should_see('Claude Code has no access any more')
        await user.should_see('Found on this computer')
    assert programs.calls == [('connect', AgentKind.CLAUDE), ('disconnect', AgentKind.CLAUDE)]


@needs_posix
async def test_problem_is_shown_in_place(tmp_path: Path, programs: Programs):
    """Отказ программы приходит уведомлением, кнопка остаётся."""
    programs.problem = 'it did not work'
    async with user_simulation(lambda: add_page(tmp_path)) as user:
        await user.open('/')
        user.find('Open').click()
        await user.should_see('Found on this computer')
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


@needs_posix
async def test_broken_file_can_be_opened(tmp_path: Path, programs: Programs, monkeypatch: pytest.MonkeyPatch):
    """Ошибка в настройках Cursor: строка говорит, где она, и открывает файл. Пути и слов разборщика в окне нет."""
    opened: list[Path] = []
    monkeypatch.setattr(FolderOpener, 'open_text', opened.append)
    path = tmp_path / 'mcp.json'
    programs.states = [AgentState(
        AgentKind.CURSOR,
        'Cursor',
        'https://cursor.example',
        is_found=True,
        is_connected=False,
        problem=f'{path} has a mistake in line 3, nothing was changed: Expecting value',
        broken_path=path,
        broken_line=3,
    )]
    async with user_simulation(lambda: add_page(tmp_path)) as user:
        await user.open('/')
        user.find('Open').click()
        await user.should_see('Its settings file has a mistake in line 3. Nothing was changed.')
        await user.should_not_see('Expecting value')
        await user.should_not_see(kind=ui.button, content='Connect')
        user.find(kind=ui.button, content='Show the file').click()
        await user.should_see('Show the file')
    assert opened == [path]


@needs_posix
async def test_nothing_is_installed(tmp_path: Path, programs: Programs):
    """Ни одной программы нет: окно говорит, что их ставят, и не просит нажать кнопку, которой нет."""
    programs.states = programs.states[1:]
    async with user_simulation(lambda: add_page(tmp_path)) as user:
        await user.open('/')
        user.find('Open').click()
        await user.should_see(NO_AGENT_FOUND_TEXT)
        await user.should_not_see(AGENTS_FOUND_TEXT)
        await user.should_not_see(kind=ui.button, content='Connect')
        links = [link.props['href'] for link in user.find(ui.link).elements]
    assert links == ['https://cursor.example']


@needs_posix
@pytest.mark.parametrize('title', ['Claude Code', 'An AI agent'])
async def test_agent_asks_person(tmp_path: Path, title: str):
    """Агент упёрся в капчу: над страницей видно его слова, «Готово» отдаёт профиль обратно."""
    state = GuiState(ProfileManager(tmp_path))
    profile = state.manager.store.save_profile(Profile(name='shop-1'))
    if title == 'Claude Code':
        state.ai.agents.note_work(profile_id=profile.profile_id, title=title)
    bar = HandoverBar(state)
    async with user_simulation(bar.render) as user:
        await user.open('/')
        await user.should_not_see('Done, go on')
        state.ai.handovers.ask(profile_id=profile.profile_id, profile_name='shop-1', text='Solve the captcha')
        with user:
            bar.show()
        await user.should_see(f'{title} asks you in shop-1: Solve the captcha')
        user.find('Show the window').click()
        await user.should_see('The browser of this profile is closed')
        user.find('Done, go on').click()
        await user.should_not_see('Solve the captcha')
    assert not state.ai.handovers.handover_by_profile


@needs_posix
async def test_person_opens_folders(tmp_path: Path):
    """Человек вписывает свои папки: найденные сохраняются, про ненайденную сказано, сеть включается отдельно."""
    state = GuiState(ProfileManager(tmp_path / 'data'))
    state.typed_saves.pause_s = 0.0
    (tmp_path / 'photos').mkdir()
    async with user_simulation(AgentSettings(state).render) as user:
        await user.open('/')
        user.find(ui.textarea).elements.pop().set_value(f'{tmp_path / "photos"}\n\n  {tmp_path / "gone"}')
        await user.should_see(f'There is no folder {tmp_path / "gone"}')
        user.find(ui.switch).click()
        await user.should_see('AI agents may open addresses of my network')
    assert state.manager.store.settings.agent_folders == [str(tmp_path / 'photos')]
    assert state.manager.store.settings.agents_open_network
