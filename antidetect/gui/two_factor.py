import math
import time
from collections.abc import Callable
from functools import partial
from typing import NamedTuple

from nicegui import ui

from antidetect.gui.constants import (
    TWO_FACTOR_CLOCK_TEXT,
    TWO_FACTOR_DELETE_TEXT,
    TWO_FACTOR_FILE_TEXT,
    TWO_FACTOR_SITE_ERROR,
    TWO_FACTOR_TEXT,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import (
    Buttons,
    ConfirmDialog,
    PropertySheet,
    Toast,
)
from antidetect.structures import Profile, TwoFactorCode, TwoFactorKey
from antidetect.two_factor import (
    TwoFactorBook,
    TwoFactorError,
    TwoFactorMaker,
)


class CodeLine(NamedTuple):
    """
    Elements of a key that change with its code.
    """
    key: TwoFactorKey
    code_label: ui.label
    left_label: ui.label
    copy_button: ui.button


class TwoFactorDialog:
    """
    Codes of the 2FA keys of a profile with the seconds they live, and the field for a new key.
    """

    def __init__(
        self,
        state: GuiState,
        profile: Profile,
        on_change: Callable[[], object] | None = None,
    ):
        self.state: GuiState = state
        self.profile: Profile = profile
        self.on_change: Callable[[], object] | None = on_change
        self.book: TwoFactorBook = TwoFactorBook(state.manager.store)
        self.maker: TwoFactorMaker = TwoFactorMaker()
        self.lines: list[CodeLine] = []
        self.refresh_interval_s: float = 1.0
        self.last_seconds: int = 5
        self.dialog: ui.dialog | None = None
        self.lines_box: ui.element | None = None
        self.key_input: ui.input | None = None
        self.site_input: ui.input | None = None
        self.account_input: ui.input | None = None

    @staticmethod
    def _split(code: str) -> str:
        """
        Return a code in two parts: '482193' -> '482 193'.
        """
        middle: int = len(code) // 2

        return f'{code[:middle]} {code[middle:]}'

    def _show_codes(self):
        """
        Show the codes of this moment and how long they live.
        """
        now_s: float = time.time()
        for line in self.lines:
            code: TwoFactorCode = self.maker.generate_code(
                key=line.key,
                at_s=now_s,
            )
            left_s: int = math.ceil(code.left_s)
            line.code_label.set_text(self._split(code.text))
            line.left_label.set_text(say('{count} s', count=left_s))
            line.left_label.classes(
                replace='left warn' if left_s <= self.last_seconds else 'left muted',
            )
            if line.copy_button.props.get('data-copy') != code.text:
                line.copy_button.props['data-copy'] = code.text
                line.copy_button.update()

    def _confirm_delete(self, key: TwoFactorKey):
        """
        Ask before a key is deleted, the site can have no other way into the account.
        """
        ConfirmDialog.show(
            title=say('Delete the 2FA key of {site}?', site=key.site),
            text=say(TWO_FACTOR_DELETE_TEXT),
            button_title=say('Delete'),
            on_confirm=partial(self._delete, key),
            cancel_title=say('Cancel'),
        )

    def _add_line(self, key: TwoFactorKey):
        """
        Add the site, the code and the buttons of a key.
        """
        with ui.element('div').classes('code-line'):
            with ui.element('div').classes('code-site'):
                ui.label(key.site)
                ui.label(key.account).classes('hint')
            code_label: ui.label = ui.label().classes('code-digits')
            left_label: ui.label = ui.label()
            copy_button: ui.button = Buttons.icon(
                icon='content_copy',
                label=say('Copy the code of {site}', site=key.site),
            )
            copy_button.props['data-copy-note'] = say('Copied the code')
            Buttons.icon(
                icon='delete',
                label=say('Delete the key of {site}', site=key.site),
                on_click=partial(self._confirm_delete, key),
            )
        self.lines.append(
            CodeLine(
                key=key,
                code_label=code_label,
                left_label=left_label,
                copy_button=copy_button,
            ),
        )

    def _show_lines(self):
        """
        Show the keys of the profile again after a change of them.
        """
        self.lines = []
        self.lines_box.clear()
        with self.lines_box:
            try:
                keys: list[TwoFactorKey] = self.book.list_keys(
                    self.profile.profile_id,
                )

            except (OSError, TwoFactorError) as error:
                ui.label(say_finished(str(error))).classes('bad path')
                return

            for key in keys:
                self._add_line(key)
            if keys:
                ui.label(say(TWO_FACTOR_CLOCK_TEXT)).classes('hint')
        self._show_codes()

    def _refresh(self):
        """
        Show the changed keys here and where the dialog was opened from.
        """
        self._show_lines()
        if self.on_change:
            self.on_change()

    def _delete(self, key: TwoFactorKey):
        """
        Delete a key after the yes of the person.
        """
        try:
            self.book.delete_key(
                profile_id=self.profile.profile_id,
                key_id=key.key_id,
            )

        except (OSError, TwoFactorError) as error:
            Toast.error(say_finished(Formatter.save_error(error)))
            return

        self._refresh()

    def _add_key(self):
        """
        Save the typed key, or say what is wrong with it.
        """
        self.key_input.error = None
        self.site_input.error = None
        try:
            key: TwoFactorKey = self.maker.parse_key(
                text=self.key_input.value or '',
                site=self.site_input.value or '',
                account=self.account_input.value or '',
            )

        except TwoFactorError as error:
            self.key_input.error = say_finished(str(error))
            return

        if not key.site:
            self.site_input.error = say(TWO_FACTOR_SITE_ERROR)
            return

        try:
            self.book.add_key(profile_id=self.profile.profile_id, key=key)

        except (OSError, TwoFactorError) as error:
            Toast.error(say_finished(Formatter.save_error(error)))
            return

        for field in (self.key_input, self.site_input, self.account_input):
            field.set_value('')
            field.error = None
        self._refresh()

    def _add_fields(self):
        """
        Add the fields for a new key.
        """
        with ui.element('div').classes('sheet'):
            with PropertySheet.add_row(say('Key')):
                self.key_input = ui.input(
                    placeholder='JBSW Y3DP EHPK 3PXP',
                    password=True,
                    password_toggle_button=True,
                )
                PropertySheet.name_control(control=self.key_input, title=say('Key'))
            with PropertySheet.add_row(say('Site')):
                self.site_input = ui.input(placeholder='github.com')
                PropertySheet.name_control(control=self.site_input, title=say('Site'))
            with PropertySheet.add_row(say('Account')):
                self.account_input = ui.input(placeholder=say('Optional'))
                PropertySheet.name_control(
                    control=self.account_input,
                    title=say('Account'),
                )
        for field in (self.key_input, self.site_input, self.account_input):
            field.without_auto_validation()
            field.props('outlined dense autocomplete=off spellcheck=false')
            field.classes('w-full')
            field.on('keydown.enter', self._add_key)

    def show(self):
        """
        Show the codes of the profile.
        """
        with (
            ui.dialog() as self.dialog,
            ui.card().props('flat').classes('dialog wide'),
        ):
            ui.label(
                say('2FA codes of {profile}', profile=self.profile.name),
            ).classes('dialog-title')
            self.lines_box = ui.element('div').classes('code-lines')
            ui.label(say(TWO_FACTOR_TEXT))
            self._add_fields()
            ui.label(say(TWO_FACTOR_FILE_TEXT)).classes('hint')
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Close'), on_click=self.dialog.close)
                Buttons.primary(say('Add key'), on_click=self._add_key)
            ui.timer(self.refresh_interval_s, self._show_codes)
        self._show_lines()
        self.dialog.on('hide', self.dialog.delete)
        self.dialog.open()
