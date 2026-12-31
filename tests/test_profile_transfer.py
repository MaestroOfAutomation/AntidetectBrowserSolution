"""Перенос профилей с логинами: что едет, что честно остаётся, и ни следа от негодного файла."""
import asyncio
import base64
import json
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

import pytest
from loguru import logger
from pydantic import JsonValue

from antidetect.browser import ChromeProcess, ChromeSetup
from antidetect.constants import SCREEN_KEYS, SEALED_CONFIG_FORMAT
from antidetect.extension_files import ExtensionReader
from antidetect.extensions import ExtensionCatalog
from antidetect.import_folders import ImportFolders
from antidetect.launcher import BrowserUnavailableError
from antidetect.manager import (
    ProfileManager,
    ProfileOpenElsewhereError,
    ProfileOpenError,
)
from antidetect.profile_export import ProfileExport
from antidetect.profile_import import ProfileImport
from antidetect.profile_parts import (
    MovedFiles,
    PartWriter,
    TransferError,
    TransferProgress,
)
from antidetect.sealed_file import (
    NewerFileError,
    SealedFileError,
    SealedWriter,
    WrongPasswordError,
)
from antidetect.shown_identity import MovedIdentity
from antidetect.structures import (
    BrowserKind,
    ExtensionPlace,
    FingerprintPlatform,
    GeoInfo,
    PackedContents,
    PackedProfile,
    PackedTitle,
    Profile,
    ProxyEntry,
    ShownIdentity,
    SiteLogin,
    StickyExit,
    TransferredProfile,
    utc_now,
)
from antidetect.two_factor import TwoFactorMaker
from tests.cookie_browser import (
    NEW_FILE,
    OLD_FILE,
    SECRET,
    FakeBrowser,
    fake_launches,
    make_cookie,
    read_file,
    write_cookies,
)
from tests.test_extensions import (
    KEY as EXTENSION_KEY,
    MANIFEST,
    make_zip,
)
from tests.transfer_files import (
    PASSWORD,
    list_files,
    quicken_keys,
    read_all,
    write_parts,
)

TWO_FACTOR_KEY = 'JBSWY3DPEHPK3PXP'
LOGIN_PASSWORD = 'Kq7-violet'
PROXY_URL = 'http://ann:Kq7-violet@203.0.113.7:8080'
SITE_FILES = {
    'Default/Bookmarks': b'{"roots": {}}',
    'Default/File System/000/t/00/00000001': b'opfs',
    'Default/History': b'history',
    'Default/IndexedDB/https_shop.example_0.indexeddb.blob/1/00/2': b'blob',
    'Default/IndexedDB/https_shop.example_0.indexeddb.leveldb/000003.log': b'things',
    'Default/IndexedDB/https_shop.example_0.indexeddb.leveldb/CURRENT': b'MANIFEST-000002',
    'Default/Local Extension Settings/aapbdbdomjkkjkaonfhkkikfgjllcleb/000003.log': b'wallet',
    'Default/Local Storage/leveldb/000003.log': b'local',
    'Default/MediaDeviceSalts': b'salts',
    'Default/WebStorage/QuotaManager': b'buckets',
    'Last Version': b'159.0.8154.113',
}
LEFT_FILES = {
    'Default/Cache/Cache_Data/data_0': b'cache',
    'Default/Code Cache/js/index': b'cache',
    'Default/GPUCache/data_0': b'cache',
    'Default/Local Storage/leveldb/LOCK': b'',
    'Default/Local Storage/leveldb/LOG': b'2026/12/29 opened',
    'Default/Login Data For Account': b'account',
    'Default/Secure Preferences': b'{"protection": {"macs": {}}}',
    'Default/Service Worker/ScriptCache/index': b'cache',
    'Default/Sessions/Session_13442976083377976': b'windows',
    'Default/Web Data': b'cards',
    'Default/WebStorage/1/CacheStorage/index.txt': b'cache',
    'Local State': b'{"os_crypt": {"encrypted_key": "RFBBUEk="}}',
}


@pytest.fixture(autouse=True)
def quick_keys(monkeypatch: pytest.MonkeyPatch):
    """Ключ из пароля за миллисекунду."""
    quicken_keys(monkeypatch)


@pytest.fixture
def old(tmp_path: Path) -> ProfileManager:
    """Прежний компьютер."""
    return ProfileManager(tmp_path / 'old')


@pytest.fixture
def new(tmp_path: Path) -> ProfileManager:
    """Новый компьютер."""
    return ProfileManager(tmp_path / 'new')


def fill_profile(manager: ProfileManager, **fields) -> Profile:
    """Профиль, в котором работали: файлы сайтов, кэши, входы и настройки."""
    profile = manager.store.save_profile(Profile(**({'name': 'Shop', 'tags': ['shops'], 'notes': 'Main'} | fields)))
    browser_path = manager.store.determine_browser_path(profile)
    for name, content in (SITE_FILES | LEFT_FILES).items():
        path = browser_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    write_cookies(browser_path / OLD_FILE, [
        make_cookie('sid', expires=time.time() + 9000),
        make_cookie('window'),
        make_cookie('gone', domain='old.example', expires=time.time() - 9),
    ])

    return profile


def add_login(manager: ProfileManager, *profiles: Profile, **changes) -> SiteLogin:
    """Аккаунт на странице Logins, которым пользовались в этих профилях."""
    login = SiteLogin(**({
        'site': 'shop.example',
        'login': 'ann',
        'password': LOGIN_PASSWORD,
        'two_factor': TwoFactorMaker().parse_key(TWO_FACTOR_KEY),
        'used_at_by_profile': {profile.profile_id: utc_now() for profile in profiles},
    } | changes))
    manager.logins.save_login(login)

    return login


async def export(
    manager: ProfileManager,
    *profiles: Profile,
    takes_all_logins: bool = False,
) -> tuple[Path, list[TransferredProfile]]:
    """Файл с этими профилями и что о них сказано."""
    path = manager.store.data_path.parent / 'moved.absprofiles'
    transferred = await ProfileExport(manager).export(
        profile_ids=[profile.profile_id for profile in profiles],
        path=path,
        password=PASSWORD,
        progress=TransferProgress(),
        takes_all_logins=takes_all_logins,
    )

    return path, transferred


async def take(manager: ProfileManager, path: Path, password: str = PASSWORD) -> list[TransferredProfile]:
    """Берёт файл на новом компьютере."""
    return await ProfileImport(manager).take(path=path, password=password, progress=TransferProgress())


async def test_profile_moves_with_logins(old: ProfileManager, new: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """Сайты на новом компьютере видят прежний профиль: cookies, данные сайтов, аккаунты из Logins и прокси на месте."""
    proxy = old.store.add_proxies(proxies=[old.store.parser.parse(PROXY_URL)], tags=['home'])[0]
    profile = fill_profile(old, proxy_id=proxy.proxy_id, tabs=['https://shop.example/cart'], seed=77)
    add_login(old, profile)
    (old.store.determine_profile_path(profile) / 'history.jsonl').write_text('')
    fake_launches(monkeypatch)
    path, [sent] = await export(old, profile)
    fake_launches(monkeypatch)
    [taken] = await take(new, path)
    moved = new.store.get_profile('Shop')
    browser_path = new.store.determine_browser_path(moved)
    assert (sent.name, taken.name, taken.profile_id) == ('Shop', 'Shop', profile.profile_id)
    assert (moved.tags, moved.notes, moved.tabs, moved.seed) == (['shops'], 'Main', ['https://shop.example/cart'], 77)
    assert new.store.get_proxy(moved.proxy_id).url == PROXY_URL
    [login] = new.logins.list_with_codes(moved.profile_id)
    assert (login.password, login.two_factor.secret) == (LOGIN_PASSWORD, TWO_FACTOR_KEY)
    assert {name: (browser_path / name).read_bytes() for name in SITE_FILES} == SITE_FILES
    assert read_file(browser_path / OLD_FILE) == {'sid': SECRET, 'window': SECRET}
    assert not [name for name in LEFT_FILES if name != 'Local State' and (browser_path / name).exists()]
    assert not list((new.store.data_path / 'profiles').glob('*/importing'))
    # Файл читается ещё раз после перезапуска приложения.
    assert ProfileManager(new.store.data_path).store.get_profile('Shop').seed == 77


async def test_open_text_shows_nothing(old: ProfileManager, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Ни в файле, ни в журнале приложения нет ни имени профиля, ни cookies, ни ключа, ни пароля."""
    lines: list[str] = []
    sink = logger.add(lines.append, format='{message} {extra}', level='TRACE')
    profile = fill_profile(old)
    add_login(old, profile)
    fake_launches(monkeypatch)
    path, _ = await export(old, profile)
    fake_launches(monkeypatch)
    await take(ProfileManager(tmp_path / 'new'), path)
    logger.remove(sink)
    for secret in (SECRET, TWO_FACTOR_KEY, LOGIN_PASSWORD, PASSWORD):
        assert secret.encode() not in path.read_bytes()
        assert secret not in ''.join(lines)
    assert b'Shop' not in path.read_bytes()
    assert SECRET.encode() in read_all(path)


@pytest.mark.parametrize(('takes_all', 'logins'), [(False, {'ann'}), (True, {'ann', 'bob', 'eve'})])
async def test_logins_of_profiles_go_along(
    old: ProfileManager,
    new: ProfileManager,
    monkeypatch: pytest.MonkeyPatch,
    takes_all: bool,
    logins: set[str],
):
    """С профилем уходят аккаунты, которыми в нём пользовались, остальные только по просьбе, повтор не плодит записей."""
    shop, ads = [fill_profile(old, name=name) for name in ('Shop', 'Ads')]
    add_login(old, shop, ads)
    add_login(old, ads, login='bob')
    add_login(old, login='eve')
    fake_launches(monkeypatch)
    path, _ = await export(old, shop, takes_all_logins=takes_all)
    fake_launches(monkeypatch)
    for _ in range(2):
        await take(new, path)
    assert {login.login for login in new.logins.list_logins()} == logins
    assert len(new.logins.list_logins()) == len(logins)
    [login] = [login for login in new.logins.list_logins() if login.login == 'ann']
    # Второй перенос дал второй профиль, и аккаунт теперь у обоих, а профиля Ads здесь нет.
    assert set(login.used_at_by_profile) == {profile.profile_id for profile in new.store.list_profiles()}


async def test_closed_logins_stop_import_at_once(
    old: ProfileManager,
    new: ProfileManager,
    monkeypatch: pytest.MonkeyPatch,
    keychain,
):
    """Доступы на новом компьютере закрыты: ни одного профиля не записано, причина названа."""
    profile = fill_profile(old)
    add_login(old, profile)
    fake_launches(monkeypatch)
    path, _ = await export(old, profile)
    add_login(new, login='bob')
    keychain.key_by_id.clear()
    closed = ProfileManager(new.store.data_path)
    with pytest.raises(TransferError, match='not on this computer'):
        await take(closed, path)
    assert not closed.store.list_profiles()


async def test_settings_of_sites_move_alone(old: ProfileManager, new: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """Из Preferences едут разрешения сайтов и масштаб, а расширения, вход в аккаунт и папки компьютера нет."""
    profile = fill_profile(old)
    permissions = {'exceptions': {'notifications': {'https://shop.example:443,*': {'setting': 1}}}}
    (old.store.determine_browser_path(profile) / 'Default' / 'Preferences').write_text(json.dumps({
        'profile': {'content_settings': permissions, 'name': 'Your Chromium'},
        'partition': {'per_host_zoom_levels': {'x': {}}},
        'extensions': {'settings': {'a' * 32: {}}, 'block_external_extensions': True},
        'account_info': [{'email': 'ann@mail.example'}],
        'download': {'default_directory': '/Users/ann/Downloads'},
        'proxy': {'mode': 'direct'},
    }))
    fake_launches(monkeypatch)
    path, _ = await export(old, profile)
    fake_launches(monkeypatch)
    await take(new, path)
    moved_path = new.store.determine_browser_path(new.store.get_profile('Shop'))
    assert json.loads((moved_path / 'Default' / 'Preferences').read_text()) == {
        'profile': {'content_settings': permissions},
        'partition': {'per_host_zoom_levels': {'x': {}}},
        'extensions': {'block_external_extensions': True},
    }


async def test_what_stays_is_told(old: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """Пароли самого Chrome, привязанные входы и нечитаемые cookies не едут, и человек узнаёт об этом сразу."""
    profile = fill_profile(old, browser=BrowserKind.CHROME)
    browser_path = old.store.determine_browser_path(profile)
    with closing(sqlite3.connect(browser_path / 'Default' / 'Login Data')) as connection, connection:
        connection.execute('CREATE TABLE logins(origin_url TEXT, blacklisted_by_user INTEGER)')
        connection.executemany('INSERT INTO logins VALUES (?, ?)', [('https://a.example', 0), ('https://b.example', 0), ('https://c.example', 1)])
    (browser_path / 'Default' / 'Device Bound Sessions').touch()
    write_cookies(browser_path / OLD_FILE, [make_cookie('sid'), make_cookie('sid', domain='foreign.example')])
    browser = fake_launches(monkeypatch)
    browser.bound_answer = [{'key': {'site': 'https://bank.example', 'id': 'a1'}}]
    browser.foreign_domains = {'foreign.example'}
    _, [sent] = await export(old, profile)
    notes = '\n'.join(sent.notes)
    assert 'sign in there again: bank.example' in notes
    assert 'Passwords saved in the browser itself stay here: 2.' in notes
    assert 'there they see the other computer' in notes
    assert len(sent.notes) == 4


async def test_same_name_gets_number(old: ProfileManager, new: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """Такой профиль уже есть: прежний не тронут, новый стоит рядом под своим именем и со своим id."""
    profile = fill_profile(old)
    fake_launches(monkeypatch)
    path, _ = await export(old, profile)
    own = new.store.save_profile(Profile(profile_id=profile.profile_id, name='Shop', notes='Own'))
    before = list_files(new.store.determine_profile_path(own))
    names = []
    for _ in range(2):
        fake_launches(monkeypatch)
        [taken] = await take(new, path)
        names.append(taken.name)
        assert taken.notes[0] == f'Shop is here already: the new profile is {taken.name}'
    assert names == ['Shop 2', 'Shop 3']
    assert list_files(new.store.determine_profile_path(own)) == before
    assert len({saved.profile_id for saved in new.store.list_profiles()}) == 3


@pytest.mark.parametrize('fields', [
    {'sticky_exit': StickyExit(login_id='', geo=GeoInfo(ip='198.51.100.1', country_code='DE', timezone='Europe/Berlin'))},
    {'needs_proxy': True},
])
async def test_lost_proxy_is_asked_there_too(
    old: ProfileManager,
    new: ProfileManager,
    monkeypatch: pytest.MonkeyPatch,
    fields: dict,
):
    """Прокси у профиля сняли до переезда: новый компьютер тоже не откроет его молча со своим IP."""
    profile = fill_profile(old, **fields)
    fake_launches(monkeypatch)
    path, _ = await export(old, profile)
    fake_launches(monkeypatch)
    await take(new, path)
    assert new.own_ip.has_lost_proxy(new.store.get_profile('Shop'))


async def test_deleted_proxy_holds_nobody_back(
    old: ProfileManager,
    new: ProfileManager,
    monkeypatch: pytest.MonkeyPatch,
):
    """Прокси одного профиля удалён: выходят оба, о пропаже сказано, а новый компьютер спросит перед своим IP."""
    lost = fill_profile(old, proxy_id='dc560876')
    other = old.store.save_profile(Profile(name='Other'))
    fake_launches(monkeypatch)
    path, sent = await export(old, lost, other)
    assert [profile.name for profile in sent] == ['Shop', 'Other']
    assert ['Its proxy was deleted, so it goes without one' in profile.notes for profile in sent] == [True, False]
    fake_launches(monkeypatch)
    await take(new, path)
    moved = new.store.get_profile('Shop')
    assert (moved.proxy_id, new.own_ip.has_lost_proxy(moved)) == (None, True)
    assert not new.own_ip.has_lost_proxy(new.store.get_profile('Other'))


async def test_subscription_address_stays_home(
    old: ProfileManager,
    new: ProfileManager,
    monkeypatch: pytest.MonkeyPatch,
):
    """Адрес подписки открывает все серверы человека: с профилем уходит только сервер, который ему нужен."""
    link = 'trojan://secret@203.0.113.7:443#Berlin'
    old.store.take_subscription(
        url='https://panel.example/sub/token',
        servers=[old.store.parser.parse_line(link)],
        tags=[],
    )
    [entry] = old.store.list_proxies()
    assert entry.subscription_url
    profile = fill_profile(old, proxy_id=entry.proxy_id)
    fake_launches(monkeypatch)
    path, _ = await export(old, profile)
    fake_launches(monkeypatch)
    await take(new, path)
    [moved] = new.store.list_proxies()
    assert (moved.url, moved.subscription_url) == (entry.url, None)


async def test_proxy_here_keeps_its_password(old: ProfileManager, new: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """Прокси с тем же id сменил здесь пароль: чужая запись его не затирает, а такой же прокси второй раз не заводится."""
    proxy = old.store.add_proxies(proxies=[old.store.parser.parse(PROXY_URL)], tags=[])[0]
    profiles = [fill_profile(old, name=name, proxy_id=proxy.proxy_id) for name in ('Shop', 'Work')]
    newer_url = PROXY_URL.replace('violet', 'indigo')
    new.store.take_proxies([ProxyEntry(proxy_id=proxy.proxy_id, url=newer_url)])
    fake_launches(monkeypatch)
    path, _ = await export(old, *profiles)
    fake_launches(monkeypatch)
    await take(new, path)
    assert new.store.get_proxy(proxy.proxy_id).url == newer_url
    assert sorted(entry.url for entry in new.store.list_proxies()) == sorted([PROXY_URL, newer_url])
    assert len({profile.proxy_id for profile in new.store.list_profiles()}) == 1


async def test_extension_moves_with_its_data(old: ProfileManager, new: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """Расширение приложения и добавленное человеком в браузере едут с прежними id: по ним Chrome находит их данные."""
    old_catalog, new_catalog = ExtensionCatalog(old.store), ExtensionCatalog(new.store)
    package = ExtensionReader().read_archive(make_zip({'manifest.json': json.dumps(MANIFEST), 'a.js': '1'}))
    own = old_catalog.install(package=package, is_shared=False)
    new_catalog.install(ExtensionReader().read_archive(make_zip({'manifest.json': json.dumps(MANIFEST | {'name': 'Shared'})})), is_shared=True)
    profile = fill_profile(old, extension_names=[own.name])
    default_path = old.store.determine_browser_path(profile) / 'Default'
    store_path = default_path / 'Extensions' / ('b' * 32) / '2.0_0'
    store_path.mkdir(parents=True)
    (store_path / 'manifest.json').write_text(json.dumps(MANIFEST | {'name': 'From the store', 'key': base64.b64encode(EXTENSION_KEY).decode()}))
    (default_path / 'Secure Preferences').write_text(json.dumps({'extensions': {'settings': {
        'b' * 32: {'location': 1, 'path': f'{"b" * 32}/2.0_0'},
        'c' * 32: {'location': 1, 'path': f'{"c" * 32}/1.0_0'},
        'd' * 32: {'location': 1, 'path': f'{"d" * 32}/1.0_0', 'disable_reasons': [1]},
        'e' * 32: {'location': 5, 'path': '/Applications/Chrome.app/pdf'},
    }}}))
    fake_launches(monkeypatch)
    path, [sent] = await export(old, profile)
    fake_launches(monkeypatch)
    [taken] = await take(new, path)
    id_by_title = {extension.title: extension.extension_id for extension in new_catalog.list_extensions()}
    loaded = [extension.title for extension in new_catalog.list_extensions() if new_catalog.is_loaded(extension, new.store.get_profile('Shop'))]
    assert loaded == ['From the store', 'Sample Wallet']
    assert id_by_title['Sample Wallet'] == own.extension_id
    assert len([note for note in sent.notes if note.startswith('An extension is left out')]) == 1
    assert not [note for note in taken.notes if 'extension' in note]


async def test_worker_moves_with_extension(old: ProfileManager, new: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """Файл, который запускает service worker, едет вместе с расширением: без него расширение на новом компьютере молчит."""
    fields = {'background': {'service_worker': 'sw.js'}, 'update_url': 'https://clients2.google.com/service/update2/crx'}
    package = ExtensionReader().read_archive(make_zip({'manifest.json': json.dumps(MANIFEST | fields), 'sw.js': 'run()'}))
    own = ExtensionCatalog(old.store).install(package=package, is_shared=False)
    fake_launches(monkeypatch)
    path, _ = await export(old, fill_profile(old, extension_names=[own.name]))
    fake_launches(monkeypatch)
    await take(new, path)
    catalog = ExtensionCatalog(new.store)
    [moved] = catalog.list_extensions()
    worker = json.loads((moved.path / 'manifest.json').read_text())['background']['service_worker']
    assert worker != 'sw.js'
    assert (moved.path / worker).exists()
    assert catalog.is_same(package=package, extension=moved)
    assert catalog.find_record(moved.name).updates_itself


async def test_moved_profile_follows_places(old: ProfileManager, new: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """Расширение грузилось по тегу: на новом компьютере оно грузится у профиля и там, а общие расширения берутся и потом."""
    old_catalog, new_catalog = ExtensionCatalog(old.store), ExtensionCatalog(new.store)
    wallet = old_catalog.install(ExtensionReader().read_archive(make_zip({'manifest.json': json.dumps(MANIFEST)})), is_shared=False)
    profile = fill_profile(old, tags=['shop'])
    old_catalog.place(extension=wallet, place=ExtensionPlace(tags=('shop',)))
    fake_launches(monkeypatch)
    path, _ = await export(old, profile)
    fake_launches(monkeypatch)
    await take(new, path)
    later = ExtensionReader().read_archive(make_zip({'manifest.json': json.dumps(MANIFEST | {'name': 'Later'})}))
    new_catalog.install(later, is_shared=True)
    assert [extension.title for extension in new_catalog.list_extensions() if new_catalog.is_loaded(extension, new.store.get_profile('Shop'))] == ['Later', 'Sample Wallet']


async def test_two_profiles_move_apart(old: ProfileManager, new: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """В одном файле два профиля: у каждого свои cookies и свои файлы."""
    profiles = [fill_profile(old, name=name) for name in ('Shop', 'Work')]
    for profile in profiles:
        browser_path = old.store.determine_browser_path(profile)
        (browser_path / 'Default' / 'History').write_text(profile.name)
        write_cookies(browser_path / OLD_FILE, [make_cookie(profile.name)])
    fake_launches(monkeypatch)
    path, _ = await export(old, *profiles)

    class CleanBrowser(FakeBrowser):
        """Браузер, который начинает каждый запуск с пустой памятью."""

        async def launch(self, launcher, **options):
            self.cookies = []

            return await super().launch(launcher, **options)

    browser = CleanBrowser()
    monkeypatch.setattr('antidetect.launcher.Launcher.launch', lambda launcher, **options: browser.launch(launcher, **options))
    monkeypatch.setattr('antidetect.launcher.Launcher.close', lambda launcher, session: browser.close(launcher, session))
    progress = TransferProgress()
    await ProfileImport(new).take(path=path, password=PASSWORD, progress=progress)
    for name in ('Shop', 'Work'):
        browser_path = new.store.determine_browser_path(new.store.get_profile(name))
        assert (browser_path / 'Default' / 'History').read_text() == name
        assert list(read_file(browser_path / OLD_FILE)) == [name]
    assert progress.share == 1.0


@pytest.mark.parametrize('is_windows', [False, True])
async def test_cookies_take_place_of_this_system(old: ProfileManager, new: ProfileManager, monkeypatch: pytest.MonkeyPatch, is_windows: bool):
    """Cookies пишет браузер нового компьютера: на Windows в папку Network и со своим ключом."""
    profile = fill_profile(old)
    fake_launches(monkeypatch)
    path, _ = await export(old, profile)
    browser = fake_launches(monkeypatch)
    browser.is_windows = is_windows
    browser.state = {'os_crypt': {'encrypted_key': 'bmV3'}}
    await take(new, path)
    browser_path = new.store.determine_browser_path(new.store.get_profile('Shop'))
    assert set(read_file(browser_path / (NEW_FILE if is_windows else OLD_FILE))) == {'sid', 'window'}
    assert json.loads((browser_path / 'Local State').read_text())['os_crypt'] == {'encrypted_key': 'bmV3'}


async def test_refused_cookies_are_told(old: ProfileManager, new: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """Браузер не взял одну cookie: профиль есть, остальные на месте, и сказано, какого сайта не хватает."""
    profile = fill_profile(old)
    fake_launches(monkeypatch)
    path, _ = await export(old, profile)
    fake_launches(monkeypatch).refused_names = {'window'}
    [taken] = await take(new, path)
    assert 'The browser here does not take 1 of the cookies: shop.example' in taken.notes


async def test_open_profile_stays(old: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """Профиль открыт здесь или в другой программе: выгрузки нет, файла тоже."""
    profile = fill_profile(old)
    fake_launches(monkeypatch)
    monkeypatch.setattr(ChromeProcess, 'is_running', lambda _: True)
    with pytest.raises(ProfileOpenElsewhereError, match='Shop runs in another program'):
        await export(old, profile)
    monkeypatch.setattr(old, 'is_open', lambda _: True)
    with pytest.raises(ProfileOpenError, match='Shop is open: close it before the export'):
        await export(old, profile)
    assert not list(old.store.data_path.parent.glob('*absprofiles*'))


async def test_one_time_profile_stays_here(old: ProfileManager, new: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """Одноразовый профиль в файл не попадает, а оставленный человеком переезжает как обычный."""
    profile = fill_profile(old, throwaway=True)
    fake_launches(monkeypatch)
    with pytest.raises(TransferError, match='Shop vanishes when it closes: press Keep'):
        await export(old, profile)
    assert not list(old.store.data_path.parent.glob('*absprofiles*'))
    old.store.update_profile(profile_id=profile.profile_id, changes={'throwaway': False})
    path, _ = await export(old, profile)
    [taken] = await take(new, path)
    assert taken.name == 'Shop'


@pytest.mark.parametrize('password', ['', 'short', '1234567'])
async def test_weak_password_is_refused(old: ProfileManager, password: str):
    """Пароль короче восьми знаков: файл не создаётся."""
    with pytest.raises(TransferError, match='8 characters or more'):
        await ProfileExport(old).export(profile_ids=[], path=old.store.data_path / 'x', password=password, progress=TransferProgress())


async def test_broken_export_leaves_nothing(old: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """Браузер не прочитал cookies: ни файла, ни его половины, а прежний файл с этим именем цел."""
    profile = fill_profile(old)
    path = old.store.data_path.parent / 'moved.absprofiles'
    path.write_bytes(b'older file')
    fake_launches(monkeypatch).failure = BrowserUnavailableError('Chrome did not start')
    with pytest.raises(BrowserUnavailableError):
        await export(old, profile)
    assert [child.name for child in path.parent.glob('*absprofiles*')] == ['moved.absprofiles']
    assert path.read_bytes() == b'older file'


@pytest.mark.parametrize('step', ['export', 'import'])
async def test_cancelled_work_leaves_nothing(old: ProfileManager, new: ProfileManager, monkeypatch: pytest.MonkeyPatch, step: str):
    """Человек нажал «Cancel» посреди большого профиля: поток встаёт на ближайшем файле, недописанного нет нигде."""
    fake_launches(monkeypatch)
    profile = fill_profile(old)
    progress = TransferProgress()
    path = old.store.data_path.parent / 'moved.absprofiles'
    work = ProfileExport(old).export([profile.profile_id], path=path, password=PASSWORD, progress=progress)
    if step == 'import':
        await work
        work = ProfileImport(new).take(path=path, password=PASSWORD, progress=progress)
    shares, show = [], progress.show

    def show_slowly(share: float):
        time.sleep(0.02)
        show(share)
        shares.append(share)

    monkeypatch.setattr(progress, 'show', show_slowly)
    task = asyncio.create_task(work)
    while not shares:
        await asyncio.sleep(0.005)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(shares) < 5
    assert [found.name for found in path.parent.glob('moved*')] == (['moved.absprofiles'] if step == 'import' else [])
    assert not new.store.profile_by_id
    assert not list_files(new.store.data_path / 'profiles')
    assert not old.is_open(profile.profile_id)


def make_parts(**profile_fields) -> list[tuple[str, bytes, str]]:
    """Записи обычного файла с одним профилем."""
    packed = PackedProfile(profile=Profile(**({'name': 'Shop'} | profile_fields)))
    contents = PackedContents(titles=[PackedTitle(name='Shop', browser=BrowserKind.CHROME)])

    return [
        ('contents', contents.model_dump_json().encode(), ''),
        ('profile', packed.model_dump_json().encode(), ''),
        ('file', b'x', 'browser/Default/Local Storage/leveldb/CURRENT'),
    ]


@pytest.mark.parametrize('name', [
    '../evil',
    'browser/../../evil',
    'browser/Default/Local Storage/../../../../evil',
    'browser/Default/Local Storage/..\\..\\evil',
    'browser/Default/Local Storage/./CURRENT',
    'browser/Default/Local Storage//CURRENT',
    '/etc/evil',
    'C:/evil',
    'browser/Default/Local Storage/a:stream',
    'browser/Default/Local Storage/con',
    'browser/Default/Local Storage/nul.txt',
    'browser/Default/Local Storage/a.',
    'browser/Default/Local Storage/a\x00b',
    'browser/Default/Local Storage/' + 'a' * 300,
    'browser/Default/Login Data',
    'browser/Default/Secure Preferences',
    'browser/Local State',
    'profile.json',
    'importing',
    'browser/Default/Local Storage/leveldb/current',
    'browser/Default/Local Storage/leveldb/CURRENT/child',
    '',
])
async def test_name_never_leaves_profile(new: ProfileManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str):
    """Файл под верным паролем с чужими путями: ошибка, а на диске ничего нового ни в папке данных, ни рядом."""
    fake_launches(monkeypatch)
    path = write_parts(tmp_path / 'file', [*make_parts(), ('file', b'evil', name)])
    before = list_files(tmp_path)
    with pytest.raises(SealedFileError, match='damaged or not whole'):
        await take(new, path)
    assert list_files(tmp_path) == before
    assert not list(new.store.profiles_path.iterdir())
    assert not new.store.list_profiles()


@pytest.mark.parametrize('parts', [
    pytest.param([], id='nothing'),
    pytest.param(make_parts()[1:], id='no contents'),
    pytest.param(make_parts()[:1], id='no profile'),
    pytest.param([*make_parts(), make_parts()[1]], id='one more profile'),
    pytest.param([*make_parts(), make_parts()[0]], id='second contents'),
    pytest.param([make_parts()[0], make_parts()[2], make_parts()[1]], id='file before profile'),
    pytest.param([('contents', b'{}', '')], id='empty contents'),
    pytest.param([make_parts()[0], ('profile', b'{"profile": {}}', '')], id='profile without name'),
    pytest.param(make_parts(fingerprint_config={'unknown_key': 1}), id='unknown key'),
])
async def test_wrong_records_leave_nothing(new: ProfileManager, tmp_path: Path, parts: list):
    """Записи не те или не в том порядке: ошибка до первой записи на диск."""
    path = write_parts(tmp_path / 'file', parts)
    before = list_files(tmp_path)
    with pytest.raises(SealedFileError, match='damaged or not whole'):
        await take(new, path)
    assert list_files(tmp_path) == before


@pytest.mark.parametrize('head', [
    b'\xff\xff\xff\xff',
    b'\x00\x00\x00\x02{}',
    len(b'{"kind":"file","size":99999999999,"name":"history.jsonl"}').to_bytes(4, 'big') + b'{"kind":"file","size":99999999999,"name":"history.jsonl"}',
    len(b'{"kind":"file","size":-1,"name":"history.jsonl"}').to_bytes(4, 'big') + b'{"kind":"file","size":-1,"name":"history.jsonl"}',
    len(b'{"kind":"link","size":1,"name":"history.jsonl"}').to_bytes(4, 'big') + b'{"kind":"link","size":1,"name":"history.jsonl"}',
])
async def test_lying_size_leaves_nothing(new: ProfileManager, tmp_path: Path, head: bytes):
    """Запись обещает больше, чем есть в файле, или это ссылка: ни памяти, ни диска она не займёт."""
    sealed = SealedWriter(path=tmp_path / 'file', password=PASSWORD, version='5.4.0')
    writer = PartWriter(sealed)
    for kind, content, name in make_parts():
        writer.write_content(kind=kind, content=content, name=name)
    sealed.write(head)
    sealed.finish()
    before = list_files(tmp_path)
    with pytest.raises(SealedFileError, match='damaged or not whole'):
        await take(new, tmp_path / 'file')
    assert list_files(tmp_path) == before


async def test_file_of_newer_app(new: ProfileManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Файл новой версии приложения: сказано обновиться, а не «испорчен»."""
    monkeypatch.setattr('antidetect.__version__', '99.0.0')
    path = write_parts(tmp_path / 'file', make_parts())
    monkeypatch.undo()
    with pytest.raises(NewerFileError, match='from version 99.0.0: update the app on this computer first'):
        await take(new, path)


async def test_settings_file_is_named(new: ProfileManager, tmp_path: Path):
    """Файл настроек вместо профилей: сказано, что его берут в настройках, пароль тут ни при чём."""
    sealed = SealedWriter(path=tmp_path / 'file', password=PASSWORD, version='6.2.0', format_number=SEALED_CONFIG_FORMAT)
    sealed.finish()
    with pytest.raises(SealedFileError, match='import it in Settings'):
        await take(new, tmp_path / 'file', password='')


@pytest.mark.parametrize(('version', 'version_here', 'reason'), [
    ('160.0.8200.1', '159.0.8154.113', 'Shop comes from Chrome 160, and this computer has 159: update Chrome here first'),
    ('159.0.8154.200', '159.0.8154.113', None),
    ('158.0.1.1', '159.0.8154.113', None),
    ('', '159.0.8154.113', None),
    ('160.0.8200.1', None, None),
])
async def test_newer_browser_data_is_not_spoiled(
    new: ProfileManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    version: str,
    version_here: str | None,
    reason: str | None,
):
    """Данные нового Chrome старый стёр бы молча: импорт говорит обновить браузер и ничего не пишет."""
    contents = PackedContents(titles=[PackedTitle(name='Shop', browser=BrowserKind.CHROME, browser_version=version)])
    path = write_parts(tmp_path / 'file', [('contents', contents.model_dump_json().encode(), ''), *make_parts()[1:]])
    monkeypatch.setattr(ChromeSetup, 'find_browser_version', lambda *_: version_here)
    if not reason:
        assert (await take(new, path))[0].name == 'Shop'
        return

    with pytest.raises(NewerFileError, match=reason):
        await take(new, path)
    assert not new.store.list_profiles()


async def test_missing_browser_is_named(new: ProfileManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Нет Google Chrome: сказано, что поставить, профиль без браузера не появляется."""
    path = write_parts(tmp_path / 'file', make_parts())
    monkeypatch.setattr(ChromeSetup, 'find_chrome_path', lambda _: None)
    with pytest.raises(TransferError, match='Shop: Google Chrome is not installed'):
        await take(new, path)
    assert not new.store.list_profiles()


async def test_wrong_password_leaves_nothing(new: ProfileManager, tmp_path: Path):
    """Опечатка в пароле: можно ввести ещё раз, на диске ничего."""
    path = write_parts(tmp_path / 'file', make_parts())
    before = list_files(tmp_path)
    with pytest.raises(WrongPasswordError):
        await take(new, path, password='correct hors')
    assert list_files(tmp_path) == before
    assert (await take(new, path))[0].name == 'Shop'


async def test_full_disk_is_named(new: ProfileManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Места нет: сказано, сколько освободить, до первой записи."""
    path = write_parts(tmp_path / 'file', make_parts())
    monkeypatch.setattr('shutil.disk_usage', lambda _: type('Usage', (), {'free': 100})())
    with pytest.raises(OSError, match='free up 0.5 GB'):
        await take(new, path)
    assert not list(new.store.profiles_path.iterdir())


async def test_failure_midway_keeps_whole_profiles(old: ProfileManager, new: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """Браузер отказал на втором профиле: первый цел и назван, от второго нет и папки."""
    profiles = [fill_profile(old, name=name) for name in ('Shop', 'Work')]
    fake_launches(monkeypatch)
    path, _ = await export(old, *profiles)
    browser = fake_launches(monkeypatch)
    browser.on_close = lambda: setattr(browser, 'failure', BrowserUnavailableError('Chrome did not start'))
    with pytest.raises(TransferError, match='The import stopped after Shop: Chrome did not start'):
        await take(new, path)
    assert [profile.name for profile in new.store.list_profiles()] == ['Shop']
    assert len(list(new.store.profiles_path.iterdir())) == 1


@pytest.mark.parametrize('step', ['export', 'import'])
async def test_cut_import_goes_without_window(
        old: ProfileManager, new: ProfileManager, monkeypatch: pytest.MonkeyPatch, step: str,
):
    """Импорт убит, а дальше работают только команды и скрипты: чужие входы стирает следующий импорт или экспорт."""
    fake_launches(monkeypatch)
    path, _ = await export(old, fill_profile(old))
    folder = new.store.profiles_path / 'ab12cd34'
    ImportFolders(new.store).create(folder).close()
    (folder / 'two-factor.json').write_text(TWO_FACTOR_KEY)
    await (take(new, path) if step == 'import' else export(new, fill_profile(new)))
    assert not folder.exists()
    assert not list((new.store.data_path / 'transfers').iterdir())


@pytest.mark.skipif(sys.platform == 'win32', reason='Windows makes links only for an administrator')
def test_links_stay(old: ProfileManager, tmp_path: Path):
    """Ссылка в папке данных сайтов не уводит в файл чужой файл компьютера."""
    profile = fill_profile(old)
    browser_path = old.store.determine_browser_path(profile)
    (tmp_path / 'private.txt').write_text('private')
    (browser_path / 'Default' / 'Local Storage' / 'link').symlink_to(tmp_path / 'private.txt')
    (browser_path / 'Default' / 'IndexedDB' / 'folder').symlink_to(tmp_path)
    names = MovedFiles().list_paths(profile_path=old.store.determine_profile_path(profile), browser_path=browser_path)
    assert set(names) == {f'browser/{name}' for name in SITE_FILES}


SHOWN_KEYS: dict[str, JsonValue] = {'gpu_renderer': 'Apple M4 Pro', 'hardware_concurrency': 14, 'screen_width': 1728, 'color_depth': 30}


@pytest.mark.parametrize(('platform', 'claims_screen', 'here', 'pinned'), [
    (FingerprintPlatform.MACOS, True, SHOWN_KEYS, {}),
    (FingerprintPlatform.MACOS, True, SHOWN_KEYS | {'gpu_renderer': 'Apple M1', 'color_depth': 24}, {'gpu_renderer': 'Apple M4 Pro', 'color_depth': 30}),
    (FingerprintPlatform.MACOS, False, {'gpu_renderer': 'Apple M1'}, {'gpu_renderer': 'Apple M4 Pro', 'hardware_concurrency': 14}),
    (FingerprintPlatform.WINDOWS, False, {}, SHOWN_KEYS),
])
def test_device_stays_same(
    new: ProfileManager,
    monkeypatch: pytest.MonkeyPatch,
    platform: FingerprintPlatform,
    claims_screen: bool,
    here: dict[str, JsonValue],
    pinned: dict[str, JsonValue],
):
    """Новый компьютер показал бы другое: прежние значения закреплены. Настоящий экран окна на своей ОС остаётся настоящим."""
    monkeypatch.setattr(sys, 'platform', 'darwin')
    monkeypatch.setattr(MovedIdentity, 'find_identity', lambda *_: ShownIdentity(platform=platform, keys=here))
    profile = Profile(name='Shop', browser=BrowserKind.ABS, claims_screen=claims_screen, fingerprint_config={'noise': True})
    kept = MovedIdentity(new.store.settings).keep(profile=profile, identity=ShownIdentity(platform=platform, keys=SHOWN_KEYS))
    assert kept.fingerprint_config == pinned | {'noise': True}
    assert kept.fingerprint_platform is (None if platform is FingerprintPlatform.MACOS else platform)


@pytest.mark.parametrize('browser', [BrowserKind.CHROME, BrowserKind.CHROMIUM])
def test_chrome_shows_this_computer(new: ProfileManager, browser: BrowserKind):
    """У Chrome и Chromium нет своего устройства, переносить нечего."""
    assert MovedIdentity(new.store.settings).find_identity(Profile(name='Shop', browser=browser)) is None


def test_own_device_of_pc_is_described(new: ProfileManager, host_pc, monkeypatch: pytest.MonkeyPatch):
    """Профиль ABS со своей системой на Windows едет без экрана: библиотеки Мака здесь нет, и её никто не зовёт."""
    monkeypatch.setattr('antidetect.device.ctypes.CDLL', Mock(side_effect=FileNotFoundError('CoreGraphics')))
    identity = MovedIdentity(new.store.settings).find_identity(Profile(name='Shop', browser=BrowserKind.ABS, device='windows-rtx-3060'))
    assert identity.platform is FingerprintPlatform.WINDOWS
    assert identity.keys
    assert not SCREEN_KEYS & identity.keys.keys()


def test_foreign_device_is_described(new: ProfileManager, abs_state, monkeypatch: pytest.MonkeyPatch):
    """Windows на Маке: в файл идут устройство и экран, которые видят сайты, и на Linux они те же."""
    abs_state(has_abs=True)
    monkeypatch.setattr(sys, 'platform', 'darwin')
    profile = Profile(name='Shop', browser=BrowserKind.ABS, fingerprint_platform=FingerprintPlatform.WINDOWS, seed=5, last_started_headless=True)
    moved = MovedIdentity(new.store.settings)
    identity = moved.find_identity(profile)
    assert identity.platform is FingerprintPlatform.WINDOWS
    assert {'gpu_renderer', 'hardware_concurrency', 'device_memory', 'screen_width'} <= set(identity.keys)
    assert not SCREEN_KEYS - {'screen_width', 'screen_height', 'force_device_scale_factor'} & set(identity.keys)
    monkeypatch.setattr(sys, 'platform', 'linux')
    assert moved.keep(profile=profile, identity=identity).fingerprint_config == {}
