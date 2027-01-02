import asyncio
import re
import secrets
import shutil
from collections.abc import Callable, Coroutine
from datetime import datetime
from pathlib import Path

from loguru import logger
from nicegui import Client, ui

from antidetect.constants import (
    PASSWORDS_DIFFER_TEXT,
    SEALED_FILE_SUFFIX,
    TRANSFERS_DIR,
)
from antidetect.gui.constants import (
    EXPORT_LOGINS_SECRET_TEXT,
    EXPORT_LOGINS_SITES_TEXT,
    EXPORT_LOGINS_TEXT,
    EXPORT_ONE_TIME_TEXT,
    EXPORT_OPEN_TEXT,
    EXPORT_PASSWORD_HINT,
    EXPORT_READY_TEXT,
    TWO_COMPUTERS_TEXT,
    UNKNOWN_ERROR_TEXT,
)
from antidetect.gui.cookies import CookieTexts
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Buttons, PropertySheet, Toast
from antidetect.login_vault import VAULT_ERRORS
from antidetect.manager import ProfileManager
from antidetect.profile_export import TRANSFER_ERRORS, ProfileExport
from antidetect.profile_parts import TransferError, TransferProgress
from antidetect.structures import Profile, TransferredProfile


class TransferDialog:
    """
    Password of a file for another computer, the progress of its work and what came out of it.
    """

    def __init__(self, state: GuiState, folder: Path):
        self.state: GuiState = state
        self.manager: ProfileManager = state.manager
        self.folder: Path = folder
        self.path: Path | None = None
        self.client: Client = ui.context.client
        self.progress: TransferProgress = TransferProgress()
        self.task: asyncio.Task[object] | None = None
        self.stage: str = ''
        self.dialog: ui.dialog | None = None
        self.card: ui.card | None = None
        self.password_input: ui.input | None = None
        self.repeat_input: ui.input | None = None

    @staticmethod
    def determine_folder(manager: ProfileManager) -> Path:
        """
        Return the path of a new folder for one file, the next start cleans up after a killed app.
        """
        transfers_path: Path = manager.store.data_path / TRANSFERS_DIR

        return transfers_path / secrets.token_hex(8)

    def _delete_file(self, *_: object):
        """
        Delete the folder of the file.
        """
        shutil.rmtree(self.folder, ignore_errors=True)

    def _is_open(self) -> bool:
        """
        Check if the window is still there, a closed page deletes it.
        """
        return self.dialog.value and not self.dialog.is_deleted

    def _finish(self):
        """
        Stop the work of a closed window and delete the file, the person has a copy.
        """
        if self.task and not self.task.done():
            # Trap: Windows keeps a file that a thread has open: 'WinError 32'.
            self.task.add_done_callback(self._delete_file)
            self.task.cancel()
        else:
            self._delete_file()
        self.dialog.delete()

    @staticmethod
    def add_password(title: str, on_enter: Callable[[], object]) -> ui.input:
        """
        Add a field for the password of the file.
        """
        with PropertySheet.add_row(title):
            password_input: ui.input = ui.input(
                password=True,
                password_toggle_button=True,
            )
        password_input.without_auto_validation()
        password_input.props('outlined dense autocomplete=new-password')
        password_input.classes('w-full')
        password_input.on('keydown.enter', on_enter)
        PropertySheet.name_control(control=password_input, title=title)

        return password_input

    def _add_new_password(self, on_enter: Callable[[], object]):
        """
        Add the two fields for the password of a new file.
        """
        with ui.element('div').classes('sheet'):
            self.password_input = self.add_password(
                title=say('New password'),
                on_enter=on_enter,
            )
            self.repeat_input = self.add_password(
                title=say('Repeat it'),
                on_enter=on_enter,
            )
        self.password_input.props('autofocus')
        ui.label(say(EXPORT_PASSWORD_HINT)).classes('hint')

    def _read_new_password(self) -> str | None:
        """
        Return the password of a new file, a weak one stays in its field with the reason.
        """
        password: str = self.password_input.value or ''
        self.password_input.error = None
        self.repeat_input.error = None
        try:
            ProfileExport(self.manager).check_password(password)

        except TransferError as error:
            self.password_input.error = say_finished(str(error))
            return None

        if self.repeat_input.value != password:
            self.repeat_input.error = say(PASSWORDS_DIFFER_TEXT)
            return None

        return password

    def _show_progress(self, title: str):
        """
        Show how much of the work is done.
        """
        self.progress = TransferProgress()
        self.stage = ''
        self.dialog.props('persistent')
        self.card.clear()
        with self.card:
            ui.label(title).classes('dialog-title').props('role=status')
            bar: ui.linear_progress = ui.linear_progress(
                show_value=False,
                size='4px',
            )
            bar.props['aria-label'] = title
            ui.timer(0.3, lambda: bar.set_value(self.progress.share))
            stage_label: ui.label = ui.label().classes('hint')
            stage_label.bind_text_from(self, 'stage')
            stage_label.bind_visibility_from(self, 'stage', backward=bool)
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Cancel'), on_click=self.dialog.close)

    def _show_error(self, title: str, error: BaseException):
        """
        Show why the work has stopped.
        """
        reason: str = Formatter.save_error(error)
        if isinstance(error, TRANSFER_ERRORS):
            reason = say_finished(reason)
        else:
            reason = say(UNKNOWN_ERROR_TEXT, reason=reason)
        self.dialog.props(remove='persistent')
        self.card.clear()
        with self.card:
            ui.label(title).classes('dialog-title')
            ui.label(reason).classes('path')
            with ui.element('div').classes('dialog-buttons'):
                Buttons.close(self.dialog.close)

    async def _run(
        self,
        work: Coroutine[None, None, object],
    ) -> BaseException | None:
        """
        Wait for the work and return its error, a closed window ends it.
        """
        self.task = asyncio.create_task(work)
        await asyncio.wait([self.task])
        if self.task.cancelled():
            return asyncio.CancelledError()

        error: BaseException | None = self.task.exception()
        if error and not isinstance(error, TRANSFER_ERRORS):
            logger.opt(exception=error).error('File for another computer failed')

        return error

    @staticmethod
    def _add_notes(transferred: list[TransferredProfile]):
        """
        Add what the person has to know about the moved profiles, each thing once.
        """
        names_by_note: dict[str, list[str]] = {}
        for profile in transferred:
            for note in profile.notes:
                names_by_note.setdefault(note, []).append(profile.name)
        if not names_by_note:
            return

        with ui.element('div').classes('sheet moved-profiles'):
            for note, names in names_by_note.items():
                with ui.element('div').classes('moved-note'):
                    ui.label(say_finished(note)).classes('path')
                    ui.label(Formatter.names(names)).classes('hint path')

    def _download(self):
        """
        Give the file to the browser of the person.
        """
        ui.download.file(self.path, filename=self.path.name)

    def _show_ready(
        self,
        transferred: list[TransferredProfile],
        problems: list[str],
    ):
        """
        Give the file and say what stays on this computer.
        """
        self.dialog.props(remove='persistent')
        self.card.clear()
        with self.card:
            ui.label(say('The file is ready')).classes('dialog-title')
            ui.label(say(EXPORT_READY_TEXT))
            self._add_notes(transferred)
            for problem in problems:
                ui.label(say_finished(problem)).classes('bad path')
            if transferred:
                CookieTexts.add_warning(say(TWO_COMPUTERS_TEXT))
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Download again'), on_click=self._download)
                Buttons.close(on_click=self.dialog.close)
            self._download()


class ExportDialog(TransferDialog):
    """
    Export of closed profiles with their logins into one file under a password.
    """

    def __init__(self, state: GuiState, profile_ids: list[str]):
        super().__init__(
            state=state,
            folder=self.determine_folder(state.manager),
        )
        self.profiles: list[Profile] = [
            state.manager.store.get_profile(profile_id)
            for profile_id in profile_ids
        ]
        self.export: ProfileExport = ProfileExport(state.manager)
        self.path = self.folder / self._generate_name()
        self.logins_box: ui.checkbox | None = None

    def _generate_name(self) -> str:
        """
        Generate the name of the file: 'Shop DE' -> 'shop-de.absprofiles'.
        """
        name: str = f'profiles-{datetime.now():%Y-%m-%d}'
        if len(self.profiles) == 1:
            slug: str = re.sub(r'[^\w.-]+', '-', self.profiles[0].name.lower())
            name = slug.strip('-.')[:80] or name

        return f'{name}{SEALED_FILE_SUFFIX}'

    async def _write_file(self, password: str) -> list[TransferredProfile]:
        """
        Write the profiles into a file in its own folder.
        """
        self.folder.mkdir(mode=0o700, parents=True)

        return await self.export.export(
            profile_ids=[profile.profile_id for profile in self.profiles],
            path=self.path,
            password=password,
            progress=self.progress,
            takes_all_logins=bool(self.logins_box and self.logins_box.value),
        )

    def _add_logins(self):
        """
        Add which accounts of the page Logins go along, and the choice to take the others too.
        """
        profile_ids: list[str] = [
            profile.profile_id
            for profile in self.profiles
        ]
        try:
            all_count: int = len(self.manager.logins.list_logins())
            own_count: int = len(self.manager.logins.list_used(profile_ids))

        except VAULT_ERRORS as error:
            ui.label(say_finished(Formatter.save_error(error))).classes('bad')
            return

        if own_count:
            ui.label(
                say('{count} logins of the page Logins go along.', count=own_count),
            )
        if all_count > own_count:
            self.logins_box = ui.checkbox(
                say('Take the other {count} logins of the page too', count=all_count - own_count),
            )
            self.logins_box.props('dense')

    async def _export(self):
        """
        Write the file, a weak password stays in its field with the reason.
        """
        password: str | None = self._read_new_password()
        if password is None:
            return

        self._show_progress(say('Exporting…'))
        error: BaseException | None = await self._run(
            self._write_file(password),
        )
        if not self._is_open():
            return

        if error:
            self._show_error(title=say('Not exported'), error=error)
        else:
            self._show_ready(transferred=self.task.result(), problems=[])

    def _generate_title(self) -> str:
        """
        Generate the question of the window.
        """
        if len(self.profiles) == 1:
            return say(
                'Export {profile} with logins',
                profile=self.profiles[0].name,
            )

        return say('Export {count} profiles with logins', count=len(self.profiles))

    def show(self):
        """
        Ask for the password of the new file, open profiles have to be closed first.
        """
        vanishing_names: list[str] = [
            profile.name
            for profile in self.profiles
            if profile.throwaway
        ]
        if vanishing_names:
            Toast.error(
                say(
                    EXPORT_ONE_TIME_TEXT,
                    names=Formatter.names(vanishing_names),
                    count=len(vanishing_names),
                ),
            )
            return

        open_names: list[str] = [
            profile.name
            for profile in self.profiles
            if self.manager.is_open(profile.profile_id)
        ]
        if open_names:
            names: str = Formatter.names(open_names)
            Toast.error(say(EXPORT_OPEN_TEXT, names=names))
            return

        with ui.dialog() as self.dialog:
            self.card = ui.card().props('flat').classes('dialog')
        with self.card:
            ui.label(self._generate_title()).classes('dialog-title')
            ui.label(say(EXPORT_LOGINS_TEXT))
            ui.label(say(EXPORT_LOGINS_SITES_TEXT))
            self._add_logins()
            self._add_new_password(self._export)
            CookieTexts.add_warning(say(EXPORT_LOGINS_SECRET_TEXT))
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Cancel'), on_click=self.dialog.close)
                Buttons.primary(say('Export'), on_click=self._export)
        self.dialog.on('hide', self._finish)
        self.dialog.open()
