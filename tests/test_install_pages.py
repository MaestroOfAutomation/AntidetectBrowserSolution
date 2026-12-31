"""Страница «Спасибо за установку»: расширение показывает её один раз, а не при каждом старте профиля."""

import asyncio
import json
from pathlib import Path

import pytest
from pyee.asyncio import AsyncIOEventEmitter

from antidetect.abs_features import AbsFeatures
from antidetect.install_pages import InstallPageGuard
from antidetect.manager import ProfileManager
from antidetect.structures import BrowserKind, Profile
from tests.conftest import wait_until
from tests.test_extensions import MANIFEST, make_folder

HELP_URL = 'https://welcome.wallet.example/hi?id=1#top'
WALLET_CODE = "chrome.tabs.create({url: 'https://go.wallet.example/hi'})"


class FakePage:
    """Вкладка, которая помнит, закрыли ли её."""

    def __init__(self, context: 'FakeContext', url: str, opener: object | None = None, referrer: str = ''):
        self.context = context
        self.url = url
        self.opener_page = opener
        self.referrer = referrer

    async def opener(self) -> object | None:
        return self.opener_page

    async def evaluate(self, code: str) -> str:
        assert code == 'document.referrer'

        return self.referrer

    async def close(self):
        self.context.pages.remove(self)


class FakeContext(AsyncIOEventEmitter):
    """Контекст с первой вкладкой браузера."""

    def __init__(self):
        super().__init__()
        self.pages = [FakePage(self, 'about:blank')]

    def open_page(self, url: str, opener: object | None = None, referrer: str = ''):
        """Открывает вкладку так, как её видит приложение."""
        page = FakePage(self, url, opener, referrer)
        self.pages.append(page)
        self.emit('page', page)

    def list_urls(self) -> list[str]:
        """Адреса открытых вкладок."""
        return [page.url for page in self.pages]


@pytest.fixture
def wallet_path(tmp_path: Path) -> Path:
    """Расширение, в коде которого есть адрес его страницы."""
    folder = make_folder(tmp_path / 'wallet')
    (folder / 'background.js').write_text(WALLET_CODE, encoding='utf-8')

    return folder


async def start(
    profile_path: Path,
    extension_path: Path,
    *urls: str,
    opener: object | None = None,
    referrer: str = '',
    is_last_time: bool = False,
) -> list[str]:
    """Один старт профиля: расширение или человек открывает вкладки. Возвращает те, что остались."""
    context = FakeContext()
    guard = InstallPageGuard(
        context=context,
        user_data_dir=profile_path,
        extension_paths=[str(extension_path)],
        is_last_time=is_last_time,
    )
    guard.watch_s = 0.2
    guard.attach()
    await wait_until(lambda: context.listeners('page'), 'Приложение не следит за вкладками')
    for url in urls:
        context.open_page(url, opener=opener, referrer=referrer)
    await wait_until(lambda: not guard.tasks, 'Приложение следит за вкладками дольше положенного')

    return context.list_urls()[1:]


@pytest.mark.parametrize('kind', ['site', 'own page'])
async def test_page_shown_once(tmp_path: Path, wallet_path: Path, kind: str):
    """Первый старт показывает страницу, следующие её закрывают, даже когда метка в адресе другая."""
    guard = InstallPageGuard(context=FakeContext(), user_data_dir=tmp_path, extension_paths=[str(wallet_path)], is_last_time=False)
    guard._load()
    url = HELP_URL if kind == 'site' else f'chrome-extension://{guard.new_extensions[0].extension_id}/hi.html?id=1#top'
    assert await start(tmp_path, wallet_path, url) == [url]
    assert await start(tmp_path, wallet_path, url.replace('id=1', 'id=2')) == []
    assert await start(tmp_path, wallet_path, url) == []


@pytest.mark.parametrize('url', ['chrome://newtab/', 'about:blank', 'https://shop.example/hi'])
async def test_tab_of_person_stays(tmp_path: Path, wallet_path: Path, url: str):
    """Новая вкладка человека и страница, о которой расширение не знает, остаются на каждом старте."""
    for _ in range(2):
        assert await start(tmp_path, wallet_path, url) == [url]


async def test_link_of_page_stays(tmp_path: Path, wallet_path: Path):
    """Ту же страницу открыла ссылка на сайте: это человек, вкладка остаётся."""
    await start(tmp_path, wallet_path, HELP_URL)
    assert await start(tmp_path, wallet_path, HELP_URL, opener=object()) == [HELP_URL]


@pytest.mark.parametrize('is_known', [True, False])
async def test_ctrl_click_stays(tmp_path: Path, wallet_path: Path, is_known: bool):
    """Ctrl+щелчок по ссылке: вкладка остаётся на каждом старте, даже когда расширение уже показало эту страницу."""
    if is_known:
        await start(tmp_path, wallet_path, HELP_URL)
    for _ in range(3):
        assert await start(tmp_path, wallet_path, HELP_URL, referrer='https://wallet.example/') == [HELP_URL]


async def test_page_is_closed_once(tmp_path: Path, wallet_path: Path):
    """Расширение открыло страницу снова, она закрыта, следом её открыл человек из закладки: эта остаётся."""
    (tmp_path / 'install-pages.json').write_text(
        json.dumps({'wallet': {'version': '1.2.0', 'urls': ['https://welcome.wallet.example/hi']}}),
        encoding='utf-8',
    )
    assert await start(tmp_path, wallet_path, HELP_URL, HELP_URL) == [HELP_URL]


async def test_new_version_shows_new_page(tmp_path: Path, wallet_path: Path):
    """Новая версия открыла другую страницу: её видно один раз, а прежняя больше не появляется."""
    await start(tmp_path, wallet_path, HELP_URL)
    (wallet_path / 'manifest.json').write_text(json.dumps(MANIFEST | {'version': '2.0'}), encoding='utf-8')
    news_url = 'https://wallet.example/news'
    # Id расширения без ключа зависит от папки, она прежняя.
    assert await start(tmp_path, wallet_path, HELP_URL, news_url) == [news_url]
    assert await start(tmp_path, wallet_path, HELP_URL, news_url) == []


async def test_last_tab_stays(tmp_path: Path, wallet_path: Path):
    """Страница расширения осталась единственной вкладкой: с последней вкладкой закрылся бы весь браузер."""
    await start(tmp_path, wallet_path, HELP_URL)
    context = FakeContext()
    context.pages = [FakePage(context, HELP_URL)]
    guard = InstallPageGuard(context=context, user_data_dir=tmp_path, extension_paths=[str(wallet_path)], is_last_time=False)
    guard.watch_s = 0.05
    guard.attach()
    await asyncio.sleep(0.2)
    assert context.list_urls() == [HELP_URL]


async def test_page_closed_at_first_start_of_new_abs(tmp_path: Path, wallet_path: Path):
    """
    Новая ABS ставит расширения прежнего профиля ещё раз, на первом старте: известная страница закрыта. Дальше ABS помнит
    расширения сама, и приложение вкладки не трогает.
    """
    assert await start(tmp_path, wallet_path, HELP_URL) == [HELP_URL]
    assert await start(tmp_path, wallet_path, HELP_URL, is_last_time=True) == []
    assert not (tmp_path / 'install-pages.json').exists()


def test_new_abs_watches_no_new_profile(tmp_path: Path, wallet_path: Path):
    """Профиль, который другого браузера не видел: приложение за его вкладками не следит."""
    context = FakeContext()
    InstallPageGuard(
        context=context,
        user_data_dir=tmp_path,
        extension_paths=[str(wallet_path)],
        is_last_time=True,
    ).attach()
    assert not context.listeners('close')


@pytest.mark.parametrize('content', ['', '[]', '{"wallet": 1}', '\x00\x00'])
async def test_damaged_file_starts_anew(tmp_path: Path, wallet_path: Path, content: str):
    """Файл с памятью испорчен: страница показана ещё раз, старт не сломан."""
    (tmp_path / 'install-pages.json').write_text(content, encoding='utf-8')
    assert await start(tmp_path, wallet_path, HELP_URL) == [HELP_URL]
    assert await start(tmp_path, wallet_path, HELP_URL) == []


async def test_closed_browser_ends_watch(tmp_path: Path, wallet_path: Path):
    """Браузер закрыли через секунду: слежение кончается с ним, а расширение остаётся новым."""
    context = FakeContext()
    guard = InstallPageGuard(context=context, user_data_dir=tmp_path, extension_paths=[str(wallet_path)], is_last_time=False)
    guard.attach()
    await wait_until(lambda: context.listeners('page'), 'Приложение не следит за вкладками')
    context.emit('close', context)
    await wait_until(lambda: not guard.tasks, 'Слежение осталось после браузера')
    assert not (tmp_path / 'install-pages.json').exists()


@pytest.mark.parametrize(('browser', 'features', 'expected'), [
    (BrowserKind.ABS, frozenset({'extensions_stay'}), True),
    (BrowserKind.ABS, frozenset({'passkey_store'}), False),
    (BrowserKind.ABS, frozenset(), False),
    (BrowserKind.CHROME, frozenset({'extensions_stay'}), False),
])
def test_new_abs_keeps_extensions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    browser: BrowserKind,
    features: frozenset[str],
    expected: bool,
):
    """ABS с этой возможностью ставит расширение один раз сама."""
    monkeypatch.setattr(AbsFeatures, 'list_names', lambda _features: features)
    manager = ProfileManager(tmp_path / 'data')
    assert manager._has_lasting_extensions(Profile(name='Shop', browser=browser)) is expected
