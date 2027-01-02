"""Окна «Share automation» и «Import automation»: что видно до отправки и до импорта и чем они кончаются."""

import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from nicegui import ui
from nicegui.testing import User, UserInteraction, user_simulation

from antidetect.ai.catalog import ModelCatalog
from antidetect.ai.shared_tasks import TaskSharing
from antidetect.ai.structures import AiTask, ModelInfo, SharedTask, ValueKind, ValueSource
from antidetect.gui.constants import (
    SHARE_CODE_LIMIT,
    SHARE_VALUES_WARNING,
    SHARED_TASK_SIZE_ERROR,
    SHARED_TASK_WARNING,
)
from antidetect.gui.state import GuiState
from antidetect.gui.tasks import TasksPage
from antidetect.manager import ProfileManager
from antidetect.structures import AiSource
from tests.test_gui_cookies import (
    find_button,
    find_one,
    give_file,
    make_patient,
    press_button,
)
from tests.test_gui_extension_page import pick_menu
from tests.test_gui_result_export import save_run

PROMPT = 'Sign up on shop.example with {email}'


def make_state(folder: Path) -> GuiState:
    """Приложение с подключённым ИИ."""
    state = GuiState(ProfileManager(folder))
    state.ai.save_source(AiSource(source_id='s1', name='AI', url='http://ai.example/v1', model='cheap'))

    return state


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> GuiState:
    """Отправитель: задача со списком почт, заметками и одним прогоном."""
    async def fetch(self: ModelCatalog, url: str, key: str) -> list[ModelInfo]:
        return []

    monkeypatch.setattr(ModelCatalog, 'fetch', fetch)
    state = make_state(tmp_path / 'ann')
    state.ai.save_task(AiTask(
        task_id='0000000a',
        name='Accounts',
        prompt=PROMPT,
        source_id='s1',
        model='cheap',
        notes='Close the cookie window first',
        source_by_name={'email': ValueSource(kind=ValueKind.LIST, list_name='emails')},
    ))
    state.ai.lists.save(list_name='emails', lines=['ann@mail.example:Kq7-pass'])
    save_run(state, name='ann')

    return state


@asynccontextmanager
async def open_tasks(state: GuiState, task_id: str = '') -> AsyncIterator[User]:
    """Страница «AI automation», задача открыта в форме."""
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        if task_id:
            with user:
                page.show_form(state.ai.task_by_id[task_id])
        yield make_patient(user)


def read_copied(user: User, state: GuiState) -> SharedTask:
    """Автоматизация, которую положит в буфер кнопка «Copy»."""
    return TaskSharing(state.ai).parse(find_button(user, 'Copy').props['data-copy'])


def find_field(user: User) -> ui.textarea:
    """Поле, куда вставляют чужую автоматизацию."""
    [area] = [area for area in user.find(ui.textarea).elements if area.props.get('aria-label') == 'Automation']

    return area


def press_import(user: User):
    """Пункт меню «⋮»: щелчок слушает он сам, а не его текст."""
    [text] = user.find('Import automation…').elements
    UserInteraction(user=user, elements={text.parent_slot.parent}, target=None).click()


async def test_person_sees_what_goes_out(state: GuiState):
    """В окне весь текст, который уйдёт, а код, файл и текст меняются вместе с переключателями."""
    async with open_tasks(state, task_id='0000000a') as user:
        pick_menu(user, 'Share…')
        await user.should_see('Close the cookie window first')
        await user.should_see('They choose: the profiles, a list for {email}.')
        await user.should_not_see('Kq7-pass')
        await user.should_not_see(SHARE_VALUES_WARNING)
        assert read_copied(user, state).task.notes == 'Close the cookie window first'
        user.find('With its experience').click()
        await user.should_not_see('Close the cookie window first')
        assert read_copied(user, state).task.notes == ''
        user.find('With its values and lists: emails').click()
        await user.should_see('ann@mail.example:Kq7-pass')
        await user.should_see(SHARE_VALUES_WARNING)
        user.find('Download').click()
        saved = await user.download.next()
        copied = read_copied(user, state)
    assert copied.lines_by_list == {'emails': ['ann@mail.example:Kq7-pass']}
    assert TaskSharing(state.ai).generate_file(copied) == saved.text


async def test_no_switch_without_values(state: GuiState):
    """Списков и вписанных значений нет: про них не спрашивают."""
    state.ai.save_task(AiTask(task_id='0000000b', prompt='Open shop.example', source_id='s1', model='cheap'))
    async with open_tasks(state, task_id='0000000b') as user:
        pick_menu(user, 'Share…')
        await user.should_see('Share automation')
        await user.should_not_see('With its values and lists')


async def test_typed_changes_go_out(state: GuiState):
    """Текст, который ещё набран в форме, уходит сразу, а не прежний."""
    async with open_tasks(state, task_id='0000000a') as user:
        [prompt] = [area for area in user.find(ui.textarea).elements if area.value == PROMPT]
        prompt.set_value('Sign in on shop.example with {email}')
        pick_menu(user, 'Share…')
        await user.should_see('Share automation')
        assert read_copied(user, state).task.prompt == 'Sign in on shop.example with {email}'


@pytest.mark.parametrize('is_long', [True, False])
async def test_long_code_asks_for_file(state: GuiState, is_long: bool):
    """Код длиннее сообщения Telegram: сказано отправить файл, у короткого этой строки нет."""
    if is_long:
        task = state.ai.task_by_id['0000000a']
        task.notes = secrets.token_hex(SHARE_CODE_LIMIT)
        state.ai.save_task(task)
    async with open_tasks(state, task_id='0000000a') as user:
        pick_menu(user, 'Share…')
        await user.should_see('Share automation')
        look_for = user.should_see if is_long else user.should_not_see
        await look_for('many messengers cut such a text')


async def test_new_task_has_nothing_to_share(state: GuiState):
    """У задачи, которой ещё нет, кнопки «Share…» нет."""
    async with open_tasks(state) as user:
        user.find('New task').click()
        await user.should_see('Start')
        await user.should_not_see('Share…')


async def test_pasted_automation_opens_its_form(state: GuiState, tmp_path: Path):
    """Вставленный код сначала показан словами, после «Import» открыта форма с задачей."""
    sharing = TaskSharing(state.ai)
    shared = sharing.share(task=state.ai.task_by_id['0000000a'], has_experience=True, has_values=False)
    other = make_state(tmp_path / 'bob')
    async with open_tasks(other) as user:
        press_import(user)
        find_field(user).set_value(sharing.generate_code(shared)[:90])
        await user.should_see('This code is cut off: copy all of it or ask for the file.')
        find_field(user).set_value(sharing.generate_code(shared))
        await user.should_see('Import this automation?')
        await user.should_see(SHARED_TASK_WARNING)
        await user.should_see('Close the cookie window first')
        assert not other.ai.list_tasks()
        press_button(user, title='Import')
        assert not find_one(user, ui.dialog).value
        await user.should_see('Share…')
        assert [area.value for area in user.find(ui.textarea).elements if area.value == PROMPT] == [PROMPT]
    [task] = other.ai.list_tasks()
    assert (task.prompt, task.notes) == (PROMPT, 'Close the cookie window first')


async def test_file_instead_of_code(state: GuiState, tmp_path: Path):
    """Файл читается так же, чужой и слишком большой файл отвечают словами в поле."""
    sharing = TaskSharing(state.ai)
    shared = sharing.share(task=state.ai.task_by_id['0000000a'], has_experience=True, has_values=False)
    async with open_tasks(make_state(tmp_path / 'bob')) as user:
        press_import(user)
        await give_file(user, content=b'name,email')
        await user.should_see('This is no automation: its text starts with “abs-automation:”.')
        user.find(ui.upload).trigger('rejected')
        await user.should_see(SHARED_TASK_SIZE_ERROR)
        await give_file(user, content=sharing.generate_file(shared).encode())
        await user.should_see('Import this automation?')
