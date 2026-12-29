"""Список расширений в редакторе профиля и окно «Add an extension»: файл, папка, замена и ошибки."""

import asyncio
import json
import os
import shutil
import sys
import threading
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from nicegui import ui
from nicegui.testing import User, UserInteraction, user_simulation

from antidetect.browser import ChromeProcess
from antidetect.extension_files import ExtensionReader
from antidetect.extensions import ExtensionCatalog
from antidetect.gui.app import GuiShell
from antidetect.gui.constants import EXTENSION_LEAK_TEXT
from antidetect.gui.editor import ProfileEditor
from antidetect.gui.extensions import ExtensionList
from antidetect.gui.state import GuiState
from antidetect.manager import ProfileManager
from antidetect.proxy import ProxyParser
from antidetect.structures import BrowserKind, Extension, Profile
from tests.conftest import needs_posix, wait_until
from tests.crx_tools import make_crx
from tests.test_extensions import MANIFEST, make_folder, make_zip, open_wallet
from tests.test_gui_cookies import find_button, make_patient, wait_for

pytestmark = needs_posix


@pytest.fixture
def manager(tmp_path: Path) -> ProfileManager:
    """Папка данных с профилем Shop и двумя расширениями, которые человек положил в общую папку."""
    manager = ProfileManager(tmp_path / 'data')
    manager.store.save_profile(Profile(name='Shop', profile_id='shop', browser=BrowserKind.CHROMIUM))
    for name in ('Ads', 'Mail'):
        make_folder(manager.store.extensions_path / name.lower(), MANIFEST | {'name': name})

    return manager


@pytest.fixture
def catalog(manager: ProfileManager) -> ExtensionCatalog:
    """Расширения этой папки данных."""
    return ExtensionCatalog(manager.store)


@asynccontextmanager
async def open_editor(manager: ProfileManager, profile_id: str | None = 'shop', is_local: bool = True) -> AsyncIterator[User]:
    """Страница с открытым редактором профиля."""

    def build():
        state = GuiState(manager)
        state.is_local = is_local
        editor = ProfileEditor(state=state, starter=None, on_created=lambda _: None)
        ui.button('Edit', on_click=lambda: editor.show(profile_id))

    async with user_simulation(root=build) as user:
        await user.open('/')
        user.find('Edit').click()
        await make_patient(user).should_see('More settings')
        yield user


def press(user: User, title: str):
    """Нажатие кнопки ровно с этой надписью."""
    UserInteraction(user=user, elements={find_button(user, title)}, target=None).click()


def find_box(user: User, text: str) -> ui.checkbox:
    """Галочка расширения."""
    [box] = [box for box in user.find(ui.checkbox).elements if box.text.startswith(text)]

    return box


def list_checked(user: User) -> list[str]:
    """Отмеченные расширения."""
    return sorted(box.text for box in user.find(ui.checkbox).elements if box.value)


def read_choice(manager: ProfileManager) -> tuple[list[str] | None, bool]:
    """Выбор, который записан в профиль."""
    profile = manager.store.get_profile('shop')

    return profile.extension_names, profile.extensions


async def wait_choice(manager: ProfileManager, names: list[str] | None, is_on: bool = True):
    """Ждёт, пока редактор запишет выбор."""
    await wait_until(lambda: read_choice(manager) == (names, is_on), f'Выбор не записан: {names}, {is_on}')


async def test_choice_in_editor(manager: ProfileManager):
    """Отмечены все общие: это умолчание. Снятая галочка оставляет список, возвращённая снова умолчание, ни одной выключает загрузку."""
    async with open_editor(manager) as user:
        assert list_checked(user) == ['Ads 1.2.0', 'Mail 1.2.0']
        find_box(user, 'Ads').set_value(False)
        await wait_choice(manager, ['mail'])
        find_box(user, 'Mail').set_value(False)
        await wait_choice(manager, [], is_on=False)
        find_box(user, 'Mail').set_value(True)
        await wait_choice(manager, ['mail'])
        find_box(user, 'Ads').set_value(True)
        await wait_choice(manager, None)


async def test_extensions_need_no_chromium(manager: ProfileManager):
    """Расширения грузят все три браузера: подсказка не зовёт за ними в Chromium, который видят сайты."""
    async with open_editor(manager) as user:
        await user.should_see('For servers. Some sites flag it because it is not Chrome.')


async def test_last_tick_stays_off(manager: ProfileManager, catalog: ExtensionCatalog):
    """Общих расширений нет, единственная галочка снята: это «ни одного», и добавленное потом «для всех» сюда не попадает."""
    for name in ('ads', 'mail'):
        shutil.rmtree(manager.store.extensions_path / name)
    wallet = catalog.add(package=open_wallet(), is_shared=False)
    manager.store.update_profile('shop', catalog.generate_changes([wallet.name]))
    async with open_editor(manager) as user:
        find_box(user, 'Sample Wallet').set_value(False)
        await wait_choice(manager, [], is_on=False)
    shared = catalog.add(package=open_wallet(name='Ads'), is_shared=True)
    assert not catalog.is_loaded(extension=shared, profile=manager.store.get_profile('shop'))


async def test_outside_change_is_shown(manager: ProfileManager):
    """Выбор поменяли через API: открытый редактор показывает его, а не пишет поверх свой."""
    async with open_editor(manager) as user:
        manager.store.update_profile('shop', {'extension_names': ['ads', 'gone']})
        await user.should_see('Its folder is gone')
        assert list_checked(user) == ['Ads 1.2.0', 'gone']
        find_box(user, 'gone').set_value(False)
        await wait_choice(manager, ['ads'])


async def test_notes_follow_browser(manager: ProfileManager):
    """Предупреждения зависят от браузера и прокси профиля: abs не даёт расширению выключить прокси и грузит Manifest V2."""
    make_folder(manager.store.extensions_path / 'old', MANIFEST | {'name': 'Old', 'manifest_version': 2, 'permissions': ['proxy', 'privacy']})
    (manager.store.extensions_path / 'mail' / 'manifest.json').write_text('{', encoding='utf-8')
    [proxy] = manager.store.add_proxies([ProxyParser().parse('socks5://203.0.113.10:1080')], tags=[])
    texts = ['It has the old Manifest V2: only ABS loads it. It can switch the proxy off. It can open WebRTC past the proxy.', 'manifest.json is broken at line 1.']
    async with open_editor(manager) as user:
        await user.should_see(texts[1])
        await user.should_see('It has the old Manifest V2: only ABS loads it.')
        await user.should_not_see('It can switch the proxy off.')
        manager.store.update_profile('shop', {'proxy_id': proxy.proxy_id})
        await user.should_see(texts[0])


async def test_leak_of_any_extension(manager: ProfileManager, host_mac: Callable):
    """Расширение без особых прав тоже видит настоящий IP: в Chrome с прокси об этом сказано, пока хоть одно отмечено, в abs нет."""
    [proxy] = manager.store.add_proxies([ProxyParser().parse('socks5://203.0.113.10:1080')], tags=[])
    async with open_editor(manager) as user:
        await user.should_not_see(EXTENSION_LEAK_TEXT)
        manager.store.update_profile('shop', {'proxy_id': proxy.proxy_id})
        await user.should_see(EXTENSION_LEAK_TEXT)
        for name in ('Ads', 'Mail'):
            find_box(user, name).set_value(False)
        await user.should_not_see(EXTENSION_LEAK_TEXT)
        find_box(user, 'Ads').set_value(True)
        await user.should_see(EXTENSION_LEAK_TEXT)
        manager.store.update_profile('shop', {'browser': BrowserKind.ABS})
        await user.should_not_see(EXTENSION_LEAK_TEXT)


def find_path_input(user: User) -> ui.input:
    """Поле пути в окне «Add an extension»."""
    [path_input] = [field for field in user.find(ui.input).elements if field.props.get('aria-label') == 'Link or folder of the extension']

    return path_input


def type_path(user: User, text: str):
    """Текст, дописанный в поле пути, и Enter."""
    UserInteraction(user=user, elements={find_path_input(user)}, target=None).type(text).trigger('keydown.enter')


async def drop_file(user: User, content: bytes, page: str):
    """Файл, брошенный в открытое окно, и страница, которая должна открыться."""
    upload = max(user.find(ui.upload).elements, key=lambda element: element.id)
    await upload.handle_uploads([ui.upload.SmallFileUpload('wallet.zip', 'application/zip', content)])
    await user.should_see(page)


async def open_dialog(user: User, content: bytes, page: str = 'Add Sample Wallet 1.2.0?'):
    """Новое окно «Add an extension» с брошенным в него файлом."""
    press(user, 'Add extension…')
    await user.should_see('Add an extension')
    await drop_file(user, content, page)


async def test_archive_added_for_one(manager: ProfileManager, catalog: ExtensionCatalog):
    """Человек видит права и добавляет расширение одному профилю: остальные его не грузят."""
    other = manager.store.save_profile(Profile(name='Other'))
    async with open_editor(manager) as user:
        await open_dialog(user, make_zip({'manifest.json': json.dumps(MANIFEST | {'permissions': ['privacy', 'storage'], 'host_permissions': ['https://*/*']})}))
        await user.should_see('Add Sample Wallet 1.2.0?')
        await user.should_see('It can read and change every page.')
        await user.should_see('Permissions: privacy, storage.')
        await user.should_see('It can open WebRTC past the proxy and show your real IP.')
        await user.should_not_see('It can switch the proxy off.')
        press(user, 'Add')
        await user.should_see('Sample Wallet 1.2.0 added.')
        await wait_choice(manager, ['ads', 'mail', 'sample-wallet'])
        assert list_checked(user) == ['Ads 1.2.0', 'Mail 1.2.0', 'Sample Wallet 1.2.0']
    [wallet] = [extension for extension in catalog.list_extensions() if extension.title == 'Sample Wallet']
    assert not wallet.is_shared
    assert not catalog.is_loaded(extension=wallet, profile=manager.store.get_profile(other.profile_id))


async def test_archive_added_for_all(manager: ProfileManager, catalog: ExtensionCatalog):
    """Для всех профилей: у профиля без своего выбора ничего не записано, он грузит общие."""
    async with open_editor(manager) as user:
        await open_dialog(user, make_zip({'manifest.json': json.dumps(MANIFEST)}))
        await user.should_see('Load it in')
        press(user, 'Every profile')
        await user.should_see('Each profile without a choice of its own loads it.')
        press(user, 'Add')
        await wait_for(lambda: 'Sample Wallet 1.2.0' in list_checked(user))
    assert read_choice(manager) == (None, True)
    assert (manager.store.extensions_path / 'sample-wallet' / 'manifest.json').exists()


async def test_next_file_is_asked_again(manager: ProfileManager, catalog: ExtensionCatalog):
    """Для одного файла выбрали «Every profile», а бросили другой: его для всех никто не просил."""
    async with open_editor(manager) as user:
        await open_dialog(user, make_zip({'manifest.json': json.dumps(MANIFEST)}))
        press(user, 'Every profile')
        await drop_file(user, make_zip({'manifest.json': json.dumps(MANIFEST | {'name': 'Other'})}), page='Add Other 1.2.0?')
        press(user, 'Add')
        await user.should_see('Other 1.2.0 added.')
    assert [extension.is_shared for extension in catalog.list_extensions() if extension.title == 'Other'] == [False]


async def test_folder_added_by_path(manager: ProfileManager, tmp_path: Path):
    """Путь к папке: опечатка названа, поле, путь и курсор остаются на месте, Enter открывает."""
    make_folder(tmp_path / 'my-extension')
    async with open_editor(manager) as user:
        press(user, 'Add extension…')
        assert 'autofocus' not in find_path_input(user).props
        type_path(user, str(tmp_path / 'my-extensio'))
        await user.should_see(f'There is no folder {tmp_path / "my-extensio"}.')
        assert 'autofocus' in find_path_input(user).props
        type_path(user, 'n')
        await user.should_see('Add Sample Wallet 1.2.0?')


@pytest.mark.parametrize(('is_local', 'advice'), [(True, 'write its path or drop a .zip of it.'), (False, 'drop a .zip of it.')])
async def test_dropped_folder_has_answer(manager: ProfileManager, is_local: bool, advice: str):
    """Chrome не отдаёт странице брошенную папку: окно не молчит, а говорит, как её дать."""
    async with open_editor(manager, is_local=is_local) as user:
        press(user, 'Add extension…')
        await user.should_see('Add an extension')
        dialog = max(user.find(ui.dialog).elements, key=lambda element: element.id)
        UserInteraction(user=user, elements={dialog}, target=None).trigger('drop', '')
        await user.should_see(f'A folder cannot be dropped here: {advice}')


async def test_path_in_quotes(manager: ProfileManager, tmp_path: Path):
    """Проводник Windows копирует путь в кавычках: окно их снимает."""
    make_folder(tmp_path / 'my extension')
    async with open_editor(manager) as user:
        press(user, 'Add extension…')
        type_path(user, f' "{tmp_path / "my extension"}" ')
        await user.should_see('Add Sample Wallet 1.2.0?')


async def test_new_version_replaces_old(manager: ProfileManager, catalog: ExtensionCatalog, monkeypatch: pytest.MonkeyPatch):
    """Расширение уже есть: окно говорит, кто его грузит, и не меняет его под открытым профилем. Старую версию можно и оставить."""
    wallet = catalog.add(package=open_wallet(), is_shared=False)
    manager.store.save_profile(Profile(name='Paid', extension_names=[wallet.name]))
    new_version = make_zip({'manifest.json': json.dumps(MANIFEST | {'version': '1.3.0'})})
    async with open_editor(manager) as user:
        await open_dialog(user, new_version, page='Sample Wallet 1.2.0 is in the app already')
        await user.should_see('Replace it with 1.3.0? Its data in the profiles stays.')
        await user.should_see('It loads in Paid.')
        with monkeypatch.context() as patch:
            patch.setattr(ChromeProcess, 'is_running', lambda process: True)
            press(user, 'Replace')
            await user.should_see('Close Paid first: Sample Wallet is loaded there.')
        press(user, 'Replace')
        await user.should_see('Sample Wallet 1.3.0 added.')
        await wait_choice(manager, ['ads', 'mail', 'sample-wallet'])
        await open_dialog(user, new_version, page='Sample Wallet 1.3.0 is in the app already')
        press(user, 'Use 1.3.0')
    assert [extension.version for extension in catalog.list_extensions() if extension.name == wallet.name] == ['1.3.0']


@pytest.mark.parametrize(('version', 'is_older'), [('1.1.9', True), ('1.10', False), ('1.2.0.1', False), ('0.9 beta', True)])
async def test_older_file_is_named(manager: ProfileManager, catalog: ExtensionCatalog, version: str, is_older: bool):
    """Файл старее того, что стоит: окно предупреждает о данных, а главная кнопка оставляет новое. 1.10 новее, чем 1.2."""
    catalog.add(package=open_wallet(), is_shared=False)
    async with open_editor(manager) as user:
        content = make_zip({'manifest.json': json.dumps(MANIFEST | {'version': version})})
        await open_dialog(user, content, page='Sample Wallet 1.2.0 is in the app already')
        text = f'The file is older: {version}. An older version may not read the data of 1.2.0.'
        await user.should_see(text if is_older else f'Replace it with {version}?')
        main_title = 'Use 1.2.0' if is_older else 'Replace'
        looks = {title: 'btn-primary' in find_button(user, title).classes for title in ('Use 1.2.0', 'Replace')}
        assert looks == {title: title == main_title for title in looks}
        press(user, 'Replace')
        await user.should_see(f'Sample Wallet {version} added.')


@pytest.mark.parametrize('is_crx', [True, False])
async def test_unsigned_version_warns(manager: ProfileManager, catalog: ExtensionCatalog, is_crx: bool):
    """Новая версия из .zip получит данные расширения во всех профилях, а подписи у неё нет: окно предупреждает."""
    catalog.add(package=ExtensionReader().read_archive(make_crx(make_zip({'manifest.json': json.dumps(MANIFEST)}))), is_shared=False)
    archive = make_zip({'manifest.json': json.dumps(MANIFEST | {'version': '1.3.0'})})
    async with open_editor(manager) as user:
        await open_dialog(user, make_crx(archive) if is_crx else archive, page='Sample Wallet 1.2.0 is in the app already')
        await user.should_see('Replace it with 1.3.0?')
        warning = 'A .zip or a folder has no signature'
        await (user.should_not_see(warning) if is_crx else user.should_see(warning))


async def test_same_file_changes_nothing(manager: ProfileManager, catalog: ExtensionCatalog, monkeypatch: pytest.MonkeyPatch):
    """Тот же файл для ещё одного профиля: заменять нечего, и открытый профиль с этим расширением не мешает."""
    content = make_zip({'manifest.json': json.dumps(MANIFEST), 'page.js': 'run()'})
    wallet = catalog.add(package=ExtensionReader().read_archive(content), is_shared=False)
    manager.store.save_profile(Profile(name='Paid', extension_names=[wallet.name]))
    monkeypatch.setattr(ChromeProcess, 'is_running', lambda process: True)
    async with open_editor(manager) as user:
        await open_dialog(user, content, page='Sample Wallet 1.2.0 is in the app already')
        await user.should_not_see('Replace')
        press(user, 'Use 1.2.0')
        await wait_choice(manager, ['ads', 'mail', 'sample-wallet'])
    assert len(catalog.list_extensions()) == 3


async def test_wrong_file_can_be_changed(manager: ProfileManager):
    """Не тот файл: причина в том же окне, и сразу можно дать другой."""
    async with open_editor(manager) as user:
        await open_dialog(user, b'a picture', page='This is not a .zip or .crx file.')
        await user.should_see('Choose a .zip or .crx file…')


@pytest.mark.parametrize(
    ('method_name', 'error', 'problem'),
    [
        ('add', OSError(28, 'No space left on device'), 'The disk is full, free some space'),
        ('add', RuntimeError(), 'An error that the app does not know: RuntimeError. The page Logs has its details.'),
        ('find_twin', PermissionError(13, 'Permission denied'), 'Permission denied'),
    ],
    ids=['disk', 'no text', 'reading'],
)
async def test_unknown_error_is_shown(manager: ProfileManager, monkeypatch: pytest.MonkeyPatch, method_name: str, error: Exception, problem: str):
    """Полный диск или неожиданная ошибка не оставляют окно на «Reading…» или «Adding…»: видна причина, и можно повторить."""

    def fail(*_arguments, **_options):
        raise error

    monkeypatch.setattr(ExtensionCatalog, method_name, fail)
    async with open_editor(manager) as user:
        if method_name == 'add':
            await open_dialog(user, make_zip({'manifest.json': json.dumps(MANIFEST)}))
            press(user, 'Add')
            await user.should_see(problem)
            await user.should_see('Add Sample Wallet 1.2.0?')
        else:
            await open_dialog(user, make_zip({'manifest.json': json.dumps(MANIFEST)}), page=problem)
            await user.should_see('Choose a .zip or .crx file…')


async def test_remote_page_has_no_path(manager: ProfileManager):
    """Страница с другого компьютера: путь к папке там бессмыслен, остаётся файл."""
    async with open_editor(manager, is_local=False) as user:
        press(user, 'Add extension…')
        await user.should_see('or drop it here')
        await user.should_not_see('the path of its folder')


async def test_draft_keeps_choice(manager: ProfileManager):
    """Новый профиль: расширение, добавленное до создания, грузится в нём после."""
    async with open_editor(manager, profile_id=None) as user:
        await open_dialog(user, make_zip({'manifest.json': json.dumps(MANIFEST)}))
        press(user, 'Add')
        await user.should_see('Sample Wallet 1.2.0 added.')
        find_box(user, 'Ads').set_value(False)
        press(user, 'Create')
        await wait_for(lambda: len(manager.store.list_profiles()) == 2)
    [created] = [profile for profile in manager.store.list_profiles() if profile.name != 'Shop']
    assert created.extension_names == ['mail', 'sample-wallet']


@pytest.mark.skipif(sys.platform != 'linux', reason='другие системы таких имён не дают')
async def test_folder_name_not_utf8(manager: ProfileManager):
    """Имя папки на Linux не в UTF-8: галочка остаётся на месте при обновлении, вопрос об удалении показать можно."""
    make_folder(manager.store.extensions_path / os.fsdecode(b'caf\xe9'), MANIFEST | {'name': 'Cafe'})
    async with open_editor(manager) as user:
        box = find_box(user, 'Cafe')
        find_box(user, 'Mail').set_value(False)
        await wait_choice(manager, ['ads', 'caf?'])
        assert find_box(user, 'Cafe') is box
    async with user_simulation(root=lambda: ExtensionList(GuiState(manager)).render()) as user:
        await user.open('/')
        await make_patient(user).should_see('Cafe 1.2.0, loads in Shop.')
        buttons = sorted(user.find(ui.button).elements, key=lambda button: button.id)
        UserInteraction(user=user, elements={buttons[1]}, target=None).click()
        await user.should_see(str(manager.store.extensions_path / 'caf?'))


async def test_settings_follow_extensions(manager: ProfileManager, catalog: ExtensionCatalog):
    """Настройки уже собраны: расширение из редактора и новый выбор профиля видны сразу, а папка, положенная руками, при открытии настроек."""
    state = GuiState(manager)
    shell = GuiShell(state=state, api_port=8188, api_token=None)
    async with user_simulation(root=shell.render) as user:
        await user.open('/')
        shell._open_page('settings')
        await make_patient(user).should_see('Ads 1.2.0, loads in Shop.')
        wallet = catalog.add(package=open_wallet(), is_shared=False)
        manager.store.update_profile(profile_id='shop', changes=catalog.generate_changes([wallet.name]))
        state.mark_changed()
        await user.should_see('Sample Wallet 1.2.0, loads in Shop.')
        await user.should_see('Ads 1.2.0, loads in no profile.')
        shell._open_page('profiles')
        make_folder(manager.store.extensions_path / 'notes', MANIFEST | {'name': 'Notes'})
        shell._open_page('settings')
        await user.should_see('Notes 1.2.0, loads in no profile.')


async def test_slow_deletion_leaves_window_free(manager: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """Удаление ждёт сценарий, который ставит расширение: окно отвечает, а второе «Delete» ничего не удаляет второй раз."""
    is_free = threading.Event()
    asked: list[str] = []

    def delete_slowly(_catalog: ExtensionCatalog, extension: Extension):
        asked.append(extension.name)
        is_free.wait(5)

    monkeypatch.setattr(ExtensionCatalog, 'delete', delete_slowly)
    async with user_simulation(root=lambda: ExtensionList(GuiState(manager)).render()) as user:
        await user.open('/')
        await make_patient(user).should_see('Ads 1.2.0, loads in Shop.')
        ads_button = min((button for button in user.find(ui.button).elements), key=lambda button: button.id)
        for _ in range(2):
            UserInteraction(user=user, elements={ads_button}, target=None).click()
            await user.should_see('Delete Ads?')
            UserInteraction(user=user, elements={max(user.find('Delete').elements, key=lambda button: button.id)}, target=None).click()
            await wait_for(lambda: asked)
        await asyncio.sleep(0.05)
        is_free.set()
        await user.should_see('Ads deleted.')
    assert asked == ['ads']


async def test_deleted_in_settings(manager: ProfileManager, catalog: ExtensionCatalog, monkeypatch: pytest.MonkeyPatch):
    """Настройки показывают, кто грузит расширение. Удаление спрашивает, называет папку и не трогает расширение открытого профиля."""
    catalog.add(package=open_wallet(), is_shared=False)

    async with user_simulation(root=lambda: ExtensionList(GuiState(manager)).render()) as user:
        await user.open('/')
        await make_patient(user).should_see('Sample Wallet 1.2.0, loads in no profile.')
        await user.should_see('Mail 1.2.0, loads in Shop.')
        ads_button = min((button for button in user.find(ui.button).elements), key=lambda button: button.id)
        UserInteraction(user=user, elements={ads_button}, target=None).click()
        await user.should_see('Delete Ads?')
        await user.should_see(str(manager.store.extensions_path / 'ads'))
        with monkeypatch.context() as patch:
            patch.setattr(ChromeProcess, 'is_running', lambda process: True)
            press(user, 'Delete')
            await user.should_see('Close Shop first: Ads is loaded there.')
        assert (manager.store.extensions_path / 'ads').exists()
        UserInteraction(user=user, elements={ads_button}, target=None).click()
        UserInteraction(user=user, elements={max(user.find('Delete').elements, key=lambda button: button.id)}, target=None).click()
        await user.should_see('Ads deleted.')
        await user.should_not_see('Ads 1.2.0, loads in Shop.')
    assert not (manager.store.extensions_path / 'ads').exists()
