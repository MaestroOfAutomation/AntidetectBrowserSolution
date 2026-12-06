import json
import os
import random
import re
import shutil
import sys
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

import patchright
from loguru import logger
from patchright._impl._driver import compute_driver_executable
from pydantic import JsonValue

from antidetect.abs_install import AbsInstallation
from antidetect.constants import (
    ABS_MISSING_HINT,
    ABS_PATHS_BY_PLATFORM,
    ABS_PROXY_VERSION,
    ABS_REMOVED_DEFAULT_ARGS,
    ABS_SOCKS5_PROXY_ENV,
    ABS_WEBRTC_IP_ENV,
    BROWSERS_DIR,
    BROWSERS_PATH_ENV,
    CHROME_PATHS_BY_PLATFORM,
    CHROMIUM_MISSING_HINT,
    FINGERPRINT_FILE,
    FINGERPRINT_KEYS,
    FINGERPRINT_PLATFORM_BY_SYSTEM,
    INSTALLATION_MARKER_FILE,
    LEAN_ARGS,
    LEAN_FIRST_START_ARGS,
    MISSING_EXECUTABLE_TEXT,
    NO_SANDBOX_ENV,
    PATCHRIGHT_FEATURES_END,
    PATCHRIGHT_FEATURES_START,
    REMOVED_DEFAULT_ARGS,
    SEED_OFF_VALUES,
    SOCKS_RESOLVER_RULES_ARG,
    TASKBAR_HEIGHT_BY_PLATFORM,
    WEBRTC_PROXY_ONLY_POLICY,
    WINDOW_SIZES,
)
from antidetect.device import DeviceCatalog
from antidetect.geo import GeoLocator
from antidetect.store import Store
from antidetect.structures import (
    AbsBuild,
    BrowserKind,
    DevicePreset,
    FingerprintPlatform,
    GeoInfo,
    LaunchOptions,
    LaunchPlan,
    Profile,
    Proxy,
    Settings,
    WebRtcPolicy,
)


class BrowserUnavailableError(RuntimeError):
    """
    Browser of the profile is not installed.
    """


class FingerprintConfigError(ValueError):
    """
    Fingerprint config of a profile has a key that abs does not know.
    """


class ChromeSetup:
    """
    Chrome switches, preferences and launch options of a profile.
    """

    def __init__(self, settings: Settings):
        self.settings: Settings = settings

    @staticmethod
    @lru_cache(maxsize=1)
    def determine_default_disable_features() -> str | None:
        """
        Return the --disable-features switch that patchright adds to every launch.
        """
        bundle_path: Path = Path(patchright.__file__).parent / 'driver/package/lib/coreBundle.js'
        bundle: str = bundle_path.read_text(encoding='utf-8')
        start: int = bundle.find(PATCHRIGHT_FEATURES_START)
        end: int = bundle.find(PATCHRIGHT_FEATURES_END, start)
        if start < 0 or end < 0:
            return None

        # '// See https://github.com/...\n      "HttpsUpgrades",' -> 'HttpsUpgrades'
        features_block: str = re.sub(r'//[^\n]*', '', bundle[start:end])
        features: list[str] = [
            feature
            for feature in re.findall(r'"([A-Za-z0-9_]+)"', features_block)
            if feature != 'MediaRouter'
        ]

        return f'--disable-features={",".join(features)}'

    @staticmethod
    def is_sandbox_allowed() -> bool:
        """
        Check if Chrome may keep its sandbox.
        """
        if os.environ.get(NO_SANDBOX_ENV) == '1':
            return False

        return not (sys.platform.startswith('linux') and os.geteuid() == 0)

    @staticmethod
    def is_webrtc_restricted(plan: LaunchPlan) -> bool:
        """
        Check if WebRTC must gather no candidates: abs sends its UDP through a SOCKS5 proxy that
        carries it, other browsers would send it past the proxy.
        """
        if plan.profile.webrtc is WebRtcPolicy.DISABLED:
            return True

        return (
            plan.profile.webrtc is WebRtcPolicy.PROXY_ONLY
            and bool(plan.browser_proxy)
            and not plan.proxied_udp
        )

    def has_proxied_webrtc(self, browser: BrowserKind) -> bool:
        """
        Check if the abs of a launch logs in to a SOCKS5 proxy and sends WebRTC through it.
        """
        if browser is not BrowserKind.ABS or self.settings.abs_path:
            return False

        installation: AbsInstallation = AbsInstallation()
        build: AbsBuild | None = installation.find_newest_build()
        if not build:
            return False

        version: tuple[int, ...] | None = installation.parse_version(build.version)

        return bool(version and version >= ABS_PROXY_VERSION)

    def is_proxy_native(self, browser: BrowserKind, proxy: Proxy | None) -> bool:
        """
        Check if the browser takes the proxy as it is, its login too: abs with a SOCKS5 proxy.
        """
        return bool(proxy and proxy.scheme == 'socks5' and self.has_proxied_webrtc(browser))

    @staticmethod
    def is_identity_enabled(profile: Profile) -> bool:
        """
        Check if abs takes the identity of a profile: without a seed it ignores every key.
        """
        if profile.browser is not BrowserKind.ABS:
            return False

        seed: JsonValue = profile.fingerprint_config.get('seed', profile.seed)
        if seed is None:
            return False

        return str(seed).lower() not in SEED_OFF_VALUES

    def is_test_type_needed(self, plan: LaunchPlan) -> bool:
        """
        Check if a window needs --test-type to hide the bar about unsupported switches.
        """
        if plan.headless:
            return False

        return not self.is_identity_enabled(plan.profile) or not self.is_sandbox_allowed()

    def find_chrome_path(self) -> str | None:
        """
        Return the path of the installed Google Chrome.
        """
        if self.settings.chrome_path:
            return self.settings.chrome_path

        for candidate in CHROME_PATHS_BY_PLATFORM.get(sys.platform, ()):
            chrome_path: str = os.path.expandvars(candidate)
            if Path(chrome_path).exists():
                return chrome_path

        return shutil.which('google-chrome') or shutil.which('google-chrome-stable')

    def find_abs_path(self) -> str | None:
        """
        Return the path of abs: the one of the settings, the downloaded build or an installed app.
        """
        installation: AbsInstallation = AbsInstallation()
        if self.settings.abs_path:
            settings_path: Path = Path(self.settings.abs_path).expanduser()
            binary_path: Path | None = installation.find_binary(settings_path)

            return str(binary_path or settings_path)

        build: AbsBuild | None = installation.find_newest_build()
        if build:
            return str(build.binary_path)

        for candidate in ABS_PATHS_BY_PLATFORM.get(sys.platform, ()):
            abs_path: Path = Path(candidate).expanduser()
            if abs_path.exists():
                return str(abs_path)

        return None

    def determine_default_browser(self) -> BrowserKind:
        """
        Return Google Chrome when it is installed, else Chromium.
        """
        if self.find_chrome_path():
            return BrowserKind.CHROME

        return BrowserKind.CHROMIUM

    @staticmethod
    def determine_browsers_path() -> Path:
        """
        Return the folder where the patchright driver keeps downloaded browsers.
        """
        env_path: str | None = os.environ.get(BROWSERS_PATH_ENV)
        if env_path == '0':
            return Path(patchright.__file__).parent / 'driver/package/.local-browsers'

        if env_path:
            return Path(env_path).expanduser()

        if sys.platform == 'win32':
            local_path: str = os.environ.get('LOCALAPPDATA') or str(
                Path.home() / 'AppData' / 'Local',
            )
            return Path(local_path) / BROWSERS_DIR

        if sys.platform == 'darwin':
            return Path.home() / 'Library' / 'Caches' / BROWSERS_DIR

        cache_path: str = os.environ.get('XDG_CACHE_HOME') or str(Path.home() / '.cache')

        return Path(cache_path) / BROWSERS_DIR

    @staticmethod
    @lru_cache(maxsize=1)
    def determine_chromium_revision() -> str:
        """
        Return the Chromium revision of this patchright: browsers.json -> '1248'.
        """
        package_path: Path = Path(patchright.__file__).parent / 'driver/package'
        browsers_file: Path = package_path / 'browsers.json'
        payload: dict = json.loads(browsers_file.read_text(encoding='utf-8'))

        return next(
            browser['revision']
            for browser in payload['browsers']
            if browser['name'] == 'chromium'
        )

    def is_chromium_ready(self) -> bool:
        """
        Check if the driver finished the download of the Chromium of this patchright.
        """
        revision: str = self.determine_chromium_revision()
        chromium_path: Path = self.determine_browsers_path() / f'chromium-{revision}'

        return (chromium_path / INSTALLATION_MARKER_FILE).exists()

    @staticmethod
    def generate_install_command() -> list[str]:
        """
        Return the driver command that downloads Chromium without the old headless shell.
        """
        node_path, cli_path = compute_driver_executable()

        return [node_path, cli_path, 'install', '--no-shell', 'chromium']

    def check_browser(self, browser: BrowserKind) -> str | None:
        """
        Return why the browser cannot start, None when it can.
        """
        if browser is BrowserKind.CHROME and not self.find_chrome_path():
            return 'Google Chrome is not installed: install it or set its path in Settings'

        if browser is BrowserKind.CHROMIUM and not self.is_chromium_ready():
            return CHROMIUM_MISSING_HINT

        if browser is not BrowserKind.ABS:
            return None

        abs_path: str | None = self.find_abs_path()
        if abs_path and Path(abs_path).is_file():
            return None

        if self.settings.abs_path:
            return f'No abs at {self.settings.abs_path}: fix its path in Settings'

        return ABS_MISSING_HINT

    @staticmethod
    def is_browser_missing(error: Exception) -> bool:
        """
        Check if a launch error of patchright says its Chromium is not downloaded.
        """
        return MISSING_EXECUTABLE_TEXT in str(error)

    @staticmethod
    def parse_fingerprint_config(config: dict[str, JsonValue]) -> dict[str, JsonValue]:
        """
        Return the keys as abs takes them: {'Fingerprint-Device-Memory': 8} -> {'device_memory': 8}.
        """
        parsed_config: dict[str, JsonValue] = {}
        for key, value in config.items():
            name: str = key.lower().replace('-', '_').removeprefix('fingerprint_')
            if name not in FINGERPRINT_KEYS:
                raise FingerprintConfigError(f'abs has no fingerprint key "{key}"')

            parsed_config[name] = value

        return parsed_config

    @staticmethod
    def determine_platform(profile: Profile) -> FingerprintPlatform:
        """
        Return the OS of the identity: the profile's own, else the one of this computer.
        """
        if profile.fingerprint_platform:
            return profile.fingerprint_platform

        return FINGERPRINT_PLATFORM_BY_SYSTEM.get(sys.platform, FingerprintPlatform.WINDOWS)

    @staticmethod
    def determine_foreign_platform(profile: Profile) -> FingerprintPlatform | None:
        """
        Return the OS of the identity of abs when it is not the one of this computer.
        """
        if profile.browser is not BrowserKind.ABS:
            return None
        platform: FingerprintPlatform | None = profile.fingerprint_platform
        if platform is FINGERPRINT_PLATFORM_BY_SYSTEM.get(sys.platform):
            return None

        return platform

    def determine_screen(self, profile: Profile) -> tuple[int, int] | None:
        """
        Return the screen that abs claims instead of the real one, None when it shows the real one.
        """
        if profile.browser is not BrowserKind.ABS:
            return None
        width: JsonValue = profile.fingerprint_config.get('screen_width')
        height: JsonValue = profile.fingerprint_config.get('screen_height')
        if isinstance(width, int) and isinstance(height, int):
            return width, height
        platform: FingerprintPlatform | None = self.determine_foreign_platform(profile)
        if not platform:
            return None
        device: DevicePreset = DeviceCatalog().determine_device(profile=profile, platform=platform)

        return device.screen_width, device.screen_height

    def determine_window(
        self,
        profile: Profile,
        user_data_dir: Path,
        headless: bool,
        screen: tuple[int, int] | None,
    ) -> tuple[int, int] | None:
        """
        Return the window size: the profile's own, one inside a claimed screen, a seeded one on
        the first start, else none.
        """
        if profile.window_width and profile.window_height:
            return profile.window_width, profile.window_height

        # A page compares the window with the screen: outerWidth > screen.width gives a fake away.
        if screen:
            taskbar_height: int = TASKBAR_HEIGHT_BY_PLATFORM[self.determine_platform(profile)]
            configured_height: JsonValue = profile.fingerprint_config.get('taskbar_height')
            if isinstance(configured_height, int):
                taskbar_height = configured_height
            available_height: int = screen[1] - taskbar_height
            fitting_sizes: list[tuple[int, int]] = [
                size
                for size in WINDOW_SIZES
                if size[0] <= screen[0] and size[1] <= available_height
            ]
            if not fitting_sizes:
                return screen[0], available_height

            return random.Random(profile.seed).choice(fitting_sizes)

        is_first_start: bool = not (user_data_dir / 'Local State').exists()
        if not is_first_start and not headless:
            return None

        return random.Random(profile.seed).choice(WINDOW_SIZES)

    def generate_plan(
        self,
        profile: Profile,
        user_data_dir: Path,
        proxy: Proxy | None,
        browser_proxy: str | None,
        geo: GeoInfo | None,
        headless: bool,
        cdp: bool,
        extension_paths: list[str],
        proxied_udp: bool = False,
        real_focus: bool | None = None,
    ) -> LaunchPlan:
        """
        Generate the plan of one launch from the profile and the location of its exit IP.
        proxied_udp: abs sends the UDP of WebRTC through the SOCKS5 proxy, which carries it.
        real_focus: no focus emulation, see antidetect/focus.py. None: without a window or CDP.
        """
        languages: list[str] = []
        if profile.language or geo:
            languages = GeoLocator.determine_languages(
                country_code=geo.country_code if geo else None,
                language=profile.language,
            )
        geolocation: tuple[float, float] | None = None
        is_located: bool = (
            profile.geolocation
            and geo is not None
            and geo.latitude is not None
            and geo.longitude is not None
        )
        if is_located:
            geolocation = (geo.latitude, geo.longitude)

        screen: tuple[int, int] | None = self.determine_screen(profile)
        window: tuple[int, int] | None = self.determine_window(
            profile=profile,
            user_data_dir=user_data_dir,
            headless=headless,
            screen=screen,
        )
        webrtc_ip: str | None = None
        if profile.webrtc is WebRtcPolicy.PROXY_ONLY and browser_proxy and geo:
            webrtc_ip = geo.ip

        return LaunchPlan(
            profile=profile,
            settings=self.settings,
            user_data_dir=user_data_dir,
            proxy=proxy,
            browser_proxy=browser_proxy,
            timezone=profile.timezone or (geo.timezone if geo else None),
            languages=languages,
            geolocation=geolocation,
            webrtc_ip=webrtc_ip,
            exit_ip=geo.ip if geo and browser_proxy else None,
            proxied_udp=proxied_udp,
            # Clients of a CDP port drive tabs without the turns of patchright: they keep focus
            # emulation unless asked.
            real_focus=headless and not (cdp or profile.cdp) if real_focus is None else real_focus,
            screen=screen,
            window=window,
            headless=headless,
            cdp=cdp or profile.cdp,
            extension_paths=extension_paths if profile.extensions else [],
        )

    def generate_args(self, plan: LaunchPlan) -> list[str]:
        """
        Generate Chrome switches of a launch.
        """
        args: list[str] = []
        if plan.window:
            args.append(f'--window-size={plan.window[0]},{plan.window[1]}')
        # Chrome on macOS takes the UI language from the system and ignores --lang.
        if plan.languages and sys.platform != 'darwin':
            args.append(f'--lang={plan.languages[0]}')
        if plan.cdp:
            args.append('--remote-debugging-port=0')
        # Chrome hides its bar about unsupported switches with --test-type: patchright passes
        # --disable-blink-features=AutomationControlled and --no-sandbox, both raise it.
        if self.is_test_type_needed(plan):
            args.append('--test-type')
        if plan.extension_paths:
            joined_paths: str = ','.join(plan.extension_paths)
            args += [
                f'--disable-extensions-except={joined_paths}',
                f'--load-extension={joined_paths}',
            ]
        # Google Chrome 158 ignores --load-extension. --disable-extensions-except loads the folders
        # once this feature is off.
        if plan.extension_paths and plan.profile.browser is BrowserKind.CHROME:
            args.append('--disable-features=DisableDisableExtensionsExceptCommandLineSwitch')
        if plan.profile.browser is BrowserKind.ABS:
            fingerprint_path: Path = plan.user_data_dir / FINGERPRINT_FILE
            args.append(f'--fingerprint-config={fingerprint_path}')
        # Chromium 158 turns Manifest V2 off, abs takes them back with this switch.
        if plan.extension_paths and plan.profile.browser is BrowserKind.ABS:
            args.append('--allow-legacy-extension-manifests')
        if plan.profile.lean:
            args += LEAN_ARGS
        if plan.profile.lean and not (plan.user_data_dir / 'Local State').exists():
            args += LEAN_FIRST_START_ARGS

        return args

    def generate_fingerprint(self, plan: LaunchPlan) -> dict[str, JsonValue]:
        """
        Generate the identity of abs: seed, OS and device of the profile, location of the exit IP,
        then the own keys of the profile.
        """
        fingerprint: dict[str, JsonValue] = {'seed': plan.profile.seed}
        if plan.profile.fingerprint_platform:
            fingerprint['platform'] = plan.profile.fingerprint_platform.value
        platform: FingerprintPlatform | None = self.determine_foreign_platform(plan.profile)
        if platform:
            device_keys: dict[str, JsonValue] = DeviceCatalog().generate_device_keys(
                profile=plan.profile,
                platform=platform,
            )
            fingerprint.update(device_keys)
        if plan.screen:
            fingerprint['screen_width'] = plan.screen[0]
            fingerprint['screen_height'] = plan.screen[1]
        if plan.timezone:
            fingerprint['timezone'] = plan.timezone
        if plan.languages:
            fingerprint['locale'] = ','.join(plan.languages)
        if plan.geolocation:
            fingerprint['geolocation'] = f'{plan.geolocation[0]},{plan.geolocation[1]}'
        if plan.webrtc_ip:
            fingerprint['webrtc_ip'] = plan.webrtc_ip
        # abs skips a null key: {"webrtc_ip": null} leaves WebRTC without candidates again.
        fingerprint.update(plan.profile.fingerprint_config)

        return fingerprint

    def generate_env(self, plan: LaunchPlan) -> dict[str, str]:
        """
        Generate the environment: TZ sets the timezone of every Chrome process except on Windows.
        abs gets the login of its SOCKS5 proxy and the exit IP for WebRTC, off the command line.
        """
        env: dict[str, str] = dict(os.environ)
        env.pop(ABS_SOCKS5_PROXY_ENV, None)
        env.pop(ABS_WEBRTC_IP_ENV, None)
        if plan.timezone and sys.platform != 'win32':
            env['TZ'] = plan.timezone
        if plan.profile.browser is not BrowserKind.ABS or not plan.proxy:
            return env

        is_relayed: bool = plan.browser_proxy != plan.proxy.server
        if plan.proxy.has_auth and not is_relayed:
            env[ABS_SOCKS5_PROXY_ENV] = plan.proxy.url
        if plan.exit_ip:
            env[ABS_WEBRTC_IP_ENV] = plan.exit_ip

        return env

    def write_preferences(self, plan: LaunchPlan):
        """
        Write languages and the WebRTC policy into Default/Preferences the way Chrome keeps them.
        """
        preferences_path: Path = plan.user_data_dir / 'Default' / 'Preferences'
        preferences: dict = {}
        if preferences_path.exists():
            try:
                preferences = json.loads(preferences_path.read_text(encoding='utf-8'))

            except ValueError:
                # Chrome itself starts over with defaults when its Preferences file is broken.
                logger.warning('Broken Chrome preferences replaced', path=str(preferences_path))
        if plan.languages:
            intl_preferences: dict = preferences.setdefault('intl', {})
            intl_preferences['accept_languages'] = ','.join(plan.languages)
            intl_preferences['selected_languages'] = ','.join(plan.languages)
        # Chrome 158 ignores --force-webrtc-ip-handling-policy, only this preference sets it.
        webrtc_preferences: dict = preferences.setdefault('webrtc', {})
        if self.is_webrtc_restricted(plan):
            webrtc_preferences['ip_handling_policy'] = WEBRTC_PROXY_ONLY_POLICY
            webrtc_preferences['multiple_routes_enabled'] = False
            webrtc_preferences['nonproxied_udp_enabled'] = False
        else:
            webrtc_preferences['ip_handling_policy'] = 'default'
            webrtc_preferences.pop('multiple_routes_enabled', None)
            webrtc_preferences.pop('nonproxied_udp_enabled', None)
        # Without a clean exit Chrome greets the next start with "Restore pages?".
        profile_preferences: dict = preferences.setdefault('profile', {})
        profile_preferences['exit_type'] = 'Normal'
        profile_preferences['exited_cleanly'] = True
        Store.write_atomic(path=preferences_path, text=json.dumps(preferences))

    def write_fingerprint(self, plan: LaunchPlan):
        """
        Write the identity file that abs reads at its start.
        """
        if plan.profile.browser is not BrowserKind.ABS:
            return

        Store.write_atomic(
            path=plan.user_data_dir / FINGERPRINT_FILE,
            text=json.dumps(self.generate_fingerprint(plan), indent=2),
        )

    def determine_executable(self, browser: BrowserKind) -> str | None:
        """
        Return the binary to start, None for the channel or the bundled Chromium of patchright.
        """
        if browser is BrowserKind.ABS:
            return self.find_abs_path()

        if browser is BrowserKind.CHROME:
            return self.settings.chrome_path

        return None

    def generate_options(self, plan: LaunchPlan) -> LaunchOptions:
        """
        Generate keyword arguments of launch_persistent_context for a plan.
        """
        removed_args: list[str] = list(REMOVED_DEFAULT_ARGS)
        disable_features: str | None = self.determine_default_disable_features()
        if disable_features:
            removed_args.append(disable_features)
        if self.is_identity_enabled(plan.profile):
            removed_args += ABS_REMOVED_DEFAULT_ARGS
        if plan.browser_proxy and urlsplit(plan.browser_proxy).scheme == 'socks5':
            host: str = urlsplit(plan.browser_proxy).hostname or ''
            if ':' in host:
                host = f'[{host}]'
            removed_args.append(SOCKS_RESOLVER_RULES_ARG.format(host=host))
        options: LaunchOptions = LaunchOptions(
            user_data_dir=str(plan.user_data_dir),
            headless=plan.headless,
            no_viewport=True,
            args=self.generate_args(plan),
            env=self.generate_env(plan),
            ignore_default_args=removed_args,
            chromium_sandbox=self.is_sandbox_allowed(),
            # Real focus: a background tab is hidden and one tab has focus, see antidetect/focus.py.
            focus_control=plan.real_focus,
        )
        executable: str | None = self.determine_executable(plan.profile.browser)
        if executable:
            options['executable_path'] = executable
        elif plan.profile.browser is BrowserKind.CHROME:
            options['channel'] = 'chrome'
        elif plan.profile.browser is BrowserKind.CHROMIUM:
            # Headless Chromium without a channel is chrome-headless-shell, the old headless mode.
            options['channel'] = 'chromium'
        if plan.browser_proxy:
            options['proxy'] = {'server': plan.browser_proxy}
        # Windows Chrome ignores TZ: the timezone goes through CDP emulation there. abs takes the
        # timezone and the position from its identity file.
        is_abs: bool = plan.profile.browser is BrowserKind.ABS
        if plan.timezone and sys.platform == 'win32' and not is_abs:
            options['timezone_id'] = plan.timezone
        if plan.geolocation and not is_abs:
            options['geolocation'] = {
                'latitude': plan.geolocation[0],
                'longitude': plan.geolocation[1],
            }

        return options
