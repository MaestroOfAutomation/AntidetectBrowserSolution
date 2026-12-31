"""Подставной прогрев: служба, менеджер и журнал настоящие, браузера, сайтов и сети нет."""
import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from antidetect.browser import ChromeSetup
from antidetect.cookie_jar import CookieJar
from antidetect.display import VirtualDisplay
from antidetect.downloads import SiteDownloads
from antidetect.launcher import BrowserSession, Launcher
from antidetect.manager import ProfileManager
from antidetect.structures import GeoInfo, Profile, ProxyCheck, SiteCookie, StickyExit
from antidetect.warm_up.search_gate import SearchGate
from antidetect.warm_up.service import WarmUpService
from antidetect.warm_up.structures import (
    Deed,
    DeedKind,
    Persona,
    WarmUpRequest,
    WarmUpRun,
    WarmUpStatus,
)
from tests.conftest import add_browser_data, wait_until
from tests.test_manager import FakeContext, FakePlaywright

BERLIN = GeoInfo(ip='203.0.113.7', country_code='DE', city='Berlin', timezone='Europe/Berlin', latitude=52.5, longitude=13.4)
PARIS = GeoInfo(ip='198.51.100.7', country_code='FR', city='Paris', timezone='Europe/Paris', latitude=48.9, longitude=2.4)
DEEDS = [
    Deed(kind=DeedKind.SEARCH, text='how to cook salmon', host='google.com'),
    Deed(kind=DeedKind.SITE, text='chefkoch.de', host='chefkoch.de'),
    Deed(kind=DeedKind.SITE, text='shop.example', host='shop.example', problem='asks for a captcha'),
    Deed(kind=DeedKind.VIDEO, text='How to tie a tie', host='youtube.com'),
]


class WarmPage:
    """Вкладка, которую закрывает и прогрев, и человек."""

    def __init__(self, context: 'WarmContext', url: str = 'about:blank'):
        self.context = context
        self.url = url
        context.pages.append(self)

    def on(self, event: str, handler):
        """Кто следит за страницами вкладки, прогреву не важно."""

    def is_closed(self) -> bool:
        """Закрытой вкладки в окне нет."""
        return self not in self.context.pages

    async def close(self):
        """Закрыть закрытую не ошибка, как у patchright."""
        if not self.is_closed():
            self.context.pages.remove(self)

    async def evaluate(self, _script: str) -> list[str]:
        """Языки, которые видит сайт."""
        return ['de-DE', 'de']


class WarmContext(FakeContext):
    """Окно с одной пустой вкладкой, как после запуска без страниц."""

    def __init__(self):
        super().__init__(pages=[])
        WarmPage(self)

    async def new_page(self) -> WarmPage:
        """Новая вкладка."""
        return WarmPage(self)


class FakeVisitor:
    """Человек прогрева: делает дела из теста и живёт, пока его не отпустят."""

    def __init__(self, stand: 'WarmUpStand', context: WarmContext, downloads: SiteDownloads, run: WarmUpRun, persona: Persona, gate: SearchGate, on_change: Callable):
        self.stand = stand
        self.context = context
        self.run = run
        self.persona = persona
        self.gate = gate
        self.on_change = on_change
        self.pages: list[WarmPage] = []

    async def work(self):
        """Берёт пустую вкладку, пишет дела и ждёт."""
        session = self.stand.session_by_profile[self.run.profile_id]
        assert session.pages_by_run_id[self.run.run_id] is self.pages
        page = self.context.pages[0]
        page.url = 'https://chefkoch.de/'
        self.pages.append(page)
        self.run.deeds += self.stand.deeds
        self.on_change()
        self.stand.on_work()
        await self.stand.ending.wait()
        if self.stand.error:
            raise self.stand.error


class WarmUpStand:
    """
    Служба прогрева, у которой запуск браузера и человек подставные. Они такие же и у службы скрипта или
    командной строки в той же папке данных.
    """

    def __init__(self, path: Path, monkeypatch: pytest.MonkeyPatch):
        self.launches: list[dict] = []
        self.session_by_profile: dict[str, BrowserSession] = {}
        self.inputs: list[dict] = []
        self.visitors: list[FakeVisitor] = []
        self.keys: list[dict] = []
        self.deeds: list[Deed] = list(DEEDS)
        self.cookies: list[SiteCookie] = []
        self.geo: GeoInfo | None = None
        self.launch_error: Exception | None = None
        self.error: Exception | None = None
        self.on_work: Callable[[], object] = lambda: None
        self.launching = asyncio.Event()
        self.launching.set()
        self.ending = asyncio.Event()
        monkeypatch.setattr(ChromeSetup, 'check_browser', lambda *_: None)
        monkeypatch.setattr(Launcher, 'launch', lambda _, **options: self.launch(**options))
        # На сервере без экрана окно открылось бы на виртуальном: headless='virtual'.
        monkeypatch.setattr(VirtualDisplay, 'determine_mode', lambda headless: headless)
        # Windows и Linux: первый запуск профиля ещё открывает страницу настроек Chrome.
        monkeypatch.setattr(Launcher, 'keep_session_cookies', AsyncMock())
        monkeypatch.setattr('antidetect.warm_up.service.attach_humanize', lambda **options: self.inputs.append(options))
        monkeypatch.setattr('antidetect.warm_up.service.PersonaMaker', lambda: SimpleNamespace(draw=self.draw))
        monkeypatch.setattr('antidetect.warm_up.service.Visitor', self.make_visitor)
        monkeypatch.setattr(CookieJar, 'list_open', lambda _, session: self.list_cookies(session))
        self.manager = ProfileManager(path)
        self.manager.tab_interval_s = 0.01
        self.service = WarmUpService(self.manager)
        self.service.close_wait_s = 0.05

    async def launch(self, profile: Profile, user_data_dir: Path, proxy: object, headless: bool, cdp: bool, muted: bool, **options) -> BrowserSession:
        """Запуск без Chrome: план настоящий."""
        self.launches.append({'name': profile.name, 'proxy': proxy, 'headless': headless, 'cdp': cdp, 'muted': muted, **options})
        await self.launching.wait()
        if self.launch_error:
            raise self.launch_error

        plan = ChromeSetup(self.manager.store.settings).generate_plan(
            profile=profile,
            user_data_dir=user_data_dir,
            proxy=proxy,
            browser_proxy=proxy.server if proxy else None,
            geo=self.geo,
            headless=headless,
            cdp=cdp,
            extension_paths=[],
            muted=muted,
        )
        check = ProxyCheck(is_ok=True, geo=self.geo) if proxy and self.geo else None
        session = BrowserSession(plan=plan, playwright=FakePlaywright(), context=WarmContext(), relay=None, display=None, proxy_check=check)
        self.session_by_profile[profile.profile_id] = session

        return session

    def draw(self, **options) -> Persona:
        """Привычки профиля."""
        self.keys.append(options)

        return Persona(language='de', country_code=options['country_code'], searches=[], videos=[], sites=[])

    def make_visitor(self, **options) -> FakeVisitor:
        """Человек одного прогрева."""
        visitor = FakeVisitor(self, **options)
        self.visitors.append(visitor)

        return visitor

    async def list_cookies(self, session: BrowserSession) -> list[SiteCookie]:
        """Cookies браузера: каждая вкладка прогрева приносит свои."""
        return self.cookies[:3 if session.pages_by_run_id else 1]

    def add_proxy(self, address: str) -> str:
        """Прокси из строки, возвращает его id."""
        return self.manager.store.add_proxies(proxies=[self.manager.store.parser.parse(address)], tags=[])[0].proxy_id

    def add_profile(self, name: str, geo: GeoInfo | None = None, **fields) -> Profile:
        """Профиль, а с `geo` такой, который сайты уже видели с этим выходом."""
        profile = Profile(name=name, **fields)
        if geo:
            profile.sticky_exit = StickyExit(login_id='login', geo=geo)
        profile = self.manager.store.save_profile(profile)
        if geo:
            add_browser_data(self.manager.store, profile)

        return profile

    def start(self, profile: Profile, **options) -> WarmUpRun:
        """Прогрев на минуту."""
        return self.service.start(profile_id=profile.profile_id, request=WarmUpRequest(**{'minutes': 1} | options))

    async def wait_for(self, run: WarmUpRun, status: WarmUpStatus):
        """Ждёт состояния прогрева."""
        await wait_until(lambda: run.status is status or run.ended_at, message=f'{run.profile_name} is not {status}')
        assert (run.status, run.reason) == (status, '')

    async def finish(self, run: WarmUpRun) -> WarmUpRun:
        """Отпускает людей всех прогревов и ждёт конца этого."""
        self.ending.set()

        return await self.service.wait(run.profile_id)


@asynccontextmanager
async def open_stand(path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[WarmUpStand]:
    """Служба прогрева с подставными браузерами, в конце всё закрыто."""
    stand = WarmUpStand(path, monkeypatch)
    yield stand
    stand.launching.set()
    await stand.service.stop_all()
    await stand.manager.stop_all()
