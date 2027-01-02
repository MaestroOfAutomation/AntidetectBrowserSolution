from collections.abc import Callable
from functools import partial
from pathlib import Path

from nicegui import ui

from antidetect.ai.service import AiService
from antidetect.gui.ai_settings import SourceDialog
from antidetect.gui.constants import (
    FIRST_RUN_HINT,
    FIRST_RUN_STEPS,
    FIRST_TASK_PLACEHOLDER,
    FIRST_TASK_TEXT,
    NEED_AI_TEXT,
    OWN_AGENT_TEXT,
    TASK_EXAMPLES,
)
from antidetect.gui.language import say
from antidetect.gui.structures import TaskExample
from antidetect.gui.widgets import Buttons, PropertySheet
from antidetect.structures import AiSource


class FirstTask:
    """
    Page without tasks with a field for the first one and examples.
    """

    def __init__(
        self,
        service: AiService,
        on_next: Callable[[str, TaskExample | None], object],
        on_connect_agent: Callable[[], object] | None,
    ):
        self.service: AiService = service
        self.on_next: Callable[[str, TaskExample | None], object] = on_next
        self.on_connect_agent: Callable[[], object] | None = on_connect_agent
        self.source_dialog: SourceDialog = SourceDialog(
            service=service,
            on_save=self._take_source,
        )
        self.example: TaskExample | None = None
        self.text_input: ui.textarea | None = None
        self.source_box: ui.element | None = None

    def show(self):
        """
        Show the way to an AI until one is connected.
        """
        has_sources: bool = bool(self.service.manager.store.settings.ai_sources)
        self.source_box.set_visibility(not has_sources)

    async def _take_source(self, _source: AiSource):
        """
        Show the page without the way to an AI once one is connected.
        """
        self.show()

    def _take_example(self, example: TaskExample):
        """
        Put the text of an example into the field.
        """
        self.example = example
        self.text_input.set_value(say(example.prompt))
        self.text_input.run_method('focus')

    def _open_form(self):
        """
        Go on to the profiles with the text, an example brings its values along.
        """
        text: str = (self.text_input.value or '').strip()
        example: TaskExample | None = self.example
        if example and text != say(example.prompt):
            example = None
        self.on_next(text, example)

    def _add_source(self):
        """
        Add the way to an AI and to the agent that the person has.
        """
        with ui.element('div').classes('first-source') as self.source_box:
            with ui.element('div').classes('first-card'):
                with ui.element('div'):
                    ui.label(say('It needs an AI')).classes('name')
                    ui.label(say(NEED_AI_TEXT)).classes('muted')
                Buttons.default(
                    say('Connect an AI…'),
                    on_click=partial(self.source_dialog.show, None),
                )
            if self.on_connect_agent:
                with ui.element('div').classes('hint-line'):
                    ui.label(say(OWN_AGENT_TEXT)).classes('hint')
                    Buttons.link(
                        say('Connect it instead'),
                        on_click=self.on_connect_agent,
                    )

    def _add_picture(self):
        """
        Add how a run looks.
        """
        picture: str = Path(__file__).with_name('first_run.svg').read_text(
            encoding='utf-8',
        )
        with ui.element('div').classes('first-picture'):
            ui.html(picture, sanitize=False).props('aria-hidden=true')
            for moment, text in FIRST_RUN_STEPS:
                with ui.element('div').classes('first-step'):
                    ui.label(moment).classes('hint')
                    ui.label(say(text))
            ui.label(say(FIRST_RUN_HINT)).classes('hint')

    def _add_examples(self):
        """
        Add the examples with their texts.
        """
        ui.label(say('Or take an example')).classes('section-title')
        has_profiles: bool = bool(self.service.manager.store.profile_by_id)
        with ui.element('div').classes('first-examples'):
            for example in TASK_EXAMPLES:
                if example.needs_own_profiles and not has_profiles:
                    continue

                card: ui.element = ui.element('button').classes('first-example')
                card.on('click', partial(self._take_example, example))
                with card:
                    ui.label(say(example.title)).classes('name')
                    ui.label(say(example.prompt)).classes('hint')

    def render(self):
        """
        Add the page to the current container.
        """
        with ui.element('div').classes('first-task'):
            ui.label(say(FIRST_TASK_TEXT)).classes('muted')
            with ui.element('div').classes('first-top'):
                with ui.element('div').classes('first-words'):
                    self.text_input = ui.textarea(
                        placeholder=say(FIRST_TASK_PLACEHOLDER),
                    )
                    self.text_input.props('outlined dense autogrow')
                    PropertySheet.name_control(self.text_input, say('What to do'))
                    with ui.element('div').classes('sheet-line'):
                        Buttons.primary(say('step|Next'), on_click=self._open_form)
                        ui.label(
                            say('Then choose the profiles. Nothing starts yet'),
                        ).classes('hint')
                    self._add_source()
                self._add_picture()
            self._add_examples()
        self.show()
