from collections.abc import Callable

from nicegui import ui

from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say
from antidetect.gui.state import GuiState
from antidetect.gui.warm_up_words import WarmUpWords
from antidetect.gui.widgets import Buttons
from antidetect.warm_up.service import WarmUpService
from antidetect.warm_up.structures import WarmUpRun, WarmUpStatus


class WarmUpBar:
    """
    Line above the profiles about a queue of warm-ups.
    """

    def __init__(self, state: GuiState, show_problems: Callable[[], None]):
        self.service: WarmUpService = state.warm_up
        self.words: WarmUpWords = WarmUpWords(state)
        self.formatter: Formatter = Formatter()
        self.show_problems: Callable[[], None] = show_problems
        self.box: ui.element | None = None
        self.label: ui.label | None = None
        self.stop_button: ui.button | None = None
        self.problems_button: ui.button | None = None
        self.close_button: ui.button | None = None

    def _generate_text(self, busy_count: int) -> str:
        """
        Generate the state of the queue: 'Warming up: 12 of 40 done, about 1 h 35 min left'.
        """
        runs: list[WarmUpRun] = self.service.queue
        if not busy_count:
            return self.words.describe_queue(runs)

        left: str = self.formatter.about(self.service.calculate_left_s())

        return say(
            'Warming up: {count} of {run_count} done, {left} left',
            count=len(runs) - busy_count,
            run_count=len(runs),
            left=left,
        )

    def refresh(self):
        """
        Show the queue while it has several profiles, and its end until it is closed.
        """
        runs: list[WarmUpRun] = self.service.queue
        busy_count: int = len(self.service.list_busy_runs())
        is_ended_by_person: bool = not busy_count and all(
            run.status is WarmUpStatus.STOPPED
            for run in runs
        )
        is_shown: bool = len(runs) > 1 and not is_ended_by_person
        self.box.set_visibility(is_shown)
        if not is_shown:
            return

        self.label.set_text(self._generate_text(busy_count))
        self.stop_button.set_visibility(bool(busy_count))
        self.close_button.set_visibility(not busy_count)
        self.problems_button.set_visibility(not busy_count and any(
            run.status is WarmUpStatus.FAILED
            for run in runs
        ))

    def _close(self):
        """
        Forget a queue that has ended.
        """
        if not self.service.list_busy_runs():
            self.service.queue = []
        self.refresh()

    def render(self):
        """
        Add the line to the current container.
        """
        with ui.element('div').classes('page-notice') as self.box:
            self.label = ui.label().props('role=status')
            self.stop_button = Buttons.link(say('Stop all'), on_click=self.service.stop_all)
            self.problems_button = Buttons.link(say('Show'), on_click=self.show_problems)
            self.close_button = Buttons.link(say('Close'), on_click=self._close)
        self.refresh()
        ui.timer(0.5, self.refresh)
