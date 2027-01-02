import re
from collections.abc import Callable
from math import ceil

from nicegui import ui
from nicegui.events import ValueChangeEventArguments

from antidetect.gui.constants import (
    NO_ROW_FILTERED_TEXT_BY_NOUN,
    NO_ROW_FOUND_TEXT_BY_NOUN,
    REFRESH_INTERVAL_S,
)
from antidetect.gui.language import say, say_columns, say_template
from antidetect.gui.slots import SELECTION_SLOT, TABLE_PAGE_SIZE, TABLE_PROPS
from antidetect.gui.state import GuiState
from antidetect.gui.structures import PagePlace
from antidetect.gui.table_columns import TableColumns
from antidetect.gui.widgets import Buttons, PageParts, Segments
from antidetect.store import Store


class TablePage:
    """
    Page with a table, words that filter it and a plate of actions on the picked rows.
    """

    def __init__(
        self,
        state: GuiState,
        row_key: str,
        noun: str,
        rare_columns: frozenset[str] = frozenset(),
    ):
        self.state: GuiState = state
        self.store: Store = state.manager.store
        self.row_key: str = row_key
        self.noun: str = noun
        self.search: str = ''
        self.shown_filter: str = 'all'
        self.seen_version: int = -1
        self.all_columns: list[dict] = []
        self.columns: TableColumns = TableColumns(
            name=noun,
            book=state.column_book,
            on_choose=self._show_columns,
            rare_columns=rare_columns,
        )
        self.usual_sort: str | None = None
        self.table: ui.table | None = None
        self.filters: Segments | None = None
        self.search_input: ui.input | None = None
        self.bulk_bar: ui.element | None = None
        self.count_label: ui.label | None = None
        self.all_button: ui.button | None = None
        self.no_match_label: ui.label | None = None

    def list_selected_ids(self) -> list[str]:
        """
        Return ids of the selected rows.
        """
        return [row[self.row_key] for row in self.table.selected]

    @staticmethod
    def find_word(word: str, text: str) -> re.Match[str] | None:
        """
        Find a word of the search at the start of a word: 'de' -> 'Shop DE', not 'the code'.
        """
        return re.search(
            rf'(?:(?<![^\W_])|(?=[\W_])){re.escape(word.casefold())}',
            text.casefold(),
        )

    def is_text_found(self, text: str) -> bool:
        """
        Check that a text has every word of the search.
        """
        return all(self.find_word(word, text) for word in self.search.split())

    def show_bulk_bar(self):
        """
        Show the plate of bulk actions while rows are selected.
        """
        selected_count: int = len(self.table.selected)
        self.count_label.set_text(say('{count} selected', count=selected_count))
        row_count: int = len(self.table.rows)
        self.all_button.set_text(say('Select all {count}', count=row_count))
        self.all_button.set_visibility(
            TABLE_PAGE_SIZE < row_count > selected_count,
        )
        self.bulk_bar.set_visibility(bool(selected_count))

    def select_all(self):
        """
        Select the shown rows of every page, the checkbox of the header selects one page.
        """
        self.table.selected = [
            {self.row_key: row[self.row_key]}
            for row in self.table.rows
        ]
        self.show_bulk_bar()

    def clear_selection(self):
        """
        Unselect every row.
        """
        self.table.selected = []
        self.show_bulk_bar()

    @staticmethod
    def show_page_buttons(table: ui.table):
        """
        Show the buttons of the pages under a long table only.
        """
        if len(table.rows) > TABLE_PAGE_SIZE:
            table.props(remove='hide-pagination')
        else:
            table.props('hide-pagination')

    def show_rows(self, rows: list[dict]):
        """
        Show the rows, drop the hidden ones from the selection and page only a long table.
        """
        shown_ids: set[str] = {row[self.row_key] for row in rows}
        # 'Delete' of the selected rows must not reach a row that the filter hides.
        self.table.selected = [
            {self.row_key: row[self.row_key]}
            for row in self.table.selected
            if row[self.row_key] in shown_ids
        ]
        # Chrome takes the focus of the keyboard away from a row that is drawn again.
        if rows != self.table.rows:
            self.table.rows = rows
        self.show_page_buttons(self.table)
        search: str = self.search.strip()
        text: str = NO_ROW_FOUND_TEXT_BY_NOUN[self.noun]
        if not search:
            text = NO_ROW_FILTERED_TEXT_BY_NOUN[self.noun]
        self.no_match_label.set_text(say(text, search=search))
        self.show_bulk_bar()

    def refresh(self):
        """
        Redraw the page.
        """
        raise NotImplementedError

    def _refresh_if_changed(self):
        """
        Redraw when the shared state changed since the last redraw.
        """
        if self.state.version == self.seen_version:
            return

        self.seen_version = self.state.version
        self.refresh()

    def _set_search(self, event: ValueChangeEventArguments):
        """
        Filter the table by the search text.
        """
        self.search = event.value or ''
        self.refresh()

    def _set_filter(self, value: str):
        """
        Filter the table by the pressed button.
        """
        self.shown_filter = value
        self.refresh()

    def clear_filters(self):
        """
        Show every row again.
        """
        self.shown_filter = 'all'
        self.filters.press('all')
        self.search_input.set_value('')
        self.refresh()

    @staticmethod
    def read_order(table: ui.table, usual_sort: str | None) -> PagePlace:
        """
        Return the page of a table and its order when it is not the usual one: '-last_started'.
        """
        sign: str = '-' if table.pagination.get('descending') else ''
        column_name: str | None = table.pagination['sortBy']
        sort_by: str = f'{sign}{column_name}' if column_name else ''

        return PagePlace(
            sort_by=sort_by if sort_by != usual_sort else '',
            table_page=str(table.pagination.get('page', 1)),
        )

    @staticmethod
    def open_order(table: ui.table, place: PagePlace):
        """
        Show the rows of a table in the order and at the page of a place.
        """
        changes: dict[str, object] = {}
        if 'sort_by' in place:
            changes['sortBy'] = place['sort_by'].removeprefix('-')
            changes['descending'] = place['sort_by'].startswith('-')
        if place.get('table_page', '').isdecimal():
            # Trap: QTable with 130 rows is empty at '{"page": 3, "rowsPerPage": 100}'.
            last_page: int = ceil(len(table.rows) / TABLE_PAGE_SIZE)
            changes['page'] = min(int(place['table_page']), last_page)
        # Trap: 'table.pagination = …' shows the buttons of the pages under a short table too.
        table.props['pagination'] = table.pagination | changes

    def read_place(self) -> PagePlace:
        """
        Return which rows the page shows and in which order.
        """
        return PagePlace(
            search=self.search,
            shown_filter=self.shown_filter,
            **self.read_order(
                table=self.table,
                usual_sort=self.usual_sort,
            ),
        )

    def open_place(self, place: PagePlace):
        """
        Show the rows of a place in its order.
        """
        shown_filter: str = place.get('shown_filter', '')
        if shown_filter in self.filters.titles:
            self.filters.press(shown_filter)
            self._set_filter(shown_filter)
        self.search_input.set_value(place.get('search', ''))
        self.open_order(table=self.table, place=place)

    def add_filters(self, titles: dict[str, str]):
        """
        Add the filter buttons with their counts.
        """
        self.filters = Segments(
            titles=titles,
            on_pick=self._set_filter,
            label=say('Filter'),
            is_plain=True,
        )
        self.filters.render('all')

    def add_search(self, label: str):
        """
        Add the search field, its label says what it looks through.
        """
        self.search_input = PageParts.add_search(
            label=label,
            on_change=self._set_search,
        )

    def add_bulk_bar(
        self,
        actions: list[tuple[str, Callable[[], object]]],
    ) -> ui.element:
        """
        Add the bar of bulk actions and return its place for more of them.
        """
        with ui.element('div').classes('bulk') as self.bulk_bar:
            self.count_label = ui.label().classes('bulk-count')
            self.all_button = Buttons.link(say('Select all'), on_click=self.select_all)
            for title, handler in actions:
                Buttons.quiet(title, on_click=handler)
            more_place: ui.element = ui.element('div')
            clear_button: ui.button = Buttons.icon(
                icon='close',
                label=say('Clear'),
                on_click=self.clear_selection,
            )
            clear_button.classes('bulk-clear')

        return more_place

    def _show_columns(self):
        """
        Show the columns that the person wants to see.
        """
        self.table.columns = self.columns.arrange(self.all_columns)

    def add_no_match(self):
        """
        Add what the table says when the search or the filters hide every row.
        """
        with self.table.add_slot('no-data'), ui.element('div').classes('empty'):
            self.no_match_label = ui.label()
            Buttons.default(
                say('Clear search and filters'),
                on_click=self.clear_filters,
            )

    def add_table(self, columns: list[dict], slot_by_column: dict[str, str]):
        """
        Add the table with the templates of its cells.
        """
        self.all_columns = say_columns(columns)
        usual_sort: str = self.usual_sort or ''
        self.table = ui.table(
            columns=self.columns.arrange(self.all_columns),
            rows=[],
            row_key=self.row_key,
            selection='multiple',
            pagination={
                'rowsPerPage': TABLE_PAGE_SIZE,
                'sortBy': usual_sort.removeprefix('-') or None,
                'descending': usual_sort.startswith('-'),
            },
            on_select=self.show_bulk_bar,
        )
        self.table.props(TABLE_PROPS).classes('ledger')
        self.table.add_slot('body-selection', say_template(SELECTION_SLOT))
        for column_name, template in slot_by_column.items():
            self.table.add_slot(f'body-cell-{column_name}', say_template(template))
        self.add_no_match()
        self.columns.attach(table=self.table, columns=self.all_columns)

    def start_refresh(self):
        """
        Redraw the page now, after every change and twice a minute for the times in it.
        """
        self.refresh()
        ui.timer(REFRESH_INTERVAL_S, self._refresh_if_changed)
        ui.timer(30.0, self.refresh)
