import json
import re
from pathlib import Path

import pytest
from nicegui import ui
from nicegui.testing import user_simulation

from antidetect.gui import slots
from antidetect.gui.constants import TABLE_COLUMNS_FILE
from antidetect.gui.profiles import ProfilesPage
from antidetect.gui.state import GuiState
from antidetect.gui.table_columns import ColumnBook, TableColumns
from antidetect.gui.widgets import Toast
from antidetect.manager import ProfileManager
from antidetect.structures import Profile
from tests.test_driver import run_node

GUI_PATH = Path(slots.__file__).parent
COLUMNS = [
    {'name': 'name', 'label': 'Name', 'field': 'name'},
    {'name': 'notes', 'label': 'Notes', 'field': 'notes', 'classes': 'col-notes', 'headerClasses': 'col-notes'},
    {'name': 'actions', 'label': '', 'field': 'name', 'classes': 'col-actions', 'headerClasses': 'col-actions'},
]
WIDTHS = {'widths': {'name': 320}, 'space': 900, 'overflow': 20}
# Страница, в которой скрипту таблиц не с чем работать: считает только арифметика.
EMPTY_PAGE = """
    const element = { addEventListener() {}, setAttribute() {}, appendChild: (child) => child, append() {}, dataset: {}, style: {} };
    const document = { ...element, documentElement: element, head: element, body: element, createElement: () => ({ ...element }), querySelectorAll: () => [] };
    class ResizeObserver { observe() {} }
    class MutationObserver { observe() {} }
"""


class FakeEvent:
    """Событие страницы с готовыми данными."""

    def __init__(self, args: dict | list):
        self.args = args


def count_widths(columns: list[tuple[str, int, bool]], look: dict, space: int) -> dict:
    """Ширины, которые считает скрипт окна."""
    script = (GUI_PATH / 'tables.js').read_text(encoding='utf-8').replace('LOOK_BY_TABLE', '{}', 1)
    shown = [{'key': key, 'width': width, 'isFree': is_free, 'least': 200 if key == 'name' else 120} for key, width, is_free in columns]

    return run_node(f"""
        {EMPTY_PAGE}
        {script}
        console.log(JSON.stringify(tableColumns.countWidths({json.dumps(shown)}, {json.dumps(look)}, {space})));
    """)


@pytest.mark.parametrize(
    ('columns', 'widths'),
    [
        # Всё помещается: ширины обычные.
        ([(300, 250, 180, 0), (180, 120, 0, 300), (160, 100, 0, 250)], [300, 180, 160]),
        # Ошибка прокси берёт лишнее у имён и у соседа поровну по запасу.
        ([(300, 250, 180, 0), (180, 230, 0, 300), (160, 110, 0, 250)], [275, 230, 135]),
        # Длинное имя уступает место причине, но не меньше своего предела.
        ([(300, 500, 180, 0), (180, 290, 0, 300), (160, 160, 0, 250)], [190, 290, 160]),
        ([(200, 500, 180, 0), (180, 290, 0, 300), (160, 160, 0, 250)], [180, 200, 160]),
        # Сосед со своим пределом отдаёт место раньше имени, сам у имени не берёт.
        ([(200, 500, 180, 0), (180, 290, 0, 300), (160, 400, 96, 250)], [180, 264, 96]),
        ([(300, 500, 180, 0), (180, 100, 0, 300), (160, 400, 96, 250)], [300, 100, 240]),
        # Длиннее предела столбец не растёт, лишнее соседа забирает имя.
        ([(300, 500, 180, 0), (180, 900, 0, 200), (160, 100, 0, 250)], [340, 200, 100]),
        # Узкое окно: имя уже своего предела, соседи отдают ему лишнее первым.
        ([(150, 500, 180, 0), (180, 120, 0, 300), (160, 200, 0, 250)], [180, 120, 190]),
    ],
)
def test_long_text_takes_spare_room(columns: list[tuple[int, int, int, int]], widths: list[int]):
    """Обрезанный текст берёт место там, где оно пустует: сколько есть, сколько надо, меньше нельзя, больше не растёт."""
    shown = [
        {'width': width, 'need': need, 'least': least, 'most': most, 'isFree': not index}
        for index, (width, need, least, most) in enumerate(columns)
    ]
    script = (GUI_PATH / 'tables.js').read_text(encoding='utf-8').replace('LOOK_BY_TABLE', '{}', 1)
    shared = run_node(f"""
        {EMPTY_PAGE}
        {script}
        console.log(JSON.stringify(tableColumns.shareRoom({json.dumps(shown)})));
    """)
    assert shared == widths


@pytest.mark.parametrize(('space', 'widths'), [(640, [300, 180, 160]), (600, [289, 163, 147]), (300, [250, 100, 100])])
def test_wide_table_gives_empty_room(space: int, widths: list[int]):
    """Таблица шире окна: сначала уходит пустое место столбцов, текст при этом не режется."""
    shown = [
        {'width': width, 'need': need, 'least': least, 'most': most, 'isFree': not index}
        for index, (width, need, least, most) in enumerate([(300, 250, 180, 0), (180, 100, 0, 300), (160, 100, 0, 250)])
    ]
    script = (GUI_PATH / 'tables.js').read_text(encoding='utf-8').replace('LOOK_BY_TABLE', '{}', 1)
    shared = run_node(f"""
        {EMPTY_PAGE}
        {script}
        console.log(JSON.stringify(tableColumns.shareRoom({json.dumps(shown)}, {space})));
    """)
    assert shared == widths


def test_reason_over_columns_asks_each():
    """Причина стоит над тремя столбцами: каждый просит треть её места, спрятанный столбец не в счёт."""
    script = (GUI_PATH / 'tables.js').read_text(encoding='utf-8').replace('LOOK_BY_TABLE', '{}', 1)
    needs = run_node(f"""
        {EMPTY_PAGE}
        {script}
        const makeCell = (colSpan, width, hidden) => {{
          const text = {{scrollWidth: width + hidden, clientWidth: width, getBoundingClientRect: () => ({{right: width}})}};
          const line = {{lastElementChild: text, children: [text], querySelectorAll: () => [text], getBoundingClientRect: () => ({{right: width}})}};
          return {{colSpan, offsetWidth: width, querySelectorAll: () => [line]}};
        }};
        const row = {{cells: [makeCell(1, 100, 0), makeCell(1, 0, 0), makeCell(3, 300, 59), makeCell(1, 60, 0)]}};
        console.log(JSON.stringify([0, 1, 2, 3, 4, 5].map((index) => tableColumns.readNeedAt(row, index))));
    """)
    assert needs == [101, 120, 120, 120, 61, 0]


def test_columns_survive_restart(tmp_path: Path):
    """Ширины и выбранные столбцы лежат в папке данных, «Reset columns» убирает таблицу из файла."""
    book = ColumnBook(tmp_path)
    book._take_widths(FakeEvent({'table': 'profile', **WIDTHS}))
    book.choose(name='profile', column_name='notes', is_shown=True)
    book.choose(name='proxy', column_name='tags', is_shown=False)
    look = ColumnBook(tmp_path).get_look('profile')
    assert look.model_dump() == {**WIDTHS, 'is_shown_by_column': {'notes': True}}
    book.show_usual('profile')
    book._take_widths(FakeEvent({'table': 'profile', 'widths': {}, 'space': 0, 'overflow': 0}))
    assert set(json.loads((tmp_path / TABLE_COLUMNS_FILE).read_text(encoding='utf-8'))) == {'proxy'}


@pytest.mark.parametrize('text', ['', '{', '[]', '{"profile": {"widths": {"name": "wide"}}}'])
def test_broken_file_changes_nothing(tmp_path: Path, text: str):
    """Испорченный файл не мешает окну открыться: столбцы обычные, следующий выбор снова сохраняется."""
    (tmp_path / TABLE_COLUMNS_FILE).write_text(text, encoding='utf-8')
    book = ColumnBook(tmp_path)
    assert book.look_by_table == {}
    book.choose(name='profile', column_name='notes', is_shown=False)
    assert ColumnBook(tmp_path).get_look('profile').is_shown_by_column == {'notes': False}


async def test_value_name_does_not_end_script(tmp_path: Path):
    """Имя значения приходит с чужой задачей: «</script>» в нём не закрывает скрипт страницы."""
    book = ColumnBook(tmp_path)
    book._take_widths(FakeEvent({'table': 'values', 'widths': {'value </script><b>': 200}, 'space': 900, 'overflow': 0}))
    async with user_simulation(book.render) as user:
        client = await user.open('/')
        assert client.body_html.count('</script>') == 1
        assert r'value \u003c/script>\u003cb>' in client.body_html


async def test_menu_hides_and_returns_column(tmp_path: Path):
    """Меню шапки: столбец прячется и остаётся в таблице ради порядка строк, «Reset columns» возвращает его."""
    book = ColumnBook(tmp_path)
    columns = TableColumns(name='profile', book=book, on_choose=lambda: None)

    def render():
        columns.attach(table=ui.table(columns=columns.arrange(COLUMNS), rows=[]), columns=COLUMNS)

    async with user_simulation(render) as user:
        await user.open('/')
        assert set(columns.item_by_column) == {'notes'}
        for args, mark, is_ticked in (
            ([True, True], 'col-notes unseen', False),
            ([False, True], 'col-notes', True),
            ([False, False], 'col-notes shown', True),
        ):
            columns._choose('notes', FakeEvent(args))
            shown = columns.arrange(COLUMNS)
            assert [column['name'] for column in shown] == ['name', 'notes', 'actions']
            assert (shown[1]['classes'], shown[1]['headerClasses']) == (mark, mark)
            assert columns.mark_by_column['notes'].visible is is_ticked
        columns.show_usual()
        assert columns.arrange(COLUMNS) == COLUMNS


async def test_same_column_hides_until_choice(tmp_path: Path):
    """Теги и заметка уже стоят под именем: их столбцы спрятаны сами, выбор человека сильнее и запоминается."""
    manager = ProfileManager(tmp_path)
    for index in range(3):
        manager.store.save_profile(Profile(profile_id=f'p{index}', name=f'Shop {index}', notes='' if index else 'Ask Anna'))

    def render():
        page = ProfilesPage(state=GuiState(manager), open_proxies=print, connect_script=print, open_run=print, open_logins=print)
        pages.append(page)
        page.render()

    def list_hidden() -> set[str]:
        return {column['name'] for column in pages[-1].table.columns if 'unseen' in column.get('classes', '')}

    pages: list[ProfilesPage] = []
    async with user_simulation(render) as user:
        await user.open('/')
        page = pages[-1]
        assert list_hidden() == {'tags', 'notes'}
        page.columns._choose('notes', FakeEvent([False, True]))
        assert list_hidden() == {'tags'}
        await user.open('/')
        assert list_hidden() == {'tags'}
        pages[-1].columns.show_usual()
        assert list_hidden() == {'tags', 'notes'}


async def test_note_is_saved_from_table(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Заметку правят в карточке над строкой: она сохранена, «Undo» возвращает прежнюю, удалённый профиль не мешает."""
    manager = ProfileManager(tmp_path)
    manager.store.save_profile(Profile(profile_id='p0', name='Shop', notes='Ask Anna'))
    undos = []
    monkeypatch.setattr(Toast, 'show_undo', lambda text, on_undo: undos.append((text, on_undo)))
    page = ProfilesPage(state=GuiState(manager), open_proxies=print, connect_script=print, open_run=print, open_logins=print)
    async with user_simulation(page.render) as user:
        await user.open('/')
        page._take_note(FakeEvent({'profile_id': 'p0', 'text': 'Ask Anna\nafter 14 March'}))
        assert page.table.rows[0]['notes'] == 'Ask Anna\nafter 14 March'
        [(text, undo)] = undos
        assert text == 'The note of Shop is saved.'
        undo()
        assert ProfileManager(tmp_path).store.get_profile('p0').notes == 'Ask Anna'
        await manager.delete_profile('p0')
        page._take_note(FakeEvent({'profile_id': 'p0', 'text': 'Late'}))
        undo()
        assert not manager.store.profile_by_id
        assert len(undos) == 1


@pytest.mark.parametrize(('row_count', 'same_columns'), [(0, set()), (1, set()), (2, {'tags'})])
def test_single_row_hides_nothing(tmp_path: Path, row_count: int, same_columns: set[str]):
    """У одного профиля сравнивать нечего: все столбцы на месте."""
    columns = TableColumns(name='profile', book=ColumnBook(tmp_path), on_choose=lambda: None)
    columns.hide_same(values_by_column={'tags': {()}, 'notes': {'', 'Ask Anna'}}, row_count=row_count)
    assert columns.same_columns == same_columns


@pytest.mark.parametrize(('chosen_at', 'overflow', 'space', 'widths', 'total'), [
    (1100, 0, 1100, [40, 300, 160, 400, 100], 1000),
    # Окно выросло: лишнее место берёт первый свободный столбец.
    (1100, 0, 1300, [40, 500, 160, 400, 100], 1200),
    # Окно сузилось: он же отдаёт, но не меньше своих 200.
    (1100, 0, 950, [40, 250, 160, 400, 100], 950),
    (1100, 0, 500, [40, 200, 160, 400, 100], 900),
    # Человек сам вытащил столбцы за край: в том же окне они там и остаются.
    (900, 100, 900, [40, 300, 160, 400, 100], 1000),
])
def test_window_changes_one_column(chosen_at: int, overflow: int, space: int, widths: list[int], total: int):
    """За размером окна идёт один столбец, остальные стоят, как их поставил человек."""
    look = {'widths': {'name': 300, 'tags': 160, 'location': 400}, 'space': chosen_at, 'overflow': overflow}
    columns = [('', 40, False), ('name', 480, True), ('tags', 140, False), ('location', 266, False), ('actions', 100, False)]
    assert count_widths(columns=columns, look=look, space=space) == {'widths': widths, 'total': total}


def test_usual_columns_scroll_in_narrow_window():
    """Никто ширин не выбирал: столбец без своей ширины не сжимается в кашу, таблица едет вбок."""
    columns = [('name', 30, True), ('location', 266, False), ('actions', 128, False)]
    assert count_widths(columns=columns, look={}, space=424) == {'widths': None, 'total': 594}


def test_every_table_has_edges():
    """Каждая таблица окна подключена к общим столбцам."""
    texts = {path.name: path.read_text(encoding='utf-8') for path in GUI_PATH.glob('*.py')}
    with_table = {name for name, text in texts.items() if re.search(r'= ui\.table\(', text)}
    with_edges = {name for name, text in texts.items() if re.search(r'\bTableColumns\(', text)}
    assert with_table == with_edges - {'table_columns.py'}


def test_hint_does_not_repeat_cell():
    """Подсказка с тем же текстом, что в ячейке, не нужна: обрезанное показывает общая карточка."""
    repeated = re.compile(r':title="([^"]+)"[^>]*>\s*\{\{\s*\1\s*\}\}')
    shown = [name for name, value in vars(slots).items() if isinstance(value, str) and repeated.search(value)]
    assert shown == []
