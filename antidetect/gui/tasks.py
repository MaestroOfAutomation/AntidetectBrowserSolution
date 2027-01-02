from collections.abc import Callable, Sequence
from functools import partial
from time import time

from nicegui import ui

from antidetect.ai.service import AiService, AiUnavailableError
from antidetect.ai.structures import AiRun, AiTask, Verdict
from antidetect.ai.value_book import ValueBook
from antidetect.constants import TRASH_DAYS
from antidetect.gui.batch_view import BatchView
from antidetect.gui.constants import (
    AUTOMATION_TAB_TITLES,
    REFRESH_INTERVAL_S,
    TASK_ROW_PREFIX,
    TRASH_KEEPS_TEXT,
)
from antidetect.gui.earlier_starts import EarlierStarts
from antidetect.gui.experience import ExperienceView
from antidetect.gui.first_task import FirstTask
from antidetect.gui.form_header import FormHeader
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_titles
from antidetect.gui.next_try import TryAgainDialog, TryAllDialog
from antidetect.gui.notes_dialog import NotesDialog
from antidetect.gui.proxy_dialog import ProxyDialog
from antidetect.gui.result_export import ResultExport
from antidetect.gui.run_page import RunPage
from antidetect.gui.run_results import RunResults
from antidetect.gui.run_words import RunWords
from antidetect.gui.state import GuiState
from antidetect.gui.structures import (
    FormActions,
    PagePlace,
    RunActions,
    TaskActions,
    TaskExample,
)
from antidetect.gui.task_form import TaskForm
from antidetect.gui.task_header import TaskHeader
from antidetect.gui.task_list import TaskList
from antidetect.gui.task_notices import TaskNotices
from antidetect.gui.task_script import TaskScriptDialog
from antidetect.gui.task_sharing import ShareDialog, ShareImportDialog
from antidetect.gui.trash import TrashDialog
from antidetect.gui.value_lists import ValueListsView
from antidetect.gui.widgets import (
    Buttons,
    ConfirmDialog,
    PageParts,
    Segments,
    Toast,
)
from antidetect.store import Store
from antidetect.structures import Profile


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
            column_book=state.column_book,
            on_open=self._open_task_page,
            on_example=self._open_new,
            handler_by_action={
                'watch': self.open_task,
                'answer': self.open_task,
                'give_back': self._give_back,
                'edit': self.edit_task,
                'start': self._ask_start,
                'others': self._start_others,
                'trial': self._start_trial,
                'plan': self._switch_plan,
                'starts': self._show_starts,
                'results': self._show_results,
                'share': self.share_task,
                'script': self._show_task_script,
                'delete': self._ask_delete_task,
            },
        )
        self.first_task: FirstTask = FirstTask(
            service=self.service,
            on_next=self._open_first,
            on_connect_agent=on_connect_agent,
        )
        self.form: TaskForm = TaskForm(
            state=state,
            on_start=self._start,
            on_restore=self._show_restored_form,
        )
        self.run_page: RunPage = RunPage(
            state=state,
            actions=RunActions(
                go_back=self._leave_run,
                open_run=self._open_run,
                try_again=self._ask_retry,
                start_again=self._start_shown_again,
                start_waiting=self._start_waiting,
                open_rows=self._open_rows,
                edit_task=self._open_edit,
                share=self._share,
                show_script=self._show_script,
                delete_run=self._ask_delete_shown_run,
                delete_task=self._ask_delete_shown,
            ),
        )
        self.task_header: TaskHeader = TaskHeader(
            service=self.service,
            actions=TaskActions(
                go_back=self.open_list,
                stop_all=self._stop_all,
                start_all=self._start_shown,
                start_trial=self._start_shown_trial,
                start_waiting=self._start_waiting,
                try_again=self._ask_retries,
                try_unclear=self._ask_unclear,
                edit=self._open_edit,
                show_starts=self._show_shown_starts,
                show_results=self._show_shown_results,
                export=self._export,
                share=self._share,
                show_script=self._show_script,
                delete_runs=self._ask_delete_batch,
                delete_task=self._ask_delete_shown,
            ),
        )
        self.batch_view: BatchView = BatchView(
            state=state,
            on_open=self._open_run,
            on_retry=self._ask_retries,
            on_change_proxy=self._change_proxy,
            on_export=self._export,
            on_delete=self._ask_delete_run,
            on_show_last=self._open_last,
            on_show_starts=self._show_shown_starts,
        )
        self.earlier_starts: EarlierStarts = EarlierStarts(
            service=self.service,
            on_open=self._show_start,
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
        self.script_dialog: TaskScriptDialog = TaskScriptDialog()
        self.import_dialog: ShareImportDialog = ShareImportDialog(
            service=self.service,
            on_import=self.show_form,
        )
        self.trash_dialog: TrashDialog = TrashDialog(state)
        self.notes_dialog: NotesDialog = NotesDialog(state)
        self.form_header: FormHeader = FormHeader(
            FormActions(
                go_back=self._leave_form,
                show_notes=self._show_notes,
                share=self._share,
                show_script=self._show_script,
                open_import=self.import_dialog.show,
                delete_task=self._ask_delete_shown,
            ),
        )
        self.results: RunResults = RunResults(
            state=state,
            on_open=self.show_run,
            on_retry=self._ask_retries,
            on_delete=self._move_runs_to_trash,
            on_example=self._open_examples,
        )
        self.lists: ValueListsView = ValueListsView(
            state=state,
            on_restore=self.trash_dialog.restore,
            on_open_task=self.show_task,
        )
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
        self.header: ui.element | None = None
        self.words_row: ui.element | None = None
        self.title_label: ui.label | None = None
        self.box_by_tab: dict[str, ui.element] = {}
        self.task_id: str | None = None
        self.run_id: str | None = None
        self.batch_id: str | None = None
        self.is_list_open: bool = False
        self.shown_state: tuple[int, int, int] | None = None
        self.list_box: ui.element | None = None
        self.first_box: ui.element | None = None
        self.new_button: ui.button | None = None
        self.view_box: ui.element | None = None

    @property
    def is_form_open(self) -> bool:
        """
        Check if the page shows the fields of a task and not its runs.
        """
        return not self.is_list_open and self.batch_id is None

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

    async def _start(self, is_trial: bool):
        """
        Start the runs of the form or the first one, a missing browser is downloaded before.
        """
        task: AiTask = self.form.task
        if not self.service.find_source(task.source_id):
            self.form.runs.source_field.source_dialog.show(None)
            return

        self.form.values.take_waiting_lines()
        row_ids: list[str] = self.form.list_row_ids()
        first_count: int = len(row_ids)
        pressed_button: ui.button = self.form.card.start_button
        if is_trial:
            first_count = 1
            pressed_button = self.form.card.trial_button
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

    def _show_notes(self):
        """
        Show what the earlier runs of the shown task have written down for the next ones.
        """
        self.notes_dialog.show(self.service.task_by_id[self.task_id])

    def _show_parts(self):
        """
        Show the header of the section over its lists, a task and a run have headers of their own.
        """
        is_tasks: bool = self.tabs.value == 'tasks'
        is_results: bool = self.tabs.value == 'results'
        has_tasks: bool = bool(self.service.task_by_id)
        has_header: bool = not is_tasks or self.is_list_open
        title: str = self.tabs.titles[self.tabs.value]
        if is_tasks and not has_tasks:
            title = say('What shall the AI do for you?')
        self.title_label.set_text(title)
        self.header.set_visibility(has_header)
        self.words_row.set_visibility(has_header)
        self.task_list.search_input.set_visibility(is_tasks and has_tasks)
        self.results.tools_box.set_visibility(is_results)
        self.new_button.set_visibility(has_tasks and is_tasks)
        self.list_box.set_visibility(self.is_list_open and has_tasks)
        self.first_box.set_visibility(self.is_list_open and not has_tasks)
        self.view_box.set_visibility(not self.is_list_open)

    def _show_list(self):
        """
        Show all tasks, or how the first one begins.
        """
        self._show_parts()
        self.task_list.show()
        self.first_task.show()

    def _clear_view(self, is_run: bool):
        """
        Make place for a form, the runs of a start or the page of one run.
        """
        self.is_list_open = False
        self.view_box.clear()
        tasks_box: ui.element = self.box_by_tab['tasks']
        tasks_box.classes(add='run-open') if is_run else tasks_box.classes(remove='run-open')
        self._show_parts()

    def _keep_form(self):
        """
        Save what the open form has now, a task that was not started stays in the list too.
        """
        if not self.is_form_open:
            return

        self.form.save()
        if self.form.task.task_id in self.service.task_by_id:
            self.task_id = self.form.task.task_id

    def _save_form(self):
        """
        Save the form that the person leaves, with the lines that wait in its fields.
        """
        if self.is_form_open:
            self.form.values.take_waiting_lines()
        self._keep_form()

    def share_task(self, task_id: str):
        """
        Ask what goes to another person with a task.
        """
        ShareDialog(
            service=self.service,
            task=self.service.task_by_id[task_id],
        ).show()

    def _share(self):
        """
        Share the shown task with what its form has now.
        """
        self._save_form()
        self.share_task(self.task_id)

    def _show_task_script(self, task_id: str):
        """
        Show the script that starts a task.
        """
        self.script_dialog.show(self.service.task_by_id[task_id])

    def _show_script(self):
        """
        Show the script that starts the shown task.
        """
        self._save_form()
        self._show_task_script(self.task_id)

    def _show_starts(self, task_id: str):
        """
        Show the list of the earlier starts of a task.
        """
        self.earlier_starts.show(task_id)

    def _show_shown_starts(self):
        """
        Show the list of the earlier starts of the shown task.
        """
        self._show_starts(self.task_id)

    def _switch_plan(self, task_id: str):
        """
        Turn the schedule of a task on or off.
        """
        self.service.switch_plan(
            task_id=task_id,
            is_on=not self.service.task_by_id[task_id].plan.is_on,
        )

    async def _give_back(self, task_id: str):
        """
        Let the AI go on with the pages that the person has taken in a task.
        """
        for run in self.service.list_runs(task_id):
            if run.is_page_taken:
                await self.service.drivers.give_back(run.profile_id)

    def _render_form(
        self,
        task: AiTask,
        left_out_ids: Sequence[str],
        past_runs: Sequence[AiRun],
    ):
        """
        Draw the header of a form, its fields and the card that starts it.
        """
        self._clear_view(is_run=False)
        self.form.open_task(task=task, left_out_ids=left_out_ids)
        with self.view_box:
            self.form_header.render(self.form.render_status)
            self.form.render(past_runs)
        self.form_header.show(task=task, is_saved=self.task_id is not None)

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

    def open_list(self):
        """
        Show all tasks, without them what the AI can do.
        """
        self._save_form()
        self.is_list_open = True
        self.task_id = None
        self.run_id = None
        self.batch_id = None
        self.view_box.clear()
        self._show_list()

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
            await self.form.runs.show_sources()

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
        Move a task into the trash and show the others.
        """
        # The form of a deleted task would save it again.
        self.form.task = AiTask()
        try:
            trash_id: str | None = await self.service.delete_task(task.task_id)

        except OSError as error:
            Toast.error(self.formatter.save_error(error))
            return

        self.open_list()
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

    def _ask_delete_task(self, task_id: str):
        """
        Ask before a task of the list goes with its history.
        """
        self._ask_delete(self.service.task_by_id[task_id])

    def _ask_delete_shown(self):
        """
        Ask before the shown task goes with its history.
        """
        self._ask_delete_task(self.task_id)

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

    def _ask_retries(self, runs: list[AiRun]):
        """
        Ask before some runs try again, a single one can change its values.
        """
        if len(runs) == 1:
            self._ask_retry(runs[0])
            return

        with self.view_box:
            self.retry_all_dialog.show(runs)

    def _ask_unclear(self):
        """
        Ask before the unclear runs of the shown start try again.
        """
        self._ask_retries([
            run
            for run in self._list_unsuccessful()
            if run.verdict is Verdict.UNCLEAR and not run.is_cut_short
        ])

    def _change_proxy(self, runs: list[AiRun]):
        """
        Ask for another proxy of the profiles whose runs have failed at theirs.
        """
        store: Store = self.state.manager.store
        profiles: list[Profile] = [
            store.profile_by_id[run.profile_id]
            for run in runs
            if run.profile_id in store.profile_by_id
        ]
        with self.view_box:
            if not profiles:
                Toast.error(say('These profiles were deleted.'))
                return

            ProxyDialog(
                state=self.state,
                profiles=profiles,
                on_used=partial(self.batch_view.failures.mark_mended, runs),
            ).show()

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

    async def _start_task(self, task_id: str, is_trial: bool = False):
        """
        Start a task from its form, which stays open with the reason when it cannot start.
        """
        self.open_form(self.service.task_by_id[task_id])
        await self._start(is_trial=is_trial)

    async def _start_trial(self, task_id: str):
        """
        Start the first run of a task, the others wait for the word of the person.
        """
        await self._start_task(task_id=task_id, is_trial=True)

    async def _ask_start(self, task_id: str):
        """
        Start a task, several runs only after a question and only when they can start.
        """
        task: AiTask = self.service.task_by_id[task_id]
        count: int = len(task.row_ids)
        # Workaround: a task of 6.2 has no value for what the AI finds, its form takes care of it.
        is_refused: bool = (
            bool(self.service.find_refusal(task))
            and not ValueBook.list_old_found(task)
        )
        if count < 2 or is_refused:
            await self._start_task(task_id)
            return

        text: str = say('They work in the same profiles with the values of the task.')
        if task.uses_new_profiles:
            text = say('Each one gets a new profile and the values of the task.')
        ConfirmDialog.show(
            title=say('Start {count} runs?', count=count),
            text=text,
            button_title=say('Start {count} runs', count=count),
            on_confirm=partial(self._start_task, task_id),
            is_danger=False,
        )

    async def _start_shown(self):
        """
        Start the shown task.
        """
        await self._ask_start(self.task_id)

    async def _start_shown_trial(self):
        """
        Start the first run of the shown task.
        """
        await self._start_trial(self.task_id)

    def edit_task(self, task_id: str):
        """
        Open the form of a task.
        """
        self.open_form(self.service.task_by_id[task_id])

    def _open_edit(self):
        """
        Open the form of the shown task.
        """
        self.open_form(
            task=self.service.task_by_id[self.task_id],
            past_runs=self._list_batch(),
        )

    def _show_batch(self):
        """
        Show how the runs of the shown start go.
        """
        runs: list[AiRun] = self._list_batch()
        if not runs:
            return

        last_run: AiRun = self.service.list_runs(self.task_id)[0]
        is_last: bool = last_run.batch_id == self.batch_id
        self.task_header.show(runs=runs, is_last=is_last)
        self.batch_view.show(runs=runs, is_last=is_last)

    def _show_run(self):
        """
        Show how the shown run goes.
        """
        run: AiRun | None = self._find_run()
        if not run:
            return

        self.run_page.show(run)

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
        Show the task again after a change in another tab, the list when it is gone there.
        """
        if not self.task_id or self.form.is_starting:
            return

        saved: AiTask | None = self.service.task_by_id.get(self.task_id)
        if not saved:
            # Trap: 'open_form' saves the form that was open, and the deleted task is back.
            self.form.task = AiTask()
            self.open_list()
            Toast.show(say('The task was deleted.'))
            return

        if self._is_run_deleted():
            self._show_start_of(task_id=self.task_id, batch_id=self.batch_id)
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
        self._keep_form()
        self.notices.show()
        if self.is_form_open:
            self.form.show_download()
            self.form.show_saves()
            saved: AiTask | None = self.service.task_by_id.get(self.task_id)
            self.form_header.show(
                task=saved or self.form.task,
                is_saved=self.task_id is not None,
            )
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
        if self.is_list_open:
            self._show_list()
            return

        if self.is_form_open:
            self.form.plan.show()
            return

        if self.run_id:
            self._show_run()
        else:
            self._show_batch()

    def _open_batch(self, batch_id: str):
        """
        Show the page of a task with the runs of one of its starts.
        """
        self.run_id = None
        self.batch_id = batch_id
        self._clear_view(is_run=False)
        with self.view_box:
            self.task_header.render()
            self.batch_view.render()
        self.shown_state = None
        self._refresh()

    def _show_start(self, run: AiRun):
        """
        Show all runs of the start of a run.
        """
        self._save_form()
        self.task_id = run.task_id
        self._open_batch(run.batch_id)

    async def _start_after(self, run: AiRun):
        """
        Start the runs that wait for a trial and show all of them.
        """
        shown_ids: list[str | None] = [self.task_id, self.batch_id, self.run_id]
        try:
            await self.service.start_waiting(run)

        except AiUnavailableError as error:
            with self.box_by_tab['tasks']:
                Toast.error(str(error))
            return

        self.state.mark_changed()
        if shown_ids == [self.task_id, self.batch_id, self.run_id]:
            self._show_start(run)

    async def _start_others(self, task_id: str):
        """
        Start the runs of a task that wait for its trial.
        """
        await self._start_after(self.service.list_batches(task_id)[0][0])

    async def _start_waiting(self):
        """
        Start the runs that wait for the shown one, its button turns until they begin.
        """
        start_button: ui.button = self.task_header.main_button
        if self.run_id:
            start_button = self.run_page.trial_offer.start_button
        start_button.props('loading')
        try:
            await self._start_after(self._find_run() or self._list_batch()[0])

        finally:
            start_button.props(remove='loading')

    def _open_run(self, run_id: str):
        """
        Show one run.
        """
        self.run_id = run_id
        run: AiRun = self._find_run()
        self.batch_id = run.batch_id
        self._clear_view(is_run=True)
        with self.view_box:
            self.run_page.render(run)
        self.shown_state = None
        self._refresh()

    def _leave_run(self):
        """
        Show the page of the task with the start of the run.
        """
        self._open_batch(self.batch_id)

    def _show_next_tries(self):
        """
        Show the new tries in the places of the earlier ones.
        """
        self.state.mark_changed()
        self.shown_state = None
        self._refresh()

    def _show_next_try(self, run: AiRun):
        """
        Show a new try in place of the shown run or in its place among the runs of the start.
        """
        if not self.run_id or self.tabs.value != 'tasks':
            self._show_next_tries()
            return

        self.state.mark_changed()
        self._open_run(run.run_id)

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

    def _open_task_page(self, task_id: str):
        """
        Show a task with the runs of its last start, one that never started has only its form.
        """
        batches: list[list[AiRun]] = self.service.list_batches(task_id)
        if not batches:
            self.open_form(self.service.task_by_id[task_id])
            return

        self._save_form()
        self.task_id = task_id
        self._open_batch(batches[0][0].batch_id)

    def _open_last(self):
        """
        Show the last start of the shown task.
        """
        self._open_task_page(self.task_id)

    def _show_start_of(self, task_id: str, batch_id: str | None):
        """
        Show a start of a task, its last one when all runs of that start are gone.
        """
        self.task_id = task_id
        self.batch_id = batch_id
        if batch_id and self._list_batch():
            self._open_batch(batch_id)
        else:
            self._open_task_page(task_id)

    def _leave_form(self):
        """
        Show the runs of the task again, a task without them goes back to the list.
        """
        self._save_form()
        if self.task_id and self.service.list_runs(self.task_id):
            self._open_task_page(self.task_id)
        else:
            self.open_list()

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
        self._show_start_of(task_id=runs[0].task_id, batch_id=runs[0].batch_id)

    def _ask_delete_run(self, run: AiRun):
        """
        Ask before a run goes.
        """
        ConfirmDialog.show(
            title=say('Delete this run?'),
            text=Formatter.sentences([
                say('Its result and screenshots go too. The task and the profile stay.'),
                say(TRASH_KEEPS_TEXT, days=TRASH_DAYS),
            ]),
            button_title=say('Delete'),
            on_confirm=partial(self._delete_runs, [run]),
        )

    def _ask_delete_shown_run(self):
        """
        Ask before the shown run goes.
        """
        run: AiRun | None = self._find_run()
        if run:
            self._ask_delete_run(run)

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
        self._show_parts()
        if self.on_show_tab:
            self.on_show_tab(tab)
        self.refresh_tab()

    def _press_tab(self, tab: str):
        """
        Show a tab with what was open in it.
        """
        self.tabs.press(tab)
        self._show_tab(tab)

    def _show_results(self, task_id: str):
        """
        Show what all runs of a task have found.
        """
        self._press_tab('results')
        self.results.open_place(PagePlace(task_id=task_id))

    def _show_shown_results(self):
        """
        Show what all runs of the shown task have found.
        """
        self._show_results(self.task_id)

    def open_tab(self, tab: str):
        """
        Show a page of the menu, the tasks begin with their list.
        """
        self._press_tab(tab)
        if tab == 'tasks':
            self.open_list()

    def show_run(self, run: AiRun):
        """
        Show a run from the results or from the profiles.
        """
        self._press_tab('tasks')
        self.open_task(task_id=run.task_id, run_id=run.run_id)

    def show_task(self, task_id: str):
        """
        Show the last start of a task from any tab.
        """
        self._press_tab('tasks')
        self.open_task(task_id)

    def show_form(self, task: AiTask):
        """
        Show the fields of a task from any tab.
        """
        self._press_tab('tasks')
        self.open_form(task)

    def open_start(self, run: AiRun):
        """
        Show the page of a start, a single run with its steps.
        """
        self._press_tab('tasks')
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
        self._press_tab('tasks')
        self.open_form(self.form.generate_task())

    def _open_examples(self):
        """
        Show the examples, the first page has them until there is a task.
        """
        if self.service.task_by_id:
            self._open_new()
        else:
            self.open_tab('tasks')

    def _open_first(self, text: str, example: TaskExample | None):
        """
        Show the form of the first task with the text that the person has typed.
        """
        self._open_new()
        if example:
            self.form.take_example(example)
        else:
            self.form.prompt.input.set_value(text)

    def show_new_for(self, profile_ids: list[str]):
        """
        Show the form of a new task with its profiles from any tab.
        """
        self._press_tab('tasks')
        self.open_form(
            self.form.generate_task().model_copy(
                update={'profile_ids': profile_ids, 'uses_new_profiles': False},
            ),
        )

    def _read_task(self) -> PagePlace:
        """
        Return the task that the tab of the tasks shows, with its run, its start or its form.
        """
        if self.is_list_open:
            return self.task_list.read_place()

        place: PagePlace = PagePlace(
            task_id=self.task_id or '',
            batch_id=self.batch_id or '',
            run_id=self.run_id or '',
        )
        if self.run_id:
            place['view'] = 'details' if self.run_page.has_details else 'steps'
        elif self.batch_id:
            place['shown_filter'] = self.batch_view.filter.segments.value
        elif self.form.places.past_runs:
            place['batch_id'] = self.form.places.past_runs[0].batch_id
        if self.is_form_open and not self.task_id:
            place['view'] = 'new'
        elif self.is_form_open:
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
        self.run_page.has_details = view == 'details'
        run: AiRun | None = self.service.run_by_id.get(place.get('run_id', ''))
        if run:
            self.open_task(task_id=run.task_id, run_id=run.run_id)
            return

        task: AiTask | None = self.service.task_by_id.get(place.get('task_id', ''))
        if not task:
            self.task_list.open_place(place)
            if view == 'new':
                self._open_new()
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
            await self.form.runs.show_sources()
        self.refresh_tab()

    def render(self):
        """
        Add the page to the current container.
        """
        self.notices.render()
        with ui.element('div').classes('page-header') as self.header:
            self.title_label = ui.label().classes('page-title')
            ui.element('div').classes('space')
            self.task_list.render_search()
            self.results.render_tools()
            self.new_button = PageParts.add_main_button(
                title=say('New task'),
                hint=say('New task, shortcut N'),
                on_click=self._open_new,
            )
            with Buttons.icon(icon='more_vert', label=say('More')), ui.menu():
                ui.menu_item(
                    say('Import a task…'),
                    on_click=self.import_dialog.show,
                )
                ui.menu_item(say('Trash'), on_click=self.trash_dialog.show)
        with ui.element('div').classes('page-words only-narrow') as self.words_row:
            self.tabs.render('tasks')
        with ui.element('div').classes('tasks one home') as self.box_by_tab['tasks']:
            self.list_box = ui.element('div').classes('task-home')
            with self.list_box:
                self.task_list.render()
            self.first_box = ui.element('div').classes('task-home')
            with self.first_box:
                self.first_task.render()
            self.view_box = ui.element('div').classes('task-view')
        with ui.element('div').classes('tasks one') as self.box_by_tab['results']:
            self.results.render()
        with ui.element('div').classes('tasks') as self.box_by_tab['lists']:
            self.lists.render()
        with ui.element('div').classes('tasks one') as self.box_by_tab['experience']:
            self.experience.render()
        self.open_list()
        self.state.task_saves.append(self._save_form)
        ui.context.client.on_delete(
            lambda: self.state.forget_task_form(self._save_form),
        )
        self._show_tab('tasks')
        ui.timer(REFRESH_INTERVAL_S, self._refresh)
