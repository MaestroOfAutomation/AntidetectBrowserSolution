"""Cookies профиля через его же браузер: что меняется в папке, что остаётся и что говорит отказ."""
import asyncio
import json
import os
import sqlite3
import sys
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
from loguru import logger
from patchright.async_api import Error as PlaywrightError

from antidetect.browser import ChromeProcess
from antidetect.constants import CHECK_PROXY, CHROME_EPOCH_OFFSET_US
from antidetect.cookie_files import CookieFileParser
from antidetect.cookie_jar import SiteFilter, UnreadableCookiesError
from antidetect.launcher import BrowserSession, Launcher
from antidetect.manager import ProfileManager, ProfileOpenElsewhereError
from antidetect.structures import HistoryEventKind, Profile, SavedCookies, SiteCookie

SECRET = 'invented-login'
OLD_FILE = 'Default/Cookies'
NEW_FILE = 'Default/Network/Cookies'
TABLES = """
CREATE TABLE meta(key LONGVARCHAR NOT NULL UNIQUE PRIMARY KEY, value LONGVARCHAR);
CREATE TABLE cookies(host_key TEXT, name TEXT, value TEXT, has_expires INTEGER, expires_utc INTEGER, last_update_utc INTEGER);
"""


def write_cookies(path: Path, cookies: list[dict], version: int = 24, changed_names: set[str] = frozenset()):
    """Пишет файл cookies так, как его оставляет Chrome: сроки в микросекундах с 1601 года."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    now_us = int(time.time() * 1_000_000) + CHROME_EPOCH_OFFSET_US
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.executescript(TABLES)
        connection.execute("INSERT INTO meta VALUES ('version', ?)", (version,))
        connection.executemany(
            'INSERT INTO cookies VALUES (?, ?, ?, ?, ?, ?)',
            [
                (
                    cookie['domain'],
                    cookie['name'],
                    cookie['value'],
                    cookie['expires'] > 0,
                    int(cookie['expires'] * 1_000_000) + CHROME_EPOCH_OFFSET_US if cookie['expires'] > 0 else 0,
                    now_us if cookie['name'] in changed_names else 1,
                )
                for cookie in cookies
            ],
        )


def read_file(path: Path) -> dict[str, str]:
    """Значения cookies файла по именам."""
    with closing(sqlite3.connect(path)) as connection:
        return dict(connection.execute('SELECT name, value FROM cookies'))


def make_cookie(name: str, domain: str = 'shop.example', **fields) -> dict:
    """Одна cookie, какой её отдаёт Storage.getCookies."""
    return {'name': name, 'value': SECRET, 'domain': domain, 'path': '/', 'expires': -1, 'httpOnly': True, 'secure': True, **fields}


def snapshot(path: Path) -> dict[str, bytes]:
    """Содержимое каждого файла папки."""
    return {
        file_path.relative_to(path).as_posix(): file_path.read_bytes()
        for file_path in path.rglob('*')
        if file_path.is_file()
    }


class FakeBrowser:
    """
    Браузер без процесса: читает cookies из файла копии, отвечает на Storage.* и при закрытии пишет файл.
    """

    def __init__(self):
        self.cookies: list[dict] = []
        self.launches: list[dict] = []
        self.changed_names: set[str] = set()
        self.foreign_domains: set[str] = set()
        self.dropped_names: set[str] = set()
        self.refused_names: set[str] = set()
        self.lost_names: set[str] = set()
        self.bound_answer: list[dict] | None = None
        self.new_file: str = OLD_FILE
        self.state: dict = {}
        self.failure: BaseException | None = None
        self.gate: asyncio.Event = asyncio.Event()
        self.gate.set()
        self.is_killed: bool = False
        self.on_close: Callable[[], None] = lambda: None

    def find_file(self, browser_path: Path) -> Path:
        """Файл cookies папки, а в новой папке место, где его заведёт эта система."""
        names = [name for name in (NEW_FILE, OLD_FILE) if (browser_path / name).exists()]

        return browser_path / (names[0] if names else self.new_file)

    @staticmethod
    def has_table(path: Path) -> bool:
        """Файл бывает и пустым."""
        with closing(sqlite3.connect(path)) as connection:
            return bool(connection.execute("SELECT 1 FROM sqlite_master WHERE name = 'cookies'").fetchone())

    def set_cookies(self, given: list[dict]):
        """Как Chrome: одна негодная cookie, и из всей пачки не принята ни одна."""
        if self.refused_names & {cookie['name'] for cookie in given}:
            raise PlaywrightError('CDPSession.send: Protocol error (Storage.setCookies): Invalid cookie fields')

        for raw_cookie in given:
            cookie = {**raw_cookie, 'path': raw_cookie['path'].replace(' ', '%20')}
            key = (cookie['name'], cookie['domain'], cookie['path'])
            self.cookies = [old for old in self.cookies if (old['name'], old['domain'], old['path']) != key]
            if cookie.get('expires') != 1.0 and cookie['name'] not in self.lost_names:
                self.cookies.append(make_cookie(**cookie))
                self.changed_names.add(cookie['name'])

    async def open_devtools(self, _page: str | None = None) -> SimpleNamespace:
        """Сессия DevTools браузера или вкладки."""
        handlers = {}

        async def send(method: str, parameters: dict | None = None) -> dict:
            if method == 'Storage.getCookies':
                return {'cookies': self.cookies}

            if method == 'Storage.setCookies':
                self.set_cookies(parameters['cookies'])
            elif self.bound_answer is not None:
                handlers['Network.deviceBoundSessionsAdded']({'sessions': self.bound_answer})

            return {}

        async def detach():
            handlers.clear()

        return SimpleNamespace(send=send, detach=detach, on=handlers.__setitem__)

    def open_session(self) -> SimpleNamespace:
        """Сессия, у которой есть вкладка и DevTools."""
        return SimpleNamespace(
            closed=asyncio.Event(),
            context=SimpleNamespace(
                pages=['page'],
                new_cdp_session=self.open_devtools,
                browser=SimpleNamespace(new_browser_cdp_session=self.open_devtools),
            ),
        )

    async def launch(self, _launcher: Launcher, **options) -> SimpleNamespace:
        """Запуск в копии: файл прочитан, того, что браузер не может прочитать, в памяти нет."""
        self.launches.append(options)
        await self.gate.wait()
        if self.failure:
            raise self.failure

        path = self.find_file(options['user_data_dir'])
        if path.exists() and self.has_table(path):
            with closing(sqlite3.connect(path)) as connection:
                rows = connection.execute('SELECT host_key, name, value, has_expires, expires_utc FROM cookies').fetchall()
            self.cookies = [
                make_cookie(name, domain, value=value, expires=(expires - CHROME_EPOCH_OFFSET_US) / 1_000_000 if has_expires else -1)
                for domain, name, value, has_expires, expires in rows
                if domain not in self.foreign_domains and name not in self.dropped_names
            ]

        return self.open_session()

    async def close(self, _launcher: Launcher, _session: SimpleNamespace):
        """Закрытие: cookies из памяти уходят в файл."""
        copy_path = self.launches[-1]['user_data_dir']
        (copy_path / 'Local State').write_text(json.dumps(self.state), encoding='utf-8')
        path = self.find_file(copy_path)
        if not self.is_killed:
            write_cookies(path, self.cookies, changed_names=self.changed_names)
        elif not path.exists():
            write_cookies(path, [])
        self.on_close()


@pytest.fixture
def browser(monkeypatch: pytest.MonkeyPatch) -> FakeBrowser:
    """Подставной браузер вместо настоящего при каждом запуске."""
    fake_browser = FakeBrowser()
    monkeypatch.setattr(Launcher, 'launch', lambda launcher, **options: fake_browser.launch(launcher, **options))
    monkeypatch.setattr(Launcher, 'close', lambda launcher, session: fake_browser.close(launcher, session))

    return fake_browser


@pytest.fixture
def manager(tmp_path: Path, browser: FakeBrowser) -> ProfileManager:
    """Менеджер с профилем Shop, который ещё не запускали."""
    profile_manager = ProfileManager(tmp_path)
    profile_manager.store.save_profile(Profile(name='Shop'))
    profile_manager.cookie_jar.bound_wait_s = 0.05
    profile_manager.cookie_jar.lock_wait_s = 0.05

    return profile_manager


@pytest.fixture
def folder(manager: ProfileManager) -> Path:
    """Папка браузера закрытого профиля: вход, корзина и файлы, которых импорт не касается."""
    browser_path = manager.store.determine_browser_path(manager.store.find_profile('Shop'))
    write_cookies(browser_path / OLD_FILE, [make_cookie('sid'), make_cookie('cart', '.mail.example', expires=time.time() + 1000)])
    (browser_path / 'Local State').write_text('{"browser": {"enabled": true}}', encoding='utf-8')
    (browser_path / 'Default' / 'Preferences').write_text('{}', encoding='utf-8')
    (browser_path / 'Default' / 'History').write_bytes(b'pages')

    return browser_path


async def import_cookies(manager: ProfileManager, *cookies: dict, replace: bool = False) -> SavedCookies:
    """Импорт в профиль Shop."""
    profile = manager.store.find_profile('Shop')

    return await manager.save_cookies(profile.profile_id, CookieFileParser().parse_items(list(cookies)), replace=replace)


async def export_cookies(manager: ProfileManager) -> set[tuple[str, str]]:
    """Имена и домены cookies профиля Shop."""
    read_cookies = await manager.read_cookies(manager.store.find_profile('Shop').profile_id)

    return {(cookie.name, cookie.domain) for cookie in read_cookies.cookies}


def list_copies(manager: ProfileManager) -> list[Path]:
    """Копии cookies, которые остались на диске."""
    return list(manager.store.profiles_path.glob('*/cookies-copy'))


@pytest.mark.parametrize(
    ('cookie', 'site', 'is_listed'),
    [
        (SiteCookie('a', '1', 'shop.example'), 'shop.example', True),
        (SiteCookie('a', '1', 'shop.example'), 'www.shop.example', False),
        (SiteCookie('a', '1', '.shop.example'), 'www.shop.example', True),
        (SiteCookie('a', '1', '.shop.example'), 'myshop.example', False),
        (SiteCookie('a', '1', 'www.shop.example'), 'shop.example', True),
        (SiteCookie('a', '1', 'widget.example', partition_site='https://shop.example'), 'widget.example', True),
        (SiteCookie('a', '1', 'widget.example', partition_site='https://shop.example'), 'shop.example', True),
        (SiteCookie('a', '1', 'widget.example', partition_site='https://shop.example'), 'www.shop.example', True),
        (SiteCookie('a', '1', 'widget.example', partition_site='https://shop.example'), 'news.example', False),
    ],
)
def test_cookies_of_site(cookie: SiteCookie, site: str, is_listed: bool):
    """Сайт получает свои cookies, поддоменов и родителя с точкой, и cookies виджетов внутри него."""
    assert SiteFilter({site}).list_cookies([cookie]) == ([cookie] if is_listed else [])


def test_bound_logins_of_site():
    """Из привязанных входов в выгрузке одного сайта названы его вход, вход родителя и поддомена."""
    bound_sites = ['accounts.shop.example', 'bank.example', 'shop.example', 'example']
    assert SiteFilter({'shop.example'}).list_bound_sites(bound_sites) == ['accounts.shop.example', 'shop.example', 'example']


async def test_read_leaves_folder_as_it_was(manager: ProfileManager, browser: FakeBrowser, folder: Path):
    """Выгрузка из закрытого профиля: браузер работал в копии без окна, сети и расширений, папка не изменилась."""
    before = snapshot(folder)
    assert await export_cookies(manager) == {('sid', 'shop.example'), ('cart', '.mail.example')}
    assert snapshot(folder) == before
    options = browser.launches[0]
    assert options['user_data_dir'].name == 'cookies-copy'
    assert (options['proxy'], options['headless'], options['cdp'], options['extension_paths']) == (CHECK_PROXY, True, False, [])
    assert not list_copies(manager)


async def test_never_started_profile_has_no_cookies(manager: ProfileManager, browser: FakeBrowser):
    """В профиле без данных читать нечего: браузер не запускается, папка браузера не появляется."""
    profile = manager.store.find_profile('Shop')
    assert await export_cookies(manager) == set()
    assert not browser.launches
    assert not manager.store.determine_browser_path(profile).exists()


async def test_save_changes_one_file(manager: ProfileManager, folder: Path):
    """Импорт в закрытый профиль меняет только файл cookies, прежние cookies в нём остаются."""
    before = snapshot(folder)
    saved = await import_cookies(manager, make_cookie('sid', value='new'), make_cookie('lang', '.mail.example'))
    after = snapshot(folder)
    assert saved == SavedCookies(saved=2, skipped=[])
    assert {name for name in before | after if before.get(name) != after.get(name)} == {OLD_FILE}
    assert read_file(folder / OLD_FILE) == {'sid': 'new', 'cart': SECRET, 'lang': SECRET}
    assert not list_copies(manager)


@pytest.mark.parametrize(
    ('new_file', 'state', 'expected_state'),
    [
        (OLD_FILE, {'browser': {}}, None),
        # Ключ cookies в Windows лежит рядом с ними, без него их не расшифровать.
        (NEW_FILE, {'browser': {}, 'os_crypt': {'encrypted_key': 'invented'}}, {'os_crypt': {'encrypted_key': 'invented'}}),
    ],
)
async def test_fresh_profile_gets_file_and_key(manager: ProfileManager, browser: FakeBrowser, new_file: str, state: dict, expected_state: dict | None):
    """Профиль ещё не запускали: файл там, где его завёл браузер этой системы, а сам профиль всё ещё не запускался."""
    browser.new_file = new_file
    browser.state = state
    assert (await import_cookies(manager, make_cookie('sid'))).saved == 1
    profile = manager.store.find_profile('Shop')
    browser_path = manager.store.determine_browser_path(profile)
    assert read_file(browser_path / new_file) == {'sid': SECRET}
    state_path = browser_path / 'Local State'
    assert (json.loads(state_path.read_text(encoding='utf-8')) if state_path.exists() else None) == expected_state
    assert not manager.store.is_browser_started(browser_path)


@pytest.mark.skipif(sys.platform == 'win32', reason='Windows has no file modes')
async def test_new_file_is_private(manager: ProfileManager):
    """Файл входов виден только хозяину, какой бы ни была маска процесса."""
    old_mask = os.umask(0o022)
    try:
        await import_cookies(manager, make_cookie('sid'))

    finally:
        os.umask(old_mask)
    browser_path = manager.store.determine_browser_path(manager.store.find_profile('Shop'))
    assert (browser_path / OLD_FILE).stat().st_mode & 0o777 == 0o600


async def test_key_joins_state_of_profile(manager: ProfileManager, browser: FakeBrowser, folder: Path):
    """Ключ дописывается в Local State профиля, остальное в нём остаётся."""
    browser.state = {'os_crypt': {'encrypted_key': 'invented'}, 'browser': {'enabled': False}}
    await import_cookies(manager, make_cookie('lang'))
    state = json.loads((folder / 'Local State').read_text(encoding='utf-8'))
    assert state == {'browser': {'enabled': True}, 'os_crypt': {'encrypted_key': 'invented'}}


@pytest.mark.parametrize('failure', [OSError('no space left'), PlaywrightError('Target closed')])
@pytest.mark.parametrize('action', [export_cookies, import_cookies])
async def test_failure_spoils_nothing(manager: ProfileManager, browser: FakeBrowser, folder: Path, action: Callable, failure: Exception):
    """Браузер не запустился: папка прежняя, копии нет, ошибка дошла до того, кто просил."""
    before = snapshot(folder)
    browser.failure = failure
    cookies = [make_cookie('lang')] if action is import_cookies else []
    with pytest.raises(type(failure)):
        await action(manager, *cookies)
    assert snapshot(folder) == before
    assert not list_copies(manager)


@pytest.mark.parametrize('name', ['lang', 'sid'])
async def test_killed_browser_saves_nothing(manager: ProfileManager, browser: FakeBrowser, folder: Path, name: str):
    """Браузер копии умер, не записав файл: импорт говорит об этом, даже если число строк в файле то же."""
    before = snapshot(folder)
    browser.is_killed = True
    with pytest.raises(OSError, match='closed before it wrote the cookies'):
        await import_cookies(manager, make_cookie(name))
    assert snapshot(folder) == before


@pytest.mark.parametrize('action', [export_cookies, import_cookies])
async def test_quit_leaves_no_copy(manager: ProfileManager, browser: FakeBrowser, folder: Path, action: Callable):
    """Приложение закрыли, пока браузер копии запускается: копии с входами нет, папка прежняя."""
    before = snapshot(folder)
    browser.gate.clear()
    cookies = [make_cookie('lang')] if action is import_cookies else []
    job = asyncio.create_task(action(manager, *cookies))
    while not browser.launches:
        await asyncio.sleep(0.01)
    assert list_copies(manager)
    await manager.stop_all()
    assert job.cancelled()
    assert snapshot(folder) == before
    assert not list_copies(manager)


async def test_refused_and_lost_cookies_named(manager: ProfileManager, browser: FakeBrowser):
    """Одна негодная cookie не лишает профиль остальных, а отказ называет её место в файле."""
    browser.refused_names = {'odd'}
    browser.lost_names = {'many'}
    saved = await import_cookies(
        manager,
        make_cookie('sid'),
        make_cookie('odd'),
        make_cookie('late', expires=time.time() - 10),
        make_cookie('many'),
        make_cookie('lang'),
    )
    assert saved.saved == 2
    assert [(skipped.item, skipped.name, skipped.reason) for skipped in saved.skipped] == [
        (2, 'odd', 'the browser refuses it'),
        (3, 'late', 'it has expired'),
        (4, 'many', 'the browser did not keep it: it keeps about 180 cookies of one site and 3300 in all'),
    ]


async def test_rewritten_path_counts_as_saved(manager: ProfileManager, folder: Path):
    """Chrome хранит путь '/a b' как '/a%20b': это та же cookie, а не потерянная."""
    assert await import_cookies(manager, make_cookie('lang', path='/a b')) == SavedCookies(saved=1, skipped=[])


async def test_file_without_good_cookies(manager: ProfileManager, browser: FakeBrowser):
    """Все cookies файла просрочены: причины названы, браузер ради них не запускается."""
    saved = await import_cookies(manager, make_cookie('late', expires=5))
    assert (saved.saved, [skipped.reason for skipped in saved.skipped]) == (0, ['it has expired'])
    assert not browser.launches


async def test_nothing_taken_changes_nothing(manager: ProfileManager, browser: FakeBrowser, folder: Path):
    """Браузер не принял ни одной: в папке всё как было, в истории импорта нет."""
    before = snapshot(folder)
    browser.refused_names = {'odd'}
    assert (await import_cookies(manager, make_cookie('odd'), replace=True)).saved == 0
    assert snapshot(folder) == before
    assert not manager.history.list_events(manager.store.find_profile('Shop').profile_id)


@pytest.mark.parametrize(
    ('replace', 'refused_names', 'names'),
    [
        (False, set(), {'sid', 'cart', 'way', 'lang'}),
        (True, set(), {'sid', 'cart', 'lang'}),
        (True, {'odd'}, {'sid', 'cart', 'lang'}),
    ],
)
async def test_replace_empties_sites_of_file(manager: ProfileManager, browser: FakeBrowser, folder: Path, replace: bool, refused_names: set[str], names: set[str]):
    """Replace убирает прежние cookies только тех сайтов, которые есть в файле, и только вместе с новыми."""
    write_cookies(folder / OLD_FILE, [make_cookie('sid'), make_cookie('way', 'www.shop.example'), make_cookie('cart', '.mail.example')])
    browser.refused_names = refused_names
    await import_cookies(manager, make_cookie('sid', value='new'), make_cookie('lang'), make_cookie('odd'), replace=replace)
    left = read_file(folder / OLD_FILE)
    assert left.keys() - {'odd'} == names
    assert left['sid'] == 'new'


async def test_foreign_cookies_stop_import(manager: ProfileManager, browser: FakeBrowser, folder: Path):
    """Папку принесли с другого компьютера: выгрузка отдаёт то, что читается, импорт не затирает остальное."""
    before = snapshot(folder)
    browser.foreign_domains = {'shop.example'}
    read_cookies = await manager.read_cookies(manager.store.find_profile('Shop').profile_id)
    assert ([cookie.name for cookie in read_cookies.cookies], read_cookies.unreadable_count) == (['cart'], 1)
    with pytest.raises(UnreadableCookiesError, match=r'Cookies of Shop that .+ cannot read: 1\. .+ then import again\.'):
        await import_cookies(manager, make_cookie('lang'))
    assert snapshot(folder) == before


@pytest.mark.parametrize(
    ('cookies', 'version'),
    [
        ([make_cookie('sid', expires=1_600_000_000.0)], 24),
        # Файл марта 2024 года браузер удаляет сам, на обычном старте тоже.
        ([make_cookie('sid')], 20),
    ],
)
async def test_lawful_drop_is_no_damage(manager: ProfileManager, browser: FakeBrowser, folder: Path, cookies: list[dict], version: int):
    """Браузер по своим правилам не берёт строку файла: это не повод отказать в импорте."""
    write_cookies(folder / OLD_FILE, cookies, version=version)
    browser.foreign_domains = {'shop.example'}
    assert (await import_cookies(manager, make_cookie('lang', 'mail.example'))).saved == 1


async def test_one_dropped_row_is_no_damage(manager: ProfileManager, browser: FakeBrowser, folder: Path):
    """У домена прочитано хотя бы что-то: значит ключ верный, а строка выброшена за свои поля."""
    write_cookies(folder / OLD_FILE, [make_cookie('sid'), make_cookie('__Host-odd')])
    browser.dropped_names = {'__Host-odd'}
    assert (await import_cookies(manager, make_cookie('lang'))).saved == 1
    assert read_file(folder / OLD_FILE).keys() == {'sid', 'lang'}


async def test_damaged_file_named(manager: ProfileManager, browser: FakeBrowser, folder: Path):
    """Вместо базы мусор: отказ говорит, что делать, браузер зря не запускается."""
    (folder / OLD_FILE).write_bytes(b'not a database' * 100)
    for action in (export_cookies(manager), import_cookies(manager, make_cookie('lang'))):
        with pytest.raises(UnreadableCookiesError, match='The file with the cookies of Shop is damaged. Start the profile once'):
            await action
    assert not browser.launches


@pytest.mark.parametrize('is_emptied', [False, True])
async def test_empty_file_is_no_cookies(manager: ProfileManager, folder: Path, is_emptied: bool):
    """
    Cookies в файле нет, следующий импорт его пишет. Пустой файл оставляет прерванный импорт, базу без
    таблиц Chrome: испорченный файл он опустошает, а таблицы заводит только на следующем старте.
    """
    (folder / OLD_FILE).write_bytes(b'')
    if is_emptied:
        with closing(sqlite3.connect(folder / OLD_FILE)) as connection:
            connection.execute('VACUUM')
        assert (folder / OLD_FILE).stat().st_size
    assert await export_cookies(manager) == set()
    await import_cookies(manager, make_cookie('lang'))
    assert read_file(folder / OLD_FILE).keys() == {'lang'}


@pytest.mark.parametrize('action', [export_cookies, import_cookies])
async def test_profile_open_elsewhere(manager: ProfileManager, browser: FakeBrowser, folder: Path, monkeypatch: pytest.MonkeyPatch, action: Callable):
    """Профиль открыт другой программой: отказ сразу, копия не делается."""
    monkeypatch.setattr(ChromeProcess, 'is_running', lambda process: process.browser_path == folder)
    cookies = [make_cookie('lang')] if action is import_cookies else []
    with pytest.raises(ProfileOpenElsewhereError, match='Shop runs in another program'):
        await action(manager, *cookies)
    assert not browser.launches


async def test_profile_opened_meanwhile(manager: ProfileManager, browser: FakeBrowser, folder: Path, monkeypatch: pytest.MonkeyPatch):
    """Другая программа открыла профиль, пока шёл импорт: её файлы не трогаем."""
    before = snapshot(folder)
    running: list[Path] = []
    monkeypatch.setattr(ChromeProcess, 'is_running', lambda process: process.browser_path in running)
    browser.on_close = lambda: running.append(folder)
    with pytest.raises(ProfileOpenElsewhereError):
        await import_cookies(manager, make_cookie('lang'))
    assert snapshot(folder) == before


async def test_locked_file_refuses(manager: ProfileManager, browser: FakeBrowser, folder: Path):
    """Файл держит другая программа, а замка профиля нет: отказ через секунду, а не вечное ожидание."""
    holder = sqlite3.connect(folder / OLD_FILE, isolation_level=None)
    browser.on_close = lambda: holder.execute('BEGIN EXCLUSIVE')
    try:
        with pytest.raises(ProfileOpenElsewhereError):
            await asyncio.wait_for(import_cookies(manager, make_cookie('lang')), 5)

    finally:
        holder.close()
    assert read_file(folder / OLD_FILE).keys() == {'sid', 'cart'}


async def test_open_profile_keeps_its_browser(manager: ProfileManager, browser: FakeBrowser, folder: Path):
    """Открытый профиль отдаёт и берёт cookies сам: второго браузера и копии нет, файл пишет он."""
    before = snapshot(folder)
    profile = manager.store.find_profile('Shop')
    browser.cookies = [make_cookie('sid')]
    manager.determine_state(profile.profile_id).session = browser.open_session()
    assert (await import_cookies(manager, make_cookie('lang'))).saved == 1
    assert await export_cookies(manager) == {('sid', 'shop.example'), ('lang', 'shop.example')}
    assert not browser.launches
    assert snapshot(folder) == before


async def test_start_waits_for_import(manager: ProfileManager, browser: FakeBrowser, folder: Path, monkeypatch: pytest.MonkeyPatch):
    """Start посреди импорта ждёт его конца: два браузера в одной папке не встречаются."""
    marks: list[str] = []
    browser.gate.clear()
    browser.on_close = lambda: marks.append('import')

    async def launch(**_) -> BrowserSession:
        marks.append('start')
        raise OSError('enough')

    monkeypatch.setattr(manager, '_launch', launch)
    job = asyncio.create_task(import_cookies(manager, make_cookie('lang')))
    while not browser.launches:
        await asyncio.sleep(0.01)
    start = asyncio.create_task(manager.start(manager.store.find_profile('Shop').profile_id))
    await asyncio.sleep(0.05)
    browser.gate.set()
    await job
    with pytest.raises(OSError, match='enough'):
        await start
    assert marks == ['import', 'start']


@pytest.mark.parametrize(
    ('has_file', 'answer', 'bound_sites'),
    [
        (True, [{'key': {'site': 'https://bank.example', 'id': 'a1'}}, {'key': {'site': 'https://bank.example', 'id': 'b2'}}], ['bank.example']),
        (True, [], []),
        # abs без ключа bound_keys события не присылает.
        (True, None, []),
        (False, [{'key': {'site': 'https://bank.example', 'id': 'a1'}}], []),
    ],
)
async def test_bound_logins_named(manager: ProfileManager, browser: FakeBrowser, folder: Path, has_file: bool, answer: list[dict] | None, bound_sites: list[str]):
    """Входы, которые сайт привязал к этому браузеру, названы: файл их не переносит."""
    browser.bound_answer = answer
    if has_file:
        (folder / 'Default' / 'Device Bound Sessions').write_bytes(b'sessions')
    # Привязанная cookie живёт минуты, у закрытого профиля от входа остаётся одна запись о привязке.
    write_cookies(folder / OLD_FILE, [])
    read_cookies = await manager.read_cookies(manager.store.find_profile('Shop').profile_id)
    assert read_cookies.bound_sites == bound_sites


async def test_cookie_of_isolated_frame_left_out(manager: ProfileManager, browser: FakeBrowser, folder: Path):
    """У <iframe credentialless> свои cookies: в файл они не идут, иначе заменили бы cookies самой страницы."""
    browser.cookies = [make_cookie('sid'), make_cookie('sid', value='frame', partitionKeyOpaque=False)]
    manager.determine_state(manager.store.find_profile('Shop').profile_id).session = browser.open_session()
    read_cookies = await manager.read_cookies(manager.store.find_profile('Shop').profile_id)
    assert [cookie.value for cookie in read_cookies.cookies] == [SECRET]


async def test_import_goes_into_history_not_into_log(manager: ProfileManager, folder: Path):
    """В истории профиля и в логе только число cookies, значений нет ни там, ни там."""
    lines: list[str] = []
    sink = logger.add(lines.append, format='{message} {extra}')
    try:
        await import_cookies(manager, make_cookie('lang'), make_cookie('late', expires=5))
        await export_cookies(manager)

    finally:
        logger.remove(sink)
    profile_id = manager.store.find_profile('Shop').profile_id
    event = manager.history.list_events(profile_id)[0]
    assert (event.event, event.cookie_count) == (HistoryEventKind.COOKIES_IMPORTED, 1)
    assert SECRET not in ''.join(lines)
    assert SECRET not in (manager.store.profiles_path / profile_id / 'history.jsonl').read_text(encoding='utf-8')
