import html
import re
from collections.abc import Callable
from functools import partial

from nicegui import ui
from nicegui.events import ValueChangeEventArguments

from antidetect.ai.structures import AiTask, ValueKind, ValueSource
from antidetect.ai.value_book import PLACEHOLDER_PATTERN
from antidetect.gui.constants import (
    MADE_UP_SITE_PATTERN,
    MADE_UP_SITE_TEXT,
    TASK_EXAMPLES,
    TASK_PLACEHOLDER,
    TASK_VALUES_HINT,
)
from antidetect.gui.language import say
from antidetect.gui.structures import TaskExample
from antidetect.gui.widgets import Buttons, PropertySheet


class PromptField:
    """
    Text of a task with its values marked, and examples until the person writes.
    """

    def __init__(
        self,
        on_change: Callable[[str], object],
        on_example: Callable[[TaskExample], object],
    ):
        self.on_change: Callable[[str], object] = on_change
        self.on_example: Callable[[TaskExample], object] = on_example
        self.input: ui.textarea | None = None
        self.marks: ui.html | None = None
        self.example_box: ui.element | None = None
        self.site_label: ui.label | None = None

    @staticmethod
    def generate_marks(task: AiTask) -> str:
        """
        Generate the text with its values marked: '<mark class="found">{price}</mark>'.
        """
        parts: list[str] = []
        end: int = 0
        for name_match in PLACEHOLDER_PATTERN.finditer(task.prompt):
            source: ValueSource | None = task.source_by_name.get(name_match[1])
            kind: ValueKind | None = source.kind if source else None
            look: str = 'found' if kind is ValueKind.FOUND else 'given'
            name: str = html.escape(name_match[0])
            parts.extend([
                html.escape(task.prompt[end:name_match.start()]),
                f'<mark class="{look}">{name}</mark>',
            ])
            end = name_match.end()

        return ''.join([*parts, html.escape(task.prompt[end:])])

    def show(self, task: AiTask):
        """
        Show the marks of the values, and the made up address that an example leaves.
        """
        self.marks.set_content(self.generate_marks(task))
        prompt: str = task.prompt.strip()
        prompts: set[str] = {'', *(say(example.prompt) for example in TASK_EXAMPLES)}
        self.example_box.set_visibility(prompt in prompts)
        site: re.Match[str] | None = re.search(MADE_UP_SITE_PATTERN, prompt)
        self.site_label.set_text(say(MADE_UP_SITE_TEXT, site=site.group()) if site else '')

    def _take_text(self, event: ValueChangeEventArguments):
        """
        Report what the person has typed.
        """
        self.on_change(event.value or '')

    def render(self, task: AiTask, has_profiles: bool):
        """
        Add the field to the current container.
        """
        with PropertySheet.add_row(say('What to do')):
            with ui.element('div').classes('prompt-paper'):
                self.marks = ui.html(sanitize=False).classes('prompt-marks')
                self.marks.props('aria-hidden=true')
                self.input = ui.textarea(
                    value=task.prompt,
                    placeholder=say(TASK_PLACEHOLDER),
                    on_change=self._take_text,
                )
                self.input.props('outlined dense autogrow')
                PropertySheet.name_control(self.input, say('What to do'))
            self.site_label = ui.label().classes('hint warn')
            with ui.element('div').classes('sheet-line tag-links') as self.example_box:
                ui.label(say('Examples:')).classes('hint')
                for example in TASK_EXAMPLES:
                    if example.needs_own_profiles and not has_profiles:
                        continue

                    Buttons.link(
                        say(example.title),
                        on_click=partial(self.on_example, example),
                    )
            ui.label(say(TASK_VALUES_HINT)).classes('hint')
        self.show(task)
