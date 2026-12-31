import asyncio
import contextlib
import os
import re
import shutil
import socket
import sys
import types
from collections.abc import Callable, Coroutine, Generator
from datetime import timedelta
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from loguru import logger
from patchright.async_api import (
    Error as PlaywrightError,
    async_playwright,
)

from antidetect.browser import BrowserUnavailableError, ChromeSetup, OpenInContainerError
from antidetect.constants import REROUTE_S_BY_HOST
from antidetect.display import VirtualDisplay
from antidetect.geo import GeoLocator, GeoLookupError
from antidetect.launcher import LAUNCH_ERRORS, BrowserSession, ExitMovedError, Launcher
from antidetect.manager import (
    ProfileAlreadyRunningError,
    ProfileManager,
    ProfileOpenElsewhereError,
    ProfileStartCancelledError,
)
from antidetect.metal_cache import MetalCache
from antidetect.store import ProfileNotFoundError, ProxyNotFoundError, Store
from antidetect.structures import (
    BrowserKind,
    ExitFailure,
    ExitState,
    GeoInfo,
    HistoryEventKind,
    OldFingerprint,
    Profile,
    ProfileFields,
    ProfileStatus,
    Proxy,
    ProxyCheck,
    ProxyEntry,
    Settings,
    StickyExit,
    utc_now,
)
from tests.conftest import run_program
from tests.provider_proxy import ProviderProxy


class FakePage:
    """Вкладка с адресом."""

    def __init__(self, url: str):
        self.url = url

    def on(self, event: str, handler):
        """Страниц вкладка в тесте не меняет, подписка не нужна."""


class FakeContext:
    """Контекст patchright без браузера: вкладки задаёт тест."""

    browser = SimpleNamespace(version='159.0.8154.113')

    def __init__(self, pages: list[FakePage]):
        self.pages = pages
        self.is_closed = False

    def on(self, event: str, handler):
        """Сам браузер в тесте не закрывается, подписка не нужна."""

    async def close(self):
        """Запоминает, что браузер закрыли."""
        self.is_closed = True


class FakePlaywright:
    """patchright без драйвера."""

    _impl_obj = MagicMock()

    async def stop(self):
        """Останавливать нечего."""


def make_session(tmp_path: Path, profile: Profile, pages: list[FakePage], headless: bool) -> BrowserSession:
    """Сессия профиля без настоящего Chrome."""
    plan = ChromeSetup(Settings()).generate_plan(
        profile=profile,
        user_data_dir=tmp_path / 'browser',
        proxy=None,
        browser_proxy=None,
        geo=None,
        headless=headless,
        cdp=False,
        extension_paths=[],
    )

    return BrowserSession(
        plan=plan,
        playwright=FakePlaywright(),
        context=FakeContext(pages),
        relay=None,
        display=None,
        proxy_check=None,
    )


async def start_fake(
    manager: ProfileManager,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    pages: list[FakePage],
    headless: bool,
    is_throwaway: bool = False,
) -> tuple[Profile, BrowserSession]:
    """Запускает профиль Shop с подставной сессией вместо Chrome."""
    manager.tab_interval_s = 0.01
    profile = manager.store.save_profile(Profile(name='Shop', throwaway=is_throwaway))
    session = make_session(tmp_path, profile, pages=pages, headless=headless)

    async def launch(**_) -> BrowserSession:
        return session

    monkeypatch.setattr(manager, '_launch', launch)
    await manager.start(profile.profile_id, headless=headless)

    return profile, session


@pytest.mark.parametrize(
    ('browser', 'version'),
    [
        (BrowserKind.ABS, '159.0.8154.113-2'),
        (BrowserKind.CHROME, '159.0.8154.113'),
    ],
)
def test_session_knows_build_of_abs(tmp_path: Path, host_mac: Callable, browser: BrowserKind, version: str):
    """Номер сборки abs есть только в имени её папки, сам браузер называет одну версию Chromium."""
    host_mac(abs_version='159.0.8154.113-2')
    session = make_session(tmp_path, Profile(name='Shop', browser=browser), pages=[], headless=False)
    assert session.browser_version == version


async def test_changes_of_other_program_are_taken(tmp_path: Path):
    """Другая программа создаёт, меняет и удаляет профили и прокси: открытое приложение видит всё это, а своё не путает с чужим."""
    manager, other_store = ProfileManager(tmp_path), ProfileManager(tmp_path).store
    assert not await manager.take_outside_changes()
    entry = other_store.add_proxies(proxies=[other_store.parser.parse('socks5://203.0.113.5:1080')], tags=[])[0]
    profile = other_store.save_profile(Profile(name='Shop', proxy_id=entry.proxy_id))
    assert await manager.take_outside_changes()
    assert manager.store.get_profile(profile.profile_id) == profile
    assert manager.store.get_proxy(entry.proxy_id) == entry
    manager.store.update_profile(profile_id=profile.profile_id, changes={'notes': 'own'})
    assert not await manager.take_outside_changes()
    other_store.update_profile(profile_id=profile.profile_id, changes={'tags': ['other']})
    assert await manager.take_outside_changes()
    saved = manager.store.get_profile(profile.profile_id)
    assert (saved.notes, saved.tags) == ('own', ['other'])
    other_store.delete_profile(profile.profile_id)
    manager.determine_state(profile.profile_id).status = ProfileStatus.RUNNING
    assert not await manager.take_outside_changes()
    assert manager.store.get_profile(profile.profile_id)
    manager.determine_state(profile.profile_id).status = ProfileStatus.STOPPED
    assert await manager.take_outside_changes()
    assert not manager.store.list_profiles()


async def test_half_written_proxies_change_nothing(tmp_path: Path):
    """Файл прокси правят руками, и сейчас это не JSON: список прежний, а файл остаётся на своём месте."""
    manager = ProfileManager(tmp_path)
    entry = manager.store.add_proxies(proxies=[manager.store.parser.parse('socks5://203.0.113.5:1080')], tags=[])[0]
    manager.store.proxies_path.write_text('[{"proxy_id":')
    assert not await manager.take_outside_changes()
    assert manager.store.get_proxy(entry.proxy_id) == entry
    assert manager.store.proxies_path.exists()


async def test_held_file_is_read_later(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Антивирус Windows держит новые файлы профиля и прокси одно мгновение: следующий взгляд читает их, и испорченными они не названы."""
    manager, other_store = ProfileManager(tmp_path), ProfileManager(tmp_path).store
    entry = other_store.add_proxies(proxies=[other_store.parser.parse('socks5://203.0.113.5:1080')], tags=[])[0]
    profile = other_store.save_profile(Profile(name='Shop', proxy_id=entry.proxy_id))
    with monkeypatch.context() as held:
        held.setattr(Path, 'read_text', Mock(side_effect=PermissionError(13, 'Permission denied')))
        assert not await manager.take_outside_changes()
    assert await manager.take_outside_changes()
    assert manager.store.get_profile(profile.profile_id) == profile
    assert manager.store.get_proxy(entry.proxy_id) == entry
    assert not manager.store.broken_paths


async def test_drive_that_goes_away_forgets_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Сетевой диск пропал между списком папок и чтением файлов: профили остаются, а не считаются удалёнными."""
    manager = ProfileManager(tmp_path / 'drive')
    profile = manager.store.save_profile(Profile(name='Shop'))
    assert not await manager.take_outside_changes()
    folder_names = os.listdir(manager.store.profiles_path)
    (tmp_path / 'drive').rename(tmp_path / 'gone')
    with monkeypatch.context() as leaving:
        leaving.setattr(os, 'listdir', Mock(return_value=folder_names))
        with contextlib.suppress(OSError):
            await manager.take_outside_changes()
    assert manager.store.list_profiles() == [profile]


@pytest.mark.parametrize('is_throwaway', [False, True])
async def test_deleted_folder_of_open_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, is_throwaway: bool):
    """Папку открытого профиля удалили руками: вкладки больше не сохраняем, и профиль останавливается без ошибки."""
    manager = ProfileManager(tmp_path)
    pages = [FakePage('https://a.example/')]
    profile, session = await start_fake(
        manager,
        monkeypatch,
        tmp_path,
        pages=pages,
        headless=False,
        is_throwaway=is_throwaway,
    )
    await asyncio.sleep(0.05)
    shutil.rmtree(manager.store.determine_profile_path(profile))
    save = Mock(wraps=manager.store.update_profile)
    monkeypatch.setattr(manager.store, 'update_profile', save)
    for index in range(3):
        pages.append(FakePage(f'https://{index}.example/'))
        await asyncio.sleep(0.03)
    assert save.call_count == 1
    await manager.stop(profile.profile_id)
    assert session.context.is_closed
    assert manager.determine_status(profile.profile_id) is ProfileStatus.STOPPED


async def test_history_error_frees_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Ошибка истории в конце браузера не оставляет профиль навсегда запущенным."""
    manager = ProfileManager(tmp_path)
    pages = [FakePage('https://a.example/')]
    profile, _ = await start_fake(manager, monkeypatch, tmp_path, pages=pages, headless=False)
    monkeypatch.setattr(manager.history, 'add_stop', Mock(side_effect=ValueError))
    await asyncio.gather(manager.stop(profile.profile_id), return_exceptions=True)
    assert manager.determine_status(profile.profile_id) is ProfileStatus.STOPPED


async def test_closed_window_stops_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Окно закрыли, а Chrome на macOS остался работать: менеджер закрывает его и показывает «остановлен»."""
    manager = ProfileManager(tmp_path)
    profile, session = await start_fake(manager, monkeypatch, tmp_path, pages=[], headless=False)
    await asyncio.wait_for(manager.determine_state(profile.profile_id).tracker, 1)
    assert session.context.is_closed
    assert manager.determine_status(profile.profile_id) is ProfileStatus.STOPPED


async def test_second_stop_during_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """
    Stop, пока открывается стартовая страница, и сразу Start: окно тогда просит остановку второй раз.
    Браузер закрывается до ответа, и в истории у запуска есть конец.
    """
    manager = ProfileManager(tmp_path)
    profile = manager.store.save_profile(Profile(name='Shop'))
    session = make_session(tmp_path, profile, pages=[], headless=True)
    session.context.close = AsyncMock(side_effect=partial(asyncio.sleep, 0.1))
    session.playwright = AsyncMock()
    opened = asyncio.Event()

    async def open_pages(*_, **__):
        opened.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(Launcher, 'launch', AsyncMock(return_value=session))
    monkeypatch.setattr(Launcher, 'keep_session_cookies', AsyncMock())
    monkeypatch.setattr(Launcher, 'open_pages', open_pages)
    start = asyncio.create_task(manager.start(profile.profile_id, headless=True))
    await opened.wait()
    first_stop = asyncio.create_task(manager.stop(profile.profile_id))
    await asyncio.sleep(0.02)
    await manager.stop(profile.profile_id)
    session.playwright.stop.assert_awaited_once()
    with pytest.raises(ProfileStartCancelledError):
        await start
    await first_stop
    (event,) = manager.history.list_events(profile.profile_id)
    assert event.stopped_at


@types.coroutine
def cancel_at(coroutine: Coroutine, number: int) -> Generator[object, None, object]:
    """Выполняет корутину и отменяет её на ожидании с этим номером, как это сделал бы Stop."""
    count = 0
    try:
        future = coroutine.send(None)
        while True:
            if count == number:
                future = coroutine.throw(asyncio.CancelledError())
            else:
                yield future
                future = coroutine.send(None)
            count += 1

    except StopIteration as stop:
        return stop.value


@pytest.mark.parametrize('is_old_back', [False, True])
async def test_stop_at_any_await(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, is_old_back: bool):
    """
    Stop попадает на любое ожидание старта: открытый браузер закрыт, профиль свободен и запускается снова.
    Второй случай: расширение не открылось, вернулась прежняя версия, браузер запускается второй раз.
    """
    manager = ProfileManager(tmp_path)
    launch_profile = manager._launch
    sessions = []
    answers = []

    async def launch(_launcher, profile: Profile, **_) -> BrowserSession:
        await asyncio.sleep(0)
        session = make_session(tmp_path, profile, pages=[FakePage('https://a.example/')], headless=True)
        session.playwright = AsyncMock()
        sessions.append(session)

        return session

    async def wait(*_, **__):
        await asyncio.sleep(0)

    async def launch_until_stop(**fields) -> BrowserSession:
        # Второй запуск внутри старта идёт в той же задаче, счёт ожиданий у них общий.
        monkeypatch.setattr(manager, '_launch', launch_profile)

        return await cancel_at(launch_profile(**fields), cancelled_count)

    monkeypatch.setattr(Launcher, 'launch', launch)
    monkeypatch.setattr(Launcher, 'keep_session_cookies', wait)
    monkeypatch.setattr(Launcher, 'open_pages', wait)
    monkeypatch.setattr(manager.extension_updater, 'settle', lambda **_: answers.pop() if answers else False)
    cancelled_count = 0
    is_cancelled = True
    while is_cancelled:
        profile = manager.store.save_profile(Profile(name=f'Shop {cancelled_count}'))
        answers[:] = [is_old_back]
        sessions.clear()
        monkeypatch.setattr(manager, '_launch', launch_until_stop)
        try:
            await manager.start(profile.profile_id, headless=True)
            is_cancelled = False

        except ProfileStartCancelledError:
            cancelled_count += 1
            assert all(session.playwright.stop.await_count == 1 for session in sessions), cancelled_count
            assert not manager.is_running(profile.profile_id)
            assert all(event.stopped_at for event in manager.history.list_events(profile.profile_id))
            await manager.start(profile.profile_id, headless=True)
        await manager.stop(profile.profile_id)
    assert cancelled_count > (14 if is_old_back else 8)


async def test_error_after_launch_closes_browser(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Диск не дал вернуть прежнюю версию расширения сразу после запуска: браузер не остаётся без хозяина."""
    manager = ProfileManager(tmp_path)
    profile = manager.store.save_profile(Profile(name='Shop'))
    session = make_session(tmp_path, profile, pages=[], headless=True)
    monkeypatch.setattr(Launcher, 'launch', AsyncMock(return_value=session))
    monkeypatch.setattr(manager.extension_updater, 'settle', Mock(side_effect=OSError(28, 'No space left on device')))
    with pytest.raises(OSError, match='No space left'):
        await manager.start(profile.profile_id, headless=True)
    assert session.context.is_closed
    assert not manager.is_running(profile.profile_id)


async def test_dead_driver_stops_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """
    Драйвер убили, например из-за нехватки памяти: Chrome закрывается вместе с ним, а профиль оставался
    «запущенным», пока не нажать Stop.
    """
    playwright = await async_playwright().start()
    monkeypatch.setitem(globals(), 'FakePlaywright', lambda: playwright)
    manager = ProfileManager(tmp_path)
    pages = [FakePage('https://a.example/')]
    profile, _ = await start_fake(manager, monkeypatch, tmp_path, pages=pages, headless=True)
    manager.tab_interval_s = 60.0
    playwright._impl_obj._connection._transport._proc.kill()
    await asyncio.wait_for(manager.determine_state(profile.profile_id).tracker, 10)
    assert manager.determine_status(profile.profile_id) is ProfileStatus.STOPPED


@pytest.mark.parametrize(
    ('pages', 'headless'),
    [
        ([FakePage('https://example.com/')], False),
        ([], True),
    ],
)
async def test_open_window_or_headless_keeps_running(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pages: list[FakePage],
    headless: bool,
):
    """Окно открыто или окон нет совсем (headless): браузер работает, пока его не остановят."""
    manager = ProfileManager(tmp_path)
    profile, session = await start_fake(manager, monkeypatch, tmp_path, pages=pages, headless=headless)
    await asyncio.sleep(0.1)
    assert manager.is_running(profile.profile_id)
    await manager.stop(profile.profile_id)
    assert session.context.is_closed
    assert manager.determine_status(profile.profile_id) is ProfileStatus.STOPPED


async def test_stop_saves_tab_opened_last(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Вкладку открыли и сразу нажали Stop: она сохраняется, хотя секунда между проверками ещё не прошла."""
    manager = ProfileManager(tmp_path)
    pages = [FakePage('https://a.example/')]
    profile, _ = await start_fake(manager, monkeypatch, tmp_path, pages=pages, headless=False)
    manager.tab_interval_s = 60.0
    await asyncio.sleep(0.05)
    pages.append(FakePage('https://b.example/'))
    await manager.stop(profile.profile_id)
    assert manager.store.get_profile(profile.profile_id).tabs == ['https://a.example/', 'https://b.example/']


@pytest.mark.parametrize(
    ('left_urls', 'expected_tabs'),
    [
        ([], ['https://a.example/', 'https://b.example/', 'https://c.example/']),
        (['https://a.example/', 'https://b.example/'], ['https://a.example/', 'https://b.example/']),
    ],
)
async def test_half_closed_window_not_saved(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    left_urls: list[str],
    expected_tabs: list[str],
):
    """Окно закрывается по одной вкладке: половина вкладок не заменяет список, а одна закрытая вкладка уходит из него."""
    manager = ProfileManager(tmp_path)
    manager.tab_settle_s = 0.05
    pages = [FakePage(f'https://{name}.example/') for name in 'abc']
    profile, _ = await start_fake(manager, monkeypatch, tmp_path, pages=pages, headless=True)
    await asyncio.sleep(0.05)
    pages.pop()
    await asyncio.sleep(0.03)
    pages[:] = [FakePage(url) for url in left_urls]
    await asyncio.sleep(0.2)
    await manager.stop(profile.profile_id)
    assert manager.store.get_profile(profile.profile_id).tabs == expected_tabs


@pytest.mark.parametrize(
    ('error', 'message'),
    [
        (RuntimeError('Chrome crashed'), 'Chrome crashed'),
        (RuntimeError(), 'RuntimeError'),
    ],
)
async def test_unexpected_launch_error_marks_failed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    message: str,
):
    """Любая ошибка запуска оставляет профиль «упал» с причиной, а не «запускается»."""
    manager = ProfileManager(tmp_path)
    profile = manager.store.save_profile(Profile(name='Shop'))

    async def launch(**_):
        raise error

    monkeypatch.setattr(manager, '_launch', launch)
    with pytest.raises(RuntimeError):
        await manager.start(profile.profile_id)
    assert manager.determine_status(profile.profile_id) is ProfileStatus.FAILED
    assert manager.determine_state(profile.profile_id).error == message


@pytest.mark.parametrize('is_asked', [True, False])
async def test_moved_exit_stops_only_a_careful_start(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    is_asked: bool,
):
    """Выход в другой стране останавливает запуск до браузера, только если его об этом просили: API не просит."""
    berlin = GeoInfo(ip='198.51.100.1', country_code='DE', timezone='Europe/Berlin')
    warsaw = GeoInfo(ip='198.51.100.2', country_code='PL', timezone='Europe/Warsaw')
    launcher_calls = AsyncMock(side_effect=RuntimeError('went on'))
    monkeypatch.setattr(ChromeSetup, 'check_browser', lambda self, browser: None)
    monkeypatch.setattr(Launcher, 'check_location', AsyncMock(return_value=ProxyCheck(is_ok=True, geo=warsaw)))
    monkeypatch.setattr(Launcher, 'find_resolver', launcher_calls)
    manager = ProfileManager(tmp_path)
    sticky_exit = StickyExit(login_id='', geo=berlin)
    profile = manager.store.save_profile(Profile(name='Shop', sticky_exit=sticky_exit))
    with pytest.raises(ExitMovedError if is_asked else RuntimeError):
        await manager.start(profile.profile_id, known_geo=berlin if is_asked else None)
    status = ProfileStatus.STOPPED if is_asked else ProfileStatus.FAILED
    assert manager.determine_status(profile.profile_id) is status
    assert launcher_calls.await_count == (0 if is_asked else 1)
    assert manager.store.get_profile(profile.profile_id).sticky_exit == sticky_exit


async def test_check_proxies_skips_deleted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Прокси, удалённый во время массовой проверки, пропускается без ошибки."""
    manager = ProfileManager(tmp_path)
    entry = manager.store.add_proxies(proxies=[manager.store.parser.parse('1.2.3.4:8080')], tags=[])[0]

    async def check_proxy(proxy_id: str) -> ProxyEntry:
        if proxy_id != entry.proxy_id:
            raise ProxyNotFoundError(f'No proxy {proxy_id}')

        return entry

    monkeypatch.setattr(manager, 'check_proxy', check_proxy)
    assert await manager.check_proxies([entry.proxy_id, 'deleted']) == [entry]


async def test_reset_stops_and_empties_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Сброс закрывает браузер, убирает папку браузера и сохранённые вкладки, а в истории остаётся запись о нём."""
    manager = ProfileManager(tmp_path)
    profile, session = await start_fake(manager, monkeypatch, tmp_path, pages=[FakePage('https://a.example/')], headless=False)
    manager.store.update_profile(profile_id=profile.profile_id, changes={'tabs': ['https://a.example/']})
    browser_path = manager.store.determine_browser_path(profile)
    (browser_path / 'Default').mkdir(parents=True)
    (browser_path / 'Default' / 'Cookies').write_text('cookies')
    await manager.reset_browser_data(profile.profile_id)
    assert session.context.is_closed
    assert not browser_path.exists()
    assert sorted(path.name for path in browser_path.parent.iterdir()) == ['history.jsonl', 'profile.json']
    assert manager.store.get_profile(profile.profile_id).tabs == []
    assert manager.history.list_events(profile.profile_id)[0].event is HistoryEventKind.RESET


async def test_reset_does_not_wait_for_slow_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """
    Запуск висит на медленном прокси, за ним ждёт ещё один: сброс прерывает оба и заканчивается сразу,
    ни один браузер после него не открывается.
    """
    manager = ProfileManager(tmp_path)
    profile = manager.store.save_profile(Profile(name='Shop', tabs=['https://a.example/']))
    launch_count = 0

    async def launch(**_) -> BrowserSession:
        nonlocal launch_count
        launch_count += 1
        await asyncio.sleep(30)

    monkeypatch.setattr(manager, '_launch', launch)
    starts = [asyncio.create_task(manager.start(profile.profile_id)) for _ in range(2)]
    await asyncio.sleep(0.01)
    async with asyncio.timeout(5):
        await manager.reset_browser_data(profile.profile_id)
        errors = await asyncio.gather(*starts, return_exceptions=True)
    assert [type(error) for error in errors] == [ProfileStartCancelledError] * 2
    assert launch_count == 1
    assert manager.store.get_profile(profile.profile_id).tabs == []
    assert manager.determine_status(profile.profile_id) is ProfileStatus.STOPPED


@pytest.mark.skipif(sys.platform == 'win32', reason='SingletonLock Chrome ставит на macOS и Linux')
@pytest.mark.parametrize('is_kept', [True, False])
@pytest.mark.parametrize('action', ['reset_browser_data', 'delete_profile'])
async def test_live_chrome_lock_keeps_data(tmp_path: Path, is_kept: bool, action: str):
    """
    Живой Chrome другой программы держит папку: сброс и удаление отказывают. Замок упавшего не мешает,
    хотя номер его процесса уже у браузера другого профиля.
    """
    manager = ProfileManager(tmp_path)
    profile = manager.store.save_profile(Profile(name='Shop'))
    browser_path = manager.store.determine_browser_path(profile)
    browser_path.mkdir(parents=True)
    open_path = browser_path if is_kept else tmp_path / 'other'
    with run_program(f'--user-data-dir={open_path.resolve()}') as pid:
        os.symlink(f'{socket.gethostname()}-{pid}', browser_path / 'SingletonLock')
        if is_kept:
            with pytest.raises(ProfileAlreadyRunningError, match='another program'):
                await getattr(manager, action)(profile.profile_id)
        else:
            await getattr(manager, action)(profile.profile_id)
    assert browser_path.exists() is is_kept


async def test_reset_failed_rename_keeps_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Папку не переименовать (Windows держит файлы) — данные и вкладки остаются целыми."""
    manager = ProfileManager(tmp_path)
    profile = manager.store.save_profile(Profile(name='Shop', tabs=['https://a.example/']))
    browser_path = manager.store.determine_browser_path(profile)
    browser_path.mkdir(parents=True)

    def refuse(*_):
        raise PermissionError('[WinError 32] The file is used by another process')

    monkeypatch.setattr(Path, 'rename', refuse)
    with pytest.raises(PermissionError):
        await manager.reset_browser_data(profile.profile_id)
    assert browser_path.is_dir()
    assert manager.store.get_profile(profile.profile_id).tabs == ['https://a.example/']


async def test_start_takes_proxy_of_another_program(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Скрипт дал профилю прокси, пока приложение открыто: старт идёт через него, а не с настоящим адресом."""
    manager = ProfileManager(tmp_path)
    profile = manager.store.save_profile(Profile(name='Shop'))
    script_store = Store(tmp_path)
    script_store.load()
    proxy = script_store.parser.parse('socks5://203.0.113.5:1080')
    entry = script_store.add_proxies(proxies=[proxy], tags=[])[0]
    script_store.update_profile(profile_id=profile.profile_id, changes={'proxy_id': entry.proxy_id})
    started = []

    async def launch(*_, proxy, **__) -> BrowserSession:
        started.append(proxy)

        return make_session(tmp_path, profile, pages=[], headless=True)

    monkeypatch.setattr(Launcher, 'launch', launch)
    monkeypatch.setattr(Launcher, 'open_pages', AsyncMock())
    monkeypatch.setattr(Launcher, 'keep_session_cookies', AsyncMock())
    await manager.start(profile.profile_id, headless=True)
    await manager.stop(profile.profile_id)
    assert [proxy and proxy.server for proxy in started] == ['socks5://203.0.113.5:1080']


@pytest.mark.parametrize(('hides_files', 'throwaway', 'is_needed', 'expected'), [
    (True, False, True, [False, True]),
    (True, False, False, [True]),
    (True, True, True, [True]),
    (False, False, True, [False]),
])
async def test_closed_pages_wait_for_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hides_files: bool, throwaway: bool, is_needed: bool, expected: list[bool],
):
    """Сервер для чужих закрывает chrome://, а настройка кук живёт там: сохранённый профиль получает её в отдельном запуске."""
    manager = ProfileManager(tmp_path)
    manager.hides_files = hides_files
    profile = manager.store.save_profile(Profile(name='Shop', throwaway=throwaway))
    launches = []

    async def launch(*_, hides_files: bool = False, **__) -> BrowserSession:
        launches.append((hides_files, make_session(tmp_path, profile, pages=[], headless=True)))

        return launches[-1][1]

    close = AsyncMock()
    monkeypatch.setattr(ChromeSetup, 'is_startup_setting_needed', lambda _: is_needed)
    monkeypatch.setattr(Launcher, 'launch', launch)
    monkeypatch.setattr(Launcher, 'close', close)
    monkeypatch.setattr(Launcher, 'open_pages', AsyncMock())
    monkeypatch.setattr(Launcher, 'keep_session_cookies', AsyncMock())
    session = await manager.start(profile.profile_id, headless=True)
    assert [is_closed for is_closed, _ in launches] == expected
    assert session is launches[-1][1]
    assert [call.args[0] for call in close.await_args_list] == [opened for _, opened in launches[:-1]]


@pytest.mark.parametrize(('hides_files', 'headless', 'is_task', 'expected'), [
    (False, False, False, (True, True)),
    (False, True, False, (True, False)),
    (False, 'virtual', False, (True, False)),
    (False, False, True, (True, False)),
    # Папку загрузок сервера для чужих выбирает он сам.
    (True, True, False, (False, False)),
])
async def test_files_of_sites_stay_with_person(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hides_files: bool, headless: bool | str, is_task: bool,
    expected: tuple[bool, bool],
):
    """
    Файлы сайтов Chrome кладёт сам, в «Загрузки» человека. О нескольких файлах подряд он спрашивает только в окне,
    которое открыл человек: у задачи и без окна ответить некому.
    """
    manager = ProfileManager(tmp_path)
    manager.hides_files = hides_files
    profile = manager.store.save_profile(Profile(name='Shop'))
    launches = []

    async def launch(*_, **options) -> BrowserSession:
        launches.append((options.get('native_downloads', False), options.get('asks_for_files', True)))

        return make_session(tmp_path, profile, pages=[], headless=True)

    monkeypatch.setattr(ChromeSetup, 'is_startup_setting_needed', lambda _: False)
    monkeypatch.setattr(Launcher, 'keep_session_cookies', AsyncMock())
    monkeypatch.setattr(VirtualDisplay, 'determine_mode', lambda mode: mode)
    monkeypatch.setattr(Launcher, 'launch', launch)
    monkeypatch.setattr(Launcher, 'open_pages', AsyncMock())
    await manager.start(profile.profile_id, headless=headless, is_task=is_task)
    await manager.stop(profile.profile_id)
    assert launches == [expected]


async def test_first_start_takes_steady_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: ProviderProxy,
):
    """Первый запуск идёт через найденную сессию, второй через неё же."""
    monkeypatch.setitem(REROUTE_S_BY_HOST, '127.0.0.1', 1.7)
    # Первый дом меняет адрес между соединениями, второй держит один.
    provider.moving_count = 1
    manager = ProfileManager(tmp_path)
    proxy = manager.store.parser.parse(f'http://bob:secret@127.0.0.1:{provider.port}')
    proxy_id = manager.store.add_proxies(proxies=[proxy], tags=[])[0].proxy_id
    manager.store.update_proxy(proxy_id=proxy_id, changes={'sticky_template': '{user}-s-{session}'})
    profile = manager.store.save_profile(Profile(name='Shop', proxy_id=proxy_id, sticky_session=True))
    started = []

    async def launch(*_, profile: Profile, proxy: Proxy, **__) -> BrowserSession:
        started.append((profile.sticky_key, proxy.username))

        return make_session(tmp_path, profile, pages=[], headless=True)

    monkeypatch.setattr(Launcher, 'launch', launch)
    monkeypatch.setattr(Launcher, 'open_pages', AsyncMock())
    monkeypatch.setattr(Launcher, 'keep_session_cookies', AsyncMock())
    for _ in range(2):
        await manager.start(profile.profile_id, headless=True)
        await manager.stop(profile.profile_id)
    steady = manager.store.get_profile(profile.profile_id)
    assert steady.sticky_key != profile.sticky_key
    assert started == [(steady.sticky_key, manager.sticky.determine_login(steady).proxy.username)] * 2


@pytest.mark.parametrize(('restore_tabs', 'opened_url', 'saved_url'), [
    (True, 'https://saved.example/', 'https://open.example/'),
    (False, 'https://start.example/', 'https://saved.example/'),
])
async def test_browser_of_script_leaves_saved_tabs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restore_tabs: bool, opened_url: str, saved_url: str,
):
    """Браузер для скрипта открывает начальные страницы, а вкладки прошлого запуска не грузит и не меняет."""
    manager = ProfileManager(tmp_path)
    manager.tab_interval_s = 0.01
    profile = manager.store.save_profile(
        Profile(name='Shop', tabs=['https://saved.example/'], start_urls=['https://start.example/']),
    )
    session = make_session(tmp_path, profile, pages=[FakePage('https://open.example/')], headless=True)
    open_pages = AsyncMock()
    monkeypatch.setattr(Launcher, 'launch', AsyncMock(return_value=session))
    monkeypatch.setattr(Launcher, 'open_pages', open_pages)
    monkeypatch.setattr(Launcher, 'keep_session_cookies', AsyncMock())
    await manager.start(profile.profile_id, headless=True, cdp=True, restore_tabs=restore_tabs)
    await asyncio.sleep(0.05)
    await manager.stop(profile.profile_id)
    assert open_pages.await_args.kwargs['urls'] == [opened_url]
    assert manager.store.get_profile('Shop').tabs == [saved_url]


@pytest.mark.parametrize(('person_urls', 'left_urls', 'expected_tabs'), [
    ([], [], ['https://saved.example/']),
    (['https://mail.example/'], ['https://mail.example/'], ['https://saved.example/', 'https://mail.example/']),
    (['https://mail.example/'], [], ['https://saved.example/']),
    (['https://saved.example/'], ['https://saved.example/'], ['https://saved.example/']),
])
async def test_task_leaves_saved_tabs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    person_urls: list[str],
    left_urls: list[str],
    expected_tabs: list[str],
):
    """Прогон не открывает вкладок профиля и не добавляет к ним свою, а вкладка, которую открыл человек, остаётся."""
    manager = ProfileManager(tmp_path)
    manager.tab_interval_s = 0.01
    manager.tab_settle_s = 0.05
    profile = manager.store.save_profile(
        Profile(name='Shop', tabs=['https://saved.example/'], start_urls=['https://start.example/']),
    )
    run_page = FakePage('https://shop.example/')
    pages = [run_page]
    session = make_session(tmp_path, profile, pages=pages, headless=False)
    session.pages_by_run_id = {'r1': [run_page]}
    open_pages = AsyncMock()
    monkeypatch.setattr(Launcher, 'launch', AsyncMock(return_value=session))
    monkeypatch.setattr(Launcher, 'open_pages', open_pages)
    monkeypatch.setattr(Launcher, 'keep_session_cookies', AsyncMock())
    await manager.start(profile.profile_id, opens_pages=False)
    assert open_pages.await_args.kwargs['urls'] == []
    for urls in (person_urls, left_urls):
        pages[1:] = [FakePage(url) for url in urls]
        await asyncio.sleep(0.15)
    # Окно закрывают целиком: вкладка прогона исчезает последней.
    pages[1:] = []
    await asyncio.sleep(0.02)
    pages.clear()
    await asyncio.sleep(0.15)
    assert manager.store.get_profile('Shop').tabs == expected_tabs


async def test_start_goes_into_history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Запуск виден в истории сразу, а после закрытия браузера и его конец."""
    manager = ProfileManager(tmp_path)
    profile = manager.store.save_profile(Profile(name='Shop'))
    session = make_session(tmp_path, profile, pages=[], headless=True)
    monkeypatch.setattr(Launcher, 'launch', AsyncMock(return_value=session))
    monkeypatch.setattr(Launcher, 'open_pages', AsyncMock())
    monkeypatch.setattr(Launcher, 'keep_session_cookies', AsyncMock())
    await manager.start(profile.profile_id, headless=True)
    started = manager.history.list_events(profile.profile_id)[0]
    assert (started.at, started.stopped_at) == (session.started_at, None)
    assert (started.browser, started.browser_version) == (BrowserKind.CHROME, '159.0.8154.113')
    await manager.stop(profile.profile_id)
    assert manager.history.list_events(profile.profile_id)[0].stopped_at >= started.at


async def test_start_that_failed_late_has_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Браузер открылся и упал на первых вкладках: запуск в истории есть, и он закончен."""
    manager = ProfileManager(tmp_path)
    profile = manager.store.save_profile(Profile(name='Shop'))
    session = make_session(tmp_path, profile, pages=[], headless=True)
    monkeypatch.setattr(Launcher, 'launch', AsyncMock(return_value=session))
    monkeypatch.setattr(Launcher, 'open_pages', AsyncMock(side_effect=PlaywrightError('Target closed')))
    monkeypatch.setattr(Launcher, 'keep_session_cookies', AsyncMock())
    with pytest.raises(PlaywrightError):
        await manager.start(profile.profile_id, headless=True)
    assert [bool(event.stopped_at) for event in manager.history.list_events(profile.profile_id)] == [True]


async def test_cancel_behind_open_browser_closes_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """
    Браузер уже открылся, а start() ещё не проснулся, и тут запуск отменили: браузер закрывается.
    Иначе его окно осталось бы без хозяина, а запуск в истории без конца.
    """
    manager = ProfileManager(tmp_path)
    profile = manager.store.save_profile(Profile(name='Shop'))
    session = make_session(tmp_path, profile, pages=[], headless=True)
    monkeypatch.setattr(Launcher, 'launch', AsyncMock(return_value=session))
    monkeypatch.setattr(Launcher, 'open_pages', AsyncMock())
    monkeypatch.setattr(Launcher, 'keep_session_cookies', AsyncMock())
    state = manager.determine_state(profile.profile_id)
    start = asyncio.create_task(manager.start(profile.profile_id, headless=True))
    while not state.launch or not state.launch.done():
        await asyncio.sleep(0)
    start.cancel()
    with pytest.raises(asyncio.CancelledError):
        await start
    assert session.context.is_closed
    assert not manager.is_running(profile.profile_id)
    assert [bool(event.stopped_at) for event in manager.history.list_events(profile.profile_id)] == [True]


@pytest.mark.parametrize(('state', 'pages_stopped', 'ips'), [
    (ExitState.SILENT, False, []),
    (ExitState.CHANGED, True, []),
    (ExitState.CHANGED, False, ['198.51.100.9']),
])
def test_unseen_exit_is_no_new_ip(tmp_path: Path, state: ExitState, pages_stopped: bool, ips: list[str]):
    """Прокси замолчал или страницы остановлены: новость об этом есть, а нового IP сайты не видели."""
    manager = ProfileManager(tmp_path)
    profile = manager.store.save_profile(Profile(name='Shop'))
    manager.sticky.watcher_by_id[profile.profile_id] = SimpleNamespace(
        report=SimpleNamespace(state=state, pages_stopped=pages_stopped),
        geo=GeoInfo(ip='198.51.100.9', country_code='DE', timezone='Europe/Berlin'),
    )
    manager._emit_exit_news(profile_id=profile.profile_id, text='')
    assert [event.geo.ip for event in manager.history.list_events(profile.profile_id)] == ips


async def test_start_during_reset_takes_new_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Старт, который ждал конца сброса, берёт профиль уже без старых вкладок и со своим seed."""
    manager = ProfileManager(tmp_path)
    profile = manager.store.save_profile(Profile(name='Shop', seed=1, tabs=['https://a.example/']))
    launched: list[Profile] = []

    async def launch(profile: Profile, **_) -> BrowserSession:
        launched.append(profile)

        return make_session(tmp_path, profile, pages=[], headless=True)

    monkeypatch.setattr(manager, '_launch', launch)
    state = manager.determine_state(profile.profile_id)
    async with state.lock:
        start = asyncio.create_task(manager.start(profile.profile_id, headless=True))
        await asyncio.sleep(0)
        manager.store.detach_browser_data(profile_id=profile.profile_id, changes={})
        manager.store.renew_fingerprint(profile_id=profile.profile_id, seed=42)
    await start
    assert (launched[0].seed, launched[0].tabs) == (42, [])


async def test_reset_with_seed_renews_fingerprint(tmp_path: Path):
    """Сброс с seed даёт и новый отпечаток: устройство снова Auto, ключи видеокарты уходят."""
    manager = ProfileManager(tmp_path)
    profile = manager.store.save_profile(
        Profile(name='Shop', seed=1, device='windows-rtx-3060', fingerprint_config={'gpu_vendor': 'NVIDIA', 'fonts': 'all'}),
    )
    await manager.reset_browser_data(profile_id=profile.profile_id, seed=42)
    renewed = manager.store.get_profile(profile.profile_id)
    assert (renewed.seed, renewed.device, renewed.fingerprint_config) == (42, None, {'fonts': 'all'})


@pytest.mark.parametrize('seed', [42, None])
async def test_reset_forgets_old_fingerprint(tmp_path: Path, seed: int | None):
    """После сброса прежний отпечаток не вернуть: по нему сайт связал бы чистый профиль со старым."""
    manager = ProfileManager(tmp_path)
    profile = manager.store.save_profile(
        Profile(
            name='Shop',
            seed=1,
            old_fingerprint=OldFingerprint(seed=7, device=None, device_table=1, fingerprint_config={}),
        ),
    )
    await manager.reset_browser_data(profile_id=profile.profile_id, seed=seed)
    assert manager.store.get_profile(profile.profile_id).old_fingerprint is None


async def test_check_after_address_edit_is_dropped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Проверка, начатая до смены адреса, не пишет место старого адреса в новый."""
    manager = ProfileManager(tmp_path)
    proxy = manager.store.parser.parse('socks5://u:p@203.0.113.5:1080')
    proxy_id = manager.store.add_proxies(proxies=[proxy], tags=[])[0].proxy_id
    geo = GeoInfo(ip='203.0.113.5', country_code='DE', timezone='Europe/Berlin')

    async def check_proxy(_proxy) -> ProxyCheck:
        manager.store.update_proxy(proxy_id=proxy_id, changes={'url': 'socks5://u:p@198.51.100.9:1080'})

        return ProxyCheck(is_ok=True, geo=geo, latency_ms=80)

    monkeypatch.setattr(manager.locator, 'check_proxy', check_proxy)
    monkeypatch.setattr(manager.locator, 'watch_proxy', check_proxy)
    await manager.check_proxy(proxy_id)
    assert manager.store.get_proxy(proxy_id).check is None


@pytest.mark.skipif(sys.platform == 'win32' or os.geteuid() == 0, reason='права папок POSIX, root читает всё')
async def test_reset_survives_unreadable_folder(tmp_path: Path):
    """Папка без права чтения в старых данных не роняет сброс: профиль уже без них, папка в логе."""
    manager = ProfileManager(tmp_path)
    profile = manager.store.save_profile(Profile(name='Shop', tabs=['https://a.example/']))
    cache_path = manager.store.determine_browser_path(profile) / 'Default' / 'Cache'
    cache_path.mkdir(parents=True)
    (cache_path / 'data_0').write_text('cache')
    cache_path.chmod(0)
    try:
        await manager.reset_browser_data(profile.profile_id)
    finally:
        for old_cache_path in tmp_path.glob('profiles/*/browser.old-*/Default/Cache'):
            old_cache_path.chmod(0o700)
    assert manager.store.get_profile(profile.profile_id).tabs == []


async def test_start_waits_for_closing_browser(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Запуск, пока старый браузер ещё закрывается, ждёт его и остаётся «запущен»."""
    manager = ProfileManager(tmp_path)
    profile, session = await start_fake(manager, monkeypatch, tmp_path, pages=[], headless=True)
    is_released = asyncio.Event()
    monkeypatch.setattr(session.context, 'close', is_released.wait)
    stop = asyncio.create_task(manager.stop(profile.profile_id))
    await asyncio.sleep(0.05)
    second_session = make_session(tmp_path, profile, pages=[], headless=True)

    async def launch(**_) -> BrowserSession:
        return second_session

    monkeypatch.setattr(manager, '_launch', launch)
    start = asyncio.create_task(manager.start(profile.profile_id, headless=True))
    await asyncio.sleep(0.05)
    assert not start.done()
    is_released.set()
    await asyncio.gather(stop, start)
    assert manager.is_running(profile.profile_id)
    await manager.stop(profile.profile_id)


async def test_quit_waits_for_running_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Приложение закрывают посреди проверки профиля: она прервана, и уборка её копии кончилась раньше выхода."""
    manager = ProfileManager(tmp_path)
    profile = manager.store.save_profile(Profile(name='Shop'))
    events: list[str] = []

    async def check(**_):
        events.append('copy made')
        try:
            await asyncio.sleep(30)

        finally:
            await asyncio.sleep(0.05)
            events.append('copy deleted')

    monkeypatch.setattr(manager.checker, 'check', check)
    running_check = asyncio.create_task(manager.check_profile(profile.profile_id))
    await asyncio.sleep(0.01)
    await manager.stop_all()
    assert events == ['copy made', 'copy deleted']
    assert running_check.cancelled()
    assert not manager.jobs


async def test_dead_driver_still_stops_relay(tmp_path: Path):
    """Драйвер умер от Ctrl+C: ошибка закрытия в логе, а релей прокси всё равно остановлен."""
    session = make_session(tmp_path, Profile(name='Shop'), pages=[], headless=True)
    stopped = []

    class FakeRelay:
        """Релей, который помнит остановку."""

        async def stop(self):
            stopped.append(True)

    async def fail():
        raise Exception('Connection closed while reading from the driver')

    session.context.close = fail
    session.playwright.stop = fail
    session.relay = FakeRelay()
    await Launcher.close(session)
    assert stopped == [True]


async def test_deleted_proxy_refuses_start(tmp_path: Path):
    """Профиль, чей прокси удалили, не выходит напрямую: запуск падает с понятной ошибкой."""
    manager = ProfileManager(tmp_path)
    proxy = manager.store.parser.parse('socks5://203.0.113.5:1080')
    proxy_id = manager.store.add_proxies(proxies=[proxy], tags=[])[0].proxy_id
    profile = manager.store.save_profile(Profile(name='Shop', proxy_id=proxy_id))
    manager.store.delete_proxies([proxy_id])
    with pytest.raises(LAUNCH_ERRORS, match='pick another proxy'):
        await manager.start(profile.profile_id)
    assert manager.determine_status(profile.profile_id) is ProfileStatus.FAILED


@pytest.mark.parametrize(
    ('is_sticky', 'failure', 'ending'),
    [
        (True, ExitFailure.BAD_LOGIN, 'refused: 407. gate.example refused the login with a session id: turn the sticky session off.'),
        (True, ExitFailure.DOWN, 'refused: 407'),
        (False, ExitFailure.BAD_LOGIN, 'refused: 407'),
    ],
)
async def test_refused_session_named(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, is_sticky: bool, failure: ExitFailure, ending: str):
    """Провайдер не принял логин с id сессии: ошибка старта говорит скрипту, что выключить."""
    manager = ProfileManager(tmp_path)
    proxy = manager.store.parser.parse('http://bob:secret@gate.example:8080')
    proxy_id = manager.store.add_proxies(proxies=[proxy], tags=[])[0].proxy_id
    manager.store.update_proxy(proxy_id=proxy_id, changes={'sticky_template': '{user}-s-{session}'})
    profile = manager.store.save_profile(Profile(name='Shop', proxy_id=proxy_id, sticky_session=is_sticky))

    async def launch(launcher: Launcher, proxy: Proxy, **_options):
        """До браузера дело не доходит: запуск падает на проверке прокси."""
        await launcher.check_location(proxy=proxy, last_geo=None)

    answer = ProxyCheck(is_ok=False, error='the proxy refused: 407', failure=failure)
    monkeypatch.setattr(GeoLocator, 'check_proxy', AsyncMock(return_value=answer))
    monkeypatch.setattr(Launcher, 'launch', launch)
    with pytest.raises(GeoLookupError) as error:
        await manager.start(profile.profile_id)
    assert str(error.value).endswith(ending)
    assert 'secret' not in str(error.value)


async def test_rotation_waits_for_new_ip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """После ссылки модем сначала отвечает старым адресом, потом молчит, потом даёт новый."""
    manager = ProfileManager(tmp_path)
    manager.rotate_interval_s = 0.01
    pasted = manager.store.parser.parse_line('socks5://203.0.113.1:1080 http://modem.example/change?key=token')
    proxy_id = manager.store.add_pasted(pasted=[pasted], tags=[])[0].proxy_id
    answers = iter(['203.0.113.5', '203.0.113.5', '', '203.0.113.9'])

    async def check_proxy(_proxy) -> ProxyCheck:
        exit_ip = next(answers)
        if not exit_ip:
            return ProxyCheck(is_ok=False, error='timed out')

        return ProxyCheck(is_ok=True, geo=GeoInfo(ip=exit_ip, country_code='DE', timezone='Europe/Berlin'))

    async def open_link(_entry):
        """Ссылка сработала сразу."""

    monkeypatch.setattr(manager.locator, 'check_proxy', check_proxy)
    monkeypatch.setattr(manager.locator, 'watch_proxy', check_proxy)
    monkeypatch.setattr(manager, '_open_rotation_link', open_link)
    entry = await manager.rotate_proxy(proxy_id)
    assert entry.check.geo.ip == '203.0.113.9'


async def test_rotation_goes_into_history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Новый IP модема видят сайты открытого профиля: не закрытого и не того, чей браузер вышел через другой прокси."""
    manager = ProfileManager(tmp_path)
    pasted = manager.store.parser.parse_line('socks5://203.0.113.1:1080 http://modem.example/change?key=token')
    proxy_id = manager.store.add_pasted(pasted=[pasted], tags=[])[0].proxy_id
    opened, closed, moved = (
        manager.store.save_profile(Profile(name=name, proxy_id=proxy_id))
        for name in ('Opened', 'Closed', 'Moved')
    )
    answers = iter(['198.51.100.5', '198.51.100.9'])

    async def check_proxy(_proxy) -> ProxyCheck:
        return ProxyCheck(is_ok=True, geo=GeoInfo(ip=next(answers), country_code='DE', timezone='Europe/Berlin'))

    monkeypatch.setattr(manager.locator, 'check_proxy', check_proxy)
    monkeypatch.setattr(manager.locator, 'watch_proxy', check_proxy)
    monkeypatch.setattr(manager, '_open_rotation_link', AsyncMock(return_value=None))
    monkeypatch.setattr(manager, 'is_open', lambda profile_id: profile_id != closed.profile_id)
    monkeypatch.setattr(manager, 'is_proxy_changed', lambda profile: profile.name == 'Moved')
    await manager.rotate_proxy(proxy_id=proxy_id, with_open_profiles=True)
    events = manager.history.list_events(opened.profile_id)
    assert [(event.event.value, event.geo.ip) for event in events] == [('exit_changed', '198.51.100.9')]
    assert manager.history.list_events(closed.profile_id) == manager.history.list_events(moved.profile_id) == []


@pytest.mark.parametrize('is_deleted', [False, True])
async def test_stop_and_delete_cancel_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, is_deleted: bool):
    """Остановка и удаление прерывают запуск: браузер не откроется позже, папка удалённого профиля исчезает."""
    manager = ProfileManager(tmp_path)
    profile = manager.store.save_profile(Profile(name='Shop'))
    profile_path = manager.store.determine_profile_path(profile)

    async def launch(**_) -> BrowserSession:
        (profile_path / 'browser').mkdir()
        await asyncio.sleep(30)

    monkeypatch.setattr(manager, '_launch', launch)
    start = asyncio.create_task(manager.start(profile.profile_id))
    await asyncio.sleep(0.05)
    if is_deleted:
        await manager.delete_profile(profile.profile_id)
    else:
        await manager.stop(profile.profile_id)
    with pytest.raises(ProfileStartCancelledError):
        await start
    assert profile_path.exists() is not is_deleted
    assert not manager.is_running(profile.profile_id)


@pytest.mark.parametrize('is_deleted', [False, True])
async def test_stop_cancels_start_behind_old_browser(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    is_deleted: bool,
):
    """Старт ждёт, пока закроется прошлый браузер, тут нажали Stop или Delete: новый браузер не откроется."""
    manager = ProfileManager(tmp_path)
    profile, session = await start_fake(manager, monkeypatch, tmp_path, pages=[], headless=True)
    state = manager.determine_state(profile.profile_id)
    is_closing = asyncio.Event()

    async def close():
        await is_closing.wait()

    monkeypatch.setattr(session.context, 'close', close)
    first_stop = asyncio.create_task(manager.stop(profile.profile_id))
    await asyncio.sleep(0.05)
    start = asyncio.create_task(manager.start(profile.profile_id, headless=True))
    await asyncio.sleep(0.05)
    action = manager.delete_profile if is_deleted else manager.stop
    second_stop = asyncio.create_task(action(profile.profile_id))
    await asyncio.sleep(0.05)
    is_closing.set()
    with pytest.raises(ProfileStartCancelledError):
        await start
    await asyncio.gather(first_stop, second_stop)
    assert not state.session


async def test_driver_stops_after_chrome_exit(tmp_path: Path):
    """Chrome закрыли сами (Cmd+Q): драйвер убил бы его посреди записи кук, поэтому сначала ждём выхода Chrome."""
    session = make_session(tmp_path, Profile(name='Shop'), pages=[], headless=False)
    steps = []

    async def wait_exit():
        steps.append('chrome')

    async def stop():
        steps.append('driver')

    session.process.wait_exit = wait_exit
    session.playwright.stop = stop
    await Launcher.close(session)
    assert steps == ['chrome', 'driver']


def add_throwaway(manager: ProfileManager, name: str, port: int) -> Profile:
    """Сохраняет одноразовый профиль со своим прокси и папкой браузера."""
    profile = manager.writer.create_profile(
        name=name,
        fields=ProfileFields(proxy=f'203.0.113.10:{port}'),
        is_throwaway=True,
    )
    (manager.store.determine_browser_path(profile) / 'Default').mkdir(parents=True)

    return profile


async def test_leftover_throwaways_go_at_app_start(tmp_path: Path):
    """Приложение убили: при следующем старте остатки уходят с данными и прокси, обычные профили остаются."""
    crashed = ProfileManager(tmp_path)
    leftover = add_throwaway(crashed, name='left', port=1080)
    crashed.store.update_profile(
        profile_id=leftover.profile_id,
        changes={'created_at': leftover.created_at - timedelta(minutes=10)},
    )
    saved = crashed.writer.create_profile(name='saved', fields=ProfileFields(proxy='203.0.113.10:1081'))
    manager = ProfileManager(tmp_path)
    worker = asyncio.create_task(manager.throwaway_worker())
    async with asyncio.timeout(2):
        while leftover.profile_id in manager.store.profile_by_id:
            await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)
    worker.cancel()
    assert manager.store.list_profiles() == [saved]
    assert [entry.proxy_id for entry in manager.store.list_proxies()] == [saved.proxy_id]
    assert not manager.store.determine_profile_path(leftover).exists()


async def test_unopened_throwaway_expires(tmp_path: Path):
    """Одноразовый профиль, который никто не открыл, уходит через десять минут, открытый живёт дальше."""
    manager = ProfileManager(tmp_path)
    unopened = add_throwaway(manager, name='a', port=1080)
    opened = add_throwaway(manager, name='b', port=1081)
    manager.determine_state(opened.profile_id).status = ProfileStatus.RUNNING
    await manager._delete_idle_throwaways()
    assert len(manager.store.list_profiles()) == 2
    for profile in (unopened, opened):
        manager.determine_state(profile.profile_id).changed_at = utc_now() - timedelta(minutes=10)
    await manager._delete_idle_throwaways()
    assert manager.store.list_profiles() == [opened]
    assert [entry.proxy_id for entry in manager.store.list_proxies()] == [opened.proxy_id]


@pytest.mark.parametrize('is_stopped', [True, False])
async def test_throwaway_vanishes_with_browser(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, is_stopped: bool):
    """Браузер одноразового профиля закрылся сам или по stop: профиля нет, новый старт отвечает «нет профиля»."""
    manager = ProfileManager(tmp_path)
    manager.tab_interval_s = 0.01
    profile = add_throwaway(manager, name='once', port=1080)
    session = make_session(tmp_path, profile, pages=[], headless=True)

    async def launch(**_) -> BrowserSession:
        return session

    monkeypatch.setattr(manager, '_launch', launch)
    await manager.start(profile.profile_id, headless=True)
    if is_stopped:
        await manager.stop(profile.profile_id)
    else:
        session.closed.set()
    with pytest.raises(ProfileNotFoundError):
        await manager.start(profile.profile_id, headless=True)
    assert (manager.store.list_profiles(), manager.store.list_proxies()) == ([], [])
    assert not manager.store.determine_profile_path(profile).exists()


async def test_restarted_throwaway_stays(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Одноразовый профиль перезапустили с новым прокси: данные остаются до настоящего закрытия."""
    manager = ProfileManager(tmp_path)
    manager.tab_interval_s = 0.01
    profile = add_throwaway(manager, name='once', port=1080)

    async def launch(**_) -> BrowserSession:
        return make_session(tmp_path, profile, pages=[], headless=True)

    monkeypatch.setattr(manager, '_launch', launch)
    await manager.start(profile.profile_id, headless=True)
    await manager.stop(profile.profile_id, is_restarting=True)
    assert manager.store.find_profile('once')
    await manager.start(profile.profile_id, headless=True)
    await manager.stop(profile.profile_id)
    assert not manager.store.find_profile('once')


async def test_closing_browser_is_started_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Браузер только что закрыли, менеджер ещё убирает за ним: новый старт ждёт и открывает профиль."""
    manager = ProfileManager(tmp_path)
    profile, session = await start_fake(manager, monkeypatch, tmp_path, pages=[], headless=True)
    next_session = make_session(tmp_path, profile, pages=[], headless=True)

    async def launch(**_) -> BrowserSession:
        return next_session

    monkeypatch.setattr(manager, '_launch', launch)
    session.closed.set()
    assert await manager.start(profile.profile_id, headless=True) is next_session
    assert manager.is_running(profile.profile_id)
    await manager.stop(profile.profile_id)


async def test_browser_of_other_program_named(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Профиль открыт в другой программе, и Chrome вышел сразу: ошибка говорит, что закрыть."""
    manager = ProfileManager(tmp_path)
    profile = manager.store.save_profile(Profile(name='Shop'))
    monkeypatch.setattr(Launcher, 'launch', AsyncMock(side_effect=PlaywrightError('Target closed')))
    monkeypatch.setattr('antidetect.manager.ChromeProcess.is_running', lambda _: True)
    with pytest.raises(ProfileOpenElsewhereError, match='close it there first'):
        await manager.open_session(profile.profile_id, headless=True, restore_tabs=True)
    assert manager.determine_status(profile.profile_id) is ProfileStatus.FAILED


async def test_browser_of_other_container_named(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Профиль открыт в соседнем контейнере на том же томе: ошибка называет контейнер."""
    manager = ProfileManager(tmp_path)
    profile = manager.store.save_profile(Profile(name='Shop'))
    error = OpenInContainerError('The container fa5f29ff77cc has this profile open')
    monkeypatch.setattr(Launcher, 'launch', AsyncMock(side_effect=error))
    with pytest.raises(ProfileOpenElsewhereError, match='container fa5f29ff77cc'):
        await manager.open_session(profile.profile_id, headless=True, restore_tabs=True)
    assert manager.determine_status(profile.profile_id) is ProfileStatus.FAILED


async def test_wait_ends_when_browser_closes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Ожидание закрытия отвечает, как только браузер закрылся, а не по сроку, и слушатель не остаётся."""
    manager = ProfileManager(tmp_path)
    profile, session = await start_fake(manager, monkeypatch, tmp_path, pages=[], headless=True)
    waiting = asyncio.create_task(manager.wait_status(
        profile_id=profile.profile_id,
        statuses={ProfileStatus.STOPPED},
        timeout_s=30.0,
    ))
    await asyncio.sleep(0.05)
    assert not waiting.done()
    session.closed.set()
    assert await asyncio.wait_for(waiting, 10)
    assert manager.listeners == []


async def test_second_app_leaves_fresh_throwaway(tmp_path: Path):
    """Второе приложение той же папки не удаляет профиль, который скрипт только что завёл в первом."""
    first = ProfileManager(tmp_path)
    fresh = add_throwaway(first, name='fresh', port=1080)
    second = ProfileManager(tmp_path)
    await second._delete_idle_throwaways()
    assert first.store.reload_profile(fresh.profile_id) == fresh
    assert first.store.determine_profile_path(fresh).exists()


async def test_throwaway_deleted_elsewhere_stops_nothing(tmp_path: Path):
    """Один одноразовый профиль уже удалило другое приложение: остальные всё равно уходят."""
    first = ProfileManager(tmp_path)
    profiles = [add_throwaway(first, name=name, port=port) for name, port in (('a', 1080), ('b', 1081))]
    second = ProfileManager(tmp_path)
    await first.delete_profile(profiles[0].profile_id)
    for profile in profiles:
        second.determine_state(profile.profile_id).changed_at = utc_now() - timedelta(minutes=10)
    await second._delete_idle_throwaways()
    assert second.store.list_profiles() == []
    assert [path.name for path in (tmp_path / 'profiles').rglob('*')] == ['trash']


@pytest.mark.parametrize('is_opened', [True, False])
async def test_failed_restart_keeps_logins(tmp_path: Path, is_opened: bool):
    """
    Человек открыл одноразовый профиль, а перезапуск не удался: входы ждут его дольше десяти минут.
    Профиль, который так ни разу и не открылся, уходит.
    """
    manager = ProfileManager(tmp_path)
    profile = add_throwaway(manager, name='once', port=1080)
    if is_opened:
        profile = manager.store.update_profile(
            profile_id=profile.profile_id,
            changes={'last_started_at': utc_now() - timedelta(hours=1)},
        )
    state = manager.determine_state(profile.profile_id)
    state.is_opened_by_person = True
    state.changed_at = utc_now() - timedelta(minutes=10)
    await manager._delete_idle_throwaways()
    assert manager.store.list_profiles() == [profile] * is_opened


async def end_throwaway(
    manager: ProfileManager,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    is_clean: bool,
    is_opened_by_person: bool = True,
    is_stopped: bool = False,
) -> Profile:
    """Открывает одноразовый профиль, и его браузер кончается: сам или по кнопке Stop."""
    profile, session = await start_fake(manager, monkeypatch, tmp_path, pages=[], headless=True, is_throwaway=True)
    state = manager.determine_state(profile.profile_id)
    state.is_opened_by_person = is_opened_by_person
    session.plan.user_data_dir.mkdir(exist_ok=True)
    exit_mark = f'{{"user_experience_metrics.stability.exited_cleanly":{str(is_clean).lower()}}}'
    (session.plan.user_data_dir / 'Variations').write_text(exit_mark, encoding='utf-8')
    if is_stopped:
        await manager.stop(profile.profile_id)
    else:
        session.closed.set()
        await state.tracker

    return profile


async def test_crashed_throwaway_waits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Браузер упал: одноразовый профиль говорит об этом, ждёт человека десять минут и только потом уходит."""
    manager = ProfileManager(tmp_path)
    messages: list[str] = []
    manager.listeners.append(lambda event: messages.append(event.message))
    profile = await end_throwaway(manager, monkeypatch, tmp_path, is_clean=False)
    state = manager.determine_state(profile.profile_id)
    assert (messages[-1], state.status) == ('The browser has crashed', ProfileStatus.STOPPED)
    await manager._delete_idle_throwaways()
    assert manager.store.get_profile('Shop').throwaway
    state.changed_at = utc_now() - timedelta(minutes=10)
    await manager._delete_idle_throwaways()
    assert manager.store.list_profiles() == []


@pytest.mark.parametrize(('is_clean', 'is_opened_by_person', 'is_stopped'), [
    (True, True, False),
    (False, True, True),
    (False, False, False),
], ids=['person_closed_it', 'stop_of_app', 'crash_under_script'])
async def test_ended_throwaway_goes_at_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    is_clean: bool,
    is_opened_by_person: bool,
    is_stopped: bool,
):
    """Закрытый человеком или приложением профиль уходит сразу, профиль скрипта и после падения."""
    manager = ProfileManager(tmp_path)
    await end_throwaway(
        manager,
        monkeypatch,
        tmp_path,
        is_clean=is_clean,
        is_opened_by_person=is_opened_by_person,
        is_stopped=is_stopped,
    )
    assert manager.store.list_profiles() == []


async def test_crashed_throwaway_opens_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """После падения профиль открывается снова, а закрытый человеком исчезает как обычно."""
    manager = ProfileManager(tmp_path)
    profile = await end_throwaway(manager, monkeypatch, tmp_path, is_clean=False)
    session = make_session(tmp_path, profile, pages=[], headless=True)
    monkeypatch.setattr(manager, '_launch', AsyncMock(return_value=session))
    await manager.start(profile.profile_id, headless=True)
    assert manager.determine_status(profile.profile_id) is ProfileStatus.RUNNING
    session.closed.set()
    await manager.determine_state(profile.profile_id).tracker
    assert manager.store.list_profiles() == []


async def test_profile_kept_during_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Человек нажал «Keep», когда браузер уже закрылся и уборка началась: профиль остаётся."""
    manager = ProfileManager(tmp_path)
    profile = add_throwaway(manager, name='once', port=1080)

    def keep(_: MetalCache):
        manager.store.update_profile(profile_id=profile.profile_id, changes={'throwaway': False})

    monkeypatch.setattr(MetalCache, 'delete', keep)
    await manager._delete_throwaway(profile)
    assert manager.store.get_profile('once').profile_id == profile.profile_id
    assert manager.store.determine_browser_path(profile).exists()


@pytest.mark.parametrize('is_other_app', [True, False])
async def test_renamed_throwaway_stays(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, is_other_app: bool):
    """Человек дал одноразовому профилю имя, пока тот открыт: профиль остаётся со своими данными и прокси."""
    manager = ProfileManager(tmp_path)
    profile = add_throwaway(manager, name='once', port=1080)
    session = make_session(tmp_path, profile, pages=[], headless=True)

    async def launch(**_) -> BrowserSession:
        return session

    monkeypatch.setattr(manager, '_launch', launch)
    await manager.start(profile.profile_id, headless=True)
    store = ProfileManager(tmp_path).store if is_other_app else manager.store
    store.update_profile(profile_id=profile.profile_id, changes={'name': 'My shop'})
    await manager.stop(profile.profile_id)
    await manager._delete_idle_throwaways()
    kept = manager.store.get_profile('My shop')
    assert (kept.profile_id, kept.throwaway) == (profile.profile_id, False)
    assert manager.store.determine_browser_path(kept).exists()
    assert manager.store.list_proxies()[0].proxy_id == kept.proxy_id


async def test_chromium_download_logged_without_bars(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Драйвер рисует полосу из 80 знаков на каждые 10 %: в терминале install.sh и на странице Logs остаются одни числа."""
    driver_lines = ['Downloading Chromium', f'|{"■" * 8}{" " * 72}|  10% of 168.4 MiB', '', 'downloaded']
    script = f'import sys; sys.stdout.reconfigure(encoding="utf-8"); print({chr(10).join(driver_lines)!r})'
    monkeypatch.setattr(ChromeSetup, 'generate_install_command', staticmethod(lambda: [sys.executable, '-c', script]))
    lines: list[str] = []
    logger.enable('antidetect')
    sink_id = logger.add(lines.append, format='{extra[line]}', filter=lambda record: 'line' in record['extra'])
    try:
        await ProfileManager(tmp_path).install_chromium()
    finally:
        logger.remove(sink_id)
        logger.disable('antidetect')
    assert [line.strip() for line in lines] == ['Downloading Chromium', '10% of 168.4 MiB', 'downloaded']


@pytest.mark.parametrize(('error_line', 'reason'), [
    ('Error: getaddrinfo ENOTFOUND cdn.playwright.dev', 'The site of Chromium is not reachable, check the internet'),
    ('Error: connect ETIMEDOUT 203.0.113.7:443', 'The site of Chromium is not reachable, check the internet'),
    ('[Error: ENOSPC: no space left on device, write] {', 'ENOSPC: no space left on device, write'),
    ("Error: Download failed: server returned code 404 body ''", "Download failed: server returned code 404 body ''"),
])
async def test_failed_chromium_download_gives_reason(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error_line: str,
    reason: str,
):
    """Драйвер печатает причину, а за ней стек и итог без причины: раньше человек видел только последнюю строку стека."""
    driver_lines = [
        error_line,
        '    at GetAddrInfoReqWrap.onlookupall [as oncomplete] (node:internal/dns/promises:102:17) {',
        'Failed to install browsers',
        'Error: Download failure, code=1',
        '    at ChildProcess._handle.onexit (node:internal/child_process:324:12)',
    ]
    script = f'import sys; print({chr(10).join(driver_lines)!r}); sys.exit(1)'
    monkeypatch.setattr(ChromeSetup, 'generate_install_command', staticmethod(lambda: [sys.executable, '-c', script]))
    with pytest.raises(BrowserUnavailableError, match=f'^{re.escape(reason)}$'):
        await ProfileManager(tmp_path).install_chromium()
