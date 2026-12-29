import asyncio
from collections.abc import Callable
from functools import partial

from nicegui import ui

from antidetect.agents.connector import AgentConnector, ConnectError
from antidetect.agents.structures import AgentKind, AgentState
from antidetect.gui.constants import (
    AGENT_ACCESS_TEXT,
    AGENT_AWAY_TEXT,
    AGENT_OTHER_TEXT,
    AGENT_PHRASE,
    AGENTS_TEXT,
)
from antidetect.gui.language import say, say_finished
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Buttons, CodeBlock, PropertySheet, Toast


class AgentsDialog:
    """
    Programs with an AI agent on this computer, each with a button that gives it the profiles.
    """

    def __init__(self, state: GuiState, api_port: int, api_token: str | None):
        self.state: GuiState = state
        self.api_port: int = api_port
        self.api_token: str | None = api_token
        self.agents_box: ui.element | None = None
        self.busy_kind: AgentKind | None = None

    def _generate_connector(self) -> AgentConnector:
        """
        Generate the connector for the port and the token that the app has now.
        """
        return AgentConnector(
            store=self.state.manager.store,
            port=self.api_port,
            token=self.api_token,
        )

    def _add_agent(self, agent: AgentState):
        """
        Add the line of a program with its button.
        """
        note: str = say('Not on this computer')
        look: str = 'hint'
        if agent.is_connected:
            note = say('Can use your profiles')
            look = 'hint ok'
        elif agent.is_found and agent.problem:
            note = say_finished(agent.problem)
            look = 'hint bad'
        elif agent.is_found:
            note = say('Found on this computer')
        with ui.element('div').classes('finding agent'):
            with ui.element('div'):
                ui.label(agent.title).classes('finding-title')
                ui.label(note).classes(look)
            if not agent.is_found:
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

    def _show_agents(self):
        """
        Show the programs as their settings are now.
        """
        if self.agents_box.is_deleted:
            return

        self.agents_box.clear()
        with self.agents_box:
            for agent in self._generate_connector().list_states():
                self._add_agent(agent)

    async def _change(self, agent: AgentState):
        """
        Connect a program, or take the app out of a connected one.
        """
        connector: AgentConnector = self._generate_connector()
        change: Callable[[AgentKind], None] = connector.connect
        text: str = say('{agent} is connected. Start it again, then ask it.', agent=agent.title)
        if agent.is_connected:
            change = connector.disconnect
            text = say('{agent} has no access any more', agent=agent.title)
        self.busy_kind = agent.kind
        # Trap: '_show_agents' deletes the button of this click, and Toast fails without its page.
        with ui.context.client:
            self._show_agents()
            try:
                await asyncio.to_thread(change, agent.kind)
                Toast.show(text)

            except ConnectError as error:
                Toast.error(say_finished(str(error)))

            finally:
                self.busy_kind = None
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

    def show(self):
        """
        Show the programs and what to tell them.
        """
        with ui.dialog() as dialog, ui.card().props('flat').classes('dialog wide'):
            ui.label(say('Connect an AI agent')).classes('dialog-title')
            if self.state.is_local:
                ui.label(say(AGENTS_TEXT)).classes('dialog-text')
                self.agents_box = ui.element('div').classes('findings')
                self._show_agents()
                self._add_phrase()
                self._add_other()
            else:
                self._add_away()
                self._add_phrase()
            ui.label(say(AGENT_ACCESS_TEXT)).classes('hint')
            with ui.element('div').classes('dialog-buttons'):
                Buttons.primary(say('Close'), on_click=dialog.close)
        dialog.on('hide', dialog.delete)
        dialog.open()
