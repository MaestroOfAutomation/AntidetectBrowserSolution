import asyncio
import importlib.util
import inspect
import random
import secrets
import shutil
import tempfile
import threading
import warnings
from collections.abc import Coroutine
from datetime import datetime
from difflib import get_close_matches
from itertools import count
from pathlib import Path
from time import monotonic, sleep
from typing import ClassVar, NamedTuple, Never

from loguru import logger
from patchright.async_api import BrowserContext, Page
from patchright.sync_api import (
    Browser as SyncBrowser,
    BrowserContext as SyncBrowserContext,
    BrowserType as SyncBrowserType,
    CDPSession as SyncCDPSession,
    Error as SyncPlaywrightError,
    Page as SyncPage,
    Playwright as SyncPlaywright,
    ProxySettings,
    sync_playwright,
)
from pydantic import JsonValue, ValidationError

from antidetect.abs_fetch import AbsFetcher
from antidetect.abs_install import AbsInstallation, AbsInstallError
from antidetect.browser import (
    BrowserUnavailableError,
    ChromeProcess,
    ChromeSetup,
    FingerprintConfigError,
)
from antidetect.constants import (
    ABS_MISSING_HINT,
    ABS_VERSION_HINT,
    CHROMIUM_MISSING_HINT,
    DRIVER_ENDED_HINT,
    HINT_BY_FOREIGN_ARGUMENT,
    HOST_DEVICE,
    HUMANIZE_MISSING_HINT,
    NEW_TAB_URL,
    PROFILE_FILE,
    SCRIPT_BROWSER_PREFIX,
    STARTUP_SETTING_SCRIPT,
    STARTUP_SETTING_URL,
)
from antidetect.device import DeviceCatalog, HostDevice
from antidetect.dialog import DialogGuard
from antidetect.display import VirtualDisplay
from antidetect.driver import DriverPatcher
from antidetect.exit_renewal import ExitRenewal
from antidetect.extensions import ExtensionCatalog
from antidetect.focus import FocusGuard
from antidetect.geo import GeoLocator
from antidetect.history import ProfileHistory
from antidetect.http_identity import (
    HttpIdentity,
    read_identity_values,
    read_identity_values_async,
)
from antidetect.humanize import HumanizeOptions, HumanizeSetting, attach_humanize
from antidetect.launcher import BrowserSession, Launcher, ProxyRoute
from antidetect.leftovers import Leftovers
from antidetect.legacy import LegacyConverter
from antidetect.metal_cache import MetalCache
from antidetect.own_ip import OwnIpGuard
from antidetect.page_world import PageWorldGuard
from antidetect.proxy import ProxyParser
from antidetect.relay import SocksRelay
from antidetect.sticky import SteadySearch, StickyLoginBuilder, StickySessions
from antidetect.store import ProfileNotFoundError, Store
from antidetect.structures import (
    AbsBuild,
    BrowserKind,
    DevicePreset,
    FingerprintPlatform,
    GeoInfo,
    HeadlessMode,
    LaunchOptions,
    LaunchPlan,
    Profile,
    ProfileFields,
    Proxy,
    ProxyCheck,
    ProxyEntry,
    Settings,
    StickyLogin,
    StickyState,
    WebRtcPolicy,
    generate_sticky_key,
    utc_now,
)
from antidetect.tunnel import TunnelPool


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
    keeps_ip: bool


class LibraryLaunch:
    """
    Arguments and profile lookup shared by AsyncAntidetect and Antidetect.
    """
    port_counter_by_range: ClassVar[dict[Proxy, count]] = {}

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
        restore_tabs: bool = False,
        sticky_session: bool | str | None = None,
        new_ip: bool = False,
        extension_names: list[str] | None = None,
        allow_own_ip: bool = False,
        abs_version: str | None = None,
        allow_older_browser: bool = False,
        **foreign_arguments: Never,
    ):
        if foreign_arguments:
            raise TypeError(self._describe_foreign(list(foreign_arguments)))

        if profile and not profile.strip():
            raise ValueError('profile is a name, not a space')

        if headless not in (True, False, None, 'virtual'):
            raise ValueError(f"headless is True, False or 'virtual', not {headless!r}")

        if os and fingerprint_platform:
            raise IdentityArgumentError(
                'os and fingerprint_platform name one OS: pass one of them',
            )

        platform: FingerprintPlatform | str | None = os or fingerprint_platform
        if isinstance(os, list):
            platform = random.choice(os)
        fields: ProfileFields = self._parse_fields({
            'browser': browser,
            'os': platform,
            'timezone': timezone,
            'language': language,
            'webrtc': webrtc,
            'start_urls': start_urls,
            'window': window and dict(zip(('width', 'height'), window, strict=False)),
        })
        self.profile_reference: str | None = profile
        self.proxy: Proxy | None = None
        if isinstance(proxy, dict):
            self.proxy = ProxyParser().parse_settings(proxy)
        else:
            self.proxy = ProxyParser().parse_optional(proxy)
        self.headless: HeadlessMode = VirtualDisplay.determine_mode(headless)
        self.browser: BrowserKind | None = fields.browser
        self.timezone: str | None = timezone
        self.language: str | None = fields.language or language
        self.webrtc: WebRtcPolicy | None = fields.webrtc
        self.device: str | None = device
        if isinstance(device, list):
            self.device = random.choice(device)
        self.fingerprint_platform: FingerprintPlatform | None = fields.os
        if self.device:
            self.fingerprint_platform = self._determine_device_platform()
        self.seed: int | None = seed
        self.lean: bool | None = lean
        self.humanize: HumanizeSetting = humanize
        self.real_focus: bool | None = real_focus
        self.restore_tabs: bool = restore_tabs
        self.sticky_session: bool | None = None
        self.sticky_template: str | None = None
        if isinstance(sticky_session, str):
            StickyLoginBuilder.check_template(sticky_session)
            self.sticky_template = sticky_session
        if sticky_session is not None:
            self.sticky_session = bool(sticky_session)
        self.new_ip: bool = new_ip
        self.extension_names: list[str] | None = extension_names
        self.allow_own_ip: bool = allow_own_ip
        self.allow_older_browser: bool = allow_older_browser
        self.sticky: StickySessions | None = None
        if HumanizeOptions.is_enabled(humanize):
            HumanizeOptions(humanize)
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
        self.abs_version: str | None = abs_version
        self.abs_build: AbsBuild | None = None
        if abs_version:
            self._check_abs_version()
            self.browser = BrowserKind.ABS
        if self.seed == 0 and self.fingerprint_platform:
            raise IdentityArgumentError('seed=0 turns the identity off: pass another seed')

        if self.browser not in (None, BrowserKind.ABS) and is_identity_given:
            raise IdentityArgumentError(
                f'only ABS takes an identity, not {self.browser.value}',
            )
        self.start_urls: list[str] | None = start_urls
        self.window: tuple[int, int] | None = window
        self.cdp: bool = cdp
        self.user_data_dir: Path | None = None
        if user_data_dir:
            self.user_data_dir = Path(user_data_dir)
        self.data_path: Path | None = Path(data_path) if data_path else None
        self.store: Store | None = None
        self.started_at: datetime | None = None
        self.temp_path: Path | None = None
        self.target: LaunchTarget | None = None
        self.plan: LaunchPlan | None = None
        self.failed_url_by_page: dict[SyncPage, str] = {}

    @classmethod
    def _describe_foreign(cls, names: list[str]) -> str:
        """
        Return what to do with arguments of Camoufox and Playwright: 'geoip: leave it out, ...'.
        """
        known_names: list[str] = list(inspect.signature(cls).parameters)
        lines: list[str] = [f'{cls.__name__} does not take:']
        for name in names:
            hint: str | None = HINT_BY_FOREIGN_ARGUMENT.get(name)
            similar_names: list[str] = get_close_matches(name, known_names, n=1)
            if not hint and similar_names:
                hint = f'did you mean {similar_names[0]}?'
            lines.append(f'{name}: {hint or "there is no such argument"}')

        return '\n'.join(lines)

    def _check_abs_version(self):
        """
        Refuse a word in place of a version of abs and a version for another browser.
        """
        if not AbsInstallation.parse_version(self.abs_version):
            raise ValueError(ABS_VERSION_HINT.format(version=self.abs_version))

        if self.browser not in (None, BrowserKind.ABS):
            raise IdentityArgumentError(
                f'abs_version is a build of ABS, not of {self.browser.value}',
            )

    @staticmethod
    def _parse_fields(raw_fields: dict[str, object]) -> ProfileFields:
        """
        Parse the arguments that a profile has too, an empty one gives the profile its default back.
        """
        try:
            return ProfileFields.model_validate({
                field_name: value
                for field_name, value in raw_fields.items()
                if value
            })

        except ValidationError as error:
            problems: list[str] = []
            for problem in error.errors():
                field_name: str = '.'.join(map(str, problem['loc']))
                text: str = problem['msg'].removeprefix('Value error, ')
                problems.append(f'{field_name}: {text}')
            raise ValueError('\n'.join(problems)) from None

    def _determine_device_platform(self) -> FingerprintPlatform:
        """
        Return the OS of the given device, which an OS of another device contradicts.
        """
        platform: FingerprintPlatform | None = DeviceCatalog.find_platform(
            self.device,
        )
        if not platform:
            raise IdentityArgumentError(f'ABS has no device "{self.device}"')

        if self.fingerprint_platform not in (None, platform):
            raise IdentityArgumentError(
                f'{self.device} is a {platform.value} device, '
                f'not {self.fingerprint_platform.value}',
            )

        return platform

    @staticmethod
    def _warn_about_browser(browser_warnings: list[str]):
        """
        Warn about what sites can notice about the browser and extensions that did not load.
        """
        for warning in browser_warnings:
            warnings.warn(warning, stacklevel=4)

    @staticmethod
    def _warn_about_sticky(login: StickyLogin):
        """
        Warn about a sticky session that the login of the proxy cannot have.
        """
        if login.state in (StickyState.UNKNOWN, StickyState.NO_LOGIN):
            warnings.warn(StickyLoginBuilder().describe(login), stacklevel=5)

    def _warn_about_tabs(self, profile: Profile):
        """
        Warn once after 2.10 that the saved tabs of a profile stay closed.
        """
        if (
                self.restore_tabs
                or not profile.tabs
                or not self.settings.restore_tabs
        ):
            return

        if self.store.is_from_2_10(profile):
            warnings.warn(
                f'{len(profile.tabs)} saved tabs of {profile.name} stay closed: since 3.0 the '
                'library opens them only with restore_tabs=True',
                stacklevel=5,
            )

    def _warn_about_broken_files(self, name: str):
        """
        Warn that a new profile can have the name of one whose file did not load.
        """
        paths: str = ', '.join(
            str(path)
            for path in sorted(self.store.broken_paths)
            if path.name == PROFILE_FILE
        )
        if paths:
            warnings.warn(
                f'{name} is a new profile, no site knows it. If you had it before, its file is '
                f'damaged, take an older copy from backups of the data folder: {paths}',
                stacklevel=5,
            )

    @property
    def settings(self) -> Settings:
        """
        Return the settings of the data folder, defaults for a throwaway profile.
        """
        settings: Settings = self.store.settings if self.store else Settings()
        if self.abs_build:
            return settings.model_copy(update={'abs_path': str(self.abs_build.path)})

        return settings

    def _determine_default_browser(self) -> BrowserKind:
        """
        Return the browser of a new profile, abs when nothing else is ready on this computer.
        """
        setup: ChromeSetup = ChromeSetup(self.settings)
        browser: BrowserKind = setup.determine_default_browser()
        if not setup.check_browser(browser):
            return browser

        return setup.determine_default_browser(can_download=True)

    def _warn_about_device(self, plan: LaunchPlan):
        """
        Warn about a device that abs does not show.
        """
        if self.device in (None, HOST_DEVICE):
            return

        setup: ChromeSetup = ChromeSetup(self.settings)
        if not setup.determine_device_platform(plan.profile):
            warnings.warn(
                f'Device {self.device} is ignored: ABS shows the real hardware on the OS '
                'of the computer',
                stacklevel=4,
            )
            return

        other_pc: DevicePreset | None = setup.find_other_pc(plan.profile)
        problem: str = DeviceCatalog().find_pc_problem(other_pc) if other_pc else ''
        if problem:
            warnings.warn(problem, stacklevel=4)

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
            'sticky_session': self.sticky_session,
        }

        return {
            name: value
            for name, value in changes.items()
            if value is not None
        }

    def _take_new_exit(self, profile: Profile) -> Profile:
        """
        Give a saved profile another session id or port, warn when its proxy has none.
        """
        renewal: ExitRenewal = ExitRenewal(self.sticky)
        with renewal.hold_change(
            profile=profile,
            keep_exit=False,
        ) as (exit_change, changes):
            if changes:
                profile = self.store.update_profile(
                    profile_id=profile.profile_id,
                    changes=changes,
                )
        if not exit_change.is_new:
            warnings.warn(f'new_ip=True: {exit_change.text}', stacklevel=5)

        return profile

    @classmethod
    def _draw_port(cls, proxy: Proxy) -> int:
        """
        Return the next port of a range, a random one first.
        """
        counter: count[int] = cls.port_counter_by_range.setdefault(
            proxy,
            count(secrets.randbelow(len(proxy.ports))),
        )

        return proxy.ports[next(counter) % len(proxy.ports)]

    def _find_new_pc(self, profile: Profile, changes: dict) -> str | None:
        """
        Find the PC that another seed draws for a saved profile on Windows, None to keep the device.
        """
        catalog: DeviceCatalog = self.store.catalog
        is_seed_new: bool = self.seed not in (None, profile.seed)
        if self.device or not is_seed_new:
            return None

        if profile.device and not catalog.is_pc_drawn(profile):
            return None

        changed: Profile = profile.model_copy(update=changes)

        return catalog.find_drawn_pc(changed)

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
        changes: dict = self._generate_changes()
        if self.extension_names is not None:
            changes |= ExtensionCatalog(self.store).choose(self.extension_names)
        # A new profile gets a device that is free on its proxy, so the proxy goes first.
        if self.proxy:
            entries: list[ProxyEntry] = self.store.add_proxies(
                proxies=[self.proxy],
                tags=[],
            )
            changes['proxy_id'] = entries[0].proxy_id
        if profile:
            self._warn_about_tabs(profile)
            new_pc: str | None = self._find_new_pc(
                profile=profile,
                changes=changes,
            )
            if new_pc:
                changes['device'] = new_pc
        else:
            self._warn_about_broken_files(reference)
            new_fields: dict = {
                'name': reference,
                'browser': self._determine_default_browser(),
            }
            profile = self.store.save_profile(
                Profile.model_validate(new_fields | changes),
            )
        if changes:
            profile = self.store.update_profile(
                profile_id=profile.profile_id,
                changes=changes,
            )
        if self.sticky_template and profile.proxy_id:
            self.store.update_proxy(
                proxy_id=profile.proxy_id,
                changes={'sticky_template': self.sticky_template},
            )
        OwnIpGuard(self.store).check(
            profile=profile,
            allow_own_ip=self.allow_own_ip,
        )
        self.sticky = StickySessions(store=self.store, locator=GeoLocator())
        if self.new_ip:
            profile = self._take_new_exit(profile)
        profile = self.sticky.claim_session(profile)
        self._warn_about_sticky(self.sticky.determine_login(profile))
        proxy, last_geo = self.sticky.determine_proxy(profile)
        ExtensionCatalog(self.store).renew_workers(profile)

        return LaunchTarget(
            profile=profile,
            user_data_dir=self.store.determine_browser_path(profile),
            proxy=proxy,
            last_geo=last_geo,
            extension_paths=self.store.list_extension_paths(profile),
            keeps_ip=self.sticky.keeps_ip(profile),
        )

    def _build_own_login(self, sticky_key: str) -> StickyLogin:
        """
        Build the login of a throwaway profile with the session of a key.
        """
        return StickyLoginBuilder().build(
            proxy=self.proxy,
            template=self.sticky_template,
            key=sticky_key,
        )

    def _resolve_throwaway(self) -> LaunchTarget:
        """
        Create a profile that lives in user_data_dir or a temporary folder.
        """
        store: Store = Store(self.data_path or Store.determine_data_path())
        if not self.proxy:
            store.load_settings()
            OwnIpGuard(store).raise_if_forbidden(
                Profile(name='throwaway', throwaway=True),
            )
        user_data_dir: Path | None = self.user_data_dir
        if not user_data_dir:
            Leftovers(store).start_script_cleanup()
            self.temp_path = Path(
                tempfile.mkdtemp(prefix=SCRIPT_BROWSER_PREFIX),
            )
            user_data_dir = self.temp_path
        profile: Profile = Profile(
            name='throwaway',
            browser=self._determine_default_browser(),
        )
        profile = profile.model_copy(update=self._generate_changes())
        catalog: DeviceCatalog = DeviceCatalog()
        # Trap: a random seed can show an M4 with macOS 14, but the first M4 came with macOS 15.
        is_drawn: bool = (
            not HostDevice.has_gpu()
            or bool(catalog.list_host_macs())
        )
        if self.seed is None and is_drawn:
            seed: int = catalog.draw_seed(profile=profile, others=[])
            profile = profile.model_copy(update={'seed': seed})
        if not profile.device:
            drawn_pc: str | None = catalog.find_drawn_pc(profile)
            profile = profile.model_copy(update={'device': drawn_pc})
        extension_paths: list[str] = []
        if self.extension_names:
            profile = profile.model_copy(
                update=ExtensionCatalog(store).choose(self.extension_names),
            )
            extension_paths = store.list_extension_paths(profile)
        proxy: Proxy | None = self.proxy
        keeps_ip: bool = False
        if proxy and proxy.last_port:
            proxy = proxy.take_port(self._draw_port(proxy))
            keeps_ip = True
        elif proxy:
            login: StickyLogin = self._build_own_login(profile.sticky_key)
            keeps_ip = login.state is StickyState.OWN
            if profile.sticky_session:
                self._warn_about_sticky(login)
                proxy = login.proxy
                keeps_ip = keeps_ip or login.state is StickyState.ACTIVE

        return LaunchTarget(
            profile=profile,
            user_data_dir=user_data_dir,
            proxy=proxy,
            last_geo=None,
            extension_paths=extension_paths,
            keeps_ip=keeps_ip,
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

    def is_abs_asked(self) -> bool:
        """
        Check if the start needs the abs of abs_version or this computer has none yet.
        """
        if self.target.profile.browser is not BrowserKind.ABS:
            return False

        problem: str | None = ChromeSetup(self.settings).check_browser(
            BrowserKind.ABS,
        )

        return bool(self.abs_version) or problem == ABS_MISSING_HINT

    async def fetch_abs(self):
        """
        Take the asked build of abs from this computer or download it.
        """
        fetcher: AbsFetcher = AbsFetcher(
            settings=self.settings,
            version=self.abs_version,
        )
        try:
            self.abs_build = await fetcher.get_build()

        except AbsInstallError as error:
            raise BrowserUnavailableError(str(error)) from error

    async def _settle_own_login(self, profile: Profile) -> Proxy | None:
        """
        Return the login of a throwaway profile, a new session has a home faster than its gateway.
        """
        has_session: bool = profile.sticky_session and self.target.keeps_ip
        if not has_session or self.proxy.last_port:
            return self.target.proxy

        login: StickyLogin = self._build_own_login(profile.sticky_key)
        if login.state is not StickyState.ACTIVE:
            return self.target.proxy

        sticky_key: str = await SteadySearch(GeoLocator()).find_key(
            sticky_key=profile.sticky_key,
            draw_key=generate_sticky_key,
            generate_login=lambda key: self._build_own_login(key).proxy,
            is_taken=lambda exit_ip: False,
        )

        return self._build_own_login(sticky_key).proxy

    async def settle_session(self) -> LaunchTarget:
        """
        Return the target, a new session goes with a home that is faster than its gateway.
        """
        profile: Profile = self.target.profile
        if not self.store:
            self.target = self.target._replace(
                proxy=await self._settle_own_login(profile),
            )
            return self.target

        profile = await self.sticky.claim_steady_session(profile)
        OwnIpGuard(self.store).check(
            profile=profile,
            allow_own_ip=self.allow_own_ip,
        )
        proxy, last_geo = self.sticky.determine_proxy(profile)
        self.target = self.target._replace(
            profile=profile,
            proxy=proxy,
            last_geo=last_geo,
        )

        return self.target

    def determine_urls(self) -> list[str]:
        """
        Return the saved tabs of a saved profile with restore_tabs or else its start addresses.
        """
        profile: Profile = self.target.profile
        tabs: list[str] = []
        if self.store and self.restore_tabs:
            tabs = profile.tabs

        return tabs or profile.start_urls

    def save_start(
        self,
        proxy_check: ProxyCheck | None,
        headless: bool,
        browser_version: str,
    ):
        """
        Save the start and the proxy check of a saved profile.
        """
        if not self.store:
            return

        profile: Profile = self.target.profile
        if proxy_check:
            self.sticky.save_check(
                profile_id=profile.profile_id,
                proxy=self.target.proxy,
                check=proxy_check,
            )
        setup: ChromeSetup = ChromeSetup(self.settings)
        self.store.mark_started(
            profile_id=profile.profile_id,
            device_table=setup.determine_device_table(
                self.store.get_profile(profile.profile_id),
            ),
            headless=headless,
            has_proxy=bool(self.target.proxy),
        )
        self.started_at = utc_now()
        ProfileHistory(self.store).add_start(
            plan=self.plan,
            proxy_check=proxy_check,
            browser_version=browser_version,
            started_at=self.started_at,
        )

    def save_tabs(self, tabs: list[str]):
        """
        Save the open tabs of a saved profile with restore_tabs.
        """
        if not self.store or not self.restore_tabs or not tabs:
            return

        try:
            self.store.update_profile(
                profile_id=self.target.profile.profile_id,
                changes={'tabs': tabs},
            )

        except ProfileNotFoundError as error:
            logger.warning('Tabs not saved', error=str(error))

    def attach_humanize(self, context: object):
        """
        Let myuri drive the input of the context with the OS of the identity and the profile's hand.
        """
        if not HumanizeOptions.is_enabled(self.humanize):
            return

        platform: FingerprintPlatform = ChromeSetup.determine_platform(self.plan.profile)
        # A throwaway profile draws its seed at each start, `humanize={'seed': 7}` repeats one.
        is_seed_kept: bool = bool(self.store) or self.seed is not None
        attach_humanize(
            context=context,
            setting=self.humanize,
            os=platform.value,
            seed=self.plan.profile.seed if is_seed_kept else None,
            languages=[
                self.plan.display_language or 'en-US',
                *self.plan.languages,
            ],
            is_abs=self.plan.profile.browser is BrowserKind.ABS,
        )

    def cleanup(self):
        """
        Save the stop of a saved profile, delete the temporary folder of a throwaway one.
        """
        if self.started_at:
            ProfileHistory(self.store).add_stop(
                profile_id=self.target.profile.profile_id,
                started_at=self.started_at,
            )
            self.started_at = None
        if self.temp_path:
            MetalCache(self.temp_path).delete()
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

    async def _close(self):
        """
        Close the browser and clean up, also when the task of the script is cancelled again.
        """
        try:
            await Launcher.close(self.session)

        finally:
            self.cleanup()

    async def __aenter__(self) -> BrowserContext:
        self.resolve_target()
        try:
            if self.is_abs_asked():
                await self.fetch_abs()
            launcher: Launcher = Launcher(self.settings)
            target: LaunchTarget = await self.settle_session()
            self.session = await launcher.launch(
                profile=target.profile,
                user_data_dir=target.user_data_dir,
                proxy=target.proxy,
                last_geo=target.last_geo,
                headless=self.headless,
                cdp=self.cdp,
                extension_paths=target.extension_paths,
                real_focus=self.real_focus,
                keeps_ip=target.keeps_ip,
                allow_older_browser=self.allow_older_browser,
            )

        except BaseException:
            self.cleanup()
            raise

        self.plan = self.session.plan
        try:
            self._warn_about_browser(self.session.warnings)
            self._warn_about_device(self.plan)
            self.attach_humanize(self.session.context)
            self.save_start(
                proxy_check=self.session.proxy_check,
                headless=self.plan.headless,
                browser_version=self.session.browser_version,
            )
            if not self.temp_path:
                await launcher.keep_session_cookies(self.session)
            await launcher.open_pages(
                session=self.session,
                urls=self.determine_urls(),
            )

        except BaseException:
            await self._close()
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
            proxy=self.plan.reached_proxy,
        )

    async def __aexit__(self, *exc_info: object):
        try:
            if not self.session.closed.is_set():
                self.save_tabs(self.session.list_tabs())

        finally:
            await self._close()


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
        self.run(TunnelPool.close_all())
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
    process: ChromeProcess | None = None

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
            full_url: str = Launcher.complete_url(url)
            if index < len(blank_pages):
                page: SyncPage = blank_pages[index]
            else:
                page = self.context.new_page()
            self.failed_url_by_page[page] = full_url
            try:
                page.goto(full_url, wait_until='commit', timeout=30000.0)

            except SyncPlaywrightError as error:
                logger.warning('Failed to open a tab', url=full_url, error=str(error))
                continue

            self.failed_url_by_page.pop(page)

    def _prepare_plan(
        self,
        setup: ChromeSetup,
        target: LaunchTarget,
    ) -> LaunchPlan:
        """
        Check the proxy, start the relay and generate the plan in the loop thread.
        """
        if not self.allow_older_browser:
            setup.check_data_version(
                profile=target.profile,
                user_data_dir=target.user_data_dir,
            )
        route: ProxyRoute = self.loop_thread.run(
            Launcher(self.settings).open_route(
                profile=target.profile,
                proxy=target.proxy,
                last_geo=target.last_geo,
                keeps_ip=target.keeps_ip,
            ),
        )
        self.proxy_check = route.check
        self.relay = route.relay
        plan: LaunchPlan = setup.generate_plan(
            profile=target.profile,
            user_data_dir=target.user_data_dir,
            proxy=target.proxy,
            browser_proxy=route.browser_proxy,
            geo=route.check.geo if route.check else None,
            headless=self.headless is True,
            cdp=self.cdp,
            extension_paths=target.extension_paths,
            proxied_udp=route.proxied_udp,
            proxied_quic=route.proxied_quic,
            real_focus=self.real_focus,
            is_virtual=self.headless == 'virtual',
            local_proxy=route.local_proxy,
        )
        if self.headless == 'virtual':
            self.display = VirtualDisplay(setup.determine_virtual_screen(plan))
            self.loop_thread.run(self.display.start())
        DriverPatcher().install()
        plan = setup.add_headless_display(plan)
        self._warn_about_browser(setup.list_warnings(plan))
        self._warn_about_device(plan)

        return plan

    def _load_extensions(self, setup: ChromeSetup):
        """
        Load the unpacked extensions that the browser did not take from its switch.
        """
        if not self.plan.extension_paths:
            return

        browser: SyncBrowser = self.context.browser
        devtools: SyncCDPSession = browser.new_browser_cdp_session()
        try:
            listed: dict = devtools.send('Extensions.getExtensions')

        except SyncPlaywrightError as error:
            # Google Chrome before 149 answers 'Method not available.', its switch took them all.
            logger.warning('Extensions of the browser not listed', error=error.message)
            return

        missing_paths: list[str] = setup.list_missing_extensions(
            plan=self.plan,
            listed=listed,
        )
        error_by_path: dict[str, str] = {}
        for path in missing_paths:
            try:
                devtools.send('Extensions.loadUnpacked', {'path': path})

            except SyncPlaywrightError as error:
                error_by_path[path] = error.message

        devtools.detach()
        self._warn_about_browser(
            setup.generate_extension_warnings(error_by_path),
        )
        self.plan = setup.drop_extensions(
            plan=self.plan,
            failed_paths=list(error_by_path),
        )

    @staticmethod
    def _forget_own_pages(devtools: SyncCDPSession, url: str):
        """
        Leave only this address in the history of a tab.
        """
        # The driver hears of a new page before the browser has it. Until then Chrome answers 'Not
        # attached to an active page' or drops the history of the page that it still has.
        for _ in range(100):
            try:
                devtools.send('Page.resetNavigationHistory')
                history: dict[str, JsonValue] = devtools.send(
                    'Page.getNavigationHistory',
                )
                if ChromeSetup.is_alone_in_history(history=history, url=url):
                    return

            except SyncPlaywrightError as error:
                logger.debug('History of a tab not dropped', error=error.message)

            sleep(0.01)

        logger.debug('A tab of the app stays in the History menu')

    @staticmethod
    def _open_silent_new_tab(page: SyncPage, devtools: SyncCDPSession) -> bool:
        """
        Open the New Tab page without its scripts and return whether Chrome allows it.
        """
        # The New Tab page of Chrome asks 'https://www.google.com/async/ddljson' with its scripts.
        devtools.send('Emulation.setScriptExecutionDisabled', {'value': True})
        try:
            page.goto(NEW_TAB_URL, wait_until='commit')

        except SyncPlaywrightError as error:
            # Chrome under a company policy can answer 'net::ERR_BLOCKED_BY_ADMINISTRATOR'.
            logger.debug('New Tab page not opened', error=error.message)
            return False

        return True

    def _close_own_tab(self, page: SyncPage):
        """
        Close a tab of the app and leave it out of the closed tabs of the History menu.
        """
        devtools: SyncCDPSession = page.context.new_cdp_session(page)
        # Chrome records every closed tab but one that showed only the New Tab page.
        if self._open_silent_new_tab(page=page, devtools=devtools):
            self._forget_own_pages(devtools=devtools, url=NEW_TAB_URL)
        page.close()

    @staticmethod
    def _open_tab_behind(first_page: SyncPage) -> SyncPage:
        """
        Open a blank tab behind the first one.
        """
        context: SyncBrowserContext = first_page.context
        browser_devtools: SyncCDPSession = (
            context.browser.new_browser_cdp_session()
        )
        created: dict[str, str] = browser_devtools.send(
            'Target.createTarget',
            {'url': 'about:blank', 'background': True},
        )
        browser_devtools.detach()
        # An extension can open 'chrome-extension://<id>/welcome.html' or 'about:blank' meanwhile.
        others: set[SyncPage] = {first_page}
        deadline: float = monotonic() + 30.0
        while monotonic() < deadline:
            for page in set(context.pages) - others:
                try:
                    devtools: SyncCDPSession = context.new_cdp_session(page)
                    answer: dict = devtools.send('Target.getTargetInfo')
                    devtools.detach()

                except SyncPlaywrightError as error:
                    # 'Target page, context or browser has been closed': an extension closes it.
                    logger.debug('A tab closes at the start', error=error.message)
                    continue

                if answer['targetInfo']['targetId'] == created['targetId']:
                    return page

                others.add(page)

            first_page.wait_for_timeout(10)

        raise SyncPlaywrightError('Chrome does not open a tab')

    def _replace_first_tab(self):
        """
        Open a blank tab in place of the first one, with the cursor in the address bar.
        """
        first_page: SyncPage = self.context.pages[0]
        page: SyncPage = self._open_tab_behind(first_page)
        devtools: SyncCDPSession = self.context.new_cdp_session(page)
        # Chrome puts the cursor in the address bar of a tab that has the New Tab page when it
        # comes to the front. With another page a typed address goes into that page and is lost.
        if not self._open_silent_new_tab(page=page, devtools=devtools):
            # Its 'chrome-error://chromewebdata/' has no about:blank before it to go back to.
            page.close()
            self.context.new_page()
            self._close_own_tab(first_page)
            return

        self._close_own_tab(first_page)
        # page.goto('about:blank') makes a page of the public network: Chrome answers its requests
        # to localhost with 'InsecureLocalNetwork'. The first page of a tab has no such limit.
        page.go_back(wait_until='commit')
        self._forget_own_pages(devtools=devtools, url='about:blank')
        devtools.detach()

    def _keep_session_cookies(self):
        """
        Turn on 'Continue where you left off' in Chrome, once for a profile.
        """
        try:
            page: SyncPage = self.context.new_page()
            page.goto(STARTUP_SETTING_URL)
            page.evaluate(STARTUP_SETTING_SCRIPT, isolated_context=False)
            self._close_own_tab(page)

        except SyncPlaywrightError as error:
            logger.warning('Startup setting of Chrome not changed', error=str(error))

    def _close_context(self):
        """
        Close the browser, logging the error of a browser that is gone already.
        """
        try:
            self.context.close()

        except Exception as error:
            # Ctrl+C kills the driver too, a dead driver raises Exception('Connection closed …').
            logger.warning('Browser closed with an error', error=str(error))

        # The driver kills a Chrome that quits by itself and still writes its cookies.
        self.loop_thread.run(self.process.wait_exit())

    def _stop_helpers(self):
        """
        Stop patchright, the relay and the loop thread.
        """
        try:
            if self.playwright:
                self.playwright.stop()

        except Exception as error:
            logger.warning('Driver stopped with an error', error=str(error))

        if self.relay:
            self.loop_thread.run(self.relay.stop())
        if self.display:
            self.display.stop()
        self.loop_thread.stop()
        self.cleanup()

    def _fetch_abs_here(self):
        """
        Download abs in a loop thread of its own.
        """
        loop_thread: LoopThread = LoopThread()
        loop_thread.start()
        try:
            loop_thread.run(self.fetch_abs())

        finally:
            loop_thread.stop()

    def __enter__(self) -> SyncBrowserContext:
        target: LaunchTarget = self.resolve_target()
        try:
            if self.is_abs_asked():
                self._fetch_abs_here()
            setup: ChromeSetup = ChromeSetup(self.settings)
            missing: str | None = setup.check_browser(target.profile.browser)
            if missing:
                raise BrowserUnavailableError(missing)

            setup.check_identity(target.profile)

        except BaseException:
            self.cleanup()
            raise

        self.loop_thread = LoopThread()
        self.loop_thread.start()
        try:
            target = self.loop_thread.run(self.settle_session())
            self.plan = self._prepare_plan(setup=setup, target=target)
            ChromeProcess(self.plan.user_data_dir).take_over_lock(
                profile_name=target.profile.name,
            )
            setup.write_preferences(self.plan)
            setup.write_fingerprint(self.plan)
            setup.forget_windows(self.plan)
            setup.take_over_cookies(self.plan)
            options: LaunchOptions = setup.generate_options(self.plan)
            if self.display:
                options['env']['DISPLAY'] = self.display.name
            self.playwright = sync_playwright().start()
            browser_type: SyncBrowserType = self.playwright.chromium
            self.context = browser_type.launch_persistent_context(**options)
            self.process = ChromeProcess(self.plan.user_data_dir)
            if setup.has_switch_bar(self.plan):
                # Chrome shows the bar in this tab only, where it takes 56 px from the pages.
                self._replace_first_tab()
            DialogGuard(
                context=self.context,
                waits_for_person=False,
                has_cdp=self.plan.cdp,
            ).attach()
            has_real_focus: bool = options['focus_control']
            FocusGuard.attach(
                context=self.context,
                has_real_focus=has_real_focus,
            )
            if has_real_focus:
                # Headless Chrome gives the tab of its start no focus: document.hasFocus() is false.
                for page in self.context.pages[:1]:
                    page.bring_to_front()
            if setup.is_identity_enabled(self.plan.profile):
                PageWorldGuard.attach(self.context)

        except SyncPlaywrightError as error:
            self._stop_helpers()
            if setup.is_browser_missing(error):
                raise BrowserUnavailableError(CHROMIUM_MISSING_HINT) from error

            if setup.is_sandbox_refused(error):
                sandbox_hint: str = setup.determine_sandbox_hint(
                    self.plan.profile.browser,
                )
                raise SyncPlaywrightError(sandbox_hint) from error

            library_problem: str | None = setup.find_library_problem(error)
            if library_problem:
                raise BrowserUnavailableError(library_problem) from error

            identity_problem: str | None = setup.find_identity_problem(error)
            if identity_problem:
                raise FingerprintConfigError(identity_problem) from error

            raise

        except BaseException as error:
            self._stop_helpers()
            if setup.is_driver_dead(error):
                raise SyncPlaywrightError(DRIVER_ENDED_HINT) from error

            raise

        try:
            self._load_extensions(setup)
            self.attach_humanize(self.context)
            chrome_version: str = self.context.browser.version
            self.save_start(
                proxy_check=self.proxy_check,
                headless=self.plan.headless,
                browser_version=self.plan.abs_build or chrome_version,
            )
            is_setting_needed: bool = setup.is_startup_setting_needed(
                self.plan.user_data_dir,
            )
            if is_setting_needed and not self.temp_path:
                self._keep_session_cookies()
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
            proxy=self.plan.reached_proxy,
        )

    def __exit__(self, *exc_info: object):
        try:
            tabs: list[str] = Launcher.list_tabs(
                pages=self.context.pages,
                failed_url_by_page=self.failed_url_by_page,
            )
            self.save_tabs(tabs)

        finally:
            self._close_context()
            self._stop_helpers()
