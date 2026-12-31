"""Настройки → «Another computer»: файл для другого компьютера и вопрос перед его импортом."""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from nicegui import ui
from nicegui.testing import User, UserInteraction, user_simulation

from antidetect.ai.config_files import ConfigFiles
from antidetect.ai.structures import AiTask, StartPlan
from antidetect.gui.config_files import ConfigSection
from antidetect.gui.constants import (
    CONFIG_EXPORT_TEXT,
    CONFIG_FILE_SIZE_ERROR,
    CONFIG_PASSWORD_TEXT,
    CONFIG_PLANS_TITLE,
    CONFIG_SECRET_TEXT,
    EXTENSION_TRUST_TEXT,
)
from antidetect.gui.state import GuiState
from antidetect.manager import ProfileManager
from antidetect.store import Store
from antidetect.structures import AiSource, ProxyEntry
from tests.test_gui_cookies import find_one, give_file, make_patient, press_button
from tests.test_gui_moved_profiles import list_kept, see_error, type_password
from tests.transfer_files import PASSWORD, quicken_keys

PROXY_URL = 'socks5://ann:Kq7-secret@203.0.113.7:1080'


@pytest.fixture(autouse=True)
def quick_keys(monkeypatch: pytest.MonkeyPatch):
    """Ключ из пароля за миллисекунду."""
    quicken_keys(monkeypatch)


@pytest.fixture
def state(tmp_path: Path) -> GuiState:
    """Приложение, в которое переезжают: пустое."""
    return GuiState(ProfileManager(tmp_path / 'new'))


@pytest.fixture
def old(tmp_path: Path) -> GuiState:
    """Приложение, из которого переезжают: ключ, прокси и задача для своего профиля."""
    state = GuiState(ProfileManager(tmp_path / 'old'))
    state.ai.save_source(AiSource(source_id='s1', name='OpenRouter', url='https://ai.example/v1', key='sk-old', model='small'))
    state.manager.store.take_proxies([ProxyEntry(proxy_id='x1', url=PROXY_URL)])
    state.ai.save_task(AiTask(task_id='0000000a', prompt='Read the mail', profile_ids=['p1']))

    return state


@asynccontextmanager
async def open_section(state: GuiState) -> AsyncIterator[User]:
    """Раздел настроек, открытый в одной вкладке."""
    async with user_simulation(lambda: ConfigSection(state).render()) as user:
        await user.open('/')
        yield make_patient(user)


async def test_export_gives_file_with_everything(old: GuiState, tmp_path: Path):
    """Слабый пароль и опечатка остаются в своих полях, с хорошим паролем кнопка отдаёт файл, который читает импорт."""
    async with open_section(old) as user:
        await user.should_see(CONFIG_SECRET_TEXT)
        press_button(user, title='Export…')
        await user.should_see(CONFIG_EXPORT_TEXT)
        type_password(user, password='short')
        press_button(user, title='Export')
        await see_error(user, text='Take a password of 8 characters or more')
        type_password(user, password=PASSWORD)
        with user:
            max(user.find(ui.input).elements, key=lambda field: field.id).set_value('correct hors')
        press_button(user, title='Export')
        await see_error(user, text='The two passwords are not the same')
        type_password(user, password=PASSWORD)
        press_button(user, title='Export')
        saved = await user.download.next()
        await user.should_see('The file is ready')
    path = tmp_path / 'saved'
    path.write_bytes(saved.content)
    assert not list_kept(old)
    config = await ConfigFiles(old.ai).read(path=path, password=PASSWORD)
    assert [entry.url for entry in config.proxies] == [PROXY_URL]
    assert [task.prompt for task in config.tasks] == ['Read the mail']


async def test_import_asks_first(old: GuiState, state: GuiState):
    """До «Import» видно, что в файле, и ничего не меняется, после него названа задача без профилей и копия прежнего."""
    content = (await ConfigFiles(old.ai).export()).text.encode()
    async with open_section(state) as user:
        await give_file(user, content=content)
        await user.should_see('Import this file?')
        await user.should_see('OpenRouter')
        await user.should_see('Read the mail')
        await user.should_not_see('Kq7-secret')
        await user.should_not_see(EXTENSION_TRUST_TEXT)
        assert not state.ai.list_tasks()
        press_button(user, title='Import')
        await user.should_see('Imported')
        await user.should_see('Choose profiles of this computer in these tasks: Read the mail')
        await user.should_see('before-import-')
    assert [task.prompt for task in state.ai.list_tasks()] == ['Read the mail']


async def test_import_asks_for_password(old: GuiState, state: GuiState, tmp_path: Path):
    """Пустой и чужой пароль: причина у поля, пароль можно ввести снова. С верным видно, что в файле."""
    path = tmp_path / 'settings.absconfig'
    await ConfigFiles(old.ai).write(path=path, password=PASSWORD)
    async with open_section(state) as user:
        await give_file(user, content=path.read_bytes())
        await user.should_see(CONFIG_PASSWORD_TEXT)
        press_button(user, title='Continue')
        await see_error(user, text='Type the password of the file')
        type_password(user, password='correct hors')
        press_button(user, title='Continue')
        await see_error(user, text='The password does not fit this file')
        assert not state.ai.list_tasks()
        type_password(user, password=PASSWORD)
        press_button(user, title='Continue')
        await user.should_see('Import this file?')
        await user.should_see('Read the mail')
        [question] = [dialog for dialog in user.find(ui.dialog).elements if not dialog.value]
        UserInteraction(user=user, elements={question}, target=None).trigger('hide')
        assert not list_kept(state)
        press_button(user, title='Import')
        await user.should_see('Imported')
    assert [task.prompt for task in state.ai.list_tasks()] == ['Read the mail']


async def test_damaged_file_is_named(old: GuiState, state: GuiState, tmp_path: Path):
    """Файл скопирован не целиком: сказано скопировать или экспортировать его снова."""
    path = tmp_path / 'settings.absconfig'
    await ConfigFiles(old.ai).write(path=path, password=PASSWORD)
    async with open_section(state) as user:
        await give_file(user, content=path.read_bytes()[:-1])
        await user.should_see(CONFIG_PASSWORD_TEXT)
        type_password(user, password=PASSWORD)
        press_button(user, title='Continue')
        await see_error(user, text='The file is damaged or not whole: copy it again, or export it again')


async def test_cancel_changes_nothing(old: GuiState, state: GuiState):
    """«Cancel» оставляет всё как было, даже копии прежнего нет."""
    content = (await ConfigFiles(old.ai).export()).text.encode()
    async with open_section(state) as user:
        await give_file(user, content=content)
        await user.should_see('Import this file?')
        press_button(user, title='Cancel')
        assert not find_one(user, ui.dialog).value
    assert not state.ai.list_tasks()
    assert not list(state.manager.store.data_path.rglob('before-import-*'))


async def test_no_schedule_no_question(old: GuiState, state: GuiState):
    """Задач с расписанием в файле нет: про расписание не спрашивают."""
    async with open_section(state) as user:
        await give_file(user, content=(await ConfigFiles(old.ai).export()).text.encode())
        await user.should_see('Import this file?')
        await user.should_not_see(CONFIG_PLANS_TITLE)


@pytest.mark.parametrize('is_kept', [True, False])
async def test_schedule_switch(old: GuiState, state: GuiState, is_kept: bool):
    """По умолчанию задачи с расписанием на новом компьютере сами не стартуют."""
    task = old.ai.task_by_id['0000000a']
    task.plan = StartPlan(week_days=[0, 1])
    old.ai.save_form(task)
    async with open_section(state) as user:
        await give_file(user, content=(await ConfigFiles(old.ai).export()).text.encode())
        await user.should_see(CONFIG_PLANS_TITLE)
        assert not find_one(user, ui.switch).value
        if is_kept:
            user.find(ui.switch).click()
        press_button(user, title='Import')
        await user.should_see('Imported')
    [task] = state.ai.list_tasks()
    assert bool(task.plan.week_days) is is_kept


async def test_wrong_file_is_named(state: GuiState):
    """Чужой и слишком большой файл отвечают словами, окна с вопросом нет."""
    async with open_section(state) as user:
        await give_file(user, content=b'name,email')
        await user.should_see('This is not a file of Settings → Another computer → Export.')
        await give_file(user, content=json.dumps({'kind': 'abs-automation', 'version': '4.1.0'}).encode())
        await user.should_see('This is one automation: import it in AI automation.')
        user.find(ui.upload).trigger('rejected')
        await user.should_see(CONFIG_FILE_SIZE_ERROR)
        await user.should_not_see('Import this file?')


async def test_full_disk_is_named(old: GuiState, state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Копию прежнего записать не вышло: импорта нет, причина на экране."""
    def fail(self: Store, path: Path, text: str):
        raise OSError(28, 'No space left on device')

    content = (await ConfigFiles(old.ai).export()).text.encode()
    monkeypatch.setattr(Store, 'write_atomic', fail)
    async with open_section(state) as user:
        await give_file(user, content=content)
        await user.should_see('Import this file?')
        press_button(user, title='Import')
        await user.should_see('Not imported: The disk is full, free some space')
        assert not find_one(user, ui.dialog).value
    assert not state.ai.list_tasks()


async def test_broken_part_is_named_at_export(old: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Что не попало в файл, названо сразу, а не на новом компьютере."""
    (old.ai.lists.folder).mkdir(parents=True, exist_ok=True)
    (old.ai.lists.folder / 'mails.txt').write_bytes(b'\xff\xfe\xfd')
    problems = (await ConfigFiles(old.ai).export()).problems
    assert len(problems) == 1
    async with open_section(old) as user:
        press_button(user, title='Export…')
        await user.should_see(CONFIG_EXPORT_TEXT)
        type_password(user, password=PASSWORD)
        press_button(user, title='Export')
        await user.should_see(problems[0])
