import asyncio
from datetime import datetime
from pathlib import Path
from time import monotonic

from loguru import logger
from patchright.async_api import (
    BrowserContext,
    Error as PlaywrightError,
    Page,
    Playwright,
    async_playwright,
)

from antidetect.browser import BrowserUnavailableError, ChromeSetup
from antidetect.constants import (
    CHROMIUM_MISSING_HINT,
    DEVTOOLS_PORT_FILE,
    IGNORED_TAB_PREFIXES,
)
from antidetect.display import VirtualDisplay, VirtualDisplayError
from antidetect.driver import DriverPatcher
from antidetect.focus import FocusGuard
from antidetect.geo import GeoLocator, GeoLookupError
from antidetect.page_world import PageWorldGuard
from antidetect.relay import RelayError, SocksRelay
from antidetect.structures import (
    BrowserKind,
    GeoInfo,
    HeadlessMode,
    LaunchOptions,
    LaunchPlan,
    Profile,
    Proxy,
    ProxyCheck,
    Settings,
    WebRtcPolicy,
    utc_now,
)

LAUNCH_ERRORS: tuple[type[Exception], ...] = (
    BrowserUnavailableError,
    GeoLookupError,
    RelayError,
    VirtualDisplayError,
    PlaywrightError,
    OSError,
)


class BrowserSession:
    """
    Running browser of one profile with the relay of its proxy.
    """

    def __init__(
        self,
        plan: LaunchPlan,
        playwright: Playwright,
        context: BrowserContext,
        relay: SocksRelay | None,
        display: VirtualDisplay | None,
        proxy_check: ProxyCheck | None,
    ):
        self.plan: LaunchPlan = plan
        self.playwright: Playwright = playwright
        self.context: BrowserContext = context
        self.relay: SocksRelay | None = relay
        self.display: VirtualDisplay | None = display
        self.proxy_check: ProxyCheck | None = proxy_check
        self.cdp_url: str | None = None
        self.started_at: datetime = utc_now()
        self.closed: asyncio.Event = asyncio.Event()
        context.on('close', lambda _: self.closed.set())

    @property
    def profile(self) -> Profile:
        """
        Return the profile as it was at the start.
        """
        return self.plan.profile

    @property
    def is_windowless(self) -> bool:
        """
        Check whether a browser with windows has none of them open.
        """
        return not self.plan.headless and not self.context.pages

    def list_tabs(self) -> list[str]:
        """
        Return the addresses of open tabs without internal pages.
        """
        return Launcher.filter_tabs([page.url for page in self.context.pages])


class Launcher:
    """
    Async start of Chrome for a profile: location of the proxy, relay, native settings.
    """

    def __init__(self, settings: Settings):
        self.setup: ChromeSetup = ChromeSetup(settings)
        self.locator: GeoLocator = GeoLocator()
        self.cdp_wait_s: float = 10.0
        self.page_timeout_ms: float = 30000.0

    @staticmethod
    def filter_tabs(urls: list[str]) -> list[str]:
        """
        Return tab addresses without blank and internal pages.
        """
        return [
            url
            for url in urls
            if url and not url.startswith(IGNORED_TAB_PREFIXES)
        ]

    def need_relay(self, proxy: Proxy | None, browser: BrowserKind) -> bool:
        """
        Check if the browser needs the local relay: only abs logs in to a SOCKS5 proxy by itself.
        """
        if not proxy or not proxy.has_auth:
            return False

        return not self.setup.is_proxy_native(browser, proxy)

    async def check_proxied_udp(self, profile: Profile, proxy: Proxy | None) -> bool:
        """
        Check if abs sends WebRTC through the proxy: its SOCKS5 proxy opens a UDP relay.
        Otherwise WebRTC behind a proxy gathers no candidates and abs shows the exit IP.
        """
        if profile.webrtc is not WebRtcPolicy.PROXY_ONLY:
            return False

        if not self.setup.is_proxy_native(profile.browser, proxy):
            return False

        return await SocksRelay(proxy).check_udp()

    async def check_location(
        self,
        proxy: Proxy | None,
        last_geo: GeoInfo | None,
    ) -> ProxyCheck | None:
        """
        Check the proxy and fall back to its last known location when the check fails.
        """
        if not proxy:
            return None

        check: ProxyCheck = await self.locator.check_proxy(proxy)
        if check.is_ok:
            return check

        if not last_geo:
            raise GeoLookupError(
                f'Proxy {proxy.masked} does not work: {check.error}',
            )

        logger.warning(
            'Proxy check failed, using the last known location',
            proxy=proxy.masked,
            error=check.error,
        )

        return check.model_copy(update={'geo': last_geo})

    async def read_cdp_url(self, user_data_dir: Path) -> str | None:
        """
        Read ws://127.0.0.1:<port>/devtools/browser/<id> from DevToolsActivePort.
        """
        port_path: Path = user_data_dir / DEVTOOLS_PORT_FILE
        started_at: float = monotonic()
        while monotonic() - started_at < self.cdp_wait_s:
            lines: list[str] = []
            if port_path.exists():
                lines = port_path.read_text(encoding='utf-8').split()
            if len(lines) >= 2:
                return f'ws://127.0.0.1:{lines[0]}{lines[1]}'

            await asyncio.sleep(0.2)

        return None

    async def open_pages(self, context: BrowserContext, urls: list[str]):
        """
        Open the addresses in the blank start tab and new tabs.
        """
        blank_pages: list[Page] = [
            page
            for page in context.pages
            if page.url in ('about:blank', '')
        ]
        for index, url in enumerate(urls):
            if index < len(blank_pages):
                page: Page = blank_pages[index]
            else:
                page = await context.new_page()
            try:
                await page.goto(url, wait_until='commit', timeout=self.page_timeout_ms)

            except PlaywrightError as error:
                logger.warning('Failed to open a tab', url=url, error=str(error))
                continue

    async def _launch_context(
        self,
        options: LaunchOptions,
    ) -> tuple[Playwright, BrowserContext]:
        """
        Start patchright and Chrome, stopping patchright when Chrome fails.
        """
        await asyncio.to_thread(DriverPatcher().install)
        playwright: Playwright = await async_playwright().start()
        try:
            context: BrowserContext = (
                await playwright.chromium.launch_persistent_context(**options)
            )

        except PlaywrightError as error:
            await playwright.stop()
            if self.setup.is_browser_missing(error):
                raise BrowserUnavailableError(CHROMIUM_MISSING_HINT) from error

            raise

        if options.get('focus_control'):
            FocusGuard.attach(context)

        return playwright, context

    @staticmethod
    async def close(session: BrowserSession):
        """
        Close the browser, patchright and the relay of a session.
        """
        try:
            await session.context.close()

        except PlaywrightError as error:
            logger.warning(
                'Browser closed with an error',
                profile=session.profile.name,
                error=str(error),
            )

        await session.playwright.stop()
        if session.relay:
            await session.relay.stop()
        if session.display:
            session.display.stop()

    async def launch(
        self,
        profile: Profile,
        user_data_dir: Path,
        proxy: Proxy | None,
        last_geo: GeoInfo | None,
        headless: HeadlessMode,
        cdp: bool,
        extension_paths: list[str],
        real_focus: bool | None = None,
    ) -> BrowserSession:
        """
        Start Chrome for a profile and return its session.
        """
        missing: str | None = self.setup.check_browser(profile.browser)
        if missing:
            raise BrowserUnavailableError(missing)

        proxy_check: ProxyCheck | None = await self.check_location(
            proxy=proxy,
            last_geo=last_geo,
        )
        proxied_udp: bool = await self.check_proxied_udp(profile=profile, proxy=proxy)
        relay: SocksRelay | None = None
        if self.need_relay(proxy, profile.browser):
            relay = SocksRelay(proxy)
        browser_proxy: str | None = proxy.server if proxy else None
        if relay:
            browser_proxy = await relay.start()
        display: VirtualDisplay | None = None
        try:
            if headless == 'virtual':
                display = VirtualDisplay()
                await display.start()
            plan: LaunchPlan = self.setup.generate_plan(
                profile=profile,
                user_data_dir=user_data_dir,
                proxy=proxy,
                browser_proxy=browser_proxy,
                geo=proxy_check.geo if proxy_check else None,
                headless=headless is True,
                cdp=cdp,
                extension_paths=extension_paths,
                proxied_udp=proxied_udp,
                real_focus=real_focus,
            )
            self.setup.write_preferences(plan)
            self.setup.write_fingerprint(plan)
            # Chrome rewrites the file only when its DevTools server is up: the old port is stale.
            (user_data_dir / DEVTOOLS_PORT_FILE).unlink(missing_ok=True)
            options: LaunchOptions = self.setup.generate_options(plan)
            if display:
                options['env']['DISPLAY'] = display.name
            playwright, context = await self._launch_context(options)
            if self.setup.is_identity_enabled(plan.profile):
                PageWorldGuard.attach(context)

        except BaseException:
            if relay:
                await relay.stop()
            if display:
                display.stop()
            raise

        session: BrowserSession = BrowserSession(
            plan=plan,
            playwright=playwright,
            context=context,
            relay=relay,
            display=display,
            proxy_check=proxy_check,
        )
        if not plan.cdp:
            return session

        try:
            session.cdp_url = await self.read_cdp_url(user_data_dir)

        except BaseException:
            await self.close(session)
            raise

        return session
