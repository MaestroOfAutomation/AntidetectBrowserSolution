import asyncio
import importlib.util
import random
import shutil
import tempfile
import threading
from collections.abc import Coroutine
from pathlib import Path
from typing import NamedTuple

from loguru import logger
from patchright.async_api import BrowserContext, Page
from patchright.sync_api import (
    BrowserContext as SyncBrowserContext,
    BrowserType as SyncBrowserType,
    Error as SyncPlaywrightError,
    Page as SyncPage,
    Playwright as SyncPlaywright,
    ProxySettings,
    sync_playwright,
)
from pydantic import JsonValue

from antidetect.browser import BrowserUnavailableError, ChromeSetup
from antidetect.constants import CHROMIUM_MISSING_HINT, HUMANIZE_MISSING_HINT
from antidetect.device import DeviceCatalog
from antidetect.display import VirtualDisplay
from antidetect.driver import DriverPatcher
from antidetect.focus import FocusGuard
from antidetect.http_identity import (
    HttpIdentity,
    read_identity_values,
    read_identity_values_async,
)
from antidetect.humanize import HumanizeOptions, HumanizeSetting, attach_humanize
from antidetect.launcher import BrowserSession, Launcher
from antidetect.legacy import LegacyConverter
from antidetect.page_world import PageWorldGuard
from antidetect.proxy import ProxyParser
from antidetect.relay import SocksRelay
from antidetect.store import Store
from antidetect.structures import (
    BrowserKind,
    FingerprintPlatform,
    GeoInfo,
    HeadlessMode,
    LaunchOptions,
    LaunchPlan,
    Profile,
    Proxy,
    ProxyCheck,
    ProxyEntry,
    Settings,
    WebRtcPolicy,
)


class IdentityArgumentError(ValueError):
    """
    Arguments of the identity of abs that contradict each other.
    """


class LaunchTarget(NamedTuple):
    """
    Profile resolved for one launch from code.
    """
    profile: Profile
    user_data_dir: Path
    proxy: Proxy | None
    last_geo: GeoInfo | None
    extension_paths: list[str]


class LibraryLaunch:
    """
    Arguments and profile lookup shared by AsyncAntidetect and Antidetect.
    """

    def __init__(
        self,
        profile: str | None = None,
        proxy: str | ProxySettings | None = None,
        headless: HeadlessMode = False,
        browser: BrowserKind | str | None = None,
        timezone: str | None = None,
        language: str | None = None,
        webrtc: WebRtcPolicy | str | None = None,
        fingerprint_platform: FingerprintPlatform | str | None = None,
        device: str | list[str] | None = None,
        fingerprint_config: dict[str, JsonValue] | None = None,
        start_urls: list[str] | None = None,
        window: tuple[int, int] | None = None,
        cdp: bool = False,
        user_data_dir: str | Path | None = None,
        data_path: str | Path | None = None,
        os: str | list[str] | None = None,
        seed: int | None = None,
        lean: bool | None = None,
        humanize: HumanizeSetting = None,
        real_focus: bool | None = None,
    ):
        self.profile_reference: str | None = profile
        self.proxy: Proxy | None = None
        if isinstance(proxy, dict):
            self.proxy = ProxyParser().parse_settings(proxy)
        else:
            self.proxy = ProxyParser().parse_optional(proxy)
        self.headless: HeadlessMode = headless
        self.browser: BrowserKind | None = None
        if browser:
            self.browser = BrowserKind(browser)
        self.timezone: str | None = timezone
        self.language: str | None = language
        self.webrtc: WebRtcPolicy | None = None
        if webrtc:
            self.webrtc = WebRtcPolicy(webrtc)
        if os and fingerprint_platform:
            raise IdentityArgumentError(
                'os and fingerprint_platform name one OS: pass one of them',
            )

        self.device: str | None = device
        if isinstance(device, list):
            self.device = random.choice(device)
        platform: FingerprintPlatform | str | None = fingerprint_platform
        if isinstance(os, list):
            platform = random.choice(os)
        elif os:
            platform = os
        self.fingerprint_platform: FingerprintPlatform | None = None
        if platform:
            self.fingerprint_platform = FingerprintPlatform(platform)
        if self.device:
            self.fingerprint_platform = self._determine_device_platform()
        self.seed: int | None = seed
        self.lean: bool | None = lean
        self.humanize: HumanizeSetting = humanize
        self.real_focus: bool | None = real_focus
        if HumanizeOptions.is_enabled(humanize):
            HumanizeOptions(humanize, seed=0)
            if importlib.util.find_spec('myuri') is None:
                raise ImportError(HUMANIZE_MISSING_HINT)
        self.fingerprint_config: dict[str, JsonValue] | None = None
        if fingerprint_config is not None:
            self.fingerprint_config = ChromeSetup.parse_fingerprint_config(fingerprint_config)
        identity_values: tuple = (
            self.fingerprint_platform,
            self.device,
            self.seed,
            self.fingerprint_config,
        )
        is_identity_given: bool = any(
            value is not None
            for value in identity_values
        )
        if not self.browser and is_identity_given:
            self.browser = BrowserKind.ABS
        if self.browser not in (None, BrowserKind.ABS) and is_identity_given:
            raise IdentityArgumentError(
                f'only abs takes an identity, not {self.browser.value}',
            )
        self.start_urls: list[str] | None = start_urls
        self.window: tuple[int, int] | None = window
        self.cdp: bool = cdp
        self.user_data_dir: Path | None = None
        if user_data_dir:
            self.user_data_dir = Path(user_data_dir)
        self.data_path: Path | None = Path(data_path) if data_path else None
        self.store: Store | None = None
        self.temp_path: Path | None = None
        self.target: LaunchTarget | None = None
        self.plan: LaunchPlan | None = None

    def _determine_device_platform(self) -> FingerprintPlatform:
        """
        Return the OS of the given device, which an OS of another device contradicts.
        """
        platform: FingerprintPlatform | None = DeviceCatalog.find_platform(
            self.device,
        )
        if not platform:
            raise IdentityArgumentError(f'abs has no device "{self.device}"')

        if self.fingerprint_platform not in (None, platform):
            raise IdentityArgumentError(
                f'{self.device} is a {platform.value} device, '
                f'not {self.fingerprint_platform.value}',
            )

        return platform

    @property
    def settings(self) -> Settings:
        """
        Return the settings of the data folder, defaults for a throwaway profile.
        """
        if self.store:
            return self.store.settings

        return Settings()

    @property
    def identity(self) -> dict[str, JsonValue]:
        """
        Return the identity that abs got on start: {'seed': 1234, 'platform': 'windows', ...}.
        """
        if not self.plan:
            return {}

        if not ChromeSetup.is_identity_enabled(self.plan.profile):
            return {}

        return ChromeSetup(self.settings).generate_fingerprint(self.plan)

    def _determine_browser(self) -> BrowserKind:
        """
        Return the browser of a new profile from the saved settings or the installed browsers.
        """
        if self.store and self.store.settings_path.exists():
            return self.store.settings.default_browser

        return ChromeSetup(self.settings).determine_default_browser()

    def _generate_changes(self) -> dict:
        """
        Generate the profile fields given as arguments.
        """
        window_width: int | None = None
        window_height: int | None = None
        if self.window:
            window_width, window_height = self.window
        changes: dict = {
            'browser': self.browser,
            'timezone': self.timezone,
            'language': self.language,
            'webrtc': self.webrtc,
            'fingerprint_platform': self.fingerprint_platform,
            'device': self.device,
            'seed': self.seed,
            'lean': self.lean,
            'fingerprint_config': self.fingerprint_config,
            'start_urls': self.start_urls,
            'window_width': window_width,
            'window_height': window_height,
        }

        return {
            name: value
            for name, value in changes.items()
            if value is not None
        }

    def _resolve_saved(self, reference: str) -> LaunchTarget:
        """
        Load or create a saved profile and save the given arguments to it.
        """
        self.store = Store(self.data_path or Store.determine_data_path())
        self.store.load()
        LegacyConverter(self.store).convert()
        profile: Profile | None = self.store.find_profile(reference)
        if not profile:
            profile = self.store.profile_by_id.get(reference)
        if not profile:
            new_profile: Profile = Profile(
                name=reference,
                browser=self._determine_browser(),
            )
            profile = self.store.save_profile(new_profile)
        changes: dict = self._generate_changes()
        if self.proxy:
            entries: list[ProxyEntry] = self.store.add_proxies(
                proxies=[self.proxy],
                tags=[],
            )
            changes['proxy_id'] = entries[0].proxy_id
        if changes:
            profile = self.store.update_profile(
                profile_id=profile.profile_id,
                changes=changes,
            )
        proxy: Proxy | None = None
        last_geo: GeoInfo | None = None
        if profile.proxy_id:
            entry: ProxyEntry = self.store.get_proxy(profile.proxy_id)
            proxy = self.store.parse_proxy(entry)
            last_geo = entry.check.geo if entry.check else None

        return LaunchTarget(
            profile=profile,
            user_data_dir=self.store.determine_browser_path(profile),
            proxy=proxy,
            last_geo=last_geo,
            extension_paths=self.store.list_extension_paths(),
        )

    def _resolve_throwaway(self) -> LaunchTarget:
        """
        Create a profile that lives in user_data_dir or a temporary folder.
        """
        user_data_dir: Path | None = self.user_data_dir
        if not user_data_dir:
            self.temp_path = Path(tempfile.mkdtemp(prefix='antidetect-'))
            user_data_dir = self.temp_path
        profile: Profile = Profile(
            name='throwaway',
            browser=self._determine_browser(),
        )
        profile = profile.model_copy(update=self._generate_changes())

        return LaunchTarget(
            profile=profile,
            user_data_dir=user_data_dir,
            proxy=self.proxy,
            last_geo=None,
            extension_paths=[],
        )

    def resolve_target(self) -> LaunchTarget:
        """
        Resolve the profile to start.
        """
        if self.profile_reference:
            self.target = self._resolve_saved(self.profile_reference)
        else:
            self.target = self._resolve_throwaway()

        return self.target

    def determine_urls(self) -> list[str]:
        """
        Return the saved tabs of a saved profile or else its start addresses.
        """
        profile: Profile = self.target.profile
        tabs: list[str] = []
        if self.store and self.settings.restore_tabs:
            tabs = profile.tabs

        return tabs or profile.start_urls

    def save_start(self, proxy_check: ProxyCheck | None):
        """
        Save the start time and the proxy check of a saved profile.
        """
        if not self.store:
            return

        profile: Profile = self.target.profile
        if proxy_check and profile.proxy_id:
            self.store.save_proxy_check(
                proxy_id=profile.proxy_id,
                check=proxy_check,
            )
        self.store.mark_started(profile.profile_id)

    def save_tabs(self, tabs: list[str]):
        """
        Save the open tabs of a saved profile.
        """
        if not self.store or not tabs:
            return

        self.store.update_profile(profile_id=self.target.profile.profile_id, changes={'tabs': tabs})

    def attach_humanize(self, context: object):
        """
        Let myuri drive the input of the context with the OS of the identity and the profile seed.
        """
        if not HumanizeOptions.is_enabled(self.humanize):
            return

        platform: FingerprintPlatform = ChromeSetup.determine_platform(self.plan.profile)
        attach_humanize(
            context=context,
            setting=self.humanize,
            os=platform.value,
            seed=self.plan.profile.seed,
        )

    def cleanup(self):
        """
        Delete the temporary folder of a throwaway profile.
        """
        if self.temp_path:
            shutil.rmtree(self.temp_path, ignore_errors=True)
            self.temp_path = None


class AsyncAntidetect(LibraryLaunch):
    """
    Async context manager that starts Chrome for a profile and returns its patchright context.
    """
    session: BrowserSession | None = None

    @property
    def cdp_url(self) -> str | None:
        """
        Return the DevTools address when started with cdp=True.
        """
        return self.session.cdp_url if self.session else None

    async def __aenter__(self) -> BrowserContext:
        target: LaunchTarget = self.resolve_target()
        launcher: Launcher = Launcher(self.settings)
        try:
            self.session = await launcher.launch(
                profile=target.profile,
                user_data_dir=target.user_data_dir,
                proxy=target.proxy,
                last_geo=target.last_geo,
                headless=self.headless,
                cdp=self.cdp,
                extension_paths=target.extension_paths,
                real_focus=self.real_focus,
            )

        except BaseException:
            self.cleanup()
            raise

        self.plan = self.session.plan
        try:
            self.attach_humanize(self.session.context)
            self.save_start(self.session.proxy_check)
            await launcher.open_pages(
                context=self.session.context,
                urls=self.determine_urls(),
            )

        except BaseException:
            await Launcher.close(self.session)
            self.cleanup()
            raise

        return self.session.context

    async def http_identity(self) -> HttpIdentity:
        """
        Return the headers, cookies and proxy of the browser for an HTTP client.
        """
        context: BrowserContext = self.session.context
        page: Page = context.pages[0] if context.pages else await context.new_page()

        return HttpIdentity.from_browser(
            values=await read_identity_values_async(page),
            cookies=await context.cookies(),
            proxy=self.plan.proxy,
        )

    async def __aexit__(self, *exc_info: object):
        try:
            if not self.session.closed.is_set():
                self.save_tabs(self.session.list_tabs())

        finally:
            await Launcher.close(self.session)
            self.cleanup()


class LoopThread:
    """
    Event loop in a background thread for the relay and the proxy check of the sync API.
    """

    def __init__(self):
        self.loop: asyncio.AbstractEventLoop = asyncio.new_event_loop()
        self.thread: threading.Thread = threading.Thread(
            target=self.loop.run_forever,
            daemon=True,
        )

    def run(self, coroutine: Coroutine) -> object:
        """
        Run a coroutine in the loop and wait for its result.
        """
        return asyncio.run_coroutine_threadsafe(coroutine, self.loop).result()

    def start(self):
        """
        Start the loop thread.
        """
        self.thread.start()

    def stop(self):
        """
        Stop the loop and wait for the thread.
        """
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join()
        self.loop.close()


class Antidetect(LibraryLaunch):
    """
    Context manager that starts Chrome for a profile and returns its sync patchright context.
    """
    loop_thread: LoopThread | None = None
    relay: SocksRelay | None = None
    display: VirtualDisplay | None = None
    proxy_check: ProxyCheck | None = None
    playwright: SyncPlaywright | None = None
    context: SyncBrowserContext | None = None

    def _open_pages(self, urls: list[str]):
        """
        Open the addresses in the blank start tab and new tabs.
        """
        blank_pages: list[SyncPage] = [
            page
            for page in self.context.pages
            if page.url in ('about:blank', '')
        ]
        for index, url in enumerate(urls):
            if index < len(blank_pages):
                page: SyncPage = blank_pages[index]
            else:
                page = self.context.new_page()
            try:
                page.goto(url, wait_until='commit', timeout=30000.0)

            except SyncPlaywrightError as error:
                logger.warning('Failed to open a tab', url=url, error=str(error))
                continue

    def _prepare_plan(
        self,
        setup: ChromeSetup,
        target: LaunchTarget,
    ) -> LaunchPlan:
        """
        Check the proxy, start the relay and generate the plan in the loop thread.
        """
        launcher: Launcher = Launcher(self.settings)
        self.proxy_check = self.loop_thread.run(
            launcher.check_location(
                proxy=target.proxy,
                last_geo=target.last_geo,
            ),
        )
        proxied_udp: bool = self.loop_thread.run(
            launcher.check_proxied_udp(profile=target.profile, proxy=target.proxy),
        )
        browser_proxy: str | None = None
        if target.proxy:
            browser_proxy = target.proxy.server
        if launcher.need_relay(target.proxy, target.profile.browser):
            self.relay = SocksRelay(target.proxy)
            browser_proxy = self.loop_thread.run(self.relay.start())
        if self.headless == 'virtual':
            self.display = VirtualDisplay()
            self.loop_thread.run(self.display.start())

        return setup.generate_plan(
            profile=target.profile,
            user_data_dir=target.user_data_dir,
            proxy=target.proxy,
            browser_proxy=browser_proxy,
            geo=self.proxy_check.geo if self.proxy_check else None,
            headless=self.headless is True,
            cdp=self.cdp,
            extension_paths=target.extension_paths,
            proxied_udp=proxied_udp,
            real_focus=self.real_focus,
        )

    def _close_context(self):
        """
        Close the browser, logging the error of a browser that is gone already.
        """
        try:
            self.context.close()

        except SyncPlaywrightError as error:
            logger.warning('Browser closed with an error', error=str(error))

    def _stop_helpers(self):
        """
        Stop patchright, the relay and the loop thread.
        """
        if self.playwright:
            self.playwright.stop()
        if self.relay:
            self.loop_thread.run(self.relay.stop())
        if self.display:
            self.display.stop()
        self.loop_thread.stop()
        self.cleanup()

    def __enter__(self) -> SyncBrowserContext:
        target: LaunchTarget = self.resolve_target()
        setup: ChromeSetup = ChromeSetup(self.settings)
        missing: str | None = setup.check_browser(target.profile.browser)
        if missing:
            self.cleanup()
            raise BrowserUnavailableError(missing)

        self.loop_thread = LoopThread()
        self.loop_thread.start()
        try:
            self.plan = self._prepare_plan(setup=setup, target=target)
            setup.write_preferences(self.plan)
            setup.write_fingerprint(self.plan)
            options: LaunchOptions = setup.generate_options(self.plan)
            if self.display:
                options['env']['DISPLAY'] = self.display.name
            DriverPatcher().install()
            self.playwright = sync_playwright().start()
            browser_type: SyncBrowserType = self.playwright.chromium
            self.context = browser_type.launch_persistent_context(**options)
            if options.get('focus_control'):
                FocusGuard.attach(self.context)
            if setup.is_identity_enabled(self.plan.profile):
                PageWorldGuard.attach(self.context)

        except SyncPlaywrightError as error:
            self._stop_helpers()
            if setup.is_browser_missing(error):
                raise BrowserUnavailableError(CHROMIUM_MISSING_HINT) from error

            raise

        except BaseException:
            self._stop_helpers()
            raise

        try:
            self.attach_humanize(self.context)
            self.save_start(self.proxy_check)
            self._open_pages(self.determine_urls())

        except BaseException:
            self._close_context()
            self._stop_helpers()
            raise

        return self.context

    def http_identity(self) -> HttpIdentity:
        """
        Return the headers, cookies and proxy of the browser for an HTTP client.
        """
        page: SyncPage = self.context.pages[0] if self.context.pages else self.context.new_page()

        return HttpIdentity.from_browser(
            values=read_identity_values(page),
            cookies=self.context.cookies(),
            proxy=self.plan.proxy,
        )

    def __exit__(self, *exc_info: object):
        try:
            self.save_tabs(
                Launcher.filter_tabs([page.url for page in self.context.pages]),
            )

        finally:
            self._close_context()
            self._stop_helpers()
