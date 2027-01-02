from collections.abc import Callable
from functools import partial

from nicegui import ui

from antidetect.ai.structures import AiRun
from antidetect.gui.batch_live import SmallScreen
from antidetect.gui.failure_reasons import FailureReasons
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say
from antidetect.gui.run_words import RunWords
from antidetect.gui.state import GuiState
from antidetect.gui.structures import FailureGroup
from antidetect.gui.widgets import Buttons


class FailureCards:
    """
    Reasons why runs of an ended start have failed, each with its own way to go on.
    """

    def __init__(
        self,
        state: GuiState,
        on_open: Callable[[str], object],
        on_retry: Callable[[list[AiRun]], object],
        on_change_proxy: Callable[[list[AiRun]], object],
    ):
        self.state: GuiState = state
        self.on_open: Callable[[str], object] = on_open
        self.on_retry: Callable[[list[AiRun]], object] = on_retry
        self.on_change_proxy: Callable[[list[AiRun]], object] = on_change_proxy
        self.reasons: FailureReasons = FailureReasons(RunWords(state.ai))
        self.max_group_count: int = 4
        self.shown_state: list[tuple[str, list[str]]] | None = None
        self.box: ui.element | None = None

    def _add_group(self, group: FailureGroup):
        """
        Add the card of a reason with its runs, one that the app can mend has a button for it.
        """
        retry_runs: list[AiRun] = list(
            filter(self.state.ai.can_try_again, group.runs),
        )
        with ui.element('div').classes('failure-card'):
            screen: SmallScreen = SmallScreen(
                state=self.state,
                on_open=self.on_open,
                is_smooth=False,
            )
            screen.render()
            screen.show(group.runs[0])
            with ui.element('div').classes('failure-words'):
                ui.label(group.text).classes('failure-reason')
                ui.label(
                    Formatter.names([run.profile_name for run in group.runs]),
                ).classes('hint')
                with ui.element('div').classes('sheet-line'):
                    if group.is_proxy_failure and retry_runs:
                        Buttons.default(
                            say('Change proxy…'),
                            on_click=partial(self.on_change_proxy, retry_runs),
                        )
                    if len(retry_runs) > 1:
                        title: str = say(
                            'Try {count} again',
                            count=len(retry_runs),
                        )
                        Buttons.default(
                            title,
                            on_click=partial(self.on_retry, retry_runs),
                        )

    def show(self, runs: list[AiRun]):
        """
        Show the reasons that several runs share or that the app can mend.
        """
        groups: list[FailureGroup] = [
            group
            for group in self.reasons.group(runs)
            if len(group.runs) > 1 or group.is_proxy_failure
        ][:self.max_group_count]
        shown_state: list[tuple[str, list[str]]] = [
            (group.text, [run.run_id for run in group.runs])
            for group in groups
        ]
        if shown_state == self.shown_state:
            return

        self.shown_state = shown_state
        self.box.clear()
        self.box.set_visibility(bool(groups))
        with self.box:
            for group in groups:
                self._add_group(group)

    def render(self):
        """
        Add the cards to the current container.
        """
        self.shown_state = None
        self.box = ui.element('div').classes('failure-cards')
