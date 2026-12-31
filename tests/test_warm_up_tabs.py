import asyncio
from collections.abc import AsyncIterator
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from antidetect.downloads import SiteDownloads
from antidetect.warm_up.clock import Clock
from antidetect.warm_up.site_windows import SiteWindows
from antidetect.warm_up.tabs import Tabs
from tests.download_tools import FileBrowser, make_tab
from tests.warm_up_tools import FakeBrowser, FakeTab

SITE_URL = 'https://shop.example/'


@pytest.fixture
def browser() -> FakeBrowser:
    """Браузер, в котором открыта одна пустая вкладка."""
    return FakeBrowser()


@pytest.fixture
def files(tmp_path: Path) -> FileBrowser:
    """То, что браузер рассказывает о файлах сайтов."""
    return FileBrowser(tmp_path / 'Downloads')


@pytest.fixture
async def tabs(browser: FakeBrowser, files: FileBrowser, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Tabs]:
    """Вкладки прогрева без человеческих пауз."""
    monkeypatch.setattr('antidetect.warm_up.tabs.random.uniform', lambda *_: 0.0)
    tabs = Tabs(context=browser, downloads=SiteDownloads(files), windows=SiteWindows(Clock()))
    await tabs.attach()
    yield tabs
    tabs.detach()


async def finish_jobs(tabs: Tabs):
    """Ждёт мелкие дела вкладок: закрыть окно, ответить на вопрос."""
    await asyncio.sleep(0)
    await asyncio.gather(*tabs.jobs)


async def test_first_tab_is_taken(tabs: Tabs, browser: FakeBrowser):
    """Пустую вкладку, с которой начинает браузер, прогрев берёт себе, вторую открывает рядом."""
    first = await tabs.open_new()
    second = await tabs.open_new()
    assert browser.pages == [first, second] == tabs.pages


async def test_minimized_window_stays_so(tabs: Tabs, browser: FakeBrowser, monkeypatch: pytest.MonkeyPatch):
    """Chrome разворачивает свёрнутое окно ради новой вкладки и ради показа прежней: человек его свернул не для этого."""
    first = await tabs.open_new()
    assert first.shown_count == 1

    async def open_behind(page: FakeTab) -> FakeTab:
        assert page is first

        return browser.open_tab(FakeTab())

    monkeypatch.setattr('antidetect.warm_up.tabs.Launcher.open_tab_behind', open_behind)
    monkeypatch.setattr(browser, 'new_page', AsyncMock(side_effect=AssertionError('Окно развернулось')))
    browser.window.state = 'minimized'
    second = await tabs.open_new()
    await tabs.show(first)
    assert (first.shown_count, second.shown_count) == (1, 0)
    assert tabs.list_open() == [second, first]
    browser.window.state = 'normal'
    await tabs.show(second)
    assert second.shown_count == 1


async def test_foreign_tab_is_left_alone(tabs: Tabs, browser: FakeBrowser):
    """Вкладка, которую открыл человек, и её окна прогреву не принадлежат."""
    await tabs.open_new()
    mail = browser.open_tab(FakeTab(url='https://mail.example/'))
    letter = browser.open_tab(FakeTab(url='https://mail.example/1', opener=mail))
    await finish_jobs(tabs)
    assert mail not in tabs.pages
    assert letter not in tabs.pages
    assert not mail.is_closed()
    assert not letter.is_closed()


async def test_new_tab_of_person_is_theirs(tabs: Tabs, browser: FakeBrowser):
    """Человек нажал Ctrl+T и ещё набирает адрес: прогрев открывает свою вкладку, а эту не трогает."""
    await tabs.open_new()
    empty = browser.open_tab(FakeTab(url='chrome://newtab/'))
    assert await tabs.open_new() is not empty
    assert empty not in tabs.pages


async def test_pop_up_is_closed(tabs: Tabs, browser: FakeBrowser):
    """Окно, которое сайт открыл сам, закрывается."""
    page = await tabs.open_new()
    pop_up = browser.open_tab(FakeTab(url='https://ads.example/', opener=page))
    await finish_jobs(tabs)
    assert pop_up.is_closed()
    assert tabs.list_open() == [page]


async def test_oldest_tabs_are_closed(tabs: Tabs, browser: FakeBrowser):
    """Больше пяти вкладок прогрев не держит, закрывает самые старые."""
    pages = [await tabs.open_new() for _ in range(7)]
    assert [page.is_closed() for page in pages] == [True] * 2 + [False] * 5
    assert tabs.list_open() == pages[2:]


async def test_crashed_tab_is_closed_later(tabs: Tabs, browser: FakeBrowser):
    """Упавшая вкладка закрывается после того, как рядом открылась новая: без вкладок Chrome гаснет."""
    crashed = await tabs.open_new()
    crashed.send('crash', crashed)
    assert not tabs.list_open()
    assert not crashed.is_closed()
    page = await tabs.open_new()
    assert tabs.list_open() == [page]
    assert crashed.is_closed()


@pytest.mark.parametrize(('kind', 'expected'), [
    ('alert', 'dismiss'),
    ('confirm', 'dismiss'),
    ('beforeunload', 'accept'),
])
async def test_dialog_is_answered(tabs: Tabs, kind: str, expected: str):
    """alert() и confirm() закрываются отказом, «Уйти со страницы?» согласием."""
    page = await tabs.open_new()
    dialog = SimpleNamespace(type=kind, accept=AsyncMock(), dismiss=AsyncMock())
    page.send('dialog', dialog)
    await finish_jobs(tabs)
    answers = {'accept': dialog.accept.await_count, 'dismiss': dialog.dismiss.await_count}
    assert answers == {'accept': 0, 'dismiss': 0} | {expected: 1}


@pytest.mark.parametrize('state', ['minimized', 'normal'])
async def test_leave_question_minimizes_window_again(tabs: Tabs, browser: FakeBrowser, state: str):
    """«Уйти со страницы?» возвращает свёрнутое окно на экран: прогрев отвечает и сворачивает его снова."""
    page = await tabs.open_new()
    browser.window.state = state
    await tabs.show(page)
    browser.window.state = 'normal'
    dialog = SimpleNamespace(type='beforeunload', accept=AsyncMock(), page=page)
    page.send('dialog', dialog)
    await finish_jobs(tabs)
    dialog.accept.assert_awaited_once()
    assert browser.window.state == state


async def test_download_is_refused(tabs: Tabs, files: FileBrowser):
    """Файл, который страница шлёт сама, не остаётся в «Загрузках», а файл из вкладки человека скачивается дальше."""
    tabs.pages.append(make_tab('own'))
    own_path = files.give('ad.zip')
    person_path = files.give('contract.pdf', frame_id='person')
    guid = files.begin('ad.apk', frame_id='own-inner')
    files.begin('film.mp4', frame_id='person')
    await finish_jobs(tabs)
    assert (own_path.exists(), person_path.exists()) == (False, True)
    stopped = [parameters['guid'] for method, parameters in files.commands if method == 'Browser.cancelDownload']
    assert guid in stopped
    assert not any('film' in name or 'contract' in name for name in stopped)


class Link:
    """Ссылка: щелчок по ней меняет вкладки так, как сказано."""

    def __init__(self, *changes):
        self.changes = changes
        self.buttons = []

    async def click(self, button: str, timeout: float):
        """Нажимает ссылку."""
        self.buttons.append(button)
        for change in self.changes:
            change()


def go(tab: FakeTab, url: str):
    """Переводит вкладку на другой адрес."""
    tab.url = url


async def follow(tabs: Tabs, page: FakeTab, link: Link, in_new_tab: bool = False) -> FakeTab | None:
    """Нажимает ссылку на сайт."""
    return await tabs.follow(
        page=page,
        link=link,
        in_new_tab=in_new_tab,
        is_there=lambda url: url.startswith(SITE_URL),
    )


async def test_link_opens_in_same_tab(tabs: Tabs):
    """Обычный щелчок оставляет вкладку той же."""
    page = await tabs.open_new()
    link = Link(partial(go, page, SITE_URL))
    assert await follow(tabs, page, link) is page
    assert link.buttons == ['left']


async def test_link_opens_in_new_tab(tabs: Tabs, browser: FakeBrowser):
    """
    Вкладка средней кнопки приходит без того, кто её открыл, как Ctrl+T человека: своей она
    становится только на время щелчка.
    """
    page = await tabs.open_new()
    site = FakeTab(url=SITE_URL)
    link = Link(partial(browser.open_tab, site))
    assert await follow(tabs, page, link, in_new_tab=True) is site
    assert link.buttons == ['middle']
    assert tabs.list_open() == [page, site]
    assert site.shown_count == 1
    late = browser.open_tab(FakeTab(url=SITE_URL))
    assert late not in tabs.pages


@pytest.mark.parametrize('state', ['minimized', 'normal'])
async def test_link_minimizes_window_again(tabs: Tabs, browser: FakeBrowser, state: str):
    """Щелчок по ссылке, которая открывает вкладку, возвращает окно на экран: свёрнутое сворачивается снова."""
    page = await tabs.open_new()
    site = FakeTab(url=SITE_URL, opener=page)

    def open_site():
        browser.window.state = 'normal'
        browser.open_tab(site)

    browser.window.state = state
    assert await follow(tabs, page, Link(open_site)) is site
    await finish_jobs(tabs)
    assert browser.window.state == state
    assert site.shown_count == (state == 'normal')


@pytest.mark.parametrize('state', ['minimized', 'normal'])
async def test_popup_minimizes_window_again(tabs: Tabs, browser: FakeBrowser, state: str):
    """Сайт сам открыл окно через секунду после щелчка: оно закрывается, а свёрнутое прогрев сворачивает снова."""
    page = await tabs.open_new()
    browser.window.state = state
    assert await follow(tabs, page, Link(partial(go, page, SITE_URL))) is page
    browser.window.state = 'normal'
    popup = browser.open_tab(FakeTab(url='https://ads.example/', opener=page))
    await finish_jobs(tabs)
    assert popup.is_closed()
    assert browser.window.state == state


async def test_ad_beside_link_is_closed(tabs: Tabs, browser: FakeBrowser):
    """Щелчок открыл сайт и рекламу: реклама закрывается, прогрев идёт на сайт."""
    page = await tabs.open_new()
    ad = FakeTab(url='https://ads.example/', opener=page)
    link = Link(partial(browser.open_tab, ad), partial(go, page, SITE_URL))
    assert await follow(tabs, page, link) is page
    await finish_jobs(tabs)
    assert ad.is_closed()


async def test_link_that_leads_nowhere(tabs: Tabs):
    """Ссылка ничего не открыла: прогрев не ждёт её вечно."""
    page = await tabs.open_new()
    tabs.leave_timeout_s = 0.2
    assert await follow(tabs, page, Link()) is None


async def test_link_to_dead_site(tabs: Tabs):
    """Страница ошибки Chrome это тоже ответ: дальше её читает тот, кто звал."""
    page = await tabs.open_new()
    link = Link(partial(go, page, 'chrome-error://chromewebdata/'))
    assert await follow(tabs, page, link) is page
