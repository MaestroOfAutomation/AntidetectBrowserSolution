import asyncio
from collections.abc import Callable
from functools import partial

from nicegui import ui
from nicegui.events import GenericEventArguments, ValueChangeEventArguments

from antidetect.ai.service import AiService
from antidetect.ai.structures import AiRun, AiTask, RunStatus, ValueKind
from antidetect.ai.value_book import ValueBook
from antidetect.ai.value_lists import ValueLists
from antidetect.constants import TRASH_DAYS
from antidetect.gui.ai_settings import ModelField
from antidetect.gui.browser_field import BrowserDownload
from antidetect.gui.constants import (
    DELETE_BIG_RUN_TEXT,
    DELETE_BIG_RUNS_TEXT,
    DELETE_RUN_TEXT,
    DELETE_RUNS_TEXT,
    OPENING_RUN_TITLE,
    RESULT_ROWS_HINT,
    RUN_GROUP_TITLES,
    RUN_TITLE_BY_STATUS,
    SECRET_DOTS,
    TRASH_KEEPS_TEXT,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import (
    say,
    say_columns,
    say_template,
    say_titles,
)
from antidetect.gui.result_export import ResultExport
from antidetect.gui.run_words import RunWords
from antidetect.gui.slots import (
    RESULT_BODY_SLOT,
    RESULT_COLUMNS,
    TABLE_PAGE_SIZE,
    TABLE_PROPS,
)
from antidetect.gui.structures import PagePlace
from antidetect.gui.table_columns import ColumnBook, TableColumns
from antidetect.gui.table_page import TablePage
from antidetect.gui.widgets import Buttons, ConfirmDialog, Segments


class RunFilter:
    """
    Buttons with the number of the runs in each state, a pressed one shows only these.
    """

    def __init__(self, service: AiService, on_pick: Callable[[], object]):
        self.words: RunWords = RunWords(service)
        self.on_pick: Callable[[], object] = on_pick
        self.segments: Segments = Segments(
            titles=say_titles(RUN_GROUP_TITLES),
            on_pick=self._pick,
            label=say('Outcome'),
            is_plain=True,
        )

    def _pick(self, group: str):
        """
        Report that another button is pressed.
        """
        self.on_pick()

    def press(self, group: str):
        """
        Press the button of a state, a name without a button changes nothing.
        """
        if group in self.segments.titles:
            self.segments.press(group)
            self.on_pick()

    def list_picked(self, runs: list[AiRun]) -> list[AiRun]:
        """
        Return the runs of the pressed button.
        """
        return [
            run
            for run in runs
            if self.segments.value in ('all', self.words.determine_group(run))
        ]

    def show(self, runs: list[AiRun]):
        """
        Show the numbers of some runs, a state without runs has no button.
        """
        count_by_group: dict[str, int] = self.words.count(runs)
        self.segments.show_counts(count_by_group)
        for group, button in self.segments.button_by_value.items():
            is_shown: bool = group in ('all', self.segments.value) or count_by_group[group] > 0
            button.set_visibility(is_shown)

    def render(self):
        """
        Add the buttons to the current container.
        """
        self.segments.render('all')


class RunResults:
    """
    Table of all runs with their outcomes and everything that they have used.
    """

    def __init__(
        self,
        service: AiService,
        column_book: ColumnBook,
        on_open: Callable[[AiRun], object],
        on_delete: Callable[[list[AiRun]], object],
    ):
        self.service: AiService = service
        self.on_open: Callable[[AiRun], object] = on_open
        self.on_delete: Callable[[list[AiRun]], object] = on_delete
        self.columns: TableColumns = TableColumns(
            name='results',
            book=column_book,
            on_choose=self.refresh,
        )
        self.words: RunWords = RunWords(service)
        self.formatter: Formatter = Formatter()
        self.search: str = ''
        self.task_id: str = ''
        self.max_value_columns: int = 5
        self.filter: RunFilter = RunFilter(
            service=service,
            on_pick=self.refresh,
        )
        self.cost_label: ui.label | None = None
        self.task_select: ui.select | None = None
        self.search_input: ui.input | None = None
        self.table: ui.table | None = None
        self.export_button: ui.button | None = None
        self.delete_button: ui.button | None = None
        self.empty_label: ui.label | None = None

    def _find_task_name(self, run: AiRun) -> str:
        """
        Return the name of the task of a run, empty without one.
        """
        task: AiTask | None = self.service.task_by_id.get(run.task_id)

        return task.name if task else ''

    def _find_text(self, run: AiRun) -> str:
        """
        Return all words of a run that the search looks through.
        """
        return ' '.join([
            self._find_task_name(run),
            run.entries[0].text,
            run.profile_name,
            run.model,
            run.source_name,
            run.verdict_reason,
            run.exit_ip,
            *run.hosts,
            *run.text_by_name.values(),
            *run.result_by_name.values(),
            *(value.text for value in run.made_up_values),
            *(number.phone for number in run.numbers),
        ]).casefold()

    def _list_runs(self) -> list[AiRun]:
        """
        Return the last tries of the search, the newest start first, its runs as they were started.
        """
        newest_runs: list[AiRun] = self.service.keep_last_tries(
            self.service.run_by_id.values(),
        )
        runs_by_batch: dict[str, list[AiRun]] = {}
        for run in reversed(newest_runs):
            if self.search in self._find_text(run) and self.task_id in ('', run.task_id):
                runs_by_batch.setdefault(run.batch_id, []).append(run)

        return [
            run
            for runs in reversed(runs_by_batch.values())
            for run in runs
        ]

    def _list_shown(self) -> list[AiRun]:
        """
        Return the runs of the search with the picked outcome.
        """
        return self.filter.list_picked(self._list_runs())

    @staticmethod
    def generate_book(run: AiRun) -> ValueBook:
        """
        Generate the book that knows which values of a run are passwords.
        """
        book: ValueBook = ValueBook(
            run.text_by_name,
            secret_names=run.secret_names,
        )
        for name, source in run.source_by_name.items():
            line: str | None = run.line_by_list.get(source.list_name)
            if source.kind is ValueKind.TWO_FACTOR and line:
                key_text: str = ValueLists.get_part(
                    line=line,
                    part=source.part,
                    line_format=source.line_format,
                )
                book.keep_secret(name=name, text=key_text)

        return book

    def _generate_columns(self, value_names: list[str]) -> list[dict]:
        """
        Generate the columns, those of one task compare what its runs have found: price, delivery.
        """
        if not value_names:
            return say_columns(RESULT_COLUMNS)

        value_columns: list[dict] = [
            {
                'name': f'value_{index}',
                'label': f'{name[:1].upper()}{name[1:]}',
                'field': f'value_{index}',
                'align': 'left',
                'sortable': True,
                'width_name': f'value {name}',
            }
            for index, name in enumerate(value_names)
        ]
        columns: list[dict] = [
            column
            for column in say_columns(RESULT_COLUMNS)
            if column['name'] not in ('task', 'found')
        ]

        return [*columns[:2], *value_columns, *columns[2:]]

    def _generate_row(self, run: AiRun, value_names: list[str]) -> dict[str, object]:
        """
        Generate the cells of a run.
        """
        found: str = ', '.join(f'{name}: {text}' for name, text in run.result_by_name.items())
        book: ValueBook = self.generate_book(run)
        used: str = ', '.join(
            f'{name}: {SECRET_DOTS if book.is_secret(name) else text}'
            for name, text in run.text_by_name.items()
        )
        outcome, look = self.words.describe(run)
        reason: str = self.words.generate_reason(run)
        if not run.verdict:
            reason = self.words.generate_text(run)
        if run.is_opening:
            outcome = say(RUN_TITLE_BY_STATUS[RunStatus.RUNNING])
            reason = say(OPENING_RUN_TITLE)

        duration_text: str = ''
        if run.duration_s:
            duration_text = say('{seconds} s', seconds=f'{run.duration_s:.0f}')

        return {
            f'value_{index}': run.result_by_name.get(name, '')
            for index, name in enumerate(value_names)
        } | {
            'run_id': run.run_id,
            'outcome': outcome,
            'look': look,
            'reason': reason,
            'own_count': len(run.own_answers),
            'own_text': say('{count} fields by AI', count=len(run.own_answers)),
            'own_answers': ', '.join(
                f'{value.field_name}: {value.text}'
                for value in run.own_answers
            ),
            'task': self._find_task_name(run) or run.entries[0].text,
            'task_text': run.entries[0].text,
            'profile': run.profile_name,
            'profile_sort': self.formatter.sort_name(run.profile_name),
            'found': found,
            'found_lines': '\n'.join(
                f'{name}: {text}'
                for name, text in run.result_by_name.items()
            ),
            'value_count': len(value_names),
            'used': used,
            'profile_hint': used if value_names else '',
            'cost': run.cost_usd,
            'cost_text': ModelField.format_cost(run.cost_usd) if run.cost_usd else '',
            'duration': run.duration_s,
            'duration_text': duration_text,
            'started_text': self.formatter.ago(run.created_at),
        }

    def refresh(self):
        """
        Show the runs of the filter and the search.
        """
        self.filter.show(self._list_runs())
        self.task_select.set_options(self._generate_tasks(), value=self.task_id)
        shown_runs: list[AiRun] = self._list_shown()
        value_names: list[str] = []
        if len({run.task_id for run in shown_runs}) == 1:
            value_names = self.service.list_result_names(shown_runs)[:self.max_value_columns]
        self.table.columns = self.columns.arrange(
            self._generate_columns(value_names),
        )
        # Quasar sorts by 'started': the place in the list keeps the runs of a start in their order.
        rows: list[dict[str, object]] = [
            self._generate_row(run=run, value_names=value_names) | {'started': -index}
            for index, run in enumerate(shown_runs)
        ]
        cost_usd: float = self.service.calculate_cost(shown_runs)
        cost_text: str = (
            say('{cost} for the AI', cost=ModelField.format_cost(cost_usd))
            if cost_usd
            else ''
        )
        self.cost_label.set_text(cost_text)
        shown_ids: set[str] = {run.run_id for run in shown_runs}
        self.table.selected = [
            {'run_id': row['run_id']}
            for row in self.table.selected
            if row['run_id'] in shown_ids
        ]
        self.table.rows = rows
        TablePage.show_page_buttons(self.table)
        self._show_selection()
        self.table.set_visibility(bool(rows))
        self.empty_label.set_visibility(not rows)

    def read_place(self) -> PagePlace:
        """
        Return which runs the table shows and in which order.
        """
        return PagePlace(
            search=self.search_input.value or '',
            shown_filter=self.filter.segments.value,
            task_id=self.task_id,
            **TablePage.read_order(table=self.table, usual_sort='-started'),
        )

    def open_place(self, place: PagePlace):
        """
        Show the runs of a place in its order.
        """
        if place.get('task_id') in self.service.task_by_id:
            self.task_id = place['task_id']
        self.search_input.set_value(place.get('search', ''))
        self.filter.press(place.get('shown_filter', 'all'))
        TablePage.open_order(table=self.table, place=place)

    def _generate_tasks(self) -> dict[str, str]:
        """
        Generate the choice of the tasks that have runs, without one that was deleted.
        """
        titles: dict[str, str] = {
            task.task_id: task.title
            for task in self.service.list_tasks()
            if self.service.list_runs(task.task_id)
        }
        if self.task_id not in titles:
            self.task_id = ''

        return {'': say('All tasks')} | titles

    def _pick_task(self, event: ValueChangeEventArguments):
        """
        Show the runs of one task or of all.
        """
        # New titles of the tasks report the picked one again.
        if event.value != self.task_id:
            self.task_id = event.value
            self.refresh()

    def _set_search(self, event: ValueChangeEventArguments):
        """
        Show the runs with some words.
        """
        self.search = (event.value or '').strip().casefold()
        self.refresh()

    def _open(self, event: GenericEventArguments):
        """
        Open the run of a row.
        """
        run: AiRun | None = self.service.run_by_id.get(event.args['run_id'])
        if run:
            self.on_open(run)

    def _list_selected(self) -> list[AiRun]:
        """
        Return the runs of the selected rows.
        """
        selected_ids: set[str] = {row['run_id'] for row in self.table.selected}

        return [run for run in self._list_shown() if run.run_id in selected_ids]

    def _show_selection(self):
        """
        Show on the button how many runs it exports.
        """
        count: int = len(self.table.selected)
        self.export_button.set_text(
            say('Export {count}…', count=count) if count else say('Export…'),
        )
        self.export_button.set_enabled(bool(self.table.rows))
        self.delete_button.set_text(say('Delete {count}…', count=count))
        self.delete_button.set_visibility(bool(count))

    def _export(self):
        """
        Ask which fields of the runs go into a file.
        """
        ResultExport(
            service=self.service,
            runs=self._list_shown(),
            selected_runs=self._list_selected(),
            rows_hint=say(RESULT_ROWS_HINT),
        ).show()

    async def _ask_delete(self):
        """
        Ask before the runs of the selected rows go.
        """
        runs: list[AiRun] = self._list_selected()
        if not runs:
            return

        size_bytes: int = await asyncio.to_thread(
            self.service.measure_runs,
            self.service.list_with_tries(runs),
        )
        is_big: bool = size_bytes >= 1_000_000
        size: str = BrowserDownload.generate_size_text(size_bytes)
        title: str = say('Delete this run?')
        text: str = DELETE_BIG_RUN_TEXT if is_big else DELETE_RUN_TEXT
        if len(runs) > 1:
            title = say('Delete these {count} runs?', count=len(runs))
            text = DELETE_BIG_RUNS_TEXT if is_big else DELETE_RUNS_TEXT
        text = Formatter.sentences([
            say(text, size=size),
            say(TRASH_KEEPS_TEXT, days=TRASH_DAYS),
        ])
        if any(self.service.is_busy(run) for run in runs):
            text = Formatter.sentences([say('What still works is stopped first.'), text])
        ConfirmDialog.show(
            title=title,
            text=text,
            button_title=say('Delete'),
            on_confirm=partial(self.on_delete, runs),
        )

    def render(self):
        """
        Add the table to the current container.
        """
        with ui.element('div').classes('result-bar'):
            self.filter.render()
            with ui.element('div').classes('result-tools'):
                self.cost_label = ui.label().classes('result-cost muted')
                ui.element('div').classes('space')
                self.task_select = ui.select(
                    {'': say('All tasks')},
                    value='',
                    on_change=self._pick_task,
                )
                self.task_select.props('outlined dense options-dense').classes('result-task')
                self.task_select.props['aria-label'] = say('Task')
                self.search_input = ui.input(
                    placeholder=say('Search'),
                    on_change=self._set_search,
                )
                self.search_input.props('outlined dense clearable debounce=300').classes('search')
                self.search_input.props['aria-label'] = say('Search the results')
                self.delete_button = Buttons.default(
                    say('Delete…'),
                    on_click=self._ask_delete,
                )
                self.export_button = Buttons.default(say('Export…'), on_click=self._export)
        self.table = ui.table(
            columns=say_columns(RESULT_COLUMNS),
            rows=[],
            row_key='run_id',
            selection='multiple',
            on_select=self._show_selection,
            pagination={'rowsPerPage': TABLE_PAGE_SIZE, 'sortBy': 'started', 'descending': True},
        )
        self.table.props(TABLE_PROPS)
        self.table.classes('ledger results')
        self.table.add_slot('body', say_template(RESULT_BODY_SLOT))
        self.table.on('open', self._open, args=['run_id'])
        self.columns.attach(
            table=self.table,
            columns=say_columns(RESULT_COLUMNS),
        )
        self.empty_label = ui.label(say('No runs here yet.')).classes('empty muted')
