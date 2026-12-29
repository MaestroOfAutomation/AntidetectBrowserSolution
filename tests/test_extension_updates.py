"""Самообновление расширений: раз в сутки, с проверкой подписи, без новых прав втихую и с возвратом прежней версии."""

import json
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import NamedTuple
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from antidetect import web_store
from antidetect.browser import ChromeProcess
from antidetect.extension_files import ExtensionFormatError, ExtensionReader
from antidetect.extension_updates import ExtensionUpdater
from antidetect.extensions import ExtensionCatalog
from antidetect.launcher import BrowserSession, Launcher
from antidetect.manager import ProfileManager
from antidetect.own_ip import LostProxyError
from antidetect.store import Store
from antidetect.structures import Extension, ExtensionPlace, GeoInfo, Profile, utc_now
from tests.crx_tools import make_crx
from tests.test_extensions import make_folder, make_zip, open_wallet
from tests.test_manager import make_session
from tests.test_web_store import EXTENSION_ID

UPDATE_URL = 'https://clients2.google.com/service/update2/crx'
ANSWER = """<?xml version="1.0" encoding="UTF-8"?>
<gupdate xmlns="http://www.google.com/update2/response" protocol="2.0" server="prod">{apps}</gupdate>"""


def make_version(version: str, **fields: object) -> bytes:
    """Файл магазина с этой версией."""
    manifest = {'manifest_version': 3, 'name': 'Store Wallet', 'version': version, 'update_url': UPDATE_URL}

    return make_crx(make_zip({'manifest.json': json.dumps(manifest | fields), 'page.js': f'run("{version}")'}))


class FakeStore:
    """Магазин: какая версия у него есть, что он отдаёт и о чём его спрашивали."""

    def __init__(self):
        self.version = '2.0.0'
        self.status = 'ok'
        self.content = make_version('2.0.0')
        self.questions: list[str] = []
        self.downloads = 0

    def publish(self, version: str, **fields: object):
        """Выпускает новую версию."""
        self.version = version
        self.content = make_version(version, **fields)

    async def check(self, request: web.Request) -> web.Response:
        """Ответ о версиях: своя версия у спрашивающего не новее, значит обновления нет."""
        apps = ''
        for question in request.query.getall('x'):
            self.questions.append(question)
            extension_id = question.split('&')[0].removeprefix('id=')
            update = f'<updatecheck status="ok" version="{self.version}"/>'
            if f'v={self.version}&' in question:
                update = '<updatecheck status="noupdate"/>'
            apps += f'<app appid="{extension_id}" status="{self.status}">{update if self.status == "ok" else ""}</app>'

        return web.Response(text=ANSWER.format(apps=apps), content_type='text/xml')

    async def give(self, request: web.Request) -> web.Response:
        """Файл расширения."""
        self.downloads += 1

        return web.Response(body=self.content)


@pytest.fixture
async def shop(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[FakeStore]:
    """Магазин на этом компьютере вместо настоящего."""
    fake = FakeStore()
    app = web.Application()
    app.router.add_get('/check', fake.check)
    app.router.add_get('/crx', fake.give)
    async with TestServer(app) as server:
        monkeypatch.setattr(web_store, 'WEB_STORE_CHECK_URL', f'{server.make_url("/check")}?v={{version}}')
        monkeypatch.setattr(web_store, 'WEB_STORE_URL', f'{server.make_url("/crx")}?v={{version}}&id={{extension_id}}')
        yield fake


@pytest.fixture
def store(tmp_path: Path) -> Store:
    """Папка данных с профилем Shop."""
    store = Store(tmp_path / 'data')
    store.save_profile(Profile(profile_id='shop', name='Shop'))

    return store


@pytest.fixture
def updater(store: Store) -> ExtensionUpdater:
    """Обновления этой папки данных."""
    return ExtensionUpdater(store)


@pytest.fixture
def wallet(updater: ExtensionUpdater) -> Extension:
    """Кошелёк из магазина, версия 2.0.0, обновляется сам и грузится во всех профилях."""
    package = ExtensionReader().read_archive(make_version('2.0.0'))
    wallet = updater.catalog.install(package=package, is_shared=False)
    updater.catalog.change_record(name=wallet.name, changes={'updates_itself': True})
    updater.catalog.place(extension=wallet, place=ExtensionPlace(every_profile=True))

    return wallet


class FakeStart(NamedTuple):
    """Запуск браузера: версия расширения в этот миг, просьба о запуске и сессия."""

    version: str
    fields: dict[str, object]
    session: BrowserSession


@pytest.fixture
def browsers(updater: ExtensionUpdater, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[FakeStart]:
    """Запуски браузера, который открывает расширение только версии 2.0.0."""
    starts: list[FakeStart] = []

    async def launch(_launcher: Launcher, **fields) -> BrowserSession:
        version = read_version(updater.catalog)
        session = make_session(tmp_path, fields['profile'], pages=[], headless=True)
        session.plan = session.plan._replace(extension_paths=fields['extension_paths'] if version == '2.0.0' else [])
        starts.append(FakeStart(version=version, fields=fields, session=session))

        return session

    monkeypatch.setattr(Launcher, 'launch', launch)
    monkeypatch.setattr(Launcher, 'keep_session_cookies', AsyncMock())

    return starts


def read_version(catalog: ExtensionCatalog) -> str:
    """Версия, которую загрузит браузер."""
    [extension] = catalog.list_extensions()

    return extension.version


async def test_update_installs_itself(shop: FakeStore, updater: ExtensionUpdater, wallet: Extension):
    """Новая версия скачана и стоит: id, папка и место прежние, спросили версию один раз, а файл убран."""
    shop.publish('2.10.0')
    await updater.check()
    assert read_version(updater.catalog) == '2.0.0'
    assert updater.install_ready()
    [updated] = updater.catalog.list_extensions()
    assert updated == wallet._replace(version='2.10.0', is_shared=True)
    assert updated.extension_id == EXTENSION_ID
    assert shop.questions == [f'id={EXTENSION_ID}&v=2.0.0&uc']
    assert not updater.catalog.determine_update_file(wallet).exists()
    await updater.check()
    assert (shop.downloads, updater.install_ready()) == (1, False)


async def test_day_between_checks(shop: FakeStore, updater: ExtensionUpdater, wallet: Extension):
    """Магазин спрашивают раз в сутки, а расширение не из магазина его не касается."""
    updater.catalog.add(package=open_wallet(), is_shared=False)
    assert updater.is_due()
    await updater.check()
    assert not updater.is_due()
    assert len(shop.questions) == 1
    updater.catalog.change_record(name=wallet.name, changes={'checked_at': utc_now() - timedelta(hours=25)})
    assert updater.is_due()


async def test_older_extension_waits_for_person(shop: FakeStore, updater: ExtensionUpdater, wallet: Extension):
    """Расширение поставили до 6.0 или файлом: приложение говорит о новой версии, но само её не ставит."""
    updater.catalog.change_record(name=wallet.name, changes={'updates_itself': False})
    shop.publish('2.1.0')
    await updater.check()
    assert updater.catalog.find_record(wallet.name).new_version == '2.1.0'
    assert (shop.downloads, updater.install_ready()) == (0, False)
    await updater.update(wallet)
    assert read_version(updater.catalog) == '2.1.0'
    assert updater.catalog.find_record(wallet.name).new_version == ''


async def test_killed_download_asks_too(shop: FakeStore, updater: ExtensionUpdater, wallet: Extension):
    """Приложение убили между записью файла и записью прав: версия с новыми правами не встаёт, а спрашивает."""
    path = updater.catalog.determine_update_file(wallet)
    path.parent.mkdir()
    path.write_bytes(make_version('2.1.0', permissions=['proxy', 'cookies']))
    assert not updater.install_ready()
    record = updater.catalog.find_record(wallet.name)
    assert (record.new_version, record.new_rights) == ('2.1.0', ['proxy', 'cookies'])
    assert read_version(updater.catalog) == '2.0.0'


async def test_older_file_asks_nothing(shop: FakeStore, updater: ExtensionUpdater, wallet: Extension):
    """Человек сам поставил 3.0 из файла, пока 2.1.0 с новыми правами ждала: о старой версии приложение не спрашивает."""
    path = updater.catalog.determine_update_file(wallet)
    path.parent.mkdir()
    path.write_bytes(make_version('2.1.0', permissions=['proxy']))
    package = ExtensionReader().read_archive(make_version('3.0.0'))
    updater.catalog.replace(package=package, old=wallet)
    assert not updater.install_ready()
    assert not updater.catalog.find_record(wallet.name).new_rights
    assert not path.exists()


@pytest.mark.parametrize('content', [None, '{"store-wallet": ', '[1]'])
async def test_lost_list_asks_too(
    shop: FakeStore,
    updater: ExtensionUpdater,
    wallet: Extension,
    content: str | None,
):
    """Список расширений пропал или испорчен: ждавшая ответа версия спрашивает снова, испорченный файл отложен."""
    shop.publish('2.1.0', permissions=['proxy'])
    await updater.check()
    path = updater.store.data_path / 'extensions.json'
    path.unlink() if content is None else path.write_text(content, encoding='utf-8')
    assert not updater.install_ready()
    assert updater.catalog.find_record(wallet.name).new_rights == ['proxy']
    broken = [path.read_text(encoding='utf-8') for path in updater.store.data_path.glob('extensions.json.broken-*')]
    assert broken == ([] if content is None else [content])


async def test_newer_version_asks_again(shop: FakeStore, updater: ExtensionUpdater, wallet: Extension):
    """Пока человек думал над 2.1.0, скачалась 2.2.0 с другими правами: его согласие на неё не действует."""
    shop.publish('2.1.0', permissions=['cookies'])
    await updater.check()
    shop.publish('2.2.0', permissions=['cookies', 'proxy', 'debugger'])
    await updater.check()
    await updater.accept(extension=wallet, rights=['cookies'])
    record = updater.catalog.find_record(wallet.name)
    assert (record.new_version, set(record.new_rights)) == ('2.2.0', {'cookies', 'proxy', 'debugger'})
    assert read_version(updater.catalog) == '2.0.0'
    await updater.accept(extension=wallet, rights=record.new_rights)
    record = updater.catalog.find_record(wallet.name)
    assert (read_version(updater.catalog), record.new_rights, record.allowed_rights) == ('2.2.0', [], [])


async def test_consent_outlives_open_profile(
    shop: FakeStore,
    updater: ExtensionUpdater,
    wallet: Extension,
    monkeypatch: pytest.MonkeyPatch,
):
    """Человек согласился, но профиль открыт: после его закрытия версия встаёт без второго вопроса."""
    shop.publish('2.1.0', permissions=['proxy'])
    await updater.check()
    with monkeypatch.context() as patch:
        patch.setattr(ChromeProcess, 'is_running', lambda process: True)
        await updater.accept(extension=wallet, rights=['proxy'])
        assert read_version(updater.catalog) == '2.0.0'
    assert not updater.catalog.find_record(wallet.name).new_rights
    assert updater.install_ready()
    assert read_version(updater.catalog) == '2.1.0'


@pytest.mark.parametrize(('profile_ids', 'rights'), [
    (('shop', 'ads'), ['web_accessible_resources']),
    (('shop',), []),
])
async def test_seen_version_waits_for_consent(
    shop: FakeStore,
    updater: ExtensionUpdater,
    wallet: Extension,
    profile_ids: tuple[str, ...],
    rights: list[str],
):
    """Новую версию видят сайты, она свяжет профили: сама она ставится, только когда профиль один."""
    updater.store.save_profile(Profile(name='Ads', profile_id='ads'))
    updater.catalog.place(extension=wallet, place=ExtensionPlace(profile_ids=profile_ids))
    resources = [{'resources': ['*'], 'matches': ['*://*/*']}]
    shop.publish('2.1.0', web_accessible_resources=resources)
    await updater.check()
    assert updater.catalog.find_record(wallet.name).new_rights == rights
    assert updater.install_ready() == (not rights)


@pytest.mark.parametrize('is_accepted', [True, False])
async def test_new_rights_wait_for_consent(
    shop: FakeStore,
    updater: ExtensionUpdater,
    wallet: Extension,
    is_accepted: bool,
):
    """Новая версия просит новые права: она ждёт человека, а отказ помнится, пока магазин не выпустит следующую."""
    shop.publish('2.1.0', permissions=['proxy', 'storage'])
    await updater.check()
    assert not updater.install_ready()
    record = updater.catalog.find_record(wallet.name)
    assert (record.new_version, record.new_rights) == ('2.1.0', ['proxy'])
    if is_accepted:
        await updater.accept(extension=wallet, rights=['proxy'])
        assert read_version(updater.catalog) == '2.1.0'
        return

    updater.refuse(extension=wallet, version='2.1.0')
    await updater.check()
    assert updater.catalog.find_record(wallet.name).new_version == ''
    assert (read_version(updater.catalog), updater.install_ready()) == ('2.0.0', False)
    shop.publish('2.2.0')
    await updater.check()
    assert updater.install_ready()


async def test_open_profile_delays_update(
    shop: FakeStore,
    updater: ExtensionUpdater,
    wallet: Extension,
    monkeypatch: pytest.MonkeyPatch,
):
    """Под открытым браузером файлы не меняются: обновление ждёт и ставится при следующем старте профиля."""
    shop.publish('2.1.0')
    await updater.check()
    with monkeypatch.context() as patch:
        patch.setattr(ChromeProcess, 'is_running', lambda process: True)
        assert not updater.install_ready()
    assert read_version(updater.catalog) == '2.0.0'
    off = updater.store.save_profile(Profile(name='Off', extensions=False))
    assert not updater.install_ready(off)
    assert updater.install_ready(updater.store.get_profile('shop'))
    assert read_version(updater.catalog) == '2.1.0'


@pytest.mark.parametrize('content', [
    make_version('2.1.0')[:-1] + b'!',
    b'<html>Sign in to Wi-Fi</html>',
    make_version('1.9.0'),
])
async def test_wrong_file_is_not_installed(
    shop: FakeStore,
    updater: ExtensionUpdater,
    wallet: Extension,
    content: bytes,
):
    """Подменённый файл, чужой ответ и версия старше: прежняя остаётся, проверка других не сорвана."""
    shop.publish('2.1.0')
    shop.content = content
    await updater.check()
    assert not updater.install_ready()
    assert read_version(updater.catalog) == '2.0.0'
    assert not updater.is_due()


async def test_file_changed_on_disk_is_refused(shop: FakeStore, updater: ExtensionUpdater, wallet: Extension):
    """Скачанный файл поменяли на диске до установки: подпись проверяют ещё раз, файл выброшен."""
    shop.publish('2.1.0')
    await updater.check()
    updater.catalog.determine_update_file(wallet).write_bytes(make_version('2.1.0')[:-1] + b'!')
    assert not updater.install_ready()
    assert not updater.catalog.determine_update_file(wallet).exists()
    assert read_version(updater.catalog) == '2.0.0'


@pytest.mark.parametrize(('status', 'is_gone'), [('error-unknownApplication', True), ('restricted', False)])
async def test_extension_gone_from_store(
    shop: FakeStore,
    updater: ExtensionUpdater,
    wallet: Extension,
    status: str,
    is_gone: bool,
):
    """Магазин убрал расширение: оно грузится дальше, а человек об этом узнаёт."""
    shop.status = status
    await updater.check()
    assert updater.catalog.find_record(wallet.name).is_gone == is_gone
    assert read_version(updater.catalog) == '2.0.0'


async def test_broken_version_goes_back(shop: FakeStore, updater: ExtensionUpdater, wallet: Extension):
    """Браузер не открыл новую версию: прежняя вернулась с тем же id, и та же новая больше не ставится."""
    shop.publish('2.1.0')
    await updater.check()
    updater.install_ready()
    paths = updater.store.list_extension_paths(updater.store.get_profile('shop'))
    assert updater.settle(paths=paths, opened_paths=[])
    [returned] = updater.catalog.list_extensions()
    assert returned == wallet._replace(is_shared=True)
    assert updater.catalog.find_record(wallet.name).refused_version == '2.1.0'
    await updater.check()
    assert not updater.install_ready()
    assert not updater.settle(paths=paths, opened_paths=[])
    assert [path.name for path in wallet.path.parent.iterdir()] == [wallet.name]


async def test_opened_version_stays(shop: FakeStore, updater: ExtensionUpdater, wallet: Extension):
    """Новая версия открылась: прежняя удалена, и сбой после этого её уже не трогает."""
    shop.publish('2.1.0')
    await updater.check()
    updater.install_ready()
    paths = updater.store.list_extension_paths(updater.store.get_profile('shop'))
    assert not updater.settle(paths=[], opened_paths=[])
    assert not updater.settle(paths=paths, opened_paths=paths)
    assert not updater.settle(paths=paths, opened_paths=[])
    assert read_version(updater.catalog) == '2.1.0'


async def test_two_updates_without_start(shop: FakeStore, updater: ExtensionUpdater, wallet: Extension):
    """Две новые версии подряд без единого старта: вернётся та, которая точно открывалась."""
    for version in ('2.1.0', '2.2.0'):
        shop.publish(version)
        await updater.check()
        assert updater.install_ready()
    paths = updater.store.list_extension_paths(updater.store.get_profile('shop'))
    assert updater.settle(paths=paths, opened_paths=[])
    assert read_version(updater.catalog) == '2.0.0'


def test_stopped_update_is_repaired(updater: ExtensionUpdater, wallet: Extension):
    """Питание пропало между двумя переименованиями: расширение на месте после следующего запуска приложения."""
    previous_path = updater.catalog.determine_previous_path(wallet)
    wallet.path.rename(previous_path)
    assert not updater.catalog.list_extensions()
    updater.catalog.return_lost()
    assert read_version(updater.catalog) == '2.0.0'
    assert not previous_path.exists()


async def test_linked_folder_is_left_alone(shop: FakeStore, updater: ExtensionUpdater, tmp_path: Path):
    """Разработчик дал ссылку на свою папку: её файлы приложение не меняет, хотя ключ в ней из магазина."""
    source = make_folder(tmp_path / 'work', json.loads(
        ExtensionReader().read_archive(make_version('1.0')).read_file('manifest.json'),
    ) | {'key': 'QUFB'})
    updater.store.extensions_path.mkdir(parents=True)
    (updater.store.extensions_path / 'own').symlink_to(source)
    assert updater.catalog.list_extensions()[0].is_from_store
    assert not updater.list_updatable()


async def test_store_without_answer(updater: ExtensionUpdater, wallet: Extension, monkeypatch: pytest.MonkeyPatch):
    """Магазин недоступен: расширения работают дальше, а проверка остаётся за собой должна."""
    monkeypatch.setattr(web_store, 'WEB_STORE_CHECK_URL', 'http://127.0.0.1:1/?v={version}')
    with pytest.raises(ExtensionFormatError, match='does not answer'):
        await updater.check()
    assert updater.is_due()


async def test_browser_starts_again_with_old_version(
    shop: FakeStore,
    updater: ExtensionUpdater,
    wallet: Extension,
    browsers: list[FakeStart],
):
    """Профиль просят открыть: обновление ставится, браузер его не берёт, и открывается браузер с прежней версией."""
    shop.publish('2.1.0')
    await updater.check()
    manager = ProfileManager(updater.store.data_path)
    await manager.start('shop', headless=True)
    assert [browser.version for browser in browsers] == ['2.1.0', '2.0.0']
    assert [browser.session.context.is_closed for browser in browsers] == [True, False]
    assert manager.determine_state('shop').session is browsers[1].session
    await manager.stop('shop')


@pytest.mark.parametrize('is_allowed', [True, False])
async def test_second_start_keeps_consent(
    shop: FakeStore,
    updater: ExtensionUpdater,
    wallet: Extension,
    browsers: list[FakeStart],
    is_allowed: bool,
):
    """
    У профиля пропал прокси, и человек разрешил свой IP на этот раз. Второй браузер, с прежней версией расширения,
    открывается с тем же согласием и с тем же выбором. Без согласия не открывается ни один.
    """
    updater.store.update_profile('shop', {'needs_proxy': True})
    shop.publish('2.1.0')
    await updater.check()
    manager = ProfileManager(updater.store.data_path)
    start = manager.start(
        profile_id='shop',
        headless=True,
        cdp=True,
        opens_pages=False,
        known_geo=GeoInfo(ip='198.51.100.1', country_code='DE', city='Berlin', timezone='Europe/Berlin'),
        allow_own_ip=is_allowed,
        is_warm_up=True,
        allow_older_browser=True,
    )
    if not is_allowed:
        with pytest.raises(LostProxyError):
            await start
        assert not browsers
        return

    session = await start
    first, second = browsers
    assert (first.version, second.version) == ('2.1.0', '2.0.0')
    assert first.fields == second.fields
    assert all(first.fields[name] is True for name in ('cdp', 'muted', 'allow_older_browser'))
    assert session is second.session
    assert session.left_tabs == []
    await manager.stop('shop')
