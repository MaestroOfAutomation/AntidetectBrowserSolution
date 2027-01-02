from collections.abc import Callable

from nicegui import ui

from antidetect.ai.structures import AiRun, Verdict
from antidetect.gui.batch_facts import BatchFacts
from antidetect.gui.batch_failures import FailureCards
from antidetect.gui.batch_live import LiveRow
from antidetect.gui.batch_table import BatchTable
from antidetect.gui.language import say
from antidetect.gui.run_results import RunFilter
from antidetect.gui.run_words import RunWords
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Buttons


class BatchView:
    """
    Facts of one start with the live pages of its runs and a line for each of them.
    """

    def __init__(
        self,
        state: GuiState,
        on_open: Callable[[str], object],
        on_retry: Callable[[list[AiRun]], object],
        on_change_proxy: Callable[[list[AiRun]], object],
        on_export: Callable[[], object],
        on_delete: Callable[[AiRun], object],
        on_show_last: Callable[[], object],
        on_show_starts: Callable[[], object],
    ):
        self.state: GuiState = state
        self.on_retry: Callable[[list[AiRun]], object] = on_retry
        self.on_export: Callable[[], object] = on_export
        self.on_delete: Callable[[AiRun], object] = on_delete
        self.words: RunWords = RunWords(state.ai)
        self.facts: BatchFacts = BatchFacts(
            service=state.ai,
            on_show_last=on_show_last,
            on_show_starts=on_show_starts,
        )
        self.live_row: LiveRow = LiveRow(state=state, on_open=on_open)
        self.failures: FailureCards = FailureCards(
            state=state,
            on_open=on_open,
            on_retry=on_retry,
            on_change_proxy=on_change_proxy,
        )
        self.filter: RunFilter = RunFilter(
            service=state.ai,
            on_pick=self._show_table,
        )
        self.table: BatchTable = BatchTable(
            state=state,
            on_open=on_open,
            handler_by_action={
                'open': lambda run: on_open(run.run_id),
                'answer': self._show_question,
                'give_back': self._give_back,
                'retry': lambda run: on_retry([run]),
                'stop': state.ai.stop,
                'success': self._mark_success,
                'failed': self._mark_failed,
                'delete': on_delete,
            },
        )
        self.unfiltered_count: int = 12
        self.runs: list[AiRun] = []
        self.body: ui.element | None = None
        self.filter_box: ui.element | None = None
        self.export_button: ui.button | None = None
        self.empty_label: ui.label | None = None

    def _show_question(self, run: AiRun):
        """
        Show the question of a run above the table.
        """
        self.live_row.pick(run)
        self.body.run_method('scrollTo', 0, 0)

    async def _give_back(self, run: AiRun):
        """
        Let the AI go on with the page that the person has taken.
        """
        await self.state.ai.drivers.give_back(run.profile_id)

    def _mark_success(self, run: AiRun):
        """
        Keep the word of the person that a run has done its work.
        """
        self.state.ai.set_verdict(run=run, verdict=Verdict.SUCCESS)

    def _mark_failed(self, run: AiRun):
        """
        Keep the word of the person that a run has failed.
        """
        self.state.ai.set_verdict(run=run, verdict=Verdict.FAILED)

    def _show_table(self):
        """
        Show the runs of the pressed word.
        """
        shown_runs: list[AiRun] = self.filter.list_picked(self.runs)
        self.table.show(runs=self.runs, shown_runs=shown_runs)
        self.table.table.set_visibility(bool(shown_runs))
        self.empty_label.set_visibility(not shown_runs)

    def show(self, runs: list[AiRun], is_last: bool):
        """
        Show the runs of the last start or of an earlier one.
        """
        self.runs = runs
        is_working: bool = any(map(self.words.is_working, runs))
        self.facts.show(runs=runs, is_last=is_last)
        self.live_row.show(runs if is_working else [])
        self.failures.show([] if is_working else runs)
        self.filter.show(runs)
        is_long: bool = len(runs) > self.unfiltered_count
        self.filter_box.set_visibility(is_long)
        if not is_long and self.filter.segments.value != 'all':
            self.filter.segments.press('all')
        ended_count: int = sum(not self.words.is_working(run) for run in runs)
        self.export_button.set_visibility(ended_count > 0)
        self.export_button.set_text(say('Export {count}…', count=ended_count))
        self._show_table()

    def render(self):
        """
        Add the view to the current container.
        """
        with ui.element('div').classes('batch-body') as self.body:
            self.facts.render()
            self.live_row.render()
            self.failures.render()
            with ui.element('div').classes('run-table-bar'):
                with ui.element('div') as self.filter_box:
                    self.filter.render()
                ui.element('div').classes('space')
                self.export_button = Buttons.link('', on_click=self.on_export)
            self.table.render()
            self.empty_label = ui.label(say('No runs here now.')).classes('empty muted')
