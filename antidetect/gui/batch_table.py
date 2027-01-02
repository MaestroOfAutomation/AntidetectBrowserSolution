from collections.abc import Callable

from nicegui import ui
from nicegui.events import GenericEventArguments

from antidetect.ai.agent import Agent
from antidetect.ai.structures import (
    AiRun,
    EntryKind,
    RunEntry,
    RunStatus,
    Verdict,
)
from antidetect.gui.constants import RUN_RANK_BY_GROUP, RUN_TITLE_BY_STATUS
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_columns, say_template
from antidetect.gui.run_results import ValueColumns
from antidetect.gui.run_words import RunWords
from antidetect.gui.slots import (
    RUN_BODY_SLOT,
    RUN_COLUMNS,
    TABLE_PAGE_SIZE,
    TABLE_PROPS,
)
from antidetect.gui.state import GuiState
from antidetect.gui.table_columns import TableColumns
from antidetect.gui.table_page import TablePage
from antidetect.profile_color import ProfileColors
from antidetect.structures import Profile


class BatchTable:
    """
    Table with the values, the state and the finds of each run of a start.
    """

    def __init__(
        self,
        state: GuiState,
        on_open: Callable[[str], object],
        handler_by_action: dict[str, Callable[[AiRun], object]],
    ):
        self.state: GuiState = state
        self.on_open: Callable[[str], object] = on_open
        self.handler_by_action: dict[
            str,
            Callable[[AiRun], object],
        ] = handler_by_action
        self.words: RunWords = RunWords(state.ai)
        self.formatter: Formatter = Formatter()
        self.colors: ProfileColors = ProfileColors()
        self.columns: TableColumns = TableColumns(
            name='runs',
            book=state.column_book,
            on_choose=self._show_columns,
        )
        self.values: ValueColumns = ValueColumns()
        self.header_run_id: str = ''
        self.table: ui.table | None = None

    def _generate_columns(self) -> list[dict]:
        """
        Generate the columns, the step or the reason stands in place of what is not found.
        """
        color, profile, outcome, words, *rest = say_columns(RUN_COLUMNS)
        found_columns: list[dict] = self.values.generate('found')

        return [
            color,
            profile,
            *self.values.generate('given'),
            outcome,
            *(found_columns or [words]),
            *rest,
        ]

    def _show_columns(self):
        """
        Show the columns that the person wants to see.
        """
        self.table.columns = self.columns.arrange(self._generate_columns())

    def _choose_button(self, run: AiRun) -> tuple[str, str]:
        """
        Choose the one button of a run by its state, empty for one that needs nothing.
        """
        if run.is_page_taken:
            return 'give_back', say('Give back')

        if run.needs_person:
            return 'answer', say('Answer')

        if run.verdict is Verdict.UNCLEAR and not run.is_cut_short:
            return 'check', ''

        is_in_header: bool = run.run_id == self.header_run_id
        if self.state.ai.can_try_again(run) and not is_in_header:
            return 'retry', say('Try again')

        return '', ''

    def _generate_menu(self, run: AiRun) -> list[dict[str, str]]:
        """
        Generate the actions of a run, an empty one is a line between them.
        """
        items: list[tuple[str, str]] = [('open', say('Open the run'))]
        if self.words.is_working(run):
            items.append(('stop', say('Stop')))
        elif self.state.ai.can_try_again(run):
            items.append(('retry', say('Try again')))
        if run.verdict:
            items += [
                (verdict, title)
                for verdict, title in (
                    (Verdict.SUCCESS.value, say('Mark as success')),
                    (Verdict.FAILED.value, say('Mark as failed')),
                )
                if verdict != run.verdict
            ]
        items += [('', ''), ('delete', say('Delete…'))]

        return [{'name': name, 'title': title} for name, title in items]

    def _measure_time(self, run: AiRun) -> float:
        """
        Return how many seconds a run works already.
        """
        agent: Agent | None = self.state.ai.agent_by_run_id.get(run.run_id)

        return agent.worked_s if agent else run.duration_s

    def _name_work(self, run: AiRun, text: str) -> str:
        """
        Name the words of a run under 'Order number': 'A login form' -> 'Now: A login form'.
        """
        if text == self.words.generate_start_text(run):
            return ''

        is_work: bool = self.words.determine_group(run) == 'working'
        if not text or not is_work or self.words.generate_wait(run):
            return text

        last_entry: RunEntry = run.entries[-1]
        if last_entry.kind is EntryKind.STEP and not last_entry.seen:
            return text

        return say('Now: {text}', text=text)

    def _generate_row(self, run: AiRun, place: int) -> dict[str, object]:
        """
        Generate the cells of a run.
        """
        group: str = self.words.determine_group(run)
        outcome, look = self.words.describe(run)
        text: str = self.words.generate_text(run)
        if run.is_opening and not text:
            outcome, text = say(RUN_TITLE_BY_STATUS[RunStatus.RUNNING]), outcome
        if run.verdict and run.result_by_name:
            text = self.words.generate_reason(run)
        elif self.values.names_by_kind['found']:
            text = self._name_work(run=run, text=text)
        profile: Profile | None = self.state.manager.store.profile_by_id.get(
            run.profile_id,
        )
        button, button_title = self._choose_button(run)
        duration_s: float = self._measure_time(run)
        words_look: str = {'failed': 'bad', 'asking': '', 'working': ''}.get(group, 'muted')

        return self.values.generate_cells(run) | {
            'run_id': run.run_id,
            # '2000017': the 17th run of the start has failed.
            'rank': RUN_RANK_BY_GROUP[group] * 1_000_000 + place,
            'color': self.colors.determine_hex(profile) if profile else '',
            'profile': run.profile_name,
            'profile_sort': self.formatter.sort_name(run.profile_name),
            'outcome': outcome,
            'look': 'go' if group == 'working' else look,
            'is_working': group == 'working',
            'words': text,
            'words_look': words_look,
            'found_count': len(self.values.names_by_kind['found']),
            'has_found': bool(run.result_by_name) and group != 'failed',
            'duration': duration_s,
            'time': Formatter.clock(duration_s) if duration_s else '',
            'button': button,
            'button_title': button_title,
            'menu': self._generate_menu(run),
        }

    def show(self, runs: list[AiRun], shown_runs: list[AiRun]):
        """
        Show some runs of a start, the columns come from all of them.
        """
        retry_runs: list[AiRun] = self.words.list_retries(runs)
        self.header_run_id = retry_runs[0].run_id if len(retry_runs) == 1 else ''
        found_names: list[str] = self.state.ai.list_result_names(runs)
        if self.values.fit(runs=runs, found_names=found_names):
            self._show_columns()
        place_by_id: dict[str, int] = {
            run.run_id: place
            for place, run in enumerate(runs)
        }
        rows: list[dict[str, object]] = [
            self._generate_row(run=run, place=place_by_id[run.run_id])
            for run in shown_runs
        ]
        # Chrome takes the focus of the keyboard away from a row that is drawn again.
        if rows != self.table.rows:
            self.table.rows = rows
            TablePage.show_page_buttons(self.table)

    def _find_run(self, event: GenericEventArguments) -> AiRun | None:
        """
        Return the run of a row, another tab can delete it meanwhile.
        """
        return self.state.ai.run_by_id.get(event.args['run_id'])

    def _open(self, event: GenericEventArguments):
        """
        Open the run of a row.
        """
        run: AiRun | None = self._find_run(event)
        if run:
            self.on_open(run.run_id)

    def _act(self, event: GenericEventArguments) -> object:
        """
        Do what a button or the menu of a row says.
        """
        run: AiRun | None = self._find_run(event)

        return self.handler_by_action[event.args['name']](run) if run else None

    def render(self):
        """
        Add the table to the current container.
        """
        self.values.clear()
        self.table = ui.table(
            columns=self.columns.arrange(self._generate_columns()),
            rows=[],
            row_key='run_id',
            pagination={'rowsPerPage': TABLE_PAGE_SIZE, 'sortBy': 'outcome'},
        )
        self.table.props(TABLE_PROPS).classes('ledger run-table')
        self.table.add_slot('body', say_template(RUN_BODY_SLOT))
        self.table.on('open', self._open, args=['run_id'])
        self.table.on('act', self._act, args=['run_id', 'name'])
        self.columns.attach(
            table=self.table,
            columns=self._generate_columns()[1:],
        )
