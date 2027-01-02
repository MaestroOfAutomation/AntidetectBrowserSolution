from collections.abc import Callable, Sequence
from functools import partial
from time import time

from nicegui import ui
from nicegui.events import ValueChangeEventArguments

from antidetect.ai.forecast import RunForecast
from antidetect.ai.service import AiService, AiUnavailableError
from antidetect.ai.structures import AiRun, AiTask
from antidetect.constants import TRASH_DAYS
from antidetect.gui.ai_settings import ModelField
from antidetect.gui.batch_view import BatchView
from antidetect.gui.constants import (
    AUTOMATION_TAB_TITLES,
    REFRESH_INTERVAL_S,
    RUN_VIEW_TITLES,
    TASK_ROW_PREFIX,
    TRASH_KEEPS_TEXT,
)
from antidetect.gui.experience import ExperienceView
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_titles
from antidetect.gui.next_try import TriesLine, TryAgainDialog, TryAllDialog
from antidetect.gui.plan_fields import PlanLine
from antidetect.gui.result_export import ResultExport
from antidetect.gui.run_results import RunResults
from antidetect.gui.run_view import MessageField, RunView, TrialOffer
from antidetect.gui.run_words import RunWords
from antidetect.gui.state import GuiState
from antidetect.gui.structures import PagePlace
from antidetect.gui.task_form import TaskForm
from antidetect.gui.task_list import TaskList
from antidetect.gui.task_notices import TaskNotices
from antidetect.gui.task_script import TaskScriptDialog
from antidetect.gui.task_sharing import ShareDialog, ShareImportDialog
from antidetect.gui.trash import TrashDialog
from antidetect.gui.value_lists import ValueListsView
from antidetect.gui.widgets import Buttons, ConfirmDialog, PropertySheet, Segments, Toast


class TasksPage:
    """
    AI automation: tasks with their runs, results, lists of values and experience.
    """

    def __init__(
        self,
        state: GuiState,
        on_connect_agent: Callable[[], object] | None = None,
        on_show_tab: Callable[[str], object] | None = None,
    ):
        self.state: GuiState = state
        self.service: AiService = state.ai
        self.on_show_tab: Callable[[str], object] | None = on_show_tab
        self.words: RunWords = RunWords(state.ai)
        self.formatter: Formatter = Formatter()
        self.task_list: TaskList = TaskList(
            service=self.service,
            on_open=self.open_task,
        )
        self.form: TaskForm = TaskForm(
            state=state,
            on_new_list=self._create_list,
            on_restore=self._show_restored_form,
            on_connect_agent=on_connect_agent,
        )
        self.run_view: RunView = RunView(state=state, on_say=self._say)
        self.trial_offer: TrialOffer = TrialOffer(
            service=self.service,
            on_start=self._start_waiting,
        )
        self.batch_view: BatchView = BatchView(
            state=state,
            on_open=self._open_run,
            on_retry=self._ask_retry,
        )
        self.tries_line: TriesLine = TriesLine(
            service=self.service,
            on_open=self._open_run,
        )
        self.retry_dialog: TryAgainDialog = TryAgainDialog(
            service=self.service,
            on_start=self._show_next_try,
            on_new_profiles=self._open_rows,
        )
        self.retry_all_dialog: TryAllDialog = TryAllDialog(
            service=self.service,
            on_start=self._show_next_tries,
            on_new_profiles=self._open_rows,
        )
        self.plan_line: PlanLine = PlanLine(self.service)
        self.message_field: MessageField | None = None
        self.script_dialog: TaskScriptDialog = TaskScriptDialog()
        self.import_dialog: ShareImportDialog = ShareImportDialog(
            service=self.service,
            on_import=self.show_form,
        )
        self.trash_dialog: TrashDialog = TrashDialog(state)
        self.results: RunResults = RunResults(
            service=self.service,
            column_book=state.column_book,
            on_open=self.show_run,
            on_delete=self._move_runs_to_trash,
        )
        self.lists: ValueListsView = ValueListsView(state)
        self.experience: ExperienceView = ExperienceView(state)
        self.tabs: Segments = Segments(
            titles=say_titles(AUTOMATION_TAB_TITLES),
            on_pick=self._show_tab,
            label=say('AI automation'),
            is_plain=True,
        )
        self.notices: TaskNotices = TaskNotices(
            state=state,
            on_open_task=self.show_task,
            on_open_form=self.show_form,
            on_open_start=self.open_start,
            on_change_ai=self._show_new_ai,
        )
        self.title_label: ui.label | None = None
        self.box_by_tab: dict[str, ui.element] = {}
        self.task_id: str | None = None
        self.run_id: str | None = None
        self.batch_id: str | None = None
        self.shown_state: tuple[int, int, int] | None = None
        self.view_box: ui.element | None = None
        self.status_label: ui.label | None = None
        self.stop_button: ui.button | None = None
        self.retry_button: ui.button | None = None
        self.again_button: ui.button | None = None
        self.message_box: ui.element | None = None
        self.run_select: ui.select | None = None

    @property
    def is_form_open(self) -> bool:
        """
        Check if the page shows the fields of a task and not its runs.
        """
        return self.batch_id is None

    def _find_run(self) -> AiRun | None:
        """
        Return the shown run.
        """
        return self.service.run_by_id.get(self.run_id) if self.run_id else None

    def _list_batch(self) -> list[AiRun]:
        """
        Return the runs of the shown start in their order.
        """
        for runs in self.service.list_batches(self.task_id):
            if runs[0].batch_id == self.batch_id:
                return runs

        return []

    def _describe_run(self, run: AiRun) -> str:
        """
        Return the outcome of a run with its price: 'Success · 11 AI answers · $0.004 · 41 s'.
        """
        outcome: str = self.words.describe(run)[0]
        parts: list[str] = [self.words.generate_wait(run) or outcome]
        if run.turn_count:
            parts.append(say('{count} AI answers', count=run.turn_count))
        if run.recalled_count:
            parts.append(say('{count} from memory', count=run.recalled_count))
        if run.cost_usd:
            parts.append(ModelField.format_cost(run.cost_usd))
        if run.duration_s:
            parts.append(say('{seconds} s', seconds=f'{run.duration_s:.0f}'))

        return ' · '.join(parts)

    async def _start(self, is_trial: bool):
        """
        Start the runs of the form or the first one, a missing browser is downloaded before.
        """
        task: AiTask = self.form.task
        if not self.service.find_source(task.source_id):
            self.form.source_field.source_dialog.show(None)
            return

        row_ids: list[str] = self.form.list_row_ids()
        first_count: int = len(row_ids)
        pressed_button: ui.button = self.form.start_button
        if is_trial:
            first_count = 1
            pressed_button = self.form.trial_button
        self.form.show_starting(pressed_button)
        try:
            self.service.raise_if_unready(task=task, row_ids=row_ids)
            await self.form.download_browsers()
            await self.service.start(
                task=task,
                row_ids=row_ids[:first_count],
                waiting_row_ids=row_ids[first_count:],
            )

        except AiUnavailableError as error:
            if self.form.task is task and self.is_form_open:
                self.form.show_refusal(str(error))
                return

            # Trap: NiceGUI shows no 'Toast' from a button that is gone once the person has left.
            with self.view_box:
                Toast.error(str(error))
            return

        finally:
            self.form.show_starting(None)

        self.state.mark_changed()
        if self.form.task is task and self.is_form_open:
            self.open_task(task.task_id)
        with self.view_box:
            ui.run_javascript('offerNotices()')

    def _say(self, text: str):
        """
        Send the words of a button to the shown run.
        """
        self.message_field.say(text)

    async def _stop(self):
        """
        Stop the shown run.
        """
        run: AiRun | None = self._find_run()
        if run:
            await self.service.stop(run)

    def _save_notes(self, task_id: str, text: str | None):
        """
        Save the notes that the person has changed.
        """
        # Trap: another tab can delete the task before the pause after the last letter ends, then
        # 'task_by_id' has no such task.
        if task_id in self.service.task_by_id:
            self.service.correct_notes(task_id=task_id, text=text or '')

    def _add_notes(self, task: AiTask):
        """
        Add the notes of earlier runs, the person can correct them.
        """
        toggle_box: ui.element = ui.element('div')
        with ui.element('div').classes('sheet') as notes_sheet:
            notes_input: ui.textarea = ui.textarea(value=task.notes)
            notes_input.props('outlined dense autogrow').classes('w-full')
            PropertySheet.name_control(notes_input, say('What the AI remembers'))
            self.state.typed_saves.follow(
                control=notes_input,
                save=partial(self._save_notes, task.task_id),
            )
        with toggle_box:
            PropertySheet.add_toggle(say('What the AI remembers'), sheet=notes_sheet)

    def _save_form(self):
        """
        Save the open form, a task that was not started stays in the list too.
        """
        if not self.is_form_open:
            return

        self.form.save()
        if self.form.task.task_id in self.service.task_by_id:
            self.task_id = self.form.task.task_id

    def _share(self):
        """
        Ask what goes to another person with the shown task.
        """
        self._save_form()
        task: AiTask = self.service.task_by_id[self.task_id]
        ShareDialog(service=self.service, task=task).show()

    def _add_form_buttons(self, start_bar: ui.element):
        """
        Add the buttons that share or delete a saved task, one without runs has no other place.
        """
        task: AiTask = self.service.task_by_id[self.task_id]
        with start_bar:
            ui.element('div').classes('space')
            Buttons.default(say('Share…'), on_click=self._share)
            Buttons.icon(
                icon='delete',
                label=say('Delete the task…'),
                on_click=partial(self._ask_delete, task),
            )

    def _render_form(
        self,
        task: AiTask,
        left_out_ids: Sequence[str],
        past_runs: Sequence[AiRun],
    ):
        """
        Draw the form with its notes and the buttons below it.
        """
        self.view_box.clear()
        with self.view_box:
            with ui.element('div').classes('task-form'):
                with ui.element('div').classes('task-fields'):
                    self.form.render(
                        task=task,
                        left_out_ids=left_out_ids,
                        past_runs=past_runs,
                    )
                if task.notes:
                    self._add_notes(task)
            start_bar: ui.element = self.form.render_start(self._start)
            if self.task_id:
                self._add_form_buttons(start_bar)

    def open_form(
        self,
        task: AiTask,
        left_out_ids: Sequence[str] = (),
        past_runs: Sequence[AiRun] = (),
    ):
        """
        Show the fields of a new task or of a repeat, of some of its runs too.
        """
        self._save_form()
        is_saved: bool = task.task_id in self.service.task_by_id
        self.task_id = task.task_id if is_saved else None
        self.run_id = None
        self.batch_id = None
        self._render_form(
            task=task.model_copy(deep=True),
            left_out_ids=left_out_ids,
            past_runs=past_runs,
        )
        self.task_list.show(self.task_id)

    def _show_restored_form(self):
        """
        Draw the open form again once Undo has changed its task.
        """
        self._render_form(
            task=self.form.task,
            left_out_ids=self.form.left_out_ids,
            past_runs=self.form.places.past_runs,
        )

    async def _show_new_ai(self):
        """
        Show the AI that the task of the open form has got with its runs.
        """
        form_task: AiTask = self.form.task
        saved: AiTask | None = self.service.task_by_id.get(form_task.task_id)
        if saved and self.is_form_open:
            form_task.source_id = saved.source_id
            form_task.model = saved.model
            await self.form.show_sources()

    def _offer_undo(self, text: str, trash_ids: list[str]):
        """
        Say what is in the trash now, with the button that takes it back.
        """
        Toast.show_undo(
            text=text,
            on_undo=partial(
                self.trash_dialog.restore,
                [f'{TASK_ROW_PREFIX}{trash_id}' for trash_id in trash_ids],
            ),
        )

    async def _delete(self, task: AiTask):
        """
        Move a task into the trash and open the form of a new one.
        """
        # The form of a deleted task would save it again.
        self.form.task = AiTask()
        try:
            trash_id: str | None = await self.service.delete_task(task.task_id)

        except OSError as error:
            Toast.error(self.formatter.save_error(error))
            self.open_form(task)
            return

        self.open_form(self.form.generate_task())
        if trash_id:
            text: str = say('The task is in the trash.')
            if task.name:
                text = say('{name} is in the trash.', name=task.name)
            self._offer_undo(text=text, trash_ids=[trash_id])

    def _ask_delete(self, task: AiTask):
        """
        Ask before a task goes with its history.
        """
        text: str = say(
            'Its runs, results, screenshots and notes go too. The profiles stay.',
        )
        sentences: list[str] = [text, say(TRASH_KEEPS_TEXT, days=TRASH_DAYS)]
        if task.plan.is_on:
            sentences.insert(0, say('It does not start by itself any more.'))
        ConfirmDialog.show(
            title=say('Delete this task?'),
            text=Formatter.sentences(sentences),
            button_title=say('Delete'),
            on_confirm=partial(self._delete, task),
        )

    def _add_task_buttons(
        self,
        delete_title: str,
        on_delete: Callable[[], object],
        on_export: Callable[[], object] | None = None,
    ):
        """
        Add the button that shares the task and the menu with its script and what can be deleted.
        """
        task: AiTask = self.service.task_by_id[self.task_id]
        Buttons.default(say('Share…'), on_click=self._share)
        with Buttons.icon(icon='more_vert', label=say('More actions')), ui.menu():
            if on_export:
                ui.menu_item(say('Export the results…'), on_click=on_export)
            ui.menu_item(
                say('Start from a script…'),
                on_click=lambda: self.script_dialog.show(
                    self.service.task_by_id[self.task_id],
                ),
            )
            ui.menu_item(delete_title, on_click=on_delete).classes('bad')
            delete_item: ui.menu_item = ui.menu_item(
                say('Delete the task…'),
                on_click=partial(self._ask_delete, task),
            )
            delete_item.classes('bad')

    async def _stop_all(self):
        """
        Stop all runs of the shown start.
        """
        runs: list[AiRun] = self._list_batch()
        if runs:
            await self.service.stop_batch(runs[0])

    def _export(self):
        """
        Ask which fields of the shown runs go into a file.
        """
        with self.view_box:
            ResultExport(service=self.service, runs=self._list_batch()).show()

    def _list_unsuccessful(self) -> list[AiRun]:
        """
        Return the runs of the shown start that can try again.
        """
        return list(filter(self.service.can_try_again, self._list_batch()))

    def _ask_retry(self, run: AiRun):
        """
        Ask what has to change before a run tries again.
        """
        with self.view_box:
            self.retry_dialog.show(run)

    def _ask_shown_retry(self):
        """
        Ask before the shown run tries again.
        """
        run: AiRun | None = self._find_run()
        if run:
            self._ask_retry(run)

    def _ask_batch_retry(self):
        """
        Ask before the runs of the shown start that did not succeed try again.
        """
        runs: list[AiRun] = self._list_unsuccessful()
        if len(runs) == 1:
            self._ask_retry(runs[0])
        elif runs:
            with self.view_box:
                self.retry_all_dialog.show(runs)

    def _open_rows(self, runs: list[AiRun]):
        """
        Open the form for the rows of some runs, in as many new profiles or in their own.
        """
        shown_task: AiTask = self.service.task_by_id[self.task_id]
        task: AiTask = shown_task.model_copy(deep=True)
        row_ids: list[str] = [run.profile_id for run in runs]
        if task.uses_new_profiles:
            row_ids = [run.row_id for run in runs if run.row_id in task.row_ids]
            # Runs of 3.1 have row_id '', their new profiles shared the typed values.
            row_ids = row_ids or task.row_ids[:len(runs)]
        else:
            task.profile_ids = list(dict.fromkeys(task.profile_ids + row_ids))
        left_out_ids: list[str] = [
            row_id
            for row_id in task.row_ids
            if row_id not in row_ids
        ]
        self.open_form(task=task, left_out_ids=left_out_ids, past_runs=runs)

    async def _start_again(self, runs: list[AiRun]):
        """
        Start the rows of some runs anew, the form stays open when they cannot start.
        """
        self._open_rows(runs)
        await self._start(is_trial=False)

    async def _start_shown_again(self):
        """
        Start the shown run anew.
        """
        run: AiRun | None = self._find_run()
        if run:
            await self._start_again([run])

    def _ask_batch_again(self):
        """
        Ask before all runs of the shown start begin anew.
        """
        runs: list[AiRun] = self._list_batch()
        text: str = say('They work in the same profiles with the values of the task.')
        if self.service.task_by_id[self.task_id].uses_new_profiles:
            text = say('Each one gets a new profile and the values of the task.')
        ConfirmDialog.show(
            title=say('Start {count} runs again?', count=len(runs)),
            text=text,
            button_title=say('Start {count} runs', count=len(runs)),
            on_confirm=partial(self._start_again, runs),
            is_danger=False,
        )

    def _open_edit(self):
        """
        Open the form of the shown task.
        """
        self.open_form(
            task=self.service.task_by_id[self.task_id],
            past_runs=self._list_batch(),
        )

    def _generate_run_titles(self) -> dict[str, str]:
        """
        Generate the choice of a start or a run: 'All 10 runs · 5 min ago', 'Ann · Needs you'.
        """
        title_by_id: dict[str, str] = {}
        for runs in self.service.list_batches(self.task_id):
            ago: str = self.formatter.ago(runs[0].created_at)
            if len(runs) > 1:
                title_by_id[runs[0].batch_id] = say(
                    'All {count} runs · {ago}',
                    count=len(runs),
                    ago=ago,
                )
            for run in runs:
                title: str = f'{run.profile_name} · {self.words.describe(run)[0]}'
                title_by_id[run.run_id] = title if len(runs) > 1 else f'{title} · {ago}'
        run: AiRun | None = self._find_run()
        if run and run.run_id not in title_by_id:
            outcome: str = self.words.describe(run)[0]
            title_by_id[run.run_id] = say(
                '{name}, an earlier try · {outcome}',
                name=run.profile_name,
                outcome=outcome,
            )

        return title_by_id

    def _add_run_select(self):
        """
        Add the choice of the shown start or run with the state of it.
        """
        self.run_select = ui.select(
            self._generate_run_titles(),
            value=self.run_id or self.batch_id,
            on_change=self._pick_run,
        )
        self.run_select.props('outlined dense options-dense').classes('run-pick')
        PropertySheet.name_control(self.run_select, say('Run'))
        self.status_label = ui.label()

    def _show_status(self, text: str, look: str):
        """
        Show how the runs go in the line that a narrow window cuts.
        """
        self.status_label.set_text(text)
        self.status_label.classes(replace=f'cut {look}')
        self.status_label.props['title'] = text

    def _show_state_button(self, is_active: bool, can_try_again: bool):
        """
        Show the one button that fits the state: 'Stop', 'Try again' or 'Start again'.
        """
        self.stop_button.set_visibility(is_active)
        self.retry_button.set_visibility(not is_active and can_try_again)
        self.again_button.set_visibility(not is_active and not can_try_again)

    def _show_batch(self):
        """
        Show how the runs of the shown start go.
        """
        runs: list[AiRun] = self._list_batch()
        if not runs:
            return

        self.batch_view.show(runs)
        forecast: RunForecast = RunForecast(runs)
        if not forecast.is_known:
            forecast = RunForecast(self.service.list_runs(self.task_id))
        summary: str = self.batch_view.generate_summary(
            runs=runs,
            forecast=forecast,
            parallel=self.service.task_by_id[self.task_id].parallel,
        )
        self._show_status(text=summary, look='muted')
        unsuccessful_count: int = len(self._list_unsuccessful())
        self._show_state_button(
            is_active=any(map(self.words.is_working, runs)),
            can_try_again=unsuccessful_count > 0,
        )
        self.retry_button.set_text(say('Try {count} again', count=unsuccessful_count))

    def _show_run(self):
        """
        Show how the shown run goes.
        """
        run: AiRun | None = self._find_run()
        if not run:
            return

        self.run_view.show(run)
        self.tries_line.show(run)
        self.trial_offer.show(run)
        self.message_field.refresh()
        is_last_try: bool = self.service.is_last_try(run)
        self.message_box.set_visibility(is_last_try)
        self._show_status(
            text=self._describe_run(run),
            look=self.words.describe(run)[1],
        )
        self._show_state_button(
            is_active=self.words.is_working(run),
            can_try_again=self.service.can_try_again(run),
        )
        if not is_last_try:
            self.again_button.set_visibility(False)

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
        elif self.is_form_open:
            self.form.refresh()

    def _is_run_deleted(self) -> bool:
        """
        Check if the shown run or all runs of the shown start are gone.
        """
        if self.run_id:
            return self.run_id not in self.service.run_by_id

        return self.batch_id is not None and not self._list_batch()

    def _follow_other_tabs(self):
        """
        Show the task again after a change in another tab, a new form when it is gone there.
        """
        if not self.task_id or self.form.is_starting:
            return

        saved: AiTask | None = self.service.task_by_id.get(self.task_id)
        if not saved:
            # Trap: 'open_form' saves the form that was open, and the deleted task is back.
            self.form.task = AiTask()
            self.open_form(self.form.generate_task())
            Toast.show(say('The task was deleted.'))
            return

        if self._is_run_deleted():
            self.open_task(self.task_id)
        elif self.is_form_open and self.form.is_outdated():
            self.open_form(
                task=saved,
                left_out_ids=self.form.left_out_ids,
                past_runs=self.form.places.past_runs,
            )

    def _refresh(self):
        """
        Show what has changed since the last look.
        """
        self._save_form()
        self.notices.show()
        if self.is_form_open:
            self.form.show_download()
            self.form.show_saves()
        # '5 min ago' changes without the runs.
        state: tuple[int, int, int] = (
            self.service.version,
            self.state.version if self.is_form_open else 0,
            int(time() // 60),
        )
        if state == self.shown_state:
            return

        self.shown_state = state
        self._follow_other_tabs()
        self.refresh_tab()
        self.task_list.show(self.task_id)
        if self.is_form_open:
            self.form.plan.show()
            return

        self.plan_line.show(self.task_id)
        self.run_select.set_options(
            self._generate_run_titles(),
            value=self.run_id or self.batch_id,
        )
        if self.run_id:
            self._show_run()
        else:
            self._show_batch()

    def _add_state_buttons(
        self,
        buttons: list[tuple[str, Callable[[], object]]],
    ):
        """
        Add the buttons that stop, try again and start again, only one of them shows.
        """
        self.stop_button, self.retry_button, self.again_button = [
            Buttons.default(title, on_click=on_click)
            for title, on_click in buttons
        ]

    def _add_batch_bar(self):
        """
        Add the choice of a run and the buttons for all runs of a start.
        """
        with ui.element('div').classes('run-bar'):
            self._add_run_select()
            with ui.element('div').classes('run-tools'):
                self._add_state_buttons([
                    (say('Stop all'), self._stop_all),
                    (say('Try again'), self._ask_batch_retry),
                    (say('Start again'), self._ask_batch_again),
                ])
                Buttons.default(say('Edit'), on_click=self._open_edit)
                self._add_task_buttons(
                    delete_title=say('Delete these runs…'),
                    on_delete=self._ask_delete_batch,
                    on_export=self._export,
                )

    def _open_batch(self, batch_id: str):
        """
        Show the runs of a start side by side.
        """
        self.run_id = None
        self.batch_id = batch_id
        self.view_box.clear()
        with self.view_box:
            self._add_batch_bar()
            self.plan_line.render()
            self.batch_view.render()
        self.shown_state = None
        self._refresh()

    async def _start_waiting(self):
        """
        Start the runs that wait for the shown one and show all of them.
        """
        run: AiRun = self._find_run()
        start_button: ui.button = self.trial_offer.start_button
        start_button.props('loading')
        try:
            await self.service.start_waiting(run)

        except AiUnavailableError as error:
            with self.view_box:
                Toast.error(str(error))
            return

        finally:
            start_button.props(remove='loading')

        self.state.mark_changed()
        if self.run_id == run.run_id:
            self._open_batch(run.batch_id)

    def _add_run_bar(self):
        """
        Add the choice of a run and the buttons for the shown one.
        """
        batch_count: int = len(self._list_batch())
        with ui.element('div').classes('run-bar'):
            if batch_count > 1:
                Buttons.icon(
                    icon='arrow_back',
                    label=say('All {count} runs', count=batch_count),
                    on_click=partial(self._open_batch, self.batch_id),
                )
            self._add_run_select()
            with ui.element('div').classes('run-tools'):
                self._add_state_buttons([
                    (say('Stop'), self._stop),
                    (say('Try again'), self._ask_shown_retry),
                    (say('Start again'), self._start_shown_again),
                ])
                Buttons.default(say('Edit'), on_click=self._open_edit)
                self._add_task_buttons(
                    delete_title=say('Delete this run…'),
                    on_delete=self._ask_delete_run,
                )

    def _open_run(self, run_id: str):
        """
        Show one run.
        """
        self.run_id = run_id
        run: AiRun = self._find_run()
        self.batch_id = run.batch_id
        self.message_field = MessageField(state=self.state, run=run)
        self.view_box.clear()
        with self.view_box:
            self._add_run_bar()
            self.plan_line.render()
            self.tries_line.render()
            self.run_view.render()
            self.trial_offer.render()
            with ui.element('div') as self.message_box:
                self.message_field.render()
        self.shown_state = None
        self._refresh()

    def _show_next_tries(self):
        """
        Show the new tries side by side in the places of the earlier ones.
        """
        self.state.mark_changed()
        self.shown_state = None
        self._refresh()

    def _show_next_try(self, run: AiRun):
        """
        Show a new try in place of the shown run or in its place among the runs of the start.
        """
        if not self.run_id:
            self._show_next_tries()
            return

        self.state.mark_changed()
        self._open_run(run.run_id)

    def _pick_run(self, event: ValueChangeEventArguments):
        """
        Show another run or all runs of a start.
        """
        # Trap: NiceGUI reports the shown run again after 'set_options'.
        if not event.value or event.value == (self.run_id or self.batch_id):
            return

        if event.value in self.service.run_by_id:
            self._open_run(event.value)
        else:
            self._open_batch(event.value)

    def open_task(self, task_id: str, run_id: str | None = None):
        """
        Show a run of a task, by default all runs of its last start.
        """
        batches: list[list[AiRun]] = self.service.list_batches(task_id)
        if not batches:
            self.open_form(self.service.task_by_id[task_id])
            return

        self._save_form()
        self.task_id = task_id
        if run_id or len(batches[0]) == 1:
            self._open_run(run_id or batches[0][0].run_id)
        else:
            self._open_batch(batches[0][0].batch_id)

    async def _move_runs_to_trash(self, runs: list[AiRun]):
        """
        Move runs into the trash and offer to take them back.
        """
        try:
            trash_ids: list[str] = await self.service.delete_runs(
                self.service.list_with_tries(runs),
            )

        except OSError as error:
            Toast.error(self.formatter.save_error(error))
            return

        if trash_ids:
            self._offer_undo(
                text=say('{count} runs are in the trash.', count=len(runs)),
                trash_ids=trash_ids,
            )

    async def _delete_runs(self, runs: list[AiRun]):
        """
        Delete runs and show the others of their start, or the start before it.
        """
        await self._move_runs_to_trash(runs)
        # Trap: 'ui.timer' draws the page again while the files go, and shows the last start then.
        batch_id: str = runs[0].batch_id
        self.batch_id = batch_id
        left_runs: list[AiRun] = self._list_batch()
        if len(left_runs) > 1:
            self._open_batch(batch_id)
        elif left_runs:
            self._open_run(left_runs[0].run_id)
        else:
            self.open_task(runs[0].task_id)

    def _ask_delete_run(self):
        """
        Ask before the shown run goes.
        """
        run: AiRun | None = self._find_run()
        if not run:
            return

        ConfirmDialog.show(
            title=say('Delete this run?'),
            text=Formatter.sentences([
                say('Its result and screenshots go too. The task and the profile stay.'),
                say(TRASH_KEEPS_TEXT, days=TRASH_DAYS),
            ]),
            button_title=say('Delete'),
            on_confirm=partial(self._delete_runs, [run]),
        )

    def _ask_delete_batch(self):
        """
        Ask before the runs of the shown start go.
        """
        runs: list[AiRun] = self._list_batch()
        ConfirmDialog.show(
            title=say('Delete these {count} runs?', count=len(runs)),
            text=Formatter.sentences([
                say('Their results and screenshots go too. The task and the profiles stay.'),
                say(TRASH_KEEPS_TEXT, days=TRASH_DAYS),
            ]),
            button_title=say('Delete'),
            on_confirm=partial(self._delete_runs, runs),
        )

    def _show_tab(self, tab: str):
        """
        Show one tab of the page.
        """
        for name, box in self.box_by_tab.items():
            box.set_visibility(name == tab)
        self.title_label.set_text(self.tabs.titles[tab])
        if self.on_show_tab:
            self.on_show_tab(tab)
        self.refresh_tab()

    def open_tab(self, tab: str):
        """
        Show a tab as if the person had picked it.
        """
        self.tabs.press(tab)
        self._show_tab(tab)

    def _create_list(self):
        """
        Go from the form to the lists and ask for a new one.
        """
        self.open_tab('lists')
        self.lists.show_new()

    def show_run(self, run: AiRun):
        """
        Show a run from the results or from the profiles.
        """
        self.open_tab('tasks')
        self.open_task(task_id=run.task_id, run_id=run.run_id)

    def show_task(self, task_id: str):
        """
        Show the last start of a task from any tab.
        """
        self.open_tab('tasks')
        self.open_task(task_id)

    def show_form(self, task: AiTask):
        """
        Show the fields of a task from any tab.
        """
        self.open_tab('tasks')
        self.open_form(task)

    def open_start(self, run: AiRun):
        """
        Show the runs of a start side by side, a single one with its steps.
        """
        self.open_tab('tasks')
        self._save_form()
        self.task_id = run.task_id
        if len(self.service.list_batch(run)) > 1:
            self._open_batch(run.batch_id)
        else:
            self._open_run(run.run_id)

    def _open_new(self):
        """
        Show the form of a new task.
        """
        self.open_tab('tasks')
        self.open_form(self.form.generate_task())

    def show_new_for(self, profile_ids: list[str]):
        """
        Show the form of a new task with its profiles from any tab.
        """
        self.open_tab('tasks')
        self.open_form(
            self.form.generate_task().model_copy(
                update={'profile_ids': profile_ids, 'uses_new_profiles': False},
            ),
        )

    def _read_task(self) -> PagePlace:
        """
        Return the task that the tab of the tasks shows, with its run, its start or its form.
        """
        place: PagePlace = PagePlace(
            task_id=self.task_id or '',
            batch_id=self.batch_id or '',
            run_id=self.run_id or '',
        )
        if self.run_id:
            place['view'] = self.run_view.view
        elif self.batch_id:
            place['shown_filter'] = self.batch_view.filter.segments.value
        elif self.form.places.past_runs:
            place['batch_id'] = self.form.places.past_runs[0].batch_id
        if self.is_form_open and self.task_id:
            place['view'] = 'repeat' if self.form.left_out_ids else 'form'

        return place

    def read_place(self) -> PagePlace:
        """
        Return what the open tab of the page shows.
        """
        place: PagePlace = PagePlace(tab=self.tabs.value)
        if self.tabs.value == 'tasks':
            place |= self._read_task()
        elif self.tabs.value == 'results':
            place |= self.results.read_place()
        elif self.tabs.value == 'lists':
            place['list_name'] = self.lists.list_name or ''

        return place

    def _open_task_place(self, place: PagePlace):
        """
        Show the run, the start or the form of a place, the last start in place of a deleted one.
        """
        view: str = place.get('view', '')
        if view in RUN_VIEW_TITLES:
            self.run_view.view = view
        run: AiRun | None = self.service.run_by_id.get(place.get('run_id', ''))
        if run:
            self.open_task(task_id=run.task_id, run_id=run.run_id)
            return

        task: AiTask | None = self.service.task_by_id.get(place.get('task_id', ''))
        if not task:
            return

        self.task_id = task.task_id
        self.batch_id = place.get('batch_id')
        runs: list[AiRun] = self._list_batch()
        if view == 'form':
            self.open_form(task=task, past_runs=runs)
        elif view == 'repeat' and self._list_unsuccessful():
            self._open_rows(self._list_unsuccessful())
        elif runs:
            self._open_batch(self.batch_id)
            self.batch_view.filter.press(place.get('shown_filter', 'all'))
        else:
            self.open_task(task.task_id)

    def open_place(self, place: PagePlace):
        """
        Show the tab of a place with its task, its results or its list.
        """
        tab: str = place.get('tab', 'tasks')
        if tab not in AUTOMATION_TAB_TITLES:
            return

        self.open_tab(tab)
        if tab == 'tasks':
            self._open_task_place(place)
        elif tab == 'results':
            self.results.open_place(place)
        elif tab == 'lists':
            self.lists.open_list(self.lists.lists.find_name(place.get('list_name', '')))

    async def show_opened(self):
        """
        Show what other pages have changed once the person comes back.
        """
        if self.is_form_open:
            await self.form.show_sources()
        self.refresh_tab()

    def render(self):
        """
        Add the page to the current container.
        """
        self.notices.render()
        with ui.element('div').classes('page-header'):
            self.title_label = ui.label().classes('page-title')
            ui.element('div').classes('space')
            Buttons.default(say('New task'), on_click=self._open_new, icon='add')
            with Buttons.icon(icon='more_vert', label=say('More')), ui.menu():
                ui.menu_item(
                    say('Import automation…'),
                    on_click=self.import_dialog.show,
                )
                ui.menu_item(say('Trash'), on_click=self.trash_dialog.show)
        with ui.element('div').classes('page-words only-narrow'):
            self.tabs.render('tasks')
        with ui.element('div').classes('tasks') as self.box_by_tab['tasks']:
            self.task_list.render()
            self.view_box = ui.element('div').classes('task-view')
        with ui.element('div').classes('tasks one') as self.box_by_tab['results']:
            self.results.render()
        with ui.element('div').classes('tasks') as self.box_by_tab['lists']:
            self.lists.render()
        with ui.element('div').classes('tasks one') as self.box_by_tab['experience']:
            self.experience.render()
        self.open_form(self.form.generate_task())
        self.state.task_saves.append(self._save_form)
        ui.context.client.on_delete(
            lambda: self.state.forget_task_form(self._save_form),
        )
        self._show_tab('tasks')
        ui.timer(REFRESH_INTERVAL_S, self._refresh)
