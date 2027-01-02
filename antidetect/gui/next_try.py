from collections.abc import Callable
from functools import partial

from nicegui import ui

from antidetect.ai.next_try import NextTry
from antidetect.ai.service import AiService, AiUnavailableError
from antidetect.ai.structures import AiRun, AiTask, TryValue, ValueKind, Verdict
from antidetect.ai.value_book import ValueBook
from antidetect.gui.constants import (
    MAYBE_SENT_TEXT,
    SAME_NUMBER_HINT,
    TRY_ALL_TEXT,
    TRY_KEEPS_TEXT,
)
from antidetect.gui.language import say, say_finished
from antidetect.gui.run_results import RunResults
from antidetect.gui.run_words import RunWords
from antidetect.gui.widgets import Buttons, PropertySheet, Toast


class NewProfilesButton:
    """
    Button that leaves another try for the form, runs of a task with new profiles can have others.
    """

    def __init__(
        self,
        service: AiService,
        on_press: Callable[[list[AiRun]], object],
    ):
        self.service: AiService = service
        self.on_press: Callable[[list[AiRun]], object] = on_press

    def _press(self, dialog: ui.dialog, runs: list[AiRun]):
        """
        Close the dialog and open the form for the runs.
        """
        dialog.close()
        self.on_press(runs)

    def render(self, dialog: ui.dialog, runs: list[AiRun]):
        """
        Add the button to the left end of the buttons of a dialog.
        """
        task: AiTask = self.service.task_by_id[runs[0].task_id]
        if not task.uses_new_profiles:
            return

        Buttons.quiet(
            say('In new profiles…') if len(runs) > 1 else say('In a new profile…'),
            on_click=partial(self._press, dialog, runs),
        )
        ui.element('div').classes('space')


class TryAgainDialog:
    """
    Another try of one run, its values can change before it.
    """

    def __init__(
        self,
        service: AiService,
        on_start: Callable[[AiRun], object],
        on_new_profiles: Callable[[list[AiRun]], object],
    ):
        self.service: AiService = service
        self.on_start: Callable[[AiRun], object] = on_start
        self.new_profiles_button: NewProfilesButton = NewProfilesButton(
            service=service,
            on_press=on_new_profiles,
        )
        self.run: AiRun | None = None
        self.next_try: NextTry | None = None
        self.input_by_name: dict[str, ui.input] = {}
        self.dialog: ui.dialog | None = None
        self.refusal_label: ui.label | None = None

    def _list_field_names(self) -> list[str]:
        """
        Return the values that the person can change here.
        """
        return [
            name
            for name, value in self.next_try.value_by_name.items()
            if value.source.can_be_typed
        ]

    def _has_own_values(self) -> bool:
        """
        Check if the person types some of the values into the task, a script gives its own ones.
        """
        return not self.run.is_from_script and any(
            value.source.kind is ValueKind.OWN
            for value in self.next_try.value_by_name.values()
        )

    @staticmethod
    def _generate_placeholder(value: TryValue) -> str:
        """
        Generate the hint of an empty field 'Next line of emails'.
        """
        if value.source.kind is ValueKind.LIST:
            return say('Next line of {name}', name=value.source.list_name)

        if value.source.kind is ValueKind.MADE:
            return say('The AI makes another one')

        if value.source.kind is ValueKind.PASSWORD:
            return say('Another random password')

        return ''

    def _list_changes(self) -> dict[str, str]:
        """
        Return the texts that the person has changed.
        """
        text_by_name: dict[str, str] = {
            name: (text_input.value or '').strip()
            for name, text_input in self.input_by_name.items()
        }

        return {
            name: text
            for name, text in text_by_name.items()
            if text != self.next_try.value_by_name[name].text
        }

    def _start(self):
        """
        Start the try, a missing value is named beside the button.
        """
        try:
            next_run: AiRun = self.service.try_again(
                run=self.run,
                text_by_name=self._list_changes(),
            )

        except AiUnavailableError as error:
            if not self.dialog:
                Toast.error(str(error))
                return

            self.refusal_label.set_text(say_finished(str(error)))
            self.refusal_label.set_visibility(True)
            return

        if self.dialog:
            self.dialog.close()
        self.on_start(next_run)

    def _add_field(self, name: str, book: ValueBook):
        """
        Add the field of a value with its last text.
        """
        value: TryValue = self.next_try.value_by_name[name]
        is_secret: bool = book.is_secret(name) or value.source.is_hidden
        text_input: ui.input = ui.input(
            value=value.text,
            placeholder=self._generate_placeholder(value),
            password=is_secret,
            password_toggle_button=is_secret,
        )
        text_input.props('outlined dense autocomplete=off spellcheck=false')
        text_input.on('keydown.enter', self._start)
        PropertySheet.name_control(text_input, name)
        self.input_by_name[name] = text_input

    def _add_values(self):
        """
        Add the values of the run, a number that is paid stays and needs no other one.
        """
        book: ValueBook = RunResults.generate_book(self.run)
        field_names: list[str] = self._list_field_names()
        with ui.element('div').classes('sheet'):
            for name, value in self.next_try.value_by_name.items():
                if name in field_names:
                    with PropertySheet.add_row(name):
                        self._add_field(name=name, book=book)
                elif value.source.kind is ValueKind.NUMBER and value.text:
                    with PropertySheet.add_row(name):
                        ui.label(value.text)
                        ui.label(say(SAME_NUMBER_HINT)).classes('hint')
            if self._has_own_values():
                with PropertySheet.add_row(''):
                    ui.label(say(TRY_KEEPS_TEXT)).classes('hint')

    def show(self, run: AiRun):
        """
        Ask what has to change, a failed run without values starts at once.
        """
        self.run = run
        self.dialog = None
        self.input_by_name = {}
        try:
            self.next_try = self.service.plan_next_try(run)

        except AiUnavailableError as error:
            Toast.error(str(error))
            return

        is_unclear: bool = run.verdict is Verdict.UNCLEAR
        if not is_unclear and not self._list_field_names():
            self._start()
            return

        with ui.dialog() as self.dialog, ui.card().props('flat').classes('dialog'):
            title: str = say('Try again in {name}?', name=run.profile_name)
            ui.label(title).classes('dialog-title')
            if is_unclear:
                ui.label(say(MAYBE_SENT_TEXT)).classes('dialog-text warn')
            self._add_values()
            self.refusal_label = ui.label().classes('hint bad').props('role=alert')
            self.refusal_label.set_visibility(False)
            with ui.element('div').classes('dialog-buttons'):
                self.new_profiles_button.render(dialog=self.dialog, runs=[run])
                Buttons.quiet(say('Cancel'), on_click=self.dialog.close)
                Buttons.primary(say('Try again'), on_click=self._start)
        self.dialog.on('hide', self.dialog.delete)
        self.dialog.open()


class TryAllDialog:
    """
    Another try of all runs of a start that did not succeed, the unclear ones only after a word.
    """

    def __init__(
        self,
        service: AiService,
        on_start: Callable[[], object],
        on_new_profiles: Callable[[list[AiRun]], object],
    ):
        self.service: AiService = service
        self.on_start: Callable[[], object] = on_start
        self.new_profiles_button: NewProfilesButton = NewProfilesButton(
            service=service,
            on_press=on_new_profiles,
        )
        self.failed_runs: list[AiRun] = []
        self.unclear_runs: list[AiRun] = []
        self.start_button: ui.button | None = None

    def _list_runs(self, has_unclear: bool) -> list[AiRun]:
        """
        Return the runs that start again.
        """
        return self.failed_runs + (self.unclear_runs if has_unclear else [])

    def _show_count(self, has_unclear: bool):
        """
        Show on the button how many runs start.
        """
        runs: list[AiRun] = self._list_runs(has_unclear)
        self.start_button.set_text(say('Try {count} again', count=len(runs)))

    def _start(self, dialog: ui.dialog, unclear_box: ui.checkbox | None):
        """
        Start the runs and say which of them cannot.
        """
        dialog.close()
        has_unclear: bool = unclear_box.value if unclear_box else True
        runs: list[AiRun] = self._list_runs(has_unclear)
        problems: list[str] = self.service.try_all_again(runs)
        if problems:
            Toast.show_until_closed('\n'.join(map(say_finished, problems)))
        self.on_start()

    def show(self, runs: list[AiRun]):
        """
        Ask before several runs start again.
        """
        self.unclear_runs = [
            run
            for run in runs
            if run.verdict is Verdict.UNCLEAR
        ]
        self.failed_runs = [
            run
            for run in runs
            if run.verdict is not Verdict.UNCLEAR
        ]
        unclear_box: ui.checkbox | None = None
        with ui.dialog() as dialog, ui.card().props('flat').classes('dialog'):
            ui.label(say('Try again?')).classes('dialog-title')
            ui.label(say(TRY_ALL_TEXT)).classes('dialog-text')
            if self.unclear_runs and self.failed_runs:
                unclear_box = ui.checkbox(
                    say(
                        'Also {count} unclear: they may have sent the form already',
                        count=len(self.unclear_runs),
                    ),
                    on_change=lambda event: self._show_count(event.value),
                ).props('dense')
            elif self.unclear_runs:
                ui.label(say(MAYBE_SENT_TEXT)).classes('dialog-text warn')
            with ui.element('div').classes('dialog-buttons'):
                self.new_profiles_button.render(dialog=dialog, runs=runs)
                Buttons.quiet(say('Cancel'), on_click=dialog.close)
                self.start_button = Buttons.primary(
                    '',
                    on_click=partial(
                        self._start,
                        dialog=dialog,
                        unclear_box=unclear_box,
                    ),
                )
        self._show_count(has_unclear=unclear_box is None)
        dialog.on('hide', dialog.delete)
        dialog.open()


class TriesLine:
    """
    Line above a run that was tried again, with the way to its other tries.
    """

    def __init__(self, service: AiService, on_open: Callable[[str], object]):
        self.service: AiService = service
        self.on_open: Callable[[str], object] = on_open
        self.words: RunWords = RunWords(service)
        self.shown_state: tuple[object, ...] = ()
        self.box: ui.element | None = None

    def show(self, run: AiRun):
        """
        Show which try a run is and how the one before it and the last one have ended.
        """
        tries: list[AiRun] = self.service.list_tries(run)
        self.box.set_visibility(len(tries) > 1)
        outcomes: list[str] = [self.words.describe(other)[0] for other in tries]
        state: tuple[object, ...] = (run.run_id, *outcomes)
        # Trap: the click on a link that is drawn again between 'mousedown' and 'mouseup' is lost.
        if state == self.shown_state:
            return

        self.shown_state = state
        index: int = tries.index(run)
        self.box.clear()
        with self.box:
            ui.label(
                say(
                    'Try {index} of {total}',
                    index=index + 1,
                    total=len(tries),
                ),
            )
            if index:
                Buttons.link(
                    say('The one before: {outcome}', outcome=outcomes[index - 1]),
                    on_click=partial(self.on_open, tries[index - 1].run_id),
                )
            if index + 1 < len(tries):
                Buttons.link(
                    say('The last one: {outcome}', outcome=outcomes[-1]),
                    on_click=partial(self.on_open, tries[-1].run_id),
                )

    def render(self):
        """
        Add the line to the current container.
        """
        self.shown_state = ()
        self.box = ui.element('div').classes('run-offer same')
