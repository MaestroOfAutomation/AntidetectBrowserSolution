import json
import os
import random
import re
import shutil
import sys
from functools import lru_cache
from pathlib import Path

import patchright
from loguru import logger
from patchright._impl._driver import compute_driver_executable

from antidetect.constants import (
    BROWSERS_DIR,
    BROWSERS_PATH_ENV,
    CHROME_PATHS_BY_PLATFORM,
    CHROMIUM_MISSING_HINT,
    INSTALLATION_MARKER_FILE,
    MISSING_EXECUTABLE_TEXT,
    NO_SANDBOX_ENV,
    PATCHRIGHT_FEATURES_END,
    PATCHRIGHT_FEATURES_START,
    REMOVED_DEFAULT_ARGS,
    WEBRTC_PROXY_ONLY_POLICY,
    WINDOW_SIZES,
)
from antidetect.geo import GeoLocator
from antidetect.store import Store
from antidetect.structures import (
    BrowserKind,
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
        Check if WebRTC must use the proxy only.
        """
        if plan.profile.webrtc is WebRtcPolicy.DISABLED:
            return True

        return plan.profile.webrtc is WebRtcPolicy.PROXY_ONLY and bool(
            plan.browser_proxy,
        )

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

        return None

    @staticmethod
    def is_browser_missing(error: Exception) -> bool:
        """
        Check if a launch error of patchright says its Chromium is not downloaded.
        """
        return MISSING_EXECUTABLE_TEXT in str(error)

    def determine_window(
        self,
        profile: Profile,
        user_data_dir: Path,
        headless: bool,
    ) -> tuple[int, int] | None:
        """
        Return the window size: the profile's own, a seeded one on the first start, else none.
        """
        if profile.window_width and profile.window_height:
            return profile.window_width, profile.window_height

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
    ) -> LaunchPlan:
        """
        Generate the plan of one launch from the profile and the location of its exit IP.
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

        window: tuple[int, int] | None = self.determine_window(
            profile=profile,
            user_data_dir=user_data_dir,
            headless=headless,
        )

        return LaunchPlan(
            profile=profile,
            settings=self.settings,
            user_data_dir=user_data_dir,
            proxy=proxy,
            browser_proxy=browser_proxy,
            timezone=profile.timezone or (geo.timezone if geo else None),
            languages=languages,
            geolocation=geolocation,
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
        if not plan.headless:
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

        return args

    @staticmethod
    def generate_env(plan: LaunchPlan) -> dict[str, str]:
        """
        Generate the environment: TZ sets the timezone of every Chrome process except on Windows.
        """
        env: dict[str, str] = dict(os.environ)
        if plan.timezone and sys.platform != 'win32':
            env['TZ'] = plan.timezone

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

    def determine_executable(self, browser: BrowserKind) -> str | None:
        """
        Return the binary to start, None for the channel or the bundled Chromium of patchright.
        """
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
        options: LaunchOptions = LaunchOptions(
            user_data_dir=str(plan.user_data_dir),
            headless=plan.headless,
            no_viewport=True,
            args=self.generate_args(plan),
            env=self.generate_env(plan),
            ignore_default_args=removed_args,
            chromium_sandbox=self.is_sandbox_allowed(),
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
        # Windows Chrome ignores TZ: the timezone goes through CDP emulation there.
        if plan.timezone and sys.platform == 'win32':
            options['timezone_id'] = plan.timezone
        if plan.geolocation:
            options['geolocation'] = {
                'latitude': plan.geolocation[0],
                'longitude': plan.geolocation[1],
            }

        return options
