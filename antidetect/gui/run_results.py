import csv
import io
import re
from collections.abc import Callable

from nicegui import ui
from nicegui.events import GenericEventArguments, ValueChangeEventArguments

from antidetect.ai.service import AiService
from antidetect.ai.structures import AiRun, AiTask, RunStatus
from antidetect.ai.value_book import ValueBook
from antidetect.gui.ai_settings import ModelField
from antidetect.gui.constants import (
    OPENING_RUN_TITLE,
    RUN_GROUP_TITLES,
    RUN_TITLE_BY_STATUS,
    SECRET_DOTS,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.run_words import RunWords
from antidetect.gui.slots import RESULT_BODY_SLOT, RESULT_COLUMNS
from antidetect.gui.widgets import Buttons, Segments

# A page can put '=HYPERLINK(...)' into a result: a spreadsheet would run it. '+44 7911' is fine.
FORMULA_PATTERN: re.Pattern = re.compile(r'[=@\t\r]|[+-](?![\d\s().-]*$)')


class RunFilter:
    """
    Buttons with the number of the runs in each state, a pressed one shows only these.
    """

    def __init__(self, service: AiService, on_pick: Callable[[], object]):
        self.words: RunWords = RunWords(service)
        self.on_pick: Callable[[], object] = on_pick
        self.segments: Segments = Segments(
            titles=RUN_GROUP_TITLES,
            on_pick=self._pick,
            label='Outcome',
            is_plain=True,
        )

    def _pick(self, group: str):
        """
        Report that another button is pressed.
        """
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

    def __init__(self, service: AiService, on_open: Callable[[AiRun], object]):
        self.service: AiService = service
        self.on_open: Callable[[AiRun], object] = on_open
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
        self.table: ui.table | None = None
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
            *(number.phone for number in run.numbers),
        ]).casefold()

    def _list_runs(self) -> list[AiRun]:
        """
        Return the runs of the search, the newest start first, its runs as they were started.
        """
        oldest_runs: list[AiRun] = sorted(
            self.service.run_by_id.values(),
            key=lambda run: run.created_at,
        )
        runs_by_batch: dict[str, list[AiRun]] = {}
        for run in oldest_runs:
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
        return ValueBook(run.text_by_name, secret_names=run.secret_names)

    def _generate_columns(self, value_names: list[str]) -> list[dict]:
        """
        Generate the columns, those of one task compare what its runs have found: price, delivery.
        """
        if not value_names:
            return RESULT_COLUMNS

        value_columns: list[dict] = [
            {
                'name': f'value_{index}',
                'label': f'{name[:1].upper()}{name[1:]}',
                'field': f'value_{index}',
                'align': 'left',
                'sortable': True,
            }
            for index, name in enumerate(value_names)
        ]
        columns: list[dict] = [
            column
            for column in RESULT_COLUMNS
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
        reason: str = run.verdict_reason
        if not run.verdict:
            reason = self.words.generate_text(run)
        if run.is_opening:
            outcome = RUN_TITLE_BY_STATUS[RunStatus.RUNNING]
            reason = OPENING_RUN_TITLE

        return {
            f'value_{index}': run.result_by_name.get(name, '')
            for index, name in enumerate(value_names)
        } | {
            'run_id': run.run_id,
            'outcome': outcome,
            'look': look,
            'reason': reason,
            'task': self._find_task_name(run) or run.entries[0].text,
            'task_text': run.entries[0].text,
            'profile': run.profile_name,
            'profile_sort': self.formatter.sort_name(run.profile_name),
            'found': found,
            'value_count': len(value_names),
            'used': used,
            'profile_hint': used if value_names else '',
            'cost': run.cost_usd,
            'cost_text': ModelField.format_cost(run.cost_usd) if run.cost_usd else '',
            'duration': run.duration_s,
            'duration_text': f'{run.duration_s:.0f} s' if run.duration_s else '',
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
        self.table.columns = self._generate_columns(value_names)
        # Quasar sorts by 'started': the place in the list keeps the runs of a start in their order.
        rows: list[dict[str, object]] = [
            self._generate_row(run=run, value_names=value_names) | {'started': -index}
            for index, run in enumerate(shown_runs)
        ]
        cost_usd: float = sum(run.cost_usd for run in shown_runs)
        cost_text: str = f'{ModelField.format_cost(cost_usd)} for the AI' if cost_usd else ''
        self.cost_label.set_text(cost_text)
        self.table.update_rows(rows)
        self.table.set_visibility(bool(rows))
        self.empty_label.set_visibility(not rows)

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

        return {'': 'All tasks'} | titles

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

    @staticmethod
    def _escape(text: str) -> str:
        """
        Keep a text from being a formula: '=1+1' -> "'=1+1".
        """
        return f"'{text}" if FORMULA_PATTERN.match(text) else text

    @staticmethod
    def _generate_csv_line(run: AiRun) -> dict[str, str]:
        """
        Generate the cells of a run by their columns.
        """
        outcome: dict[str, str] = {
            'started': f'{run.created_at.astimezone():%Y-%m-%d %H:%M:%S}',
            'outcome': run.verdict or run.status,
            'reason': run.verdict_reason,
            'task': run.entries[0].text,
            'profile': run.profile_name,
        }
        about: dict[str, str] = {
            'phone numbers': ', '.join(number.phone for number in run.numbers),
            'ip': run.exit_ip,
            'place': run.exit_place,
            'browser': run.browser,
            'ai': f'{run.source_name} {run.model}',
            'cost': f'{run.cost_usd:.4f}',
            'seconds': f'{run.duration_s:.0f}',
        }
        # Trap: a value of a task can have the name of a column, '{cost}'.
        text_by_column: dict[str, str] = {
            f'value: {name}' if name in outcome | about else name: text
            for name, text in run.text_by_name.items()
        }

        return (
            outcome
            | text_by_column
            | {f'found: {name}': text for name, text in run.result_by_name.items()}
            | about
        )

    def generate_csv(self, runs: list[AiRun]) -> str:
        """
        Generate a table with a column for each value and each thing found.
        """
        lines: list[dict[str, str]] = [
            self._generate_csv_line(run)
            for run in runs
        ]
        names: list[str] = [name for line in lines for name in line]
        columns: list[str] = list(dict.fromkeys(names))
        output: io.StringIO = io.StringIO()
        writer: csv.DictWriter = csv.DictWriter(output, fieldnames=columns, restval='')
        writer.writeheader()
        writer.writerows(
            {name: self._escape(text) for name, text in line.items()}
            for line in lines
        )

        return output.getvalue()

    def _download(self):
        """
        Give the shown runs to the person as a table.
        """
        # Excel reads UTF-8 only with this mark.
        ui.download.content(
            f'\ufeff{self.generate_csv(self._list_shown())}',
            filename='ai-automation.csv',
            media_type='text/csv',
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
                    {'': 'All tasks'},
                    value='',
                    on_change=self._pick_task,
                )
                self.task_select.props('outlined dense options-dense').classes('result-task')
                self.task_select.props['aria-label'] = 'Task'
                search_input: ui.input = ui.input(
                    placeholder='Search',
                    on_change=self._set_search,
                )
                search_input.props('outlined dense clearable debounce=300').classes('search')
                search_input.props['aria-label'] = 'Search the results'
                save_button: ui.button = Buttons.default('Save as CSV', on_click=self._download)
                save_button.props['title'] = 'The file has the passwords in plain text'
        self.table = ui.table(
            columns=RESULT_COLUMNS,
            rows=[],
            row_key='run_id',
            pagination={'rowsPerPage': 0, 'sortBy': 'started', 'descending': True},
        )
        self.table.props('flat hide-bottom binary-state-sort').classes('ledger results')
        self.table.add_slot('body', RESULT_BODY_SLOT)
        self.table.on('open', self._open, args=['run_id'])
        self.empty_label = ui.label('No runs here yet.').classes('empty muted')
