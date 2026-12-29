import asyncio
from collections.abc import Callable
from functools import partial

from nicegui import background_tasks, ui
from nicegui.events import UploadEventArguments

from antidetect.gui.constants import (
    FILE_PICK_HANDLER,
    IMPORT_COLUMNS,
    IMPORT_FILE_SIZE_ERROR,
    IMPORT_FILE_SIZE_LIMIT,
    IMPORT_FOLDER_ERROR,
    IMPORT_PLACEHOLDER,
    IMPORT_TABLE_HINT,
    IMPORT_TEXT,
    IMPORT_TITLES_TEXT,
    REFRESH_INTERVAL_S,
)
from antidetect.gui.import_run import ProfileImportRun
from antidetect.gui.language import say, say_finished
from antidetect.gui.profile_move import ProfileMovePanel, SourceTiles
from antidetect.gui.slots import IMPORT_NOTE_SLOT
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Buttons, FileDrop, Toast
from antidetect.moving.structures import SourceKind
from antidetect.profile_list import ProfileImporter
from antidetect.spreadsheet import CellFileError
from antidetect.structures import (
    AddedProfile,
    LeftOutProfile,
    ListedProfile,
    ProfileList,
)


class ProfileImportDialog:
    """
    Dialog that adds the profiles of a table or of AdsPower after a person has seen them.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state
        self.importer: ProfileImporter = ProfileImporter(state.manager)
        self.text: str = ''
        self.renames_taken: bool = False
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
                'name': line.name,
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
            ],
            rows=sorted(
                map(self._generate_row, lines),
                key=lambda row: (not row['is_bad'], not row['note'], row['line']),
            ),
            row_key='line',
            pagination={'rowsPerPage': 0},
        )
        table.props('flat hide-bottom virtual-scroll').classes('events import')
        table.add_slot('body-cell-note', IMPORT_NOTE_SLOT)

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
            lines: list[AddedProfile] = [added for added in run.added if added.warnings]
            if lines:
                self._add_table(
                    lines=lines,
                    column_names=('line', 'name', 'note'),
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
            groups=self.importer.add(plan.profiles),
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
            self._add_table(
                lines=[*plan.left_out, *plan.profiles],
                column_names=('line', 'name', 'proxy', 'cookies', 'note'),
            )
            if plan.unknown_columns:
                columns: str = ', '.join(plan.unknown_columns)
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
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Back'), on_click=self._show_table_source)
                import_button: ui.button = Buttons.primary(
                    say('Import'),
                    on_click=partial(self._start, plan),
                )
                import_button.set_enabled(bool(plan.profiles))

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

    async def _take_file(self, event: UploadEventArguments):
        """
        Read a chosen file.
        """
        content: bytes = await event.file.read()
        self.upload.reset()
        if not self.takes_files:
            return

        await self._read(partial(self.importer.parser.parse_file, content))

    def _show_table_source(self):
        """
        Show the field for a pasted text and the button for a file.
        """
        self.takes_files = True
        self.card.clear()
        with self.card:
            ui.label(say('Import from a table')).classes('dialog-title')
            ui.label(say(IMPORT_TEXT))
            text_input: ui.textarea = ui.textarea(placeholder=say(IMPORT_PLACEHOLDER))
            text_input.bind_value(self, 'text').classes('import-text')
            text_input.props['aria-label'] = say('Profiles')
            ui.label(say(IMPORT_TITLES_TEXT)).classes('hint')
            with ui.element('div').classes('dialog-buttons'):
                file_button: ui.button = Buttons.default(say('Choose a file…'))
                file_button.on(
                    'click',
                    js_handler=FILE_PICK_HANDLER.replace('UPLOAD_ID', str(self.upload.id)),
                )
                ui.element('div').classes('space')
                Buttons.quiet(say('Back'), on_click=self._show_sources)
                next_button: ui.button = Buttons.primary(
                    say('Next'),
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
        )
        self.panel.show_access()

    def _show_sources(self):
        """
        Show the browsers and the table that profiles come from.
        """
        self.takes_files = True
        self.card.clear()
        with self.card:
            ui.label(say('Import profiles')).classes('dialog-title')
            ui.label(say('Where are they now?')).classes('section-title')
            SourceTiles(self._show_browser).render()
            table_tile: ui.element = ui.element('button').props('type=button')
            table_tile.classes('source-tile')
            table_tile.on('click', self._show_table_source)
            with table_tile:
                ui.icon('sym_o_table').classes('source-mark')
                with ui.element('span').classes('source-words'):
                    ui.label(say('Table or text')).classes('source-title')
                    ui.label(say(IMPORT_TABLE_HINT)).classes('hint')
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
        self.panel = None
        with ui.dialog() as self.dialog:
            self.card = ui.card().props('flat').classes('dialog import')
            self.upload = ui.upload(
                max_file_size=IMPORT_FILE_SIZE_LIMIT,
                on_upload=self._take_file,
                on_rejected=partial(Toast.error, say(IMPORT_FILE_SIZE_ERROR)),
                auto_upload=True,
            )
        self.upload.classes('hidden')
        FileDrop.attach(
            dialog=self.dialog,
            upload=self.upload,
            on_folder=partial(Toast.error, say(IMPORT_FOLDER_ERROR)),
        )
        self._show_sources()
        self.dialog.on('hide', self._close)
        self.dialog.open()
