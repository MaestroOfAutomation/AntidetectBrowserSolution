import csv
import io
import re
from collections import Counter
from collections.abc import Callable

from nicegui import ui
from nicegui.events import GenericEventArguments, ValueChangeEventArguments

from antidetect.ai.service import AiService
from antidetect.ai.structures import AiRun
from antidetect.gui.ai_settings import ModelField
from antidetect.gui.constants import (
    RUN_LOOK_BY_STATUS,
    RUN_TITLE_BY_STATUS,
    VERDICT_LOOK_BY_VALUE,
    VERDICT_TITLES,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.slots import RESULT_BODY_SLOT, RESULT_COLUMNS
from antidetect.gui.widgets import Buttons, Segments

# A page can put '=HYPERLINK(...)' into a result: a spreadsheet would run it. '+44 7911' is fine.
FORMULA_PATTERN: re.Pattern = re.compile(r'[=@\t\r]|[+-](?![\d\s().-]*$)')


class RunResults:
    """
    Table of all runs with their outcomes and everything that they have used.
    """

    def __init__(self, service: AiService, on_open: Callable[[AiRun], object]):
        self.service: AiService = service
        self.on_open: Callable[[AiRun], object] = on_open
        self.formatter: Formatter = Formatter()
        self.verdict: str = 'all'
        self.search: str = ''
        self.task_id: str = ''
        self.max_value_columns: int = 5
        self.filters: Segments = Segments(
            titles={'all': 'All'} | VERDICT_TITLES,
            on_pick=self._pick_verdict,
            label='Outcome',
            is_plain=True,
        )
        self.task_select: ui.select | None = None
        self.table: ui.table | None = None
        self.empty_label: ui.label | None = None

    def _find_text(self, run: AiRun) -> str:
        """
        Return all words of a run that the search looks through.
        """
        return ' '.join([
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
        Return the runs of the search, the newest first.
        """
        return sorted(
            (
                run
                for run in self.service.run_by_id.values()
                if self.search in self._find_text(run) and self.task_id in ('', run.task_id)
            ),
            key=lambda run: run.created_at,
            reverse=True,
        )

    def _list_shown(self) -> list[AiRun]:
        """
        Return the runs of the search with the picked outcome.
        """
        return [
            run
            for run in self._list_runs()
            if self.verdict in ('all', run.verdict)
        ]

    @staticmethod
    def describe(run: AiRun) -> tuple[str, str]:
        """
        Return the outcome of a run, or its state while it works, and the colour of it.
        """
        if run.verdict:
            return VERDICT_TITLES[run.verdict], VERDICT_LOOK_BY_VALUE[run.verdict]

        return RUN_TITLE_BY_STATUS[run.status], RUN_LOOK_BY_STATUS[run.status]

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
        used: str = ', '.join(f'{name}: {text}' for name, text in run.text_by_name.items())
        outcome, look = self.describe(run)

        return {
            f'value_{index}': run.result_by_name.get(name, '')
            for index, name in enumerate(value_names)
        } | {
            'run_id': run.run_id,
            'outcome': outcome,
            'look': look,
            'reason': run.verdict_reason,
            'task': run.entries[0].text,
            'profile': run.profile_name,
            'found': found,
            'used': used,
            'profile_hint': used if value_names else '',
            'cost': run.cost_usd,
            'cost_text': ModelField.format_cost(run.cost_usd) if run.cost_usd else '',
            'duration': run.duration_s,
            'duration_text': f'{run.duration_s:.0f} s' if run.duration_s else '',
            'started': run.created_at.timestamp(),
            'started_text': self.formatter.ago(run.created_at),
        }

    def refresh(self):
        """
        Show the runs of the filter and the search.
        """
        runs: list[AiRun] = self._list_runs()
        count_by_verdict: Counter[str] = Counter(run.verdict for run in runs if run.verdict)
        self.filters.show_counts(
            {'all': len(runs)}
            | {value: count_by_verdict[value] for value in VERDICT_TITLES},
        )
        self.task_select.set_options(self._generate_tasks(), value=self.task_id)
        shown_runs: list[AiRun] = self._list_shown()
        value_names: list[str] = []
        if len({run.task_id for run in shown_runs}) == 1:
            value_names = self.service.list_result_names(shown_runs)[:self.max_value_columns]
        self.table.columns = self._generate_columns(value_names)
        rows: list[dict[str, object]] = [
            self._generate_row(run=run, value_names=value_names)
            for run in shown_runs
        ]
        self.table.update_rows(rows)
        self.table.set_visibility(bool(rows))
        self.empty_label.set_visibility(not rows)

    def _pick_verdict(self, verdict: str):
        """
        Show the runs with one outcome.
        """
        self.verdict = verdict
        self.refresh()

    def _generate_tasks(self) -> dict[str, str]:
        """
        Generate the choice of the tasks that have runs, without one that was deleted.
        """
        titles: dict[str, str] = {
            task.task_id: task.prompt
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

    def generate_csv(self, runs: list[AiRun]) -> str:
        """
        Generate a table with a column for each value and each thing found.
        """
        lines: list[dict[str, str]] = [
            {
                'started': run.created_at.isoformat(timespec='seconds'),
                'outcome': run.verdict or run.status,
                'reason': run.verdict_reason,
                'task': run.entries[0].text,
                'profile': run.profile_name,
            }
            | run.text_by_name
            | {f'found: {name}': text for name, text in run.result_by_name.items()}
            | {
                'phone numbers': ', '.join(number.phone for number in run.numbers),
                'ip': run.exit_ip,
                'place': run.exit_place,
                'browser': run.browser,
                'ai': f'{run.source_name} {run.model}',
                'cost': f'{run.cost_usd:.4f}',
                'seconds': f'{run.duration_s:.0f}',
            }
            for run in runs
        ]
        columns: list[str] = list(dict.fromkeys(name for line in lines for name in line))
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
            self.filters.render('all')
            ui.element('div').classes('space')
            self.task_select = ui.select({'': 'All tasks'}, value='', on_change=self._pick_task)
            self.task_select.props('outlined dense options-dense').classes('result-task')
            self.task_select.props['aria-label'] = 'Task'
            search_input: ui.input = ui.input(placeholder='Search', on_change=self._set_search)
            search_input.props('outlined dense clearable debounce=300').classes('search')
            search_input.props['aria-label'] = 'Search the results'
            Buttons.default('Save as CSV', on_click=self._download)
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
