from collections import defaultdict
from collections.abc import Callable
from datetime import datetime, timedelta

from nicegui import ui
from nicegui.events import GenericEventArguments, ValueChangeEventArguments

from antidetect.ai.service import AiService
from antidetect.ai.structures import AiRun, AiTask, Verdict
from antidetect.gui.ai_settings import ModelField
from antidetect.gui.constants import RUN_RANK_BY_GROUP, TASK_FILTER_TITLES
from antidetect.gui.failure_reasons import FailureReasons
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import (
    say,
    say_columns,
    say_finished,
    say_template,
    say_titles,
)
from antidetect.gui.run_pictures import RunPictures
from antidetect.gui.run_words import RunWords
from antidetect.gui.slots import (
    TABLE_PAGE_SIZE,
    TABLE_PROPS,
    TASK_BODY_SLOT,
    TASK_COLUMNS,
)
from antidetect.gui.structures import FailureGroup, PagePlace
from antidetect.gui.table_columns import ColumnBook, TableColumns
from antidetect.gui.table_page import TablePage
from antidetect.gui.widgets import Buttons, PageParts, Segments
from antidetect.structures import utc_now


class TaskList:
    """
    Table of the tasks with their last start, their next one and the cost.
    """

    def __init__(
        self,
        service: AiService,
        column_book: ColumnBook,
        on_open: Callable[[str], object],
        on_example: Callable[[], object],
        handler_by_action: dict[str, Callable[[str], object]],
    ):
        self.service: AiService = service
        self.on_open: Callable[[str], object] = on_open
        self.on_example: Callable[[], object] = on_example
        self.handler_by_action: dict[
            str,
            Callable[[str], object],
        ] = handler_by_action
        self.words: RunWords = RunWords(service)
        self.reasons: FailureReasons = FailureReasons(self.words)
        self.formatter: Formatter = Formatter()
        self.columns: TableColumns = TableColumns(
            name='tasks',
            book=column_book,
            on_choose=self._show_columns,
        )
        self.search: str = ''
        self.unfiltered_count: int = 12
        self.prompt_limit: int = 240
        self.has_pictures: bool = True
        self.filter: Segments = Segments(
            titles=say_titles(TASK_FILTER_TITLES),
            on_pick=self._pick,
            label=say('Filter'),
            is_plain=True,
        )
        self.search_input: ui.input | None = None
        self.asking_label: ui.label | None = None
        self.next_label: ui.label | None = None
        self.month_label: ui.label | None = None
        self.filter_box: ui.element | None = None
        self.table: ui.table | None = None
        self.empty_label: ui.label | None = None

    def _find_picture(self, runs: list[AiRun]) -> str:
        """
        Return the address of the last page of the run that needs a look first.
        """
        ranked_runs: list[AiRun] = sorted(
            runs,
            key=lambda run: RUN_RANK_BY_GROUP[self.words.determine_group(run)],
        )
        for run in ranked_runs:
            name: str | None = RunPictures.find_last(run)
            if name:
                return RunPictures.generate_url(run=run, name=name)

        return ''

    def _describe_work(self, runs: list[AiRun]) -> dict[str, object]:
        """
        Return how a start goes: '1 needs you', '5 of 12 done, 3 work, 3 wait'.
        """
        count_by_group: dict[str, int] = self.words.count(runs)
        now, look = self.words.describe(runs[0])
        detail: str = self.words.generate_text(runs[0])
        has_working: bool = bool(
            count_by_group['working'] or count_by_group['asking'],
        )
        is_stopped: bool = not has_working and any(
            map(self.service.is_start_stopped, runs),
        )
        if is_stopped:
            now, look = say('Waits for your word'), 'warn'
        if len(runs) > 1:
            now = now if is_stopped else say('Working')
            if count_by_group['asking']:
                now = Formatter.upper_start(
                    say('{count} need you', count=count_by_group['asking']),
                )
            detail = Formatter.join(filter(None, [
                self.words.generate_progress(runs),
                self.words.generate_work(runs),
            ]))

        return {
            'now': now,
            'look': 'warn' if count_by_group['asking'] else look if look == 'warn' else 'go',
            'is_working': not count_by_group['asking'] and not is_stopped,
            'detail': detail,
        }

    def _describe_end(self, runs: list[AiRun]) -> dict[str, object]:
        """
        Return how a start has ended: '2 failed, 18 success', '2 h ago: “The site wants a code”'.
        """
        now, look = self.words.describe(runs[0])
        outcomes: str = ''
        if len(runs) > 1:
            now = self.words.generate_outcomes(runs, most_count=2)
            outcomes = self.words.generate_outcomes(runs)
            look = self.words.determine_look(runs)
        ago: str = self.formatter.ago(self.words.find_end(runs))
        detail: str = say(
            '{moment}, took {length}',
            moment=ago,
            length=Formatter.lower_start(
                self.formatter.duration(self.words.measure_work(runs)),
            ),
        )
        groups: list[FailureGroup] = (
            self.reasons.group(runs)
            or self.reasons.group(runs, verdict=Verdict.UNCLEAR)
        )
        if groups and groups[0].text:
            detail = say('{moment}: “{text}”', moment=ago, text=groups[0].text)
        waiting_count: int = len(self.service.list_waiting_rows(runs[0]))
        if waiting_count:
            detail = say('{count} more wait for your word', count=waiting_count)

        return {
            'now': now,
            'look': look,
            'is_working': False,
            'outcomes': outcomes if outcomes != now else '',
            'detail': detail,
        }

    def _describe_plan(self, task: AiTask) -> dict[str, str | None]:
        """
        Return when a task starts by itself, the missed start comes before the next one.
        """
        days: str = ''
        if task.plan.is_set:
            days = self.formatter.plan_days(task.plan)
            days = days or self.formatter.plan(task.plan)
        if task.planned.missed_at:
            return {
                'next': say('Missed'),
                'next_look': 'warn',
                'plan': Formatter.upper_start(
                    self.formatter.at(task.planned.missed_at),
                ),
            }

        if not task.plan.is_on:
            return {
                'next': say('Schedule off') if task.plan.is_set else say('By hand'),
                'next_look': 'muted',
                'plan': days,
            }

        next_start: str = days
        if task.planned.next_at:
            next_start = Formatter.upper_start(
                self.formatter.at(task.planned.next_at),
            )
        else:
            days = ''
        refusal: str = self.service.find_refusal(task)

        return {
            'next': next_start,
            'next_look': 'warn' if refusal else '',
            'plan': say('would not start') if refusal else days,
            'plan_reason': say(
                'It could not start now: {reason}.',
                reason=say_finished(refusal),
            ) if refusal else None,
        }

    def _generate_menu(
        self,
        task: AiTask,
        has_runs: bool,
    ) -> list[dict[str, str]]:
        """
        Generate the actions of a task, an empty one is a line between them.
        """
        row_count: int = len(task.row_ids)
        items: list[tuple[str, str]] = [('edit', say('Edit task'))]
        items.append((
            'start',
            say('Start {count} runs', count=row_count) if row_count > 1 else say('Start'),
        ))
        if row_count > 1:
            items.append(('trial', say('Try one first')))
        if task.plan.is_set:
            items.append((
                'plan',
                say('Turn the schedule off') if task.plan.is_on else say('Turn the schedule on'),
            ))
        if has_runs:
            items += [
                ('starts', say('Earlier starts…')),
                ('results', say('Results')),
            ]
        items += [
            ('', ''),
            ('share', say('Share…')),
            ('script', say('Start from a script…')),
            ('', ''),
            ('delete', say('Delete the task…')),
        ]

        return [{'name': name, 'title': title} for name, title in items]

    def _choose_button(self, runs: list[AiRun]) -> tuple[str, str]:
        """
        Choose the one button of a task by its last start.
        """
        asking_runs: list[AiRun] = [run for run in runs if run.needs_person]
        if asking_runs and all(run.is_page_taken for run in asking_runs):
            return 'give_back', say('Give back')

        if asking_runs:
            return 'answer', say('Answer')

        if any(map(self.words.is_working, runs)):
            return 'watch', say('Watch')

        waiting_ids: list[str] = []
        if runs:
            waiting_ids = self.service.list_waiting_rows(runs[0])
        if waiting_ids:
            return 'others', say('Start {count}', count=len(waiting_ids))

        return 'start', say('Start')

    def _generate_button_hint(self, runs: list[AiRun]) -> str:
        """
        Generate the whole words of a short button: 'Start the other 29' for 'Start 29'.
        """
        return say(
            'Start the other {count}',
            count=len(self.service.list_waiting_rows(runs[0])),
        )

    def _rank(self, runs: list[AiRun]) -> int:
        """
        Return the place of a task, one that waits for the person or has failed stands higher.
        """
        groups: set[str] = set(map(self.words.determine_group, runs))
        if 'asking' in groups:
            return 0

        if any(map(self.words.is_working, runs)):
            return 1

        return 2 if Verdict.FAILED.value in groups else 3

    def _generate_row(
        self,
        task: AiTask,
        runs: list[AiRun],
        cost_usd: float,
    ) -> dict[str, object]:
        """
        Generate the cells of a task.
        """
        is_working: bool = any(map(self.words.is_working, runs))
        state: dict[str, object] = {
            'now': say('Not started yet'),
            'look': 'muted',
            'is_working': False,
            'detail': '',
        }
        if is_working:
            state = self._describe_work(runs)
        elif runs:
            state = self._describe_end(runs)
        button, button_title = self._choose_button(runs)
        run_cost: str = ''
        if cost_usd and len(runs) > 1 and not is_working:
            run_cost = say(
                '{cost} a run',
                cost=ModelField.format_cost(cost_usd / len(runs)),
            )

        return state | self._describe_plan(task) | {
            'task_id': task.task_id,
            'picture': self._find_picture(runs),
            'title': Formatter.cut(text=task.title, limit=self.prompt_limit),
            'prompt': task.prompt if task.name else '',
            'prompt_start': Formatter.cut(
                text=task.prompt if task.name else '',
                limit=self.prompt_limit,
            ),
            'cost': ModelField.format_cost(cost_usd) if cost_usd else '',
            'run_cost': run_cost,
            'button': button,
            'button_title': button_title,
            'button_hint': self._generate_button_hint(runs) if button == 'others' else None,
            'menu': self._generate_menu(task=task, has_runs=bool(runs)),
        }

    def _is_picked(self, task: AiTask, runs: list[AiRun]) -> bool:
        """
        Check if a task belongs to the pressed word above the table.
        """
        groups: set[str] = set(map(self.words.determine_group, runs))
        is_working: bool = any(map(self.words.is_working, runs))

        return {
            'all': True,
            'asking': 'asking' in groups,
            'working': is_working,
            'failed': not is_working and Verdict.FAILED.value in groups,
            'planned': task.plan.is_on,
        }[self.filter.value]

    def _show_facts(self, tasks: list[AiTask]):
        """
        Show who waits for the person, the next start and what a month has cost.
        """
        asking_count: int = self.service.count_asking()
        self.asking_label.set_text(
            say('{count} runs need you', count=asking_count) if asking_count else '',
        )
        next_starts: list[datetime] = [
            task.planned.next_at
            for task in tasks
            if task.planned.next_at
        ]
        self.next_label.set_text(
            say('Next start {moment}', moment=self.formatter.at(min(next_starts)))
            if next_starts
            else '',
        )
        month_ago: datetime = utc_now() - timedelta(days=30)
        month_runs: list[AiRun] = [
            run
            for run in self.service.run_by_id.values()
            if run.created_at > month_ago
        ]
        month_text: str = ''
        cost_usd: float = sum(run.cost_usd for run in month_runs)
        if month_runs:
            month_text = say('{count} runs in 30 days', count=len(month_runs))
        if cost_usd:
            month_text = say(
                '{count} runs in 30 days for {cost}',
                count=len(month_runs),
                cost=ModelField.format_cost(cost_usd),
            )
        self.month_label.set_text(month_text)

    def _show_columns(self):
        """
        Show the columns that the person wants to see, pictures once a task has one.
        """
        columns: list[dict] = say_columns(TASK_COLUMNS)
        self.table.columns = self.columns.arrange(
            columns if self.has_pictures else columns[1:],
        )

    def show(self):
        """
        Show the tasks of the search, those that need a look first and then the last used.
        """
        runs_by_task: dict[str, list[AiRun]] = self.service.group_last_runs()
        tasks: list[AiTask] = sorted(
            self.service.list_tasks(),
            key=lambda task: self._rank(runs_by_task.get(task.task_id, [])),
        )
        self._show_facts(tasks)
        is_long: bool = len(tasks) > self.unfiltered_count
        self.filter_box.set_visibility(is_long)
        if not is_long and self.filter.value != 'all':
            self.filter.press('all')
        # A run in the file of an older version has batch_id ''.
        cost_by_batch: defaultdict[tuple[str, str], float] = defaultdict(float)
        for run in self.service.run_by_id.values():
            cost_by_batch[run.task_id, run.batch_id] += run.cost_usd
        rows: list[dict[str, object]] = []
        for task in tasks:
            runs: list[AiRun] = runs_by_task.get(task.task_id, [])
            is_found: bool = self.search in f'{task.name} {task.prompt}'.casefold()
            if not is_found or not self._is_picked(task=task, runs=runs):
                continue

            batch_id: str = runs[0].batch_id if runs else ''
            rows.append(self._generate_row(
                task=task,
                runs=runs,
                cost_usd=cost_by_batch[task.task_id, batch_id],
            ))
        self.table.set_visibility(bool(rows))
        self.empty_label.set_visibility(not rows)
        has_pictures: bool = any(row['picture'] for row in rows)
        if rows and has_pictures is not self.has_pictures:
            self.has_pictures = has_pictures
            self._show_columns()
        # Chrome takes the focus of the keyboard away from a row that is drawn again.
        if rows != self.table.rows:
            self.table.rows = rows
            TablePage.show_page_buttons(self.table)

    def _pick(self, _name: str):
        """
        Show the tasks of another word.
        """
        self.show()

    def _set_search(self, event: ValueChangeEventArguments):
        """
        Show the tasks with some words.
        """
        self.search = (event.value or '').strip().casefold()
        self.show()

    def read_place(self) -> PagePlace:
        """
        Return which tasks the table shows.
        """
        return PagePlace(
            search=self.search_input.value or '',
            shown_filter=self.filter.value,
        )

    def open_place(self, place: PagePlace):
        """
        Show the tasks of a place.
        """
        self.search_input.set_value(place.get('search', ''))
        group: str = place.get('shown_filter', 'all')
        if group in TASK_FILTER_TITLES:
            self.filter.press(group)
        self.show()

    def _open(self, event: GenericEventArguments):
        """
        Open the task of a row.
        """
        if event.args['task_id'] in self.service.task_by_id:
            self.on_open(event.args['task_id'])

    def _act(self, event: GenericEventArguments):
        """
        Do what a button or the menu of a row says.
        """
        if event.args['task_id'] in self.service.task_by_id:
            return self.handler_by_action[event.args['name']](event.args['task_id'])

        return None

    def render_search(self):
        """
        Add the search field to the header of the page.
        """
        self.search_input = PageParts.add_search(
            label=say('Search the tasks'),
            on_change=self._set_search,
        )

    def render(self):
        """
        Add the facts and the table to the current container.
        """
        with ui.element('div').classes('page-state'):
            self.asking_label = ui.label().classes('warn')
            self.next_label = ui.label()
            self.month_label = ui.label()
        with ui.element('div').classes('page-words') as self.filter_box:
            self.filter.render('all')
        self.has_pictures = True
        self.table = ui.table(
            columns=self.columns.arrange(say_columns(TASK_COLUMNS)),
            rows=[],
            row_key='task_id',
            pagination={'rowsPerPage': TABLE_PAGE_SIZE},
        )
        self.table.props(TABLE_PROPS).classes('ledger task-table')
        self.table.add_slot('body', say_template(TASK_BODY_SLOT))
        self.table.on('open', self._open, args=['task_id'])
        self.table.on('act', self._act, args=['task_id', 'name'])
        self.columns.attach(
            table=self.table,
            columns=say_columns(TASK_COLUMNS)[1:],
        )
        self.empty_label = ui.label(say('Nothing found.')).classes('empty muted')
        with ui.element('div').classes('task-more'):
            Buttons.link(say('Start from an example'), on_click=self.on_example)
            ui.label(
                say('Read a page, compare prices, create an account, fill in a form from a table'),
            ).classes('hint cut')
