import asyncio
from pathlib import Path

import pytest

from antidetect.browser import ChromeSetup
from antidetect.launcher import BrowserSession
from antidetect.manager import ProfileManager
from antidetect.store import ProxyNotFoundError
from antidetect.structures import Profile, ProfileStatus, ProxyEntry, Settings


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
