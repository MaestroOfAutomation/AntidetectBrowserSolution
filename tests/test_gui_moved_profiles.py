"""Окна «Export with logins…» и импорта: пароль, готовый файл, что приехало и что осталось."""
import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest
from nicegui import ui
from nicegui.testing import User, user_simulation

from antidetect.gui.config_files import ConfigSection
from antidetect.gui.constants import (
    CONFIG_FILE_SIZE_ERROR,
    EXPORT_LOGINS_SECRET_TEXT,
    EXPORT_LOGINS_SITES_TEXT,
    OTHER_SYSTEM_TEXT,
    TWO_COMPUTERS_TEXT,
)
from antidetect.gui.moved_profiles import ExportDialog
from antidetect.gui.state import GuiState
from antidetect.manager import ProfileManager
from antidetect.profile_export import ProfileExport
from antidetect.profile_parts import TransferProgress
from antidetect.structures import Profile, SiteLogin, utc_now
from tests.cookie_browser import fake_launches
from tests.test_gui_cookies import find_one, give_file, make_patient, press_button
from tests.transfer_files import PASSWORD, quicken_keys


@pytest.fixture(autouse=True)
def quick_browser(monkeypatch: pytest.MonkeyPatch):
    """Подставной браузер и ключ из пароля за миллисекунду."""
    quicken_keys(monkeypatch)
    fake_launches(monkeypatch)


@pytest.fixture
def state(tmp_path: Path) -> GuiState:
    """Приложение с профилями Shop и Shop US."""
    state = GuiState(ProfileManager(tmp_path / 'data'))
    for profile_id, name in (('0000aaaa', 'Shop'), ('0000bbbb', 'Shop US')):
        state.manager.store.save_profile(Profile(profile_id=profile_id, name=name))

    return state


@asynccontextmanager
async def open_page(render: Callable[[], object]) -> AsyncIterator[User]:
    """Одна вкладка с тем, что рисует render."""
    async with user_simulation(render) as user:
        await user.open('/')
        yield make_patient(user)


def type_password(user: User, password: str):
    """Вводит пароль файла."""
    with user:
        for field in user.find(ui.input).elements:
            field.set_value(password)


async def see_error(user: User, text: str):
    """Ждёт причину под полем пароля."""
    for _ in range(50):
        fields = [element for element in user.find(ui.element).elements if isinstance(element, ui.input)]
        if any(text in (field.error or '') for field in fields):
            return

        await asyncio.sleep(0.05)
    raise AssertionError(text)


def close_window(user: User, title: str):
    """Нажимает кнопку, которая закрывает окно: о закрытии странице говорит браузер."""
    press_button(user, title=title)
    dialog = find_one(user, ui.dialog)
    assert not dialog.value
    user.find(ui.dialog).trigger('hide')


def list_kept(state: GuiState) -> list[Path]:
    """Файлы, которые остались в папке для переноса."""
    return list((state.manager.store.data_path / 'transfers').glob('*'))


async def make_file(state: GuiState) -> bytes:
    """Файл с профилем Shop."""
    path = state.manager.store.data_path / 'made.absprofiles'
    await ProfileExport(state.manager).export(['0000aaaa'], path=path, password=PASSWORD, progress=TransferProgress())
    content = path.read_bytes()
    path.unlink()

    return content


@pytest.mark.parametrize(('profile_ids', 'title', 'name'), [
    (['0000aaaa'], 'Export Shop with logins', 'shop.absprofiles'),
    (['0000aaaa', '0000bbbb'], 'Export 2 profiles with logins', 'profiles-'),
])
async def test_export_gives_file(state: GuiState, profile_ids: list[str], title: str, name: str):
    """Слабый пароль остаётся в поле, с хорошим файл скачивается, а после закрытия его в папке приложения нет."""
    dialogs = []

    def show():
        dialogs.append(ExportDialog(state=state, profile_ids=profile_ids))
        dialogs[0].show()

    async with open_page(lambda: ui.button('Open', on_click=show)) as user:
        press_button(user, title='Open')
        await user.should_see(title)
        await user.should_see(EXPORT_LOGINS_SITES_TEXT)
        await user.should_see(EXPORT_LOGINS_SECRET_TEXT)
        type_password(user, password='short')
        press_button(user, title='Export')
        await see_error(user, text='Take a password of 8 characters or more')
        type_password(user, password=PASSWORD)
        with user:
            dialogs[0].repeat_input.set_value('correct hors')
        press_button(user, title='Export')
        await see_error(user, text='The two passwords are not the same')
        type_password(user, password=PASSWORD)
        press_button(user, title='Export')
        await user.should_see('The file is ready')
        await user.should_see(TWO_COMPUTERS_TEXT)
        while not user.download.http_responses:
            await asyncio.sleep(0.02)
        [saved] = user.download.http_responses
        assert saved.content.startswith(b'{"kind":"abs-profiles"')
        assert dialogs[0].path.name.startswith(name)
        close_window(user, title='Close')
        await user.should_not_see('The file is ready')
    assert not list_kept(state)


async def test_other_logins_go_by_choice(state: GuiState):
    """Сказано, сколько аккаунтов уйдёт с профилем, а остальные только с галочкой."""
    for number, profile_ids in enumerate((['0000aaaa'], ['0000bbbb'], [])):
        state.manager.logins.save_login(SiteLogin(
            site='shop.example',
            login=f'ann{number}',
            used_at_by_profile={profile_id: utc_now() for profile_id in profile_ids},
        ))
    dialogs = []

    def show():
        dialogs.append(ExportDialog(state=state, profile_ids=['0000aaaa']))
        dialogs[0].show()

    async with open_page(lambda: ui.button('Open', on_click=show)) as user:
        press_button(user, title='Open')
        await user.should_see('1 login of the page Logins goes along.')
        await user.should_see('Take the other 2 logins of the page too')
        assert not dialogs[0].logins_box.value
        close_window(user, title='Cancel')
    assert not list_kept(state)


async def test_open_profile_is_not_exported(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Профиль открыт: окно называет его сразу, а не после пароля."""
    monkeypatch.setattr(state.manager, 'is_open', lambda profile_id: profile_id == '0000bbbb')
    dialog = partial(ExportDialog, state=state, profile_ids=['0000aaaa', '0000bbbb'])
    async with open_page(lambda: ui.button('Open', on_click=lambda: dialog().show())) as user:
        press_button(user, title='Open')
        await user.should_see('Close these profiles first: Shop US')
        await user.should_not_see('New password')
    assert not list_kept(state)


@pytest.mark.parametrize('profile_ids', [['0000cccc'], ['0000aaaa', '0000cccc']])
async def test_one_time_profile_is_not_exported(state: GuiState, profile_ids: list[str]):
    """Одноразовый профиль не уходит в файл, и окно не советует закрыть его: он бы исчез."""
    state.manager.store.save_profile(Profile(profile_id='0000cccc', name='One-time 1', throwaway=True))
    dialog = partial(ExportDialog, state=state, profile_ids=profile_ids)
    async with open_page(lambda: ui.button('Open', on_click=lambda: dialog().show())) as user:
        press_button(user, title='Open')
        await user.should_see('One-time 1 vanishes when it closes. Press Keep beside its name first.')
        await user.should_not_see('New password')
    assert not list_kept(state)


async def test_failed_export_is_named(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Диск полон: причина в окне, недописанного файла нет."""
    monkeypatch.setattr('antidetect.profile_parts.shutil.disk_usage', lambda _: SimpleNamespace(free=0))
    async with open_page(lambda: ui.button('Open', on_click=lambda: ExportDialog(state, ['0000aaaa']).show())) as user:
        press_button(user, title='Open')
        type_password(user, password=PASSWORD)
        press_button(user, title='Export')
        await user.should_see('Not exported')
        await user.should_see('free')
        close_window(user, title='Close')
        await user.should_not_see('Not exported')
    assert not list_kept(state)


async def test_import_adds_profiles(state: GuiState, tmp_path: Path):
    """Кнопка Import… в настройках узнаёт файл, неверный пароль можно ввести снова, прежний профиль остаётся."""
    login = SiteLogin(site='shop.example', login='ann', used_at_by_profile={'0000aaaa': utc_now()})
    state.manager.logins.save_login(login)
    content = await make_file(state)
    async with open_page(lambda: ConfigSection(state).render()) as user:
        await give_file(user, content=content)
        await user.should_see('Import from another computer')
        type_password(user, password='wrong password')
        press_button(user, title='Continue')
        await see_error(user, text='password')
        type_password(user, password=PASSWORD)
        press_button(user, title='Continue')
        await user.should_see('1 profile, 1 login')
        press_button(user, title='Import')
        await user.should_see('New here: 1 profile.')
        await user.should_see('Taken names have a number now: Shop 2.')
        await user.should_see(TWO_COMPUTERS_TEXT)
        await user.should_not_see(OTHER_SYSTEM_TEXT)
        close_window(user, title='Close')
        await user.should_not_see('New here')
    moved = state.manager.store.get_profile('Shop 2')
    [known] = state.manager.logins.list_logins()
    assert set(known.used_at_by_profile) == {'0000aaaa', moved.profile_id}
    assert not list_kept(state)


async def test_file_of_other_system_is_named(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Файл с другой системы: окно честно говорит, что сайт может заметить перемену и спросить подтверждение."""
    with monkeypatch.context() as other_system:
        other_system.setattr('antidetect.profile_export.sys', SimpleNamespace(platform='haiku'))
        content = await make_file(state)
    async with open_page(lambda: ConfigSection(state).render()) as user:
        await give_file(user, content=content)
        await user.should_see('Import from another computer')
        type_password(user, password=PASSWORD)
        press_button(user, title='Continue')
        await user.should_see('1 profile')
        press_button(user, title='Import')
        await user.should_see(OTHER_SYSTEM_TEXT)


@pytest.mark.parametrize('end', ['profiles', 'settings', 'failed'])
async def test_notice_goes_with_reading(state: GuiState, monkeypatch: pytest.MonkeyPatch, end: str):
    """«Reading the file…» уходит вместе с чтением: пришёл файл профилей, файл настроек или загрузка оборвалась."""
    # Страница после dismiss() присылает событие, и элемента больше нет.
    monkeypatch.setattr(ui.notification, 'dismiss', ui.notification.delete)
    content = await make_file(state) if end == 'profiles' else b'{}'
    async with open_page(lambda: ConfigSection(state).render()) as user:
        user.find(ui.upload).trigger('uploading')
        await user.should_see('Reading the file…')
        if end == 'failed':
            user.find(ui.upload).trigger('failed')
        else:
            await give_file(user, content=content)
        await user.should_not_see('Reading the file…')


async def test_closed_window_keeps_no_file(state: GuiState):
    """Окно с паролем закрыто: чужих входов в папке приложения не осталось."""
    content = await make_file(state)
    async with open_page(lambda: ConfigSection(state).render()) as user:
        await give_file(user, content=content)
        await user.should_see('Import from another computer')
        assert list_kept(state)
        close_window(user, title='Cancel')
        await user.should_not_see('Import from another computer')
    assert not list_kept(state)
    assert len(state.manager.store.profile_by_id) == 2


async def test_big_config_is_refused(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Кнопка берёт большие файлы профилей, файл настроек остаётся в прежних пределах."""
    monkeypatch.setattr('antidetect.gui.computer_move.CONFIG_FILE_SIZE_LIMIT', 10)
    async with open_page(lambda: ConfigSection(state).render()) as user:
        await give_file(user, content=b'{"kind": "abs-config"}')
        await user.should_see(CONFIG_FILE_SIZE_ERROR)
