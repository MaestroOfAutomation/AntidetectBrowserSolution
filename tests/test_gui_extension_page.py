"""Страница «Extensions»: где грузится каждое расширение, обновления, полка магазина, удаление."""

import asyncio
import json
import shutil
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

import pytest
from nicegui import ui
from nicegui.testing import User, UserInteraction, user_simulation

from antidetect import web_store_window
from antidetect.browser import ChromeProcess
from antidetect.extension_files import ExtensionReader
from antidetect.extensions import ExtensionCatalog
from antidetect.gui.app import GuiShell
from antidetect.gui.constants import EXTENSION_SHELF
from antidetect.gui.extension_face import ExtensionFace
from antidetect.gui.extension_page import ExtensionsPage
from antidetect.gui.state import GuiState
from antidetect.manager import ProfileManager
from antidetect.structures import BrowserKind, Extension, ExtensionPlace, Profile, utc_now
from antidetect.web_store import WebStore
from tests.conftest import needs_posix, wait_until
from tests.test_extension_updates import FakeStore, make_version, shop
from tests.test_extensions import MANIFEST, make_folder, make_zip, open_wallet
from tests.test_gui_cookies import find_button, make_patient, wait_for
from tests.test_gui_extensions import drop_file, press
from tests.test_web_store import EXTENSION_ID

pytestmark = needs_posix
__all__ = ['shop']

SEEN_FIELDS = {'web_accessible_resources': [{'resources': ['a.js'], 'matches': ['*://*/*']}]}
SEEN_TEXT = 'Any site can see this extension. In several profiles it can link them.'


@pytest.fixture
def manager(tmp_path: Path) -> ProfileManager:
    """Три профиля, у двух тег shop, и расширение Ads для всех."""
    manager = ProfileManager(tmp_path / 'data')
    for name, tags in {'Alpha': ['shop'], 'Beta': ['shop'], 'Gamma': []}.items():
        profile = Profile(name=name, profile_id=name.lower(), browser=BrowserKind.CHROMIUM, tags=tags)
        manager.store.save_profile(profile)
    make_folder(manager.store.extensions_path / 'ads', MANIFEST | {'name': 'Ads'})

    return manager


@pytest.fixture
def catalog(manager: ProfileManager) -> ExtensionCatalog:
    """Расширения этой папки данных."""
    return manager.extension_updater.catalog


@pytest.fixture
def wallet(catalog: ExtensionCatalog) -> Extension:
    """Кошелёк из магазина версии 2.0.0, который обновляется сам и не грузится нигде."""
    package = ExtensionReader().read_archive(make_version('2.0.0'))
    wallet = catalog.install(package=package, is_shared=False)
    catalog.change_record(name=wallet.name, changes={'updates_itself': True})

    return wallet


@asynccontextmanager
async def open_page(manager: ProfileManager) -> AsyncIterator[User]:
    """Страница расширений."""
    async with user_simulation(root=lambda: ExtensionsPage(GuiState(manager)).render()) as user:
        await user.open('/')
        yield make_patient(user)


def list_users(manager: ProfileManager, catalog: ExtensionCatalog, title: str) -> list[str]:
    """Профили, которые грузят расширение."""
    [extension] = [extension for extension in catalog.list_extensions() if extension.title == title]

    return sorted(profile.name for profile in catalog.list_users(extension))


def find_box(user: User, title: str) -> ui.checkbox:
    """Галочка тега или профиля."""
    [box] = [box for box in user.find(ui.checkbox).elements if box.text == title]

    return box


def pick_menu(user: User, title: str):
    """Последний пункт меню с этой надписью: слушает сам пункт, а надпись лежит внутри него."""
    section = max(user.find(title).elements, key=lambda element: element.id)
    UserInteraction(user=user, elements={section.parent_slot.parent}, target=None).click()


def press_last(user: User, title: str):
    """Нажатие последней появившейся кнопки с этой надписью."""
    element = max(user.find(title).elements, key=lambda element: element.id)
    UserInteraction(user=user, elements={element}, target=None).click()


@pytest.mark.parametrize(('place', 'text'), [
    (ExtensionPlace(every_profile=True), 'Every profile'),
    (ExtensionPlace(tags=('shop',)), 'Tag shop · 2 profiles'),
    (ExtensionPlace(profile_ids=('alpha',)), 'Alpha'),
    (ExtensionPlace(profile_ids=('alpha', 'gamma')), '2 profiles'),
    (ExtensionPlace(), 'No profile'),
])
async def test_place_in_words(
    manager: ProfileManager,
    catalog: ExtensionCatalog,
    wallet: Extension,
    place: ExtensionPlace,
    text: str,
):
    """Строка говорит словами, где грузится расширение."""
    catalog.place(extension=wallet, place=place)
    [ads] = [extension for extension in catalog.list_extensions() if extension.title == 'Ads']
    catalog.place(extension=ads, place=ExtensionPlace(profile_ids=('alpha', 'beta', 'gamma')))
    async with open_page(manager) as user:
        assert find_button(user, text)


async def test_place_with_exceptions(manager: ProfileManager, catalog: ExtensionCatalog):
    """Один профиль сам снял общее расширение: это видно на странице."""
    profile = manager.store.get_profile('gamma')
    changes = catalog.generate_choice(names=set(), profile=profile, extensions=catalog.list_extensions())
    manager.store.update_profile('gamma', changes)
    async with open_page(manager) as user:
        assert find_button(user, 'Every profile but 1')


@pytest.mark.parametrize(('kind', 'picks', 'expected'), [
    ('Every profile', [], ['Alpha', 'Beta', 'Gamma']),
    ('By tag', ['shop'], ['Alpha', 'Beta']),
    ('Chosen profiles', ['Gamma'], ['Gamma']),
])
async def test_place_is_chosen(
    manager: ProfileManager,
    catalog: ExtensionCatalog,
    wallet: Extension,
    kind: str,
    picks: list[str],
    expected: list[str],
):
    """Окно места: итог виден до сохранения, а сохранение действует на профили."""
    async with open_page(manager) as user:
        press(user, 'No profile')
        await user.should_see('Where Store Wallet loads')
        press_last(user, kind)
        for title in picks:
            find_box(user, title).set_value(True)
        noun = 'profile' if len(expected) == 1 else 'profiles'
        await user.should_see(f'It loads in {len(expected)} {noun}.')
        await user.should_see(f'New: {", ".join(expected)}.')
        press(user, 'Save')
        await wait_for(lambda: list_users(manager, catalog, 'Store Wallet') == expected)
    assert list_users(manager, catalog, 'Ads') == ['Alpha', 'Beta', 'Gamma']


async def test_lost_profiles_are_named(manager: ProfileManager, catalog: ExtensionCatalog):
    """Человек убирает расширение отовсюду: окно называет профили, которые его потеряют."""
    async with open_page(manager) as user:
        press(user, 'Every profile')
        press_last(user, 'No profile')
        await user.should_see('No longer in Alpha, Beta, Gamma.')
        press(user, 'Save')
        await wait_for(lambda: not list_users(manager, catalog, 'Ads'))


async def test_search_in_many_profiles(manager: ProfileManager, wallet: Extension):
    """Профилей много: поиск по имени и тегу, прежний выбор при этом не теряется."""
    for number in range(20):
        manager.store.save_profile(Profile(name=f'Shop {number}', profile_id=f's{number}'))
    async with open_page(manager) as user:
        press(user, 'No profile')
        press_last(user, 'Chosen profiles')
        find_box(user, 'Shop 7').set_value(True)
        [search] = user.find(ui.input).elements
        search.set_value('gam')
        await wait_for(lambda: len(user.find(ui.checkbox).elements) == 1)
        find_box(user, 'Gamma').set_value(True)
        await user.should_see('New: Gamma, Shop 7.')
        search.set_value('nothing')
        await user.should_see('No profile fits.')


async def test_visible_extension_warns(manager: ProfileManager, catalog: ExtensionCatalog):
    """Сайт видит файл расширения: предупреждение появляется, только когда профилей больше одного."""
    catalog.add(package=open_wallet(name='Seen', **SEEN_FIELDS), is_shared=False)
    async with open_page(manager) as user:
        await user.should_see('Can be seen by any site')
        press(user, 'No profile')
        press_last(user, 'Chosen profiles')
        find_box(user, 'Alpha').set_value(True)
        await user.should_not_see(SEEN_TEXT)
        find_box(user, 'Beta').set_value(True)
        await user.should_see(SEEN_TEXT)


async def test_unseen_extension_is_silent(manager: ProfileManager):
    """Сайты расширения не видят: в окне места нет предупреждения и при всех профилях."""
    async with open_page(manager) as user:
        press(user, 'Every profile')
        await user.should_see('It loads in 3 profiles.')
        await user.should_not_see(SEEN_TEXT)


def make_archive(**fields: object) -> bytes:
    """Файл .zip с расширением и этими полями манифеста."""
    return make_zip({'manifest.json': json.dumps(MANIFEST | fields)})


async def drop_in_library(user: User, content: bytes, page: str):
    """Файл, брошенный в окно «Add extension» страницы."""
    press(user, 'Add extension')
    await user.should_see('Add an extension')
    await drop_file(user, content, page)


@pytest.mark.parametrize('is_visible', [True, False])
async def test_new_extension_warns(manager: ProfileManager, catalog: ExtensionCatalog, is_visible: bool):
    """Новое расширение видно сайтам: окно говорит это и само не ставит его во все профили."""
    fields = SEEN_FIELDS if is_visible else {}
    async with open_page(manager) as user:
        await drop_in_library(user, make_archive(name='Seen', **fields), page='Add Seen 1.2.0?')
        await (user.should_see(SEEN_TEXT) if is_visible else user.should_not_see(SEEN_TEXT))
        press_last(user, 'Add')
        await user.should_see('Seen 1.2.0 added.')
    expected = [] if is_visible else ['Alpha', 'Beta', 'Gamma']
    assert list_users(manager, catalog, 'Seen') == expected


@pytest.mark.parametrize(('names', 'is_warned'), [({'alpha', 'beta'}, True), ({'alpha'}, False)])
async def test_replacement_warns(
    manager: ProfileManager,
    catalog: ExtensionCatalog,
    names: set[str],
    is_warned: bool,
):
    """Прежнюю версию сайты не видели, а новую видят: об этом и о новых правах говорит окно замены."""
    helper = catalog.add(package=open_wallet(name='Helper', permissions=['tabs']), is_shared=False)
    catalog.place(extension=helper, place=ExtensionPlace(profile_ids=tuple(names)))
    archive = make_archive(name='Helper', version='2.0.0', permissions=['tabs', 'history'], **SEEN_FIELDS)
    async with open_page(manager) as user:
        await drop_in_library(user, archive, page='Helper 1.2.0 is in the app already')
        await user.should_see('Version 2.0.0 asks for more: sees the browsing history.')
        await (user.should_see(SEEN_TEXT) if is_warned else user.should_not_see(SEEN_TEXT))


async def test_new_version_waits_for_person(
    shop: FakeStore,
    manager: ProfileManager,
    catalog: ExtensionCatalog,
    wallet: Extension,
):
    """Новая версия просит новые права: страница говорит какие, согласие ставит её."""
    shop.publish('2.1.0', permissions=['proxy'])
    async with open_page(manager) as user:
        press(user, 'Check for updates')
        await user.should_see('Version 2.1.0 asks for more: can change the proxy.')
        assert find_button(user, 'Stay with 2.0.0')
        press(user, 'Allow and update')
        await user.should_see('2.1.0')
        await user.should_not_see('asks for more')
    assert [extension.version for extension in catalog.list_extensions()] == ['1.2.0', '2.1.0']


async def test_refused_version_stays_out(shop: FakeStore, manager: ProfileManager, wallet: Extension):
    """Отказ виден и потом: человек понимает, почему версия прежняя."""
    shop.publish('2.1.0', permissions=['proxy'])
    async with open_page(manager) as user:
        press(user, 'Check for updates')
        await user.should_see('Version 2.1.0 asks for more')
        press(user, 'Stay with 2.0.0')
        await user.should_see('Version 2.1.0 stays out until the store has a newer one.')


async def test_check_installs_new_version(shop: FakeStore, manager: ProfileManager, wallet: Extension):
    """Проверка по кнопке ставит новую версию и называет её, вторая говорит, что нового нет."""
    shop.publish('2.1.0')
    async with open_page(manager) as user:
        press(user, 'Check for updates')
        await user.should_see('Updated: Store Wallet 2.1.0.')
        press(user, 'Check for updates')
        await user.should_see('There are no new versions.')


async def test_open_profile_is_named(
    shop: FakeStore,
    manager: ProfileManager,
    catalog: ExtensionCatalog,
    wallet: Extension,
    monkeypatch: pytest.MonkeyPatch,
):
    """Расширение открыто в браузере: страница говорит, что закрыть, и не пишет «обновлено»."""
    catalog.place(extension=wallet, place=ExtensionPlace(profile_ids=('alpha',)))
    monkeypatch.setattr(ChromeProcess, 'is_running', lambda process: True)
    shop.publish('2.1.0')
    async with open_page(manager) as user:
        press(user, 'Check for updates')
        await user.should_see('Version 2.1.0 is here. Close Alpha to install it.')
        await user.should_not_see('Updated:')


async def test_person_updates_older_extension(
    shop: FakeStore,
    manager: ProfileManager,
    catalog: ExtensionCatalog,
    wallet: Extension,
):
    """Расширение само не обновляется: страница предлагает новую версию одной кнопкой."""
    catalog.change_record(name=wallet.name, changes={'updates_itself': False})
    shop.publish('2.1.0')
    async with open_page(manager) as user:
        press(user, 'Check for updates')
        await user.should_see('Version 2.1.0 is out.')
        press(user, 'Update')
        await wait_for(lambda: [e.version for e in catalog.list_extensions()] == ['1.2.0', '2.1.0'])
        await user.should_not_see('Version 2.1.0 is out.')


async def test_gone_from_store_is_said(shop: FakeStore, manager: ProfileManager, wallet: Extension):
    """Магазин убрал расширение: страница предупреждает."""
    shop.status = 'error-unknownApplication'
    async with open_page(manager) as user:
        press(user, 'Check for updates')
        await user.should_see('The Chrome Web Store does not have it any more.')


async def test_updates_are_switched(manager: ProfileManager, catalog: ExtensionCatalog, wallet: Extension):
    """Меню выключает обновления и включает их снова, следующая проверка приходит сразу."""
    catalog.change_record(name=wallet.name, changes={'checked_at': utc_now() - timedelta(hours=1)})
    async with open_page(manager) as user:
        pick_menu(user, 'Stop updating by itself')
        await wait_for(lambda: not catalog.find_record(wallet.name).updates_itself)
        assert manager.extension_updater.is_due()
        await user.should_see('Update by itself')


@pytest.mark.parametrize('has_own', [False, True])
async def test_shelf_adds_known(
    shop: FakeStore,
    manager: ProfileManager,
    catalog: ExtensionCatalog,
    monkeypatch: pytest.MonkeyPatch,
    has_own: bool,
):
    """Полка стоит на пустой странице, а когда свои есть, за «Add extension». Расширение спрашивает права и с неё уходит."""
    entry = EXTENSION_SHELF[0]._replace(extension_id=EXTENSION_ID, title='Known Wallet')
    monkeypatch.setattr('antidetect.gui.extension_shelf.EXTENSION_SHELF', (entry,))
    if not has_own:
        shutil.rmtree(manager.store.extensions_path / 'ads')
    async with open_page(manager) as user:
        if has_own:
            await user.should_see('Ads')
            await user.should_not_see('Known Wallet')
            press(user, 'Add extension')
        await user.should_see('Known Wallet')
        press(user, 'Add')
        await user.should_see('Add Store Wallet 2.0.0?')
        press_last(user, 'Add')
        await user.should_see('Store Wallet 2.0.0 added.')
        await user.should_not_see('Known Wallet')
    [wallet] = [extension for extension in catalog.list_extensions() if extension.title == 'Store Wallet']
    assert wallet.is_shared
    assert catalog.find_record(wallet.name).updates_itself
    assert not manager.extension_updater.is_due()


@pytest.mark.parametrize(('kind', 'picks', 'expected'), [
    ('Every profile', [], ['Alpha', 'Beta', 'Gamma']),
    ('By tag', ['shop'], ['Alpha', 'Beta']),
    ('Chosen profiles', ['Gamma'], ['Gamma']),
    ('No profile', [], []),
])
async def test_place_is_chosen_with_adding(
    manager: ProfileManager,
    catalog: ExtensionCatalog,
    kind: str,
    picks: list[str],
    expected: list[str],
):
    """Профили выбирают до «Add», в том же окне: второго окна после него нет."""
    async with open_page(manager) as user:
        await drop_in_library(user, make_archive(name='Helper'), page='Add Helper 1.2.0?')
        press_last(user, kind)
        for title in picks:
            find_box(user, title).set_value(True)
        noun = 'profile' if len(expected) == 1 else 'profiles'
        await user.should_see(f'It loads in {len(expected)} {noun}.')
        press_last(user, 'Add')
        await user.should_see('Helper 1.2.0 added.')
        await user.should_not_see('Where Helper loads')
    assert list_users(manager, catalog, 'Helper') == expected


async def test_visible_extension_shows_profiles_at_once(manager: ProfileManager, catalog: ExtensionCatalog):
    """Расширение, которое видят сайты: список профилей открыт сразу, ни один не отмечен."""
    async with open_page(manager) as user:
        await drop_in_library(user, make_archive(name='Seen', **SEEN_FIELDS), page='Add Seen 1.2.0?')
        assert not any(box.value for box in user.find(ui.checkbox).elements)
        find_box(user, 'Beta').set_value(True)
        await user.should_see('It loads in 1 profile.')
        press_last(user, 'Add')
        await user.should_see('Seen 1.2.0 added.')
    assert list_users(manager, catalog, 'Seen') == ['Beta']


@pytest.mark.parametrize(('permissions', 'expected'), [
    (('storage', 'alarms'), []),
    (('cookies', '<all_urls>'), ['Reads and changes every page', 'Reads and changes cookies']),
    (('https://*.shop.example/*', 'http://*.shop.example/*'), ['Reads and changes shop.example']),
    (('https://a.example/cart/*', 'proxy'), ['Reads and changes a.example/cart', 'Can change the proxy']),
    (('https://a.example/*', 'https://*/*'), ['Reads and changes every page']),
])
def test_rights_in_words(permissions: tuple[str, ...], expected: list[str]):
    """Права словами человека: сайт вместо шаблона, без повторов и без прав, которые ничего не дают."""
    assert ExtensionFace.list_rights(permissions) == expected


def test_shelf_has_right_ids():
    """Опечатка в id привела бы к чужому расширению: каждый id верной формы и без повторов."""
    ids = [entry.extension_id for entry in EXTENSION_SHELF]
    assert len(set(ids)) == len(ids)
    assert all(WebStore.find_extension_id(extension_id) == extension_id for extension_id in ids)


@pytest.mark.parametrize(('picked_id', 'text'), [
    (EXTENSION_ID, 'Add Store Wallet 2.0.0?'),
    (None, 'Choose a .zip or .crx file…'),
])
async def test_extension_from_store_window(
    shop: FakeStore,
    manager: ProfileManager,
    monkeypatch: pytest.MonkeyPatch,
    picked_id: str | None,
    text: str,
):
    """Человек нажал «Add to Chrome» в окне магазина: приложение берёт это расширение. Закрыл окно: выбор снова на месте."""
    is_picked = asyncio.Event()

    async def pick(_window, is_wanted) -> str | None:
        await is_picked.wait()
        assert is_wanted()

        return picked_id

    monkeypatch.setattr(web_store_window.WebStoreWindow, 'pick', pick)
    async with open_page(manager) as user:
        press(user, 'Add extension')
        press(user, 'Open the Chrome Web Store')
        await user.should_see('Waiting for the store window')
        is_picked.set()
        await user.should_see(text)


async def test_page_follows_changes(manager: ProfileManager, catalog: ExtensionCatalog):
    """Расширение из редактора видно сразу, а папка, положенная руками, при открытии страницы."""
    state = GuiState(manager)
    shell = GuiShell(state=state, api_port=8188, api_token=None)
    async with user_simulation(root=shell.render) as user:
        await user.open('/')
        make_patient(user)
        shell._open_page('extensions')
        catalog.add(package=open_wallet(), is_shared=False)
        state.mark_changed()
        await user.should_see('Sample Wallet')
        shell._open_page('profiles')
        make_folder(manager.store.extensions_path / 'notes', MANIFEST | {'name': 'Notes'})
        shell._open_page('extensions')
        await user.should_see('Notes')


async def test_slow_deletion_leaves_window_free(manager: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """Удаление ждёт сценарий, который ставит расширение: окно отвечает, а второе «Delete» ничего не удаляет второй раз."""
    is_free = threading.Event()
    asked: list[str] = []

    def delete_slowly(_catalog: ExtensionCatalog, extension: Extension):
        asked.append(extension.name)
        is_free.wait(5)

    monkeypatch.setattr(ExtensionCatalog, 'delete', delete_slowly)
    async with open_page(manager) as user:
        for _ in range(2):
            pick_menu(user, 'Delete…')
            await user.should_see('Delete Ads?')
            press_last(user, 'Delete')
            await wait_for(lambda: asked)
        await asyncio.sleep(0.05)
        is_free.set()
        await user.should_see('Ads deleted.')
    assert asked == ['ads']


async def test_deletion_asks_first(manager: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """Удаление спрашивает, называет профили и не трогает расширение открытого профиля."""
    path = manager.store.extensions_path / 'ads'
    async with open_page(manager) as user:
        pick_menu(user, 'Delete…')
        await user.should_see('Delete Ads?')
        await user.should_see('It loads in Alpha, Beta, Gamma.')
        with monkeypatch.context() as patch:
            patch.setattr(ChromeProcess, 'is_running', lambda process: True)
            press_last(user, 'Delete')
            await user.should_see('Close Alpha, Beta, Gamma first: Ads is loaded there.')
        assert path.exists()
        pick_menu(user, 'Delete…')
        press_last(user, 'Delete')
        await user.should_see('Ads deleted.')
    await wait_until(lambda: not path.exists(), 'Папка расширения не удалена')
