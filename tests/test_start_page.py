import asyncio
import re
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from patchright.async_api import Error as PlaywrightError

from antidetect.browser import ChromeSetup
from antidetect.cookie_jar import CookieJar
from antidetect.gui import start_page
from antidetect.gui.constants import START_STOPPED_TEXT
from antidetect.gui.start_page import StartPage
from antidetect.gui.structures import StartFacts
from antidetect.launcher import BrowserSession, Launcher
from antidetect.manager import ProfileManager
from antidetect.proxy import ProxyParser
from antidetect.structures import (
    BrowserKind,
    ExitState,
    FingerprintPlatform,
    GeoInfo,
    HeadlessMode,
    Profile,
    ProxyCheck,
    Settings,
    SiteCookie,
    StartPageKind,
)
from tests.conftest import wait_until

PROXY_URL = 'socks5://shop-login:secret@203.0.113.7:1080'
BERLIN = GeoInfo(
    ip='198.51.100.24',
    country_code='DE',
    city='Berlin',
    timezone='Europe/Berlin',
    asn=24940,
    network='<i>Hetzner</i>',
)
COOKIE = SiteCookie(name='session', value='cookie-value', domain='pay.shop.example')


class FakePage:
    """Вкладка: запоминает, что на ней показали, и сама отвечает за DevTools и вид страницы."""

    def __init__(self, url: str):
        self.url = url
        self.context = self
        self.history = [{'id': 1, 'url': url}]
        self.shown: list[StartFacts] = []
        self.is_view_dead = False

    def on(self, event: str, handler: Callable):
        """Запоминает, кто ждёт загрузки документа."""
        assert event == 'domcontentloaded'
        self.on_load = handler

    def is_closed(self) -> bool:
        """Вкладку в тесте не закрывают."""
        return False

    async def new_cdp_session(self, page: 'FakePage') -> 'FakePage':
        """Сама себе DevTools."""
        return page

    async def send(self, command: str) -> dict:
        """Отвечает, какая запись истории открыта."""
        assert command == 'Page.getNavigationHistory'

        return {'currentIndex': len(self.history) - 1, 'entries': self.history}

    async def evaluate_handle(self, script: str, markup: str) -> 'FakePage':
        """Сама себе вид страницы в новом документе."""
        self.is_view_dead = False

        return self

    async def evaluate(self, script: str, facts: StartFacts):
        """Показывает данные, если документ ещё тот же."""
        if self.is_view_dead:
            raise PlaywrightError('Execution context was destroyed')

        self.shown.append(facts)

    def load(self, url: str):
        """Меняет документ: прежний вид страницы мёртв."""
        self.url, self.is_view_dead = url, True
        self.on_load(self)

    def go(self, url: str):
        """Открывает в той же вкладке другой документ."""
        self.history = [*self.history, {'id': len(self.history) + 1, 'url': url}]
        self.load(url)

    def go_back(self, has_event: bool):
        """Возвращается к первой записи. Из bfcache страница приходит без события о загрузке."""
        self.history = self.history[:1]
        if has_event:
            self.load('about:blank')
        self.url = 'about:blank'


class FakeContext:
    """Контекст patchright без браузера: вкладки задаёт тест."""

    browser = SimpleNamespace(version='159.0.8154.113')

    def __init__(self, urls: list[str]):
        self.pages = [FakePage(url) for url in urls]

    def on(self, event: str, handler: Callable):
        """Сам браузер в тесте не закрывается, подписка не нужна."""


@pytest.fixture
def manager(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ProfileManager:
    """Менеджер с пустой папкой данных, у каждого браузера одна кука."""
    monkeypatch.setattr(CookieJar, 'list_open', AsyncMock(return_value=[COOKIE]))
    manager = ProfileManager(tmp_path)
    manager.store.load()

    return manager


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Адреса, которые открыла настройка вместо страницы профиля."""
    opened_urls = []

    async def open_new_tab(self: Launcher, session: BrowserSession):
        opened_urls.append('chrome://newtab/')

    async def open_pages(self: Launcher, session: BrowserSession, urls: list[str]):
        opened_urls.extend(urls)

    monkeypatch.setattr(Launcher, 'open_new_tab', open_new_tab)
    monkeypatch.setattr(Launcher, 'open_pages', open_pages)

    return opened_urls


@pytest.fixture
def page(manager: ProfileManager) -> StartPage:
    """Стартовая страница, которая обновляется без пауз."""
    page = StartPage(manager)
    page.interval_s = page.timeout_s = 0.02

    return page


def make_session(
    manager: ProfileManager,
    urls: tuple[str, ...] = ('about:blank',),
    headless: HeadlessMode = False,
    check: ProxyCheck | None = None,
    **fields: object,
) -> BrowserSession:
    """Запущенный профиль Shop без браузера, с check за прокси."""
    store = manager.store
    profile = store.save_profile(Profile(profile_id='shop', name='Shop', **fields))
    plan = ChromeSetup(store.settings).generate_plan(
        profile=profile,
        user_data_dir=store.determine_browser_path(profile),
        proxy=ProxyParser().parse(PROXY_URL) if check else None,
        browser_proxy='socks5://127.0.0.1:1080' if check else None,
        geo=check.geo if check else None,
        headless=headless,
        cdp=False,
        extension_paths=[],
    )
    session = BrowserSession(
        plan=plan,
        playwright=AsyncMock(),
        context=FakeContext(list(urls)),
        relay=None,
        display=None,
        proxy_check=check,
    )
    manager.history.add_start(
        plan=plan,
        proxy_check=check,
        browser_version=session.browser_version,
        started_at=session.started_at,
    )

    return session


def list_notes(facts: StartFacts) -> list[str]:
    """Предложения страницы сверху вниз."""
    return [note['text'] for note in facts['notes']]


async def open_window(page: StartPage, session: BrowserSession) -> list[FakePage]:
    """Открывает окно, ждёт несколько обновлений страницы и возвращает вкладки."""
    await page.open_first_tab(session)
    await asyncio.sleep(0.1)

    return session.context.pages


async def test_profile_page_is_first_tab(manager: ProfileManager, page: StartPage):
    """По умолчанию страница профиля видна в пустой первой вкладке: ни в адресе, ни во вкладках профиля, ни на диске её нет."""
    session = make_session(manager, urls=('about:blank', 'about:blank'))
    first_tab, second_tab = await open_window(page=page, session=session)
    assert [facts['name'] for facts in first_tab.shown] == ['Shop']
    assert (first_tab.url, session.list_tabs(), second_tab.shown) == ('about:blank', [], [])
    assert not list(manager.store.profiles_path.rglob('*start*'))


@pytest.mark.parametrize(
    ('settings', 'expected'),
    [
        (Settings(start_page=StartPageKind.NEW_TAB), ['chrome://newtab/']),
        (Settings(start_page='addresses', start_urls=['a.example', 'b.example']), ['a.example', 'b.example']),
    ],
)
async def test_setting_picks_first_tab(
    manager: ProfileManager, page: StartPage, opened: list[str], settings: Settings, expected: list[str],
):
    """Настройка открывает новую вкладку браузера или свои адреса вместо страницы профиля."""
    manager.store.save_settings(settings)
    [tab] = await open_window(page=page, session=make_session(manager))
    assert (opened, tab.shown) == (expected, [])


async def test_empty_addresses_open_profile_page(manager: ProfileManager, page: StartPage, opened: list[str]):
    """Выбраны свои адреса, но ни одного нет: открывается страница профиля, а не пустое окно."""
    manager.store.save_settings(Settings(start_page=StartPageKind.ADDRESSES))
    [tab] = await open_window(page=page, session=make_session(manager))
    assert (opened, len(tab.shown)) == ([], 1)


@pytest.mark.parametrize('kind', list(StartPageKind))
@pytest.mark.parametrize(
    'fields',
    [
        {'urls': ('about:blank', 'https://shop.example/cart')},
        {'start_urls': ['about:blank']},
        {'headless': True},
    ],
)
async def test_setting_is_for_empty_windows(
    manager: ProfileManager, page: StartPage, opened: list[str], kind: StartPageKind, fields: dict,
):
    """Сохранённые вкладки и начальные страницы профиля важнее настройки, даже about:blank, а без окна вкладку берёт скрипт."""
    manager.store.save_settings(Settings(start_page=kind, start_urls=['a.example']))
    tabs = await open_window(page=page, session=make_session(manager, **fields))
    assert (opened, tabs[0].shown) == ([], [])


async def test_virtual_screen_has_no_page(manager: ProfileManager, page: StartPage):
    """Окна на виртуальном экране никто не видит: первая вкладка остаётся пустой."""
    session = make_session(manager)
    session.display = SimpleNamespace()
    [tab] = await open_window(page=page, session=session)
    assert tab.shown == []


async def test_changes_reach_open_page(manager: ProfileManager, page: StartPage):
    """Профиль переименовали: страница узнаёт об этом сама, а без перемен её не трогают."""
    [tab] = await open_window(page=page, session=make_session(manager))
    assert len(tab.shown) == 1
    manager.store.update_profile(profile_id='shop', changes={'name': 'Shop DE'})
    await wait_until(lambda: len(tab.shown) == 2, 'the new name is not on the page')
    assert tab.shown[1]['name'] == 'Shop DE'


@pytest.mark.parametrize('has_event', [True, False])
async def test_site_in_tab_gets_nothing(manager: ProfileManager, page: StartPage, has_event: bool):
    """Во вкладке открыли сайт: на нём ничего не выполняется, а после «назад» страница рисуется снова один раз, из bfcache тоже."""
    [tab] = await open_window(page=page, session=make_session(manager))
    tab.go('https://shop.example/')
    await asyncio.sleep(0.1)
    assert len(tab.shown) == 1
    tab.go_back(has_event)
    await asyncio.sleep(0.1)
    assert len(tab.shown) == 2


async def test_blank_page_of_site_gets_nothing(manager: ProfileManager, page: StartPage):
    """Сайт сам перевёл вкладку на about:blank: её читает всплывающее окно сайта, поэтому профиля там нет."""
    [tab] = await open_window(page=page, session=make_session(manager))
    tab.go('about:blank')
    await asyncio.sleep(0.1)
    assert len(tab.shown) == 1


async def test_failed_page_stops_no_start(manager: ProfileManager, page: StartPage, monkeypatch: pytest.MonkeyPatch):
    """Данные страницы не собрались: запуск этого не видит, вкладка остаётся пустой."""
    monkeypatch.setattr(page, 'generate_facts', Mock(side_effect=KeyError('Graphics')))
    [tab] = await open_window(page=page, session=make_session(manager))
    assert tab.shown == []
    page.generate_facts.assert_called_once()


async def test_silent_chrome_holds_no_start(manager: ProfileManager, page: StartPage, monkeypatch: pytest.MonkeyPatch):
    """Chrome не ответил про куки: запуск не ждёт, а страница появляется, когда он ответит."""
    is_silent = True

    async def list_open(self: CookieJar, session: BrowserSession) -> list[SiteCookie]:
        await asyncio.sleep(60.0 if is_silent else 0.0)

        return []

    monkeypatch.setattr(CookieJar, 'list_open', list_open)
    session = make_session(manager)
    await asyncio.wait_for(page.open_first_tab(session), timeout=0.01)
    await asyncio.sleep(0.1)
    [tab] = session.context.pages
    assert tab.shown == []
    is_silent = False
    await wait_until(lambda: len(tab.shown) == 1, 'the page did not appear')


async def test_cancel_with_answer_ends_updates(manager: ProfileManager, page: StartPage):
    """Задачу страницы отменили вместе с ответом Chrome: она заканчивается, а не идёт вечно."""
    session = make_session(manager)
    try:
        for turn_count in range(12):
            other_tasks = asyncio.all_tasks()
            await page.open_first_tab(session)
            [worker] = asyncio.all_tasks() - other_tasks
            for _ in range(turn_count):
                await asyncio.sleep(0.0)
            worker.cancel()
            _, endless = await asyncio.wait({worker}, timeout=1.0)
            assert not endless, f'the cancel is lost after {turn_count} turns of the loop'

    finally:
        session.closed.set()


async def test_stopped_pages_are_explained(manager: ProfileManager, page: StartPage):
    """IP сменился, и страницы не грузятся: поверх них открывается страница профиля и говорит почему."""
    session = make_session(manager, urls=('https://shop.example/',), check=ProxyCheck(is_ok=True, geo=BERLIN))
    watcher = SimpleNamespace(
        geo=BERLIN,
        pages_stopped=True,
        report=SimpleNamespace(text='The provider gave another IP.', state=ExitState.CHANGED),
    )
    manager.sticky.watcher_by_id['shop'] = watcher
    new_tab = FakePage('about:blank')
    session.context.new_page = AsyncMock(return_value=new_tab)
    page.show_stop(session)
    await wait_until(lambda: new_tab.shown, 'the page is not shown')
    assert new_tab.shown[0]['notes'][0] == {'text': f'The provider gave another IP. {START_STOPPED_TEXT}', 'tone': 'bad'}
    assert session.context.pages[0].shown == []
    session.closed.set()


async def test_closed_window_gets_no_stop_tab(
    manager: ProfileManager, page: StartPage, monkeypatch: pytest.MonkeyPatch,
):
    """Окно закрыли, пока IP менялся: вкладку открыть негде, это строка лога, а не упавшая задача."""
    monkeypatch.setattr(start_page.logger, 'warning', Mock())
    session = make_session(manager, check=ProxyCheck(is_ok=True, geo=BERLIN))
    session.context.new_page = AsyncMock(side_effect=PlaywrightError('Target page, context or browser has been closed'))
    page.show_stop(session)
    await wait_until(lambda: start_page.logger.warning.called, 'no line in the log')
    start_page.logger.warning.assert_called_once()


async def test_page_has_no_secrets(manager: ProfileManager, page: StartPage):
    """На странице нет логина и пароля прокси и ни одной куки, есть только их число."""
    session = make_session(manager, check=ProxyCheck(is_ok=True, geo=BERLIN))
    [tab] = await open_window(page=page, session=session)
    [facts] = tab.shown
    for secret in ('secret', 'shop-login', 'cookie-value', 'pay.shop.example'):
        assert secret not in str(facts)
    assert facts['columns'][2]['value'] == '1 cookie'
    assert [stop['value'] for stop in facts['route']][1:] == ['203.0.113.7:1080', 'Berlin']


def test_page_inserts_names_as_text():
    """Имя профиля, теги и сеть приходят строками: разметкой на странице становится только её собственный шаблон."""
    folder = Path(start_page.__file__).parent
    script = folder.joinpath('start_page.js').read_text(encoding='utf-8')
    assert re.findall(r'innerHTML.*', script) == ['innerHTML = markup;']
    for unsafe in ('outerHTML', 'insertAdjacentHTML', 'document.write', 'fetch(', '//'):
        assert unsafe not in script
    assert 'url(' not in folder.joinpath('start_page.html').read_text(encoding='utf-8')


def test_dead_proxy_is_told_first(manager: ProfileManager):
    """Прокси не ответил: это первое предложение, и страница не обещает, что всё как в прошлый раз."""
    alive = ProxyCheck(is_ok=True, geo=BERLIN)
    make_session(manager, check=alive)
    session = make_session(manager, check=ProxyCheck(is_ok=False, geo=BERLIN, error='timeout'))
    facts = StartPage(manager).generate_facts(session=session, cookies=[])
    assert 'proxy' in list_notes(facts)[0].lower()
    assert facts['notes'][0]['tone'] == 'bad'
    assert 'Sites see the same as at the last start.' not in list_notes(facts)
    assert facts['route'][-1]['title'] == 'Sites saw last'


@pytest.mark.parametrize(
    ('changes', 'expected'),
    [
        ({}, 'Sites see the same as at the last start.'),
        ({'browser': BrowserKind.CHROMIUM}, 'Another browser than at the last start'),
    ],
)
def test_change_since_last_start(manager: ProfileManager, changes: dict, expected: str):
    """Страница говорит, что изменилось с прошлого запуска, или что всё прежнее."""
    check = ProxyCheck(is_ok=True, geo=BERLIN)
    make_session(manager, check=check)
    session = make_session(manager, check=check, **changes)
    notes = list_notes(StartPage(manager).generate_facts(session=session, cookies=[]))
    assert any(expected in note for note in notes)


def test_first_start_is_told(manager: ProfileManager):
    """У нового профиля сравнивать не с чем."""
    facts = StartPage(manager).generate_facts(session=make_session(manager), cookies=[])
    assert 'First start of this profile.' in list_notes(facts)
    assert facts['route'][-1]['value'] == 'Your own IP'


def test_abs_shows_its_device(manager: ProfileManager, host_mac: Callable):
    """На abs страница показывает устройство облика и его номер, на Chrome — этот компьютер."""
    host_mac('Apple M4 Pro')
    fields = {'browser': BrowserKind.ABS, 'fingerprint_platform': FingerprintPlatform.WINDOWS, 'seed': 48213377}
    page = StartPage(manager)
    abs_column = page.generate_facts(session=make_session(manager, **fields), cookies=[])['columns'][0]
    chrome_column = page.generate_facts(session=make_session(manager), cookies=[])['columns'][0]
    assert abs_column['value'].startswith('Windows')
    assert abs_column['lines'][-1] == 'Fingerprint number 48213377'
    assert not any('Fingerprint number' in line for line in chrome_column['lines'])
