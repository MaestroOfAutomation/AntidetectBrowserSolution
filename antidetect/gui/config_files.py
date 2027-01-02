import asyncio
import shutil
from datetime import datetime
from functools import partial
from pathlib import Path

from nicegui import ui
from nicegui.events import UploadEventArguments

from antidetect.ai.config_files import ConfigFiles, ConfigFormatError
from antidetect.ai.structures import AiTask, ConfigFile, ConfigImport
from antidetect.constants import SEALED_CONFIG_SUFFIX
from antidetect.gui.constants import (
    CONFIG_BACKUP_TEXT,
    CONFIG_EXPORT_TEXT,
    CONFIG_FILE_SIZE_ERROR,
    CONFIG_FILE_SIZE_LIMIT,
    CONFIG_IMPORT_TEXT,
    CONFIG_LOGINS_TEXT,
    CONFIG_PASSWORD_TEXT,
    CONFIG_PLANS_TITLE,
    CONFIG_PROFILES_TEXT,
    CONFIG_TEXT,
    CONFIG_WORDS,
    EXPORT_PASSWORD_HINT,
    EXTENSION_TRUST_TEXT,
    FILE_PICK_HANDLER,
    TRANSFER_FILE_SIZE_LIMIT,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.login_safety import NewPasswordDialog
from antidetect.gui.moved_profiles import ProfileUpload, TransferDialog
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Buttons, PropertySheet, Toast
from antidetect.sealed_file import SealedFileError, SealedReader


class ConfigImportDialog:
    """
    Question what an exported file adds to this computer, then what is left to do.
    """

    def __init__(self, state: GuiState, files: ConfigFiles, config: ConfigFile):
        self.state: GuiState = state
        self.files: ConfigFiles = files
        self.config: ConfigFile = config
        self.keeps_plans: bool = False
        self.is_imported: bool = False
        self.dialog: ui.dialog | None = None
        self.card: ui.card | None = None

    @staticmethod
    def _generate_titles(tasks: list[AiTask]) -> str:
        """
        Generate the names of tasks, a long text of a task is cut.
        """
        titles: list[str] = [
            Formatter.cut(text=task.title, limit=40)
            for task in tasks
        ]

        return Formatter.names(titles)

    def _generate_facts(self) -> dict[str, str]:
        """
        Generate what the file has.
        """
        config: ConfigFile = self.config
        facts: dict[str, str] = {
            say('file|From'): say(
                'version {version}, {date}',
                version=config.version,
                date=Formatter.full_date(config.created_at),
            ),
            say('AIs'): Formatter.names(
                [source.name for source in config.settings.ai_sources],
            ),
            '5sim': say('the key') if config.settings.five_sim_key else '',
            say('Proxies'): str(len(config.proxies) or ''),
            say('AI tasks'): self._generate_titles(config.tasks),
            say('Lists'): Formatter.names(list(config.lines_by_list)),
            say('Notes'): Formatter.names([notes.host for notes in config.site_notes]),
            say('Extensions'): Formatter.names(
                [extension.title for extension in config.extensions],
            ),
        }

        return {name: text for name, text in facts.items() if text}

    def _finish(self):
        """
        Delete the closed dialog, the page shows the new settings after a reload.
        """
        if self.is_imported:
            ui.navigate.reload()
        self.dialog.delete()

    def _show_end(self, imported: ConfigImport):
        """
        Show that the import is done, with what the person still has to do.
        """
        known_ids: set[str] = set(self.state.manager.store.profile_by_id)
        lost_tasks: list[AiTask] = [
            task
            for task in self.config.tasks
            if task.profile_ids
            and not task.uses_new_profiles
            and not known_ids & set(task.profile_ids)
        ]
        self.is_imported = True
        self.dialog.props(remove='persistent')
        self.card.clear()
        with self.card:
            ui.label(say('Imported')).classes('dialog-title')
            if lost_tasks:
                titles: str = self._generate_titles(lost_tasks)
                ui.label(say(CONFIG_PROFILES_TEXT, titles=titles)).classes('path')
            for problem in imported.problems:
                ui.label(say_finished(problem)).classes('bad path')
            ui.label(
                say(CONFIG_BACKUP_TEXT, path=imported.backup_path),
            ).classes(
                'hint path',
            )
            with ui.element('div').classes('dialog-buttons'):
                Buttons.close(on_click=self.dialog.close)

    async def _import(self):
        """
        Add what the file has to this computer.
        """
        self.dialog.props('persistent')
        self.card.clear()
        with self.card, ui.element('div').classes('dialog-line'):
            ui.spinner(size='18px')
            ui.label(say('Importing…')).classes('dialog-title').props('role=status')
        try:
            imported: ConfigImport = await self.files.take(
                config=self.config,
                keeps_plans=self.keeps_plans,
            )

        except OSError as error:
            # Workaround: NiceGUI finds the page by the pressed button, and that one is deleted.
            with self.card:
                Toast.error(
                    say('Not imported: {reason}', reason=Formatter.save_error(error)),
                )
            self.dialog.close()
            return

        self.state.mark_changed()
        self._show_end(imported)

    def show(self):
        """
        Show what the file has and ask before anything changes.
        """
        with ui.dialog() as self.dialog:
            self.card = ui.card().props('flat').classes('dialog')
        with self.card:
            ui.label(say('Import this file?')).classes('dialog-title')
            ui.label(say(CONFIG_IMPORT_TEXT))
            with ui.element('div').classes('facts'):
                for name, text in self._generate_facts().items():
                    ui.label(name).classes('fact-label')
                    ui.label(text).classes('fact-value')
            if self.config.extensions:
                ui.label(say(EXTENSION_TRUST_TEXT)).classes('hint')
            if any(task.plan.week_days for task in self.config.tasks):
                plans_switch: ui.switch = ui.switch(say(CONFIG_PLANS_TITLE))
                plans_switch.bind_value(self, 'keeps_plans').props('dense')
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Cancel'), on_click=self.dialog.close)
                Buttons.primary(say('Import'), on_click=self._import)
        self.dialog.on('hide', self._finish)
        self.dialog.open()


class ConfigExportDialog(NewPasswordDialog):
    """
    Password of a new file for another computer.
    """

    def __init__(self, state: GuiState, files: ConfigFiles):
        super().__init__(state)
        self.files: ConfigFiles = files

    async def _work(self, password: str):
        """
        Write the file and give it to the browser of the person.
        """
        folder: Path = TransferDialog.determine_folder(self.state.manager)
        name: str = f'settings-{datetime.now():%Y-%m-%d}{SEALED_CONFIG_SUFFIX}'
        path: Path = folder / name
        try:
            folder.mkdir(mode=0o700, parents=True)
            problems: list[str] = await self.files.write(
                path=path,
                password=password,
            )
            ui.download.content(path.read_bytes(), filename=name)

        finally:
            shutil.rmtree(folder, ignore_errors=True)
        Toast.show(say('The file is ready'))
        for problem in problems:
            Toast.error(problem)

    def show(self):
        """
        Ask for the password of the file.
        """
        self._show(
            title=say('Export for another computer'),
            texts=[
                say(CONFIG_TEXT),
                say(CONFIG_EXPORT_TEXT),
                say(EXPORT_PASSWORD_HINT),
            ],
            button_title=say('Export'),
        )


class ConfigPasswordDialog(TransferDialog):
    """
    Question for the password of a file from another computer.
    """

    def __init__(self, state: GuiState, files: ConfigFiles, path: Path):
        super().__init__(state=state, folder=path.parent)
        self.files: ConfigFiles = files
        self.path: Path = path
        self.button: ui.button | None = None

    async def _open(self):
        """
        Open the file and show what it has, a wrong password can be typed again.
        """
        password: str = self.password_input.value or ''
        self.password_input.error = None
        if not password:
            self.password_input.error = say('Type the password of the file.')
            return

        self.button.props('loading')
        try:
            config: ConfigFile = await self.files.read(
                path=self.path,
                password=password,
            )

        except (SealedFileError, OSError) as error:
            self.password_input.error = say_finished(
                Formatter.save_error(error),
            )
            return

        finally:
            self.button.props(remove='loading')

        if not self._is_open():
            return

        with self.dialog.parent_slot:
            ConfigImportDialog(
                state=self.state,
                files=self.files,
                config=config,
            ).show()
        self.dialog.close()

    def show(self):
        """
        Ask for the password of the file.
        """
        with ui.dialog() as self.dialog, ui.card().props('flat').classes('dialog'):
            ui.label(say('Import from another computer')).classes('dialog-title')
            with ui.element('div').classes('sheet'):
                self.password_input = self.add_password(
                    title=say('Password'),
                    on_enter=self._open,
                )
            self.password_input.props('autofocus')
            ui.label(say(CONFIG_PASSWORD_TEXT)).classes('hint')
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Cancel'), on_click=self.dialog.close)
                self.button = Buttons.primary(
                    say('Continue'),
                    on_click=self._open,
                )
        self.dialog.on('hide', self._finish)
        self.dialog.open()


class ConfigSection:
    """
    Export of the settings, AIs, proxies and tasks for another computer and the import there.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state
        self.files: ConfigFiles = ConfigFiles(state.ai)
        self.profile_upload: ProfileUpload = ProfileUpload(state)
        self.upload: ui.upload | None = None

    def _ask_new_password(self):
        """
        Ask for the password of a new file.
        """
        ConfigExportDialog(state=self.state, files=self.files).show()

    async def _ask_password(self, event: UploadEventArguments):
        """
        Ask for the password of a chosen file.
        """
        path: Path | None = await self.profile_upload.save_file(event)
        if path:
            ConfigPasswordDialog(
                state=self.state,
                files=self.files,
                path=path,
            ).show()

    async def _take_file(self, event: UploadEventArguments):
        """
        Read a chosen file and show what it has.
        """
        self.upload.reset()
        start: bytes = await anext(event.file.iterate(chunk_size=100), b'')
        has_settings: bool = SealedReader.has_settings(start)
        if SealedReader.is_sealed(start) and not has_settings:
            await self.profile_upload.take_file(event)
            return

        self.profile_upload.hide_reading()
        if event.file.size() > CONFIG_FILE_SIZE_LIMIT:
            Toast.error(say(CONFIG_FILE_SIZE_ERROR))
            return

        if has_settings:
            await self._ask_password(event)
            return

        content: bytes = await event.file.read()
        try:
            config: ConfigFile = await asyncio.to_thread(
                self.files.parse,
                content,
            )

        except ConfigFormatError as error:
            Toast.error(str(error))
            return

        dialog: ConfigImportDialog = ConfigImportDialog(
            state=self.state,
            files=self.files,
            config=config,
        )
        dialog.show()

    def render(self):
        """
        Add the row to the current container.
        """
        self.upload = ui.upload(
            max_file_size=TRANSFER_FILE_SIZE_LIMIT,
            on_upload=self._take_file,
            on_rejected=partial(Toast.error, say(CONFIG_FILE_SIZE_ERROR)),
            auto_upload=True,
        )
        self.upload.classes('hidden')
        self.upload.on('uploading', self.profile_upload.show_reading, args=[])
        self.upload.on('failed', self.profile_upload.hide_reading, args=[])
        with ui.element('div').classes('folded-row') as row:
            row.props['data-part'] = 'config'
            with PropertySheet.add_row(say('Another computer')):
                with ui.element('div').classes('sheet-line words-line'):
                    ui.label(say(CONFIG_WORDS)).classes('words')
                    Buttons.link(say('Export…'), on_click=self._ask_new_password)
                    Buttons.link(say('Import…')).on(
                        'click',
                        js_handler=FILE_PICK_HANDLER.replace('UPLOAD_ID', str(self.upload.id)),
                    )
                ui.label(say(CONFIG_LOGINS_TEXT)).classes('hint')
