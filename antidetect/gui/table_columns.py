import json
from collections.abc import Callable
from functools import partial
from pathlib import Path

from nicegui import ui
from nicegui.events import GenericEventArguments
from pydantic import TypeAdapter, ValidationError

from antidetect.gui.constants import COLUMN_CHOICE_HANDLER, TABLE_COLUMNS_FILE
from antidetect.gui.language import say, say_template
from antidetect.gui.slots import HEADER_CELL_SLOT
from antidetect.gui.structures import TableLook
from antidetect.store import Store


class ColumnBook:
    """
    Columns of the tables as a person has set them, kept on this computer.
    """

    def __init__(self, data_path: Path):
        self.path: Path = data_path / TABLE_COLUMNS_FILE
        self.looks: TypeAdapter[dict[str, TableLook]] = TypeAdapter(
            dict[str, TableLook],
        )
        self.look_by_table: dict[str, TableLook] = {}
        self._read()

    def _read(self):
        """
        Read the columns, a broken file changes none.
        """
        try:
            self.look_by_table = self.looks.validate_json(
                self.path.read_bytes(),
            )

        except (OSError, ValidationError):
            self.look_by_table = {}

    def _save(self, name: str, look: TableLook):
        """
        Save the columns of a table, the usual ones take no place in the file.
        """
        self.look_by_table[name] = look
        if look == TableLook():
            del self.look_by_table[name]
        text: str = self.looks.dump_json(self.look_by_table).decode()
        Store.write_atomic(path=self.path, text=text)

    def get_look(self, name: str) -> TableLook:
        """
        Return the columns of a table.
        """
        return self.look_by_table.get(name, TableLook())

    def choose(self, name: str, column_name: str, is_shown: bool | None):
        """
        Show or hide a column, with None the width of the window decides.
        """
        look: TableLook = self.get_look(name)
        choice: dict[str, bool] = {
            other: is_other_shown
            for other, is_other_shown in look.is_shown_by_column.items()
            if other != column_name
        }
        if is_shown is not None:
            choice[column_name] = is_shown
        self._save(
            name=name,
            look=look.model_copy(update={'is_shown_by_column': choice}),
        )

    def show_usual(self, name: str):
        """
        Show the columns that a table has without a choice.
        """
        look: TableLook = self.get_look(name)
        self._save(
            name=name,
            look=look.model_copy(update={'is_shown_by_column': {}}),
        )

    def _take_widths(self, event: GenericEventArguments):
        """
        Keep the widths of a table that the page sends after a change.
        """
        name: str = event.args['table']
        self._save(
            name=name,
            look=self.get_look(name).model_copy(
                update={
                    'widths': event.args['widths'],
                    'space': event.args['space'],
                    'overflow': event.args['overflow'],
                },
            ),
        )

    def render(self):
        """
        Add the script of the tables to the page.
        """
        widths_by_table: dict[str, dict] = {
            name: look.model_dump(include={'widths', 'space', 'overflow'})
            for name, look in self.look_by_table.items()
            if look.widths
        }
        # Trap: '</script>' in the name of a value ends the script of the page.
        looks_text: str = json.dumps(widths_by_table).replace('<', '\\u003c')
        script: str = Path(__file__).with_name('tables.js').read_text(encoding='utf-8')
        script = say_template(script).replace('LOOK_BY_TABLE', looks_text, 1)
        ui.add_body_html(f'<script>{script}</script>')
        ui.on('table_columns', self._take_widths)


class TableColumns:
    """
    Edges between the columns of a table and the menu of its header.
    """

    def __init__(
        self,
        name: str,
        book: ColumnBook | None = None,
        on_choose: Callable[[], object] | None = None,
        rare_columns: frozenset[str] = frozenset(),
    ):
        self.name: str = name
        self.rare_columns: frozenset[str] = rare_columns
        self.book: ColumnBook | None = book
        self.on_choose: Callable[[], object] | None = on_choose
        self.same_columns: set[str] = set()
        self.item_by_column: dict[str, ui.menu_item] = {}
        self.mark_by_column: dict[str, ui.icon] = {}

    def _find_choice(self, column_name: str) -> bool | None:
        """
        Return whether a column is shown, None when the width of the window decides.
        """
        look: TableLook = self.book.get_look(self.name)
        is_rare: bool = column_name in self.rare_columns | self.same_columns
        usual: bool | None = False if is_rare else None

        return look.is_shown_by_column.get(column_name, usual)

    def arrange(self, columns: list[dict]) -> list[dict]:
        """
        Return the columns with a mark on those that the person shows or hides.
        """
        names: set[str] = {column['name'] for column in columns}
        for column_name, item in self.item_by_column.items():
            item.set_visibility(column_name in names)
        arranged: list[dict] = []
        for column in columns:
            is_shown: bool | None = self._find_choice(column['name'])
            if is_shown is None:
                arranged.append(column)
                continue

            # Trap: QTable forgets the order of '"sortBy": "notes"' without the column 'notes'.
            mark: str = 'shown' if is_shown else 'unseen'
            look: str = f'{column.get("classes", "")} {mark}'
            arranged.append(column | {'classes': look, 'headerClasses': look})

        return arranged

    def _show_marks(self):
        """
        Tick the columns that the table shows.
        """
        for column_name, mark in self.mark_by_column.items():
            is_shown: bool | None = self._find_choice(column_name)
            mark.set_visibility(is_shown is not False)
            mark.classes(add='shown' if is_shown else '', remove='' if is_shown else 'shown')

    def _choose(self, column_name: str, event: GenericEventArguments):
        """
        Hide a column or show it again, in a window without room for it too.
        """
        is_shown, has_room = event.args
        is_rare: bool = column_name in self.rare_columns | self.same_columns
        is_usual: bool = has_room and not is_rare
        is_wanted: bool | None = None if is_usual else True
        self.book.choose(
            name=self.name,
            column_name=column_name,
            is_shown=False if is_shown else is_wanted,
        )
        self._show_marks()
        self.on_choose()

    def hide_same(
        self,
        values_by_column: dict[str, set[object]],
        row_count: int,
    ):
        """
        Hide the columns that say the same in every row until the person shows them.
        """
        same_columns: set[str] = {
            column_name
            for column_name, values in values_by_column.items()
            if row_count > 1 and len(values) == 1
        }
        if same_columns == self.same_columns:
            return

        self.same_columns = same_columns
        self._show_marks()
        self.on_choose()

    def show_usual(self):
        """
        Show the usual columns again, the page itself forgets their widths.
        """
        if not self.book:
            return

        self.book.show_usual(self.name)
        self._show_marks()
        self.on_choose()

    def _add_choice(self, column: dict):
        """
        Add a column to the menu, its mark goes where the styles hide the column itself.
        """
        column_name: str = column['name']
        look: str = column.get('headerClasses', '')
        item: ui.menu_item = ui.menu_item(auto_close=False)
        item.props('clickable').on(
            'click',
            handler=partial(self._choose, column_name),
            js_handler=COLUMN_CHOICE_HANDLER,
        )
        with item:
            with ui.item_section().props('side'):
                mark: ui.icon = ui.icon('sym_o_check').classes(f'column-mark {look}')
                ui.element('span').classes(f'column-room {look}')
            ui.item_section(column['label'])
        self.item_by_column[column_name] = item
        self.mark_by_column[column_name] = mark

    def attach(self, table: ui.table, columns: list[dict] | None = None):
        """
        Let a person change the columns of a table, the given ones can hide too.
        """
        table.props['data-table'] = self.name
        table.add_slot('header-cell', say_template(HEADER_CELL_SLOT))
        menu: ui.context_menu = ui.context_menu().classes('column-menu')
        menu.props['target'] = f'#{table.html_id} thead'
        with menu:
            if columns:
                for column in columns[1:]:
                    if column['label']:
                        self._add_choice(column)
                ui.separator()
                self._show_marks()
            ui.menu_item(say('Fit widths to the text')).on(
                'click',
                js_handler=f"() => tableColumns.fitAll('{self.name}')",
            )
            ui.menu_item(say('Reset columns'), on_click=self.show_usual).on(
                'click',
                js_handler=f"() => tableColumns.reset('{self.name}')",
            )
