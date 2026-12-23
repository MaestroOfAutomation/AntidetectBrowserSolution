from collections.abc import Callable
from pathlib import Path

import pytest
from nicegui import ui
from nicegui.testing import User, UserInteraction, user_simulation

from antidetect.ai.structures import AiTask, NewProfiles
from antidetect.gui.state import GuiState
from antidetect.gui.tasks import TasksPage
from antidetect.gui.value_table import ValueTable
from antidetect.gui.widgets import Toast
from antidetect.manager import ProfileManager
from antidetect.structures import Profile
from tests.conftest import wait_until


@pytest.fixture
def page(tmp_path: Path) -> TasksPage:
    """Страница задач приложения с тремя профилями."""
    state = GuiState(ProfileManager(tmp_path / 'data'))
    for index in (1, 2, 3):
        state.manager.store.save_profile(Profile(profile_id=f'p{index}', name=f'Shop {index}'))

    return TasksPage(state)


@pytest.fixture
def undo_by_text(monkeypatch: pytest.MonkeyPatch) -> dict[str, Callable[[], None]]:
    """Уведомления с кнопкой Undo."""
    undo_by_text = {}
    monkeypatch.setattr(Toast, 'show_undo', lambda text, on_undo: undo_by_text.update({text: on_undo}))

    return undo_by_text


def make_task(count: int, **changes) -> AiTask:
    """Задача для новых профилей с почтой, набранной одна на всех, как её хранит 3.1."""
    fields = {
        'prompt': 'Log in with {email} and {password}',
        'uses_new_profiles': True,
        'new_profiles': NewProfiles(count=count),
        'text_by_name_by_profile': {'new': {'email': 'ann@mail.example'}},
    }

    return AiTask(**(fields | changes))


def open_task(user: User, page: TasksPage, task: AiTask) -> ValueTable:
    """Открывает задачу в форме и отдаёт таблицу её значений."""
    with user:
        page.open_form(task)

    return page.form.values.table


def send(user: User, table: ValueTable, event: str, args: object):
    """Посылает событие ячейки, как его посылает браузер."""
    UserInteraction(user=user, elements={table.table}, target=None).trigger(event, args)


def read_rows(table: ValueTable) -> list[tuple[str, str, str]]:
    """Строки таблицы, какими их видит человек."""
    return [(row['title'], *row['text_by_name'].values()) for row in table.table.rows]


async def test_each_run_has_its_line(page: TasksPage):
    """Почта из 3.1 стоит в каждой строке, набранное в ячейке идёт только в свой прогон."""
    async with user_simulation(page.render) as user:
        await user.open('/')
        table = open_task(user, page, make_task(count=2))
        assert read_rows(table) == [('New 1', 'ann@mail.example', ''), ('New 2', 'ann@mail.example', '')]
        await user.should_see('2 empty cells')
        cell = {'row_id': 'new-2', 'name': 'email', 'text': 'bob@mail.example '}
        send(user, table, 'text', cell)
        send(user, table, 'text', {**cell, 'name': 'password', 'text': 'x9'})
        await user.should_see('1 empty cell')
        task = page.form.task
        assert [page.service._list_typed_values(task=task, row_id=row_id) for row_id in task.row_ids] == [
            {'email': 'ann@mail.example', 'password': ''},
            {'email': 'bob@mail.example', 'password': 'x9'},
        ]


async def test_line_of_run_that_was_not_typed_stays(page: TasksPage):
    """Пока человек печатает, строки с сервера не приходят: они стёрли бы последние буквы."""
    async with user_simulation(page.render) as user:
        await user.open('/')
        table = open_task(user, page, make_task(count=2))
        shown_rows = table.table.rows
        send(user, table, 'text', {'row_id': 'new-1', 'name': 'password', 'text': 'x9'})
        page.form.refresh()
        assert table.table.rows is shown_rows
        assert read_rows(table)[0] == ('New 1', 'ann@mail.example', 'x9')


async def test_pasted_cells_make_runs(page: TasksPage, undo_by_text: dict[str, Callable[[], None]]):
    """Три строки таблицы в поле одного прогона: профилей станет три, Undo возвращает один."""
    async with user_simulation(page.render) as user:
        await user.open('/')
        table = open_task(user, page, make_task(count=1))
        assert not table.table.visible
        user.find(kind=ui.input, content='ann@mail.example').trigger('paste', 'a@m.example\tx1\nb@m.example\tx2\nc@m.example\t')
        assert 3 in [count_input.value for count_input in user.find(kind=ui.number).elements]
        assert read_rows(table) == [('New 1', 'a@m.example', 'x1'), ('New 2', 'b@m.example', 'x2'), ('New 3', 'c@m.example', '')]
        send(user, table, 'cells', {'row_index': 2, 'name': 'password', 'text': 'x3\nx4\n'})
        assert read_rows(table)[2:] == [('New 3', 'c@m.example', 'x3'), ('New 4', 'ann@mail.example', 'x4')]
        with user:
            undo_by_text['2 lines are filled.']()
            undo_by_text['3 lines are filled.']()
        assert page.form.task.new_profiles.count == 1
        await user.should_see(kind=ui.input, content='ann@mail.example')


async def test_lines_alone_ask_first(page: TasksPage, monkeypatch: pytest.MonkeyPatch):
    """Абзац текста в поле — не строки таблицы: прогоны из них делает только кнопка."""
    offers: dict[str, Callable[[], None]] = {}
    monkeypatch.setattr(Toast, 'show_button', lambda text, button_title, on_click: offers.update({button_title: on_click}))
    async with user_simulation(page.render) as user:
        await user.open('/')
        table = open_task(user, page, make_task(count=1))
        user.find(kind=ui.input, content='ann@mail.example').trigger('paste', 'a@m.example\nb@m.example\n')
        assert not table.table.rows
        with user:
            offers['A run for each line']()
        assert read_rows(table) == [('New 1', 'a@m.example', ''), ('New 2', 'b@m.example', '')]


async def test_first_value_goes_down(page: TasksPage, undo_by_text: dict[str, Callable[[], None]]):
    """Одно значение на все строки — кнопкой столбца, затёртые значения возвращает Undo."""
    async with user_simulation(page.render) as user:
        await user.open('/')
        texts = {'p1': {'email': 'a@m.example'}, 'p2': {'email': 'b@m.example'}}
        table = open_task(user, page, make_task(
            count=1,
            uses_new_profiles=False,
            profile_ids=['p1', 'p2', 'p3'],
            text_by_name_by_profile=texts,
        ))
        send(user, table, 'fill', 'email')
        assert [email for _, email, _ in read_rows(table)] == ['a@m.example'] * 3
        with user:
            undo_by_text['All 3 lines have the same email.']()
        assert [email for _, email, _ in read_rows(table)] == ['a@m.example', 'b@m.example', '']


@pytest.mark.parametrize(('changes', 'report'), [
    ({'uses_new_profiles': False, 'profile_ids': ['p1', 'p2']}, '2 lines are filled. No profile for 499 more: choose more profiles.'),
    ({}, '500 lines are filled. No profile for 1 more: a start creates up to 500.'),
])
async def test_lines_without_profile_are_named(
    page: TasksPage,
    undo_by_text: dict[str, Callable[[], None]],
    changes: dict,
    report: str,
):
    """Строк больше, чем прогонов: сказано, сколько не вошло и что с этим сделать."""
    async with user_simulation(page.render) as user:
        await user.open('/')
        table = open_task(user, page, make_task(count=2, **changes))
        send(user, table, 'cells', {'row_index': 0, 'name': 'email', 'text': 'a@m.example\n' * 501})
        assert list(undo_by_text) == [report]


async def test_file_chooses_profiles(page: TasksPage, undo_by_text: dict[str, Callable[[], None]]):
    """Файл со столбцом «profile» сам выбирает профили и заполняет строки, остальное названо."""
    async with user_simulation(page.render) as user:
        await user.open('/')
        table = open_task(user, page, make_task(count=1, uses_new_profiles=False))
        await user.should_see('A file with a column «profile» chooses the profiles')
        [upload] = user.find(ui.upload).elements
        content = b'Profile,E-mail,Phone,Password\nShop 3,c@m.example,1,x3\nShop 1,a@m.example,2,x1\nShop 9,d@m.example,3,x9\n'
        with user:
            await upload.handle_uploads([ui.upload.SmallFileUpload('people.csv', 'text/csv', content)])
        await wait_until(lambda: undo_by_text, 'файл не прочитан')
        assert read_rows(table) == [('Shop 1', 'a@m.example', 'x1'), ('Shop 3', 'c@m.example', 'x3')]
        assert list(undo_by_text) == ['2 lines are filled. No such profile: Shop 9. Left out: Phone.']


def test_single_new_profile_is_known_to_3_1():
    """Значение одного нового профиля лежит там, где его ищет 3.1, и не спорит со строкой таблицы."""
    task = make_task(count=3)
    task.set_typed_text(row_id='new-1', name='email', text='bob@mail.example')
    task.new_profiles.count = 1
    task.set_typed_text(row_id='new-1', name='email', text='eve@mail.example')
    assert task.get_typed_text(row_id='new-1', name='email') == 'eve@mail.example'
    assert task.text_by_name_by_profile['new'] == {'email': 'eve@mail.example'}
