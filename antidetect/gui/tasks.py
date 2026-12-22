from collections import Counter
from functools import partial

from nicegui import ui
from nicegui.events import ValueChangeEventArguments

from antidetect.ai.constants import ACTIVE_STATUSES
from antidetect.ai.service import AiService, AiUnavailableError
from antidetect.ai.structures import AiRun, AiTask, Verdict
from antidetect.gui.ai_settings import ModelField
from antidetect.gui.constants import (
    AUTOMATION_TAB_TITLES,
    REFRESH_INTERVAL_S,
    RUN_LOOK_BY_STATUS,
    RUN_TITLE_BY_STATUS,
)
from antidetect.gui.experience import ExperienceView
from antidetect.gui.formatter import Formatter
from antidetect.gui.run_results import RunResults
from antidetect.gui.run_view import RunView
from antidetect.gui.state import GuiState
from antidetect.gui.task_form import TaskForm
from antidetect.gui.value_lists import ValueListsView
from antidetect.gui.widgets import Buttons, ConfirmDialog, PropertySheet, Segments, Toast
from antidetect.structures import AiSource


class TasksPage:
    """
    AI automation: tasks with their runs, results, lists of values and experience.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state
        self.service: AiService = state.ai
        self.formatter: Formatter = Formatter()
        self.form: TaskForm = TaskForm(state=state, on_new_list=self._create_list)
        self.run_view: RunView = RunView(self.service)
        self.results: RunResults = RunResults(service=self.service, on_open=self._open_result)
        self.lists: ValueListsView = ValueListsView(self.service)
        self.experience: ExperienceView = ExperienceView(
            service=self.service,
            store=state.manager.store,
        )
        self.tabs: Segments = Segments(
            titles=AUTOMATION_TAB_TITLES,
            on_pick=self._show_tab,
            label='AI automation',
        )
        self.box_by_tab: dict[str, ui.element] = {}
        self.task_id: str | None = None
        self.run_id: str | None = None
        self.shown_version: int = -1
        self.list_box: ui.element | None = None
        self.view_box: ui.element | None = None
        self.status_label: ui.label | None = None
        self.stop_button: ui.button | None = None
        self.stop_all_button: ui.button | None = None
        self.repeat_button: ui.button | None = None
        self.source_select: ui.select | None = None
        self.run_select: ui.select | None = None

    def _find_run(self) -> AiRun | None:
        """
        Return the shown run.
        """
        return self.service.run_by_id.get(self.run_id) if self.run_id else None

    def _describe_run(self, run: AiRun) -> str:
        """
        Return the state of a run: 'Done · 11 AI answers · $0.004 · 1m'.
        """
        parts: list[str] = [RUN_TITLE_BY_STATUS[run.status]]
        if run.turn_count:
            parts.append(f'{run.turn_count} AI answers')
        if run.recalled_count:
            parts.append(f'{run.recalled_count} from memory')
        if run.cost_usd:
            parts.append(ModelField.format_cost(run.cost_usd))
        if run.duration_s:
            parts.append(f'{run.duration_s:.0f} s')

        return ' · '.join(parts)

    def _show_list(self):
        """
        Show the tasks, the last used first.
        """
        self.list_box.clear()
        with self.list_box:
            for task in self.service.list_tasks():
                runs: list[AiRun] = self.service.list_runs(task.task_id)
                item: ui.element = ui.element('button').classes('task-item')
                item.on('click', partial(self.open_task, task.task_id))
                if task.task_id == self.task_id:
                    item.classes('active')
                with item:
                    ui.label(task.prompt).classes('cut')
                    if runs:
                        self._add_batch_line(runs[0])
                    else:
                        ui.label('Not started').classes('hint')

    def _add_batch_line(self, run: AiRun):
        """
        Add how the runs of the last start go: '2 need you · 3 working', 'Success · 5 min ago'.
        """
        runs: list[AiRun] = self.service.list_batch(run)
        counts: Counter[str] = Counter(RunResults.describe(run)[0] for run in runs)
        look_by_title: dict[str, str] = dict(RunResults.describe(run) for run in runs)
        look: str = 'muted'
        for worst in ('warn', 'bad', 'ok'):
            if worst in look_by_title.values():
                look = worst
                break

        text: str = ' · '.join(
            f'{count} {title.lower() if count == 1 else title.lower().replace("needs", "need")}'
            for title, count in counts.items()
        )
        if len(runs) == 1:
            text = next(iter(counts))
        ui.label(f'{text} · {self.formatter.ago(run.created_at)}').classes(f'hint {look}')

    async def _start(self):
        """
        Start the task of the form in its profiles.
        """
        # A second click while the profiles are created would start the task twice.
        self.form.start_button.props('loading')
        try:
            runs: list[AiRun] = await self.service.start(self.form.task)

        except AiUnavailableError as error:
            Toast.error(str(error))
            return

        finally:
            self.form.start_button.props(remove='loading')

        self.state.mark_changed()
        self.open_task(task_id=self.form.task.task_id, run_id=runs[0].run_id)

    def _say(self, text_input: ui.textarea):
        """
        Send the words of the person to the shown run.
        """
        run: AiRun | None = self._find_run()
        text: str = (text_input.value or '').strip()
        if not run or not text:
            return

        source: AiSource | None = self.service.find_source(self.source_select.value or '')
        try:
            self.service.say(
                run=run,
                text=text,
                source_id=source.source_id if source else '',
                model=source.model if source and source.source_id != run.source_id else run.model,
            )

        except AiUnavailableError as error:
            Toast.error(str(error))
            return

        text_input.set_value('')

    async def _stop(self):
        """
        Stop the shown run.
        """
        run: AiRun | None = self._find_run()
        if run:
            await self.service.stop(run)

    async def _delete(self, task_id: str):
        """
        Delete a task and open the form of a new one.
        """
        # The form of a deleted task would save it again.
        self.form.task = AiTask()
        await self.service.delete_task(task_id)
        self.open_form(self.form.generate_task())

    def _ask_delete(self, task: AiTask):
        """
        Ask before a task goes with its history.
        """
        ConfirmDialog.show(
            title='Delete this task?',
            text='Its runs, results, screenshots and notes go too. The profiles stay.',
            button_title='Delete',
            on_confirm=partial(self._delete, task.task_id),
        )

    async def _stop_all(self):
        """
        Stop all runs that were started together with the shown one.
        """
        run: AiRun | None = self._find_run()
        if run:
            await self.service.stop_batch(run)

    async def _delete_run(self):
        """
        Delete the shown run and show the one before it.
        """
        run: AiRun | None = self._find_run()
        if run:
            await self.service.delete_run(run)
            self.open_task(run.task_id)

    def _list_unsuccessful(self, run: AiRun) -> list[AiRun]:
        """
        Return the runs of one start that did not succeed.
        """
        return [
            other
            for other in self.service.list_batch(run)
            if other.status not in ACTIVE_STATUSES and other.verdict is not Verdict.SUCCESS
        ]

    def _repeat_unsuccessful(self):
        """
        Open the form for the runs that did not succeed, in as many new profiles or in their own.
        """
        run: AiRun | None = self._find_run()
        if not run:
            return

        runs: list[AiRun] = self._list_unsuccessful(run)
        task: AiTask = self.service.task_by_id[run.task_id].model_copy(deep=True)
        if task.uses_new_profiles:
            task.new_profiles.count = len(runs)
        else:
            task.profile_ids = [other.profile_id for other in runs]
        self.open_form(task)

    def _save_notes(self, task_id: str, event: ValueChangeEventArguments):
        """
        Save the notes that the person has changed.
        """
        task: AiTask = self.service.task_by_id[task_id]
        task.notes = event.value or ''
        self.service.save_task(task)

    def _add_notes(self, task: AiTask):
        """
        Add the notes of earlier runs, the person can correct them.
        """
        toggle_box: ui.element = ui.element('div')
        with ui.element('div').classes('sheet') as notes_sheet:
            notes_input: ui.textarea = ui.textarea(
                value=task.notes,
                on_change=partial(self._save_notes, task.task_id),
            )
            notes_input.props('outlined dense autogrow debounce=700').classes('w-full')
            PropertySheet.name_control(notes_input, 'What the AI remembers')
        with toggle_box:
            PropertySheet.add_toggle('What the AI remembers', sheet=notes_sheet)

    def _save_form(self):
        """
        Save the open form, a task that was not started stays in the list too.
        """
        if self.run_id:
            return

        self.form.save()
        if self.form.task.task_id in self.service.task_by_id:
            self.task_id = self.form.task.task_id

    def open_form(self, task: AiTask):
        """
        Show the fields of a new task or of a repeat.
        """
        self._save_form()
        is_repeat: bool = task.task_id in self.service.task_by_id
        self.task_id = task.task_id if is_repeat else None
        self.run_id = None
        self.status_label = None
        self.view_box.clear()
        with self.view_box, ui.element('div').classes('task-form'):
            with ui.element('div').classes('task-fields'):
                self.form.render(task=task.model_copy(deep=True), on_start=self._start)
            if task.notes:
                self._add_notes(task)
        self._show_list()

    def _generate_run_titles(self, runs: list[AiRun]) -> dict[str, str]:
        """
        Generate the choice of a run: 'Ann · Needs you · 5 min ago'.
        """
        return {
            run.run_id: ' · '.join([
                run.profile_name,
                RunResults.describe(run)[0],
                self.formatter.ago(run.created_at),
            ])
            for run in runs
        }

    def _add_run_bar(self, task: AiTask, runs: list[AiRun]):
        """
        Add the choice of the run with its state and its buttons.
        """
        with ui.element('div').classes('run-bar'):
            self.run_select = ui.select(
                self._generate_run_titles(runs),
                value=self.run_id,
                on_change=partial(self._pick_run, task.task_id),
            )
            self.run_select.props('outlined dense options-dense').classes('run-pick')
            PropertySheet.name_control(self.run_select, 'Run')
            self.status_label = ui.label()
            ui.element('div').classes('space')
            self.stop_button = Buttons.default('Stop', on_click=self._stop)
            self.stop_all_button = Buttons.default('Stop all', on_click=self._stop_all)
            self.repeat_button = Buttons.default('', on_click=self._repeat_unsuccessful)
            Buttons.default('Repeat…', on_click=partial(self._open_repeat, task.task_id))
            with Buttons.icon(icon='delete', label='Delete', on_click=None), ui.menu():
                ui.menu_item('Delete this run', on_click=self._delete_run)
                ui.menu_item('Delete the task…', on_click=partial(self._ask_delete, task))

    def _open_repeat(self, task_id: str):
        """
        Open the form of a task that has runs.
        """
        self.open_form(self.service.task_by_id[task_id])

    def _pick_run(self, task_id: str, event: ValueChangeEventArguments):
        """
        Show another run of a task.
        """
        # New titles of the runs report the shown one again.
        if event.value and event.value != self.run_id:
            self.open_task(task_id=task_id, run_id=event.value)

    def _add_message_line(self, run: AiRun):
        """
        Add the field for the words of the person, an ended run can go on with another AI.
        """
        source_titles: dict[str, str] = {
            source.source_id: source.name
            for source in self.state.manager.store.settings.ai_sources
        }
        source_id: str | None = next(iter(source_titles), None)
        if run.source_id in source_titles:
            source_id = run.source_id
        with ui.element('div').classes('run-say'):
            text_input: ui.textarea = ui.textarea(placeholder='Answer, or say what to do next')
            text_input.props('outlined dense autogrow')
            PropertySheet.name_control(text_input, 'Message to the AI')
            self.source_select = ui.select(source_titles, value=source_id)
            self.source_select.props('outlined dense options-dense').classes('say-source')
            PropertySheet.name_control(self.source_select, 'AI that goes on')
            Buttons.primary('Send', on_click=partial(self._say, text_input))

    def open_task(self, task_id: str, run_id: str | None = None):
        """
        Show a run of a task, the newest one by default.
        """
        runs: list[AiRun] = self.service.list_runs(task_id)
        task: AiTask = self.service.task_by_id[task_id]
        if not runs:
            self.open_form(task)
            return

        self._save_form()
        self.task_id = task_id
        self.run_id = run_id or runs[0].run_id
        self.view_box.clear()
        with self.view_box:
            self._add_run_bar(task=task, runs=runs)
            self.run_view.render()
            self._add_message_line(self._find_run())
        self.shown_version = -1
        self._refresh()

    def _show_buttons(self, run: AiRun):
        """
        Show the buttons that fit the state of a run and of those started with it.
        """
        batch: list[AiRun] = self.service.list_batch(run)
        active_count: int = sum(other.status in ACTIVE_STATUSES for other in batch)
        unsuccessful_count: int = len(self._list_unsuccessful(run))
        self.stop_button.set_visibility(run.status in ACTIVE_STATUSES)
        self.stop_all_button.set_visibility(active_count > 1)
        self.repeat_button.set_visibility(
            not active_count and 0 < unsuccessful_count < len(batch),
        )
        self.repeat_button.set_text(f'Repeat {unsuccessful_count} unsuccessful…')
        sources: list[AiSource] = self.state.manager.store.settings.ai_sources
        is_choice: bool = len(sources) > 1 or not self.service.find_source(run.source_id)
        self.source_select.set_visibility(is_choice and run.status not in ACTIVE_STATUSES)

    def _refresh(self):
        """
        Show what has changed since the last look.
        """
        self._save_form()
        if self.shown_version == self.service.version:
            return

        self.shown_version = self.service.version
        self.refresh_tab()
        self._show_list()
        run: AiRun | None = self._find_run()
        if not run or not self.status_label:
            return

        self.run_view.show(run)
        self.status_label.set_text(self._describe_run(run))
        self.status_label.classes(replace=f'cut {RUN_LOOK_BY_STATUS[run.status]}')
        self.run_select.set_options(
            self._generate_run_titles(self.service.list_runs(run.task_id)),
            value=run.run_id,
        )
        self._show_buttons(run)

    def refresh_tab(self):
        """
        Show what runs and other programs have changed in the open tab.
        """
        if self.tabs.value == 'results':
            self.results.refresh()
        elif self.tabs.value == 'lists':
            self.lists.refresh()
        elif self.tabs.value == 'experience':
            self.experience.refresh()
        elif not self.run_id:
            self.form.values.refresh()

    def _show_tab(self, tab: str):
        """
        Show one tab of the page.
        """
        for name, box in self.box_by_tab.items():
            box.set_visibility(name == tab)
        self.refresh_tab()

    def _open_tab(self, tab: str):
        """
        Go to another tab from inside of the page.
        """
        self.tabs.press(tab)
        self._show_tab(tab)

    def _create_list(self):
        """
        Go from the form to the lists and ask for a new one.
        """
        self._open_tab('lists')
        self.lists.show_new()

    def _open_result(self, run: AiRun):
        """
        Show a run from the table of the results.
        """
        self._open_tab('tasks')
        self.open_task(task_id=run.task_id, run_id=run.run_id)

    def _open_new(self):
        """
        Show the form of a new task.
        """
        self._open_tab('tasks')
        self.open_form(self.form.generate_task())

    async def show_opened(self):
        """
        Show what other pages have changed once the person comes back.
        """
        if not self.run_id:
            await self.form.show_sources()
        self.refresh_tab()

    def render(self):
        """
        Add the page to the current container.
        """
        with ui.element('div').classes('page-header'):
            ui.label('AI automation').classes('page-title')
            self.tabs.render('tasks')
            ui.element('div').classes('space')
            Buttons.default('New task', on_click=self._open_new, icon='add')
        with ui.element('div').classes('tasks') as self.box_by_tab['tasks']:
            self.list_box = ui.element('div').classes('task-list')
            self.view_box = ui.element('div').classes('task-view')
        with ui.element('div').classes('tasks one') as self.box_by_tab['results']:
            self.results.render()
        with ui.element('div').classes('tasks') as self.box_by_tab['lists']:
            self.lists.render()
        with ui.element('div').classes('tasks one') as self.box_by_tab['experience']:
            self.experience.render()
        self.open_form(self.form.generate_task())
        self._show_tab('tasks')
        ui.timer(REFRESH_INTERVAL_S, self._refresh)
