import asyncio
import os
import socket
import sys
from pathlib import Path

import pytest

from antidetect.browser import ChromeSetup
from antidetect.launcher import BrowserSession
from antidetect.manager import ProfileAlreadyRunningError, ProfileManager
from antidetect.store import ProxyNotFoundError
from antidetect.structures import GeoInfo, Profile, ProfileStatus, ProxyCheck, ProxyEntry, Settings


class FakePage:
    """Вкладка с адресом."""

    def __init__(self, url: str):
        self.url = url


class FakeContext:
    """Контекст patchright без браузера: вкладки задаёт тест."""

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
) -> tuple[Profile, BrowserSession]:
    """Запускает профиль Shop с подставной сессией вместо Chrome."""
    manager.tab_interval_s = 0.01
    profile = manager.store.save_profile(Profile(name='Shop'))
    session = make_session(tmp_path, profile, pages=pages, headless=headless)

    async def launch(**_) -> BrowserSession:
        return session

    monkeypatch.setattr(manager, '_launch', launch)
    await manager.start(profile.profile_id, headless=headless)

    return profile, session


async def test_closed_window_stops_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Окно закрыли, а Chrome на macOS остался работать: менеджер закрывает его и показывает «остановлен»."""
    manager = ProfileManager(tmp_path)
    profile, session = await start_fake(manager, monkeypatch, tmp_path, pages=[], headless=False)
    await asyncio.wait_for(manager.determine_state(profile.profile_id).tracker, 1)
    assert session.context.is_closed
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
    """Сброс закрывает браузер, убирает папку браузера и сохранённые вкладки."""
    manager = ProfileManager(tmp_path)
    profile, session = await start_fake(manager, monkeypatch, tmp_path, pages=[FakePage('https://a.example/')], headless=False)
    manager.store.update_profile(profile_id=profile.profile_id, changes={'tabs': ['https://a.example/']})
    browser_path = manager.store.determine_browser_path(profile)
    (browser_path / 'Default').mkdir(parents=True)
    (browser_path / 'Default' / 'Cookies').write_text('cookies')
    await manager.reset_browser_data(profile.profile_id)
    assert session.context.is_closed
    assert not browser_path.exists()
    assert list(browser_path.parent.iterdir()) == [browser_path.parent / 'profile.json']
    assert manager.store.get_profile(profile.profile_id).tabs == []


async def test_reset_waits_for_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Сброс во время запуска ждёт его конца, а потом закрывает запущенный браузер."""
    manager = ProfileManager(tmp_path)
    profile = manager.store.save_profile(Profile(name='Shop'))
    session = make_session(tmp_path, profile, pages=[FakePage('https://a.example/')], headless=False)
    started = asyncio.Event()

    async def launch(**_) -> BrowserSession:
        started.set()
        await asyncio.sleep(0.05)

        return session

    monkeypatch.setattr(manager, '_launch', launch)
    start = asyncio.create_task(manager.start(profile.profile_id))
    await started.wait()
    await manager.reset_browser_data(profile.profile_id)
    await start
    assert session.context.is_closed
    assert manager.determine_status(profile.profile_id) is ProfileStatus.STOPPED


@pytest.mark.skipif(sys.platform == 'win32', reason='SingletonLock Chrome ставит на macOS и Linux')
@pytest.mark.parametrize(
    ('pid', 'is_kept'),
    [
        (os.getpid(), True),
        (2 ** 22 + 7, False),
    ],
)
async def test_reset_refuses_live_chrome_lock(tmp_path: Path, pid: int, is_kept: bool):
    """Живой Chrome другой программы держит папку — сброс отказывает, а замок упавшего Chrome не мешает."""
    manager = ProfileManager(tmp_path)
    profile = manager.store.save_profile(Profile(name='Shop'))
    browser_path = manager.store.determine_browser_path(profile)
    browser_path.mkdir(parents=True)
    os.symlink(f'{socket.gethostname()}-{pid}', browser_path / 'SingletonLock')
    if is_kept:
        with pytest.raises(ProfileAlreadyRunningError, match='another program'):
            await manager.reset_browser_data(profile.profile_id)
    else:
        await manager.reset_browser_data(profile.profile_id)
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
        manager.store.detach_browser_data(profile.profile_id)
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
