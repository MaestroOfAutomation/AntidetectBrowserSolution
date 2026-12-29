import asyncio
import re
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from patchright.async_api import Error as PlaywrightError

from antidetect.browser import ChromeSetup
from antidetect.cookie_jar import CookieJar
from antidetect.gui import start_page
from antidetect.gui.start_facts import StartFactsGenerator
from antidetect.gui.start_page import StartPage
from antidetect.gui.structures import StartFacts, StartLine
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
    WebRtcPolicy,
    utc_now,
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
HOME = BERLIN.model_copy(update={'asn': 64500, 'network': 'Example Fiber'})
ALIVE = ProxyCheck(is_ok=True, geo=HOME, latency_ms=241)
DEAD = ProxyCheck(is_ok=False, geo=HOME, error='timeout')
KNOWN_TEXT = 'Last time {place}, 198.51.100.24. Sites may ask you to confirm the login.'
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
        if event == 'domcontentloaded':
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
    clock_shift: timedelta = timedelta(),
    **fields: object,
) -> BrowserSession:
    """Запущенный профиль Shop без браузера, с check за прокси. Часы компьютера сдвинуты на clock_shift."""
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
        playwright=MagicMock(),
        context=FakeContext(list(urls)),
        relay=None,
        display=None,
        proxy_check=check,
    )
    # Часы Windows стоят по 15 мс: два запуска подряд иначе начались бы одновременно.
    session.started_at += clock_shift + timedelta(seconds=len(manager.history.list_events('shop')))
    manager.history.add_start(
        plan=plan,
        proxy_check=check,
        browser_version=session.browser_version,
        started_at=session.started_at,
    )

    return session


def make_facts(manager: ProfileManager, session: BrowserSession) -> StartFacts:
    """Данные страницы запущенного профиля без кук."""
    return StartFactsGenerator(manager=manager, session=session).generate([])


def list_titles(facts: StartFacts) -> list[str]:
    """Что страница говорит первым делом, сверху вниз."""
    return [alert['title'] for alert in facts['alerts']]


def find_line(facts: StartFacts, title: str) -> StartLine:
    """Строка страницы по её названию."""
    lines = [
        *(line for group in facts['groups'] for line in group['lines']),
        *facts['more_lines'],
        *facts['own_lines'],
    ]

    return next((line for line in lines if line['title'] == title), {})


def move(**fields: object) -> ProxyCheck:
    """Проверка прокси, у которого выход отличается от прежнего этими полями."""
    return ALIVE.model_copy(update={'geo': HOME.model_copy(update=fields)})


def watch(
    manager: ProfileManager,
    geo: GeoInfo = HOME,
    checked_at: datetime = HOME.checked_at,
    state: ExitState = ExitState.SAME,
    pages_stopped: bool = False,
    warnings: tuple[str, ...] = (),
):
    """Подменяет слежение приложения за IP открытого браузера."""
    report = SimpleNamespace(state=state, checked_at=checked_at, warnings=list(warnings))
    manager.sticky.watcher_by_id['shop'] = SimpleNamespace(geo=geo, pages_stopped=pages_stopped, report=report)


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
    generate = Mock(side_effect=KeyError('Graphics'))
    monkeypatch.setattr(StartFactsGenerator, 'generate', generate)
    [tab] = await open_window(page=page, session=make_session(manager))
    assert tab.shown == []
    generate.assert_called_once()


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
    session = make_session(manager, urls=('https://shop.example/',), check=ALIVE)
    watch(manager, geo=move(ip='198.51.100.99').geo, state=ExitState.CHANGED, pages_stopped=True)
    new_tab = FakePage('about:blank')
    session.context.new_page = AsyncMock(return_value=new_tab)
    page.show_stop(session)
    await wait_until(lambda: new_tab.shown, 'the page is not shown')
    assert list_titles(new_tab.shown[0])[0] == 'New IP, the pages are stopped'
    assert session.context.pages[0].shown == []
    session.closed.set()


async def test_closed_window_gets_no_stop_tab(
    manager: ProfileManager, page: StartPage, monkeypatch: pytest.MonkeyPatch,
):
    """Окно закрыли, пока IP менялся: вкладку открыть негде, это строка лога, а не упавшая задача."""
    monkeypatch.setattr(start_page.logger, 'warning', Mock())
    session = make_session(manager, check=ALIVE)
    session.context.new_page = AsyncMock(side_effect=PlaywrightError('Target page, context or browser has been closed'))
    page.show_stop(session)
    await wait_until(lambda: start_page.logger.warning.called, 'no line in the log')
    start_page.logger.warning.assert_called_once()


async def test_page_has_no_secrets(manager: ProfileManager, page: StartPage):
    """На странице нет логина и пароля прокси и ни одной куки, есть только их число."""
    session = make_session(manager, check=ALIVE.model_copy(update={'geo': BERLIN}))
    [tab] = await open_window(page=page, session=session)
    [facts] = tab.shown
    for secret in ('secret', 'shop-login', 'cookie-value', 'pay.shop.example'):
        assert secret not in str(facts)
    assert find_line(facts, 'Saved')['value'] == '1 cookie from 1 site'
    assert find_line(facts, 'Proxy')['value'] == '203.0.113.7:1080'
    assert facts['groups'][0]['city'] == 'Berlin'


def test_page_inserts_names_as_text():
    """Имя профиля, теги и сеть приходят строками: разметкой на странице становится только её собственный шаблон."""
    folder = Path(start_page.__file__).parent
    script = folder.joinpath('start_page.js').read_text(encoding='utf-8')
    assert re.findall(r'innerHTML.*', script) == ['innerHTML = markup;']
    for unsafe in ('outerHTML', 'insertAdjacentHTML', 'document.write', 'fetch(', '//'):
        assert unsafe not in script


def test_page_loads_nothing():
    """Страница ничего не берёт из сети: адреса есть только в ссылках, а сайт за ними не узнаёт, откуда пришли."""
    markup = Path(start_page.__file__).with_name('start_page.html').read_text(encoding='utf-8')
    for loader in ('url(', 'src=', '@import', '<script', '<link'):
        assert loader not in markup
    links = re.findall(r'<a [^>]+>', markup)
    assert len(links) == markup.count('//')
    assert all('target="_blank" rel="noopener noreferrer"' in link for link in links)


def test_dead_proxy_is_told_first(manager: ProfileManager):
    """Прокси не ответил: это первое предложение, страница не обещает, что всё готово, а место на ней прошлое."""
    make_session(manager, check=ALIVE)
    facts = make_facts(manager=manager, session=make_session(manager, check=DEAD))
    assert facts['alerts'][0]['tone'] == 'bad'
    assert list_titles(facts) == ['The proxy does not work', 'Your real device']
    assert (facts['seen_title'], facts['has_links']) == ('What sites saw last', False)
    assert facts['groups'][0]['title'].startswith('Last known place, ')
    assert find_line(facts, 'Proxy')['state'].endswith(': timeout')


def test_checked_proxy_is_dead_no_more(manager: ProfileManager):
    """При запуске прокси молчал, а потом человек проверил его в приложении: страница показывает новую проверку."""
    [entry] = manager.store.add_proxies(proxies=[ProxyParser().parse(PROXY_URL)], tags=[])
    session = make_session(manager, check=DEAD, proxy_id=entry.proxy_id)
    assert list_titles(make_facts(manager=manager, session=session))[0] == 'The proxy does not work'
    manager.store.save_proxy_check(proxy_id=entry.proxy_id, check=ALIVE)
    facts = make_facts(manager=manager, session=session)
    assert list_titles(facts)[0] == 'Ready to use'
    assert find_line(facts, 'Proxy')['state'] == 'Works, answers in 241 ms'


@pytest.mark.parametrize(
    ('changes', 'sticky_session'),
    [
        ({'url': PROXY_URL.replace('1080', '1081')}, False),
        ({'sticky_template': '{user}-session-{session}'}, True),
    ],
)
def test_check_of_other_login_says_nothing(manager: ProfileManager, changes: dict, sticky_session: bool):
    """После мёртвого запуска проверили другой порт или вход без сессии профиля: открытый браузер ходит не через них."""
    [entry] = manager.store.add_proxies(proxies=[ProxyParser().parse(PROXY_URL)], tags=[])
    session = make_session(manager, check=DEAD, proxy_id=entry.proxy_id, sticky_session=sticky_session)
    manager.store.update_proxy(proxy_id=entry.proxy_id, changes=changes)
    if sticky_session:
        login = manager.sticky.determine_login(session.profile)
        session.plan = session.plan._replace(proxy=login.proxy)
    manager.store.save_proxy_check(proxy_id=entry.proxy_id, check=ALIVE)
    assert list_titles(make_facts(manager=manager, session=session))[0] == 'The proxy does not work'


def test_kept_ip_answers_again(manager: ProfileManager):
    """IP, который профиль держит, приложение проверяет само: он ответил после мёртвого запуска, и страница это видит."""
    session = make_session(manager, check=DEAD)
    watch(manager)
    assert list_titles(make_facts(manager=manager, session=session))[0] == 'The proxy does not work'
    watch(manager, checked_at=utc_now())
    assert list_titles(make_facts(manager=manager, session=session))[0] == 'Ready to use'


@pytest.mark.parametrize(
    ('check', 'title', 'text'),
    [
        (ALIVE, 'Ready to use', 'The proxy works. Sites see the same IP, place and device as last time.'),
        (move(city='Potsdam'), 'Ready to use', 'The proxy works. Sites see the same IP, place and device as last time.'),
        (move(ip='2001:db8::24'), 'Ready to use', 'The proxy works.'),
        (move(ip='198.51.100.99'), 'New IP', KNOWN_TEXT),
        (move(ip='198.51.100.99', city=None), 'New IP', KNOWN_TEXT),
        (move(ip='198.51.100.99', city='Munich'), 'New IP and city', KNOWN_TEXT),
        (move(ip='198.51.100.99', country_code='PL'), 'Another country', KNOWN_TEXT),
        (move(ip='2001:db8::24', country_code='PL'), 'Another country', KNOWN_TEXT),
        (None, 'No proxy this time', 'Sites see your real IP. Last time {place}, 198.51.100.24.'),
    ],
)
def test_exit_since_last_start(manager: ProfileManager, check: ProxyCheck | None, title: str, text: str):
    """Страница сравнивает IP и место с прошлыми. Один дом отвечает то по IPv4, то по IPv6: это не новый IP."""
    make_session(manager, check=ALIVE)
    # Мёртвый запуск не открыл ни одной страницы, сайты помнят тот, что был до него.
    make_session(manager, check=DEAD)
    facts = make_facts(manager=manager, session=make_session(manager, check=check))
    assert (facts['alerts'][0]['title'], facts['alerts'][0]['text']) == (title, text)
    assert (facts['known_city'], facts['known_country_code']) == ('Berlin', 'DE')


@pytest.mark.parametrize(
    ('check', 'place_mark', 'ip_mark'),
    [
        (ALIVE, '', ''),
        (move(ip='198.51.100.99'), '', 'New'),
        (move(ip='198.51.100.99', city='Munich'), 'New', 'New'),
        (move(ip='198.51.100.99', city='Munich').model_copy(update={'is_ok': False}), '', ''),
    ],
)
def test_new_exit_is_marked(manager: ProfileManager, check: ProxyCheck, place_mark: str, ip_mark: str):
    """Рядом с новым местом и новым IP стоит пометка, а через мёртвый прокси сайты ничего нового не видят."""
    make_session(manager, check=ALIVE)
    facts = make_facts(manager=manager, session=make_session(manager, check=check))
    assert (facts['groups'][0]['mark'], find_line(facts, 'IP address')['mark']) == (place_mark, ip_mark)


def test_exit_changes_in_open_browser(manager: ProfileManager):
    """IP сменился, пока браузер открыт: страница показывает новый, помнит тот, что был при запуске, и говорит, что не сходится."""
    session = make_session(manager, check=ALIVE)
    warning = 'WebRTC still shows the old IP 198.51.100.24.'
    watch(manager, geo=move(ip='2001:db8::99').geo, state=ExitState.CHANGED, warnings=(warning,))
    facts = make_facts(manager=manager, session=session)
    assert list_titles(facts)[0] == 'The IP changed while the browser is open'
    assert facts['alerts'][0]['text'].startswith('At the start {place}, 198.51.100.24.')
    assert facts['alerts'][0]['text'].endswith(f'{warning} Start the profile again to fix this.')
    assert find_line(facts, 'IP address')['value'] == '2001:db8::99'


@pytest.mark.parametrize(('proxied_udp', 'value'), [(True, 'Shows the same IP'), (False, 'Shows no IP')])
def test_webrtc_follows_new_exit(manager: ProfileManager, host_mac: Callable, proxied_udp: bool, value: str):
    """IP сменился, пока браузер открыт: через прокси с UDP сервер STUN видит уже новый, а без UDP не видит никого."""
    host_mac(abs_version='159.0.8154.113-6')
    session = make_session(manager, check=ALIVE, browser=BrowserKind.ABS)
    session.plan = session.plan._replace(proxied_udp=proxied_udp)
    watch(manager, geo=move(ip='198.51.100.99').geo, state=ExitState.CHANGED)
    assert find_line(make_facts(manager=manager, session=session), 'WebRTC')['value'] == value


def test_silent_exit_is_told(manager: ProfileManager):
    """Прокси замолчал, пока браузер открыт: страница говорит об этом сверху и в строке прокси."""
    session = make_session(manager, check=ALIVE)
    watch(manager, state=ExitState.SILENT)
    facts = make_facts(manager=manager, session=session)
    assert list_titles(facts)[0] == 'The proxy stopped answering'
    assert find_line(facts, 'Proxy')['state'] == 'Does not answer'


@pytest.mark.parametrize(
    ('fields', 'title'),
    [
        ({'browser': BrowserKind.CHROMIUM}, 'Another browser'),
        ({'timezone': 'Asia/Tokyo'}, 'The time zone does not fit the IP'),
        ({'geolocation': False}, 'Your real position'),
        ({'webrtc': WebRtcPolicy.REAL}, 'Sites can see your real IP'),
    ],
)
def test_ready_is_said_without_trouble_only(manager: ProfileManager, fields: dict, title: str):
    """Есть о чём предупредить: страница начинает с этого и не говорит, что всё готово."""
    make_session(manager, check=ALIVE)
    facts = make_facts(manager=manager, session=make_session(manager, check=ALIVE, **fields))
    assert list_titles(facts) == [title, 'Your real device']


@pytest.mark.parametrize('clock_shift', [timedelta(hours=-1), timedelta(hours=1)])
def test_clock_is_set(manager: ProfileManager, clock_shift: timedelta):
    """Часы компьютера перевели между запусками: прошлый запуск остаётся прошлым."""
    make_session(manager, check=ALIVE)
    session = make_session(manager, check=move(ip='198.51.100.99'), clock_shift=clock_shift)
    assert list_titles(make_facts(manager=manager, session=session))[0] == 'New IP'


def test_throwaway_warns_first(manager: ProfileManager):
    """Одноразовый профиль говорит, что исчезнет и как его оставить, а оставленный уже нет."""
    session = make_session(manager, check=ALIVE, throwaway=True)
    facts = make_facts(manager=manager, session=session)
    assert facts['alerts'][0]['title'] == 'This profile vanishes when you close it'
    assert 'press Keep' in facts['alerts'][0]['text']
    manager.store.update_profile(profile_id='shop', changes={'throwaway': False})
    facts = make_facts(manager=manager, session=session)
    assert 'This profile vanishes when you close it' not in list_titles(facts)


def test_first_start_is_told(manager: ProfileManager):
    """У нового профиля сравнивать не с чем."""
    facts = make_facts(manager=manager, session=make_session(manager, check=ALIVE))
    assert facts['alerts'][0]['text'] == 'The proxy works. This is the first start of this profile.'
    assert find_line(facts, 'Last start')['value'] == 'This is the first one'
    assert find_line(facts, 'Saved')['value'] == 'Nothing yet'


def test_own_ip_is_not_shown(manager: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """Без прокси приложение не узнаёт IP компьютера: страница говорит, что он настоящий, и цифр на ней нет."""
    monkeypatch.setattr(time, 'tzname', ('CET', 'CEST'))
    facts = make_facts(manager=manager, session=make_session(manager))
    assert list_titles(facts) == ['Ready to use, without a proxy', 'Your real device']
    assert find_line(facts, 'IP address')['value'] == 'Your real IP'
    assert find_line(facts, 'Proxy')['value'] == 'None'


@pytest.mark.parametrize(
    ('zone_name', 'fields', 'title'),
    [
        ('UTC', {}, 'The clock of a server'),
        ('Coordinated Universal Time', {}, 'The clock of a server'),
        ('UTC', {'timezone': 'Europe/Paris'}, 'Ready to use, without a proxy'),
        ('GMT', {}, 'Ready to use, without a proxy'),
    ],
)
def test_clock_of_server_is_told(
    manager: ProfileManager, monkeypatch: pytest.MonkeyPatch, zone_name: str, fields: dict, title: str,
):
    """Контейнер и арендованный сервер живут по UTC, домашний компьютер нет: без прокси и своего пояса страница это скажет."""
    monkeypatch.setattr(time, 'tzname', (zone_name, zone_name))
    facts = make_facts(manager=manager, session=make_session(manager, **fields))
    assert list_titles(facts)[0] == title


def test_deleted_proxy_leaves_page(manager: ProfileManager):
    """Прокси удалили в приложении, пока браузер открыт: страница остаётся и называет его адрес вместо имени."""
    [entry] = manager.store.add_proxies(proxies=[ProxyParser().parse(PROXY_URL)], tags=[])
    manager.store.update_proxy(proxy_id=entry.proxy_id, changes={'label': 'Berlin home'})
    session = make_session(manager, check=ALIVE, proxy_id=entry.proxy_id)
    line = find_line(make_facts(manager=manager, session=session), 'Proxy')
    assert (line['value'], line['hint']) == ('Berlin home', '203.0.113.7:1080, SOCKS5')
    manager.store.delete_proxies([entry.proxy_id])
    line = find_line(make_facts(manager=manager, session=session), 'Proxy')
    assert (line['value'], line['hint']) == ('203.0.113.7:1080', 'SOCKS5')


@pytest.mark.parametrize(('is_kept', 'expected'), [(True, 'On'), (False, 'Off')])
def test_keep_one_ip_is_told(manager: ProfileManager, is_kept: bool, expected: str):
    """Держит ли профиль один IP, страница говорит только там, где это можно выбрать."""
    [entry] = manager.store.add_proxies(proxies=[ProxyParser().parse(PROXY_URL)], tags=[])
    session = make_session(manager, check=ALIVE, proxy_id=entry.proxy_id, sticky_session=is_kept)
    assert not find_line(make_facts(manager=manager, session=session), 'Keep one IP')
    template = {'sticky_template': '{user}-session-{session}'}
    manager.store.update_proxy(proxy_id=entry.proxy_id, changes=template)
    assert find_line(make_facts(manager=manager, session=session), 'Keep one IP')['value'] == expected


@pytest.mark.parametrize(
    ('title', 'expected'),
    [
        ('Windows · Laptop · Core i7-13650HX', 'Windows laptop'),
        ('Linux · Desktop · Mesa Intel UHD Graphics 770 (ADL-S GT1) · Core i7-12700', 'Linux desktop'),
        ('MacBook Pro 16″ · M3 Pro', 'MacBook Pro 16″, M3 Pro'),
        ('macOS · Mac mini · M4 · 16 GB · 2560 × 1440 display', 'Mac mini, M4'),
        ('This computer', 'This computer'),
    ],
)
def test_device_has_short_name(manager: ProfileManager, monkeypatch: pytest.MonkeyPatch, title: str, expected: str):
    """Крупно на странице стоит короткое имя устройства, остальное — в строках под ним."""
    monkeypatch.setattr(ChromeSetup, 'generate_device_title', lambda *_: title)
    facts = make_facts(manager=manager, session=make_session(manager))
    assert facts['groups'][1]['value'] == expected


def test_abs_shows_its_device(manager: ProfileManager, host_mac: Callable):
    """На abs страница показывает устройство облика, на Chrome — этот компьютер."""
    host_mac('Apple M4 Pro')
    fields = {'browser': BrowserKind.ABS, 'fingerprint_platform': FingerprintPlatform.WINDOWS, 'seed': 48213377}
    abs_facts = make_facts(manager=manager, session=make_session(manager, **fields))
    chrome_facts = make_facts(manager=manager, session=make_session(manager))
    assert abs_facts['groups'][1]['value'].startswith('Windows ')
    assert 'Apple' not in find_line(abs_facts, 'Graphics')['value']
    assert chrome_facts['groups'][1]['value'] == 'This Mac'
    assert [find_line(chrome_facts, title)['value'] for title in ('Graphics', 'Processor', 'Memory')] == [
        'Apple M4 Pro',
        '14 cores',
        '32 GB',
    ]
