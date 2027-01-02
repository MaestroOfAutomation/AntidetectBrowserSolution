from collections.abc import Callable
from functools import partial

from nicegui import ui
from nicegui.events import ValueChangeEventArguments

from antidetect.ai.service import AiService, AiUnavailableError
from antidetect.ai.structures import AiRun, RunStatus
from antidetect.gui.constants import SEND_HINT, SEND_KEY_HANDLER
from antidetect.gui.language import say
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Buttons, PropertySheet, Toast
from antidetect.structures import AiSource


class MessageField:
    """
    Field for the words of the person to a run.
    """

    def __init__(
        self,
        state: GuiState,
        run: AiRun,
        on_answer: Callable[[AiRun, str, str], object] | None = None,
    ):
        self.state: GuiState = state
        self.service: AiService = state.ai
        self.run: AiRun = run
        self.on_answer: Callable[[AiRun, str, str], object] | None = on_answer
        self.source_select: ui.select | None = None

    def _keep_draft(self, event: ValueChangeEventArguments):
        """
        Keep the words that are not sent yet while the person looks at other runs.
        """
        self.state.draft_by_run[self.run.run_id] = event.value or ''

    def say(self, text: str) -> bool:
        """
        Send words to the run, an ended one goes on with the chosen AI.
        """
        source_id: str = self.run.source_id
        if self.source_select:
            source_id = self.source_select.value or ''
        model: str = self.run.model
        source: AiSource | None = self.service.find_source(source_id)
        if source and source_id != self.run.source_id:
            model = source.model
        try:
            self.service.say(
                run=self.run,
                text=text,
                source_id=source_id,
                model=model,
            )

        except AiUnavailableError as error:
            Toast.error(str(error))
            return False

        return True

    def _send(self, text_input: ui.textarea):
        """
        Send the words of the field.
        """
        text: str = (text_input.value or '').strip()
        question: str = self.run.entries[-1].text
        is_answer: bool = self.run.status is RunStatus.ASKING
        if not text or not self.say(text):
            return

        text_input.set_value('')
        if is_answer and self.on_answer:
            self.on_answer(self.run, question, text)

    def _add_input(
        self,
        placeholder: str,
        on_send: Callable[[ui.textarea], object] | None,
    ) -> ui.textarea:
        """
        Add the field, Enter sends its words.
        """
        text_input: ui.textarea = ui.textarea(
            value=self.state.draft_by_run.get(self.run.run_id, ''),
            placeholder=placeholder,
            on_change=self._keep_draft,
        )
        text_input.props('outlined dense autogrow')
        if on_send:
            text_input.on(
                'keydown.enter',
                partial(on_send, text_input),
                js_handler=SEND_KEY_HANDLER,
            )
        PropertySheet.name_control(text_input, say('Message to the AI'))

        return text_input

    def _add_line(
        self,
        placeholder: str,
        button_title: str,
        on_send: Callable[[ui.textarea], object],
        is_main: bool,
    ) -> ui.button:
        """
        Add the field with the button that sends its words.
        """
        text_input: ui.textarea = self._add_input(
            placeholder=placeholder,
            on_send=on_send,
        )
        add_button: Callable[..., ui.button] = (
            Buttons.primary
            if is_main
            else Buttons.default
        )
        send_button: ui.button = add_button(
            button_title,
            on_click=partial(on_send, text_input),
        )
        send_button.props['title'] = say(SEND_HINT)

        return send_button

    def _go_on(self, text_input: ui.textarea):
        """
        Let an ended run go on, the person can say nothing about it.
        """
        text: str = (text_input.value or '').strip()
        if self.say(text or 'Go on'):
            text_input.set_value('')

    def render_short(self):
        """
        Add the field for the answer to a question to the current container.
        """
        with ui.element('div').classes('typed-line'):
            text_input: ui.textarea = self._add_input(
                placeholder=say('Answer'),
                on_send=self._send,
            )
            Buttons.icon(
                icon='send',
                label=say('Send'),
                on_click=partial(self._send, text_input),
            )

    def render_answer(self):
        """
        Add the field for the answer to a question with the main button of the page.
        """
        with ui.element('div').classes('say-line'):
            self._add_line(
                placeholder=say('Answer'),
                button_title=say('Send'),
                on_send=self._send,
                is_main=True,
            )

    def render_hint(self):
        """
        Add the field for words to an AI at work, the button is there once something is typed.
        """
        with ui.element('div').classes('say-line quiet'):
            self._add_line(
                placeholder=say('Tell the AI something'),
                button_title=say('Send'),
                on_send=self._send,
                is_main=False,
            )

    def render_note(self):
        """
        Add the field for what the AI reads once it has its page again.
        """
        text_input: ui.textarea = self._add_input(
            placeholder=say('I signed in, go on with the price'),
            on_send=None,
        )
        text_input.classes('say-note')
        PropertySheet.name_control(text_input, say('What should it know?'))

    def render_next(self, placeholder: str):
        """
        Add the field that lets an ended run go on, with another AI when there is a choice.
        """
        source_titles: dict[str, str] = {
            source.source_id: source.name
            for source in self.state.manager.store.settings.ai_sources
        }
        with ui.element('div').classes('say-line') as line_box:
            if self.run.is_cut_short:
                line_box.classes('quiet')
            self._add_line(
                placeholder=placeholder,
                button_title=say('Go on'),
                on_send=self._go_on,
                is_main=False,
            )
        if not set(source_titles) - {self.run.source_id}:
            return

        source_id: str = next(iter(source_titles))
        if self.run.source_id in source_titles:
            source_id = self.run.source_id
        with ui.element('div').classes('say-with'):
            ui.label(say('Goes on with')).classes('hint')
            self.source_select = ui.select(source_titles, value=source_id)
            self.source_select.props('borderless dense options-dense', remove='outlined')
            PropertySheet.name_control(self.source_select, say('AI that goes on'))
