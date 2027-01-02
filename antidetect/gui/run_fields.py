from collections.abc import Callable

from nicegui import ui
from nicegui.events import ValueChangeEventArguments

from antidetect.ai.service import AiService
from antidetect.ai.structures import AfterRun, AiTask
from antidetect.gui.ai_settings import ModelField, SourceField
from antidetect.gui.constants import (
    AFTER_RUN_HINT,
    AFTER_RUN_TITLES,
    AT_ONCE_HINT,
    WINDOW_TEXT_BY_AFTER_RUN,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_titles
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Buttons, PropertySheet
from antidetect.structures import Profile, Settings


class RunFields:
    """
    AI of a task, its window and its limits in one line, the fields open under it.
    """

    def __init__(self, state: GuiState, on_change: Callable[[], object]):
        self.state: GuiState = state
        self.service: AiService = state.ai
        self.on_change: Callable[[], object] = on_change
        self.source_field: SourceField = SourceField(
            service=state.ai,
            on_change=self._set_ai,
        )
        self.task: AiTask = AiTask()
        self.run_count: int = 0
        self.is_open: bool = False
        self.words_label: ui.label | None = None
        self.change_button: ui.button | None = None
        self.hint_label: ui.label | None = None
        self.window_label: ui.label | None = None
        self.fields_box: ui.element | None = None
        self.after_row: ui.element | None = None
        self.parallel_row: ui.element | None = None

    def generate_window_text(self) -> str:
        """
        Generate the warning about browsers that sites recognize without a window.
        """
        if not self.task.is_headless:
            return ''

        profiles: list[Profile] = [
            self.service.manager.store.profile_by_id[profile_id]
            for profile_id in self.task.profile_ids
        ]
        if self.task.uses_new_profiles:
            profiles = [Profile(name='', browser=self.task.new_profiles.browser)]

        return self.state.describe_windowless(profiles)

    def _generate_words(self) -> str:
        """
        Generate the line: 'fast-model-2, 3 at once, stops at $2.00'.
        """
        words: list[str] = [self.task.model or say('No AI yet')]
        if self.run_count > 1:
            words.append(say('{count} at once', count=self.task.parallel))
        if self.task.start_limit_usd:
            cost: str = ModelField.format_cost(self.task.start_limit_usd)
            words.append(say('stops at {cost}', cost=cost))

        return ', '.join(words)

    def _generate_hint(self) -> str:
        """
        Generate what the line leaves out: 'With a window, always closes it. …'.
        """
        window: str = say(WINDOW_TEXT_BY_AFTER_RUN[self.task.after_run])
        if self.task.is_headless:
            window = say('Without a window.')

        return Formatter.sentences([
            window,
            say('Passwords stay on this computer.'),
        ])

    def show(self, run_count: int):
        """
        Show what the next start uses, a few runs at once only for several runs.
        """
        self.run_count = run_count
        self.words_label.set_text(self._generate_words())
        self.hint_label.set_text(self._generate_hint())
        self.change_button.set_text(say('Done') if self.is_open else say('Change'))
        self.change_button.props['aria-expanded'] = str(self.is_open).lower()
        self.fields_box.set_visibility(self.is_open)
        self.parallel_row.set_visibility(run_count > 1)
        self.after_row.set_visibility(not self.task.is_headless)
        warning: str = self.generate_window_text()
        self.window_label.set_text(warning)
        self.window_label.set_visibility(bool(warning))

    def _take_change(self):
        """
        Show a change of the fields in the line and report it.
        """
        self.show(self.run_count)
        self.on_change()

    def _set_ai(self, source_id: str, model: str):
        """
        Remember the AI and the model of the task.
        """
        self.task.source_id = source_id
        self.task.model = model
        self._take_change()

    async def show_sources(self):
        """
        Show the connected AIs with the one of the task.
        """
        # Trap: 'The parent slot of Select(id=308) has been deleted' when a run has its place.
        if self.source_field.select.is_deleted:
            return

        await self.source_field.show(
            source_id=self.task.source_id,
            model=self.task.model,
        )

    def _set_parallel(self, event: ValueChangeEventArguments):
        """
        Remember how many runs work at once.
        """
        if event.value and 1 <= event.value <= 50:
            self.task.parallel = int(event.value)
            self._take_change()

    def _set_headless(self, event: ValueChangeEventArguments):
        """
        Remember whether the browsers have windows.
        """
        self.task.is_headless = event.value
        self._take_change()

    def _set_after_run(self, event: ValueChangeEventArguments):
        """
        Remember what happens to a browser after its run.
        """
        self.task.after_run = AfterRun(event.value)
        self._take_change()

    def _set_limit(self, event: ValueChangeEventArguments):
        """
        Remember the money for a whole start, an empty field is no limit.
        """
        self.task.start_limit_usd = event.value or None
        self._take_change()

    def _toggle(self):
        """
        Show or hide the fields.
        """
        self.is_open = not self.is_open
        self.show(self.run_count)

    def show_fields(self):
        """
        Open the fields where another AI is chosen and bring them into sight.
        """
        if not self.is_open:
            self._toggle()
        self.fields_box.run_method('scrollIntoView', {'block': 'nearest'})

    def _add_fields(self):
        """
        Add the fields in the order in which the line names them.
        """
        self.source_field.render()
        with PropertySheet.add_row(say('At once')) as self.parallel_row:
            parallel_input: ui.number = ui.number(
                value=self.task.parallel,
                min=1,
                max=50,
                format='%d',
                on_change=self._set_parallel,
            )
            parallel_input.props('outlined dense').classes('ai-number')
            PropertySheet.name_control(parallel_input, say('Runs at once'))
            ui.label(say(AT_ONCE_HINT)).classes('hint')
        with PropertySheet.add_row(say('Limit')):
            limit_input: ui.number = ui.number(
                value=self.task.start_limit_usd,
                min=0.01,
                placeholder=say('money|none'),
                prefix='$',
                on_change=self._set_limit,
            )
            limit_input.props('outlined dense').classes('ai-number')
            PropertySheet.name_control(
                limit_input,
                say('Limit of a whole start'),
            )
            settings: Settings = self.service.manager.store.settings
            ui.label(
                say(
                    'For the whole start: once it is spent, new runs wait for your word. Each run '
                    'also asks you after {cost}.',
                    cost=ModelField.format_cost(settings.ai_max_cost_usd),
                ),
            ).classes('hint')
        with PropertySheet.add_row(say('Window')):
            ui.switch(
                say('Work without a window'),
                value=self.task.is_headless,
                on_change=self._set_headless,
            ).props('dense')
        with PropertySheet.add_row(say('After it')) as self.after_row:
            after_select: ui.select = ui.select(
                say_titles(AFTER_RUN_TITLES),
                value=self.task.after_run.value,
                on_change=self._set_after_run,
            )
            after_select.props('outlined dense options-dense')
            PropertySheet.name_control(
                after_select,
                say('What happens to the browser after the run'),
            )
            ui.label(say(AFTER_RUN_HINT)).classes('hint')

    def render(self, task: AiTask):
        """
        Add the line with its fields to the current container.
        """
        self.task = task
        self.is_open = not self.service.manager.store.settings.ai_sources
        with PropertySheet.add_row(say('AI, window')):
            with ui.element('div').classes('sheet-line words-line'):
                self.words_label = ui.label().classes('words')
                self.change_button = Buttons.link(
                    say('Change'),
                    on_click=self._toggle,
                )
            self.hint_label = ui.label().classes('hint')
            self.window_label = ui.label().classes('hint warn')
        self.fields_box = ui.element('div').classes('sheet')
        with self.fields_box:
            self._add_fields()
        self.source_field.model_field.problem_label.set_visibility(False)
