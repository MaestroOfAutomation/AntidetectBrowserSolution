import asyncio
import re
import secrets
import shutil
from collections.abc import Callable, Coroutine
from datetime import datetime
from pathlib import Path

from loguru import logger
from nicegui import Client, ui
from nicegui.events import UploadEventArguments

from antidetect.constants import (
    PASSWORDS_DIFFER_TEXT,
    SEALED_FILE_SUFFIX,
    TRANSFERS_DIR,
)
from antidetect.gui.constants import (
    EXPORT_LOGINS_SECRET_TEXT,
    EXPORT_LOGINS_SITES_TEXT,
    EXPORT_LOGINS_TEXT,
    EXPORT_OPEN_TEXT,
    EXPORT_PASSWORD_HINT,
    EXPORT_READY_TEXT,
    FILE_PICK_HANDLER,
    IMPORT_LOGINS_TEXT,
    OTHER_SYSTEM_TEXT,
    TRANSFER_FILE_SIZE_LIMIT,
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
from antidetect.profile_import import ProfileImport
from antidetect.profile_parts import TransferError, TransferProgress
from antidetect.sealed_file import WrongPasswordError
from antidetect.structures import Profile, TakenLogins, TransferredProfile


class TransferDialog:
    """
    Password of a file with profiles, the progress of its work and what came out of it.
    """

    def __init__(self, state: GuiState, folder: Path):
        self.state: GuiState = state
        self.manager: ProfileManager = state.manager
        self.folder: Path = folder
        self.client: Client = ui.context.client
        self.progress: TransferProgress = TransferProgress()
        self.task: asyncio.Task[list[TransferredProfile]] | None = None
        self.dialog: ui.dialog | None = None
        self.card: ui.card | None = None
        self.password_input: ui.input | None = None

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

    def _show_progress(self, title: str):
        """
        Show how much of the work is done.
        """
        self.progress = TransferProgress()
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
                Buttons.primary(say('Close'), on_click=self.dialog.close)

    async def _run(
        self,
        work: Coroutine[None, None, list[TransferredProfile]],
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
            logger.opt(exception=error).error('Profiles not moved')

        return error

    @staticmethod
    def _add_moved(transferred: list[TransferredProfile]):
        """
        Add the moved profiles, each with what the person has to know about it.
        """
        with ui.element('div').classes('sheet moved-profiles'):
            for profile in transferred:
                ui.label(profile.name).classes('path')
                for note in profile.notes:
                    ui.label(say_finished(note)).classes('hint path')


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
        self.path: Path = self.folder / self._generate_name()
        self.repeat_input: ui.input | None = None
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

    def _download(self):
        """
        Give the file to the browser of the person.
        """
        ui.download.file(self.path, filename=self.path.name)

    def _show_ready(self):
        """
        Give the file and say what stays on this computer.
        """
        self.card.clear()
        with self.card:
            ui.label(say('The file is ready')).classes('dialog-title')
            ui.label(say(EXPORT_READY_TEXT))
            self._add_moved(self.task.result())
            CookieTexts.add_warning(say(TWO_COMPUTERS_TEXT))
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Download again'), on_click=self._download)
                Buttons.primary(say('Done'), on_click=self.dialog.close)
            self._download()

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
        password: str = self.password_input.value or ''
        self.password_input.error = None
        self.repeat_input.error = None
        try:
            self.export.check_password(password)

        except TransferError as error:
            self.password_input.error = say_finished(str(error))
            return

        if self.repeat_input.value != password:
            self.repeat_input.error = say(PASSWORDS_DIFFER_TEXT)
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
            self._show_ready()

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
            with ui.element('div').classes('sheet'):
                self.password_input = self.add_password(
                    title=say('New password'),
                    on_enter=self._export,
                )
                self.repeat_input = self.add_password(
                    title=say('Repeat it'),
                    on_enter=self._export,
                )
            self.password_input.props('autofocus')
            ui.label(say(EXPORT_PASSWORD_HINT)).classes('hint')
            CookieTexts.add_warning(say(EXPORT_LOGINS_SECRET_TEXT))
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Cancel'), on_click=self.dialog.close)
                Buttons.primary(say('Export'), on_click=self._export)
        self.dialog.on('hide', self._finish)
        self.dialog.open()


class ImportDialog(TransferDialog):
    """
    Import of the profiles of a file, they come beside those of this computer.
    """

    def __init__(self, state: GuiState, path: Path):
        super().__init__(state=state, folder=path.parent)
        self.path: Path = path
        self.profile_import: ProfileImport = ProfileImport(self.manager)

    def _show_done(self):
        """
        Show the new profiles and what of them did not come.
        """
        transferred: list[TransferredProfile] = self.task.result()
        self.dialog.props(remove='persistent')
        self.card.clear()
        with self.card:
            ui.label(
                say('Imported {count} profiles', count=len(transferred)),
            ).classes('dialog-title')
            self._add_moved(transferred)
            taken: TakenLogins = self.profile_import.taken_logins
            login_count: int = taken.added_count + taken.united_count
            if login_count:
                ui.label(say('{count} logins came to the page Logins.', count=login_count))
            if any(profile.is_from_other_system for profile in transferred):
                ui.label(say(OTHER_SYSTEM_TEXT))
            CookieTexts.add_warning(say(TWO_COMPUTERS_TEXT))
            with ui.element('div').classes('dialog-buttons'):
                Buttons.primary(say('Done'), on_click=self.dialog.close)

    def _show_question(self):
        """
        Show the field for the password of the file.
        """
        self.dialog.props(remove='persistent')
        self.card.clear()
        with self.card:
            ui.label(say('Import profiles with logins')).classes('dialog-title')
            ui.label(say(IMPORT_LOGINS_TEXT))
            with ui.element('div').classes('sheet'):
                self.password_input = self.add_password(
                    title=say('Password'),
                    on_enter=self._import,
                )
            self.password_input.props('autofocus')
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Cancel'), on_click=self.dialog.close)
                Buttons.primary(say('Import'), on_click=self._import)

    async def _import(self):
        """
        Take the profiles of the file, a wrong password can be typed again.
        """
        password: str = self.password_input.value or ''
        self.profile_import = ProfileImport(self.manager)
        self._show_progress(say('Importing…'))
        error: BaseException | None = await self._run(
            self.profile_import.take(
                path=self.path,
                password=password,
                progress=self.progress,
            ),
        )
        self.state.mark_changed()
        if not self._is_open():
            return

        if isinstance(error, WrongPasswordError):
            self._show_question()
            self.password_input.error = say_finished(str(error))
        elif error:
            self._show_error(title=say('Not imported'), error=error)
        else:
            self._show_done()

    def show(self):
        """
        Ask for the password of the file.
        """
        with ui.dialog() as self.dialog:
            self.card = ui.card().props('flat').classes('dialog')
        self._show_question()
        self.dialog.on('hide', self._finish)
        self.dialog.open()


class ProfileUpload:
    """
    File with profiles that a person chooses, in the settings or on the page of the first profile.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state
        self.upload: ui.upload | None = None
        self.notice: ui.notification | None = None

    def hide_reading(self):
        """
        Take the notice away once the file is here or its upload has failed.
        """
        if self.notice:
            self.notice.dismiss()
            self.notice = None

    def show_reading(self):
        """
        Say that a file is on its way, a big one needs some seconds.
        """
        self.hide_reading()
        self.notice = ui.notification(
            say('Reading the file…'),
            position='bottom-left',
            timeout=None,
        )

    async def take_file(self, event: UploadEventArguments):
        """
        Keep a chosen file until its password is there.
        """
        folder: Path = TransferDialog.determine_folder(self.state.manager)
        path: Path = folder / f'file{SEALED_FILE_SUFFIX}'
        try:
            folder.mkdir(mode=0o700, parents=True)
            await event.file.save(path)

        except OSError as error:
            shutil.rmtree(folder, ignore_errors=True)
            Toast.error(say_finished(Formatter.save_error(error)))
            return

        finally:
            self.hide_reading()

        ImportDialog(state=self.state, path=path).show()

    async def _take_chosen(self, event: UploadEventArguments):
        """
        Take the chosen file and free the field for the same one again.
        """
        self.upload.reset()
        await self.take_file(event)

    def add_link(self, title: str):
        """
        Add the button that opens the choice of a file.
        """
        self.upload = ui.upload(
            max_file_size=TRANSFER_FILE_SIZE_LIMIT,
            on_upload=self._take_chosen,
            auto_upload=True,
        )
        self.upload.classes('hidden')
        self.upload.on('uploading', self.show_reading, args=[])
        self.upload.on('failed', self.hide_reading, args=[])
        Buttons.link(title).on(
            'click',
            js_handler=FILE_PICK_HANDLER.replace('UPLOAD_ID', str(self.upload.id)),
        )
