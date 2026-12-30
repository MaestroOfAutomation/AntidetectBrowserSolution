import asyncio
from functools import partial

from nicegui import ui

from antidetect.agents.connector import AgentConnector
from antidetect.doctor import Doctor
from antidetect.gui.constants import (
    COMMUNITY_URL,
    REPORT_HIDDEN_TEXT,
    REPORT_NEXT_TEXT,
    REPORT_TITLE,
    REPORT_WAIT_TEXT,
)
from antidetect.gui.language import say
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Buttons
from antidetect.problem_report import ProblemReport
from antidetect.store import Store


class ProblemReportDialog:
    """
    Text about this computer that a person reads, copies and sends with a complaint.
    """

    def __init__(self, state: GuiState, api_port: int, api_token: str | None):
        self.store: Store = state.manager.store
        self.api_port: int = api_port
        self.api_token: str | None = api_token

    def _generate_report(self) -> ProblemReport:
        """
        Generate the report with the settings, the port and the token that the app has now.
        """
        connector: AgentConnector = AgentConnector(
            store=self.store,
            port=self.api_port,
            token=self.api_token,
        )
        doctor: Doctor = Doctor(
            proxy=None,
            fingerprint_platform=None,
            connector=connector,
            settings=self.store.settings,
        )

        return ProblemReport(store=self.store, doctor=doctor)

    @staticmethod
    def _show_progress(dialog: ui.dialog):
        """
        Show that the checks run.
        """
        with ui.element('div').classes('dialog-line'):
            ui.spinner(size='18px')
            ui.label(say('Checking this computer…')).classes('dialog-title').props('role=status')
        ui.label(say(REPORT_WAIT_TEXT))
        with ui.element('div').classes('dialog-buttons'):
            Buttons.quiet(say('Cancel'), on_click=dialog.close)

    @staticmethod
    def _show_report(dialog: ui.dialog, text: str):
        """
        Show the whole text with the button that copies it.
        """
        ui.label(say(REPORT_TITLE)).classes('dialog-title')
        ui.label(say(REPORT_HIDDEN_TEXT))
        ui.label(text).classes('shared-text mono').props('tabindex=0')
        with ui.element('div').classes('sheet-line'):
            ui.label(say(REPORT_NEXT_TEXT)).classes('hint')
            ui.link(say('Telegram group'), COMMUNITY_URL, new_tab=True)
        with ui.element('div').classes('dialog-buttons'):
            Buttons.quiet(say('Close'), on_click=dialog.close)
            copy_button: ui.button = Buttons.primary(say('Copy'), on_click=None)
            copy_button.props['data-copy'] = text
            copy_button.props['data-copy-note'] = say('Copied the report')

    @staticmethod
    def _finish(dialog: ui.dialog, task: asyncio.Task[str]):
        """
        Close the browser of a check that still runs and delete the window.
        """
        task.cancel()
        dialog.delete()

    async def show(self):
        """
        Check this computer in a new window and show what came out.
        """
        with ui.dialog() as dialog:
            card: ui.card = ui.card().props('flat').classes('dialog report')
        with card:
            self._show_progress(dialog)
        task: asyncio.Task[str] = asyncio.create_task(
            self._generate_report().write(),
        )
        dialog.on('hide', partial(self._finish, dialog, task))
        dialog.open()
        await asyncio.wait([task])
        if task.cancelled() or dialog.is_deleted:
            return

        card.clear()
        with card:
            self._show_report(dialog=dialog, text=task.result())
