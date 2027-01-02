from collections.abc import Callable, Sequence

from nicegui import background_tasks, ui
from nicegui.events import ValueChangeEventArguments

from antidetect.ai.constants import LEARNED_TASK_FIELDS
from antidetect.ai.profile_maker import ProfileMaker
from antidetect.ai.service import AiService, AiUnavailableError
from antidetect.ai.structures import (
    AiRun,
    AiTask,
    NewProfiles,
    ValueKind,
    ValueSource,
)
from antidetect.ai.value_book import ValueBook
from antidetect.gui.autosave import Autosave
from antidetect.gui.constants import BROWSER_TITLE_BY_KIND, TYPED_TASK_FIELDS
from antidetect.gui.language import say
from antidetect.gui.place_fields import PlaceFields
from antidetect.gui.plan_fields import PlanFields
from antidetect.gui.prompt_field import PromptField
from antidetect.gui.run_fields import RunFields
from antidetect.gui.start_card import StartCard
from antidetect.gui.state import DOWNLOAD_ERRORS, GuiState
from antidetect.gui.structures import FormValues, TaskExample
from antidetect.gui.value_fields import ValueFields
from antidetect.gui.widgets import PropertySheet, SaveStatus
from antidetect.store import Store
from antidetect.structures import BrowserKind


class TaskForm:
    """
    Request of a person with the values, the profiles and the AI, and the card that starts it.
    """

    def __init__(
        self,
        state: GuiState,
        on_start: Callable[..., object],
        on_restore: Callable[[], object],
    ):
        self.state: GuiState = state
        self.on_restore: Callable[[], object] = on_restore
        self.service: AiService = state.ai
        self.store: Store = state.manager.store
        self.prompt: PromptField = PromptField(
            on_change=self._set_prompt,
            on_example=self.take_example,
        )
        self.places: PlaceFields = PlaceFields(
            state=state,
            on_change=self._show_runs,
        )
        self.values: ValueFields = ValueFields(
            state=state,
            list_row_ids=self.list_row_ids,
            on_cells=self._take_cells,
            on_kind=self._show_kinds,
            on_lines=self._show_runs,
        )
        self.plan: PlanFields = PlanFields(state.ai)
        self.runs: RunFields = RunFields(
            state=state,
            on_change=self._show_start,
        )
        self.card: StartCard = StartCard(
            state=state,
            on_start=on_start,
            on_include=self._include_all,
            on_choose_ai=self.runs.show_fields,
            on_stop_download=self._stop_download,
        )
        self.task: AiTask = AiTask()
        self.left_out_ids: Sequence[str] = ()
        self.awaited_browser: BrowserKind | None = None
        self.saves: Autosave = self._create_saves()
        self.save_status: SaveStatus | None = None
        self.save_box: ui.element | None = None
        self.refused_text: str = ''
        self.seen_task: AiTask | None = None
        self.is_starting: bool = False
        self.is_drawn: bool = False

    def _find_saved(self) -> AiTask | None:
        """
        Return the saved task of the form, None for a new or a deleted one.
        """
        return self.service.task_by_id.get(self.task.task_id)

    def _read_fields(self) -> FormValues:
        """
        Return what the person changes in the form, a task without a text is not saved.
        """
        values: dict[str, object] = {}
        if self.task.prompt.strip():
            task: AiTask = self.task.model_copy(deep=True)
            values = {
                name: getattr(task, name)
                for name in AiTask.model_fields
                if name not in LEARNED_TASK_FIELDS
            }
            # The field of a new '{email}' brings its own source along.
            values['source_by_name'] = {
                name: source
                for name, source in task.source_by_name.items()
                if source != self.values.guess_by_name.get(name, ValueSource())
            }

        return FormValues(values=values, problems={})

    def _write_fields(self, values: dict[str, object]) -> dict[str, object]:
        """
        Save the task with the given fields and return the ones that were saved before.
        """
        shown_values: dict[str, object] = self._read_fields().values
        for name, value in values.items():
            if value != shown_values.get(name):
                setattr(self.task, name, value)
        self.service.save_form(self.task)
        self.seen_task = self._find_saved()

        return {name: self.saves.saved.get(name) for name in values}

    def _show_restored(self, _names: set[str]):
        """
        Draw the form again with the values that Undo has brought back.
        """
        self.on_restore()

    def _create_saves(self) -> Autosave:
        """
        Create the saves of a task that the form has just opened.
        """
        return Autosave(
            read=self._read_fields,
            write=self._write_fields,
            load=self._show_restored,
            typed_fields=TYPED_TASK_FIELDS,
        )

    def list_row_ids(self) -> list[str]:
        """
        Return the rows that the next start runs.
        """
        return [
            row_id
            for row_id in self.task.row_ids
            if row_id not in self.left_out_ids
        ]

    def generate_task(self) -> AiTask:
        """
        Generate a new task with the AI, the kind of profiles and the number of the last one.
        """
        tasks: list[AiTask] = self.service.list_tasks()
        if tasks:
            plan: NewProfiles = tasks[0].new_profiles
            # The text of the new task has no '{email}' yet.
            name: str = ProfileMaker.fill_name(
                template=plan.name,
                text_by_name={},
            )

            return AiTask(
                number=tasks[0].number.model_copy(),
                source_id=tasks[0].source_id,
                model=tasks[0].model,
                parallel=tasks[0].parallel,
                is_headless=tasks[0].is_headless,
                after_run=tasks[0].after_run,
                uses_new_profiles=tasks[0].uses_new_profiles,
                new_profiles=plan.model_copy(update={'count': 1, 'name': name}),
            )

        return AiTask(
            uses_new_profiles=not self.store.list_profiles(),
            new_profiles=NewProfiles(browser=self.state.determine_default_browser()),
        )

    def _sort_profiles(self):
        """
        Order the profiles of the task by their names, without those that are deleted.
        """
        chosen_ids: set[str] = set(self.task.profile_ids)
        self.task.profile_ids = [
            profile.profile_id
            for profile in self.places.list_profiles()
            if profile.profile_id in chosen_ids
        ]

    def _list_missing_browsers(self) -> list[BrowserKind]:
        """
        Return the browsers that the start has to download first.
        """
        browsers: list[BrowserKind] = self.service.list_browsers(
            task=self.task,
            row_ids=self.list_row_ids(),
        )

        return list(filter(self.state.is_download_needed, browsers))

    def _generate_start_title(self) -> str:
        """
        Generate what the button does: 'Start', 'Download abs and start 10 runs'.
        """
        count: int = len(self.list_row_ids())
        title: str = say('Start {count} runs', count=count) if count > 1 else say('task|Start')
        browsers: list[BrowserKind] = self._list_missing_browsers()
        if not browsers:
            return title

        names: str = say('between browsers| and ').join(
            BROWSER_TITLE_BY_KIND[browser]
            for browser in browsers
        )

        return say(
            'Download {names}, then start {count} runs',
            names=names,
            count=max(count, 1),
        )

    def _show_start(self):
        """
        Show in the card what the next start does.
        """
        if not self.is_drawn:
            return

        row_ids: list[str] = self.list_row_ids()
        self.card.show(
            task=self.task,
            row_ids=row_ids,
            texts=self.values.list_given_texts(),
            start_title=self._generate_start_title(),
        )

    def _show_runs(self):
        """
        Show what the start does after a change of the profiles.
        """
        if not self.is_drawn:
            return

        self._sort_profiles()
        self.values.refresh()
        self.plan.show()
        self.runs.show(len(self.list_row_ids()))
        self._show_start()

    def _show_kinds(self):
        """
        Show a value that comes from another place now, in the text and in the names too.
        """
        self.prompt.show(self.task)
        self.places.show_names()
        self._show_start()

    def _take_cells(self):
        """
        Show the values and the profiles that the cells of a spreadsheet have brought.
        """
        self._sort_profiles()
        self.places.show()
        self.values.show()
        self._show_runs()

    def _include_all(self):
        """
        Let the start run every row of the task.
        """
        self.left_out_ids = ()
        self._show_runs()

    def show_download(self):
        """
        Show how far the browser is that the start waits for.
        """
        self.card.show_download(
            self.state.generate_download_text(self.awaited_browser)
            if self.awaited_browser
            else '',
        )

    async def download_browsers(self):
        """
        Download the missing browsers of the start.
        """
        for browser in self._list_missing_browsers():
            self.awaited_browser = browser
            self.show_download()
            try:
                await self.state.ensure_browser(browser)

            except DOWNLOAD_ERRORS as error:
                title: str = BROWSER_TITLE_BY_KIND[browser]
                raise AiUnavailableError(f'{title} did not download: {error}') from error

            finally:
                self.awaited_browser = None
                self.show_download()

    def _stop_download(self):
        """
        Stop the download that the start waits for.
        """
        if self.awaited_browser:
            self.state.cancel_download(self.awaited_browser)

    def refresh(self):
        """
        Show the lists, the profiles and the proxies that runs and other pages have changed.
        """
        self.save()
        self._sort_profiles()
        # Workaround: a profile with a new name is no step for Undo of the person.
        self.saves.accept({'profile_ids'})
        self.places.refresh()
        self._show_runs()

    def _set_name(self, event: ValueChangeEventArguments):
        """
        Remember the name of the task.
        """
        self.task.name = (event.value or '').strip()

    def _set_prompt(self, text: str):
        """
        Remember the prompt and show the fields of its values.
        """
        self.task.prompt = text
        self.values.refresh()
        self._show_kinds()

    def take_example(self, example: TaskExample):
        """
        Put the text and the values of an example into the task.
        """
        if example.needs_own_profiles:
            self.places.show_own()
        for name in ValueBook.list_names(example.prompt):
            kind: ValueKind = example.kind_by_name.get(name, ValueKind.OWN)
            self.task.source_by_name[name] = ValueSource(kind=kind)
            # The example before this one can have left 'ann@mail.example' here.
            for row_id in self.task.row_ids:
                self.task.set_typed_text(
                    row_id=row_id,
                    name=name,
                    text=example.text_by_name.get(name, ''),
                )
        self.prompt.input.set_value(say(example.prompt))

    def _add_name(self):
        """
        Add the field for the name of the task.
        """
        with PropertySheet.add_row(say('Name')):
            name_input: ui.input = ui.input(
                value=self.task.name,
                placeholder=say('Optional'),
                on_change=self._set_name,
            )
            name_input.props('outlined dense maxlength=80')
            PropertySheet.name_control(name_input, say('Name of the task'))

    def show_refusal(self, text: str):
        """
        Show beside the button why the task does not start, until the person changes the form.
        """
        self.refused_text = self.task.model_dump_json() if text else ''
        self.card.show_refusal(text)

    def show_saves(self):
        """
        Show that the task is saved, a new one without a text is not.
        """
        self.save_status.show()
        self.save_box.set_visibility(
            bool(self.task.prompt.strip())
            and bool(self._find_saved() or self.saves.error),
        )

    def save(self):
        """
        Save what the person has changed since the last time.
        """
        text: str = self.task.model_dump_json()
        if self.refused_text and text != self.refused_text:
            self.show_refusal('')
        is_new: bool = not self._find_saved()
        # Another tab of the app can have the same task open: an untouched form writes nothing.
        self.saves.flush()
        if is_new:
            self.saves.steps.clear()

    def is_outdated(self) -> bool:
        """
        Check if another tab has changed the task since this form has shown or saved it.
        """
        # Trap: 'save_form' puts a new object in place of the task, runs write into the old one.
        return self._find_saved() is not self.seen_task

    def show_starting(self, pressed_button: ui.button | None):
        """
        Show that a start goes on.
        """
        self.is_starting = pressed_button is not None
        if self.is_starting:
            self.show_refusal('')
        self.card.show_starting(pressed_button)

    def open_task(self, task: AiTask, left_out_ids: Sequence[str]):
        """
        Take a task, its header and its fields show it next.
        """
        # A task from another computer can ask for abs, which has no build for this one.
        if task.new_profiles.browser is BrowserKind.ABS and not self.state.is_abs_available():
            task.new_profiles.browser = self.state.determine_default_browser()
        is_other: bool = task is not self.task
        self.task = task
        self.seen_task = self._find_saved()
        self.left_out_ids = left_out_ids
        self.awaited_browser = None
        self.is_drawn = False
        self._sort_profiles()
        if is_other:
            self.saves = self._create_saves()
            self.saves.accept()

    def render_status(self):
        """
        Add the quiet word that the task is saved, with its Undo.
        """
        with ui.element('div').classes('sheet-line form-status') as self.save_box:
            self.save_status = SaveStatus(self.saves)
            self.save_status.render()
        self.show_saves()

    def render(self, past_runs: Sequence[AiRun]):
        """
        Add the fields of the opened task and the card that starts it to the current container.
        """
        with ui.element('div').classes('form-body'):
            with ui.element('div').classes('form-fields'):
                self._add_name()
                self.prompt.render(
                    task=self.task,
                    has_profiles=bool(self.store.profile_by_id),
                )
                self.values.render(self.task)
                self.places.render(task=self.task, past_runs=past_runs)
                self.values.table.render(self.task)
                self.plan.render(self.task)
                self.runs.render(self.task)
            self.card.render()
        self.card.ai_label.bind_text_from(
            self.runs.source_field.model_field.problem_label,
        )
        self.is_drawn = True
        self.prompt.show(self.task)
        self._show_runs()
        self.show_download()
        background_tasks.create(self.runs.show_sources())
