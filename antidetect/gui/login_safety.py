import asyncio
import shutil
from collections.abc import Callable
from datetime import datetime
from functools import partial
from pathlib import Path

from nicegui import ui

from antidetect.constants import PASSWORDS_DIFFER_TEXT
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.login_texts import (
    EXPORT_VAULT_TEXT,
    LOGINS_PLACE_TITLES,
    NO_COPIES_TEXT,
    RECOVERY_TEXT,
    RESTORE_TEXT,
)
from antidetect.gui.moved_profiles import TransferDialog
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Buttons, ConfirmDialog, Toast
from antidetect.login_vault import VAULT_ERRORS, LoginVaultError
from antidetect.logins import LoginBook
from antidetect.structures import VaultState


class NewPasswordDialog:
    """
    Question for a new password that is typed twice.
    """

    def __init__(self, state: GuiState, on_change: Callable[[], object]):
        self.state: GuiState = state
        self.on_change: Callable[[], object] = on_change
        self.book: LoginBook = state.manager.logins
        self.dialog: ui.dialog | None = None
        self.button: ui.button | None = None
        self.password_input: ui.input | None = None
        self.repeat_input: ui.input | None = None

    async def _work(self, password: str):
        """
        Use the password.
        """
        raise NotImplementedError

    async def _take(self):
        """
        Use the typed password, a weak one stays in its field with the reason.
        """
        password: str = self.password_input.value or ''
        self.password_input.error = None
        self.repeat_input.error = None
        try:
            self.book.vault.check_password(password)

        except LoginVaultError as error:
            self.password_input.error = say_finished(str(error))
            return

        if self.repeat_input.value != password:
            self.repeat_input.error = say(PASSWORDS_DIFFER_TEXT)
            return

        self.button.props('loading')
        try:
            await self._work(password)

        except VAULT_ERRORS as error:
            Toast.error(say_finished(Formatter.save_error(error)))
            return

        finally:
            self.button.props(remove='loading')

        self.dialog.close()

    def _show(self, title: str, texts: list[str], button_title: str):
        """
        Show the question.
        """
        with ui.dialog() as self.dialog, ui.card().props('flat').classes('dialog'):
            ui.label(title).classes('dialog-title')
            for text in texts:
                ui.label(text)
            with ui.element('div').classes('sheet'):
                self.password_input = TransferDialog.add_password(
                    title=say('New password'),
                    on_enter=self._take,
                )
                self.repeat_input = TransferDialog.add_password(
                    title=say('Repeat it'),
                    on_enter=self._take,
                )
            self.password_input.props('autofocus')
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Cancel'), on_click=self.dialog.close)
                self.button = Buttons.primary(button_title, on_click=self._take)
        self.dialog.on('hide', self.dialog.delete)
        self.dialog.open()


class RecoveryDialog(NewPasswordDialog):
    """
    Password that opens the logins on another computer.
    """

    async def _work(self, password: str):
        """
        Set the recovery password.
        """
        await asyncio.to_thread(self.book.vault.set_password, password)
        self.on_change()
        Toast.show(say('The recovery password is set'))

    def show(self, vault_state: VaultState):
        """
        Ask for the password.
        """
        texts: list[str] = [say(RECOVERY_TEXT)]
        if vault_state.place:
            texts.insert(0, say(LOGINS_PLACE_TITLES[vault_state.place]))
        self._show(
            title=(
                say('Change the recovery password')
                if vault_state.has_password
                else say('Set a recovery password')
            ),
            texts=texts,
            button_title=say('Save'),
        )


class LoginExport(NewPasswordDialog):
    """
    Export of all accounts into one file under a password.
    """

    async def _work(self, password: str):
        """
        Write the file and give it to the browser of the person.
        """
        folder: Path = TransferDialog.determine_folder(self.state.manager)
        path: Path = folder / f'logins-{datetime.now():%Y-%m-%d}.json'
        try:
            folder.mkdir(mode=0o700, parents=True)
            await asyncio.to_thread(
                self.book.export_file,
                path=path,
                password=password,
            )
            ui.download.content(path.read_bytes(), filename=path.name)

        finally:
            shutil.rmtree(folder, ignore_errors=True)
        Toast.show(say('The file with the logins is ready'))

    def show(self):
        """
        Ask for the password of the file.
        """
        self._show(
            title=say('Export the logins'),
            texts=[say(EXPORT_VAULT_TEXT)],
            button_title=say('Export'),
        )


class CopiesDialog:
    """
    Copies of the logins by days.
    """

    def __init__(self, state: GuiState, on_change: Callable[[], object]):
        self.book: LoginBook = state.manager.logins
        self.on_change: Callable[[], object] = on_change
        self.dialog: ui.dialog | None = None

    def _restore(self, name: str):
        """
        Bring the logins of a copy back.
        """
        try:
            self.book.vault.restore(name)

        except VAULT_ERRORS as error:
            Toast.error(say_finished(Formatter.save_error(error)))
            return

        self.dialog.close()
        self.on_change()
        Toast.show(say('The logins of {date} are back', date=name))

    def _confirm(self, name: str):
        """
        Ask before a copy replaces what is here.
        """
        ConfirmDialog.show(
            title=say('Bring back the logins of {date}?', date=name),
            text=say(RESTORE_TEXT),
            button_title=say('Bring back'),
            on_confirm=partial(self._restore, name),
            cancel_title=say('Cancel'),
            is_danger=False,
        )

    def show(self):
        """
        Show the copies.
        """
        names: list[str] = self.book.vault.list_copies()
        with ui.dialog() as self.dialog, ui.card().props('flat').classes('dialog'):
            ui.label(say('Copies of the logins')).classes('dialog-title')
            if not names:
                ui.label(say(NO_COPIES_TEXT))
            with ui.element('div').classes('sheet'):
                for name in names:
                    with ui.element('div').classes('sheet-line'):
                        ui.label(name)
                        ui.element('div').classes('space')
                        Buttons.link(say('Bring back…'), on_click=partial(self._confirm, name))
            with ui.element('div').classes('dialog-buttons'):
                Buttons.primary(say('Close'), on_click=self.dialog.close)
        self.dialog.on('hide', self.dialog.delete)
        self.dialog.open()
