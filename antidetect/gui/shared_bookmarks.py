import asyncio
from functools import partial

from nicegui import ui
from nicegui.events import UploadEventArguments

from antidetect.bookmark_text import BookmarkText
from antidetect.gui.constants import (
    BOOKMARKS_FILE_ERROR,
    BOOKMARKS_HINT,
    BOOKMARKS_LIMIT_ERROR,
    BOOKMARKS_LINE_ERROR,
    BOOKMARKS_PLACEHOLDER,
    BOOKMARKS_TEXT,
    FILE_PICK_HANDLER,
    IMPORT_FILE_SIZE_ERROR,
    IMPORT_FILE_SIZE_LIMIT,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Buttons, FileDrop, PropertySheet, Toast
from antidetect.shared_bookmarks import SharedFolder
from antidetect.structures import Profile, SharedBookmarks, SharedLink


class SharedBookmarksDialog:
    """
    Dialog with the bookmarks that stand in every profile.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state
        self.folder: SharedFolder = state.manager.shared_folder
        self.shared: SharedBookmarks = SharedBookmarks()
        self.text_input: ui.textarea | None = None
        self.title_input: ui.input | None = None
        self.tag_select: ui.select | None = None
        self.count_label: ui.label | None = None
        self.save_button: ui.button | None = None
        self.upload: ui.upload | None = None

    def _list_tags(self) -> list[str]:
        """
        List the tags of the profiles and those that are chosen already.
        """
        tags: set[str] = set(self.shared.tags)
        for profile in self.state.manager.store.list_profiles():
            tags.update(profile.tags)

        return sorted(tags, key=str.casefold)

    def _generate_shared(self) -> SharedBookmarks:
        """
        Generate the shared bookmarks of the form.
        """
        return SharedBookmarks(
            title=self.title_input.value.strip() or SharedBookmarks().title,
            links=BookmarkText.parse(self.text_input.value),
            tags=self.tag_select.value,
        )

    def _show_count(self):
        """
        Say how the text is read.
        """
        text: str = self.text_input.value
        links: list[SharedLink] = BookmarkText.parse(text)
        line_by_number: dict[int, str] = BookmarkText.find_unknown_lines(text)
        is_too_long: bool = BookmarkText.is_too_long(links)
        is_problem: bool = is_too_long or bool(line_by_number)
        folders: dict[str, None] = dict.fromkeys(
            link.folder
            for link in links
            if link.folder
        )
        answer: str = say(BOOKMARKS_HINT)
        if is_too_long:
            answer = say(BOOKMARKS_LIMIT_ERROR)
        elif line_by_number:
            first_line: str = next(iter(line_by_number.values()))
            answer = say(
                BOOKMARKS_LINE_ERROR,
                count=len(line_by_number),
                numbers=Formatter.names(list(map(str, line_by_number))),
                line=Formatter.cut(text=first_line, limit=100),
            )
        elif folders:
            answer = say(
                '{count} bookmarks, folders: {names}',
                count=len(links),
                names=Formatter.join(folders),
            )
        elif links:
            answer = say('{count} bookmarks', count=len(links))
        self.count_label.set_text(answer)
        self.count_label.classes(
            add='bad' if is_problem else 'hint',
            remove='hint' if is_problem else 'bad',
        )
        self.save_button.set_enabled(not is_problem)

    async def _take_file(self, event: UploadEventArguments):
        """
        Add the bookmarks of a file that a browser has exported.
        """
        content: bytes = await event.file.read()
        self.upload.reset()
        links: list[SharedLink] = await asyncio.to_thread(
            BookmarkText.parse_page,
            content,
        )
        if not links:
            Toast.error(say(BOOKMARKS_FILE_ERROR))
            return

        text: str = self.text_input.value
        known: list[SharedLink] = BookmarkText.parse(text)
        new_links: list[SharedLink] = [
            link
            for link in links
            if link not in known
        ]
        parts: list[str] = [
            BookmarkText.generate([*known, *new_links]),
            *BookmarkText.find_unknown_lines(text).values(),
        ]
        self.text_input.set_value('\n'.join(parts))

    def _save(self, dialog: ui.dialog):
        """
        Save the bookmarks and say when open profiles get them.
        """
        shared: SharedBookmarks = self._generate_shared()
        try:
            self.folder.save(shared)

        except OSError as error:
            Toast.error(Formatter.save_error(error))
            return

        dialog.close()
        open_profiles: list[Profile] = [
            profile
            for profile in self.state.manager.store.list_profiles()
            if self.state.manager.is_open(profile.profile_id)
        ]
        text: str = say('Saved. Profiles show it from their next start.')
        if open_profiles:
            text = say('Saved. Open profiles show it after a restart.')
        Toast.show(text)

    def _add_sheet(self):
        """
        Add the name of the folder and the profiles that get it.
        """
        tags: list[str] = self._list_tags()
        with ui.element('div').classes('sheet'):
            with PropertySheet.add_row(say('Folder')):
                self.title_input = ui.input(value=self.shared.title)
                PropertySheet.name_control(control=self.title_input, title=say('Folder'))
            with PropertySheet.add_row(say('Tags')) as row:
                self.tag_select = ui.select(
                    tags,
                    value=self.shared.tags,
                    multiple=True,
                ).props('use-chips')
                PropertySheet.name_control(control=self.tag_select, title=say('Tags'))
                ui.label(say('Leave it empty for all profiles.')).classes('hint')
            row.set_visibility(bool(tags))

    def _add_buttons(self, dialog: ui.dialog):
        """
        Add the button of the file and those of the dialog.
        """
        with ui.element('div').classes('dialog-buttons'):
            file_button: ui.button = Buttons.default(say('Add from a browser file…'))
            file_button.on(
                'click',
                js_handler=FILE_PICK_HANDLER.replace('UPLOAD_ID', str(self.upload.id)),
            )
            ui.element('div').classes('space')
            Buttons.quiet(say('Cancel'), on_click=dialog.close)
            self.save_button = Buttons.primary(
                say('Save'),
                on_click=partial(self._save, dialog),
            )

    def show(self):
        """
        Show the shared bookmarks for a change.
        """
        self.shared = self.folder.read()
        with ui.dialog() as dialog, ui.card().props('flat').classes('dialog'):
            self.upload = ui.upload(
                max_file_size=IMPORT_FILE_SIZE_LIMIT,
                on_upload=self._take_file,
                on_rejected=partial(Toast.error, say(IMPORT_FILE_SIZE_ERROR)),
                auto_upload=True,
            ).classes('hidden')
            ui.label(say('Shared bookmarks')).classes('dialog-title')
            ui.label(say(BOOKMARKS_TEXT))
            self.text_input = ui.textarea(
                value=BookmarkText.generate(self.shared.links),
                placeholder=say(BOOKMARKS_PLACEHOLDER),
            ).classes('bookmarks-text')
            self.text_input.props['aria-label'] = say('Bookmarks')
            self.count_label = ui.label()
            self._add_sheet()
            self._add_buttons(dialog)
        self.text_input.on_value_change(self._show_count)
        self._show_count()
        FileDrop.attach(
            dialog=dialog,
            upload=self.upload,
            on_folder=partial(
                Toast.error,
                say('This is a folder: choose the file in it.'),
            ),
        )
        dialog.on('hide', dialog.delete)
        dialog.open()
