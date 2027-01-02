import asyncio
from collections.abc import Callable
from datetime import timedelta
from functools import partial

from nicegui import ui
from nicegui.events import GenericEventArguments, ValueChangeEventArguments

from antidetect.ai.constants import ACTIVE_STATUSES
from antidetect.ai.service import AiService
from antidetect.ai.structures import AiRun, AiTask, ValueKind, Verdict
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
    RARE_RESULT_FIELDS,
    RESULT_ROWS_HINT,
    RUN_GROUP_TITLES,
    SECRET_DOTS,
    TRASH_KEEPS_TEXT,
    VERDICT_MARK_TITLES,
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
    VALUE_COLUMN_BY_KIND,
)
from antidetect.gui.state import GuiState
from antidetect.gui.structures import Amount, PagePlace
from antidetect.gui.table_page import TablePage
from antidetect.gui.widgets import (
    Buttons,
    ConfirmDialog,
    PageParts,
    Segments,
)
from antidetect.profile_color import ProfileColors
from antidetect.structures import Profile, utc_now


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


class ValueColumns:
    """
    Columns with the values that tell runs apart and with what the runs have found.
    """

    def __init__(self):
        self.max_given_count: int = 2
        self.max_found_count: int = 5
        self.names_by_kind: dict[str, list[str]] = {'given': [], 'found': []}
        self.number_columns: set[str] = set()

    @staticmethod
    def _get_texts(run: AiRun, kind: str) -> dict[str, str]:
        """
        Return the values that a run has got or what it has found.
        """
        return run.text_by_name if kind == 'given' else run.result_by_name

    def _list_given_names(self, runs: list[AiRun]) -> list[str]:
        """
        Return the values that tell runs apart, without the passwords.
        """
        texts_by_name: dict[str, set[str]] = {}
        for run in runs:
            book: ValueBook = RunResults.generate_book(run)
            for name, text in run.text_by_name.items():
                if text and not book.is_secret(name):
                    texts_by_name.setdefault(name, set()).add(text)

        return [
            name
            for name, texts in texts_by_name.items()
            if len(texts) > 1 or len(runs) == 1
        ][:self.max_given_count]

    def _has_numbers(self, runs: list[AiRun], kind: str, name: str) -> bool:
        """
        Check that all texts of a value are numbers of one unit: '749 €', '1 104 €'.
        """
        texts: list[str] = [self._get_texts(run, kind).get(name, '') for run in runs]
        amounts: list[Amount | None] = list(
            map(Formatter.find_amount, filter(None, texts)),
        )
        units: set[str | None] = {amount.unit if amount else None for amount in amounts}

        return len(units) == 1 and None not in units

    def fit(self, runs: list[AiRun], found_names: list[str]) -> bool:
        """
        Take the names of the columns from some runs, return whether they have changed.
        """
        names_by_kind: dict[str, list[str]] = {
            'given': self._list_given_names(runs),
            'found': found_names[:self.max_found_count],
        }
        number_columns: set[str] = {
            f'{kind}_{index}'
            for kind, names in names_by_kind.items()
            for index, name in enumerate(names)
            if self._has_numbers(runs=runs, kind=kind, name=name)
        }
        is_changed: bool = (names_by_kind, number_columns) != (
            self.names_by_kind,
            self.number_columns,
        )
        self.names_by_kind = names_by_kind
        self.number_columns = number_columns

        return is_changed

    def clear(self):
        """
        Forget the names, a table without values has only its own columns.
        """
        self.names_by_kind = {'given': [], 'found': []}
        self.number_columns = set()

    def generate(self, kind: str) -> list[dict]:
        """
        Generate a column for each value: 'given_0' with the title 'Product'.
        """
        columns: list[dict] = []
        for index, name in enumerate(self.names_by_kind[kind]):
            column_name: str = f'{kind}_{index}'
            is_number: bool = column_name in self.number_columns
            columns.append(
                VALUE_COLUMN_BY_KIND[kind] | {
                    'name': column_name,
                    'label': f'{name[:1].upper()}{name[1:]}',
                    'field': f'{column_name}_sort',
                    'align': 'right' if is_number else 'left',
                    'width_name': f'{kind} {name}',
                },
            )

        return columns

    def generate_cells(self, run: AiRun) -> dict[str, object]:
        """
        Generate the texts of a run with what they are sorted by: '1 104 €' after '749 €'.
        """
        cells: dict[str, object] = {}
        for kind, names in self.names_by_kind.items():
            text_by_name: dict[str, str] = self._get_texts(run, kind)
            for index, name in enumerate(names):
                column_name: str = f'{kind}_{index}'
                text: str = text_by_name.get(name, '')
                sorted_by: str | float | None = Formatter.sort_name(text)
                if column_name in self.number_columns:
                    amount: Amount | None = Formatter.find_amount(text)
                    sorted_by = amount.number if amount else None
                cells |= {column_name: text, f'{column_name}_sort': sorted_by}

        return cells


class RunResults(TablePage):
    """
    Table of the runs that have ended, with their outcomes and everything that they have found.
    """

    def __init__(
        self,
        state: GuiState,
        on_open: Callable[[AiRun], object],
        on_retry: Callable[[list[AiRun]], object],
        on_delete: Callable[[list[AiRun]], object],
        on_example: Callable[[], object],
    ):
        super().__init__(
            state=state,
            row_key='run_id',
            noun='results',
            rare_columns=RARE_RESULT_FIELDS,
        )
        self.service: AiService = state.ai
        self.on_open: Callable[[AiRun], object] = on_open
        self.on_retry: Callable[[list[AiRun]], object] = on_retry
        self.on_delete: Callable[[list[AiRun]], object] = on_delete
        self.on_example: Callable[[], object] = on_example
        self.words: RunWords = RunWords(self.service)
        self.formatter: Formatter = Formatter()
        self.colors: ProfileColors = ProfileColors()
        self.values: ValueColumns = ValueColumns()
        self.has_remarks: bool = False
        self.usual_sort: str = '-started'
        self.task_id: str = ''
        self.run_filter: RunFilter = RunFilter(
            service=self.service,
            on_pick=self._pick_group,
        )
        self.filters: Segments = self.run_filter.segments
        self.tools_box: ui.element | None = None
        self.words_row: ui.element | None = None
        self.task_select: ui.select | None = None
        self.export_button: ui.button | None = None
        self.total_label: ui.label | None = None
        self.retry_button: ui.button | None = None
        self.empty_box: ui.element | None = None

    @staticmethod
    def _has_ended(run: AiRun) -> bool:
        """
        Check if a run has stopped its work, the page of its task shows the others.
        """
        return run.status not in ACTIVE_STATUSES

    def _find_task_name(self, run: AiRun) -> str:
        """
        Return the name of the task of a run, empty without one.
        """
        task: AiTask | None = self.service.task_by_id.get(run.task_id)

        return task.name if task else ''

    def _is_found(self, run: AiRun) -> bool:
        """
        Check if the search finds a run by any of its words.
        """
        if not self.search.strip():
            return True

        return self.is_text_found(
            ' '.join([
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
            ]),
        )

    def _list_runs(self) -> list[AiRun]:
        """
        Return the ended tries of the search, the newest first, runs of one start in their order.
        """
        newest_runs: list[AiRun] = self.service.keep_last_tries(
            self.service.run_by_id.values(),
        )
        runs_by_batch: dict[str, list[AiRun]] = {}
        for run in reversed(newest_runs):
            is_picked: bool = self.task_id in ('', run.task_id)
            if is_picked and self._has_ended(run) and self._is_found(run):
                runs_by_batch.setdefault(run.batch_id, []).append(run)

        runs: list[AiRun] = [
            run
            for batch_runs in reversed(runs_by_batch.values())
            for run in batch_runs
        ]

        # Another try belongs to an old start and has the time of its own in 'Started'.
        return sorted(
            runs,
            key=lambda run: run.created_at.replace(second=0, microsecond=0),
            reverse=True,
        )

    def _list_shown(self) -> list[AiRun]:
        """
        Return the runs of the search with the picked outcome.
        """
        return self.run_filter.list_picked(self._list_runs())

    def _list_picked(self) -> list[AiRun]:
        """
        Return the runs of the picked rows.
        """
        picked_ids: set[str] = set(self.list_selected_ids())

        return [run for run in self._list_shown() if run.run_id in picked_ids]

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

    @staticmethod
    def _has_values(run: AiRun) -> bool:
        """
        Check if the row of a run shows what it has found, a failure shows its reason.
        """
        return bool(run.result_by_name) and run.verdict is not Verdict.FAILED

    def _generate_columns(self) -> list[dict]:
        """
        Generate the columns, those of one task compare what its runs have found: price, delivery.
        """
        found_columns: list[dict] = self.values.generate('found')
        missing_names: set[str] = {'task', 'found'} if found_columns else {'remark'}
        if not self.has_remarks:
            missing_names.add('remark')
        columns: list[dict] = [
            column
            for column in say_columns(RESULT_COLUMNS)
            if column['name'] not in missing_names
        ]

        return [
            *columns[:2],
            *self.values.generate('given'),
            *found_columns,
            *columns[2:],
        ]

    def _generate_remark(self, run: AiRun) -> str:
        """
        Generate why a run has its outcome and which fields the AI has filled in by itself.
        """
        if not run.verdict:
            return '' if run.result_by_name else self.words.generate_text(run)

        remark: str = self.words.generate_reason(run)
        if remark in run.result_by_name.values():
            remark = ''
        if not run.own_answers:
            return remark

        answers: str = ', '.join(
            f'{value.field_name}: {value.text}'
            for value in run.own_answers
        )

        return Formatter.sentences([
            remark,
            say('Filled in by the AI itself: {answers}', answers=answers),
        ])

    def _generate_started(self, run: AiRun) -> str:
        """
        Generate when a run was started: '12 min ago', '1 Jan at 09:02'.
        """
        if utc_now() - run.created_at < timedelta(days=1):
            return self.formatter.ago(run.created_at)

        return Formatter.at(run.created_at)

    def _generate_row(self, run: AiRun) -> dict[str, object]:
        """
        Generate the cells of a run.
        """
        book: ValueBook = self.generate_book(run)
        used: str = ', '.join(
            f'{name}: {SECRET_DOTS if book.is_secret(name) else text}'
            for name, text in run.text_by_name.items()
        )
        found_texts: list[str] = [
            f'{name}: {text}'
            for name, text in run.result_by_name.items()
        ]
        outcome, look = self.words.describe(run)
        remark: str = self._generate_remark(run)
        has_found: bool = self._has_values(run)
        profile: Profile | None = self.store.profile_by_id.get(run.profile_id)

        return self.values.generate_cells(run) | {
            'run_id': run.run_id,
            'color': self.colors.determine_hex(profile) if profile else '',
            'outcome': outcome,
            'look': look,
            'verdict': run.verdict or '',
            'can_mark': bool(run.verdict) and run.task_id in self.service.task_by_id,
            'can_retry': self.service.can_try_again(run),
            'profile': run.profile_name,
            'profile_sort': self.formatter.sort_name(run.profile_name),
            'task': self._find_task_name(run) or run.entries[0].text,
            'task_text': run.entries[0].text,
            'found': ', '.join(found_texts) if has_found else remark,
            'found_full': '\n'.join([*found_texts, remark]),
            'found_look': 'bad' if run.verdict is Verdict.FAILED else '',
            'has_found': has_found,
            'remark': remark,
            'used': used,
            'cost': run.cost_usd,
            'cost_text': ModelField.format_cost(run.cost_usd) if run.cost_usd else '',
            'duration': run.duration_s,
            'duration_text': Formatter.clock(run.duration_s) if run.duration_s else '',
            'started_text': self._generate_started(run),
        }

    def _generate_total(self, runs: list[AiRun]) -> str:
        """
        Generate how often the shown runs were started and what the AI has cost.
        """
        if not runs:
            return ''

        start_count: int = len({run.batch_id for run in runs})
        cost_usd: float = self.service.calculate_cost(runs)
        if not cost_usd:
            return say('{count} starts', count=start_count)

        return say(
            '{count} starts, {cost} for the AI',
            count=start_count,
            cost=ModelField.format_cost(cost_usd),
        )

    def _generate_tasks(self) -> dict[str, str]:
        """
        Generate the choice of the tasks that have runs, without one that was deleted.
        """
        titles: dict[str, str] = {
            task.task_id: task.title
            for task in self.service.list_tasks()
            if any(map(self._has_ended, self.service.list_runs(task.task_id)))
        }
        if self.task_id not in titles:
            self.task_id = ''

        return {'': say('All tasks')} | titles

    def _fit_columns(self, runs: list[AiRun]):
        """
        Take the columns from the shown runs, those of several tasks have none in common.
        """
        self.values.clear()
        if len({run.task_id for run in runs}) == 1:
            found_names: list[str] = self.service.list_result_names(runs)
            self.values.fit(runs=runs, found_names=found_names)
        self.has_remarks = any(
            self._has_values(run) and self._generate_remark(run)
            for run in runs
        )
        columns: list[dict] = self._generate_columns()
        if columns != self.all_columns:
            self.all_columns = columns
            self._show_columns()

    def show_bulk_bar(self):
        """
        Show the actions on the picked runs, a success does not try again.
        """
        super().show_bulk_bar()
        picked_runs: list[AiRun] = self._list_picked()
        retry_count: int = sum(map(self.service.can_try_again, picked_runs))
        self.retry_button.set_text(say('Try {count} again', count=retry_count))
        self.retry_button.set_visibility(retry_count > 0)

    def refresh(self):
        """
        Show the runs of the filter and the search.
        """
        task_titles: dict[str, str] = self._generate_tasks()
        runs: list[AiRun] = self._list_runs()
        self.run_filter.show(runs)
        self.task_select.set_options(task_titles, value=self.task_id)
        shown_runs: list[AiRun] = self.run_filter.list_picked(runs)
        self._fit_columns(shown_runs)
        self.total_label.set_text(self._generate_total(shown_runs))
        self.export_button.set_text(say('Export {count}…', count=len(shown_runs)))
        self.export_button.set_visibility(bool(shown_runs))
        # Quasar sorts by 'started': the place in the list keeps the runs of a start in their order.
        self.show_rows([
            self._generate_row(run) | {'started': -index}
            for index, run in enumerate(shown_runs)
        ])
        has_runs: bool = any(
            map(self._has_ended, self.service.run_by_id.values()),
        )
        self.table.set_visibility(has_runs)
        self.words_row.set_visibility(has_runs)
        self.task_select.set_visibility(has_runs)
        self.search_input.set_visibility(has_runs)
        self.empty_box.set_visibility(not has_runs)

    def clear_filters(self):
        """
        Show the runs of every task again.
        """
        self.task_id = ''
        super().clear_filters()

    def read_place(self) -> PagePlace:
        """
        Return which runs the table shows and in which order.
        """
        return super().read_place() | PagePlace(task_id=self.task_id)

    def open_place(self, place: PagePlace):
        """
        Show the runs of a place in its order.
        """
        if place.get('task_id') in self.service.task_by_id:
            self.task_id = place['task_id']
        super().open_place(PagePlace(shown_filter='all') | place)

    def _pick_group(self):
        """
        Show the runs of the pressed word.
        """
        self._set_filter(self.filters.value)

    def _pick_task(self, event: ValueChangeEventArguments):
        """
        Show the runs of one task or of all.
        """
        # New titles of the tasks report the picked one again.
        if event.value != self.task_id:
            self.task_id = event.value
            self.refresh()

    def _mark(self, runs: list[AiRun], verdict: Verdict):
        """
        Keep the word of the person about the outcome of some runs.
        """
        for run in runs:
            has_task: bool = run.task_id in self.service.task_by_id
            if has_task and run.verdict not in (None, verdict):
                self.service.set_verdict(run=run, verdict=verdict)
        self.refresh()

    def _mark_picked(self, verdict: Verdict):
        """
        Keep the word of the person about the picked runs.
        """
        self._mark(runs=self._list_picked(), verdict=verdict)

    def _retry_picked(self):
        """
        Ask before the picked runs without a success try again.
        """
        runs: list[AiRun] = list(
            filter(self.service.can_try_again, self._list_picked()),
        )
        if runs:
            self.on_retry(runs)

    def _export(self, picked_runs: list[AiRun]):
        """
        Ask which fields of the runs go into a file.
        """
        ResultExport(
            service=self.service,
            runs=self._list_shown(),
            selected_runs=picked_runs,
            rows_hint=say(RESULT_ROWS_HINT),
        ).show()

    def _export_picked(self):
        """
        Ask which fields of the picked runs go into a file.
        """
        self._export(self._list_picked())

    async def _ask_delete(self, runs: list[AiRun]):
        """
        Ask before some runs go.
        """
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
        with self.table.parent_slot:
            ConfirmDialog.show(
                title=title,
                text=text,
                button_title=say('Delete'),
                on_confirm=partial(self.on_delete, runs),
            )

    async def _ask_delete_picked(self):
        """
        Ask before the picked runs go.
        """
        await self._ask_delete(self._list_picked())

    def _open(self, event: GenericEventArguments):
        """
        Open the run of a row.
        """
        run: AiRun | None = self.service.run_by_id.get(event.args['run_id'])
        if run:
            self.on_open(run)

    async def _act(self, event: GenericEventArguments):
        """
        Do what the menu of a row says: 'success', 'retry'.
        """
        run: AiRun | None = self.service.run_by_id.get(event.args['run_id'])
        action: str = event.args['name']
        if not run:
            return

        if action in VERDICT_MARK_TITLES:
            self._mark(runs=[run], verdict=Verdict(action))
        elif action == 'retry':
            self.on_retry([run])
        else:
            await self._ask_delete([run])

    def render_tools(self):
        """
        Add the choice of the task, the search and the button of the file to the header.
        """
        with ui.element('div').classes('result-tools') as self.tools_box:
            self.task_select = ui.select(
                {'': say('All tasks')},
                value='',
                on_change=self._pick_task,
            )
            self.task_select.props('outlined dense options-dense').classes('result-task')
            self.task_select.props['aria-label'] = say('Task')
            self.add_search(say('Search the results'))
            self.export_button = Buttons.primary(
                say('Export…'),
                on_click=partial(self._export, []),
            )

    def _add_bulk_bar(self):
        """
        Add the bar of actions on the picked runs.
        """
        more_place: ui.element = self.add_bulk_bar([
            (say('Export…'), self._export_picked),
        ])
        with more_place.classes('bulk-more'):
            with Buttons.quiet(say('Mark as…')), ui.menu():
                for verdict, title in say_titles(VERDICT_MARK_TITLES).items():
                    ui.menu_item(
                        title,
                        on_click=partial(self._mark_picked, Verdict(verdict)),
                    )
            self.retry_button = Buttons.quiet('', on_click=self._retry_picked)
            delete_button: ui.button = Buttons.quiet(
                say('Delete…'),
                on_click=self._ask_delete_picked,
            )
            delete_button.classes('bad')

    def render(self):
        """
        Add the words that filter, the table and the bar of the picked rows.
        """
        with ui.element('div').classes('page-words') as self.words_row:
            self.run_filter.render()
            self.total_label = ui.label().classes('hint result-total')
        self.add_table(columns=RESULT_COLUMNS, slot_by_column={})
        self.table.classes('results')
        self.table.add_slot('body', say_template(RESULT_BODY_SLOT))
        self.table.on('open', self._open, args=['run_id'])
        self.table.on('act', self._act, args=['run_id', 'name'])
        with (
            ui.element('div').classes('page-body') as self.empty_box,
            PageParts.add_empty(
                title=say('No results yet'),
                text=say('What the AI finds comes here as soon as a run ends.'),
            ),
            ui.element('div').classes('sheet-line'),
        ):
            Buttons.primary(say('Start from an example'), on_click=self.on_example)
        self._add_bulk_bar()
