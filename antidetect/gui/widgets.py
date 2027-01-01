import json
import os
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import Protocol

from nicegui import ui
from nicegui.events import GenericEventArguments

from antidetect.gui.autosave import Autosave
from antidetect.gui.constants import (
    FILE_DROP_HANDLER,
    FOLDER_OPENER_BY_PLATFORM,
    PICKER_LEFT_HANDLER,
    SEVERAL_MATCH_ERROR,
    TEXT_OPENER_BY_PLATFORM,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.structures import generate_short_id


class Buttons:
    """
    Buttons in the looks of the app, one primary button on a screen.
    """

    @staticmethod
    def _click(dialog: ui.dialog, on_click: Callable[[], object]) -> object:
        """
        Call on_click unless the dialog is closed already.
        """
        # Chrome sends the second click of a double click after the first one has closed the dialog.
        return on_click() if dialog.value else None

    @classmethod
    def _add(
        cls,
        title: str,
        on_click: Callable[..., object] | None,
        look: str,
        icon: str | None = None,
    ) -> ui.button:
        """
        Add a button of a look.
        """
        icon_name: str | None = f'sym_o_{icon}' if icon else None
        button: ui.button = ui.button(title, icon=icon_name, color=None)
        button.props('flat no-caps').classes(f'btn-{look}')
        dialogs: list[ui.dialog] = [
            element
            for element in button.ancestors()
            if isinstance(element, ui.dialog)
        ]
        if on_click and dialogs:
            on_click = partial(cls._click, dialogs[0], on_click)
        if on_click:
            button.on_click(on_click)

        return button

    @classmethod
    def primary(
        cls,
        title: str,
        on_click: Callable[..., object],
        icon: str | None = None,
    ) -> ui.button:
        """
        Add the main button of a screen.
        """
        return cls._add(title=title, on_click=on_click, look='primary', icon=icon)

    @classmethod
    def default(
        cls,
        title: str,
        on_click: Callable[..., object] | None = None,
        icon: str | None = None,
    ) -> ui.button:
        """
        Add a button with a border.
        """
        return cls._add(title=title, on_click=on_click, look='default', icon=icon)

    @classmethod
    def quiet(
        cls,
        title: str,
        on_click: Callable[..., object] | None = None,
        icon: str | None = None,
    ) -> ui.button:
        """
        Add a button without a border.
        """
        return cls._add(title=title, on_click=on_click, look='quiet', icon=icon)

    @classmethod
    def link(
        cls,
        title: str,
        on_click: Callable[..., object] | None = None,
    ) -> ui.button:
        """
        Add a button inside a line of text.
        """
        return cls._add(title=title, on_click=on_click, look='link')

    @classmethod
    def danger(cls, title: str, on_click: Callable[..., object]) -> ui.button:
        """
        Add the button that deletes, for confirm dialogs only.
        """
        return cls._add(title=title, on_click=on_click, look='danger')

    @classmethod
    def close(cls, on_click: Callable[..., object]) -> ui.button:
        """
        Add the button that closes a dialog with nothing to save.
        """
        return cls._add(title=say('Close'), on_click=on_click, look='default')

    @staticmethod
    def icon(
        icon: str,
        label: str,
        on_click: Callable[..., object] | None = None,
    ) -> ui.button:
        """
        Add a button with an icon alone and its name for screen readers.
        """
        button: ui.button = ui.button(icon=f'sym_o_{icon}', on_click=on_click, color=None)
        button.props('flat').classes('btn-icon')
        button.props['aria-label'] = label
        button.props['title'] = label

        return button

    @staticmethod
    def disable_hidden(button: ui.button):
        """
        Disable a button at the top of a dialog while it is hidden.
        """
        # Trap: Quasar gives the focus of a dialog back to its first '[tabindex]', a hidden one lets
        # Tab out to the page behind.
        button.bind_enabled_from(button, 'visible')


class FolderOpener:
    """
    Folders of the app shown in the file manager of this computer.
    """

    @staticmethod
    def open_item(item: str):
        """
        Open a folder, a file or a link in the program that this computer has for it.
        """
        if sys.platform == 'win32':
            os.startfile(item)
        else:
            opener: str = FOLDER_OPENER_BY_PLATFORM.get(sys.platform, 'xdg-open')
            subprocess.Popen([opener, item])

    @classmethod
    def open_text(cls, path: Path):
        """
        Open a text file in the editor of this computer.
        """
        command: tuple[str, ...] = TEXT_OPENER_BY_PLATFORM.get(sys.platform, ('xdg-open',))
        try:
            subprocess.Popen([*command, str(path)])

        except OSError as error:
            Toast.error(say('The file did not open: {error}', error=error))

    @classmethod
    def open_folder(cls, path: Path):
        """
        Open a folder, a missing one is created first.
        """
        path.mkdir(parents=True, exist_ok=True)
        try:
            cls.open_item(str(path))

        except OSError as error:
            Toast.error(
                say('The folder did not open: {reason}.', reason=Formatter.save_error(error)),
            )


class PageParts:
    """
    Parts that the pages of the window share.
    """

    @staticmethod
    def add_header(title: str) -> ui.element:
        """
        Add the bar at the top of a page with the title, the tools of the page go into it.
        """
        header: ui.element = ui.element('div').classes('page-header')
        with header:
            ui.label(title).classes('page-title')

        return header

    @staticmethod
    def add_search(label: str, on_change: Callable[..., object]) -> ui.input:
        """
        Add the search field, its label says what it looks through.
        """
        search_input: ui.input = ui.input(
            placeholder=say('Search'),
            on_change=on_change,
        )
        search_input.props('clearable clear-icon=sym_o_close').classes('search')
        search_input.props['aria-label'] = label
        shortcut: str = say('Shortcut: /')
        search_input.props['title'] = f'{label}\n{shortcut}'
        search_input.add_slot('prepend', '<q-icon name="sym_o_search"></q-icon>')

        return search_input

    @staticmethod
    def add_main_button(
        title: str,
        hint: str,
        on_click: Callable[..., object],
    ) -> ui.button:
        """
        Add the button of a page that makes a new entry, the key N presses it too.
        """
        button: ui.button = Buttons.primary(title, on_click=on_click, icon='add')
        button.classes('page-main-action').props['aria-label'] = title
        button.props['title'] = hint

        return button

    @staticmethod
    def add_empty(title: str, text: str) -> ui.element:
        """
        Add what a page without entries says, the first steps go into it.
        """
        box: ui.element = ui.element('div').classes('first-run')
        with box, ui.element('div'):
            ui.label(title).classes('page-title')
            ui.label(text)

        return box


class PropertySheet:
    """
    Rows with the label on the left and the control on the right.
    """

    @staticmethod
    def add_section(title: str, part: str = '') -> ui.element:
        """
        Add a section of a page with its title, links find it by `part`.
        """
        section: ui.element = ui.element('div').classes('settings-section')
        if part:
            section.props['data-part'] = part
        with section:
            ui.label(title).classes('section-title')

        return section

    @staticmethod
    def add_title(title: str):
        """
        Add the title of a group of rows.
        """
        ui.label(title).classes('section-title')

    @staticmethod
    @contextmanager
    def add_row(title: str) -> Iterator[ui.element]:
        """
        Add a row and open its control cell.
        """
        with ui.element('div').classes('sheet-row') as row:
            ui.label(title).classes('sheet-label')
            with ui.element('div').classes('sheet-control'):
                yield row

    @staticmethod
    def _toggle(button: ui.button, sheet: ui.element):
        """
        Show or hide the sheet of a button.
        """
        sheet.set_visibility(not sheet.visible)
        button.props['aria-expanded'] = 'true' if sheet.visible else 'false'
        button.classes(toggle='expanded')

    @classmethod
    def open_sheet(cls, button: ui.button, sheet: ui.element):
        """
        Show the sheet of a button.
        """
        if not sheet.visible:
            cls._toggle(button=button, sheet=sheet)

    @classmethod
    def add_toggle(
        cls,
        title: str,
        sheet: ui.element,
        is_open: bool = False,
    ) -> ui.button:
        """
        Add a button that shows and hides a sheet of fields.
        """
        sheet.set_visibility(False)
        button: ui.button = Buttons.link(title)
        button.props('icon=sym_o_chevron_right aria-expanded=false').classes('btn-toggle')
        button.on_click(lambda: cls._toggle(button=button, sheet=sheet))
        if is_open:
            cls._toggle(button=button, sheet=sheet)

        return button

    @staticmethod
    def name_control(control: ui.element, title: str):
        """
        Give a control the name that screen readers say.
        """
        control.props['aria-label'] = title


class TagsForm(Protocol):
    """
    Form with tags.
    """
    tags: list[str]


class TagsField:
    """
    Tags of a form that keep a typed tag without Enter too.
    """

    def __init__(self, form: TagsForm):
        self.form: TagsForm = form
        self.typed_text: str = ''

    def take_typed(self):
        """
        Add the typed text to the tags.
        """
        tag: str = self.typed_text.strip()
        self.typed_text = ''
        if tag and tag not in self.form.tags:
            self.form.tags = [*self.form.tags, tag]

    def _remember_typed(self, event: GenericEventArguments):
        """
        Remember the text that is not a tag yet.
        """
        self.typed_text = event.args or ''

    def _take_left(self, event: GenericEventArguments):
        """
        Add the text that was in the field when the focus left it.
        """
        self.typed_text = event.args or ''
        self.take_typed()

    def render(self):
        """
        Add the field to the current container.
        """
        chips: ui.input_chips = ui.input_chips(new_value_mode='add-unique')
        chips.bind_value(self.form, 'tags')
        chips.props['placeholder'] = say('Enter adds a tag')
        chips.on('input-value', self._remember_typed)
        # Trap: q-select clears the typed text before its 'blur'.
        chips.on('focusout', self._take_left, js_handler='(event) => emit(event.target.value)')
        PropertySheet.name_control(control=chips, title=say('Tags'))


class TypedForm(Protocol):
    """
    Form with the reasons why typed texts are not saved.
    """
    problem_by_field: dict[str, str]


class TypedPicker:
    """
    Picker that takes a typed text without Enter too, or keeps it with the reason at the field.
    """

    def __init__(
        self,
        select: ui.select,
        form: TypedForm,
        field_name: str,
        wrong_text: str,
        add_value: Callable[[str], bool] | None = None,
    ):
        self.select: ui.select = select
        self.form: TypedForm = form
        self.field_name: str = field_name
        self.wrong_text: str = wrong_text
        self.add_value: Callable[[str], bool] | None = add_value
        self.typed_text: str | None = None
        select.on(
            'input',
            self._remember_typed,
            js_handler='(event) => emit(event.target.value)',
        )
        select.on('new-value', self._take_entered, js_handler='(text) => emit(text)')
        select.on('focusout', self._take_left, js_handler=PICKER_LEFT_HANDLER)
        select.on_value_change(self._forget_typed)

    def _forget_typed(self):
        """
        Forget the typed text and its problem, the picker has a value.
        """
        self.typed_text = None
        self.form.problem_by_field.pop(self.field_name, None)
        self.select.error = None

    def _get_label_by_value(self) -> dict[str, str]:
        """
        Return the texts of the options by their values.
        """
        options: dict[str, str] | list[str] = self.select.options
        if isinstance(options, dict):
            return options

        return {option: option for option in options}

    @staticmethod
    def _generate_key(text: str) -> str:
        """
        Generate the text to compare: 'America/New_York' -> 'america/new york'.
        """
        return ' '.join(text.replace('_', ' ').split()).casefold()

    def _find_exact(self, key: str) -> str | None:
        """
        Return the option with this label or value, first the picked one of the same label.
        """
        label_by_value: dict[str, str] = self._get_label_by_value()
        values: list[str] = list(label_by_value)
        if self.select.value in label_by_value:
            values.insert(0, self.select.value)
        for value in values:
            if key in (
                self._generate_key(label_by_value[value]),
                self._generate_key(value),
            ):
                return value

        return None

    def _list_partial(self, key: str) -> list[str]:
        """
        Return one option for every label with the text in it.
        """
        value_by_label: dict[str, str] = {}
        for value, label in self._get_label_by_value().items():
            if key in self._generate_key(label):
                value_by_label.setdefault(label, value)

        return list(value_by_label.values())

    def _take(self, text: str) -> str:
        """
        Give the picker the option or the new value of a text, return why it cannot.
        """
        key: str = self._generate_key(text)
        if not key:
            if self.select.props.get('clearable'):
                self.select.set_value(None)
            return ''

        value: str | None = self._find_exact(key)
        if value is None and self.add_value and self.add_value(text):
            return ''

        values: list[str] = self._list_partial(key)
        if value is not None:
            values = [value]
        if len(values) == 1:
            self.select.set_value(values[0])
            return ''

        if values:
            return say(SEVERAL_MATCH_ERROR, text=text.strip())

        return self.wrong_text

    def take_typed(self):
        """
        Take the text that is typed and not taken yet.
        """
        if self.typed_text is None:
            return

        problem: str = self._take(self.typed_text)
        self._forget_typed()
        if problem:
            self.form.problem_by_field[self.field_name] = problem
            self.select.error = problem

    def _show_text(self, text: str):
        """
        Close the list and show a text in the field.
        """
        # Workaround: q-select puts the label of its value back on 'blur' and after 'popup-hide'.
        self.select.client.run_javascript(
            f'const picker = getElement({self.select.id}).$refs.qRef; picker.hidePopup(); '
            f'setTimeout(() => picker.updateInputValue({json.dumps(text)}, true), 50);',
        )

    def _show_taken(self):
        """
        Show the label of the value in the field.
        """
        self._show_text(
            self._get_label_by_value().get(self.select.value, ''),
        )

    def _remember_typed(self, event: GenericEventArguments):
        """
        Remember the text that is not taken yet.
        """
        self.typed_text = event.args or ''

    def _take_entered(self, event: GenericEventArguments):
        """
        Take the text after Enter, the list stays open under a wrong one.
        """
        if self.typed_text is None:
            return

        self.typed_text = event.args or ''
        self.take_typed()
        if self.field_name not in self.form.problem_by_field:
            self._show_taken()

    def _take_left(self, event: GenericEventArguments):
        """
        Take the text that was in the field when the focus left it, a wrong one stays there.
        """
        has_problem: bool = self.field_name in self.form.problem_by_field
        if self.typed_text is None and not has_problem:
            return

        self.typed_text = event.args or ''
        self.take_typed()
        if self.field_name in self.form.problem_by_field:
            self._show_text(event.args)
        else:
            self._show_taken()


class CodeBlock:
    """
    Command or code with a button that copies it.
    """

    @staticmethod
    def add(text: str, language: str):
        """
        Add a block to the current container.
        """
        block: ui.code = ui.code(text, language=language)
        block.copy_button.props('icon=sym_o_content_copy', remove='round size')
        block.copy_button.classes('btn-icon')
        block.copy_button.props['aria-label'] = say('Copy')
        block.copy_button.props['title'] = say('Copy')


class Segments:
    """
    Row of joined buttons, one of them pressed.
    """

    def __init__(
        self,
        titles: dict[str, str],
        on_pick: Callable[[str], object],
        label: str,
        is_plain: bool = False,
    ):
        self.titles: dict[str, str] = titles
        self.on_pick: Callable[[str], object] = on_pick
        self.label: str = label
        self.is_plain: bool = is_plain
        self.value: str = ''
        self.button_by_value: dict[str, ui.button] = {}
        self.count_label_by_value: dict[str, ui.label] = {}

    def press(self, value: str):
        """
        Show a button as the pressed one.
        """
        self.value = value
        for button_value, button in self.button_by_value.items():
            is_pressed: bool = button_value == value
            button.classes(add='pressed') if is_pressed else button.classes(remove='pressed')
            button.props['aria-pressed'] = 'true' if is_pressed else 'false'

    def _pick(self, value: str) -> object:
        """
        Press a button and report it.
        """
        if value == self.value:
            return None

        self.press(value)

        return self.on_pick(value)

    def show_counts(self, count_by_value: dict[str, int]):
        """
        Show a number behind the titles.
        """
        for value, count in count_by_value.items():
            self.count_label_by_value[value].set_text(str(count))

    def render(self, value: str):
        """
        Add the buttons to the current container.
        """
        group: ui.element = ui.element('div').classes('segments').props('role=group')
        group.props['aria-label'] = self.label
        if self.is_plain:
            group.classes('plain')
        with group:
            for button_value, title in self.titles.items():
                button: ui.button = ui.button(
                    title,
                    color=None,
                    on_click=lambda picked=button_value: self._pick(picked),
                )
                button.props('flat no-caps')
                self.button_by_value[button_value] = button
                if self.is_plain:
                    with button:
                        self.count_label_by_value[button_value] = ui.label().classes('count')
        self.press(value)


class SaveStatus:
    """
    Quiet state of a form that saves itself with the button that undoes the last change.
    """

    def __init__(self, autosave: Autosave):
        self.autosave: Autosave = autosave
        self.label: ui.label | None = None
        self.undo_button: ui.button | None = None

    def show(self, saved_text: str = 'Saved', has_other_undo: bool = False):
        """
        Show whether the form is saved, or why not, with one Undo of the last change on the page.
        """
        problem: str = self.autosave.problem
        text: str = say(saved_text)
        if problem:
            text = say('Not saved: {problem}', problem=Formatter.lower_start(problem))
        self.label.set_text(text)
        self.label.classes(add='bad', remove='muted') if problem else self.label.classes(
            add='muted',
            remove='bad',
        )
        self.undo_button.set_visibility(
            bool(self.autosave.steps) and not has_other_undo,
        )

    def _undo(self):
        """
        Bring back the values before the last change.
        """
        self.autosave.undo()
        self.show()

    def render(self):
        """
        Add the state and the button to the current container.
        """
        self.label = ui.label().classes('cut save-state').props('role=status')
        self.undo_button = Buttons.link(say('Undo'), on_click=self._undo)
        Buttons.disable_hidden(self.undo_button)
        self.show()


class Toast:
    """
    Notices about things that the page itself does not show.
    """

    @staticmethod
    def show(text: str):
        """
        Show a notice for some seconds.
        """
        ui.notify(text, position='bottom-left', timeout=5000)

    @staticmethod
    def show_until_closed(text: str):
        """
        Show a notice with several lines until it is closed.
        """
        ui.notify(
            text,
            position='bottom-left',
            multi_line=True,
            timeout=0,
            classes='notice-lines',
            actions=[{'label': say('Close'), 'noCaps': True}],
        )

    @staticmethod
    def error(text: str):
        """
        Show an error until it is closed.
        """
        ui.notify(
            say_finished(text),
            position='bottom-left',
            icon='sym_o_error',
            multi_line=True,
            timeout=0,
            # Quasar writes the text of 'closeBtn' in capitals: 'CLOSE'.
            actions=[{'label': say('Close'), 'noCaps': True}],
        )

    @staticmethod
    def _create(text: str, timeout_ms: int, script_by_title: dict[str, str]):
        """
        Show a notice with buttons that run JavaScript.
        """
        options: str = json.dumps({
            'message': text,
            'position': 'bottom-left',
            'timeout': timeout_ms,
            # Trap: with 'group' Quasar shows two equal notices as one with the second button.
            'group': False,
        })
        actions: str = ', '.join(
            f'{{label: {json.dumps(title)}, noCaps: true, handler: () => {script}}}'
            for title, script in script_by_title.items()
        )
        ui.run_javascript(
            f'Quasar.Notify.create({{...{options}, actions: [{actions}]}})',
        )

    @staticmethod
    def _generate_event(on_click: Callable[[], None]) -> str:
        """
        Generate the JavaScript that calls on_click.
        """
        event_name: str = f'click_{generate_short_id()}'
        ui.on(event_name, on_click)

        return f'emitEvent("{event_name}")'

    @classmethod
    def show_button(
        cls,
        text: str,
        button_title: str,
        on_click: Callable[[], None],
        timeout_ms: int = 0,
    ):
        """
        Show a notice with a button, without a time limit it stays until it is closed.
        """
        cls._create(
            text=text,
            timeout_ms=timeout_ms,
            script_by_title={
                button_title: cls._generate_event(on_click),
                say('Close'): '{}',
            },
        )

    @classmethod
    def show_undo(cls, text: str, on_undo: Callable[[], None]):
        """
        Show a notice with a button that undoes the change.
        """
        cls._create(
            text=text,
            timeout_ms=10000,
            script_by_title={say('Undo'): cls._generate_event(on_undo)},
        )


class FileDrop:
    """
    Files that a user drops on a dialog for its hidden upload.
    """

    @staticmethod
    def _answer(
        on_folder: Callable[[], None],
        event: GenericEventArguments,
    ):
        """
        Say which one of several dropped files the upload takes, a folder has no name here.
        """
        if not event.args:
            on_folder()
            return

        Toast.show(say('One file at a time: {name} is taken.', name=event.args))

    @classmethod
    def attach(
        cls,
        dialog: ui.element,
        upload: ui.upload,
        on_folder: Callable[[], None],
    ):
        """
        Give the files dropped on a dialog or a page to an upload, on_folder answers a folder.
        """
        # Chrome opens a dropped file in place of the app without it.
        dialog.on('dragover', js_handler='(event) => event.preventDefault()')
        dialog.on(
            'drop',
            handler=partial(cls._answer, on_folder),
            js_handler=FILE_DROP_HANDLER.replace('UPLOAD_ID', str(upload.id)),
        )


class ConfirmDialog:
    """
    Question before a change that has no undo.
    """

    @staticmethod
    def _confirm(dialog: ui.dialog, on_confirm: Callable[[], object]) -> object:
        """
        Close the question and call on_confirm.
        """
        dialog.close()

        return on_confirm()

    @classmethod
    def show(
        cls,
        title: str,
        text: str,
        button_title: str,
        on_confirm: Callable[[], object],
        cancel_title: str = 'Cancel',
        is_danger: bool = True,
        risky_title: str = '',
        on_risk: Callable[[], object] | None = None,
    ) -> ui.dialog:
        """
        Show the question and return its dialog, without `button_title` only the risk is left.
        """
        with ui.dialog() as dialog, ui.card().props('flat').classes('dialog'):
            ui.label(title).classes('dialog-title')
            if text:
                ui.label(text).classes('dialog-text')
            with ui.element('div').classes('dialog-buttons'):
                if on_risk:
                    risky_button: ui.button = Buttons.quiet(
                        risky_title,
                        on_click=partial(cls._confirm, dialog, on_risk),
                    )
                    risky_button.classes('bad')
                    ui.element('div').classes('space')
                cancel_button: ui.button = Buttons.quiet(
                    say(cancel_title),
                    on_click=dialog.close,
                )
                if not button_title:
                    cancel_button.classes(add='btn-primary', remove='btn-quiet')
                    dialog.open()

                    return dialog

                button: ui.button = Buttons.danger(
                    button_title,
                    on_click=partial(cls._confirm, dialog, on_confirm),
                )
                if not is_danger:
                    button.classes(add='btn-primary', remove='btn-danger')
        dialog.open()

        return dialog
