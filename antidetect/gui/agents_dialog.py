import asyncio
import tempfile
from collections.abc import Callable
from functools import partial
from pathlib import Path

from nicegui import ui

from antidetect.agents.connector import AgentConnector, ConnectError
from antidetect.agents.links import InstallLinks
from antidetect.agents.structures import (
    AgentKind,
    AgentState,
    InstallKind,
)
from antidetect.gui.constants import (
    AGENT_ACCESS_TEXT,
    AGENT_AWAY_TEXT,
    AGENT_OTHER_TEXT,
    AGENT_PHRASE,
    AGENTS_FOUND_TEXT,
    AGENTS_TEXT,
    NO_AGENT_FOUND_TEXT,
)
from antidetect.gui.language import say, say_finished
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import (
    Buttons,
    CodeBlock,
    FolderOpener,
    PropertySheet,
    Toast,
)


class AgentsDialog:
    """
    Programs with an AI agent on this computer, each with a button that gives it the profiles.
    """

    def __init__(self, state: GuiState, api_port: int, api_token: str | None):
        self.state: GuiState = state
        self.api_port: int = api_port
        self.api_token: str | None = api_token
        self.refresh_interval_s: float = 2.0
        self.shown_agents: list[AgentState] = []
        self.agents_box: ui.element | None = None
        self.hint_label: ui.label | None = None
        self.phrase_box: ui.element | None = None
        self.busy_kind: AgentKind | InstallKind | None = None
        self.notice: ui.notification | None = None

    def _generate_connector(self) -> AgentConnector:
        """
        Generate the connector for the port and the token that the app has now.
        """
        return AgentConnector(
            store=self.state.manager.store,
            port=self.api_port,
            token=self.api_token,
        )

    def _add_action(self, agent: AgentState):
        """
        Add the button of a program for what comes next with it.
        """
        if not agent.is_found:
            ui.link(say('Get it'), agent.download_url, new_tab=True).classes('get-link')
            return

        if agent.broken_path:
            Buttons.link(
                say('Show the file'),
                on_click=partial(FolderOpener.open_text, agent.broken_path),
            )
            return

        title: str = say('Disconnect') if agent.is_connected else say('Connect')
        add_button = Buttons.link if agent.is_connected else Buttons.default
        button: ui.button = add_button(
            title,
            on_click=partial(self._change, agent),
        )
        button.set_enabled(not self.busy_kind)
        if agent.kind is self.busy_kind:
            button.props('loading')

    def _show_notice(self, text: str):
        """
        Show what has changed in place of the notice before.
        """
        if self.notice and not self.notice.is_deleted:
            self.notice.dismiss()
        self.notice = ui.notification(
            text,
            position='bottom-left',
            timeout=5.0,
        )

    def _add_agent(self, agent: AgentState):
        """
        Add the line of a program.
        """
        note: str = say('Not on this computer')
        tone: str = ''
        if agent.is_connected:
            note = say('Can use your profiles')
            tone = 'ok'
        elif agent.is_found and agent.broken_path:
            note = say('Its settings file has a mistake. Nothing was changed.')
            if agent.broken_line:
                note = say(
                    'Its settings file has a mistake in line {line}. Nothing was changed.',
                    line=agent.broken_line,
                )
            tone = 'bad'
        elif agent.is_found and agent.problem:
            note = say_finished(agent.problem)
            tone = 'bad'
        elif agent.is_found:
            note = say('Found on this computer')
        with ui.element('div').classes('finding agent'):
            with ui.element('div'):
                ui.label(agent.title).classes('finding-title')
                ui.label(note).classes(f'hint {tone}')
            self._add_action(agent)

    def _show_agents(self):
        """
        Show the programs, those of this computer first, and what to do next.
        """
        if self.agents_box.is_deleted:
            return

        is_any_found: bool = any(agent.is_found for agent in self.shown_agents)
        self.hint_label.set_text(
            say(AGENTS_FOUND_TEXT if is_any_found else NO_AGENT_FOUND_TEXT),
        )
        self.phrase_box.set_visibility(
            any(agent.is_connected for agent in self.shown_agents),
        )
        self.agents_box.clear()
        with self.agents_box:
            for agent in self.shown_agents:
                self._add_agent(agent)

    async def _refresh(self):
        """
        Read the settings of the programs again and show what has changed.
        """
        connector: AgentConnector = self._generate_connector()
        # '~/.claude.json' keeps the history of every project, some megabytes.
        agents: list[AgentState] = await asyncio.to_thread(
            connector.list_shown_states,
        )
        if agents == self.shown_agents or self.busy_kind:
            return

        self.shown_agents = agents
        self._show_agents()

    def _install(self, agent: AgentState):
        """
        Open a program with its question whether to add the app.
        """
        connector: AgentConnector = self._generate_connector()
        links: InstallLinks = connector.generate_links(agent.kind)
        item: str = links.generate_vscode_link()
        if agent.kind is InstallKind.CLAUDE_DESKTOP:
            folder: str = tempfile.mkdtemp(prefix='antidetect-')
            bundle_path: Path = Path(folder) / 'antidetect.mcpb'
            bundle_path.write_bytes(links.generate_bundle())
            item = str(bundle_path)
        FolderOpener.open_item(item)

    async def _change(self, agent: AgentState):
        """
        Connect a program, or take the app out of a connected one.
        """
        connector: AgentConnector = self._generate_connector()
        change: Callable[[], None] = partial(connector.connect, agent.kind)
        text: str = say('{agent} is connected. Start it again, then ask it.', agent=agent.title)
        if agent.is_connected:
            change = partial(connector.disconnect, agent.kind)
            text = say('{agent} has no access any more', agent=agent.title)
        elif isinstance(agent.kind, InstallKind):
            change = partial(self._install, agent)
            text = say('Now press Install in {program}', program=agent.title)
        self.busy_kind = agent.kind
        # Trap: '_show_agents' deletes the button of this click, and Toast fails without its page.
        with ui.context.client:
            self._show_agents()
            try:
                await asyncio.to_thread(change)
                self._show_notice(text)

            except ConnectError as error:
                Toast.error(say_finished(str(error)))

            except OSError as error:
                Toast.error(
                    say('{program} did not open: {error}', program=agent.title, error=error),
                )

            finally:
                self.busy_kind = None
                self.shown_agents = await asyncio.to_thread(
                    connector.list_shown_states,
                )
                self._show_agents()

    @staticmethod
    def _add_phrase():
        """
        Add an example of what to tell an agent, with a button that copies it.
        """
        phrase: str = say(AGENT_PHRASE)
        ui.label(say('Then tell it, for example:')).classes('section-title')
        with ui.element('div').classes('copy-line w-full'):
            ui.label(phrase).classes('grow agent-phrase')
            copy_button: ui.button = Buttons.icon(
                icon='content_copy',
                label=say('Copy the example'),
            )
            copy_button.props['data-copy'] = phrase
            copy_button.props['data-copy-note'] = say('Copied the example')

    def _add_other(self):
        """
        Add the settings for a program that the app does not know.
        """
        toggle_line: ui.element = ui.element('div').classes('sheet-line')
        with ui.element('div').classes('sheet') as sheet:
            ui.label(say(AGENT_OTHER_TEXT)).classes('hint')
            try:
                CodeBlock.add(
                    self._generate_connector().generate_example(),
                    language='json',
                )

            except ConnectError as error:
                ui.label(say_finished(str(error))).classes('hint bad')
        with toggle_line:
            PropertySheet.add_toggle(title=say('Another program'), sheet=sheet)

    def _add_away(self):
        """
        Add the settings for an agent on another computer than the app.
        """
        address: str = str(ui.context.client.request.base_url).rstrip('/')
        connector: AgentConnector = self._generate_connector()
        ui.label(say(AGENT_AWAY_TEXT)).classes('dialog-text')
        CodeBlock.add(connector.generate_away_command(address), language='bash')
        ui.label(say(AGENT_OTHER_TEXT)).classes('hint')
        CodeBlock.add(connector.generate_example(address), language='json')

    async def show(self):
        """
        Show the programs and what to tell them.
        """
        with ui.dialog() as dialog, ui.card().props('flat').classes('dialog wide'):
            ui.label(say('Use with Claude Code, Codex or Cursor')).classes('dialog-title')
            ui.label(say(AGENTS_TEXT)).classes('dialog-text')
            if self.state.is_local:
                self.hint_label = ui.label().classes('dialog-text')
                self.agents_box = ui.element('div').classes('findings')
                with ui.element('div').classes('w-full') as self.phrase_box:
                    self._add_phrase()
                self._add_other()
                self.shown_agents = []
                await self._refresh()
                ui.timer(self.refresh_interval_s, self._refresh)
            else:
                self._add_away()
                self._add_phrase()
            ui.label(say(AGENT_ACCESS_TEXT)).classes('hint')
            with ui.element('div').classes('dialog-buttons'):
                Buttons.primary(say('Close'), on_click=dialog.close)
        dialog.on('hide', dialog.delete)
        dialog.open()
