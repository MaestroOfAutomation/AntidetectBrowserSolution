from collections.abc import Callable
from functools import partial

from nicegui import ui

from antidetect.ai.structures import AiRun
from antidetect.gui.batch_live import SmallScreen
from antidetect.gui.failure_reasons import FailureReasons
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say
from antidetect.gui.run_pictures import RunPictures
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
        self.words: RunWords = RunWords(state.ai)
        self.reasons: FailureReasons = FailureReasons(self.words)
        self.max_group_count: int = 4
        self.mended_ids: set[str] = set()
        self.runs: list[AiRun] = []
        self.shown_state: list[tuple[object, ...]] | None = None
        self.box: ui.element | None = None

    def _add_picture(self, runs: list[AiRun]):
        """
        Add the last page of the first run that has one, a dead proxy lets no page open.
        """
        seen_runs: list[AiRun] = list(filter(RunPictures.find_last, runs))
        if not seen_runs:
            return

        screen: SmallScreen = SmallScreen(
            state=self.state,
            on_open=self.on_open,
            is_smooth=False,
        )
        screen.render()
        screen.show(seen_runs[0])

    def _add_group(self, group: FailureGroup, is_mended: bool, is_only: bool):
        """
        Add the card of a reason with its runs, one that the app can mend has a button for it.
        """
        retry_runs: list[AiRun] = list(
            filter(self.state.ai.can_try_again, group.runs),
        )
        with ui.element('div').classes('failure-card') as card:
            if is_mended:
                card.classes('mended')
            self._add_picture(group.runs)
            with ui.element('div').classes('failure-words'):
                ui.label(
                    say('Proxy changed') if is_mended else group.text,
                ).classes('failure-reason')
                ui.label(
                    Formatter.names([run.profile_name for run in group.runs]),
                ).classes('hint')
                with ui.element('div').classes('sheet-line'):
                    if group.is_proxy_failure and retry_runs and not is_mended:
                        Buttons.default(
                            say('Change proxy…'),
                            on_click=partial(self.on_change_proxy, retry_runs),
                        )
                    if is_mended or (len(retry_runs) > 1 and not is_only):
                        title: str = say('Try again')
                        if len(retry_runs) > 1:
                            title = say(
                                'Try {count} again',
                                count=len(retry_runs),
                            )
                        Buttons.default(
                            title,
                            on_click=partial(self.on_retry, retry_runs),
                        )

    def show(self, runs: list[AiRun]):
        """
        Show the reasons that several runs share or that the app can mend, `runs` have all ended.
        """
        self.runs = runs
        groups: list[FailureGroup] = [
            group
            for group in self.reasons.group(runs)
            if len(group.runs) > 1 or group.is_proxy_failure
        ][:self.max_group_count]
        header_ids: set[str] = {
            run.run_id
            for run in self.words.list_retries(runs)
        }
        shown_state: list[tuple[object, ...]] = []
        for group in groups:
            run_ids: set[str] = {run.run_id for run in group.runs}
            shown_state.append((
                group.text,
                run_ids,
                run_ids <= self.mended_ids,
                run_ids == header_ids,
            ))
        if shown_state == self.shown_state:
            return

        self.shown_state = shown_state
        self.box.clear()
        self.box.set_visibility(bool(groups))
        with self.box:
            for group, (*_, is_mended, is_only) in zip(
                groups,
                shown_state,
                strict=True,
            ):
                self._add_group(
                    group=group,
                    is_mended=is_mended,
                    is_only=is_only,
                )

    def mark_mended(self, runs: list[AiRun]):
        """
        Offer another try to the runs whose profiles have got another proxy.
        """
        self.mended_ids |= {run.run_id for run in runs}
        self.show(self.runs)

    def render(self):
        """
        Add the cards to the current container.
        """
        self.shown_state = None
        self.box = ui.element('div').classes('failure-cards')
