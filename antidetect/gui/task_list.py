from collections.abc import Callable
from functools import partial

from nicegui import ui
from nicegui.events import ValueChangeEventArguments

from antidetect.ai.service import AiService
from antidetect.ai.structures import AiRun, AiTask
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say
from antidetect.gui.run_words import RunWords
from antidetect.gui.structures import TaskLine


class TaskList:
    """
    Tasks with the outcome of their last start, the last used first.
    """

    def __init__(self, service: AiService, on_open: Callable[[str], object]):
        self.service: AiService = service
        self.on_open: Callable[[str], object] = on_open
        self.words: RunWords = RunWords(service)
        self.formatter: Formatter = Formatter()
        self.search: str = ''
        self.unsearched_count: int = 7
        self.line_limit: int = 100
        self.task_id: str | None = None
        self.lines: list[TaskLine] | None = None
        self.search_input: ui.input | None = None
        self.box: ui.element | None = None

    def _generate_plan_text(self, task: AiTask) -> str:
        """
        Generate the next start by the plan or the missed one: 'Starts tomorrow at 09:00'.
        """
        if task.planned.missed_at:
            return say(
                'Did not start {moment}',
                moment=self.formatter.at(task.planned.missed_at),
            )

        if task.planned.next_at:
            return say('Starts {moment}', moment=self.formatter.at(task.planned.next_at))

        return ''

    def _describe_runs(self, runs: list[AiRun]) -> tuple[str, str]:
        """
        Return how a start goes with its colour: '5 of 30 done · 4 min ago', 'Success · 5 min ago'.
        """
        looks: set[str] = {self.words.describe(run)[1] for run in runs}
        look: str = 'muted'
        for worst in ('warn', 'bad', 'ok'):
            if worst in looks:
                look = worst
                break

        text: str = self.words.generate_counts(runs)
        if len(runs) == 1:
            text = self.words.describe(runs[0])[0]
        waiting_count: int = len(self.service.list_waiting_rows(runs[0]))
        if waiting_count:
            text = f'{text} · {say("{count} more wait", count=waiting_count)}'

        return f'{text} · {self.formatter.ago(runs[0].created_at)}', look

    def _generate_line(self, task: AiTask, runs: list[AiRun]) -> TaskLine:
        """
        Generate the line of a task.
        """
        text, look = self._describe_runs(runs) if runs else (say('Not started'), '')

        return TaskLine(
            task_id=task.task_id,
            title=task.title,
            text=text,
            look=look,
            plan_text=self._generate_plan_text(task),
            is_missed=task.planned.missed_at is not None,
        )

    def _show_lines(self):
        """
        Show a button for each found task.
        """
        self.box.clear()
        with self.box:
            for line in self.lines[:self.line_limit]:
                item: ui.element = ui.element('button').classes('task-item')
                item.on('click', partial(self.on_open, line.task_id))
                if line.task_id == self.task_id:
                    item.classes('active')
                with item:
                    ui.label(line.title).classes('cut').props['title'] = line.title
                    ui.label(line.text).classes(f'hint {line.look}')
                    ui.label(line.plan_text).classes('hint warn' if line.is_missed else 'hint')
            hidden_count: int = len(self.lines) - self.line_limit
            if hidden_count > 0:
                ui.label(
                    say('{count} more: search for them.', count=hidden_count),
                ).classes('hint')
            if not self.lines:
                empty_text: str = (
                    say('Nothing found.')
                    if self.search
                    else say('Your tasks stay here.')
                )
                ui.label(empty_text).classes('hint')

    def show(self, task_id: str | None):
        """
        Show the tasks of the search and mark the open one.
        """
        tasks: list[AiTask] = self.service.list_tasks()
        is_long: bool = len(tasks) > self.unsearched_count
        self.search_input.set_visibility(is_long or bool(self.search))
        runs_by_task: dict[str, list[AiRun]] = self.service.group_last_runs()
        lines: list[TaskLine] = [
            self._generate_line(
                task=task,
                runs=runs_by_task.get(task.task_id, []),
            )
            for task in tasks
            if self.search in f'{task.name} {task.prompt}'.casefold()
        ]
        # Chrome takes the focus of the keyboard away from a button that is drawn again.
        if (task_id, lines) == (self.task_id, self.lines):
            return

        self.task_id = task_id
        self.lines = lines
        self._show_lines()

    def _set_search(self, event: ValueChangeEventArguments):
        """
        Show the tasks with some words.
        """
        self.search = (event.value or '').strip().casefold()
        self.show(self.task_id)

    def render(self):
        """
        Add the list to the current container.
        """
        self.lines = None
        with ui.element('div').classes('task-side'):
            self.search_input = ui.input(
                placeholder=say('Search'),
                on_change=self._set_search,
            )
            self.search_input.props('outlined dense clearable debounce=200')
            self.search_input.props['aria-label'] = say('Search the tasks')
            self.box = ui.element('div').classes('task-list')
