from functools import partial

from nicegui import ui

from antidetect.gui.constants import DEED_TEXT_BY_VERB
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.launch import ProfileStarter
from antidetect.gui.state import GuiState
from antidetect.gui.warm_up_dialog import WarmUpDialog
from antidetect.gui.warm_up_words import WarmUpWords
from antidetect.gui.widgets import Buttons
from antidetect.structures import Profile
from antidetect.warm_up.service import WarmUpService
from antidetect.warm_up.structures import DeedLine, WarmUpRun, WarmUpStatus


class WarmUpJournal:
    """
    Window with what a profile does in its warm-up.
    """

    def __init__(
        self,
        state: GuiState,
        starter: ProfileStarter,
        run: WarmUpRun,
    ):
        self.state: GuiState = state
        self.starter: ProfileStarter = starter
        self.service: WarmUpService = state.warm_up
        self.words: WarmUpWords = WarmUpWords(state)
        self.run: WarmUpRun = run
        self.shown_count: int = 0
        self.refresh_interval_s: float = 0.5
        self.dialog: ui.dialog | None = None
        self.state_label: ui.label | None = None
        self.stop_button: ui.button | None = None
        self.repeat_button: ui.button | None = None
        self.warning_label: ui.label | None = None
        self.scroll_box: ui.element | None = None
        self.deed_box: ui.element | None = None

    def _generate_state(self) -> str:
        """
        Generate the first line: 'Working, 4 of 10 min', 'Done: 4 searches, 143 new cookies'.
        """
        if self.run.status is WarmUpStatus.WORKING:
            return say(
                'Working, {progress}',
                progress=self.words.generate_progress(self.run),
            )

        counts: str = Formatter.deeds(
            counts=self.run.counts,
            cookie_count=self.run.new_cookie_count,
        )
        if self.run.status is WarmUpStatus.DONE:
            return say('Done: {counts}', counts=counts)

        if self.run.status is WarmUpStatus.STOPPED:
            parts: tuple[str, ...] = (
                say('Stopped'),
                say_finished(self.run.reason),
                counts,
            )

            return '. '.join(filter(None, parts))

        return self.words.generate_text(self.run)

    @staticmethod
    def _add_line(deed_line: DeedLine):
        """
        Add a line about a deed with its time.
        """
        ui.label(f'{deed_line.at.astimezone():%H:%M}').classes('mono muted')
        verb, _, text = deed_line.text.partition(' ')
        line: str = say_finished(deed_line.text)
        if verb in DEED_TEXT_BY_VERB:
            line = say(DEED_TEXT_BY_VERB[verb], text=text)
        text_label: ui.label = ui.label(line).classes('path')
        if deed_line.has_problem:
            text_label.classes('muted')

    def _refresh(self):
        """
        Show the state and the deeds that are new since the last look.
        """
        is_busy: bool = self.service.is_busy(self.run.profile_id)
        self.state_label.set_text(self._generate_state())
        self.stop_button.set_visibility(is_busy)
        self.repeat_button.set_visibility(not is_busy)
        self.warning_label.set_text(Formatter.sentences(map(say_finished, self.run.warnings)))
        self.warning_label.set_visibility(bool(self.run.warnings))
        self.scroll_box.set_visibility(is_busy or bool(self.run.deeds))
        with self.deed_box:
            for deed_line in self.run.list_lines(self.shown_count):
                self._add_line(deed_line)
        self.shown_count = len(self.run.deeds)

    def _repeat(self):
        """
        Close the journal and ask for the wishes of the next warm-up.
        """
        profile: Profile = self.state.manager.store.get_profile(
            self.run.profile_id,
        )
        self.dialog.close()
        # Trap: a `ui.dialog` made inside this one goes away together with it.
        with ui.context.client:
            WarmUpDialog(
                state=self.state,
                starter=self.starter,
                profiles=[profile],
            ).show()

    def show(self):
        """
        Show the journal, it follows a warm-up that goes on.
        """
        with ui.dialog() as self.dialog, ui.card().props('flat').classes('dialog wide'):
            ui.label(
                say('Warm-up of {name}', name=self.run.profile_name),
            ).classes('dialog-title')
            with ui.element('div').classes('sheet-line'):
                self.state_label = ui.label().classes('path').props('role=status')
                self.stop_button = Buttons.link(
                    say('Stop'),
                    on_click=partial(self.service.stop, self.run.profile_id),
                )
                Buttons.disable_hidden(self.stop_button)
            self.warning_label = ui.label().classes('hint warn')
            with ui.element('div').classes('deeds') as self.scroll_box:
                self.deed_box = ui.element('div').classes('deed-lines')
            with ui.element('div').classes('dialog-buttons'):
                self.repeat_button = Buttons.quiet(
                    say('Warm up again…'),
                    on_click=self._repeat,
                )
                Buttons.primary(say('Close'), on_click=self.dialog.close)
            self._refresh()
            ui.timer(self.refresh_interval_s, self._refresh)
        self.dialog.on('hide', self.dialog.delete)
        self.dialog.open()
