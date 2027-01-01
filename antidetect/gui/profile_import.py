import asyncio
from collections.abc import Callable
from contextlib import aclosing
from functools import partial

from nicegui import background_tasks, ui
from nicegui.events import (
    GenericEventArguments,
    MultiUploadEventArguments,
    UploadEventArguments,
)

from antidetect.gui.constants import (
    FILE_PICK_HANDLER,
    FILES_INSTEAD_TEXT,
    IMPORT_COLUMNS,
    IMPORT_DROP_HANDLER,
    IMPORT_DROP_HINT,
    IMPORT_DROP_TEXT,
    IMPORT_EMPTY_FOLDER_TEXT,
    IMPORT_FILE_SIZE_ERROR,
    IMPORT_FILE_SIZE_LIMIT,
    IMPORT_FILTER_SCRIPT,
    IMPORT_FOLDER_HANDLER,
    IMPORT_LARGE_FOLDER_TEXT,
    IMPORT_LINES_TEXT,
    IMPORT_PLACEHOLDER,
    IMPORT_READING_HANDLER,
    IMPORT_TEXT,
    IMPORT_TITLES_TEXT,
    NO_PROXY_FORBIDDEN_TEXT,
    NO_PROXY_TEXT,
    REFRESH_INTERVAL_S,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.import_run import ProfileImportRun
from antidetect.gui.language import say, say_finished
from antidetect.gui.moved_profiles import ProfileUpload
from antidetect.gui.profile_move import ProfileMovePanel, SourceTiles
from antidetect.gui.slots import IMPORT_NAME_SLOT, IMPORT_NOTE_SLOT
from antidetect.gui.state import GuiState
from antidetect.gui.table_columns import TableColumns
from antidetect.gui.templates import TemplateField
from antidetect.gui.widgets import Buttons, Toast
from antidetect.import_files import ImportFileReader
from antidetect.moving.constants import SOURCE_INFO_BY_KIND
from antidetect.moving.structures import SourceKind
from antidetect.profile_list import ProfileImporter
from antidetect.sealed_file import SealedReader
from antidetect.spreadsheet import CellFileError
from antidetect.structures import (
    AddedProfile,
    ImportFile,
    LeftOutProfile,
    ListedProfile,
    ProfileList,
)


class ProfileImportDialog:
    """
    Dialog that adds profiles of other antidetect browsers, tables, files and folders.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state
        self.profile_upload: ProfileUpload = ProfileUpload(state)
        self.importer: ProfileImporter = ProfileImporter(state.manager)
        self.reader: ImportFileReader = ImportFileReader(self.importer.parser)
        self.text: str = ''
        self.renames_taken: bool = False
        self.template_field: TemplateField = TemplateField(state)
        self.found: ProfileList | None = None
        self.run: ProfileImportRun | None = None
        self.panel: ProfileMovePanel | None = None
        self.takes_files: bool = True
        self.dialog: ui.dialog | None = None
        self.card: ui.card | None = None
        self.upload: ui.upload | None = None
        self.progress_label: ui.label | None = None
        self.progress_bar: ui.linear_progress | None = None

    @staticmethod
    def _generate_row(
        line: ListedProfile | LeftOutProfile | AddedProfile,
    ) -> dict[str, object]:
        """
        Generate the row of a profile, one that stays out has its reason.
        """
        if isinstance(line, LeftOutProfile):
            return {
                'line': line.line,
                'name': line.name or say('Line {number}', number=line.line),
                'note': say_finished(line.reason),
                'is_bad': True,
            }

        row: dict[str, object] = {
            'line': line.line,
            'name': line.name,
            'note': '\n'.join(map(say_finished, line.warnings)),
            'is_bad': False,
        }
        if isinstance(line, ListedProfile):
            row['proxy'] = line.proxy or say('No proxy')
            row['cookies'] = len(line.cookies.cookies) if line.cookies else ''

        return row

    def _add_table(
        self,
        lines: list[ListedProfile | LeftOutProfile | AddedProfile],
        column_names: tuple[str, ...],
    ):
        """
        Add a table of profiles, those with a problem are above the others.
        """
        table: ui.table = ui.table(
            columns=[
                {**column, 'label': say(column['label'])}
                for column in IMPORT_COLUMNS
                if column['name'] in column_names
                or (column['name'] == 'line' and self.found.has_lines)
            ],
            rows=sorted(
                map(self._generate_row, lines),
                key=lambda row: (not row['is_bad'], not row['note'], row['line']),
            ),
            row_key='line',
            pagination={'rowsPerPage': 0},
        )
        table.props('flat hide-bottom virtual-scroll').classes('events import')
        table.add_slot('body-cell-name', IMPORT_NAME_SLOT)
        table.add_slot('body-cell-note', IMPORT_NOTE_SLOT)
        TableColumns('import').attach(table)

    def _show_end(self):
        """
        Show how many profiles are added and what some of them lost.
        """
        run: ProfileImportRun = self.run
        self.dialog.props(remove='persistent')
        self.card.clear()
        with self.card:
            title: str = say('{count} profiles are added.', count=len(run.added))
            ui.label(title).classes('dialog-title').props('role=status')
            if run.problem:
                ui.label(say_finished(run.problem)).classes('bad')
            lines: list[AddedProfile] = [
                added
                for added in run.added
                if added.warnings
            ]
            if lines:
                self._add_table(
                    lines=lines,
                    column_names=('name', 'note'),
                )
            with ui.element('div').classes('dialog-buttons'):
                Buttons.primary(say('Close'), on_click=self.dialog.close)

    def _show_progress(self):
        """
        Show how many profiles are added now.
        """
        run: ProfileImportRun = self.run
        if run.is_done:
            self._show_end()
            return

        self.progress_label.set_text(
            say(
                'Added {number} of {total}…',
                number=len(run.added),
                total=run.total,
            ),
        )
        self.progress_bar.set_value(len(run.added) / run.total)

    def _stop(self):
        """
        Stop the import after the profiles that are added now.
        """
        self.run.is_stopped = True

    def _start(self, plan: ProfileList):
        """
        Start the import and show its progress.
        """
        self.run = ProfileImportRun(
            state=self.state,
            groups=self.importer.add(
                profiles=plan.profiles,
                template=self.template_field.chosen,
            ),
            total=len(plan.profiles),
        )
        self.dialog.props('persistent')
        self.takes_files = False
        self.card.clear()
        with self.card:
            self.progress_label = ui.label().classes('dialog-title')
            self.progress_bar = ui.linear_progress(show_value=False, size='4px')
            if any(listed.cookies for listed in plan.profiles):
                ui.label(say('Cookies take a few seconds for each profile.')).classes('hint')
            with ui.element('div').classes('dialog-buttons'):
                Buttons.default(say('Stop'), on_click=self._stop)
            ui.timer(REFRESH_INTERVAL_S, self._show_progress)
        self._show_progress()
        background_tasks.create(self.run.run())

    def _change_names(self, is_renamed: bool):
        """
        Add the profiles with a taken name under a number or leave them out.
        """
        self.renames_taken = is_renamed
        self._show_plan()

    def _add_own_ip_line(self, count: int):
        """
        Add how many profiles have no proxy, in yellow when the table can have more to say.
        """
        has_doubts: bool = bool(
            self.found.unknown_columns
            or self.found.left_out
            or self.found.without_proxy_count < len(self.found.profiles),
        )
        meaning: str = (
            say(NO_PROXY_FORBIDDEN_TEXT)
            if self.state.manager.store.settings.never_own_ip
            else say(NO_PROXY_TEXT)
        )
        ui.label(
            f'{say("No proxy")}: {count} · {meaning}',
        ).classes('warn' if has_doubts else 'hint')

    def _show_plan(self):
        """
        Show what the import adds and what it leaves out.
        """
        plan: ProfileList = self.importer.plan(
            profile_list=self.found,
            renames_taken=self.renames_taken,
        )
        has_taken_names: bool = self.renames_taken or any(
            left_out.has_taken_name
            for left_out in plan.left_out
        )
        self.card.clear()
        with self.card:
            title: str = say('{count} profiles will be added', count=len(plan.profiles))
            ui.label(title).classes('dialog-title')
            if plan.left_out:
                ui.label(
                    say('{count} profiles stay out', count=len(plan.left_out)),
                ).classes('bad')
            if plan.without_proxy_count:
                self._add_own_ip_line(plan.without_proxy_count)
            self._add_table(
                lines=[*plan.left_out, *plan.profiles],
                column_names=('name', 'proxy', 'cookies', 'note'),
            )
            if plan.unknown_columns:
                columns: str = Formatter.join(map(Formatter.column, plan.unknown_columns))
                ui.label(
                    say('Not taken from the file: {columns}', columns=columns),
                ).classes('hint')
            if has_taken_names:
                names_switch: ui.switch = ui.switch(
                    say('Add the ones with a taken name too, with a number'),
                    value=self.renames_taken,
                    on_change=lambda event: self._change_names(event.value),
                )
                names_switch.props('dense')
            with ui.element('div').classes('sheet'):
                self.template_field.render(is_hidden_without_any=True)
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Back'), on_click=self._go_back)
                import_button: ui.button = Buttons.primary(
                    say('Import'),
                    on_click=partial(self._start, plan),
                )
                import_button.set_enabled(bool(plan.profiles))

    def _go_back(self):
        """
        Return to the pasted text or to the choice of files.
        """
        if self.text:
            self._show_table_source()
        else:
            self._show_sources()

    async def _read(self, parse: Callable[[], ProfileList]):
        """
        Read the profiles of a file or of the pasted text.
        """
        try:
            self.found = await asyncio.to_thread(parse)

        except CellFileError as error:
            with self.card:
                Toast.error(say_finished(str(error)))
            return

        self.renames_taken = False
        self._show_plan()

    async def _take_text(self):
        """
        Read the pasted text.
        """
        await self._read(partial(self.importer.parser.parse_text, self.text))

    async def _open_sealed(self, event: MultiUploadEventArguments) -> bool:
        """
        Ask for the password of a file with logins, return False for other files.
        """
        async with aclosing(event.files[0].iterate(chunk_size=1024)) as chunks:
            start: bytes = await anext(chunks, b'')
        has_profiles: bool = (
            SealedReader.is_sealed(start)
            and not SealedReader.has_settings(start)
        )
        if len(event.files) > 1 or not has_profiles:
            return False

        with self.dialog.parent_slot:
            await self.profile_upload.take_file(
                UploadEventArguments(
                    sender=event.sender,
                    client=event.client,
                    file=event.files[0],
                ),
            )
        self.dialog.close()

        return True

    async def _take_files(self, event: MultiUploadEventArguments):
        """
        Read the given files, the app sees by their content what they are.
        """
        self.upload.reset()
        if self.takes_files and await self._open_sealed(event):
            return

        self.profile_upload.hide_reading()
        if not self.takes_files:
            return

        if sum(file.size() for file in event.files) > IMPORT_FILE_SIZE_LIMIT:
            Toast.error(say(IMPORT_FILE_SIZE_ERROR))
            return

        files: list[ImportFile] = [
            ImportFile(
                name=file.name,
                content=await file.read(),
            )
            for file in event.files
        ]
        await self._read(partial(self.reader.read, files))

    def _show_table_source(self):
        """
        Show the field for a pasted text and the button for a file.
        """
        self.takes_files = True
        self.card.clear()
        with self.card:
            ui.label(say('Import from text')).classes('dialog-title')
            ui.label(say(IMPORT_TEXT))
            text_input: ui.textarea = ui.textarea(
                placeholder=say(IMPORT_PLACEHOLDER),
            )
            text_input.bind_value(self, 'text').classes('import-text')
            text_input.props['aria-label'] = say('Profiles')
            ui.label(say(IMPORT_TITLES_TEXT)).classes('hint')
            ui.label(say(IMPORT_LINES_TEXT)).classes('hint')
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Back'), on_click=self._show_sources)
                next_button: ui.button = Buttons.primary(
                    say('step|Next'),
                    on_click=self._take_text,
                )
                next_button.bind_enabled_from(
                    self,
                    'text',
                    backward=lambda text: bool(text.strip()),
                )

    def _show_browser(self, kind: SourceKind):
        """
        Show what another antidetect browser needs.
        """
        self.takes_files = False
        self.panel = ProfileMovePanel(
            state=self.state,
            dialog=self.dialog,
            card=self.card,
            kind=kind,
            on_back=self._show_sources,
            on_files=partial(self._show_files, kind),
        )
        self.panel.show_access()

    @staticmethod
    def _refuse_folder(event: GenericEventArguments):
        """
        Say that a folder has nothing for the import or too much.
        """
        is_large: bool = event.args
        Toast.error(
            say(
                IMPORT_LARGE_FOLDER_TEXT
                if is_large
                else IMPORT_EMPTY_FOLDER_TEXT,
            ),
        )

    def _add_file_place(self):
        """
        Add the place for files and folders, the app sees by their content what they are.
        """
        upload_id: str = str(self.upload.id)
        with ui.element('div').classes('source-drop'):
            ui.label(say(IMPORT_DROP_TEXT))
            ui.label(say(IMPORT_DROP_HINT)).classes('hint')
            with ui.element('div').classes('source-files'):
                Buttons.default(say('Choose files…')).on(
                    'click',
                    js_handler=FILE_PICK_HANDLER.replace('UPLOAD_ID', upload_id),
                )
                Buttons.default(say('Choose a folder…')).on(
                    'click',
                    handler=self._refuse_folder,
                    js_handler=IMPORT_FOLDER_HANDLER.replace('UPLOAD_ID', upload_id),
                )
                Buttons.default(
                    say('Paste text…'),
                    on_click=self._show_table_source,
                )

    def _show_files(self, kind: SourceKind):
        """
        Show the files that can come in place of an antidetect browser.
        """
        self.takes_files = True
        title: str = SOURCE_INFO_BY_KIND[kind].title
        self.card.clear()
        with self.card:
            ui.label(say('From files')).classes('dialog-title')
            ui.label(say(FILES_INSTEAD_TEXT, title=title))
            self._add_file_place()
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Back'), on_click=self._show_sources)

    def _show_sources(self):
        """
        Show the browsers and the files that profiles come from.
        """
        self.takes_files = True
        self.card.clear()
        with self.card:
            ui.label(say('Import profiles')).classes('dialog-title')
            ui.label(say('From another browser')).classes('section-title')
            SourceTiles(self._show_browser).render()
            ui.label(say('From files')).classes('section-title')
            self._add_file_place()
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Cancel'), on_click=self.dialog.close)

    def _close(self):
        """
        Forget the token of another browser with the window.
        """
        if self.panel:
            self.panel.close()
        self.dialog.delete()

    def show(self):
        """
        Ask for the profiles.
        """
        self.text = ''
        self.template_field.chosen = None
        self.panel = None
        with ui.dialog() as self.dialog:
            self.card = ui.card().props('flat').classes('dialog import')
            self.upload = ui.upload(
                multiple=True,
                on_multi_upload=self._take_files,
                on_rejected=partial(Toast.error, say(IMPORT_FILE_SIZE_ERROR)),
                auto_upload=True,
            )
        self.upload.classes('hidden').props[':filter'] = IMPORT_FILTER_SCRIPT
        self.upload.on(
            'uploading',
            handler=self.profile_upload.show_reading,
            js_handler=IMPORT_READING_HANDLER,
        )
        self.upload.on('failed', self.profile_upload.hide_reading, args=[])
        # Chrome opens a dropped file in place of the app without it.
        self.dialog.on('dragover', js_handler='(event) => event.preventDefault()')
        self.dialog.on(
            'drop',
            handler=self._refuse_folder,
            js_handler=IMPORT_DROP_HANDLER.replace('UPLOAD_ID', str(self.upload.id)),
        )
        self._show_sources()
        self.dialog.on('hide', self._close)
        self.dialog.open()
