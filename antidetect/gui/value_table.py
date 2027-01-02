from collections.abc import Callable
from functools import partial

from nicegui import ui
from nicegui.events import GenericEventArguments, UploadEventArguments

from antidetect.ai.cells import CellFileError, CellFiller, CellReader
from antidetect.ai.constants import NEW_PROFILE_LIMIT
from antidetect.ai.structures import AiTask, CellReport
from antidetect.ai.value_book import ValueBook
from antidetect.constants import NEW_PROFILE_ID
from antidetect.gui.constants import (
    CELLS_FILE_ERROR,
    CELLS_FILE_SIZE_LIMIT,
    CELLS_HINT,
    EMPTY_CELL_HANDLER,
    FILE_PICK_HANDLER,
    NO_RUN_CELLS_HINT,
    ONE_RUN_CELLS_HINT,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_columns, say_template
from antidetect.gui.slots import (
    VALUE_BODY_SLOT,
    VALUE_HEADER_SLOT,
    VALUE_PROFILE_COLUMN,
)
from antidetect.gui.table_columns import TableColumns
from antidetect.gui.widgets import Buttons, PropertySheet, Toast
from antidetect.store import Store


class ValueTable:
    """
    Table of the typed values with a line for each run and a column for each value.
    """

    def __init__(
        self,
        store: Store,
        list_names: Callable[[], list[str]],
        list_row_ids: Callable[[], list[str]],
        on_change: Callable[[], object],
    ):
        self.store: Store = store
        self.list_names: Callable[[], list[str]] = list_names
        self.list_row_ids: Callable[[], list[str]] = list_row_ids
        self.on_change: Callable[[], object] = on_change
        self.task: AiTask = AiTask()
        self.names: list[str] = []
        self.box: ui.element | None = None
        self.table: ui.table | None = None
        self.hint_label: ui.label | None = None
        self.empty_button: ui.button | None = None

    def _generate_title(self, row_id: str) -> str:
        """
        Generate the name of a line: that of its profile, or 'New 3' before the start creates it.
        """
        if self.task.uses_new_profiles:
            number: str = row_id.removeprefix(f'{NEW_PROFILE_ID}-')

            return say('New {number}', number=number)

        return self.store.get_profile(row_id).name

    def _generate_rows(self) -> list[dict]:
        """
        Generate the lines of the table, a single run has its fields above.
        """
        row_ids: list[str] = self.list_row_ids()
        if len(row_ids) < 2:
            return []

        return [
            {
                'row_id': row_id,
                'title': self._generate_title(row_id),
                'text_by_name': {
                    name: self.task.get_typed_text(row_id=row_id, name=name)
                    for name in self.names
                },
            }
            for row_id in row_ids
        ]

    def _generate_columns(self) -> list[dict]:
        """
        Generate a column for the profile and for each value.
        """
        return [
            *say_columns([VALUE_PROFILE_COLUMN]),
            *(
                {
                    'name': f'value_{index}',
                    'label': name,
                    'field': 'row_id',
                    'align': 'left',
                    'width_name': f'value {name}',
                    'is_secret': ValueBook.is_secret_name(name),
                }
                for index, name in enumerate(self.names)
            ),
        ]

    def _generate_hint(self) -> str:
        """
        Generate how the cells of a spreadsheet come here.
        """
        count: int = len(self.list_row_ids())
        if not count:
            return say(NO_RUN_CELLS_HINT)

        return say(ONE_RUN_CELLS_HINT) if count == 1 else say(CELLS_HINT)

    def _show_empty(self):
        """
        Show how many cells have no value yet.
        """
        count: int = sum(
            not text
            for row in self.table.rows
            for text in row['text_by_name'].values()
        )
        self.empty_button.set_text(say('{count} empty cells', count=count))
        self.empty_button.set_visibility(count > 0)

    def refresh(self):
        """
        Show the lines again when their values or profiles have changed.
        """
        names: list[str] = self.list_names()
        has_new_names: bool = names != self.names
        self.names = names
        rows: list[dict] = self._generate_rows()
        self.box.set_visibility(bool(names))
        self.table.set_visibility(bool(rows))
        self.hint_label.set_text(self._generate_hint())
        # Trap: rows that the server sends while the person types replace the last letters.
        if has_new_names or rows != self.table.rows:
            self.table.columns = self._generate_columns()
            self.table.rows = rows
        self._show_empty()

    def _take_text(self, event: GenericEventArguments):
        """
        Keep the text of a cell.
        """
        row_id: str = event.args['row_id']
        name: str = event.args['name']
        text: str = event.args['text'].strip()
        self.task.set_typed_text(row_id=row_id, name=name, text=text)
        for row in self.table.rows:
            if row['row_id'] == row_id:
                row['text_by_name'][name] = text
        self._show_empty()

    def _undo(self, task: AiTask, before: AiTask):
        """
        Bring back the values and the profiles that a task had before.
        """
        if self.task is not task:
            return

        task.text_by_name_by_profile = before.text_by_name_by_profile
        task.profile_ids = before.profile_ids
        task.new_profiles = before.new_profiles
        self.on_change()

    def _fill_down(self, event: GenericEventArguments):
        """
        Put the first value of a column into all its cells.
        """
        name: str = event.args
        row_ids: list[str] = self.list_row_ids()
        text: str = self.task.get_typed_text(row_id=row_ids[0], name=name)
        if not text:
            Toast.show(
                say('Type the first {name}, then it goes into all lines.', name=name),
            )
            return

        before: AiTask = self.task.model_copy(deep=True)
        for row_id in row_ids:
            self.task.set_typed_text(row_id=row_id, name=name, text=text)
        self.refresh()
        Toast.show_undo(
            text=say(
                'All {count} lines have the same {name}.',
                count=len(row_ids),
                name=name,
            ),
            on_undo=partial(self._undo, task=self.task, before=before),
        )

    def _reveal(self):
        """
        Show the passwords of the table or hide them again.
        """
        self.table.classes(toggle='shows-secrets')

    def _generate_report(self, report: CellReport) -> str:
        """
        Generate what became of the cells: '9 lines are filled. No profile for 3 more: …'.
        """
        parts: list[str] = [say('{count} lines are filled.', count=len(report.row_ids))]
        if report.left_line_count:
            advice: str = say('choose more profiles')
            if self.task.uses_new_profiles:
                advice = say('a start creates up to {count}', count=NEW_PROFILE_LIMIT)
            parts.append(
                say(
                    'No profile for {count} more: {advice}.',
                    count=report.left_line_count,
                    advice=advice,
                ),
            )
        if report.unknown_profiles:
            parts.append(
                say(
                    'No such profile: {names}.',
                    names=Formatter.names(report.unknown_profiles),
                ),
            )
        if report.left_columns:
            parts.append(
                say(
                    'Left out: {names}.',
                    names=Formatter.names(list(map(Formatter.column, report.left_columns))),
                ),
            )

        return Formatter.sentences(parts)

    def take_cells(
        self,
        lines: list[list[str]],
        name: str,
        row_index: int = 0,
        is_file: bool = False,
    ):
        """
        Put cells of a spreadsheet into the values of the runs.
        """
        if not lines:
            return

        before: AiTask = self.task.model_copy(deep=True)
        filler: CellFiller = CellFiller(
            store=self.store,
            task=self.task,
            names=self.list_names(),
            list_row_ids=self.list_row_ids,
        )
        report: CellReport = filler.fill(
            lines=lines,
            name=name,
            row_index=row_index,
            is_file=is_file,
        )
        self.on_change()
        # A cell that is copied alone ends with a line break too: 'Berlin\r\n'.
        if lines == [lines[0][:1]]:
            return

        # Trap: NiceGUI shows no notice from a field that is gone, 'on_change' draws it again.
        with self.box:
            Toast.show_undo(
                text=self._generate_report(report),
                on_undo=partial(self._undo, task=self.task, before=before),
            )

    def _paste(self, event: GenericEventArguments):
        """
        Put the pasted cells into the table from a cell on.
        """
        self.take_cells(
            lines=CellReader.parse_pasted(event.args['text']),
            name=event.args['name'],
            row_index=event.args['row_index'],
        )

    async def _take_file(self, event: UploadEventArguments):
        """
        Put the cells of a file into the table.
        """
        content: bytes = await event.file.read()
        event.sender.reset()
        try:
            lines: list[list[str]] = CellReader.parse_file(content)

        except CellFileError as error:
            Toast.error(str(error))
            return

        self.take_cells(lines=lines, name=self.list_names()[0], is_file=True)

    def render(self, task: AiTask):
        """
        Add the table to the current container.
        """
        self.task = task
        self.names = []
        with ui.element('div').classes('sheet') as self.box:
            self.table = ui.table(
                columns=[],
                rows=[],
                row_key='row_id',
                pagination={'rowsPerPage': 0},
            )
            self.table.props('flat hide-bottom').classes('ledger values')
            self.table.add_slot('header', say_template(VALUE_HEADER_SLOT))
            self.table.add_slot('body', say_template(VALUE_BODY_SLOT))
            self.table.on('text', self._take_text)
            self.table.on('cells', self._paste)
            self.table.on('fill', self._fill_down)
            self.table.on('reveal', self._reveal)
            PropertySheet.name_control(self.table, say('Values of each run'))
            TableColumns('values').attach(self.table)
            upload: ui.upload = ui.upload(
                max_file_size=CELLS_FILE_SIZE_LIMIT,
                on_upload=self._take_file,
                on_rejected=partial(Toast.error, say(CELLS_FILE_ERROR)),
                auto_upload=True,
            )
            upload.props('accept=".csv,.tsv,.txt,.xlsx"').classes('hidden')
            with ui.element('div').classes('sheet-line'):
                self.hint_label = ui.label().classes('hint')
                file_button: ui.button = Buttons.link(say('open a CSV…'))
                file_button.on(
                    'click',
                    js_handler=FILE_PICK_HANDLER.replace('UPLOAD_ID', str(upload.id)),
                )
                ui.element('div').classes('space')
                self.empty_button = Buttons.link('')
                self.empty_button.on(
                    'click',
                    js_handler=EMPTY_CELL_HANDLER.replace('TABLE_ID', str(self.table.id)),
                )
        self.refresh()
