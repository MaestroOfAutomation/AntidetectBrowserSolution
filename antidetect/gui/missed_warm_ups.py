from nicegui import ui

from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Buttons, Toast
from antidetect.store import Store
from antidetect.warm_up.planner import WarmUpPlanner
from antidetect.warm_up.structures import WarmUpSchedule


class MissedWarmUps:
    """
    Line above the profiles about planned warm-ups that did not happen.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state
        self.store: Store = state.manager.store
        self.planner: WarmUpPlanner = state.warm_up_planner
        self.bar: ui.element | None = None
        self.label: ui.label | None = None

    def refresh(self):
        """
        Show the warm-ups that did not happen, if there are any.
        """
        missed: list[WarmUpSchedule] = self.planner.list_missed()
        names: list[str] = [
            self.store.profile_by_id[profile_id].name
            for schedule in missed
            for profile_id in schedule.missed_ids
            if profile_id in self.store.profile_by_id
        ]
        self.bar.set_visibility(bool(names))
        if names:
            self.label.set_text(say(
                'Planned warm-up did not start {moment}: {names}. {problem}.',
                moment=Formatter.at(missed[0].missed_at),
                names=Formatter.names(names),
                problem=say_finished(Formatter.hide_command(missed[0].problem)),
            ))

    def _start(self):
        """
        Warm up the profiles now.
        """
        problems: list[str] = self.planner.start_missed()
        if problems:
            Toast.error(say_finished(problems[0]))
        self.state.mark_changed()
        self.refresh()

    def _leave(self):
        """
        Leave the warm-ups that did not happen.
        """
        self.planner.forget_missed()
        self.refresh()

    def render(self):
        """
        Add the line to the current container.
        """
        with ui.element('div').classes('page-notice') as self.bar:
            self.label = ui.label()
            Buttons.link(say('Start now'), on_click=self._start)
            Buttons.link(say('Skip'), on_click=self._leave)
        self.refresh()
        ui.timer(2.0, self.refresh)
