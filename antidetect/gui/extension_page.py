import asyncio
from collections.abc import Coroutine
from functools import partial
from pathlib import Path

from nicegui import Client, ui
from nicegui.events import UploadEventArguments

from antidetect.constants import EXTENSION_PAGE_URL, EXTENSION_VISIBLE_RIGHT
from antidetect.extension_files import ExtensionFormatError
from antidetect.extension_updates import ExtensionUpdater
from antidetect.extensions import ExtensionCatalog, ExtensionInUseError
from antidetect.gui.constants import (
    DELETE_EXTENSION_TEXT,
    EXTENSION_DROP_HINT,
    EXTENSION_FILE_SIZE_ERROR,
    EXTENSION_FILE_SIZE_LIMIT,
    EXTENSION_FOLDER_ERROR,
    EXTENSION_SHELF,
    EXTENSIONS_PAGE_HINT,
    REFRESH_INTERVAL_S,
    REMOTE_EXTENSION_FOLDER_ERROR,
)
from antidetect.gui.extension_face import ExtensionFace
from antidetect.gui.extension_place import PlaceDialog
from antidetect.gui.extensions import AddExtensionDialog
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.state import GuiState
from antidetect.gui.structures import ExtensionRow, ShelfEntry
from antidetect.gui.widgets import (
    Buttons,
    ConfirmDialog,
    FileDrop,
    FolderOpener,
    Toast,
)
from antidetect.structures import (
    Extension,
    ExtensionPlace,
    ExtensionRecord,
    Profile,
)


class ExtensionsPage:
    """
    Library of the extensions with where each one loads and its updates.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state
        self.updater: ExtensionUpdater = state.manager.extension_updater
        self.catalog: ExtensionCatalog = self.updater.catalog
        self.client: Client | None = None
        self.box: ui.element | None = None
        self.shelf_box: ui.element | None = None
        self.shelf_title: ui.label | None = None
        self.check_button: ui.button | None = None
        self.shown_rows: list[ExtensionRow] | None = None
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

    def _describe_place(
        self,
        extension: Extension,
        users: list[Profile],
    ) -> str:
        """
        Describe where an extension loads: 'Every profile', 'Tag shop · 3 profiles'.
        """
        place: ExtensionPlace = self.catalog.find_place(extension)
        profile_count: int = len(self.state.manager.store.profile_by_id)
        count_text: str = say('{count} profiles', count=len(users))
        if place.every_profile:
            if len(users) == profile_count:
                return say('Every profile')

            return say(
                'Every profile but {count}',
                count=profile_count - len(users),
            )

        if place.tags:
            tags: str = say('Tag {tags}', tags=Formatter.join(place.tags))

            return f'{tags} · {count_text}'

        if len(users) == 1:
            return users[0].name

        return count_text if users else say('No profile')

    def _generate_row(self, extension: Extension) -> ExtensionRow:
        """
        Generate what the page shows about an extension.
        """
        users: list[Profile] = self.catalog.list_users(extension)
        record: ExtensionRecord = self.catalog.find_record(extension.name)
        if not self.updater.is_newer(
            version=record.new_version,
            extension=extension,
        ):
            record = record.model_copy(update={'new_version': '', 'new_rights': []})
        is_downloaded: bool = (
            bool(record.new_version)
            and self.catalog.determine_update_file(extension).exists()
        )

        return ExtensionRow(
            extension=extension,
            record=record,
            place_text=self._describe_place(extension=extension, users=users),
            user_names=tuple(user.name for user in users),
            waiting_names=(
                tuple(self.catalog.list_open_names(extension))
                if is_downloaded
                else ()
            ),
        )

    async def _change(
        self,
        change: Coroutine[None, None, None],
        done_text: str = '',
    ):
        """
        Wait for a change of an extension and say how it went.
        """
        problem: str = ''
        try:
            await change

        except (ExtensionFormatError, ExtensionInUseError, OSError) as error:
            problem = say_finished(Formatter.save_error(error))
        self.state.mark_changed()
        if self.client.is_deleted:
            return

        with self.client:
            if problem:
                Toast.error(problem)
            elif done_text:
                Toast.show(done_text)

    async def _delete(self, extension: Extension):
        """
        Delete an extension once no script adds one, not while an open profile uses it.
        """
        if extension.path in self.leaving_paths:
            return

        self.leaving_paths.add(extension.path)
        try:
            await self._change(
                change=asyncio.to_thread(self.catalog.delete, extension),
                done_text=say('{name} deleted.', name=extension.title),
            )

        finally:
            self.leaving_paths.discard(extension.path)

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
                ),
                button_title=say('Delete'),
                on_confirm=partial(self._delete, extension),
            )

    def _open_place(self, extension: Extension):
        """
        Ask which profiles load an extension.
        """
        with self.client:
            PlaceDialog(state=self.state, extension=extension).show()

    async def _update(self, extension: Extension):
        """
        Download the new version of an extension and install it.
        """
        await self._change(self.updater.update(extension))

    async def _accept(self, extension: Extension, rights: list[str]):
        """
        Install the new version of an extension with its new rights.
        """
        await self._change(
            self.updater.accept(extension=extension, rights=rights),
        )

    def _refuse(self, extension: Extension, version: str):
        """
        Stay with the version that the app has.
        """
        self.updater.refuse(extension=extension, version=version)
        self.state.mark_changed()

    def _switch_updates(self, extension: Extension, updates_itself: bool):
        """
        Let an extension update itself or leave its updates to the person.
        """
        self.catalog.change_record(
            name=extension.name,
            changes={'updates_itself': updates_itself, 'checked_at': None},
        )
        self.state.mark_changed()

    def _add_news(self, row: ExtensionRow):
        """
        Add what the person has to know about the updates of an extension.
        """
        extension: Extension = row.extension
        record: ExtensionRecord = row.record
        version: str = record.new_version
        if record.new_rights:
            rights: list[str] = ExtensionFace.list_rights(
                tuple(record.new_rights),
            )
            with ui.element('div').classes('extension-news'):
                ui.label(
                    say(
                        'Version {version} asks for more: {rights}.',
                        version=version,
                        rights=Formatter.join(rights),
                    ),
                ).classes('warn')
                Buttons.link(
                    say('Allow and update'),
                    on_click=partial(
                        self._accept,
                        extension,
                        record.new_rights,
                    ),
                )
                Buttons.link(
                    say('Stay with {version}', version=extension.version),
                    on_click=partial(self._refuse, extension, version),
                )
        elif row.waiting_names:
            ui.label(
                say(
                    'Version {version} is here. Close {names} to install it.',
                    version=version,
                    names=Formatter.names(list(row.waiting_names)),
                ),
            ).classes('hint')
        elif version:
            with ui.element('div').classes('extension-news'):
                ui.label(say('Version {version} is out.', version=version))
                Buttons.link(
                    say('Update'),
                    on_click=partial(self._update, extension),
                )
        elif record.is_gone:
            ui.label(
                say('The Chrome Web Store does not have it any more.'),
            ).classes('hint warn')
        elif self.updater.is_newer(
            version=record.refused_version,
            extension=extension,
        ):
            ui.label(
                say(
                    'Version {version} stays out until the store has a newer one.',
                    version=record.refused_version,
                ),
            ).classes('hint')

    def _add_menu(self, row: ExtensionRow):
        """
        Add the rare actions of an extension.
        """
        extension: Extension = row.extension
        label: str = say('More actions')
        with Buttons.icon(icon='more_vert', label=label), ui.menu():
            if extension.is_from_store:
                updates_itself: bool = row.record.updates_itself
                ui.menu_item(
                    say('Stop updating by itself')
                    if updates_itself
                    else say('Update by itself'),
                    on_click=partial(
                        self._switch_updates,
                        extension,
                        not updates_itself,
                    ),
                )
                # Trap: the app window on macOS opens a link that is clicked, never 'window.open()'.
                store_item: ui.menu_item = ui.menu_item(say('Open in the store'))
                store_item.props['href'] = EXTENSION_PAGE_URL.format(
                    extension_id=extension.extension_id,
                )
                store_item.props['target'] = '_blank'
            if self.state.is_local:
                ui.menu_item(
                    say('Show the folder'),
                    on_click=partial(FolderOpener.open_folder, extension.path),
                )
            ui.menu_item(
                say('Delete…'),
                on_click=partial(self._ask_delete, extension),
            ).classes('bad')

    def _add_row(self, row: ExtensionRow):
        """
        Add an extension to the list.
        """
        extension: Extension = row.extension
        rights: list[str] = ExtensionFace.list_rights(
            extension.permissions
            + extension.pages
            + ((EXTENSION_VISIBLE_RIGHT,) if extension.is_visible else ()),
        )
        with ui.element('div').classes('library-row'):
            ExtensionFace.add_icon(extension)
            with ui.element('div').classes('library-text'):
                with ui.element('div').classes('sheet-line'):
                    ui.label(extension.title).classes('library-title path')
                    ui.label(extension.version).classes('hint')
                if extension.problem:
                    ui.label(say_finished(extension.problem)).classes('bad path')
                else:
                    ui.label(' · '.join(rights)).classes('hint path')
                self._add_news(row)
            place_button: ui.button = Buttons.default(
                row.place_text,
                on_click=partial(self._open_place, extension),
            )
            place_button.classes('library-place')
            place_button.props['title'] = Formatter.names(list(row.user_names))
            self._add_menu(row)

    def _take_added(self, extension: Extension):
        """
        Say what was added and ask for the profiles when it loads in none yet.
        """
        name: str = f'{extension.title} {extension.version}'
        Toast.show(say('{name} added.', name=name))
        self.state.mark_changed()
        if not self.catalog.list_users(extension) and not extension.is_shared:
            self._open_place(extension)

    def _create_dialog(self) -> AddExtensionDialog:
        """
        Create a dialog that adds an extension to the library.
        """
        return AddExtensionDialog(
            state=self.state,
            on_added=self._take_added,
            is_library=True,
        )

    async def _add_known(self, entry: ShelfEntry):
        """
        Ask for an extension of the shelf.
        """
        with self.client:
            await self._create_dialog().show_known(entry.extension_id)

    def _add_shelf_card(self, entry: ShelfEntry):
        """
        Add a known extension of the store that the app does not have.
        """
        with ui.element('div').classes('shelf-card'):
            ui.icon(entry.icon).classes('extension-icon')
            with ui.element('div').classes('library-text'):
                ui.label(entry.title).classes('library-title cut')
                ui.label(say(entry.text)).classes('hint')
            add_button: ui.button = Buttons.default(
                say('Add'),
                on_click=partial(self._add_known, entry),
            )
            add_button.props['aria-label'] = say('Add {name}', name=entry.title)

    def show_rows(self):
        """
        Show the extensions that the app has now and those of the shelf that it has not.
        """
        self.seen_version = self.state.version
        rows: list[ExtensionRow] = [
            self._generate_row(extension)
            for extension in self.catalog.list_extensions()
        ]
        if rows == self.shown_rows:
            return

        self.shown_rows = rows
        self.box.clear()
        with self.box:
            for row in rows:
                self._add_row(row)
        known_ids: set[str] = {row.extension.extension_id for row in rows}
        entries: list[ShelfEntry] = [
            entry
            for entry in EXTENSION_SHELF
            if entry.extension_id not in known_ids
        ]
        self.shelf_title.set_visibility(bool(entries))
        self.shelf_box.clear()
        with self.shelf_box:
            for entry in entries:
                self._add_shelf_card(entry)

    def _refresh(self):
        """
        Show the list again after a change in any tab.
        """
        if self.state.version != self.seen_version:
            self.show_rows()

    async def _check(self):
        """
        Ask the store for new versions now.
        """
        self.check_button.props('loading')
        old_versions: dict[str, str] = {
            extension.name: extension.version
            for extension in self.catalog.list_extensions()
        }
        try:
            await self.updater.check()
            await asyncio.to_thread(self.updater.install_ready)

        except ExtensionFormatError as error:
            Toast.error(say_finished(str(error)))
            return

        finally:
            self.check_button.props(remove='loading')
            self.state.mark_changed()

        updated: list[str] = [
            f'{extension.title} {extension.version}'
            for extension in self.catalog.list_extensions()
            if old_versions.get(extension.name) != extension.version
        ]
        self.show_rows()
        if updated:
            Toast.show(say('Updated: {names}.', names=Formatter.names(updated)))
        elif not any(row.record.new_version for row in self.shown_rows):
            Toast.show(say('There are no new versions.'))

    def _open_dialog(self):
        """
        Ask for an extension to add.
        """
        self._create_dialog().show()

    async def _take_file(self, event: UploadEventArguments):
        """
        Ask for the extension of a file that was dropped on the page.
        """
        content: bytes = await event.file.read()
        event.sender.reset()
        await self._create_dialog().show_file(content)

    def _add_drop(self, page: ui.element):
        """
        Take the files that are dropped anywhere on the page.
        """
        upload: ui.upload = ui.upload(
            max_file_size=EXTENSION_FILE_SIZE_LIMIT,
            on_upload=self._take_file,
            on_rejected=partial(Toast.error, say(EXTENSION_FILE_SIZE_ERROR)),
            auto_upload=True,
        )
        upload.classes('hidden')
        folder_problem: str = REMOTE_EXTENSION_FOLDER_ERROR
        if self.state.is_local:
            folder_problem = EXTENSION_FOLDER_ERROR
        FileDrop.attach(
            dialog=page,
            upload=upload,
            on_folder=partial(Toast.error, say(folder_problem)),
        )

    def render(self):
        """
        Add the page to the current container.
        """
        self.client = ui.context.client
        with ui.element('div').classes('page-header'):
            ui.label(say('Extensions')).classes('page-title')
            ui.element('div').classes('space')
            self.check_button = Buttons.quiet(
                say('Check for updates'),
                on_click=self._check,
            )
            Buttons.primary(
                say('Add extension'),
                on_click=self._open_dialog,
                icon='add',
            ).classes('page-main-action')
        with ui.element('div').classes('page-body') as page:
            ui.label(say(EXTENSIONS_PAGE_HINT)).classes('hint library-hint')
            self.box = ui.element('div').classes('library')
            self.shelf_title = ui.label(say('From the Chrome Web Store'))
            self.shelf_title.classes('section-title library-shelf-title')
            self.shelf_box = ui.element('div').classes('shelf')
            ui.label(say(EXTENSION_DROP_HINT)).classes('hint library-hint')
            self._add_drop(page)
        self.show_rows()
        ui.timer(REFRESH_INTERVAL_S, self._refresh)
