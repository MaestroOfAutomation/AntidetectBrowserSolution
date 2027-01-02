import asyncio
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

import pytest
from nicegui import context, ui
from nicegui.testing import User, UserInteraction, user_simulation

from antidetect.ai.structures import AiTask
from antidetect.gui.constants import ERASE_LIST_TEXT, ERASE_TASK_TEXT
from antidetect.gui.login_texts import ERASE_ALL_TEXT
from antidetect.gui.profiles import ProfilesPage
from antidetect.gui.state import GuiState
from antidetect.gui.tasks import TasksPage
from antidetect.gui.trash import TrashDialog
from antidetect.gui.widgets import Toast
from antidetect.manager import ProfileManager
from antidetect.structures import Passkey, Profile, SiteLogin
from tests.conftest import wait_until
from tests.test_gui_cookies import press_button
from tests.test_gui_result_export import save_run
from tests.test_trash import add_profile, set_deleted_at


@pytest.fixture
def state(tmp_path: Path) -> GuiState:
    """Окно над пустой папкой данных."""
    return GuiState(ProfileManager(tmp_path))


async def fill_trash(state: GuiState) -> list[str]:
    """Удаляет два профиля, старый — 29 дней и 12 часов назад."""
    trash_ids = []
    for name, age in (('Old', timedelta(days=29, hours=12)), ('New', timedelta())):
        trash_id = await state.manager.delete_profile(add_profile(state.manager, name=name).profile_id)
        size = state.manager.trash.get_profile(trash_id).size_bytes
        set_deleted_at(state.manager, trash_id=trash_id, age=age)
        assert size
        trash_ids.append(trash_id)

    return trash_ids


async def open_dialog(user: User, dialog: TrashDialog):
    """Открывает корзину и ждёт её строк."""
    await user.open('/')
    with user:
        dialog.show()
    await wait_until(lambda: dialog.hint.text, 'Корзина не показала список')


async def test_trash_shows_days_left(state: GuiState):
    """В корзине видно имя, когда удалён и сколько дней осталось: последний день — «1 day», а не «0 days»."""
    await fill_trash(state)
    dialog = TrashDialog(state)
    async with user_simulation(lambda: None) as user:
        await open_dialog(user, dialog)
        rows = [(row['name'], row['deleted'], row['left']) for row in dialog.table.rows]
        assert rows[0] == ('New', 'Just now', '30 days')
        assert (rows[1][0], rows[1][2]) == ('Old', '1 day')
        assert dialog.table.rows[0]['restore_title'] == 'Restore'


async def test_restore_reports_changes(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Возвращение говорит, какой профиль вернулся и что у него теперь другое, потерянный id молчит."""
    notices: list[str] = []
    monkeypatch.setattr(Toast, 'show', notices.append)
    monkeypatch.setattr(Toast, 'show_until_closed', notices.append)
    old_id, new_id = await fill_trash(state)
    state.manager.store.save_profile(Profile(name='Old'))
    dialog = TrashDialog(state)
    await dialog.restore([new_id])
    await dialog.restore([old_id, new_id])
    assert notices == [
        'New is back.',
        'Old 2 is back.\nAnother profile is called Old now, so this one is Old 2.',
    ]
    assert {profile.name for profile in state.manager.store.list_profiles()} == {'New', 'Old', 'Old 2'}


@pytest.mark.parametrize('is_all', [True, False])
async def test_delete_forever_asks_first(state: GuiState, is_all: bool):
    """Стирание навсегда спрашивает и говорит, что вернуть будет нельзя, очистка забирает все."""
    old_id, _ = await fill_trash(state)
    dialog = TrashDialog(state)
    async with user_simulation(lambda: None) as user:
        await open_dialog(user, dialog)
        with user:
            if is_all:
                dialog._confirm_empty()
            else:
                dialog._confirm_delete(trash_id=old_id, name='Old')
        await user.should_see('Delete 2 profiles forever?' if is_all else 'Delete Old forever?')
        await user.should_see('There is no undo.')
        assert len(state.manager.trash.list_profiles()) == 2
        user.find('Delete forever').click()
        left_count = 0 if is_all else 1
        await wait_until(lambda: len(state.manager.trash.list_profiles()) == left_count, 'Профиль не стёрт')
        await wait_until(lambda: len(dialog.table.rows) == left_count, 'Строка осталась')
        if is_all:
            await user.should_see('The trash is empty.')


async def test_restore_all(state: GuiState):
    """Одна кнопка возвращает все удалённые профили, для одного её нет."""
    trash_ids = await fill_trash(state)
    dialog = TrashDialog(state)
    async with user_simulation(lambda: None) as user:
        await open_dialog(user, dialog)
        user.find('Restore all').click()
        await wait_until(lambda: len(state.manager.store.profile_by_id) == 2, 'Профили не вернулись')
        await user.should_see('The trash is empty.')
        await state.manager.delete_profile(trash_ids[0])
        state.mark_changed()
        await wait_until(lambda: dialog.table.rows, 'Удалённый профиль не показан')
        assert (dialog.restore_button.visible, dialog.empty_button.visible) == (False, True)


async def test_empty_app_still_opens_trash(state: GuiState):
    """Удалён последний профиль: таблицы нет, а корзина в меню страницы остаётся."""
    await fill_trash(state)
    page = ProfilesPage(state=state, open_proxies=lambda: None, connect_script=print, open_run=print, open_logins=print)
    async with user_simulation(page.render) as user:
        await user.open('/')
        [menu_button] = [
            button
            for button in user.find(kind=ui.button).elements
            if button.props.get('aria-label') == 'More'
        ]
        [menu] = menu_button.default_slot.children
        menu.open()
        [section] = user.find(content='Trash').elements
        UserInteraction(user, {section.parent_slot.parent}, None).click()
        await user.should_see('Empty trash…')


@pytest.mark.parametrize('is_all', [True, False])
async def test_logins_lie_beside_profiles(state: GuiState, monkeypatch: pytest.MonkeyPatch, is_all: bool):
    """Логин и пасскей в той же корзине: новое сверху, возвращаются той же кнопкой, а стирание говорит и о копиях."""
    notices: list[str] = []
    monkeypatch.setattr(Toast, 'show', notices.append)
    await fill_trash(state)
    trash = state.manager.login_trash
    passkey = Passkey(passkey_id='key', rp_id='shop.example', user_id='dQ', private_key='a2V5')
    login = SiteLogin(site='shop.example', login='ann', passkeys=[passkey])
    trash.book.save_login(login)
    # Часы Windows идут шагами по 15,6 мс: без пауз всё удалено в один миг.
    await asyncio.sleep(0.05)
    trash.delete_passkey(login_id=login.login_id, passkey_id='key')
    await asyncio.sleep(0.05)
    trash.delete_login(login.login_id)
    dialog = TrashDialog(state)
    async with user_simulation(lambda: None) as user:
        await open_dialog(user, dialog)
        names = {row['name']: row['trash_id'] for row in dialog.table.rows}
        assert list(names)[:2] == ['ann at shop.example', 'Passkey for ann at shop.example']
        assert len(names) == 4
        with user:
            if is_all:
                dialog._confirm_empty()
            else:
                dialog._confirm_delete(trash_id=names['ann at shop.example'], name='ann at shop.example')
        await user.should_see('Empty the trash?' if is_all else 'Delete ann at shop.example forever?')
        await user.should_see('the copies of the logins')
        user.find('Delete forever').click()
        await wait_until(lambda: len(dialog.table.rows) == (0 if is_all else 3), 'Строка осталась')
        if not is_all:
            with user:
                await dialog.restore([names['Passkey for ann at shop.example']])
            assert notices == ['Passkey for ann at shop.example is back.']
            assert [len(login.passkeys) for login in trash.book.list_logins()] == [1]
    assert (len(state.manager.trash.list_profiles()), trash.list_deleted()) == (0 if is_all else 2, [])


async def test_closed_logins_leave_trash_of_profiles(state: GuiState):
    """Доступы не открыть: корзина профилей работает как прежде."""
    trash = state.manager.login_trash
    login = SiteLogin(site='shop.example', login='ann')
    trash.book.save_login(login)
    trash.delete_login(login.login_id)
    trash.book.vault.path.write_text('{"kind": "abs-logins"', encoding='utf-8')
    state = GuiState(ProfileManager(state.manager.store.data_path))
    await fill_trash(state)
    dialog = TrashDialog(state)
    async with user_simulation(lambda: None) as user:
        await open_dialog(user, dialog)
        assert len(dialog.table.rows) == 2


def save_task(state: GuiState) -> AiTask:
    """Задача, чьи прогоны делает `save_run`."""
    task = AiTask(task_id='0000000a', name='Accounts', prompt='Sign up with {email}')
    state.ai.save_task(task)

    return task


async def test_tasks_and_runs_lie_beside_profiles(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Задача и прогоны в той же корзине: строка говорит, что это, и возвращает то же самое."""
    notices: list[str] = []
    monkeypatch.setattr(Toast, 'show', notices.append)
    await fill_trash(state)
    # Часы Windows идут шагами по 15,6 мс: без паузы прогоны встают в корзину вместе с профилем.
    await asyncio.sleep(0.05)
    task = save_task(state)
    first = save_run(state, name='ann')
    second = save_run(state, name='bob')
    await state.ai.delete_runs([first])
    await asyncio.sleep(0.05)
    await state.ai.delete_task(task.task_id)
    dialog = TrashDialog(state)
    async with user_simulation(lambda: None) as user:
        await open_dialog(user, dialog)
        rows = {(row['kind'], row['name']): row['trash_id'] for row in dialog.table.rows}
        assert list(rows) == [
            ('AI task', 'Accounts'),
            ('Results', '1 run of Accounts'),
            ('Profile', 'New'),
            ('Profile', 'Old'),
        ]
        with user:
            await dialog.restore([rows['Results', '1 run of Accounts']])
            await dialog.restore([rows['AI task', 'Accounts']])
        assert notices == ['The runs are back.']
        assert sorted(state.ai.run_by_id) == sorted([first.run_id, second.run_id])


@pytest.mark.parametrize(('is_all', 'left_count'), [(True, 0), (False, 3)])
async def test_tasks_are_erased_for_good(state: GuiState, is_all: bool, left_count: int):
    """«Empty trash…» стирает профили вместе с задачами, одна строка — только свою задачу."""
    await fill_trash(state)
    save_task(state)
    run = save_run(state, name='ann')
    await state.ai.delete_runs([run])
    await state.ai.delete_task(run.task_id)
    dialog = TrashDialog(state)
    async with user_simulation(lambda: None) as user:
        await open_dialog(user, dialog)
        [task_row] = [row for row in dialog.table.rows if row['kind'] == 'AI task']
        with user:
            if is_all:
                dialog._confirm_empty()
            else:
                dialog._confirm_delete(trash_id=task_row['trash_id'], name=task_row['name'])
        await user.should_see(ERASE_ALL_TEXT if is_all else ERASE_TASK_TEXT)
        user.find('Delete forever').click()
        await wait_until(lambda: len(dialog.table.rows) == left_count, 'Строки остались')
    assert len(state.ai.trash.list_deleted()) == (0 if is_all else 1)
    assert len(state.manager.trash.list_profiles()) == (0 if is_all else 2)


async def test_undo_brings_deleted_task_back(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """После удаления задачи «Undo» в извещении сразу возвращает её с прогонами."""
    undos: list[tuple[str, Callable]] = []
    monkeypatch.setattr(Toast, 'show_undo', lambda text, on_undo: undos.append((text, on_undo)))
    task = save_task(state)
    run = save_run(state, name='ann')
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            await page._delete(task)
        assert state.ai.run_by_id == {}
        [(text, undo)] = undos
        assert text == 'Accounts is in the trash.'
        with user:
            await undo()
        assert list(state.ai.run_by_id) == [run.run_id]
        assert task.task_id in state.ai.task_by_id


def undo_list(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Callable]]:
    """Извещения с «Undo», которые показало окно. Из исчезнувшей строки NiceGUI не показывает ничего, здесь тоже ошибка."""
    undos: list[tuple[str, Callable]] = []

    def show(text: str, on_undo: Callable):
        assert context.slot.parent.client
        undos.append((text, on_undo))

    monkeypatch.setattr(Toast, 'show_undo', show)

    return undos


def press_icon(user: User, label: str):
    """Настоящее нажатие кнопки без слов."""
    buttons = {button for button in user.find(ui.button).elements if button.props.get('aria-label') == label}
    assert len(buttons) == 1
    UserInteraction(user=user, elements=buttons, target=None).click()


async def test_deleted_line_comes_back(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Крестик у строки нажат по ошибке: «Undo» возвращает её на то же место, хотя открыт уже другой список."""
    undos = undo_list(monkeypatch)
    state.ai.lists.save('emails', ['ann', 'bob', 'eve'])
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_tab('lists')
            page.lists.open_list('emails')
        press_icon(user, 'Delete bob')
        assert state.ai.lists.read('emails') == ['ann', 'eve']
        [(text, undo)] = undos
        with user:
            page.lists.open_list(None)
            undo()
    assert text == 'The line bob is deleted.'
    assert state.ai.lists.read('emails') == ['ann', 'bob', 'eve']


async def test_deleted_list_lies_in_trash(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Список уходит в общую корзину: «Undo» открывает его снова, строка корзины говорит, сколько в нём строк."""
    undos = undo_list(monkeypatch)
    state.ai.lists.save('emails', ['ann', 'bob'])
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_tab('lists')
            page.lists.open_list('emails')
        press_icon(user, 'Delete the list')
        await user.should_see('2 lines go with it. The trash keeps it all for 30 days.')
        press_button(user, 'Delete')
        await wait_until(lambda: undos, 'Список не удалён')
        assert (undos[0][0], page.lists.list_name) == ('emails is in the trash.', None)
        with user:
            await undos[0][1]()
        assert (page.lists.list_name, state.ai.lists.read('emails')) == ('emails', ['ann', 'bob'])
        with user:
            page.lists._delete('emails')
        dialog = TrashDialog(state)
        with user:
            dialog.show()
        await wait_until(lambda: dialog.table.rows, 'Корзина пуста')
        [row] = dialog.table.rows
        assert (row['kind'], row['name']) == ('List', 'emails · 2 lines')
        with user:
            dialog._confirm_delete(trash_id=row['trash_id'], name=row['name'])
        await user.should_see(ERASE_LIST_TEXT)
        user.find('Delete forever').click()
        await wait_until(lambda: not state.ai.list_trash.list_deleted(), 'Список остался в корзине')
