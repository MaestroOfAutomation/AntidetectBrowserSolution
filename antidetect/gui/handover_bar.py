import json
from functools import partial

from nicegui import ui
from patchright.async_api import (
    Error as PlaywrightError,
    Page,
)

from antidetect.agents.agent_book import AgentBook
from antidetect.agents.structures import AgentWork
from antidetect.ai.handover import Handover, HandoverBook
from antidetect.gui.language import say
from antidetect.gui.state import GuiState
from antidetect.gui.structures import RunNotice
from antidetect.gui.widgets import Buttons, Toast
from antidetect.launcher import BrowserSession


class HandoverBar:
    """
    Lines above every page about what an AI agent asks the person to do in the browser of a profile.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state
        self.agents: AgentBook = state.ai.agents
        self.handovers: HandoverBook = state.ai.handovers
        self.shown_handovers: dict[str, Handover] = {}
        self.box: ui.element | None = None

    async def _show_window(self, profile_id: str):
        """
        Bring the page of a profile to the front.
        """
        session: BrowserSession | None = (
            self.state.manager.get_session(profile_id)
        )
        pages: list[Page] = session.context.pages if session else []
        if not pages:
            Toast.error(say('The browser of this profile is closed'))
            return

        try:
            await pages[-1].bring_to_front()

        except PlaywrightError:
            Toast.error(say('The browser of this profile is closed'))

    def _give_back(self, profile_id: str):
        """
        Let the agent go on.
        """
        self.handovers.give_back(profile_id)
        self.show()

    def _notify(self, handover: Handover):
        """
        Show a notice of the system unless the person looks at the page.
        """
        notice: RunNotice = RunNotice(
            title=say('{profile} needs you', profile=handover.profile_name),
            text=handover.text,
            tag=f'handover-{handover.profile_name}',
            run_id='',
            page='profiles',
        )
        ui.run_javascript(f'showNotice({json.dumps(notice._asdict())})')

    def _add_line(self, profile_id: str, handover: Handover):
        """
        Add the line of a profile with its buttons.
        """
        with ui.element('div').classes('page-notice urgent').props('role=alert'):
            work: AgentWork | None = self.agents.work_by_profile.get(profile_id)
            title: str = say(
                '{agent} asks you in {profile}: {text}',
                agent=work.title if work else say('An AI agent'),
                profile=handover.profile_name,
                text=handover.text,
            )
            ui.label(title).classes('notice-text grow')
            Buttons.link(
                say('Show the window'),
                on_click=partial(self._show_window, profile_id),
            )
            Buttons.default(
                say('Done, go on'),
                on_click=partial(self._give_back, profile_id),
            )

    def show(self):
        """
        Show the requests as they are now.
        """
        # The person who drives a page needs no line about it, programs wait for them too.
        handovers: dict[str, Handover] = {
            profile_id: handover
            for profile_id, handover in self.handovers.handover_by_profile.items()
            if handover.text
        }
        if handovers == self.shown_handovers:
            return

        new_handovers: list[Handover] = [
            handover
            for profile_id, handover in handovers.items()
            if self.shown_handovers.get(profile_id) is not handover
        ]
        self.shown_handovers = handovers
        self.box.clear()
        with self.box:
            for profile_id, handover in handovers.items():
                self._add_line(profile_id=profile_id, handover=handover)
        for handover in new_handovers:
            self._notify(handover)

    def render(self):
        """
        Add the lines to the current container.
        """
        self.shown_handovers = {}
        self.box = ui.element('div').classes('page-notices')
        self.show()
