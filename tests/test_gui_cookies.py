"""Окно «Cookies…»: что человек видит до выгрузки и импорта, чем они кончаются и что бывает, если окно закрыть."""

import asyncio
import json
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path

import pytest
from nicegui import ui
from nicegui.testing import User, UserInteraction
from nicegui.testing.user_simulation import user_simulation
from patchright.async_api import Error as PlaywrightError

from antidetect.cookie_jar import CookieJar
from antidetect.gui.constants import (
    COOKIE_FILE_SIZE_ERROR,
    COOKIE_SITE_ERROR,
    COOKIES_READ_TEXT,
    COOKIES_SECRET_TEXT,
    MOVED_LOGIN_TEXT,
    RELOAD_TABS_TEXT,
)
from antidetect.gui.cookies import CookieExport, CookiesDialog
from antidetect.gui.launch import ProfileStarter
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Toast
from antidetect.manager import ProfileManager
from antidetect.structures import (
    CookieFormat,
    Profile,
    ProfileCookies,
    ProfileStatus,
)
from tests.cookie_browser import (
    OLD_FILE,
    SECRET,
    FakeBrowser,
    fake_launches,
    make_cookie,
    read_file,
    write_cookies,
)

NEW_LOGIN = json.dumps([
    {'name': 'sid', 'value': 'new', 'domain': '.shop.example', 'expirationDate': time.time() + 1000},
])


@pytest.fixture
def browser(monkeypatch: pytest.MonkeyPatch) -> FakeBrowser:
    """Подставной браузер вместо настоящего при каждом запуске."""
    return fake_launches(monkeypatch)


@pytest.fixture
def manager(tmp_path: Path, browser: FakeBrowser) -> ProfileManager:
    """Менеджер с профилем Shop без прокси, который ещё не запускали."""
    profile_manager = ProfileManager(tmp_path)
    profile_manager.store.save_profile(Profile(profile_id='shop', name='Shop'))
    profile_manager.cookie_jar.lock_wait_s = 0.05

    return profile_manager


@pytest.fixture
def folder(manager: ProfileManager) -> Path:
    """Папка браузера с тремя cookies двух сайтов."""
    browser_path = manager.store.determine_browser_path(manager.store.get_profile('shop'))
    write_cookies(browser_path / OLD_FILE, [
        make_cookie('sid', '.shop.example'),
        make_cookie('cart', 'pay.shop.example'),
        make_cookie('box', 'mail.example'),
    ])

    return browser_path


@pytest.fixture
def toasts(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Сообщения, которые увидел человек."""
    texts: list[str] = []
    monkeypatch.setattr(Toast, 'show', texts.append)
    monkeypatch.setattr(Toast, 'error', texts.append)

    return texts


async def wait_for(is_ready: Callable[[], bool]):
    """Дождаться условия, а не паузы: машина сборки бывает медленной."""
    async with asyncio.timeout(10):
        while not is_ready():
            await asyncio.sleep(0.01)


def make_patient(user: User) -> User:
    """Ждать текста на странице до 5 секунд вместо 0,3: занятая машина открывает окно дольше."""
    user.should_see = partial(user.should_see, retries=50)
    user.should_not_see = partial(user.should_not_see, retries=50)

    return user


@asynccontextmanager
async def open_window(manager: ProfileManager) -> AsyncIterator[User]:
    """Окно профиля Shop, открытое нажатием, как из меню строки."""
    state = GuiState(manager)

    async def show():
        profile = manager.store.get_profile('shop')
        await CookiesDialog(state=state, starter=ProfileStarter(state), profile=profile).show()

    async with user_simulation(lambda: ui.button('Open', on_click=show)) as user:
        await user.open('/')
        user.find('Open').click()
        yield make_patient(user)


def find_one(user: User, kind: type[ui.element]) -> ui.element:
    """Единственный элемент этого вида."""
    [element] = user.find(kind).elements

    return element


def find_button(user: User, title: str) -> ui.button:
    """Кнопка с этой надписью."""
    [button] = [element for element in user.find(ui.button).elements if element.text == title]

    return button


def press_button(user: User, title: str):
    """Нажать кнопку с этой надписью, а не первый элемент, где есть это слово."""
    UserInteraction(user=user, elements={find_button(user, title)}, target=None).click()


async def give_file(user: User, content: bytes):
    """Брошенный или выбранный файл."""
    await find_one(user, ui.upload).handle_uploads([
        ui.upload.SmallFileUpload('cookies.txt', 'text/plain', content),
    ])


@pytest.mark.usefixtures('folder')
async def test_export_of_one_site_in_other_format(manager: ProfileManager):
    """Выбраны сайт и формат: в счёте, в кнопке Copy и в файле одно и то же, предупреждение про вход на месте."""
    async with open_window(manager) as user:
        await user.should_see('3 cookies of 2 sites')
        await user.should_see(COOKIES_SECRET_TEXT)
        assert len(json.loads(find_button(user, 'Copy').props['data-copy'])) == 3
        user.find('cookies.txt').click()
        find_one(user, ui.select).set_value('shop.example')
        await user.should_see('2 cookies of shop.example')
        copied = find_button(user, 'Copy').props['data-copy']
        assert [line.split('\t')[5] for line in copied.splitlines() if SECRET in line] == ['sid', 'cart']
        user.find('Download').click()
        assert (await user.download.next()).text == copied


@pytest.mark.usefixtures('folder')
async def test_no_export_for_typed_wrong_site(manager: ProfileManager):
    """Пока сайт набирают, копировать нечего, а у сайта, которого нет в профиле, выключены обе кнопки: чужие входы не уйдут."""
    async with open_window(manager) as user:
        await user.should_see('3 cookies of 2 sites')
        picker = user.find(ui.select)
        picker.trigger('input', 'bank')
        await wait_for(lambda: 'data-copy' not in find_button(user, 'Copy').props)
        picker.trigger('focusout', 'bank')
        await user.should_see(COOKIE_SITE_ERROR)
        assert not find_button(user, 'Copy').enabled
        assert not find_button(user, 'Download').enabled
        picker.trigger('input', 'mail')
        picker.trigger('focusout', 'mail')
        await user.should_see('1 cookie of mail.example')
        assert find_button(user, 'Copy').enabled
        assert 'box' in find_button(user, 'Copy').props['data-copy']


@pytest.mark.parametrize(
    ('name', 'site', 'cookie_format', 'file_name'),
    [
        ('Shop DE', '', CookieFormat.JSON, 'shop-de-cookies.json'),
        ('Shop DE', 'mail.example', CookieFormat.PLAYWRIGHT, 'shop-de-mail.example.json'),
        ('../<b>Кафе</b> №1', '', CookieFormat.NETSCAPE, 'b-кафе-b-1-cookies.txt'),
        ('№', '', CookieFormat.JSON, 'profile-cookies.json'),
    ],
)
def test_name_of_file(name: str, site: str, cookie_format: CookieFormat, file_name: str):
    """Имя файла говорит, чей это вход, и годится для любой системы."""
    export = CookieExport(
        profile=Profile(name=name),
        read_cookies=ProfileCookies(cookies=[], bound_sites=[]),
        dialog=None,
    )
    export.site = site
    export.cookie_format = cookie_format
    assert export._generate_file_name() == file_name


async def test_import_tells_changes_before_it(manager: ProfileManager, folder: Path):
    """До импорта видно, сколько cookies, что уже есть у профиля и чей IP увидят сайты, и лишь потом они в профиле."""
    async with open_window(manager) as user:
        await user.should_see('Import')
        user.find('Import').click()
        user.find(ui.textarea).type(NEW_LOGIN)
        await user.should_see('JSON: 1 cookie of shop.example')
        await user.should_see('Shop has cookies of shop.example already.')
        await user.should_see('Shop has no proxy: sites will see this login from the IP of this computer.')
        assert read_file(folder / OLD_FILE)['sid'] == SECRET
        user.find('Import 1 cookie').click()
        await user.should_see('1 cookie saved in Shop')
        await user.should_see('Start')
        await user.should_not_see(RELOAD_TABS_TEXT)
    assert read_file(folder / OLD_FILE) == {'sid': 'new', 'cart': SECRET, 'box': SECRET}


async def test_switch_deletes_old_cookies_of_sites(manager: ProfileManager, folder: Path):
    """Старые cookies этих сайтов удаляет только включённый переключатель, другие сайты остаются."""
    async with open_window(manager) as user:
        await user.should_see('Import')
        user.find('Import').click()
        user.find(ui.textarea).type(NEW_LOGIN)
        await user.should_see('Delete the old cookies of these sites first')
        user.find(ui.switch).click()
        user.find('Import 1 cookie').click()
        await user.should_see('1 cookie saved in Shop')
    assert read_file(folder / OLD_FILE) == {'sid': 'new', 'box': SECRET}


async def test_new_profile_begins_with_import(manager: ProfileManager):
    """В профиле без cookies сразу поле для вставки, за прокси вместо предупреждения совет про страну."""
    store = manager.store
    [entry] = store.add_proxies(proxies=[store.parser.parse('203.0.113.7:1080')], tags=[])
    store.update_profile(profile_id='shop', changes={'proxy_id': entry.proxy_id})
    async with open_window(manager) as user:
        await user.should_see(ui.textarea)
        user.find(ui.textarea).type(NEW_LOGIN)
        await user.should_see(MOVED_LOGIN_TEXT)
        await user.should_not_see('has no proxy')
        await user.should_not_see('Delete the old cookies')
        user.find('Export').click()
        await user.should_see('No cookies yet.')


async def test_wrong_text_says_why_at_field(manager: ProfileManager):
    """Причина стоит у поля и уходит вместе с текстом, годный текст открывает сводку, из неё можно вернуться."""
    async with open_window(manager) as user:
        await user.should_see(ui.textarea)
        area = find_one(user, ui.textarea)
        area.set_value('Cookie: sid=1')
        assert area.error.startswith('This is a Cookie header')
        area.set_value('')
        assert area.error is None
        area.set_value('[{"name": "a", "value": "1", "domain": "a.example", "expirationDate": 5}]')
        await user.should_see('None of these cookies can be saved.')
        await user.should_see('It has expired: a of a.example')
        await user.should_not_see('Import 1 cookie')
        user.find('Change').click()
        await user.should_see(ui.textarea)


@pytest.mark.usefixtures('folder')
async def test_file_opens_import(manager: ProfileManager):
    """Файл, брошенный на выгрузку, открывает импорт, а негодный и слишком большой объяснены у поля."""
    async with open_window(manager) as user:
        await user.should_see('3 cookies of 2 sites')
        await give_file(user=user, content=NEW_LOGIN.encode('utf-16'))
        await user.should_see('JSON: 1 cookie of shop.example')
        await give_file(user=user, content=b'PK\x03\x04\xff\xfe')
        await user.should_see(ui.textarea)
        assert find_one(user, ui.textarea).error.startswith('This file is not a text in UTF-8.')
        user.find(ui.upload).trigger('rejected')
        await wait_for(lambda: find_one(user, ui.textarea).error == COOKIE_FILE_SIZE_ERROR)


async def test_one_of_two_dropped_files_named(manager: ProfileManager, toasts: list[str]):
    """Бросили два файла: окно берёт первый и говорит об этом. Бросили папку: говорит, что нужен файл."""
    async with open_window(manager) as user:
        await user.should_see(ui.textarea)
        user.find(ui.dialog).trigger('drop', 'one.json')
        assert toasts == ['One file at a time: one.json is taken.']
        user.find(ui.dialog).trigger('drop', '')
        await user.should_see(ui.textarea)
        assert find_one(user, ui.textarea).error == 'This is a folder: drop the file with the cookies.'


async def test_open_browser_keeps_its_window(manager: ProfileManager, browser: FakeBrowser):
    """Профиль открыт: cookies уходят в его браузер без второго запуска, вкладки надо обновить."""
    state = manager.determine_state('shop')
    state.session = browser.open_session()
    state.status = ProfileStatus.RUNNING
    async with open_window(manager) as user:
        await user.should_see(ui.textarea)
        user.find(ui.textarea).type(NEW_LOGIN)
        user.find('Import 1 cookie').click()
        await user.should_see(RELOAD_TABS_TEXT)
        await user.should_not_see('Start')
    assert not browser.launches
    assert [cookie['value'] for cookie in browser.cookies] == ['new']


@pytest.mark.usefixtures('folder')
async def test_closed_window_stops_reading(manager: ProfileManager, browser: FakeBrowser, toasts: list[str]):
    """Окно закрыли во время чтения: ждать нечего, копии cookies на диске нет."""
    browser.gate.clear()
    async with open_window(manager) as user:
        await user.should_see('Reading the cookies of Shop…')
        await user.should_see(COOKIES_READ_TEXT)
        await wait_for(lambda: bool(browser.launches))
        user.find('Cancel').click()
        user.find(ui.dialog).trigger('hide')
        await wait_for(lambda: not list(manager.store.profiles_path.glob('*/cookies-copy')))
        await user.should_not_see(ui.dialog)
    assert not toasts


@pytest.mark.parametrize(
    ('failure', 'text'),
    [
        (None, '1 cookie saved in Shop.'),
        (PlaywrightError('Browser has crashed'), 'The cookies were not saved in Shop. Browser has crashed.'),
    ],
)
async def test_closed_window_does_not_stop_import(
    manager: ProfileManager,
    browser: FakeBrowser,
    toasts: list[str],
    failure: PlaywrightError | None,
    text: str,
):
    """Окно закрыли во время импорта: он доходит до конца, итог приходит сообщением."""
    async with open_window(manager) as user:
        await user.should_see(ui.textarea)
        user.find(ui.textarea).type(NEW_LOGIN)
        browser.gate.clear()
        browser.failure = failure
        user.find('Import 1 cookie').click()
        await user.should_see('Importing into Shop…')
        find_one(user, ui.dialog).close()
        user.find(ui.dialog).trigger('hide')
        await user.should_not_see(ui.dialog)
        browser.gate.set()
        await wait_for(lambda: bool(toasts))
    assert toasts == [text]


async def test_failed_import_can_be_repeated(manager: ProfileManager, browser: FakeBrowser, folder: Path):
    """Браузер не запустился: причина, прежние cookies целы, «Try again» пробует тот же файл."""
    async with open_window(manager) as user:
        await user.should_see('Import')
        user.find('Import').click()
        user.find(ui.textarea).type(NEW_LOGIN)
        browser.failure = PlaywrightError('Browser has crashed')
        user.find('Import 1 cookie').click()
        await user.should_see('Browser has crashed. Shop keeps the cookies it had.')
        assert read_file(folder / OLD_FILE)['sid'] == SECRET
        browser.failure = None
        user.find('Try again').click()
        await user.should_see('1 cookie saved in Shop')
    assert read_file(folder / OLD_FILE)['sid'] == 'new'


@pytest.mark.parametrize(
    ('error', 'text'),
    [
        (
            Exception('Connection closed while reading from the driver'),
            'An error that the app does not know: Connection closed while reading from the driver. Logs under Help has its details.',
        ),
        (RuntimeError(), 'An error that the app does not know: RuntimeError. Logs under Help has its details.'),
        (OSError(28, 'No space left on device'), 'The disk is full, free some space.'),
    ],
    ids=['text', 'no text', 'disk'],
)
async def test_unknown_error_is_shown(manager: ProfileManager, browser: FakeBrowser, folder: Path, error: Exception, text: str):
    """Ошибка, которой никто не ждал: и чтение, и запись говорят о ней и дают повторить, а не крутят колесо вечно."""
    browser.failure = error
    async with open_window(manager) as user:
        await user.should_see('The cookies were not read')
        await user.should_see(text)
        browser.failure = None
        user.find('Try again').click()
        await user.should_see('Import')
        user.find('Import').click()
        user.find(ui.textarea).type(NEW_LOGIN)
        browser.failure = error
        user.find('Import 1 cookie').click()
        await user.should_see('The cookies were not saved in Shop')
        await user.should_see(text)
        browser.failure = None
        user.find('Try again').click()
        await user.should_see('1 cookie saved in Shop')
    assert read_file(folder / OLD_FILE)['sid'] == 'new'


async def test_lost_cookies_are_named(manager: ProfileManager, browser: FakeBrowser):
    """Браузер молча не сохранил cookie: она названа с причиной, а не посчитана сохранённой."""
    browser.lost_names = {'big'}
    async with open_window(manager) as user:
        await user.should_see(ui.textarea)
        user.find(ui.textarea).type(json.dumps([make_cookie('sid'), make_cookie('big')]))
        user.find('Import 2 cookies').click()
        await user.should_see('1 cookie saved in Shop')
        user.find('Not kept: 1').click()
        await user.should_see('big of shop.example')


@pytest.mark.usefixtures('folder')
async def test_foreign_cookies_close_import(manager: ProfileManager, browser: FakeBrowser):
    """Часть cookies браузер прочитать не может: импорт стёр бы их навсегда, вместо поля причина и что сделать."""
    browser.foreign_domains = {'mail.example'}
    problem = CookieJar.describe_unreadable(profile=manager.store.get_profile('shop'), count=1)
    async with open_window(manager) as user:
        await user.should_see(problem)
        user.find('Import').click()
        await user.should_see('Start it once, then import again.')
        await user.should_not_see(ui.textarea)
        await give_file(user=user, content=NEW_LOGIN.encode())
        await user.should_see('Start it once, then import again.')


async def test_deleted_profile_closes_window(manager: ProfileManager, toasts: list[str]):
    """Профиль удалили в другой вкладке: окно закрывается и говорит об этом."""
    async with open_window(manager) as user:
        await user.should_see(ui.textarea)
        user.find(ui.textarea).type(NEW_LOGIN)
        manager.store.delete_profile('shop')
        user.find('Import 1 cookie').click()
        await wait_for(lambda: bool(toasts))
        assert not find_one(user, ui.dialog).value
    assert toasts == ['Shop was deleted.']
