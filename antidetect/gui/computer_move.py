import asyncio
import shutil
from collections.abc import Callable
from contextlib import aclosing
from datetime import datetime
from functools import partial
from pathlib import Path

from nicegui import ui
from nicegui.elements.upload_files import FileUpload
from nicegui.events import ValueChangeEventArguments

from antidetect.ai.computer_move import ComputerExport, ComputerImport
from antidetect.ai.structures import (
    AiRun,
    AiTask,
    ComputerExported,
    ComputerImported,
    ConfigExtension,
    ConfigFile,
    MovedKind,
    OpenedFile,
)
from antidetect.constants import SEALED_FILE_SUFFIX
from antidetect.gui.constants import (
    BROWSER_TITLE_BY_KIND,
    CONFIG_BACKUP_TEXT,
    CONFIG_FILE_SIZE_ERROR,
    CONFIG_FILE_SIZE_LIMIT,
    CONFIG_PASSWORD_TEXT,
    CONFIG_PLANS_TITLE,
    CONFIG_PROFILES_TEXT,
    EXPORT_LOGINS_SECRET_TEXT,
    EXTENSION_TRUST_TEXT,
    MOVE_EXPORT_TEXT,
    MOVE_IMPORT_TEXT,
    MOVE_OPEN_TEXT,
    MOVE_SETTINGS_HINT,
    MOVE_SETTINGS_WORDS,
    MOVE_TASKS_HINT,
    MOVED_TITLE_BY_KIND,
    OTHER_SYSTEM_TEXT,
    TWO_COMPUTERS_TEXT,
)
from antidetect.gui.cookies import CookieTexts
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.launch import ProfileStarter
from antidetect.gui.moved_profiles import TransferDialog
from antidetect.gui.state import GuiState
from antidetect.gui.structures import MovedPart
from antidetect.gui.widgets import Buttons, Toast
from antidetect.login_vault import VAULT_ERRORS
from antidetect.sealed_file import (
    SealedFileError,
    SealedReader,
    WrongPasswordError,
)
from antidetect.store import Store
from antidetect.structures import (
    BrowserKind,
    PackedTitle,
    Profile,
    Proxy,
    ProxyEntry,
)


class MovedParts:
    """
    Ticks for what goes to another computer or comes from it.
    """

    def __init__(self, on_change: Callable[[], object]):
        self.on_change: Callable[[], object] = on_change
        self.left_out: set[MovedKind] = set()
        self.parts: list[MovedPart] = []
        self.box: ui.element | None = None

    @property
    def kinds(self) -> set[MovedKind]:
        """
        Return the chosen parts, results go only with their tasks.
        """
        kinds: set[MovedKind] = {
            part.kind
            for part in self.parts
            if part.kind not in self.left_out
        }
        if MovedKind.TASKS not in kinds:
            kinds.discard(MovedKind.RESULTS)

        return kinds

    def _pick(self, kind: MovedKind, event: ValueChangeEventArguments):
        """
        Take a part into the choice or out of it.
        """
        if event.value:
            self.left_out.discard(kind)
        else:
            self.left_out.add(kind)
        if kind is MovedKind.TASKS:
            self._draw()
        self.on_change()

    def _draw(self):
        """
        Draw the lines of the parts.
        """
        kinds: set[MovedKind] = self.kinds
        self.box.clear()
        with self.box:
            for part in self.parts:
                checkbox: ui.checkbox = ui.checkbox(
                    say(MOVED_TITLE_BY_KIND[part.kind]),
                    value=part.kind in kinds,
                    on_change=partial(self._pick, part.kind),
                )
                checkbox.props('dense')
                checkbox.set_enabled(
                    part.kind is not MovedKind.RESULTS
                    or MovedKind.TASKS in kinds,
                )
                with ui.element('div').classes('moved-part'):
                    ui.label(part.words).classes('path')
                    for hint in part.hints:
                        ui.label(hint).classes('hint path')

    def render(self):
        """
        Add the place for the lines to the current container.
        """
        self.box = ui.element('div').classes('moved-parts')

    def show(self, parts: list[MovedPart]):
        """
        Show the parts, equal ones are not drawn again.
        """
        if parts != self.parts:
            self.parts = parts
            self._draw()


class ComputerExportDialog(TransferDialog):
    """
    Choice of what goes to another computer, then one file with it under one password.
    """

    def __init__(self, state: GuiState):
        super().__init__(
            state=state,
            folder=self.determine_folder(state.manager),
        )
        name: str = f'abs-{datetime.now():%Y-%m-%d}{SEALED_FILE_SUFFIX}'
        self.path = self.folder / name
        self.store: Store = state.manager.store
        self.export: ComputerExport = ComputerExport(state.ai)
        self.starter: ProfileStarter = ProfileStarter(state)
        self.parts: MovedParts = MovedParts(on_change=self._show_button)
        self.runs_size: int = 0
        self.button: ui.button | None = None
        self.open_box: ui.element | None = None
        self.open_label: ui.label | None = None

    def _list_profiles(self, is_open: bool) -> list[Profile]:
        """
        Return the open or the closed profiles, one-time ones never go along.
        """
        return [
            profile
            for profile in self.store.list_profiles()
            if not profile.throwaway
            and self.manager.is_open(profile.profile_id) is is_open
        ]

    def _generate_profiles_part(self) -> MovedPart:
        """
        Generate the line of the profiles with the accounts of the page Logins.
        """
        counts: list[str] = [
            say('{count} profiles', count=len(self._list_profiles(is_open=False))),
        ]
        hints: list[str] = []
        try:
            login_count: int = len(self.manager.logins.list_logins())
            if login_count:
                counts.append(say('{count} logins', count=login_count))

        except VAULT_ERRORS as error:
            hints.append(say_finished(Formatter.save_error(error)))

        return MovedPart(
            kind=MovedKind.PROFILES,
            words=Formatter.join(counts),
            hints=hints,
        )

    def _list_parts(self) -> list[MovedPart]:
        """
        Return what the app has for another computer.
        """
        parts: list[MovedPart] = []
        if self.store.profile_by_id:
            parts.append(self._generate_profiles_part())
        proxy_count: int = sum(
            not entry.throwaway
            for entry in self.store.list_proxies()
        )
        if proxy_count:
            parts.append(
                MovedPart(
                    kind=MovedKind.PROXIES,
                    words=say('{count} proxies', count=proxy_count),
                    hints=[],
                ),
            )
        task_count: int = len(self.state.ai.task_by_id)
        if task_count:
            parts.append(
                MovedPart(
                    kind=MovedKind.TASKS,
                    words=say('{count} tasks', count=task_count),
                    hints=[say(MOVE_TASKS_HINT)],
                ),
            )
        runs: list[AiRun] = self.export.list_runs()
        if runs:
            size: str = Formatter.size(self.runs_size)
            parts.append(
                MovedPart(
                    kind=MovedKind.RESULTS,
                    words=Formatter.join([say('{count} runs', count=len(runs)), size]),
                    hints=[],
                ),
            )
        parts.append(
            MovedPart(
                kind=MovedKind.SETTINGS,
                words=say(MOVE_SETTINGS_WORDS),
                hints=[],
            ),
        )

        return parts

    def _show_button(self):
        """
        Let the person press the button once something is chosen.
        """
        self.button.set_enabled(bool(self.parts.kinds))

    def _refresh(self):
        """
        Show the parts and the profiles that stay here while they are open.
        """
        self.parts.show(self._list_parts())
        open_names: list[str] = [
            profile.name
            for profile in self._list_profiles(is_open=True)
        ]
        self.open_box.set_visibility(
            bool(open_names) and MovedKind.PROFILES in self.parts.kinds,
        )
        self.open_label.set_text(
            say(MOVE_OPEN_TEXT, names=Formatter.names(open_names)),
        )
        self._show_button()

    async def _close_profiles(self):
        """
        Close the open profiles, the AI that works in them is asked about.
        """
        await self.starter.stop_many([
            profile.profile_id
            for profile in self._list_profiles(is_open=True)
        ])

    async def _write_file(
        self,
        password: str,
        kinds: set[MovedKind],
    ) -> ComputerExported:
        """
        Write the chosen parts into a file in its own folder.
        """
        self.folder.mkdir(mode=0o700, parents=True)

        return await self.export.export(
            kinds=kinds,
            profile_ids=[
                profile.profile_id
                for profile in self._list_profiles(is_open=False)
            ],
            path=self.path,
            password=password,
            progress=self.progress,
        )

    async def _export(self):
        """
        Write the file and give it to the person.
        """
        kinds: set[MovedKind] = self.parts.kinds
        password: str | None = self._read_new_password()
        if password is None or not kinds:
            return

        self._show_progress(say('Exporting…'))
        error: BaseException | None = await self._run(
            self._write_file(password=password, kinds=kinds),
        )
        if not self._is_open():
            return

        if error:
            self._show_error(title=say('Not exported'), error=error)
        else:
            exported: ComputerExported = self.task.result()
            self._show_ready(
                transferred=exported.profiles,
                problems=exported.problems,
            )

    def _add_open_profiles(self):
        """
        Add the line about the profiles that are open now.
        """
        with ui.element('div').classes('dialog-warning') as self.open_box:
            ui.icon('sym_o_warning', size='18px').classes('warn')
            with ui.element('div').classes('sheet-line long'):
                self.open_label = ui.label()
                Buttons.link(say('Close them'), on_click=self._close_profiles)

    async def show(self):
        """
        Ask what goes along and for the password of the new file.
        """
        with ui.dialog() as self.dialog:
            self.card = ui.card().props('flat').classes('dialog')
        with self.card:
            ui.label(say('Move to another computer')).classes('dialog-title')
            ui.label(say(MOVE_EXPORT_TEXT))
            self.parts.render()
            self._add_open_profiles()
            self._add_new_password(self._export)
            CookieTexts.add_warning(say(EXPORT_LOGINS_SECRET_TEXT))
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Cancel'), on_click=self.dialog.close)
                self.button = Buttons.primary(
                    say('Export'),
                    on_click=self._export,
                )
            ui.timer(1.0, self._refresh, immediate=False)
        self._refresh()
        self.dialog.on('hide', self._finish)
        self.dialog.open()
        self.runs_size = await asyncio.to_thread(
            self.state.ai.measure_runs,
            self.export.list_runs(),
        )


class ComputerImportDialog(TransferDialog):
    """
    Import from another computer, it shows what the files have before anything changes.
    """

    def __init__(
        self,
        state: GuiState,
        folder: Path,
        name_by_path: dict[Path, str],
    ):
        super().__init__(state=state, folder=folder)
        self.store: Store = state.manager.store
        self.name_by_path: dict[Path, str] = name_by_path
        self.computer_import: ComputerImport = ComputerImport(state.ai)
        self.files: list[OpenedFile] = []
        self.closed_paths: list[Path] = list(name_by_path)
        self.parts: MovedParts = MovedParts(on_change=self._show_button)
        self.keeps_plans: bool = False
        self.has_new_settings: bool = False
        self.button: ui.button | None = None

    @property
    def configs(self) -> list[ConfigFile]:
        """
        Return what the files have besides profiles and results.
        """
        return [opened.config for opened in self.files if opened.config]

    @property
    def titles(self) -> list[PackedTitle]:
        """
        Return the profiles of the files.
        """
        return [
            title
            for opened in self.files
            if opened.contents
            for title in opened.contents.titles
        ]

    @staticmethod
    def _generate_titles(tasks: list[AiTask]) -> str:
        """
        Generate the names of tasks, a long text of a task is cut.
        """
        return Formatter.names([
            Formatter.cut(text=task.title, limit=40)
            for task in tasks
        ])

    def _list_missing_browsers(self) -> list[BrowserKind]:
        """
        Return the browsers of the profiles that the app can download.
        """
        kinds: list[BrowserKind] = [title.browser for title in self.titles]

        return [
            kind
            for kind in dict.fromkeys(kinds)
            if self.state.is_download_needed(kind)
        ]

    def _list_profile_parts(self) -> list[MovedPart]:
        """
        Return the line of the profiles with their logins.
        """
        names: list[str] = [title.name for title in self.titles]
        login_count: int = sum(
            len(opened.contents.logins)
            for opened in self.files
            if opened.contents
        )
        if not names and not login_count:
            return []

        counts: list[str] = [say('{count} profiles', count=len(names))]
        if login_count:
            counts.append(say('{count} logins', count=login_count))
        hints: list[str] = [Formatter.names(names)] if names else []
        taken_names: set[str] = {
            profile.name.casefold()
            for profile in self.store.list_profiles()
        }
        taken_count: int = sum(name.casefold() in taken_names for name in names)
        if taken_count:
            hints.append(
                say('{count} names are taken here and get a number.', count=taken_count),
            )
        browsers: list[BrowserKind] = self._list_missing_browsers()
        if browsers:
            browser_names: str = Formatter.join(
                BROWSER_TITLE_BY_KIND[kind]
                for kind in browsers
            )
            hints.append(say('The app downloads {names} first.', names=browser_names))

        return [
            MovedPart(
                kind=MovedKind.PROFILES,
                words=Formatter.join(counts),
                hints=hints,
            ),
        ]

    def _list_proxy_parts(self) -> list[MovedPart]:
        """
        Return the line of the proxies.
        """
        entries: list[ProxyEntry] = [
            entry
            for config in self.configs
            for entry in config.proxies
        ]
        if not entries:
            return []

        known: set[Proxy] = {
            self.store.parse_proxy(entry)
            for entry in self.store.list_proxies()
        }
        known_count: int = sum(
            self.store.parse_proxy(entry) in known
            for entry in entries
        )

        return [
            MovedPart(
                kind=MovedKind.PROXIES,
                words=say('{count} proxies', count=len(entries)),
                hints=(
                    [say('{count} of them are here already.', count=known_count)]
                    if known_count
                    else []
                ),
            ),
        ]

    def _list_task_parts(self) -> list[MovedPart]:
        """
        Return the lines of the tasks and of their results.
        """
        parts: list[MovedPart] = []
        tasks: list[AiTask] = [
            task
            for config in self.configs
            for task in config.tasks
        ]
        if tasks:
            parts.append(
                MovedPart(
                    kind=MovedKind.TASKS,
                    words=say('{count} tasks', count=len(tasks)),
                    hints=[self._generate_titles(tasks)],
                ),
            )
        run_count: int = sum(
            opened.contents.run_count
            for opened in self.files
            if opened.contents
        )
        if run_count:
            parts.append(
                MovedPart(
                    kind=MovedKind.RESULTS,
                    words=say('{count} runs', count=run_count),
                    hints=[],
                ),
            )

        return parts

    def _list_setting_parts(self) -> list[MovedPart]:
        """
        Return the line of the settings with what of them has a name.
        """
        configs: list[ConfigFile] = [
            config
            for config in self.configs
            if config.extensions
            or config.settings.model_fields_set - {'ai_sources'}
        ]
        if not configs:
            return []

        words: list[str] = [
            source.name
            for config in configs
            for source in config.settings.ai_sources
        ]
        if any(config.settings.five_sim_key for config in configs):
            words.append('5sim')
        extensions: list[ConfigExtension] = [
            extension
            for config in configs
            for extension in config.extensions
        ]
        words += [extension.title for extension in extensions]
        hints: list[str] = [say(MOVE_SETTINGS_HINT)]
        if extensions:
            hints.append(say(EXTENSION_TRUST_TEXT))

        return [
            MovedPart(
                kind=MovedKind.SETTINGS,
                words=Formatter.names(words) or say(MOVE_SETTINGS_WORDS),
                hints=hints,
            ),
        ]

    def _show_button(self):
        """
        Let the person press the button once something is chosen.
        """
        self.button.set_enabled(bool(self.parts.kinds))

    def _finish(self):
        """
        Delete the closed window, the page shows the new settings after a reload.
        """
        if self.has_new_settings:
            ui.navigate.reload()
        super()._finish()

    def _list_lost_tasks(self, tasks: list[AiTask]) -> list[AiTask]:
        """
        Return the new tasks whose profiles are not on this computer.
        """
        return [
            task
            for task in tasks
            if task.profile_ids
            and not task.uses_new_profiles
            and self.store.profile_by_id.keys().isdisjoint(task.profile_ids)
        ]

    def _add_came(self, imported: ComputerImported):
        """
        Add how much is new here now.
        """
        counts: list[str] = [
            say(text, count=count)
            for text, count in (
                ('{count} profiles', len(imported.profiles)),
                ('{count} logins', imported.login_count),
                ('{count} proxies', imported.proxy_count),
                ('{count} tasks', len(imported.tasks)),
                ('{count} runs', imported.run_count),
            )
            if count
        ]
        if counts:
            ui.label(say('New here: {things}.', things=Formatter.join(counts)))

    def _show_done(self):
        """
        Show what is new here and what the person still has to do.
        """
        imported: ComputerImported = self.task.result()
        self.has_new_settings = bool(imported.backup_path)
        self.dialog.props(remove='persistent')
        self.card.clear()
        with self.card:
            ui.label(say('Imported')).classes('dialog-title')
            self._add_came(imported)
            numbered_names: list[str] = [
                profile.name
                for profile in imported.profiles
                if profile.taken_name
            ]
            if numbered_names:
                names: str = Formatter.names(numbered_names)
                ui.label(say('Taken names have a number now: {names}.', names=names))
            lost_tasks: list[AiTask] = self._list_lost_tasks(imported.tasks)
            if lost_tasks:
                titles: str = self._generate_titles(lost_tasks)
                ui.label(say(CONFIG_PROFILES_TEXT, titles=titles)).classes('path')
            self._add_notes(imported.profiles)
            for problem in imported.problems:
                ui.label(say_finished(problem)).classes('bad path')
            if any(
                profile.is_from_other_system
                for profile in imported.profiles
            ):
                ui.label(say(OTHER_SYSTEM_TEXT))
            if imported.profiles:
                CookieTexts.add_warning(say(TWO_COMPUTERS_TEXT))
            if imported.backup_path:
                ui.label(
                    say(CONFIG_BACKUP_TEXT, path=imported.backup_path),
                ).classes('hint path')
            with ui.element('div').classes('dialog-buttons'):
                Buttons.close(on_click=self.dialog.close)

    async def _take_files(self, kinds: set[MovedKind]) -> ComputerImported:
        """
        Download the browsers of the profiles and take the chosen parts.
        """
        if MovedKind.PROFILES in kinds:
            for browser in self._list_missing_browsers():
                self.stage = say('Downloading {title}', title=BROWSER_TITLE_BY_KIND[browser])
                await self.state.ensure_browser(browser)
        self.stage = ''

        return await self.computer_import.take(
            files=self.files,
            kinds=kinds,
            keeps_plans=self.keeps_plans,
            progress=self.progress,
        )

    async def _import(self):
        """
        Add what is chosen to this computer.
        """
        kinds: set[MovedKind] = self.parts.kinds
        self._show_progress(say('Importing…'))
        error: BaseException | None = await self._run(self._take_files(kinds))
        self.state.mark_changed()
        if not self._is_open():
            return

        if error:
            self._show_error(title=say('Not imported'), error=error)
        else:
            self._show_done()

    def _show_parts(self):
        """
        Show what the files have and ask before anything changes.
        """
        self.card.clear()
        with self.card:
            ui.label(say('Import from another computer')).classes('dialog-title')
            ui.label(say(MOVE_IMPORT_TEXT))
            self.parts.render()
            has_plans: bool = any(
                task.plan.week_days
                for config in self.configs
                for task in config.tasks
            )
            if has_plans:
                plans_switch: ui.switch = ui.switch(say(CONFIG_PLANS_TITLE))
                plans_switch.bind_value(self, 'keeps_plans').props('dense')
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Cancel'), on_click=self.dialog.close)
                self.button = Buttons.primary(
                    say('Import'),
                    on_click=self._import,
                )
        self.parts.show([
            *self._list_profile_parts(),
            *self._list_proxy_parts(),
            *self._list_task_parts(),
            *self._list_setting_parts(),
        ])
        self._show_button()

    async def _open_files(self, password: str = ''):
        """
        Open the files that a password fits, one without a password opens at once.
        """
        for path in [*self.closed_paths]:
            if not password and ComputerImport.is_sealed(path):
                continue

            try:
                opened: OpenedFile = await self.computer_import.open_file(
                    path=path,
                    password=password,
                )

            except WrongPasswordError:
                continue

            self.files.append(opened)
            self.closed_paths.remove(path)

    def _generate_password_error(self) -> str:
        """
        Generate why some files are still closed.
        """
        if len(self.name_by_path) == 1:
            return say('The password does not fit this file.')

        names: str = Formatter.names([
            self.name_by_path[path]
            for path in self.closed_paths
        ])

        return say('This password does not open {names}. Type the other one.', names=names)

    async def _take_password(self):
        """
        Open the files, a wrong password can be typed again.
        """
        password: str = self.password_input.value or ''
        self.password_input.error = None
        if not password:
            self.password_input.error = say('Type the password of the file.')
            return

        self.button.props('loading')
        try:
            await self._open_files(password)

        except (SealedFileError, OSError) as error:
            self.password_input.error = say_finished(
                Formatter.save_error(error),
            )
            return

        finally:
            self.button.props(remove='loading')

        if not self._is_open():
            return

        if self.closed_paths:
            self.password_input.error = self._generate_password_error()
        else:
            self._show_parts()

    def _show_question(self):
        """
        Ask for the password of the files.
        """
        with self.card:
            ui.label(say('Import from another computer')).classes('dialog-title')
            if len(self.name_by_path) > 1:
                ui.label(Formatter.names(list(self.name_by_path.values()))).classes('path')
            with ui.element('div').classes('sheet'):
                self.password_input = self.add_password(
                    title=say('Password'),
                    on_enter=self._take_password,
                )
            self.password_input.props('autofocus')
            ui.label(say(CONFIG_PASSWORD_TEXT)).classes('hint')
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Cancel'), on_click=self.dialog.close)
                self.button = Buttons.primary(
                    say('Continue'),
                    on_click=self._take_password,
                )

    async def show(self):
        """
        Ask for the password, or show at once what files without one have.
        """
        try:
            await self._open_files()

        except (SealedFileError, OSError) as error:
            self._delete_file()
            Toast.error(say_finished(Formatter.save_error(error)))
            return

        with ui.dialog() as self.dialog:
            self.card = ui.card().props('flat').classes('dialog')
        if self.closed_paths:
            self._show_question()
        else:
            self._show_parts()
        self.dialog.on('hide', self._finish)
        self.dialog.open()


class ComputerUpload:
    """
    Files from another computer that a person chooses.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state
        self.notice: ui.notification | None = None

    def hide_reading(self):
        """
        Take the notice away once the files are here or their upload has failed.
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

    @staticmethod
    async def _read_start(file: FileUpload) -> bytes:
        """
        Read the first bytes of a file.
        """
        async with aclosing(file.iterate(chunk_size=1024)) as chunks:
            return await anext(chunks, b'')

    @classmethod
    async def is_export(cls, file: FileUpload) -> bool:
        """
        Check by its first bytes if a file is one of this app for another computer.
        """
        start: bytes = await cls._read_start(file)

        return SealedReader.is_sealed(start) or b'"abs-config"' in start[:100]

    async def _save_files(self, files: list[FileUpload]) -> dict[Path, str]:
        """
        Save files into one new folder and return their names.
        """
        folder: Path = TransferDialog.determine_folder(self.state.manager)
        name_by_path: dict[Path, str] = {
            folder / str(number): file.name
            for number, file in enumerate(files)
        }
        try:
            folder.mkdir(mode=0o700, parents=True)
            for path, file in zip(name_by_path, files, strict=True):
                await file.save(path)

        except OSError:
            shutil.rmtree(folder, ignore_errors=True)
            raise

        return name_by_path

    async def take_files(self, files: list[FileUpload]):
        """
        Keep the chosen files until their password is there.
        """
        try:
            for file in files:
                start: bytes = await self._read_start(file)
                is_sealed: bool = SealedReader.is_sealed(start)
                if not is_sealed and file.size() > CONFIG_FILE_SIZE_LIMIT:
                    Toast.error(say(CONFIG_FILE_SIZE_ERROR))
                    return

            name_by_path: dict[Path, str] = await self._save_files(files)

        except OSError as error:
            Toast.error(say_finished(Formatter.save_error(error)))
            return

        finally:
            self.hide_reading()

        dialog: ComputerImportDialog = ComputerImportDialog(
            state=self.state,
            folder=next(iter(name_by_path)).parent,
            name_by_path=name_by_path,
        )
        await dialog.show()
