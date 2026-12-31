import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from datetime import datetime
from ipaddress import IPv4Address, IPv6Address, ip_address
from pathlib import Path
from time import monotonic
from typing import Any, NamedTuple

from loguru import logger
from patchright.async_api import (
    Browser,
    BrowserContext,
    CDPSession,
    Error as PlaywrightError,
    Frame,
    Page,
    Playwright,
    async_playwright,
)
from patchright.sync_api import Page as SyncPage
from pydantic import JsonValue

from antidetect.browser import (
    BrowserUnavailableError,
    ChromeProcess,
    ChromeSetup,
    FingerprintConfigError,
)
from antidetect.constants import (
    CHROMIUM_MISSING_HINT,
    DEVTOOLS_PORT_FILE,
    DRIVER_ENDED_HINT,
    DUAL_STACK_EXIT_URL,
    IGNORED_TAB_PREFIXES,
    LOCAL_HOSTS,
    NEW_TAB_URL,
    PROXY_PORTS_REFUSED_BY_CHROME,
    STARTUP_SETTING_SCRIPT,
    STARTUP_SETTING_URL,
    UNKNOWN_TIMEZONE_TEXT,
    URL_PREFIXES_WITHOUT_HOST,
)
from antidetect.dialog import DialogGuard
from antidetect.display import VirtualDisplay, VirtualDisplayError
from antidetect.downloads import SiteDownloads
from antidetect.driver import DriverPatcher
from antidetect.focus import FocusGuard
from antidetect.geo import GeoLocator, GeoLookupError
from antidetect.leftovers import finish
from antidetect.own_ip import LostProxyError, OwnIpForbiddenError
from antidetect.page_world import PageWorldGuard
from antidetect.relay import RelayError, SocksRelay
from antidetect.resolver import IPv4Resolver, ResolveError
from antidetect.store import ProxyNotFoundError, ProxyPortsTakenError
from antidetect.structures import (
    BrowserKind,
    ExitFailure,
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
from antidetect.tunnel import (
    Tunnel,
    TunnelError,
    TunnelMissingError,
    TunnelPool,
)

# Trap: uvloop answers a call to a driver that has ended with 'RuntimeError: unable to perform
# operation on <WriteUnixTransport closed=True reading=False 0x10d2f6260>'.
DEAD_BROWSER_ERRORS: tuple[type[Exception], ...] = (
    PlaywrightError,
    RuntimeError,
)
LAUNCH_ERRORS: tuple[type[Exception], ...] = (
    BrowserUnavailableError,
    FingerprintConfigError,
    GeoLookupError,
    LostProxyError,
    OwnIpForbiddenError,
    ProxyNotFoundError,
    ProxyPortsTakenError,
    RelayError,
    VirtualDisplayError,
    PlaywrightError,
    OSError,
)


class ExitMovedError(RuntimeError):
    """
    Exit of a proxy is in another country than the one that sites know a profile by.
    """

    def __init__(self, known_geo: GeoInfo, geo: GeoInfo):
        super().__init__(f'The exit moved from {known_geo.country_code} to {geo.country_code}')
        self.known_geo: GeoInfo = known_geo
        self.geo: GeoInfo = geo


class BrowserSession:
    """
    Running browser of one profile with the relay and the tunnel of its proxy.
    """

    def __init__(
        self,
        plan: LaunchPlan,
        playwright: Playwright,
        context: BrowserContext,
        relay: SocksRelay | None,
        display: VirtualDisplay | None,
        proxy_check: ProxyCheck | None,
        tunnel: Tunnel | None = None,
    ):
        self.plan: LaunchPlan = plan
        self.playwright: Playwright = playwright
        self.context: BrowserContext = context
        self.relay: SocksRelay | None = relay
        self.display: VirtualDisplay | None = display
        self.proxy_check: ProxyCheck | None = proxy_check
        self.tunnel: Tunnel | None = tunnel
        self.process: ChromeProcess = ChromeProcess(plan.user_data_dir)
        setup: ChromeSetup = ChromeSetup(plan.settings)
        self.warnings: list[str] = setup.list_warnings(plan)
        self.cdp_url: str | None = None
        self.started_at: datetime = utc_now()
        self.browser_version: str = plan.abs_build or context.browser.version
        self.closed: asyncio.Event = asyncio.Event()
        self.downloads: SiteDownloads = SiteDownloads(context)
        self.failed_url_by_page: dict[Page, str] = {}
        self.run_id: str | None = None
        self.pages_by_run_id: dict[str, list[Page]] = {}
        self.login_ids_by_run_id: dict[str, set[str]] = {}
        self.left_tabs: list[str] | None = None
        self.last_page: Page | None = None
        for page in context.pages:
            self._watch_page(page)
        context.on('page', self._watch_page)
        context.on('close', lambda _: self.closed.set())
        transport: Any = playwright._impl_obj._connection._transport
        transport.on_error_future.add_done_callback(self._on_driver_death)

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

    def _take_navigation(self, frame: Frame):
        """
        Remember the tab that has opened another page.
        """
        if not frame.parent_frame:
            self.last_page = frame.page

    def _watch_page(self, page: Page):
        """
        Remember a new tab and the pages that it opens, Chrome calls every tab 'visible'.
        """
        self.last_page = page
        page.on('framenavigated', self._take_navigation)

    def _on_driver_death(self, failure: asyncio.Future[None]):
        """
        Mark the browser as closed when its driver dies.
        """
        # Trap: Chrome quits together with the driver, and patchright emits no 'close' for it.
        logger.warning(
            'Driver of the browser died',
            profile=self.profile.name,
            error=str(failure.exception()),
        )
        self.closed.set()

    def list_tabs(self) -> list[str]:
        """
        Return the addresses of the tabs of a person, for one that did not load the given address.
        """
        run_pages: set[Page] = {
            page
            for pages in self.pages_by_run_id.values()
            for page in pages
        }

        return Launcher.list_tabs(
            pages=[page for page in self.context.pages if page not in run_pages],
            failed_url_by_page=self.failed_url_by_page,
        )


class ProxyRoute(NamedTuple):
    """
    Way of one launch to the internet: its proxy, the local relay and what sites get over UDP.
    """
    check: ProxyCheck | None = None
    relay: SocksRelay | None = None
    browser_proxy: str | None = None
    hides_udp: bool = False
    proxied_udp: bool = False
    proxied_quic: bool = False
    tunnel: Tunnel | None = None

    @property
    def local_proxy(self) -> Proxy | None:
        """
        Return the end of the tunnel on this computer, None without a tunnel.
        """
        return self.tunnel.local if self.tunnel else None


class Launcher:
    """
    Async start of Chrome for a profile: location of the proxy, relay, native settings.
    """

    def __init__(self, settings: Settings):
        self.setup: ChromeSetup = ChromeSetup(settings)
        self.locator: GeoLocator = GeoLocator()
        self.cdp_wait_s: float = 10.0
        self.page_timeout_ms: float = 30000.0
        self.udp_wait_s: float = 2.0
        self.resolver_check_host: str = 'api.ipify.org'

    @staticmethod
    def list_tabs(
        pages: list[Page] | list[SyncPage],
        failed_url_by_page: dict[Page, str] | dict[SyncPage, str],
    ) -> list[str]:
        """
        Return tab addresses without blank and internal pages.
        """
        tabs: list[str] = []
        for page in pages:
            url: str = page.url
            if not url or url.startswith(IGNORED_TAB_PREFIXES):
                url = failed_url_by_page.get(page, '')
            if url:
                tabs.append(url)

        return tabs

    @staticmethod
    def complete_url(url: str) -> str:
        """
        Return an address that goto() takes: 'example.com' -> 'https://example.com'.
        """
        if '://' in url or url.startswith(URL_PREFIXES_WITHOUT_HOST):
            return url

        host: str = url.split('/', maxsplit=1)[0].rsplit(':', maxsplit=1)[0]
        scheme: str = 'http' if host in LOCAL_HOSTS else 'https'

        return f'{scheme}://{url}'

    def need_relay(self, proxy: Proxy | None, browser: BrowserKind) -> bool:
        """
        Check if the browser needs the local relay: only abs logs in to a SOCKS5 proxy by itself.
        """
        if not proxy:
            return False

        if proxy.port in PROXY_PORTS_REFUSED_BY_CHROME:
            return True

        return proxy.has_auth and not self.setup.is_proxy_native(browser, proxy)

    @staticmethod
    def _is_page_exit(udp_ip: str | None, tcp_ips: list[str]) -> bool:
        """
        Check if the UDP of a proxy leaves from an IP of its pages, one that is not known does not.
        """
        if not udp_ip or not tcp_ips:
            return False

        udp_address: IPv4Address | IPv6Address = ip_address(udp_ip)
        # A site can see one home by its IPv4 and by its IPv6: '203.0.113.7', '2001:db8::7'.
        tcp_addresses: list[IPv4Address | IPv6Address] = [
            tcp_address
            for tcp_address in map(ip_address, tcp_ips)
            if tcp_address.version == udp_address.version
        ]

        return not tcp_addresses or udp_address in tcp_addresses

    async def check_proxied_udp(
        self,
        profile: Profile,
        proxy: Proxy | None,
        exit_ip: str,
    ) -> bool:
        """
        Check if WebRTC of abs goes through the proxy and shows the exit IP of its pages.
        """
        if profile.webrtc is not WebRtcPolicy.PROXY_ONLY:
            return False

        if not self.setup.is_proxy_native(profile.browser, proxy):
            return False

        udp_ip: str | None = None
        with contextlib.suppress(TunnelError):
            async with TunnelPool.current().reach(proxy) as local_proxy:
                upstream: SocksRelay = SocksRelay(local_proxy)
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(self.udp_wait_s):
                        await upstream.check_udp()
                udp_ip = upstream.udp_exit_ip

        return self._is_page_exit(
            udp_ip=udp_ip,
            tcp_ips=[exit_ip],
        )

    async def _find_tcp_ip(self, proxy: Proxy) -> str | None:
        """
        Find the exit IP of a proxy for a site with an IPv4 and an IPv6 address.
        """
        try:
            return await self.locator.get_exit_ip(
                proxy=proxy,
                urls=(DUAL_STACK_EXIT_URL,),
            )

        except GeoLookupError:
            return None

    async def find_resolver(
        self,
        proxy: Proxy | None,
        keeps_ip: bool,
        tunnel: Tunnel | None,
    ) -> IPv4Resolver | None:
        """
        Return the resolver that leaves a session one exit IP, None when it has no IPv6.
        """
        # ProxyEmpire: the session has one IPv4, its IPv6 is of other homes and differs by site.
        if not keeps_ip or not await self.locator.has_ipv6(proxy):
            return None

        resolver: IPv4Resolver = IPv4Resolver(
            tunnel.local if tunnel else proxy,
        )
        try:
            await resolver.resolve(self.resolver_check_host)

        except ResolveError as error:
            await resolver.stop()
            logger.warning(
                'Session keeps its IPv6, sites can see several exit IPs',
                proxy=proxy.masked,
                error=str(error),
            )
            return None

        except BaseException:
            await resolver.stop()
            raise

        return resolver

    async def check_location(
        self,
        proxy: Proxy | None,
        last_geo: GeoInfo | None,
        timezone: str | None = None,
    ) -> ProxyCheck | None:
        """
        Check the proxy and fall back to its last known location when the check fails.
        """
        if not proxy:
            return None

        check: ProxyCheck = await self.locator.check_proxy(proxy)
        if not check.is_ok and not last_geo:
            raise GeoLookupError(
                f'Proxy {proxy.masked} does not work: {check.error}',
                failure=check.failure or ExitFailure.DEAD,
            )

        if not check.is_ok:
            logger.warning(
                'Proxy check failed, using the last known location',
                proxy=proxy.masked,
                error=check.error,
            )
            check = check.model_copy(update={'geo': last_geo})
        # Chrome without TZ shows sites the time zone of the computer.
        if not timezone and check.geo and not check.geo.timezone:
            raise GeoLookupError(
                f'Proxy {proxy.masked} does not work: {UNKNOWN_TIMEZONE_TEXT}',
            )

        return check

    async def read_cdp_url(self, user_data_dir: Path) -> str | None:
        """
        Read ws://127.0.0.1:<port>/devtools/browser/<id> from DevToolsActivePort.
        """
        port_path: Path = user_data_dir / DEVTOOLS_PORT_FILE
        started_at: float = monotonic()
        while monotonic() - started_at < self.cdp_wait_s:
            try:
                lines: list[str] = port_path.read_text(encoding='utf-8').split()

            except OSError:
                # Windows says '[Errno 13] Permission denied' while Chrome renames the file.
                lines = []

            if len(lines) >= 2:
                return f'ws://127.0.0.1:{lines[0]}{lines[1]}'

            await asyncio.sleep(0.2)

        return None

    async def _check_native_proxy(
        self,
        profile: Profile,
        proxy: Proxy,
        last_geo: GeoInfo | None,
        keeps_ip: bool,
        tunnel: Tunnel | None,
    ) -> ProxyRoute:
        """
        Check the location of a SOCKS5 proxy and at the same time what sites see of its UDP.
        """
        upstream: SocksRelay = SocksRelay(tunnel.local if tunnel else proxy)
        udp_check: asyncio.Task[None] = asyncio.create_task(
            upstream.check_udp(),
        )
        tcp_check: asyncio.Task[str | None] = asyncio.create_task(
            self._find_tcp_ip(proxy),
        )
        started_at: float = monotonic()
        try:
            check: ProxyCheck = await self.check_location(
                proxy=proxy,
                last_geo=last_geo,
                timezone=profile.timezone,
            )
            left_s: float = self.udp_wait_s - (monotonic() - started_at)
            await asyncio.wait([udp_check, tcp_check], timeout=max(left_s, 0.0))
            tcp_ip: str | None = None
            if tcp_check.done():
                tcp_ip = tcp_check.result()

        finally:
            udp_check.cancel()
            tcp_check.cancel()
            await asyncio.gather(udp_check, tcp_check, return_exceptions=True)

        udp_ip: str | None = upstream.udp_exit_ip
        tcp_ips: list[str] = [tcp_ip] if tcp_ip else []
        if check.is_ok and check.geo:
            tcp_ips.append(check.geo.ip)
        logger.info(
            'Exit IPs of a SOCKS5 proxy',
            proxy=proxy.masked,
            tcp_ips=tcp_ips,
            refuses_udp=upstream.refuses_udp,
            udp_ip=udp_ip,
        )
        is_webrtc_on: bool = profile.webrtc is WebRtcPolicy.PROXY_ONLY
        is_page_exit: bool = self._is_page_exit(
            udp_ip=udp_ip,
            tcp_ips=tcp_ips,
        )
        # abs asks the proxy for a UDP relay by itself, also one that has not answered in time here.
        hides_udp: bool = (
            is_webrtc_on
            and not is_page_exit
            and not upstream.refuses_udp
        )
        # abs asks the proxy for a UDP relay at every connection over HTTP/3, and a gateway with
        # many homes can take another one for each.
        has_quic: bool = (
            not keeps_ip
            and udp_ip is not None
            and udp_ip == tcp_ip
            and self.setup.has_proxied_quic(profile.browser)
        )

        return ProxyRoute(
            check=check,
            hides_udp=hides_udp,
            proxied_udp=is_webrtc_on and is_page_exit,
            proxied_quic=has_quic,
        )

    @staticmethod
    async def _take_tunnel(proxy: Proxy | None) -> Tunnel | None:
        """
        Take the tunnel of a server link for one browser, None for any other proxy.
        """
        if not proxy or not proxy.link:
            return None

        try:
            return await TunnelPool.current().take(proxy)

        except TunnelMissingError as error:
            raise GeoLookupError(
                str(error),
                failure=ExitFailure.NO_TUNNEL,
            ) from error

        except TunnelError as error:
            raise GeoLookupError(
                f'Proxy {proxy.masked} does not work: {error}',
                failure=ExitFailure.DOWN,
            ) from error

    async def _open_route(
        self,
        profile: Profile,
        proxy: Proxy | None,
        last_geo: GeoInfo | None,
        keeps_ip: bool,
        known_geo: GeoInfo | None,
        tunnel: Tunnel | None,
    ) -> ProxyRoute:
        """
        Check the proxy of a launch and start the relay that its browser needs.
        """
        route: ProxyRoute
        if self.setup.is_proxy_native(profile.browser, proxy):
            route = await self._check_native_proxy(
                profile=profile,
                proxy=proxy,
                last_geo=last_geo,
                keeps_ip=keeps_ip,
                tunnel=tunnel,
            )
        else:
            check: ProxyCheck | None = await self.check_location(
                proxy=proxy,
                last_geo=last_geo,
                timezone=profile.timezone,
            )
            route = ProxyRoute(check=check)
        geo: GeoInfo | None = route.check.geo if route.check else None
        if known_geo and geo and geo.is_moved_from(known_geo):
            raise ExitMovedError(known_geo=known_geo, geo=geo)

        resolver: IPv4Resolver | None = await self.find_resolver(
            proxy=proxy,
            keeps_ip=keeps_ip,
            tunnel=tunnel,
        )
        # A STUN server with an IPv6 address would see another exit.
        proxied_udp: bool = route.proxied_udp and not resolver
        upstream: Proxy | None = tunnel.local if tunnel else proxy
        # The relay refuses UDP: a site sees WebRTC of a network that blocks it.
        needs_relay: bool = (
            bool(resolver)
            or route.hides_udp
            or (keeps_ip and not proxied_udp)
            or self.need_relay(proxy=upstream, browser=profile.browser)
        )
        relay: SocksRelay | None = None
        browser_proxy: str | None = upstream.server if upstream else None
        if needs_relay:
            relay = SocksRelay(
                upstream,
                resolver=resolver,
                keeps_ip=keeps_ip,
            )
            browser_proxy = await relay.start()

        return route._replace(
            relay=relay,
            browser_proxy=browser_proxy,
            proxied_udp=proxied_udp,
            tunnel=tunnel,
        )

    async def open_route(
        self,
        profile: Profile,
        proxy: Proxy | None,
        last_geo: GeoInfo | None,
        keeps_ip: bool,
        known_geo: GeoInfo | None = None,
    ) -> ProxyRoute:
        """
        Open the way of a launch to the internet: the tunnel of a server link, the check, the relay.
        """
        tunnel: Tunnel | None = await self._take_tunnel(proxy)
        try:
            return await self._open_route(
                profile=profile,
                proxy=proxy,
                last_geo=last_geo,
                keeps_ip=keeps_ip,
                known_geo=known_geo,
                tunnel=tunnel,
            )

        except BaseException:
            if tunnel:
                await tunnel.release()
            raise

    @staticmethod
    async def _forget_own_pages(devtools: CDPSession, url: str):
        """
        Leave only this address in the history of a tab.
        """
        # The driver hears of a new page before the browser has it. Until then Chrome answers 'Not
        # attached to an active page' or drops the history of the page that it still has.
        for _ in range(100):
            try:
                await devtools.send('Page.resetNavigationHistory')
                history: dict[str, JsonValue] = await devtools.send(
                    'Page.getNavigationHistory',
                )
                if ChromeSetup.is_alone_in_history(history=history, url=url):
                    return

            except PlaywrightError as error:
                logger.debug('History of a tab not dropped', error=error.message)

            await asyncio.sleep(0.01)

        logger.debug('A tab of the app stays in the History menu')

    @staticmethod
    async def _open_silent_new_tab(page: Page, devtools: CDPSession) -> bool:
        """
        Open the New Tab page without its scripts and return whether Chrome allows it.
        """
        # The New Tab page of Chrome asks 'https://www.google.com/async/ddljson' with its scripts.
        await devtools.send('Emulation.setScriptExecutionDisabled', {'value': True})
        try:
            await page.goto(NEW_TAB_URL, wait_until='commit')

        except PlaywrightError as error:
            # Chrome under a company policy can answer 'net::ERR_BLOCKED_BY_ADMINISTRATOR'.
            logger.debug('New Tab page not opened', error=error.message)
            return False

        return True

    async def _close_own_tab(self, page: Page):
        """
        Close a tab of the app and leave it out of the closed tabs of the History menu.
        """
        devtools: CDPSession = await page.context.new_cdp_session(page)
        # Chrome records every closed tab but one that showed only the New Tab page.
        if await self._open_silent_new_tab(page=page, devtools=devtools):
            await self._forget_own_pages(devtools=devtools, url=NEW_TAB_URL)
        await page.close()

    @staticmethod
    async def open_tab_behind(first_page: Page) -> Page:
        """
        Open a blank tab behind the first one.
        """
        context: BrowserContext = first_page.context
        browser_devtools: CDPSession = (
            await context.browser.new_browser_cdp_session()
        )
        created: dict[str, str] = await browser_devtools.send(
            'Target.createTarget',
            {'url': 'about:blank', 'background': True},
        )
        await browser_devtools.detach()
        # An extension can open 'chrome-extension://<id>/welcome.html' or 'about:blank' meanwhile.
        others: set[Page] = {first_page}
        deadline: float = monotonic() + 30.0
        while monotonic() < deadline:
            for page in set(context.pages) - others:
                try:
                    devtools: CDPSession = await context.new_cdp_session(page)
                    answer: dict = await devtools.send('Target.getTargetInfo')
                    await devtools.detach()

                except PlaywrightError as error:
                    # 'Target page, context or browser has been closed': an extension closes it.
                    logger.debug('A tab closes at the start', error=error.message)
                    continue

                if answer['targetInfo']['targetId'] == created['targetId']:
                    return page

                others.add(page)

            await first_page.wait_for_timeout(10)

        raise PlaywrightError('Chrome does not open a tab')

    async def _replace_first_tab(self, context: BrowserContext):
        """
        Open a blank tab in place of the first one, with the cursor in the address bar.
        """
        first_page: Page = context.pages[0]
        page: Page = await self.open_tab_behind(first_page)
        devtools: CDPSession = await context.new_cdp_session(page)
        # Chrome puts the cursor in the address bar of a tab that has the New Tab page when it
        # comes to the front. With another page a typed address goes into that page and is lost.
        if not await self._open_silent_new_tab(page=page, devtools=devtools):
            # Its 'chrome-error://chromewebdata/' has no about:blank before it to go back to.
            await page.close()
            await context.new_page()
            await self._close_own_tab(first_page)
            return

        await self._close_own_tab(first_page)
        # page.goto('about:blank') makes a page of the public network: Chrome answers its requests
        # to localhost with 'InsecureLocalNetwork'. The first page of a tab has no such limit.
        await page.go_back(wait_until='commit')
        await self._forget_own_pages(devtools=devtools, url='about:blank')
        await devtools.detach()

    async def keep_session_cookies(self, session: BrowserSession):
        """
        Turn on 'Continue where you left off' in Chrome, once for a profile.
        """
        is_needed: bool = self.setup.is_startup_setting_needed(
            session.plan.user_data_dir,
        )
        if session.plan.hides_files or not is_needed:
            return

        try:
            page: Page = await session.context.new_page()
            await page.goto(STARTUP_SETTING_URL, timeout=self.page_timeout_ms)
            is_saved: bool = await page.evaluate(
                STARTUP_SETTING_SCRIPT,
                isolated_context=False,
            )
            await self._close_own_tab(page)

        except PlaywrightError as error:
            logger.warning('Startup setting of Chrome not changed', error=str(error))
            return

        if not is_saved:
            logger.warning('Chrome refused the startup setting', profile=session.profile.name)

    @staticmethod
    def list_blank_pages(context: BrowserContext) -> list[Page]:
        """
        Return the tabs without a page.
        """
        return [
            page
            for page in context.pages
            if page.url in ('about:blank', '')
        ]

    async def open_new_tab(self, session: BrowserSession):
        """
        Open the New Tab page in the blank start tab as the only one in its history.
        """
        for page in self.list_blank_pages(session.context)[:1]:
            devtools: CDPSession = await session.context.new_cdp_session(page)
            await page.goto(NEW_TAB_URL, wait_until='commit', timeout=self.page_timeout_ms)
            await self._forget_own_pages(devtools=devtools, url=NEW_TAB_URL)
            await devtools.detach()

    async def open_pages(self, session: BrowserSession, urls: list[str]):
        """
        Open the addresses in the blank start tab and new tabs.
        """
        context: BrowserContext = session.context
        blank_pages: list[Page] = self.list_blank_pages(context)
        for index, url in enumerate(urls):
            if session.closed.is_set():
                return

            full_url: str = self.complete_url(url)
            try:
                if index < len(blank_pages):
                    page: Page = blank_pages[index]
                else:
                    page = await context.new_page()
                session.failed_url_by_page[page] = full_url
                await page.goto(full_url, wait_until='commit', timeout=self.page_timeout_ms)

            except PlaywrightError as error:
                logger.warning('Failed to open a tab', url=full_url, error=str(error))
                continue

            session.failed_url_by_page.pop(page)

    async def _load_extensions(self, session: BrowserSession):
        """
        Load the unpacked extensions that the browser did not take from its switch.
        """
        if not session.plan.extension_paths:
            return

        browser: Browser = session.context.browser
        devtools: CDPSession = await browser.new_browser_cdp_session()
        try:
            listed: dict = await devtools.send('Extensions.getExtensions')

        except PlaywrightError as error:
            # Google Chrome before 149 answers 'Method not available.', its switch took them all.
            logger.warning('Extensions of the browser not listed', error=error.message)
            return

        missing_paths: list[str] = self.setup.list_missing_extensions(
            plan=session.plan,
            listed=listed,
        )
        error_by_path: dict[str, str] = {}
        for path in missing_paths:
            try:
                await devtools.send('Extensions.loadUnpacked', {'path': path})

            except PlaywrightError as error:
                error_by_path[path] = error.message

        await devtools.detach()
        session.warnings += self.setup.generate_extension_warnings(
            error_by_path,
        )
        session.plan = self.setup.drop_extensions(
            plan=session.plan,
            failed_paths=list(error_by_path),
        )

    @staticmethod
    async def _stop_late_driver(start: asyncio.Task[Playwright]):
        """
        Stop patchright that comes up after its start was cancelled.
        """
        try:
            playwright: Playwright = await start
            await playwright.stop()

        except Exception as error:
            # Ctrl+C kills the driver too, its start fails with Exception('Connection closed …').
            logger.debug('Driver of a cancelled start failed', error=str(error))

    async def _start_driver(self) -> Playwright:
        """
        Start patchright.
        """
        start: asyncio.Task[Playwright] = asyncio.create_task(
            async_playwright().start(),
        )
        try:
            return await asyncio.shield(start)

        except asyncio.CancelledError:
            # Workaround: patchright has no cleanup of a cancelled start, its node process stays.
            await asyncio.shield(self._stop_late_driver(start))
            raise

    async def _launch_context(
        self,
        plan: LaunchPlan,
        options: LaunchOptions,
    ) -> tuple[Playwright, BrowserContext]:
        """
        Start patchright and Chrome, stopping patchright when Chrome fails.
        """
        playwright: Playwright = await self._start_driver()
        try:
            context: BrowserContext = (
                await playwright.chromium.launch_persistent_context(**options)
            )
            if self.setup.has_switch_bar(plan):
                # Chrome shows the bar in this tab only, where it takes 56 px from the pages.
                await self._replace_first_tab(context)
            has_real_focus: bool = options['focus_control']
            FocusGuard.attach(
                context=context,
                has_real_focus=has_real_focus,
            )
            if has_real_focus:
                # Headless Chrome gives the tab of its start no focus: document.hasFocus() is false.
                for page in context.pages[:1]:
                    await page.bring_to_front()

        except PlaywrightError as error:
            await finish(playwright.stop())
            if self.setup.is_browser_missing(error):
                raise BrowserUnavailableError(CHROMIUM_MISSING_HINT) from error

            if self.setup.is_sandbox_refused(error):
                sandbox_hint: str = self.setup.determine_sandbox_hint(
                    plan.profile.browser,
                )
                raise PlaywrightError(sandbox_hint) from error

            library_problem: str | None = (
                self.setup.find_library_problem(error)
            )
            if library_problem:
                raise BrowserUnavailableError(library_problem) from error

            identity_problem: str | None = (
                self.setup.find_identity_problem(error)
            )
            if identity_problem:
                raise FingerprintConfigError(identity_problem) from error

            raise

        except BaseException:
            # Workaround: patchright leaves its node process after a launch that is cancelled.
            await finish(playwright.stop())
            raise

        return playwright, context

    @staticmethod
    async def _watch_downloads(session: BrowserSession):
        """
        Learn about the files that sites give, a browser that tells nothing goes on without it.
        """
        try:
            await session.downloads.attach()

        except PlaywrightError as error:
            logger.warning(
                'Browser does not tell about its downloads',
                profile=session.profile.name,
                error=error.message,
            )

    @staticmethod
    async def _close_parts(session: BrowserSession):
        """
        Close the browser, patchright, the relay and the tunnel of a session.
        """
        steps: list[Callable[[], Awaitable[None]]] = [
            session.downloads.stop_all,
            session.context.close,
            # The driver kills a Chrome that quits by itself and still writes its cookies.
            session.process.wait_exit,
            session.playwright.stop,
        ]
        if session.relay:
            steps.append(session.relay.stop)
        if session.tunnel:
            steps.append(session.tunnel.release)
        for step in steps:
            try:
                await step()

            except Exception as error:
                # Ctrl+C kills the driver too, a dead one raises Exception('Connection closed …').
                logger.warning(
                    'Browser closed with an error',
                    profile=session.profile.name,
                    error=str(error),
                )
                continue

        if session.display:
            session.display.stop()

    @staticmethod
    async def close(session: BrowserSession):
        """
        Close a session to the end, also when the task that waits for it is cancelled.
        """
        await finish(Launcher._close_parts(session))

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
        waits_for_person: bool = False,
        known_geo: GeoInfo | None = None,
        keeps_ip: bool = False,
        muted: bool = False,
        hides_files: bool = False,
        native_downloads: bool = False,
        asks_for_files: bool = True,
        allow_older_browser: bool = False,
    ) -> BrowserSession:
        """
        Start Chrome for a profile and return its session.
        """
        missing: str | None = self.setup.check_browser(profile.browser)
        if missing:
            raise BrowserUnavailableError(missing)

        if not allow_older_browser:
            await asyncio.to_thread(
                self.setup.check_data_version,
                profile=profile,
                user_data_dir=user_data_dir,
            )
        self.setup.check_identity(profile)
        await asyncio.to_thread(
            ChromeProcess(user_data_dir).take_over_lock,
            profile_name=profile.name,
        )
        route: ProxyRoute = await self.open_route(
            profile=profile,
            proxy=proxy,
            last_geo=last_geo,
            keeps_ip=keeps_ip,
            known_geo=known_geo,
        )
        display: VirtualDisplay | None = None
        try:
            plan: LaunchPlan = self.setup.generate_plan(
                profile=profile,
                user_data_dir=user_data_dir,
                proxy=proxy,
                browser_proxy=route.browser_proxy,
                geo=route.check.geo if route.check else None,
                headless=headless is True,
                cdp=cdp,
                extension_paths=extension_paths,
                proxied_udp=route.proxied_udp,
                proxied_quic=route.proxied_quic,
                real_focus=real_focus,
                is_virtual=headless == 'virtual',
                muted=muted,
                local_proxy=route.local_proxy,
                hides_files=hides_files,
                native_downloads=native_downloads,
                asks_for_files=asks_for_files,
            )
            if headless == 'virtual':
                screen: str = self.setup.determine_virtual_screen(plan)
                display = VirtualDisplay(screen)
                await display.start()
            await asyncio.to_thread(DriverPatcher().install)
            plan = await asyncio.to_thread(
                self.setup.add_headless_display,
                plan,
            )
            self.setup.write_preferences(plan)
            self.setup.write_fingerprint(plan)
            self.setup.forget_windows(plan)
            self.setup.take_over_cookies(plan)
            # Chrome rewrites the file only when its DevTools server is up: the old port is stale.
            (user_data_dir / DEVTOOLS_PORT_FILE).unlink(missing_ok=True)
            options: LaunchOptions = self.setup.generate_options(plan)
            if display:
                options['env']['DISPLAY'] = display.name
            playwright, context = await self._launch_context(
                plan=plan,
                options=options,
            )
            DialogGuard(
                context=context,
                waits_for_person=waits_for_person,
                has_cdp=plan.cdp,
            ).attach()
            if self.setup.is_identity_enabled(plan.profile):
                PageWorldGuard.attach(context)

        except BaseException as error:
            if display:
                display.stop()
            if route.relay:
                await finish(route.relay.stop())
            if route.tunnel:
                await route.tunnel.release()
            if self.setup.is_driver_dead(error):
                raise PlaywrightError(DRIVER_ENDED_HINT) from error

            raise

        session: BrowserSession = BrowserSession(
            plan=plan,
            playwright=playwright,
            context=context,
            relay=route.relay,
            display=display,
            proxy_check=route.check,
            tunnel=route.tunnel,
        )
        try:
            await self._load_extensions(session)
            if plan.native_downloads:
                await self._watch_downloads(session)
            if plan.cdp:
                session.cdp_url = await self.read_cdp_url(user_data_dir)

        except BaseException:
            await self.close(session)
            raise

        return session
