import asyncio
import re
from collections import Counter
from collections.abc import Callable
from functools import partial
from pathlib import Path

from loguru import logger
from nicegui import Client, ui
from nicegui.events import UploadEventArguments, ValueChangeEventArguments

from antidetect.browser import ChromeSetup
from antidetect.extension_files import (
    ExtensionFormatError,
    ExtensionManifest,
    ExtensionPackage,
    ExtensionReader,
)
from antidetect.extensions import ExtensionCatalog, ExtensionInUseError
from antidetect.gui.constants import (
    DELETE_EXTENSION_TEXT,
    EVERY_PAGE_PATTERN,
    EXTENSION_FILE_SIZE_ERROR,
    EXTENSION_FILE_SIZE_LIMIT,
    EXTENSION_FOLDER_ERROR,
    EXTENSION_LEAK_TEXT,
    EXTENSION_LINK_ERROR,
    EXTENSION_LINK_TEXT,
    EXTENSION_NOTE_BY_PERMISSION,
    EXTENSION_PLACE_TEXT,
    EXTENSION_TEXT_BY_PERMISSION,
    EXTENSION_TRUST_TEXT,
    EXTENSIONS_HINT,
    FILE_PICK_HANDLER,
    MANIFEST_V2_TEXT,
    MISSING_FOLDER_NOTE,
    OLDER_EXTENSION_TEXT,
    REMOTE_EXTENSION_FOLDER_ERROR,
    SHARED_EXTENSION_HINT,
    UNKNOWN_ERROR_TEXT,
    UNSIGNED_EXTENSION_TEXT,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.state import GuiState
from antidetect.gui.structures import ProfileForm
from antidetect.gui.widgets import (
    Buttons,
    ConfirmDialog,
    FileDrop,
    PropertySheet,
    Segments,
    Toast,
)
from antidetect.structures import BrowserKind, Extension, Profile
from antidetect.web_store import WebStore


class AddExtensionDialog:
    """
    Dialog that adds an extension from a file or a folder.
    """

    def __init__(
        self,
        state: GuiState,
        on_added: Callable[[Extension], None],
    ):
        self.state: GuiState = state
        self.on_added: Callable[[Extension], None] = on_added
        self.catalog: ExtensionCatalog = ExtensionCatalog(state.manager.store)
        self.client: Client = ui.context.client
        self.package: ExtensionPackage | None = None
        self.new_extension: Extension | None = None
        self.old_extension: Extension | None = None
        self.is_shared: bool = False
        self.is_same: bool = False
        self.place_text: str = ''
        self.show_page: Callable[[str], None] | None = None
        self.dialog: ui.dialog | None = None
        self.card: ui.card | None = None
        self.upload: ui.upload | None = None
        self.shared_hint: ui.label | None = None

    @staticmethod
    def _parse_version(version: str) -> tuple[int, ...]:
        """
        Parse a version as Chrome compares it: '1.10' -> (1, 10, 0, 0).
        """
        numbers: list[int] = [
            int(digits)
            for digits in re.findall(r'\d+', version)
        ]

        return tuple([*numbers, 0, 0, 0, 0][:4])

    @staticmethod
    def _add_warning(text: str):
        """
        Add a sentence with the sign of a warning.
        """
        with ui.element('div').classes('dialog-warning'):
            ui.icon('sym_o_warning', size='18px').classes('warn')
            ui.label(text)

    @staticmethod
    def _add_problem(problem: str):
        """
        Add why the last step did not work.
        """
        if problem:
            ui.label(problem).classes('bad path').props('role=alert')

    def _add_abilities(self):
        """
        Add what the extension can do in a profile.
        """
        extension: Extension = self.new_extension
        is_everywhere: bool = any(
            re.fullmatch(EVERY_PAGE_PATTERN, page)
            for page in extension.pages
        )
        if is_everywhere:
            ui.label(say('It can read and change every page.'))
        elif extension.pages:
            pages: str = Formatter.names(list(extension.pages))
            ui.label(say('It can read and change {pages}.', pages=pages)).classes('path')
        if extension.permissions:
            permissions: str = ', '.join(extension.permissions)
            ui.label(
                say('Permissions: {permissions}.', permissions=permissions),
            ).classes('path')
        for permission, text in EXTENSION_TEXT_BY_PERMISSION.items():
            if permission in extension.permissions:
                self._add_warning(say(text))
        if extension.manifest_version == 2:
            self._add_warning(say(MANIFEST_V2_TEXT))

    def _show_progress(self, title: str):
        """
        Show that the files are read or copied.
        """
        self.card.clear()
        with self.card, ui.element('div').classes('dialog-line'):
            ui.spinner(size='18px')
            ui.label(title).classes('dialog-title').props('role=status')

    def _show_problem(self, error: Exception):
        """
        Show the last page again with an error, an unknown one goes to the log too.
        """
        problem: str = Formatter.save_error(error)
        is_refusal: bool = isinstance(
            error,
            (ExtensionFormatError, ExtensionInUseError),
        )
        if not is_refusal:
            logger.opt(exception=error).error('Extension not added')
        if not is_refusal and not isinstance(error, OSError):
            problem = say(
                UNKNOWN_ERROR_TEXT,
                reason=problem or type(error).__name__,
            )
        if not self.dialog.is_deleted:
            self.show_page(problem)

    def _finish(self, extension: Extension):
        """
        Close the dialog and load the extension in the profile.
        """
        if not self.dialog.is_deleted:
            self.dialog.close()
        self.state.mark_changed()
        if self.client.is_deleted:
            return

        with self.client:
            self.on_added(extension)

    async def _install(self):
        """
        Copy the files of the extension into the app.
        """
        self._show_progress(say('Adding {title}…', title=self.new_extension.title))
        try:
            extension: Extension = await asyncio.to_thread(
                self.catalog.install,
                package=self.package,
                is_shared=self.is_shared,
            )

        except Exception as error:
            self._show_problem(error)
            return

        self._finish(extension)

    def _pick_place(self, place: str):
        """
        Choose the profiles that load the extension.
        """
        self.is_shared = place == 'all'
        self.shared_hint.set_visibility(self.is_shared)

    def _show_new(self, problem: str = ''):
        """
        Ask before a new extension is added.
        """
        self.show_page = self._show_new
        name: str = f'{self.new_extension.title} {self.new_extension.version}'
        self.card.clear()
        with self.card:
            ui.label(say('Add {name}?', name=name)).classes('dialog-title')
            self._add_abilities()
            ui.label(say(EXTENSION_TRUST_TEXT)).classes('hint')
            with ui.element('div').classes('sheet-line'):
                ui.label(say('Load it in'))
                place: Segments = Segments(
                    titles={
                        'one': say('Only this profile'),
                        'all': say('Every profile'),
                    },
                    on_pick=self._pick_place,
                    label=say('Load it in'),
                )
                place.render('all' if self.is_shared else 'one')
            self.shared_hint = ui.label(say(SHARED_EXTENSION_HINT)).classes('hint')
            self.shared_hint.set_visibility(self.is_shared)
            self._add_problem(problem)
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Cancel'), on_click=self.dialog.close)
                Buttons.primary(say('Add'), on_click=self._install)

    def _show_old(self, problem: str = ''):
        """
        Ask what to do with an extension that the app has already.
        """
        self.show_page = self._show_old
        old_version: str = self.old_extension.version
        new_version: str = self.new_extension.version
        is_older: bool = (
            self._parse_version(new_version) < self._parse_version(old_version)
        )
        users: list[str] = [
            profile.name
            for profile in self.catalog.list_users(self.old_extension)
        ]
        self.card.clear()
        with self.card:
            ui.label(
                say(
                    '{title} {old_version} is in the app already',
                    title=self.old_extension.title,
                    old_version=old_version,
                ),
            ).classes('dialog-title')
            if is_older:
                self._add_warning(
                    say(
                        OLDER_EXTENSION_TEXT,
                        new_version=new_version,
                        old_version=old_version,
                    ),
                )
            elif not self.is_same:
                ui.label(
                    say(
                        'Replace it with {new_version}? Its data in the profiles stays.',
                        new_version=new_version,
                    ),
                )
            if users:
                ui.label(
                    say('It loads in {names}.', names=Formatter.names(users)),
                ).classes('path')
            self._add_abilities()
            if not self.is_same and not self.package.is_signed:
                self._add_warning(say(UNSIGNED_EXTENSION_TEXT))
            self._add_problem(problem)
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Cancel'), on_click=self.dialog.close)
                use_title: str = say('Use {old_version}', old_version=old_version)
                use: Callable[[], None] = partial(
                    self._finish,
                    self.old_extension,
                )
                if self.is_same:
                    Buttons.primary(use_title, on_click=use)
                elif is_older:
                    Buttons.default(say('Replace'), on_click=self._install)
                    Buttons.primary(use_title, on_click=use)
                else:
                    Buttons.default(use_title, on_click=use)
                    Buttons.primary(say('Replace'), on_click=self._install)

    async def _read(self, read: Callable[[], ExtensionPackage]):
        """
        Read an extension and ask before anything is added.
        """
        self._show_progress(say('Reading the extension…'))
        self.is_shared = False
        self.is_same = False
        try:
            self.package = await asyncio.to_thread(read)
            self.new_extension = self.package.manifest.generate_extension(
                path=Path('extension'),
                is_shared=False,
            )
            self.old_extension = self.catalog.find_twin(self.package)
            if self.old_extension:
                self.is_same = await asyncio.to_thread(
                    self.catalog.is_same,
                    package=self.package,
                    extension=self.old_extension,
                )

        except Exception as error:
            self._show_problem(error)
            return

        if self.dialog.is_deleted:
            return

        if self.old_extension:
            self._show_old()
        else:
            self._show_new()

    async def _download(self, extension_id: str):
        """
        Download an extension of the Chrome Web Store and read it.
        """
        self._show_progress(say('Downloading the extension…'))
        try:
            content: bytes = await WebStore().fetch(extension_id)

        except Exception as error:
            self._show_problem(error)
            return

        if not self.dialog.is_deleted:
            await self._read(partial(ExtensionReader().read_archive, content))

    async def _read_place(self):
        """
        Read the extension of a typed link or path.
        """
        extension_id: str | None = WebStore.find_extension_id(self.place_text)
        if extension_id:
            await self._download(extension_id)
            return

        if not self.state.is_local:
            self._show_sources(
                say(EXTENSION_LINK_ERROR) if self.place_text.strip() else '',
            )
            return

        # 'Copy as path' of Windows adds quotes: "C:\Extensions\My wallet".
        path_text: str = self.place_text.strip().strip('"\'')
        if path_text:
            await self._read(partial(ExtensionReader().read, path_text))

    def _show_sources(self, problem: str = ''):
        """
        Show the ways to give an extension.
        """
        self.show_page = self._show_sources
        self.card.clear()
        with self.card:
            ui.label(say('Add an extension')).classes('dialog-title')
            with ui.element('div').classes('sheet-line'):
                Buttons.default(say('Choose a .zip or .crx file…')).on(
                    'click',
                    js_handler=FILE_PICK_HANDLER.replace(
                        'UPLOAD_ID',
                        str(self.upload.id),
                    ),
                )
                ui.label(say('or drop it here')).classes('hint')
            ui.label(
                say(EXTENSION_PLACE_TEXT)
                if self.state.is_local
                else say(EXTENSION_LINK_TEXT),
            )
            with ui.element('div').classes('sheet-line w-full'):
                place_input: ui.input = ui.input(
                    placeholder='https://chromewebstore.google.com/detail/…',
                )
                place_input.bind_value(self, 'place_text')
                place_input.classes('mono grow')
                if problem and self.place_text:
                    place_input.props('autofocus')
                place_input.on('keydown.enter', self._read_place)
                PropertySheet.name_control(
                    control=place_input,
                    title=say('Link or folder of the extension'),
                )
                Buttons.default(say('Open'), on_click=self._read_place)
            self._add_problem(problem)
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Cancel'), on_click=self.dialog.close)

    async def _take_file(self, event: UploadEventArguments):
        """
        Read a dropped or chosen file.
        """
        content: bytes = await event.file.read()
        self.upload.reset()
        await self._read(partial(ExtensionReader().read_archive, content))

    def show(self):
        """
        Ask for an extension in a new dialog.
        """
        with ui.dialog() as self.dialog:
            self.card = ui.card().props('flat').classes('dialog wide')
            self.upload = ui.upload(
                max_file_size=EXTENSION_FILE_SIZE_LIMIT,
                on_upload=self._take_file,
                on_rejected=partial(
                    self._show_sources,
                    say(EXTENSION_FILE_SIZE_ERROR),
                ),
                auto_upload=True,
            )
        self.upload.classes('hidden')
        folder_problem: str = say(REMOTE_EXTENSION_FOLDER_ERROR)
        if self.state.is_local:
            folder_problem = say(EXTENSION_FOLDER_ERROR)
        FileDrop.attach(
            dialog=self.dialog,
            upload=self.upload,
            on_folder=partial(self._show_sources, folder_problem),
        )
        self.dialog.on('hide', self.dialog.delete)
        self._show_sources()
        self.dialog.open()


class ExtensionField:
    """
    Choice of the unpacked extensions that a profile loads.
    """

    def __init__(
        self,
        state: GuiState,
        form: ProfileForm,
        generate_profile: Callable[[], Profile],
    ):
        self.state: GuiState = state
        self.form: ProfileForm = form
        self.generate_profile: Callable[[], Profile] = generate_profile
        self.catalog: ExtensionCatalog = ExtensionCatalog(state.manager.store)
        self.extensions: list[Extension] = []
        self.checkbox_by_name: dict[str, ui.checkbox] = {}
        self.note_by_name: dict[str, ui.label] = {}
        self.leak_warning: ui.label | None = None
        self.box: ui.element | None = None

    def _list_names(self) -> list[str]:
        """
        Return the names of the extensions that the form loads.
        """
        if not self.form.extensions:
            return []

        if self.form.extension_names is not None:
            return self.form.extension_names

        return [
            extension.name
            for extension in self.extensions
            if extension.is_shared
        ]

    def _choose(self, names: list[str]):
        """
        Put the chosen extensions into the form, the shared ones alone are the default.
        """
        shared_names: set[str] = {
            extension.name
            for extension in self.extensions
            if extension.is_shared
        }
        changes: dict[str, object] = self.catalog.generate_changes(
            None if shared_names and set(names) == shared_names else names,
        )
        for name, value in changes.items():
            setattr(self.form, name, value)

    def _pick(self, name: str, event: ValueChangeEventArguments):
        """
        Load an extension in the profile or leave it out.
        """
        names: list[str] = self._list_names()
        if event.value == (name in names):
            return

        if event.value:
            self._choose([*names, name])
        else:
            self._choose([other for other in names if other != name])

    def _is_leak_possible(self, profile: Profile) -> bool:
        """
        Check if the browser of a profile lets extensions go past its proxy.
        """
        setup: ChromeSetup = ChromeSetup(self.state.manager.store.settings)

        return bool(profile.proxy_id) and not setup.is_identity_native(profile)

    def _generate_note(self, extension: Extension, profile: Profile) -> str:
        """
        Generate what a person must know about an extension in the browser of the profile.
        """
        if extension.problem:
            return say_finished(extension.problem)

        notes: list[str] = []
        is_abs: bool = profile.browser is BrowserKind.ABS
        if extension.manifest_version == 2 and not is_abs:
            notes.append(say(MANIFEST_V2_TEXT))
        if self._is_leak_possible(profile):
            notes += [
                say(note)
                for permission, note in EXTENSION_NOTE_BY_PERMISSION.items()
                if permission in extension.permissions
            ]

        return Formatter.sentences(notes)

    def _add_row(self, name: str, title: str):
        """
        Add the checkbox of an extension with a place for its note.
        """
        with ui.element('div').classes('extension-row'):
            checkbox: ui.checkbox = ui.checkbox(
                title,
                on_change=partial(self._pick, name),
            )
            checkbox.props('dense')
            self.checkbox_by_name[name] = checkbox
            self.note_by_name[name] = ui.label().classes('hint warn')

    def _show_rows(self):
        """
        Show a row for each extension of the app and for each chosen one that is gone.
        """
        self.extensions = self.catalog.list_extensions()
        titles: Counter[str] = Counter(
            extension.title
            for extension in self.extensions
        )
        self.checkbox_by_name = {}
        self.note_by_name = {}
        self.box.clear()
        with self.box:
            for extension in self.extensions:
                title: str = f'{extension.title} {extension.version}'.strip()
                if titles[extension.title] > 1:
                    title += f' ({extension.name})'
                self._add_row(name=extension.name, title=title)
            for name in self._list_names():
                if name not in self.checkbox_by_name:
                    self._add_row(name=name, title=name)
            if self.checkbox_by_name:
                ui.label(say(EXTENSIONS_HINT)).classes('hint')
            self.leak_warning = ui.label(say(EXTENSION_LEAK_TEXT)).classes('hint warn')

    def refresh(self):
        """
        Show the choice of the form and the notes for its browser.
        """
        names_in_app: set[str] = {
            ExtensionManifest.generate_name(path)
            for path in self.state.manager.store.list_extension_folders()
        }
        names: list[str] = self._list_names()
        if self.checkbox_by_name.keys() != names_in_app.union(names):
            self._show_rows()
            names = self._list_names()
        profile: Profile = self.generate_profile()
        note_by_name: dict[str, str] = {
            extension.name: self._generate_note(
                extension=extension,
                profile=profile,
            )
            for extension in self.extensions
        }
        for name, checkbox in self.checkbox_by_name.items():
            checkbox.set_value(name in names)
            self.note_by_name[name].set_text(
                note_by_name.get(name, say(MISSING_FOLDER_NOTE)),
            )
        self.leak_warning.set_visibility(
            bool(names) and self._is_leak_possible(profile),
        )

    def _take_added(self, extension: Extension):
        """
        Load a new extension in the profile.
        """
        names: list[str] = self._list_names()
        self._show_rows()
        self._choose([*names, extension.name])
        self.refresh()
        Toast.show(
            say('{name} added.', name=f'{extension.title} {extension.version}'),
        )

    def _open_dialog(self):
        """
        Ask for an extension to add.
        """
        AddExtensionDialog(
            state=self.state,
            on_added=self._take_added,
        ).show()

    def render(self):
        """
        Add the list to the current container.
        """
        self.box = ui.element('div').classes('contents')
        Buttons.link(say('Add extension…'), on_click=self._open_dialog).classes(
            'self-start',
        )
        self._show_rows()
        self.refresh()


class ExtensionList:
    """
    Extensions of the app with the profiles that load them.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state
        self.catalog: ExtensionCatalog = ExtensionCatalog(state.manager.store)
        self.client: Client | None = None
        self.box: ui.element | None = None
        self.shown_rows: list[tuple[Extension, str]] = []
        self.seen_version: int = 0
        self.leaving_paths: set[Path] = set()

    def _describe_users(self, extension: Extension) -> str:
        """
        Describe who loads an extension: 'loads in Shop DE, Ads US'.
        """
        names: list[str] = [
            profile.name
            for profile in self.catalog.list_users(extension)
        ]

        return (
            say('loads in {names}', names=Formatter.names(names))
            if names
            else say('loads in no profile')
        )

    async def _delete(self, extension: Extension):
        """
        Delete an extension once no script adds one, not while an open profile uses it.
        """
        if extension.path in self.leaving_paths:
            return

        self.leaving_paths.add(extension.path)
        problem: str = ''
        try:
            await asyncio.to_thread(self.catalog.delete, extension)

        except (ExtensionInUseError, OSError) as error:
            problem = Formatter.save_error(error)
        self.leaving_paths.discard(extension.path)
        self.state.mark_changed()
        if self.client.is_deleted:
            return

        if problem:
            Toast.error(problem)
        else:
            Toast.show(say('{name} deleted.', name=extension.title))

    def _ask_delete(self, extension: Extension):
        """
        Ask before the folder of an extension is deleted.
        """
        # Trap: NiceGUI deletes a dialog with the row that opened it: 'self.box.clear()'.
        with self.client:
            ConfirmDialog.show(
                title=say('Delete {title}?', title=extension.title),
                text=say(
                    DELETE_EXTENSION_TEXT,
                    users=self._describe_users(extension),
                    path=extension.path.with_name(extension.name),
                ),
                button_title=say('Delete'),
                on_confirm=partial(self._delete, extension),
            )

    def _add_row(self, extension: Extension, users: str):
        """
        Add an extension with its button to the list.
        """
        title: str = f'{extension.title} {extension.version}'.strip()
        with ui.element('div').classes('extension-row'):
            with ui.element('div').classes('sheet-line'):
                ui.label(f'{title}, {users}.').classes('path grow')
                Buttons.link(
                    say('Delete…'),
                    on_click=partial(self._ask_delete, extension),
                )
            ui.label(say_finished(extension.problem)).classes('bad')

    def show_rows(self):
        """
        Show the extensions that the app has now.
        """
        self.seen_version = self.state.version
        rows: list[tuple[Extension, str]] = [
            (extension, self._describe_users(extension))
            for extension in self.catalog.list_extensions()
        ]
        if rows == self.shown_rows:
            return

        self.shown_rows = rows
        self.box.clear()
        with self.box:
            for extension, users in rows:
                self._add_row(extension=extension, users=users)

    def refresh(self):
        """
        Show the list again after a change in any tab.
        """
        if self.state.version != self.seen_version:
            self.show_rows()

    def render(self):
        """
        Add the list to the current container.
        """
        self.client = ui.context.client
        self.box = ui.element('div').classes('contents')
        self.show_rows()
        ui.timer(0.25, self.refresh)
