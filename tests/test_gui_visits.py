"""Окно «Import browsing history…»: откуда берётся история, что человек видит до импорта и чем он кончается."""
import asyncio
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from nicegui import ui
from nicegui.testing import User, UserInteraction
from nicegui.testing.user_simulation import user_simulation
from patchright.async_api import Error as PlaywrightError

from antidetect.constants import TYPED_VISIT, VISIT_FOLDER_TEXT, VISITS_FILE
from antidetect.gui.constants import (
    VISIT_FILE_LOST_ERROR,
    VISIT_FILE_SIZE_ERROR,
    VISITS_HINT,
    VISITS_OPEN_TEXT,
)
from antidetect.gui.launch import ProfileStarter
from antidetect.gui.state import GuiState
from antidetect.gui.visits import VisitsDialog
from antidetect.gui.widgets import Toast
from antidetect.history_finder import HistoryFinder
from antidetect.manager import ProfileManager
from antidetect.structures import (
    FoundHistory,
    Profile,
    ProfileCookies,
    ProfileStatus,
)
from antidetect.visit_files import VisitFileParser
from tests.cookie_browser import make_cookie
from tests.test_manager import make_session
from tests.visit_browser import (
    FakeHistoryBrowser,
    ago_us,
    count_visits,
    fake_history_launches,
    make_visit,
    read_pages,
    write_chrome,
)


@pytest.fixture
def browser(monkeypatch: pytest.MonkeyPatch) -> FakeHistoryBrowser:
    """Подставной браузер вместо настоящего при каждом запуске."""
    return fake_history_launches(monkeypatch)


@pytest.fixture
def manager(tmp_path: Path, browser: FakeHistoryBrowser) -> ProfileManager:
    """Менеджер с профилем Shop, у которого файл истории уже есть, но пустой."""
    profile_manager = ProfileManager(tmp_path / 'data')
    profile = profile_manager.store.save_profile(Profile(profile_id='shop', name='Shop'))
    write_chrome(profile_manager.store.determine_browser_path(profile) / VISITS_FILE, [])

    return profile_manager


@pytest.fixture
def pages_path(manager: ProfileManager) -> Path:
    """Файл истории профиля."""
    return manager.store.determine_browser_path(manager.store.get_profile('shop')) / VISITS_FILE


@pytest.fixture(autouse=True)
def found(monkeypatch: pytest.MonkeyPatch) -> list[FoundHistory]:
    """Браузеры этого компьютера: пока ни одного, настоящие тест не читает."""
    histories: list[FoundHistory] = []
    monkeypatch.setattr(HistoryFinder, 'find_all', lambda _: histories)

    return histories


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


@asynccontextmanager
async def open_window(manager: ProfileManager, is_local: bool = True) -> AsyncIterator[User]:
    """Окно профиля Shop, открытое нажатием, как из меню строки."""
    state = GuiState(manager)
    state.is_local = is_local

    def show():
        profile = manager.store.get_profile('shop')
        VisitsDialog(state=state, starter=ProfileStarter(state), profile=profile).show()

    async with user_simulation(lambda: ui.button('Open', on_click=show)) as user:
        await user.open('/')
        user.find('Open').click()
        yield user


def find_one(user: User, kind: type[ui.element]) -> ui.element:
    """Единственный элемент этого вида."""
    [element] = user.find(kind).elements

    return element


def press_button(user: User, title: str):
    """Нажать кнопку с этой надписью, а не первый элемент, где есть это слово."""
    [button] = [element for element in user.find(ui.button).elements if element.text == title]
    UserInteraction(user=user, elements={button}, target=None).click()


async def give_file(user: User, content: bytes, name: str = 'History.json'):
    """Брошенный или выбранный файл."""
    await find_one(user, ui.upload).handle_uploads([
        ui.upload.SmallFileUpload(name, 'application/octet-stream', content),
    ])


def make_takeout(*urls: str) -> bytes:
    """Выгрузка Google Takeout: вчерашние посещения этих страниц."""
    pages = [{'url': url, 'title': url, 'time_usec': ago_us(1.0) + number} for number, url in enumerate(urls)]

    return json.dumps({'Browser History': pages}).encode()


async def test_browser_of_this_computer(manager: ProfileManager, found: list[FoundHistory], tmp_path: Path, pages_path: Path):
    """Браузер выбран из списка: до импорта видно, сколько страниц каких сайтов, и лишь потом они в профиле."""
    write_chrome(tmp_path / 'History', [
        make_visit('https://www.video.example/watch', 'Video', days=2.0, transition=TYPED_VISIT),
        make_visit('https://www.video.example/watch', 'Video', days=1.0),
        make_visit('https://shop.example/', 'Shop'),
        make_visit('https://old.example/', days=95.0),
        make_visit('chrome://settings/'),
    ])
    found += [
        FoundHistory(browser='Google Chrome', person='Ann', path=tmp_path / 'History'),
        FoundHistory(browser='Google Chrome', person='Work', path=tmp_path / 'nothing'),
        FoundHistory(browser='Firefox', person='default-release', path=tmp_path / 'nothing'),
    ]
    async with open_window(manager) as user:
        await user.should_see('Import browsing history into Shop')
        await user.should_see(VISITS_HINT)
        choice = find_one(user, ui.select)
        assert choice.options == {0: 'Google Chrome, Ann', 1: 'Google Chrome, Work', 2: 'Firefox'}
        choice.set_value(0)
        await user.should_see('Google Chrome, Ann: 3 visits of 2 pages')
        await user.should_see('video.example 2 · shop.example 1')
        await user.should_see('Left out: 1 older than 90 days. The browser keeps nothing older.')
        await user.should_see('Left out: 1 without a web address or a right time.')
        assert not count_visits(pages_path)
        press_button(user, 'Import 3 visits')
        await user.should_see('3 visits saved in Shop')
        await user.should_see('Start')
    assert read_pages(pages_path) == {
        'https://www.video.example/watch': ('Video', 2, 1),
        'https://shop.example/': ('Shop', 1, 0),
    }


async def test_file_and_way_back(manager: ProfileManager, pages_path: Path):
    """Файл вместо браузера: «Change» возвращает к выбору, повторный импорт говорит, что всё уже есть."""
    content = make_takeout(*(f'https://site{number}.example/' for number in range(5)))
    async with open_window(manager) as user:
        await user.should_see(ui.upload)
        await user.should_not_see(ui.select)
        await give_file(user, content)
        await user.should_see('History.json: 5 visits of 5 pages')
        await user.should_see('site0.example 1 · site1.example 1 · site2.example 1 · 2 more')
        press_button(user, 'Change')
        await user.should_see('Choose a file…')
        for text in ('5 visits saved in Shop', 'Already there: 5 visits.'):
            await give_file(user, content)
            await user.should_see('Import 5 visits')
            press_button(user, 'Import 5 visits')
            await user.should_see(text)
            press_button(user, 'Close')
            user.find(ui.dialog).trigger('hide')
            user.find('Open').click()
            await user.should_see('Import browsing history into Shop')
    assert count_visits(pages_path) == 5


async def test_history_without_pages(manager: ProfileManager):
    """В файле только старое: импортировать нечего, кнопки импорта нет."""
    async with open_window(manager) as user:
        await user.should_see(ui.upload)
        await give_file(user, json.dumps({'Browser History': [{'url': 'https://a.example/', 'time_usec': ago_us(200.0)}]}).encode())
        await user.should_see('History.json: nothing to import.')
        await user.should_see('Left out: 1 older than 90 days.')
        assert {button.text for button in user.find(ui.button).elements} == {'Open', 'Change', 'Cancel'}


async def test_wrong_file_says_why(manager: ProfileManager, toasts: list[str]):
    """Причина стоит у выбора: чужой файл, слишком большой, папка. Из двух брошенных файлов взят первый."""
    async with open_window(manager) as user:
        await user.should_see(ui.upload)
        await give_file(user, b'PK\x03\x04', name='takeout.zip')
        await user.should_see('takeout.zip: This archive does not open.')
        await give_file(user, b'sid=1', name='cookies.txt')
        await user.should_see('cookies.txt: There is no browsing history in this file.')
        await user.should_not_see('takeout.zip')
        user.find(ui.upload).trigger('rejected')
        await user.should_see(VISIT_FILE_SIZE_ERROR)
        user.find(ui.upload).trigger('failed')
        await user.should_see(VISIT_FILE_LOST_ERROR)
        user.find(ui.dialog).trigger('drop', '')
        await user.should_see(VISIT_FOLDER_TEXT)
        user.find(ui.dialog).trigger('drop', 'one.json')
    assert toasts == ['One file at a time: one.json is taken.']


async def test_reading_that_breaks(manager: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """Сбой, которого приложение не знает: окно говорит о нём и снова даёт выбрать файл, а не молчит."""
    monkeypatch.setattr(VisitFileParser, 'parse_file', Mock(side_effect=RuntimeError('broken pipe')))
    async with open_window(manager) as user:
        await user.should_see(ui.upload)
        await give_file(user, b'{}')
        await user.should_see('History.json: An error that the app does not know: broken pipe. Logs under Help has its details.')
        await user.should_see('Choose a file…')


@pytest.mark.parametrize('is_whole', [True, False])
async def test_file_from_slow_computer(manager: ProfileManager, is_whole: bool):
    """Файл идёт по медленной сети: это видно, а оборванный не оставляет колесо крутиться вечно."""
    is_shown = asyncio.Event()

    async def send() -> AsyncIterator[bytes]:
        yield b'--part\r\nContent-Disposition: form-data; name="file"; filename="History.json"\r\n\r\n'
        await is_shown.wait()
        yield make_takeout('https://shop.example/') + b'\r\n--part--\r\n'

    async with open_window(manager) as user:
        await user.should_see(ui.upload)
        sending = asyncio.create_task(user.http_client.post(
            find_one(user, ui.upload).props['url'],
            content=send(),
            headers={'Content-Type': 'multipart/form-data; boundary=part'},
        ))
        await user.should_see('Uploading the file…')
        if is_whole:
            is_shown.set()
            assert (await sending).status_code == 200
            await user.should_see('History.json: 1 visit of 1 page')
        else:
            sending.cancel()
            user.find(ui.upload).trigger('failed')
            await user.should_see(VISIT_FILE_LOST_ERROR)
        await user.should_not_see('Uploading the file…')


async def test_browser_history_that_went_away(manager: ProfileManager, found: list[FoundHistory], tmp_path: Path):
    """Пока окно было открыто, браузер удалили: причина с папкой вместо внутренней ошибки."""
    found.append(FoundHistory(browser='Firefox', person='default', path=tmp_path / 'gone' / 'places.sqlite'))
    async with open_window(manager) as user:
        await user.should_see(ui.select)
        find_one(user, ui.select).set_value(0)
        await user.should_see(f'Firefox: No such file or directory: {tmp_path / "gone"}')


async def test_page_of_other_computer(manager: ProfileManager, found: list[FoundHistory], tmp_path: Path):
    """Окно открыто с другого компьютера: браузеров сервера в нём нет, только файл."""
    found.append(FoundHistory(browser='Firefox', person='default', path=tmp_path / 'places.sqlite'))
    async with open_window(manager, is_local=False) as user:
        await user.should_see('Choose a file…')
        await user.should_not_see('This computer')


async def test_open_profile_is_closed_first(manager: ProfileManager, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Профиль открыт: вместо выбора вопрос, после закрытия браузера выбор на месте."""
    state = manager.determine_state('shop')
    state.session = make_session(tmp_path, manager.store.get_profile('shop'), pages=[], headless=False)
    state.status = ProfileStatus.RUNNING

    async def stop(profile_id: str):
        state.session = None
        state.status = ProfileStatus.STOPPED

    monkeypatch.setattr(manager, 'stop', stop)
    async with open_window(manager) as user:
        await user.should_see('Shop is open')
        await user.should_see(VISITS_OPEN_TEXT)
        await user.should_not_see('Choose a file…')
        press_button(user, 'Stop the browser')
        await user.should_see('Import browsing history into Shop')
        await user.should_see('Choose a file…')


async def test_failed_import_can_be_repeated(manager: ProfileManager, browser: FakeHistoryBrowser, pages_path: Path):
    """Первый файл истории не получился: причина и «Try again» с тем же файлом."""
    pages_path.unlink()
    browser.failure = PlaywrightError('Browser has crashed')
    async with open_window(manager) as user:
        await user.should_see(ui.upload)
        await give_file(user, make_takeout('https://shop.example/'))
        await user.should_see('Import 1 visit')
        press_button(user, 'Import 1 visit')
        await user.should_see('The history was not saved in Shop')
        await user.should_see('Browser has crashed.')
        browser.failure = None
        press_button(user, 'Try again')
        await user.should_see('1 visit saved in Shop')
    assert count_visits(pages_path) == 1


@pytest.mark.parametrize(
    ('failure', 'text'),
    [
        (None, '1 visit saved in Shop.'),
        (PlaywrightError('Browser has crashed'), 'The history was not saved in Shop. Browser has crashed.'),
        (RuntimeError(), 'The history was not saved in Shop. An error that the app does not know: RuntimeError. Logs under Help has its details.'),
    ],
    ids=['saved', 'known error', 'unknown error'],
)
async def test_closed_window_does_not_stop_import(
    manager: ProfileManager,
    browser: FakeHistoryBrowser,
    toasts: list[str],
    pages_path: Path,
    failure: Exception | None,
    text: str,
):
    """Долгий импорт виден, закрытое окно его не обрывает, итог приходит сообщением."""
    pages_path.unlink()
    browser.failure = failure
    browser.gate.clear()
    async with open_window(manager) as user:
        await user.should_see(ui.upload)
        await give_file(user, make_takeout('https://shop.example/'))
        await user.should_see('Import 1 visit')
        press_button(user, 'Import 1 visit')
        await user.should_see('Importing into Shop…')
        find_one(user, ui.dialog).close()
        user.find(ui.dialog).trigger('hide')
        await user.should_not_see(ui.dialog)
        browser.gate.set()
        await wait_for(lambda: bool(toasts))
    assert toasts == [text]


async def test_drop_during_import(manager: ProfileManager, browser: FakeHistoryBrowser, pages_path: Path):
    """Пока история пишется, брошенные папка и файл не прячут ход импорта и его итог."""
    pages_path.unlink()
    browser.gate.clear()
    async with open_window(manager) as user:
        await user.should_see(ui.upload)
        await give_file(user, make_takeout('https://shop.example/'))
        await user.should_see('Import 1 visit')
        press_button(user, 'Import 1 visit')
        await user.should_see('Importing into Shop…')
        user.find(ui.dialog).trigger('drop', '')
        await give_file(user, make_takeout('https://other.example/'))
        await user.should_not_see(VISIT_FOLDER_TEXT)
        await user.should_see('Importing into Shop…')
        browser.gate.set()
        await user.should_see('1 visit saved in Shop')
    assert list(read_pages(pages_path)) == ['https://shop.example/']


async def test_profile_deleted_before_import(manager: ProfileManager, toasts: list[str]):
    """Профиль удалили, пока окно было открыто: окно закрывается и говорит об этом."""
    async with open_window(manager) as user:
        await user.should_see(ui.upload)
        await give_file(user, make_takeout('https://shop.example/'))
        await user.should_see('Import 1 visit')
        await manager.delete_profile('shop')
        press_button(user, 'Import 1 visit')
        await wait_for(lambda: bool(toasts))
    assert toasts == ['Shop was deleted.']


@pytest.mark.parametrize('cookies', [[], [make_cookie('sid')]], ids=['no cookies', 'own cookies'])
async def test_way_to_cookies(manager: ProfileManager, monkeypatch: pytest.MonkeyPatch, cookies: list[dict]):
    """Сайты узнают по cookies, а не по истории: их импорт в одном нажатии отсюда, и когда в профиле есть свои."""
    read_cookies = ProfileCookies(cookies=cookies, bound_sites=[])
    monkeypatch.setattr(manager, 'read_cookies', AsyncMock(return_value=read_cookies))
    async with open_window(manager) as user:
        await user.should_see(ui.upload)
        press_button(user, 'Import cookies…')
        await user.should_see('Cookies of Shop')
        await user.should_see(ui.textarea)
