"""Настройки → «Another computer»: что взять, один файл под одним паролем и окно, которое показывает, что внутри."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from nicegui import ui
from nicegui.testing import User, user_simulation

from antidetect.ai.computer_move import ComputerImport
from antidetect.ai.config_files import ConfigFiles
from antidetect.ai.structures import AiTask, StartPlan
from antidetect.gui.config_files import ConfigSection
from antidetect.gui.constants import (
    CONFIG_FILE_SIZE_ERROR,
    CONFIG_PASSWORD_TEXT,
    CONFIG_PLANS_TITLE,
    EXTENSION_TRUST_TEXT,
    MOVE_EXPORT_TEXT,
    OTHER_SYSTEM_TEXT,
    TWO_COMPUTERS_TEXT,
)
from antidetect.gui.state import GuiState
from antidetect.manager import ProfileManager
from antidetect.profile_export import ProfileExport
from antidetect.profile_parts import TransferProgress
from antidetect.store import Store
from antidetect.structures import AiSource, Profile, ProxyEntry, SiteLogin
from tests.cookie_browser import fake_launches
from tests.test_computer_move import add_run
from tests.test_gui_cookies import find_one, give_file, make_patient, press_button
from tests.test_gui_moved_profiles import close_window, list_kept, see_error, type_password
from tests.transfer_files import PASSWORD, quicken_keys, write_config

PROXY_URL = 'socks5://ann:Kq7-secret@203.0.113.7:1080'
EXPORT_BUTTON = 'Export…'


@pytest.fixture(autouse=True)
def quick_browser(monkeypatch: pytest.MonkeyPatch):
    """Подставной браузер и ключ из пароля за миллисекунду."""
    quicken_keys(monkeypatch)
    fake_launches(monkeypatch)


@pytest.fixture
def state(tmp_path: Path) -> GuiState:
    """Приложение, в которое переезжают: пустое."""
    return GuiState(ProfileManager(tmp_path / 'new'))


@pytest.fixture
def old(tmp_path: Path) -> GuiState:
    """Приложение, из которого переезжают: профиль со входом, ключ, прокси и задача с результатом."""
    state = GuiState(ProfileManager(tmp_path / 'old'))
    state.ai.save_source(AiSource(source_id='s1', name='OpenRouter', url='https://ai.example/v1', key='sk-old', model='small'))
    state.manager.store.take_proxies([ProxyEntry(proxy_id='x1', url=PROXY_URL)])
    state.manager.store.save_profile(Profile(profile_id='0000aaaa', name='Shop'))
    state.manager.logins.save_login(SiteLogin(site='shop.example', login='ann'))
    state.ai.save_task(AiTask(task_id='0000000a', prompt='Read the mail', profile_ids=['0000aaaa']))
    add_run(state)

    return state


@asynccontextmanager
async def open_section(state: GuiState) -> AsyncIterator[User]:
    """Раздел настроек, открытый в одной вкладке."""
    async with user_simulation(lambda: ConfigSection(state).render()) as user:
        await user.open('/')
        yield make_patient(user)


async def give_files(user: User, *contents: bytes):
    """Файлы, выбранные вместе."""
    await find_one(user, ui.upload).handle_uploads([
        ui.upload.SmallFileUpload(f'file-{number}', 'application/octet-stream', content)
        for number, content in enumerate(contents, 1)
    ])


async def make_old_file(state: GuiState) -> bytes:
    """Файл настроек 6.1 без пароля: в нём задачи, прокси и ключи."""
    return (await ConfigFiles(state.ai).export()).text.encode()


async def make_profiles_file(state: GuiState, password: str = PASSWORD) -> bytes:
    """Файл «Export with logins…» с профилем Shop."""
    path = state.manager.store.data_path / 'made.absprofiles'
    await ProfileExport(state.manager).export(['0000aaaa'], path=path, password=password, progress=TransferProgress())
    content = path.read_bytes()
    path.unlink()

    return content


async def make_file(state: GuiState) -> bytes:
    """Файл, который отдало окно «Move to another computer»."""
    async with open_section(state) as user:
        press_button(user, title=EXPORT_BUTTON)
        await user.should_see(MOVE_EXPORT_TEXT)
        type_password(user, password=PASSWORD)
        press_button(user, title='Export')
        await user.should_see('The file is ready')
        while not user.download.http_responses:
            await asyncio.sleep(0.02)

        return user.download.http_responses[0].content


def switch_box(user: User, title: str):
    """Нажимает галочку с этим именем."""
    [box] = [box for box in user.find(ui.checkbox).elements if box.text == title]
    with user:
        box.set_value(not box.value)


async def test_export_gives_file_with_everything(old: GuiState, state: GuiState, tmp_path: Path):
    """Видно, сколько чего уедет. Слабый пароль и опечатка остаются в своих полях, с хорошим кнопка отдаёт один файл со всем."""
    async with open_section(old) as user:
        press_button(user, title=EXPORT_BUTTON)
        for words in ('1 profile, 1 login', '1 proxy', '1 task', '1 run, Under 1 MB'):
            await user.should_see(words)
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
        await user.should_see('The file is ready')
        await user.should_see(TWO_COMPUTERS_TEXT)
        while not user.download.http_responses:
            await asyncio.sleep(0.02)
        [saved] = user.download.http_responses
        close_window(user, title='Close')
        await user.should_not_see('The file is ready')
    assert not list_kept(old)
    path = tmp_path / 'saved'
    path.write_bytes(saved.content)
    opened = await ComputerImport(state.ai).open_file(path, PASSWORD)
    assert [title.name for title in opened.contents.titles] == ['Shop']
    assert opened.contents.run_count == 1
    assert [entry.url for entry in opened.config.proxies] == [PROXY_URL]
    assert [task.prompt for task in opened.config.tasks] == ['Read the mail']


async def test_left_out_part_stays(old: GuiState, state: GuiState, tmp_path: Path):
    """Сняли «AI tasks»: вместе с ними не едут и результаты, галочка у них погашена."""
    async with open_section(old) as user:
        press_button(user, title=EXPORT_BUTTON)
        await user.should_see('1 run')
        switch_box(user, 'AI tasks')
        [results_box] = [box for box in user.find(ui.checkbox).elements if box.text == 'Results']
        assert (results_box.value, results_box.enabled) == (False, False)
        type_password(user, password=PASSWORD)
        press_button(user, title='Export')
        await user.should_see('The file is ready')
        while not user.download.http_responses:
            await asyncio.sleep(0.02)
        (tmp_path / 'saved').write_bytes(user.download.http_responses[0].content)
    opened = await ComputerImport(state.ai).open_file(tmp_path / 'saved', PASSWORD)
    assert (opened.config.tasks, opened.contents.run_count) == ([], 0)
    assert opened.contents.titles
    assert opened.config.proxies


async def test_open_profile_stays_or_closes(old: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Открытый профиль назван сразу, «Close them» закрывает его, и он едет со всеми."""
    open_ids = {'0000aaaa'}
    monkeypatch.setattr(old.manager, 'is_open', lambda profile_id: profile_id in open_ids)

    async def stop(profile_id: str, is_restarting: bool = False):
        open_ids.discard(profile_id)

    monkeypatch.setattr(old.manager, 'stop', stop)
    async with open_section(old) as user:
        press_button(user, title=EXPORT_BUTTON)
        await user.should_see('Open now, so they stay out: Shop.')
        await user.should_see('0 profiles')
        press_button(user, title='Close them')
        await user.should_see('1 profile, 1 login', retries=40)
        await user.should_not_see('Open now, so they stay out')


async def test_whole_way_in_few_presses(old: GuiState, state: GuiState):
    """На новом компьютере: пароль, что внутри, «Import», и всё здесь. До «Import» ничего не меняется."""
    content = await make_file(old)
    async with open_section(state) as user:
        await give_files(user, content)
        await user.should_see(CONFIG_PASSWORD_TEXT)
        type_password(user, password=PASSWORD)
        press_button(user, title='Continue')
        for words in ('1 profile, 1 login', 'Shop', '1 proxy', '1 task', 'Read the mail', '1 run', 'OpenRouter'):
            await user.should_see(words)
        await user.should_not_see('Kq7-secret')
        assert not state.manager.store.list_profiles()
        press_button(user, title='Import')
        await user.should_see('New here: 1 profile, 1 login, 1 proxy, 1 task, 1 run.')
        await user.should_see(TWO_COMPUTERS_TEXT)
        await user.should_see('before-import-')
        await user.should_not_see(OTHER_SYSTEM_TEXT)
        close_window(user, title='Close')
    assert not list_kept(state)
    [task] = state.ai.list_tasks()
    assert task.profile_ids == [profile.profile_id for profile in state.manager.store.list_profiles()]
    assert len(state.ai.list_runs(task.task_id)) == 1


async def test_taken_names_are_said_once(old: GuiState):
    """Файл вернулся на тот же компьютер: сколько имён занято, сказано до импорта, а новые имена после."""
    content = await make_file(old)
    async with open_section(old) as user:
        await give_files(user, content)
        await user.should_see(CONFIG_PASSWORD_TEXT)
        type_password(user, password=PASSWORD)
        press_button(user, title='Continue')
        await user.should_see('1 name is taken here and gets a number.')
        await user.should_see('1 of them is here already.')
        press_button(user, title='Import')
        await user.should_see('Taken names have a number now: Shop 2.')
        await user.should_see('New here: 1 profile.')


async def test_two_files_add_up(old: GuiState, state: GuiState, tmp_path: Path):
    """Прежние два файла выбраны вместе, пароли у них разные: окно просит второй и показывает всё сразу."""
    config = write_config(tmp_path / 'config', (await make_old_file(old)).decode()).read_bytes()
    profiles = await make_profiles_file(old, password='another horse')
    async with open_section(state) as user:
        await give_files(user, config, profiles)
        await user.should_see('file-1, file-2')
        type_password(user, password=PASSWORD)
        press_button(user, title='Continue')
        await see_error(user, text='This password does not open file-2. Type the other one.')
        type_password(user, password='another horse')
        press_button(user, title='Continue')
        await user.should_see('1 profile')
        await user.should_see('Read the mail')
        press_button(user, title='Import')
        await user.should_see('New here: 1 profile, 1 proxy, 1 task.')
        await user.should_not_see('Choose profiles of this computer')
    assert not state.ai.run_by_id


async def test_missing_browser_downloads_first(old: GuiState, state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """На новом компьютере ещё нет браузера профиля: окно говорит это заранее и качает его само."""
    content = await make_file(old)
    missing = [True]

    async def ensure_browser(_: object):
        missing.clear()

    monkeypatch.setattr(state, 'is_download_needed', lambda _: bool(missing))
    monkeypatch.setattr(state, 'ensure_browser', ensure_browser)
    async with open_section(state) as user:
        await give_files(user, content)
        await user.should_see(CONFIG_PASSWORD_TEXT)
        type_password(user, password=PASSWORD)
        press_button(user, title='Continue')
        await user.should_see('The app downloads Google Chrome first.')
        press_button(user, title='Import')
        await user.should_see('New here: 1 profile')
    assert not missing


async def test_import_asks_first(old: GuiState, state: GuiState):
    """До «Import» видно, что в файле, и ничего не меняется, после него названа задача без профилей и копия прежнего."""
    content = await make_old_file(old)
    async with open_section(state) as user:
        await give_file(user, content=content)
        await user.should_see('Import from another computer')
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
    write_config(path, (await make_old_file(old)).decode())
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
        await user.should_see('Import from another computer')
        await user.should_see('Read the mail')
        press_button(user, title='Import')
        await user.should_see('Imported')
    assert [task.prompt for task in state.ai.list_tasks()] == ['Read the mail']


async def test_damaged_file_is_named(old: GuiState, state: GuiState, tmp_path: Path):
    """Файл скопирован не целиком: сказано скопировать или экспортировать его снова."""
    path = tmp_path / 'settings.absconfig'
    write_config(path, (await make_old_file(old)).decode())
    async with open_section(state) as user:
        await give_file(user, content=path.read_bytes()[:-1])
        await user.should_see(CONFIG_PASSWORD_TEXT)
        type_password(user, password=PASSWORD)
        press_button(user, title='Continue')
        await see_error(user, text='The file is damaged or not whole: copy it again, or export it again')


async def test_cancel_changes_nothing(old: GuiState, state: GuiState):
    """«Cancel» оставляет всё как было, даже копии прежнего нет."""
    content = await make_old_file(old)
    async with open_section(state) as user:
        await give_file(user, content=content)
        await user.should_see('Import from another computer')
        press_button(user, title='Cancel')
        assert not find_one(user, ui.dialog).value
    assert not state.ai.list_tasks()
    assert not list(state.manager.store.data_path.rglob('before-import-*'))


async def test_no_schedule_no_question(old: GuiState, state: GuiState):
    """Задач с расписанием в файле нет: про расписание не спрашивают."""
    async with open_section(state) as user:
        await give_file(user, content=await make_old_file(old))
        await user.should_see('Import from another computer')
        await user.should_not_see(CONFIG_PLANS_TITLE)


@pytest.mark.parametrize('is_kept', [True, False])
async def test_schedule_switch(old: GuiState, state: GuiState, is_kept: bool):
    """По умолчанию задачи с расписанием на новом компьютере сами не стартуют."""
    task = old.ai.task_by_id['0000000a']
    task.plan = StartPlan(week_days=[0, 1])
    old.ai.save_form(task)
    async with open_section(state) as user:
        await give_file(user, content=await make_old_file(old))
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
        await user.should_not_see('Import from another computer')


async def test_full_disk_is_named(old: GuiState, state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Копию прежнего записать не вышло: импорта нет, причина на экране."""
    def fail(self: Store, path: Path, text: str):
        raise OSError(28, 'No space left on device')

    content = await make_old_file(old)
    monkeypatch.setattr(Store, 'write_atomic', fail)
    async with open_section(state) as user:
        await give_file(user, content=content)
        await user.should_see('Import from another computer')
        press_button(user, title='Import')
        await user.should_see('Not imported')
        await user.should_see('The disk is full, free some space')
    assert not state.ai.list_tasks()


async def test_broken_part_is_named_at_export(old: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Что не попало в файл, названо сразу, а не на новом компьютере."""
    (old.ai.lists.folder).mkdir(parents=True, exist_ok=True)
    (old.ai.lists.folder / 'mails.txt').write_bytes(b'\xff\xfe\xfd')
    problems = (await ConfigFiles(old.ai).export()).problems
    assert len(problems) == 1
    async with open_section(old) as user:
        press_button(user, title=EXPORT_BUTTON)
        await user.should_see(MOVE_EXPORT_TEXT)
        type_password(user, password=PASSWORD)
        press_button(user, title='Export')
        await user.should_see(problems[0])
