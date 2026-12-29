from datetime import timedelta
from pathlib import Path

import pytest
from nicegui import ui
from nicegui.testing import User, UserInteraction, user_simulation

from antidetect.gui.profiles import ProfilesPage
from antidetect.gui.state import GuiState
from antidetect.gui.trash import TrashDialog
from antidetect.gui.widgets import Toast
from antidetect.manager import ProfileManager
from antidetect.structures import Profile
from tests.conftest import wait_until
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
    page = ProfilesPage(state=state, open_proxies=lambda: None, connect_script=lambda profile_id: None, open_run=print)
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
