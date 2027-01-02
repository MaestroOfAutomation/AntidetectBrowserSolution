import asyncio
import json
import os
import plistlib
import random
import re
import shutil
import socket
import subprocess
import sys
from functools import lru_cache, partial
from pathlib import Path
from time import monotonic, sleep, time, time_ns
from typing import BinaryIO
from urllib.parse import urlsplit

import patchright
from loguru import logger
from patchright._impl._driver import compute_driver_executable
from pydantic import JsonValue

from antidetect.abs_install import AbsInstallation
from antidetect.constants import (
    ABS_BUNDLE_ID,
    ABS_FEATURES_VERSION,
    ABS_FONTS_VERSION,
    ABS_HOME_WEBRTC_VERSION,
    ABS_IDENTITY_VERSION,
    ABS_MISSING_HINT,
    ABS_NO_BUILD_HINT,
    ABS_PATHS_BY_PLATFORM,
    ABS_PROTECTED_VIDEO_VERSION,
    ABS_PROXY_VERSION,
    ABS_QUIC_PROXY_ENV,
    ABS_QUIC_VERSION,
    ABS_REMOVED_DEFAULT_ARGS,
    ABS_SANDBOX_HINT,
    ABS_SOCKS5_PROXY_ENV,
    ABS_VERSION_BY_REVISION,
    ABS_WEBRTC_IP_ENV,
    AI_MODEL_AUDIO_FEATURE,
    AI_MODEL_AUDIO_GPU_PATTERN,
    AI_MODEL_CLASS_ARG,
    AI_MODEL_CPU_AUDIO_FEATURE,
    AXES_TABLE,
    BROWSER_SHORT_TITLE_BY_KIND,
    BROWSERS_DIR,
    BROWSERS_PATH_ENV,
    CHROME_EPOCH_OFFSET_US,
    CHROME_LOCK_FILE,
    CHROME_PATHS_BY_PLATFORM,
    CHROMIUM_MISSING_HINT,
    CLEAN_EXIT_FILE,
    CLEAN_EXIT_KEY,
    CLIENT_HINTS_ENV,
    CONTAINER_HOST_PATTERN,
    CONTAINER_MARK_PATHS,
    CONTENT_SETTING_ALLOW,
    COUNTRY_ARG,
    CPU_TIER_PREFERENCE,
    DATABASE_LOCKS_PATTERN,
    DEVTOOLS_EXTENSION_FLAG,
    DNS_UPGRADE_FEATURE,
    DRIVER_ENDED_TEXT,
    DRIVER_FEATURE,
    EDITING_ARG_BY_PLATFORM,
    EXTENSION_COMMANDS_VERSION,
    EXTENSION_FAILED_WARNING,
    EXTENSION_SWITCH_BY_BROWSER,
    EXTENSION_WARNING_BY_PERMISSION,
    EXTENSIONS_EXCEPT_FEATURE,
    FIELD_TRIALS,
    FILE_PAGE_PATTERNS,
    FINGERPRINT_FILE,
    FINGERPRINT_KEYS,
    FINGERPRINT_PLATFORM_BY_SYSTEM,
    FINGERPRINT_PLATFORM_NAMES,
    FOLDER_KEY_MAJOR_VERSION,
    GNOME_BAR_HEIGHT,
    HEADLESS_ABS_WARNING,
    HEADLESS_TRACE_ABS_WARNING,
    HEADLESS_TRACE_WARNING,
    HEADLESS_WARNING,
    HINTING_FEATURE,
    HOST_DEVICE,
    IDENTITY_PROBLEM_TEXT,
    IDENTITY_REFUSED_PATTERN,
    INSTALLATION_MARKER_FILE,
    LEAN_ARGS,
    LEAN_FIRST_START_ARGS,
    LINUX_PANEL_TABLE,
    LINUX_VERSION_BY_ABS_VERSION,
    LOCAL_HOSTS,
    LOGIN_SCHEMES,
    MAC_FEATURES_BY_PLATFORM,
    MAC_SHADER_CACHE_ARG,
    MAC_WINDOW_OFFSET,
    MISSING_EXECUTABLE_TEXT,
    MISSING_LIBRARY_HINT,
    MISSING_LIBRARY_PATTERN,
    NATIVE_DOWNLOADS_ENV,
    NETWORK_SANDBOX_FEATURE,
    NETWORK_TIME_FEATURE,
    NO_SANDBOX_ENV,
    OLDER_BROWSER_TEXT,
    OPEN_ELSEWHERE_TEXT,
    OPEN_IN_CONTAINER_TEXT,
    OPEN_ON_COMPUTER_TEXT,
    OTHER_PROFILES_OFF,
    OWN_COMPUTER_BYPASS,
    PAINT_HOLDING_FEATURE,
    PATCHRIGHT_FEATURES_END,
    PATCHRIGHT_FEATURES_START,
    PERSON_EXTENSION_LOCATIONS,
    PLATFORM_TITLE_BY_NAME,
    PLAYREADY_FEATURE,
    PROFILE_COLORS,
    PROXY_PORTS_REFUSED_BY_CHROME,
    REMOVED_DEFAULT_ARGS,
    RESOLVER_RULES_ARG,
    RESTORE_ON_STARTUP_LAST,
    SAFE_PAGE_PATTERNS,
    SANDBOX_HINT,
    SANDBOX_REFUSED_PATTERN,
    SCREEN_INFO_ARG,
    SCREEN_INFO_VERSION,
    SEED_OFF_VALUES,
    SEVERAL_FILES_SETTING,
    SOCKS_RESOLVER_RULES_ARG,
    TABLE_BY_REVISION,
    TASKBAR_HEIGHT_BY_PLATFORM,
    UPTIME_FEATURE,
    VIRTUAL_SCREEN,
    VISIBLE_PLATFORM_WARNING,
    VISIBLE_PLATFORMS_BY_SYSTEM,
    WEBRTC_PROXY_ONLY_POLICY,
    WINDOW_OFFSET,
    WINDOW_SIZES,
    WINDOWLESS_LINUX_ARGS,
    WINDOWS_ADMIN_ARG,
    WINDOWS_CHROME_LOCK_FILE,
    WINDOWS_FRAME_WIDTH,
)
from antidetect.cookies import CookieConverter
from antidetect.device import DeviceCatalog, HostDevice
from antidetect.display import ClientHintsReader, DisplayPicker
from antidetect.driver import DriverPatcher
from antidetect.extension_files import (
    ExtensionFormatError,
    ExtensionManifest,
    ExtensionReader,
)
from antidetect.geo import GeoLocator
from antidetect.profile_color import ProfileColors
from antidetect.store import Store
from antidetect.structures import (
    AbsBuild,
    BrowserKind,
    ClientHints,
    DevicePreset,
    DisplayCard,
    Extension,
    FieldTrial,
    FingerprintPlatform,
    GeoInfo,
    HeadlessDisplay,
    HostDisplay,
    LaunchOptions,
    LaunchPlan,
    Profile,
    Proxy,
    Settings,
    ShownDevice,
    WebRtcPolicy,
)
from antidetect.windows import WindowsIdentity

if os.name != 'nt':
    import fcntl


class BrowserUnavailableError(RuntimeError):
    """
    Browser of the profile is not installed.
    """


class OlderBrowserError(BrowserUnavailableError):
    """
    Installed browser is older than the one that has written the data of a profile.
    """

    def __init__(self, text: str, version: str, data_version: str):
        super().__init__(text)
        self.version: str = version
        self.data_version: str = data_version


class FingerprintConfigError(ValueError):
    """
    Own identity keys of a profile that abs does not take.
    """


class OpenOnComputerError(RuntimeError):
    """
    Another computer has the browser of a profile open.
    """


class OpenInContainerError(OpenOnComputerError):
    """
    Another container has the browser of a profile open.
    """


class OpenInProgramError(OpenOnComputerError):
    """
    Another program of this computer has the browser of a profile open.
    """


class ChromeProcess:
    """
    Main process of the Chrome that runs in a browser folder.
    """

    def __init__(self, browser_path: Path):
        self.browser_path: Path = browser_path
        self.pid: int | None = self._find_pid()
        self.exit_timeout_s: float = 15.0
        self.database_timeout_s: float = 10.0

    def _read_lock(self) -> tuple[str, str]:
        """
        Return the computer and the process of the lock: SingletonLock -> 'host-12345'.
        """
        try:
            target: str = os.readlink(self.browser_path / CHROME_LOCK_FILE)

        except OSError:
            return '', ''

        host, _, raw_pid = target.rpartition('-')

        return host, raw_pid

    def _find_other_host(self) -> str | None:
        """
        Find the name of another computer or container in the lock of the folder.
        """
        # A Mac gets another name with another network too: 'MacBook-Pro.local' -> 'mac.fritz.box'.
        host, _ = self._read_lock()

        return host if host and host != socket.gethostname() else None

    @staticmethod
    def _is_locked(lock_path: Path) -> bool:
        """
        Check if a running Chrome holds a lock file of its databases.
        """
        try:
            lock_file: BinaryIO = lock_path.open('r+b')

        except OSError:
            return False

        with lock_file:
            try:
                fcntl.lockf(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)

            except (BlockingIOError, PermissionError):
                # Another Linux computer on an SMB drive: '[Errno 13] Permission denied'.
                return True

            except OSError:
                # A Mac has no locks on an SMB drive: '[Errno 45] Operation not supported'.
                return False

        return False

    def _has_open_databases(self) -> bool:
        """
        Check if a Chrome has the databases of the folder open, one of another container too.
        """
        return any(
            self._is_locked(lock_path)
            for lock_path in self.browser_path.glob(DATABASE_LOCKS_PATTERN)
        )

    @staticmethod
    def _read_command(pid: int) -> str:
        """
        Read the command line of a process, empty when there is no such process.
        """
        if sys.platform == 'linux':
            # Trap: 'python:3.13-slim' and other slim images of Linux have no ps.
            try:
                raw_command: bytes = Path(f'/proc/{pid}/cmdline').read_bytes()

            except (FileNotFoundError, ProcessLookupError):
                return ''

            return raw_command.decode(errors='replace').replace('\0', ' ')

        completed: subprocess.CompletedProcess = subprocess.run(
            ['ps', '-ww', '-o', 'args=', '-p', str(pid)],
            capture_output=True,
            encoding='utf-8',
            errors='replace',
            # An app from Finder has the C locale, where ps prints 'é' as 'M-CM-)'.
            env={**os.environ, 'LC_ALL': 'en_US.UTF-8'},
            check=False,
        )

        return completed.stdout.strip()

    def _is_browser(self, pid: int) -> bool:
        """
        Check if a process is the browser of this folder, True when the system does not say it.
        """
        if self._has_open_databases():
            return True

        try:
            command: str = self._read_command(pid)

        except OSError as error:
            logger.debug('Process of a browser lock not read', error=str(error))
            return True

        return f'--user-data-dir={self.browser_path.resolve()} ' in f'{command} '

    def _find_pid(self) -> int | None:
        """
        Find the browser of this computer that holds the folder.
        """
        host, raw_pid = self._read_lock()
        is_own: bool = host == socket.gethostname() and raw_pid.isdigit()
        if not is_own or sys.platform == 'win32':
            return None

        # Trap: a killed browser leaves 'host-21', and 21 goes to another program. The first browser
        # after each start of a container had it.
        pid: int = int(raw_pid)

        return pid if self._is_browser(pid) else None

    def _delete_left_lock(self):
        """
        Delete the lock of a killed browser of this computer.
        """
        # Workaround: Chrome waits 20 s for the process of a lock and kills it when that is another
        # Chrome by now.
        lock: tuple[str, str] = self._read_lock()
        if self._find_pid() is None and self._read_lock() == lock:
            (self.browser_path / CHROME_LOCK_FILE).unlink(missing_ok=True)
            logger.info('Lock of a killed browser deleted', path=str(self.browser_path))

    def _delete_windows_lock(self, profile_name: str):
        """
        Delete the lock that a power cut has left, refuse the folder of a running browser.
        """
        lock_path: Path = self.browser_path / WINDOWS_CHROME_LOCK_FILE
        try:
            lock_path.unlink(missing_ok=True)

        except PermissionError as error:
            # A running Chrome lets nobody delete its lock: '[WinError 32] The process cannot
            # access the file because it is being used by another process'.
            raise OpenInProgramError(
                OPEN_ELSEWHERE_TEXT.format(profile=profile_name),
            ) from error

    def take_over_lock(self, profile_name: str):
        """
        Delete the lock of a browser that is gone, refuse the folder of a running one elsewhere.
        """
        if sys.platform == 'win32':
            self._delete_windows_lock(profile_name)
            return

        host, _ = self._read_lock()
        if not host:
            return

        if host == socket.gethostname():
            if self._has_open_databases():
                raise OpenInProgramError(
                    OPEN_ELSEWHERE_TEXT.format(profile=profile_name),
                )

            self._delete_left_lock()
            return

        lock_path: Path = self.browser_path / CHROME_LOCK_FILE
        if not self._has_open_databases():
            # Chrome opens its databases up to 1.6 s after it has made the lock.
            lock_age_s: float = time() - lock_path.lstat().st_mtime
            sleep(min(
                self.database_timeout_s,
                max(0.0, self.database_timeout_s - lock_age_s),
            ))
        is_container: bool = bool(
            re.fullmatch(CONTAINER_HOST_PATTERN, host),
        )
        if self._has_open_databases():
            if is_container:
                raise OpenInContainerError(
                    OPEN_IN_CONTAINER_TEXT.format(container=host),
                )

            raise OpenOnComputerError(
                OPEN_ON_COMPUTER_TEXT.format(computer=host),
            )

        if is_container and any(path.exists() for path in CONTAINER_MARK_PATHS):
            lock_path.unlink(missing_ok=True)
            logger.info('Lock of a removed container deleted', container=host)

    def has_crashed(self) -> bool:
        """
        Check if the last browser of the folder has ended without quitting.
        """
        try:
            exit_mark: JsonValue = json.loads(
                (self.browser_path / CLEAN_EXIT_FILE).read_text(encoding='utf-8'),
            )

        except (OSError, ValueError):
            return False

        return (
            isinstance(exit_mark, dict)
            and exit_mark.get(CLEAN_EXIT_KEY) is False
        )

    def is_running(self) -> bool:
        """
        Check if the process lives.
        """
        if sys.platform == 'win32':
            return (self.browser_path / WINDOWS_CHROME_LOCK_FILE).exists()

        if self.pid is None:
            return (
                self._find_other_host() is not None
                and self._has_open_databases()
            )

        try:
            os.kill(self.pid, 0)

        except ProcessLookupError:
            return False

        except PermissionError:
            return True

        return True

    async def wait_exit(self):
        """
        Wait until the process has written its data and exited.
        """
        started_at: float = monotonic()
        # Chrome removes SingletonLock before it writes the last cookies: only its end counts.
        while self.is_running():
            if monotonic() - started_at > self.exit_timeout_s:
                logger.warning('Chrome did not exit in time', path=str(self.browser_path))
                return

            await asyncio.sleep(0.05)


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

    def has_home_webrtc(self, browser: BrowserKind) -> bool:
        """
        Check if WebRTC of a launch behaves behind any proxy as in a home.
        """
        if browser is not BrowserKind.ABS:
            return False

        return self._is_abs_since(ABS_HOME_WEBRTC_VERSION)

    def is_webrtc_restricted(self, plan: LaunchPlan) -> bool:
        """
        Check if WebRTC must gather no candidates: Chrome sends its UDP past the proxy.
        """
        if plan.profile.webrtc is WebRtcPolicy.DISABLED:
            return True

        if self.has_home_webrtc(plan.profile.browser):
            return False

        return (
            plan.profile.webrtc is WebRtcPolicy.PROXY_ONLY
            and bool(plan.browser_proxy)
            and not plan.proxied_udp
        )

    def has_proxied_webrtc(self, browser: BrowserKind) -> bool:
        """
        Check if the abs of a launch logs in to a SOCKS5 proxy and sends WebRTC through it.
        """
        if browser is not BrowserKind.ABS:
            return False

        return self._is_abs_since(ABS_PROXY_VERSION)

    def find_abs_path(self) -> str | None:
        """
        Return the path of abs from the settings, of the downloaded build or of an installed app.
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

    @staticmethod
    def _read_app_info(binary_path: Path) -> dict[str, JsonValue]:
        """
        Read the Info.plist of a macOS app by its binary: 'abs.app/Contents/MacOS/abs'.
        """
        info_path: Path = binary_path.resolve().parent.parent / 'Info.plist'

        return plistlib.loads(info_path.read_bytes())

    @staticmethod
    def _find_manifest_version(binary_path: Path) -> str | None:
        """
        Find the version of an abs on Windows in the name of the file beside its chrome.exe:
        '159.0.8154.113.manifest'.
        """
        versions: list[str] = [
            path.stem
            for path in binary_path.parent.glob('*.manifest')
            if AbsInstallation.parse_version(path.stem)
        ]

        return max(versions, key=AbsInstallation.parse_version, default=None)

    @staticmethod
    def _find_tag_version(binary_path: Path) -> str | None:
        """
        Find the version of an abs on Linux in the file BUILD_INFO beside its chrome:
        'tag=159.0.8154.113'.
        """
        try:
            build_info: str = (binary_path.parent / 'BUILD_INFO').read_text(encoding='utf-8')

        except OSError:
            return None

        for line in build_info.splitlines():
            field_name, _, value = line.partition('=')
            if field_name == 'tag':
                return value

        return None

    def _find_app_version(self, binary_path: Path) -> tuple[int, ...] | None:
        """
        Find the version of an abs.app that the app did not unpack itself, None for a binary or a
        script outside an abs.app.
        """
        if sys.platform == 'win32':
            return AbsInstallation.parse_version(self._find_manifest_version(binary_path) or '')

        if sys.platform == 'linux':
            return AbsInstallation.parse_version(self._find_tag_version(binary_path) or '')

        try:
            app_info: dict[str, JsonValue] = self._read_app_info(binary_path)

        except (OSError, ValueError):
            return None

        if app_info.get('CFBundleIdentifier') != ABS_BUNDLE_ID:
            return None

        return AbsInstallation.parse_version(str(app_info['CFBundleShortVersionString']))

    def _find_abs_build(self) -> AbsBuild | None:
        """
        Return the unpacked build of a launch, None for an abs outside the folder of the app.
        """
        installation: AbsInstallation = AbsInstallation(
            own_path=self.settings.abs_path,
        )
        if self.settings.abs_path:
            return installation.find_own_build()

        return installation.find_newest_build()

    def _find_abs_version(self) -> tuple[int, ...] | None:
        """
        Find the version of the abs of a launch, None when it is not known.
        """
        build: AbsBuild | None = self._find_abs_build()
        if build:
            return AbsInstallation.parse_version(build.version)

        abs_path: str | None = self.find_abs_path()

        return self._find_app_version(Path(abs_path)) if abs_path else None

    def find_browser_version(self, browser: BrowserKind) -> str | None:
        """
        Find the version of an installed browser, None for one that does not tell it.
        """
        if browser is BrowserKind.CHROMIUM:
            return self._parse_bundled_chromium()['browserVersion']

        if browser is BrowserKind.CHROME:
            version: tuple[int, ...] | None = self._find_chrome_version()

            return '.'.join(map(str, version)) if version else None

        build: AbsBuild | None = self._find_abs_build()
        if build:
            return build.version

        abs_path: str | None = self.find_abs_path()
        if not abs_path:
            return None

        if sys.platform == 'win32':
            return self._find_manifest_version(Path(abs_path))

        if sys.platform == 'linux':
            return self._find_tag_version(Path(abs_path))

        try:
            return str(self._read_app_info(Path(abs_path))['CFBundleShortVersionString'])

        except (OSError, KeyError, ValueError):
            return None

    def _is_abs_since(self, first_version: tuple[int, ...]) -> bool:
        """
        Check if the abs of a launch has a version or a later one.
        """
        version: tuple[int, ...] | None = self._find_abs_version()

        return bool(version and version >= first_version)

    def is_proxy_native(self, browser: BrowserKind, proxy: Proxy | None) -> bool:
        """
        Check if the browser takes the proxy as it is, its login too: abs with a SOCKS5 proxy.
        """
        if not proxy:
            return False

        # The tunnel of a server link ends in a SOCKS5 proxy on a port that Chrome takes.
        is_taken: bool = bool(proxy.link) or (
            proxy.scheme == 'socks5'
            and proxy.port not in PROXY_PORTS_REFUSED_BY_CHROME
        )

        return is_taken and self.has_proxied_webrtc(browser)

    def has_proxied_quic(self, browser: BrowserKind) -> bool:
        """
        Check if the abs of a launch can open sites over HTTP/3 through a SOCKS5 proxy.
        """
        if browser is not BrowserKind.ABS:
            return False

        return self._is_abs_since(ABS_QUIC_VERSION)

    @staticmethod
    def is_identity_enabled(profile: Profile) -> bool:
        """
        Check if abs takes the identity of a profile: without a seed it ignores every key.
        """
        return DeviceCatalog.is_identity_enabled(profile)

    def is_identity_native(self, profile: Profile) -> bool:
        """
        Check if abs hides the traces of this computer by itself, without switches and own keys.
        """
        if not self.is_identity_enabled(profile):
            return False

        return self._is_abs_since(ABS_IDENTITY_VERSION)

    @staticmethod
    def list_extensions_with(plan: LaunchPlan, permission: str) -> list[str]:
        """
        Return the extensions of a profile that may show sites the real IP with a permission.
        """
        # abs from 159.0.8154.113 on ignores chrome.proxy.settings.set() of an extension while a
        # profile with an identity has a proxy, and its WebRTC sends no UDP past the proxy.
        if ChromeSetup(plan.settings).is_identity_native(plan.profile):
            return []

        # Chrome keeps them in Default/Extensions/<id>/<version>/manifest.json.
        store_path: Path = plan.user_data_dir / 'Default' / 'Extensions'
        folders: list[Path] = [
            *(Path(path) for path in plan.extension_paths),
            *sorted(store_path.glob('*/*')),
        ]
        titles: list[str] = []
        for folder in folders:
            is_from_store: bool = folder.is_relative_to(store_path)
            try:
                extension: Extension = ExtensionManifest(
                    partial(ExtensionReader.read_file, folder),
                ).generate_extension(
                    path=folder.parent if is_from_store else folder,
                    is_shared=False,
                )

            except (OSError, ExtensionFormatError):
                continue

            if permission in extension.permissions:
                titles.append(extension.title)

        return list(dict.fromkeys(titles))

    @staticmethod
    def is_headless_mode(plan: LaunchPlan) -> bool:
        """
        Check if a browser without a window gets --headless.
        """
        is_usual_mode: bool = (
            sys.platform == 'linux'
            and plan.headless_display is not None
        )

        return plan.headless and not is_usual_mode

    def _find_headless_warning(self, plan: LaunchPlan) -> str | None:
        """
        Find what sites can notice about a browser without a window, None when it is nothing.
        """
        is_identity: bool = self.is_identity_enabled(plan.profile)
        if is_identity or not self.is_headless_mode(plan):
            return None

        has_abs: bool = bool(AbsInstallation().determine_target())
        if not plan.headless_display:
            return HEADLESS_ABS_WARNING if has_abs else HEADLESS_WARNING

        return (
            HEADLESS_TRACE_ABS_WARNING
            if has_abs
            else HEADLESS_TRACE_WARNING
        )

    def list_warnings(self, plan: LaunchPlan) -> list[str]:
        """
        Return what sites can notice about a browser, each with what to do about it.
        """
        warnings: list[str] = []
        headless_warning: str | None = self._find_headless_warning(plan)
        if headless_warning:
            warnings.append(headless_warning)
        platform: FingerprintPlatform | None = plan.profile.fingerprint_platform
        visible_platforms: frozenset[FingerprintPlatform] = (
            VISIBLE_PLATFORMS_BY_SYSTEM.get(sys.platform, frozenset())
        )
        is_visible: bool = platform in visible_platforms
        if is_visible and self.is_identity_enabled(plan.profile):
            title: str = PLATFORM_TITLE_BY_NAME[platform]
            warnings.append(VISIBLE_PLATFORM_WARNING.format(title=title))
        other_pc: DevicePreset | None = self.find_other_pc(plan.profile)
        pc_warning: str = DeviceCatalog().find_pc_problem(other_pc) if other_pc else ''
        if pc_warning:
            warnings.append(pc_warning)
        if not plan.browser_proxy:
            return warnings

        for permission, warning in EXTENSION_WARNING_BY_PERMISSION.items():
            names: list[str] = self.list_extensions_with(
                plan=plan,
                permission=permission,
            )
            if names:
                warnings.append(warning.format(names=', '.join(names)))

        return warnings

    def is_test_type_needed(self, plan: LaunchPlan) -> bool:
        """
        Check if a window needs --test-type to hide the bar about unsupported switches.
        """
        # With --test-type Chrome has none of the 19 Google voices of speechSynthesis.
        if plan.headless or plan.profile.browser is BrowserKind.CHROME:
            return False

        return not self.is_identity_enabled(plan.profile)

    def has_switch_bar(self, plan: LaunchPlan) -> bool:
        """
        Check if the first tab opens with the bar about an unsupported switch.
        """
        if plan.headless:
            return False

        if plan.profile.browser is BrowserKind.CHROME:
            return True

        has_identity: bool = self.is_identity_enabled(plan.profile)

        return has_identity and not self.is_sandbox_allowed()

    @staticmethod
    def is_alone_in_history(history: dict[str, JsonValue], url: str) -> bool:
        """
        Check if a tab has only this address in its history.
        """
        urls: list[str] = [
            entry['userTypedURL']
            for entry in history['entries']
        ]

        return urls == [url]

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

    @staticmethod
    @lru_cache(maxsize=1)
    def _ask_chrome_version(chrome_path: str, changed_at_ns: int) -> str:
        """
        Return what Chrome on Linux says about its version: 'Google Chrome 159.0.8154.110 '.
        """
        completed: subprocess.CompletedProcess[str] = subprocess.run(
            [chrome_path, '--version'],
            capture_output=True,
            text=True,
            timeout=5.0,
        )

        return completed.stdout

    def _find_chrome_version(self) -> tuple[int, ...] | None:
        """
        Find the version of the installed Google Chrome, None when it is not known.
        """
        chrome_path: str | None = self.find_chrome_path()
        if not chrome_path:
            return None

        try:
            if sys.platform == 'darwin':
                app_info: dict[str, JsonValue] = self._read_app_info(
                    Path(chrome_path),
                )
                version_text: str = str(app_info['CFBundleShortVersionString'])
            elif sys.platform == 'win32':
                # chrome.exe opens a window on --version. The DLLs lie next to it in a folder like
                # '159.0.8154.110', and an update adds a second one.
                paths: list[Path] = list(Path(chrome_path).parent.iterdir())
                version_text = ' '.join(path.name for path in paths)
            else:
                # An update replaces the files of /opt/google/chrome.
                folder_path: Path = Path(chrome_path).resolve().parent
                version_text = self._ask_chrome_version(
                    chrome_path=chrome_path,
                    changed_at_ns=folder_path.stat().st_mtime_ns,
                )

        except (OSError, ValueError, subprocess.SubprocessError):
            return None

        versions: list[tuple[int, ...]] = [
            tuple(int(number) for number in version.split('.'))
            for version in re.findall(r'\d+(?:\.\d+){3}', version_text)
        ]

        return max(versions, default=None)

    def determine_installed_browser(self) -> BrowserKind:
        """
        Return Google Chrome when it is installed, else Chromium.
        """
        if self.find_chrome_path():
            return BrowserKind.CHROME

        return BrowserKind.CHROMIUM

    def determine_default_browser(
        self,
        can_download: bool = False,
    ) -> BrowserKind:
        """
        Return the browser of new profiles, abs when none is picked and it is there or can come.
        """
        browser: BrowserKind = self.settings.default_browser
        abs_target: str | None = AbsInstallation().determine_target()
        if (
                browser is BrowserKind.ABS
                and not (abs_target or self.settings.abs_path)
        ):
            return self.determine_installed_browser()

        if browser is BrowserKind.ABS or self.settings.is_browser_chosen:
            return browser

        if (
                browser is BrowserKind.CHROMIUM
                and not self.settings.is_chromium_automatic
                and self.find_chrome_path()
        ):
            # Trap: 2.10 saved no choice, it picked Chromium by itself without Google Chrome.
            return browser

        if (
                abs_target
                and (can_download or not self.check_browser(BrowserKind.ABS))
        ):
            return BrowserKind.ABS

        return self.determine_installed_browser()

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
    def _parse_bundled_chromium() -> dict[str, str]:
        """
        Return the Chromium of browsers.json: {'revision': '1248', 'browserVersion': '156.0.1.4'}.
        """
        package_path: Path = Path(patchright.__file__).parent / 'driver/package'
        browsers_file: Path = package_path / 'browsers.json'
        payload: dict = json.loads(browsers_file.read_text(encoding='utf-8'))

        return next(
            browser
            for browser in payload['browsers']
            if browser['name'] == 'chromium'
        )

    def determine_chromium_revision(self) -> str:
        """
        Return the Chromium revision of this patchright: '1248'.
        """
        return self._parse_bundled_chromium()['revision']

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
            return f'No ABS at {self.settings.abs_path}: fix its path in Settings'

        if not AbsInstallation().determine_target():
            return ABS_NO_BUILD_HINT

        return ABS_MISSING_HINT

    def check_data_version(self, profile: Profile, user_data_dir: Path):
        """
        Raise when a newer browser has written the data of a profile.
        """
        try:
            data_version: str = (user_data_dir / 'Last Version').read_text(encoding='utf-8').strip()

        except (OSError, UnicodeDecodeError):
            return

        version: str | None = self.find_browser_version(profile.browser)
        if not version or not re.match(r'\d+\.', data_version):
            return

        # Trap: Chrome asks nothing. A version of 'Default/Cookies' that it does not know makes it
        # delete the file, passwords and history of a newer Chrome do not open.
        major_version: int = int(version.partition('.')[0])
        if int(data_version.partition('.')[0]) <= major_version:
            return

        raise OlderBrowserError(
            OLDER_BROWSER_TEXT.format(
                profile=profile.name,
                data_version=data_version,
                browser=BROWSER_SHORT_TITLE_BY_KIND[profile.browser],
                version=version,
            ),
            version=version,
            data_version=data_version,
        )

    @staticmethod
    def is_browser_missing(error: Exception) -> bool:
        """
        Check if a launch error of patchright says its Chromium is not downloaded.
        """
        return MISSING_EXECUTABLE_TEXT in str(error)

    @staticmethod
    def is_sandbox_refused(error: Exception) -> bool:
        """
        Check if a launch error of patchright says that the system forbids the sandbox.
        """
        return bool(re.search(
            pattern=SANDBOX_REFUSED_PATTERN,
            string=str(error),
        ))

    @staticmethod
    def determine_sandbox_hint(browser: BrowserKind) -> str:
        """
        Return what to do when the system forbids the sandbox of a browser.
        """
        return ABS_SANDBOX_HINT if browser is BrowserKind.ABS else SANDBOX_HINT

    @staticmethod
    def is_driver_dead(error: BaseException) -> bool:
        """
        Check if a launch error says that the driver of patchright has ended.
        """
        return DRIVER_ENDED_TEXT in str(error)

    @staticmethod
    def find_library_problem(error: Exception) -> str | None:
        """
        Find in a launch error of patchright which library Linux lacks, None for another error.
        """
        missing: re.Match[str] | None = re.search(
            pattern=MISSING_LIBRARY_PATTERN,
            string=str(error),
        )
        if not missing:
            return None

        return MISSING_LIBRARY_HINT.format(
            library=missing[1],
            python=sys.executable,
        )

    @staticmethod
    def find_identity_problem(error: Exception) -> str | None:
        """
        Find in a launch error of patchright why abs refused the identity file, None for another
        error.
        """
        refusal: re.Match[str] | None = re.search(
            pattern=IDENTITY_REFUSED_PATTERN,
            string=str(error),
        )
        if not refusal:
            return None

        return IDENTITY_PROBLEM_TEXT.format(reason=refusal[1].strip())

    @staticmethod
    def _parse_key_name(key: str) -> str:
        """
        Parse the name of an identity key: 'Fingerprint-Device-Memory' -> 'device_memory'.
        """
        return key.lower().replace('-', '_').removeprefix('fingerprint_')

    @staticmethod
    def _find_value_problem(key: str, value: JsonValue) -> str | None:
        """
        Find why abs stops at the value of an identity key, None when it takes the file.
        """
        is_platform: bool = ChromeSetup._parse_key_name(key) == 'platform'
        if is_platform and value not in (None, ''):
            platform_name: str = str(value).lower()
            if platform_name not in FINGERPRINT_PLATFORM_NAMES:
                return f'unknown platform "{value}", use windows, macos or linux'

        # json.loads() takes NaN and half of an emoji: "\ud83d". abs takes no file with them.
        try:
            json.dumps(value, allow_nan=False, ensure_ascii=False).encode('utf-8')

        except (TypeError, ValueError) as error:
            return f'"{key}" is not valid JSON: {error}'

        return None

    @staticmethod
    def parse_fingerprint_config(config: dict[str, JsonValue]) -> dict[str, JsonValue]:
        """
        Return the keys as abs takes them: {'Fingerprint-Device-Memory': 8} -> {'device_memory': 8}.
        """
        parsed_config: dict[str, JsonValue] = {}
        for key, value in config.items():
            name: str = ChromeSetup._parse_key_name(key)
            if name not in FINGERPRINT_KEYS:
                raise FingerprintConfigError(f'ABS has no fingerprint key "{key}"')

            problem: str | None = ChromeSetup._find_value_problem(
                key=key,
                value=value,
            )
            if problem:
                raise FingerprintConfigError(problem[0].upper() + problem[1:])

            parsed_config[name] = value

        return parsed_config

    @staticmethod
    def check_identity(profile: Profile):
        """
        Raise an error for the own keys of an abs profile that abs does not take.
        """
        if profile.browser is not BrowserKind.ABS:
            return

        # Workaround: abs before 159.0.8154.113 starts with {"platform": "windws"} in a profile.json
        # edited by hand and shows this computer.
        for key, value in profile.fingerprint_config.items():
            problem: str | None = ChromeSetup._find_value_problem(
                key=key,
                value=value,
            )
            if problem:
                raise FingerprintConfigError(
                    IDENTITY_PROBLEM_TEXT.format(reason=problem),
                )

    @staticmethod
    def determine_platform(profile: Profile) -> FingerprintPlatform:
        """
        Return the OS of the identity: the profile's own, else the one of this computer.
        """
        return DeviceCatalog.determine_platform(profile)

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

    def is_widevine_revealing(self, profile: Profile) -> bool:
        """
        Check if Widevine of this computer names another OS than the identity.
        """
        # Widevine on Linux sends 'platform_name' 'Linux' unencrypted in its first message, on
        # macOS it asks for a certificate first: b'\x08\x04'.
        return (
            sys.platform == 'linux'
            and self.is_identity_enabled(profile)
            and self.determine_foreign_platform(profile) is not None
        )

    def _is_mac_replaceable(self, profile: Profile) -> bool:
        """
        Check if a profile asks for another Mac on this one. Profiles of older versions and those
        with the 'host' device show this Mac.
        """
        if sys.platform != 'darwin' or not self.is_identity_enabled(profile):
            return False

        is_kept: bool = profile.device_table < AXES_TABLE
        if is_kept or profile.device == HOST_DEVICE:
            return False

        return self.determine_platform(profile) is FingerprintPlatform.MACOS

    def is_other_mac(self, profile: Profile) -> bool:
        """
        Check if abs shows another Mac than this one.
        """
        if not self._is_mac_replaceable(profile):
            return False

        if not self._is_abs_since(ABS_IDENTITY_VERSION):
            return False

        device: DevicePreset | None = None
        if profile.device:
            device = DeviceCatalog.find_device(
                platform=FingerprintPlatform.MACOS,
                name=profile.device,
            )

        return bool(device or DeviceCatalog().list_host_macs())

    def is_pc_replaceable(self, profile: Profile) -> bool:
        """
        Check if abs on Windows can show another PC in place of this one in a profile.
        """
        platform: FingerprintPlatform = self.determine_platform(profile)

        return (
            DeviceCatalog.is_own_pc(platform)
            and self.is_identity_native(profile)
        )

    def find_other_pc(self, profile: Profile) -> DevicePreset | None:
        """
        Find the chosen PC that abs on Windows shows in place of this one.
        """
        if not self.is_pc_replaceable(profile):
            return None

        return DeviceCatalog.find_device(
            platform=FingerprintPlatform.WINDOWS,
            name=profile.device or '',
        )

    def is_other_pc(self, profile: Profile) -> bool:
        """
        Check if abs on Windows shows a chosen PC in place of this one, or this one with other
        cores and memory.
        """
        if not self.is_pc_replaceable(profile):
            return False

        return (
            bool(self.find_other_pc(profile))
            or DeviceCatalog().is_pc_varied(profile)
        )

    def is_other_linux(self, profile: Profile) -> bool:
        """
        Check if abs on Linux shows another PC than this one.
        """
        is_own_linux: bool = DeviceCatalog.is_own_linux(
            self.determine_platform(profile),
        )
        if not is_own_linux or profile.device == HOST_DEVICE:
            return False

        return self.is_identity_native(profile)

    def determine_device_platform(
        self,
        profile: Profile,
    ) -> FingerprintPlatform | None:
        """
        Return the OS of the device that abs claims, None when it shows this computer.
        """
        if self.is_other_mac(profile):
            return FingerprintPlatform.MACOS

        if self.is_other_pc(profile):
            return FingerprintPlatform.WINDOWS

        if self.is_other_linux(profile):
            return FingerprintPlatform.LINUX

        return self.determine_foreign_platform(profile)

    def has_canvas_noise(self, profile: Profile) -> bool:
        """
        Check if the canvas and WebGL pictures of a profile have the noise of its seed.
        """
        if not self.is_identity_enabled(profile):
            return False

        own_surfaces: JsonValue = profile.fingerprint_config.get('disable_spoofing')
        if 'canvas' in str(own_surfaces).lower():
            return False

        own_noise: JsonValue = profile.fingerprint_config.get('noise')
        if own_noise is not None:
            return str(own_noise).lower() not in SEED_OFF_VALUES

        is_foreign: bool = bool(self.determine_foreign_platform(profile))
        if is_foreign or not self.is_identity_native(profile):
            return True

        platform: FingerprintPlatform = self.determine_platform(profile)
        # The picture of a PC comes from its card and driver, no site knows it by the model.
        is_own_pc: bool = DeviceCatalog.is_own_pc(platform)
        if is_own_pc or DeviceCatalog.is_own_linux(platform):
            return True

        # A site can know the pictures of a Mac model: noise on them gives the claimed one away.
        is_model_claimed: bool = 'gpu_renderer' in profile.fingerprint_config

        return not (is_model_claimed or self.is_other_mac(profile))

    def determine_device_table(self, profile: Profile) -> int:
        """
        Return the device table that a profile keeps after a start with this abs.
        """
        # Workaround: a profile that an abs older than 159.0.8154.113-1 has shown as this Mac would
        # turn into another Mac on the day abs is updated.
        is_shown: bool = not self.is_other_mac(profile)
        if is_shown and self._is_mac_replaceable(profile):
            return AXES_TABLE - 1

        if not self.is_identity_enabled(profile):
            return profile.device_table

        # Workaround: the canvas of a profile that an abs older than 159.0.8154.113-6 has shown
        # would change on that day too.
        for revision, table in TABLE_BY_REVISION.items():
            if not self._is_abs_since(ABS_VERSION_BY_REVISION[revision]):
                return min(profile.device_table, table - 1)

        return profile.device_table

    def _generate_shown_keys(self, profile: Profile) -> dict[str, JsonValue]:
        """
        Generate the device keys that an identity shows, only its own ones for this computer.
        """
        platform: FingerprintPlatform | None = self.determine_device_platform(
            profile,
        )
        if not platform:
            return profile.fingerprint_config

        return DeviceCatalog().generate_device_keys(
            profile=profile,
            platform=platform,
        )

    def determine_shown_memory(self, profile: Profile) -> int:
        """
        Return the navigator.deviceMemory of an identity in GB.
        """
        keys: dict[str, JsonValue] = self._generate_shown_keys(profile)
        memory_gb: JsonValue = keys.get('device_memory')
        # abs goes on without a wrong value: {"device_memory": "much"}.
        if str(memory_gb).isdigit():
            return int(memory_gb)

        return HostDevice.round_device_memory(HostDevice.determine_memory_mb())

    def has_audio_model(self, profile: Profile) -> bool:
        """
        Check if the language model of Chrome takes sound on the claimed device.
        """
        if not self.is_identity_enabled(profile):
            return False

        if self.determine_platform(profile) is FingerprintPlatform.MACOS:
            return self.determine_shown_memory(profile) >= 16

        if not self.is_identity_native(profile):
            return False

        gpu_renderer: JsonValue = self._generate_shown_keys(profile).get('gpu_renderer')

        return bool(re.search(AI_MODEL_AUDIO_GPU_PATTERN, str(gpu_renderer)))

    def is_model_class_needed(self, profile: Profile) -> bool:
        """
        Check if Chrome runs its language model on the claimed device and abs would refuse it.
        """
        if not self.is_identity_enabled(profile):
            return False

        if self.determine_platform(profile) is FingerprintPlatform.MACOS:
            return True

        # Chromium takes every computer from this memory on, without a look at the GPU.
        lowest_memory_mb: int = 15000
        if HostDevice.determine_memory_mb() >= lowest_memory_mb:
            return False

        if self.has_audio_model(profile):
            return True

        return self.determine_shown_memory(profile) * 1024 >= lowest_memory_mb

    def determine_screen(
        self,
        profile: Profile,
        headless: bool,
    ) -> tuple[int, int] | None:
        """
        Return the screen that abs claims instead of the real one, None when it shows the real one.
        """
        if profile.browser is not BrowserKind.ABS:
            return None
        width: JsonValue = profile.fingerprint_config.get('screen_width')
        height: JsonValue = profile.fingerprint_config.get('screen_height')
        if isinstance(width, int) and isinstance(height, int):
            return width, height
        platform: FingerprintPlatform | None = self.determine_device_platform(
            profile,
        )
        # Chrome in fullscreen has the outerWidth of the real display: 2560 on a claimed screen of
        # 1728. A window of a claimed Mac keeps the real one, unless sites saw the profile without a
        # window first. A PC claimed on Windows has it without a window too: abs shows the displays
        # of this computer there.
        is_real: bool = (
            self.is_other_mac(profile)
            and not DeviceCatalog.is_screen_claimed(
                profile=profile,
                headless=headless,
            )
        )
        if not platform or is_real or self.is_other_pc(profile):
            return None
        device: DevicePreset = DeviceCatalog().determine_device(profile=profile, platform=platform)

        return device.screen_width, device.screen_height

    @staticmethod
    def generate_computer_title() -> str:
        """
        Generate the name of this computer: 'This Mac', 'This computer'.
        """
        return 'This Mac' if sys.platform == 'darwin' else 'This computer'

    @staticmethod
    def _find_own_gpu_name(profile: Profile) -> str | None:
        """
        Find the graphics card that the own keys of a profile name.
        """
        renderer: JsonValue = profile.fingerprint_config.get('gpu_renderer')
        is_abs: bool = profile.browser is BrowserKind.ABS
        if not is_abs or not isinstance(renderer, str):
            return None

        return DeviceCatalog.generate_gpu_label(renderer)

    @staticmethod
    def _find_host_gpu_name() -> str:
        """
        Find the graphics card of this computer, empty on Linux.
        """
        card: DisplayCard | None = HostDevice.find_main_card()

        return HostDevice.find_apple_chip() or (card.name if card else '')

    def describe_device(self, profile: Profile) -> ShownDevice:
        """
        Return the device that sites see: 'Windows · Laptop · Core i7-13650HX' with 'NVIDIA GeForce
        RTX 4060 Laptop GPU', 'MacBook Pro 16″ · M3 Pro' with 'Apple M3 Pro'.
        """
        own_gpu_name: str | None = self._find_own_gpu_name(profile)
        platform: FingerprintPlatform | None = self.determine_device_platform(
            profile,
        )
        if not platform:
            return ShownDevice(
                title=self.generate_computer_title(),
                gpu_name=own_gpu_name or self._find_host_gpu_name(),
            )

        catalog: DeviceCatalog = DeviceCatalog()
        device: DevicePreset = catalog.determine_device(
            profile=profile,
            platform=platform,
        )
        label: str = device.label
        if self.is_other_pc(profile):
            label = catalog.generate_pc_label(device)
        parts: list[str] = label.split(' · ')
        gpu_label: str = catalog.generate_gpu_label(device.gpu_renderer)
        if self.is_other_mac(profile):
            # A site sees 18 GB as 16, and a window has the real display.
            model: str = re.sub(r' (\d+)$', r' \1″', parts[0])

            return ShownDevice(
                title=f'{model} · {parts[1]}',
                gpu_name=own_gpu_name or gpu_label,
            )

        # Some labels name the graphics: 'Laptop · Intel UHD Graphics 620' -> 'Laptop'.
        titles: list[str] = [part for part in parts if part != gpu_label]

        return ShownDevice(
            title=' · '.join([PLATFORM_TITLE_BY_NAME[platform], *titles]),
            gpu_name=own_gpu_name or gpu_label,
        )

    def generate_device_title(self, profile: Profile) -> str:
        """
        Generate the device that sites see: 'MacBook Pro 16″ · M3 Pro', 'This Mac'.
        """
        return self.describe_device(profile).title

    def determine_window(
        self,
        profile: Profile,
        is_first_start: bool,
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
            platform: FingerprintPlatform = self.determine_platform(profile)
            taskbar_height: int = TASKBAR_HEIGHT_BY_PLATFORM[platform]
            is_linux: bool = platform is FingerprintPlatform.LINUX
            if is_linux and profile.device_table < LINUX_PANEL_TABLE:
                taskbar_height = GNOME_BAR_HEIGHT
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

        if not is_first_start and not headless:
            return None

        return random.Random(profile.seed).choice(WINDOW_SIZES)

    @staticmethod
    def _determine_exit_country(profile: Profile, geo: GeoInfo | None) -> str:
        """
        Return the country of the exit IP, or a stand-in that is never the one of this computer.
        """
        if geo and geo.country_code:
            return geo.country_code

        region: re.Match[str] | None = re.search(r'-([A-Z]{2})$', profile.language or '')

        return region[1] if region else 'US'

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
        proxied_udp: bool | None = None,
        proxied_quic: bool = False,
        real_focus: bool | None = None,
        is_virtual: bool = False,
        muted: bool = False,
        local_proxy: Proxy | None = None,
        hides_files: bool = False,
        native_downloads: bool = False,
        asks_for_files: bool = True,
    ) -> LaunchPlan:
        """
        Generate the plan of one launch from the profile and the location of its exit IP.
        proxied_udp: abs sends the UDP of WebRTC through the SOCKS5 proxy, which carries it. None:
        nobody has asked the proxy yet.
        proxied_quic: sites see one IP over TCP and UDP of the proxy, abs opens them over HTTP/3.
        real_focus: no focus emulation, see antidetect/focus.py. None: without CDP where no other
        window can cover the one of the profile.
        is_virtual: the window has an Xvfb display of its own.
        local_proxy: the end of the tunnel of a server link.
        native_downloads: Chrome saves the files of sites itself, not the driver.
        asks_for_files: a person answers when a page gives several files at once.
        """
        # The start saves this table: with another one the second start would change the languages.
        profile = profile.model_copy(
            update={'device_table': self.determine_device_table(profile)},
        )
        display_language: str | None = None
        languages: list[str] = []
        if profile.language or geo:
            country_code: str | None = geo.country_code if geo else None
            display_language = GeoLocator.determine_display_language(
                profile=profile,
                country_code=country_code,
            )
            languages = GeoLocator.determine_languages(
                profile=profile,
                country_code=country_code,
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

        screen: tuple[int, int] | None = self.determine_screen(
            profile=profile,
            headless=headless,
        )
        host_display: HostDisplay | None = None
        if headless and not screen and self.is_other_mac(profile):
            host_display = HostDevice.find_host_display()
            if host_display:
                screen = (host_display.width, host_display.height)
            else:
                # macOS tells a program over ssh no display: abs would show 800x600.
                profile = profile.model_copy(update={'claims_screen': True})
                screen = self.determine_screen(
                    profile=profile,
                    headless=headless,
                )
        is_first_start: bool = not Store.is_browser_started(user_data_dir)
        window: tuple[int, int] | None = self.determine_window(
            profile=profile,
            is_first_start=is_first_start,
            headless=headless,
            screen=screen,
        )
        webrtc_ip: str | None = None
        is_ip_claimed: bool = (
            profile.webrtc is WebRtcPolicy.PROXY_ONLY
            and bool(browser_proxy)
            and not self.has_home_webrtc(profile.browser)
        )
        if is_ip_claimed and geo:
            webrtc_ip = geo.ip
        exit_country: str | None = None
        if browser_proxy:
            exit_country = self._determine_exit_country(
                profile=profile,
                geo=geo,
            )
        abs_build: str | None = None
        if profile.browser is BrowserKind.ABS:
            abs_build = self.find_browser_version(BrowserKind.ABS)
        # Clients of a CDP port drive tabs without the turns of patchright: they keep focus
        # emulation unless asked.
        if real_focus is None:
            real_focus = (headless or is_virtual) and not (cdp or profile.cdp)

        return LaunchPlan(
            profile=profile,
            settings=self.settings,
            # abs does not read an identity file with '..' in its path, and shows the real computer.
            user_data_dir=user_data_dir.resolve(),
            proxy=proxy,
            browser_proxy=browser_proxy,
            timezone=profile.timezone or (geo.timezone if geo else None),
            display_language=display_language,
            languages=languages,
            geolocation=geolocation,
            webrtc_ip=webrtc_ip,
            exit_ip=geo.ip if geo and browser_proxy else None,
            exit_country=exit_country,
            proxied_udp=proxied_udp,
            proxied_quic=proxied_quic,
            real_focus=real_focus,
            screen=screen,
            window=window,
            headless=headless,
            cdp=cdp or profile.cdp,
            extension_paths=extension_paths if profile.extensions else [],
            is_first_start=is_first_start,
            abs_build=abs_build,
            host_display=host_display,
            muted=muted,
            local_proxy=local_proxy,
            hides_files=hides_files,
            native_downloads=native_downloads,
            asks_for_files=asks_for_files,
        )

    @staticmethod
    def determine_proxy_host(browser_proxy: str) -> str:
        """
        Return the host of a proxy for a resolver rule: 'socks5://[::1]:1080' -> '[::1]'.
        """
        host: str = urlsplit(browser_proxy).hostname or ''

        return f'[{host}]' if ':' in host else host

    @staticmethod
    def _has_field_trial_seed(user_data_dir: Path) -> bool:
        """
        Check if Google Chrome has a seed in this folder and still applies it.
        """
        try:
            local_state: JsonValue = json.loads(
                (user_data_dir / 'Local State').read_text(encoding='utf-8'),
            )
            # {"variations_last_fetch_time": "13442379828708539"}, microseconds since 1601.
            fetched_us: int = int(local_state['variations_last_fetch_time'])

        except (OSError, ValueError, KeyError, TypeError):
            return False

        # An updated Chrome drops a seed that is 31 days old. A seed of an older version is good:
        # Google sends the studies of all newer versions with it.
        now_us: int = time_ns() // 1000 + CHROME_EPOCH_OFFSET_US

        return now_us - fetched_us < 31 * 24 * 60 * 60 * 1_000_000  # 31 days

    def _list_field_trials(self, plan: LaunchPlan) -> list[FieldTrial]:
        """
        Return the field trials of Google Chrome that the browser of a launch does not know.
        """
        # Chromium never gets a seed, on the computer of a user too.
        version: tuple[int, ...] | None = None
        if plan.profile.browser is BrowserKind.CHROME:
            if not self._has_field_trial_seed(plan.user_data_dir):
                version = self._find_chrome_version()
        elif self.is_identity_enabled(plan.profile):
            version = self._find_abs_version()
        if version is None:
            return []

        return [
            trial
            for trial in FIELD_TRIALS
            if trial.first_version <= version < trial.end_version
            and (sys.platform == 'linux' or not trial.is_linux_only)
        ]

    def determine_enabled_features(
        self,
        plan: LaunchPlan,
        field_trials: list[FieldTrial],
    ) -> list[str]:
        """
        Return the features of --enable-features: Chrome reads only the last such switch.
        """
        features: list[str] = [
            feature
            for trial in field_trials
            if trial.is_enabled
            for feature in trial.features
        ]
        if plan.headless:
            features.append(PAINT_HOLDING_FEATURE)
        if self.has_audio_model(plan.profile):
            audio_feature: str = AI_MODEL_CPU_AUDIO_FEATURE
            if self.is_model_class_needed(plan.profile):
                audio_feature = AI_MODEL_AUDIO_FEATURE
            features.append(audio_feature)

        return [DRIVER_FEATURE, *features] if features else []

    def determine_disabled_features(
        self,
        plan: LaunchPlan,
        field_trials: list[FieldTrial],
    ) -> list[str]:
        """
        Return the features of --disable-features: Chrome reads only the last such switch.
        """
        features: list[str] = []
        is_native: bool = self.is_identity_native(plan.profile)
        own_surfaces: JsonValue = plan.profile.fingerprint_config.get('disable_spoofing')
        # abs from 159.0.8154.113 on takes the uptime from the seed, {"disable_spoofing": "clock"}
        # brings the real one back.
        if not is_native or 'clock' in str(own_surfaces).lower():
            features.append(UPTIME_FEATURE)
        # Google Chrome loads the folders of --disable-extensions-except once this feature is off.
        if plan.extension_paths and plan.profile.browser is BrowserKind.CHROME:
            features.append(EXTENSIONS_EXCEPT_FEATURE)
        if sys.platform == 'win32' and plan.profile.browser is BrowserKind.CHROMIUM:
            features.append(NETWORK_SANDBOX_FEATURE)
        if plan.browser_proxy and plan.profile.browser is BrowserKind.ABS:
            features.append(DNS_UPGRADE_FEATURE)
        # A second after its start Chrome gets the time from http://clients2.google.com/time/1/current
        # and opens all connections without a TLS answer again: a slow home proxy drops them.
        if plan.browser_proxy:
            features.append(NETWORK_TIME_FEATURE)
        for trial in field_trials:
            if not trial.is_enabled:
                features += trial.features
        platform: FingerprintPlatform | None = self.determine_foreign_platform(
            plan.profile,
        )
        is_identity: bool = self.is_identity_enabled(plan.profile)
        is_mac_visible: bool = is_identity and not is_native
        if platform and sys.platform == 'darwin' and is_mac_visible:
            features += MAC_FEATURES_BY_PLATFORM[platform]
        if (
            platform
            and sys.platform == 'win32'
            and is_identity
            and not self._is_abs_since(ABS_PROTECTED_VIDEO_VERSION)
        ):
            features.append(PLAYREADY_FEATURE)
        if platform is FingerprintPlatform.MACOS and sys.platform == 'linux' and is_identity:
            features.append(HINTING_FEATURE)

        return features

    @staticmethod
    def _has_person_extensions(user_data_dir: Path) -> bool:
        """
        Check if a person added extensions to a profile inside its browser.
        """
        records: list[dict] = []
        # Chrome on Linux keeps them in Preferences, on macOS and Windows in the signed file.
        for file_name in ('Preferences', 'Secure Preferences'):
            path: Path = user_data_dir / 'Default' / file_name
            try:
                preferences: dict = json.loads(path.read_text(encoding='utf-8'))

            except (OSError, ValueError):
                continue

            # {"location": 1, "creation_flags": 9, "was_installed_by_default": false, ...} by id.
            records += preferences.get('extensions', {}).get('settings', {}).values()

        return any(
            record.get('location') in PERSON_EXTENSION_LOCATIONS
            and not record.get('creation_flags', 0) & DEVTOOLS_EXTENSION_FLAG
            and not record.get('was_installed_by_default')
            for record in records
        )

    def _list_switch_extensions(self, plan: LaunchPlan) -> list[str]:
        """
        Return the folders of unpacked extensions that go into a switch, DevTools loads the others.
        """
        # Chrome reads '/ext/a,b' as two folders.
        paths: list[str] = [path for path in plan.extension_paths if ',' not in path]
        if not paths or plan.profile.browser is not BrowserKind.CHROME:
            return paths

        version: tuple[int, ...] | None = self._find_chrome_version()
        if version and version < EXTENSION_COMMANDS_VERSION:
            return paths

        is_alone: bool = (
            paths == plan.extension_paths
            and not self._has_person_extensions(plan.user_data_dir)
        )

        return paths if is_alone else []

    @staticmethod
    def list_missing_extensions(plan: LaunchPlan, listed: dict) -> list[str]:
        """
        Return the folders of unpacked extensions that DevTools does not list.
        """
        # {"extensions": [{"name": "Own", "path": "/ext/a", "enabled": true, ...}]}
        loaded_paths: set[Path] = {
            Path(extension['path']).resolve()
            for extension in listed['extensions']
        }

        return [
            path
            for path in plan.extension_paths
            if Path(path).resolve() not in loaded_paths
        ]

    @staticmethod
    def drop_extensions(
        plan: LaunchPlan,
        failed_paths: list[str],
    ) -> LaunchPlan:
        """
        Return the plan without the folders of extensions that did not load.
        """
        loaded_paths: list[str] = [
            path
            for path in plan.extension_paths
            if path not in failed_paths
        ]

        return plan._replace(extension_paths=loaded_paths)

    @staticmethod
    def generate_extension_warnings(error_by_path: dict[str, str]) -> list[str]:
        """
        Generate the warnings about extensions that did not load.
        """
        # 'CDPSession.send: Protocol error (Extensions.loadUnpacked): Manifest is not valid JSON.'
        # A folder of Linux can have a name that is not UTF-8, JSON does not take it: 'caf\udce9'.
        return [
            EXTENSION_FAILED_WARNING.format(
                name=Path(path).name.encode(errors='replace').decode(),
                reason=error_text.rpartition('(Extensions.loadUnpacked): ')[2],
            )
            for path, error_text in error_by_path.items()
        ]

    @staticmethod
    def _generate_screen_info(display: HeadlessDisplay) -> str:
        """
        Generate the switch with the display of Chrome without a window, in its physical pixels.
        """
        return SCREEN_INFO_ARG.format(
            width=round(display.width * display.scale),
            height=round(display.height * display.scale),
            scale=f'{display.scale:g}',
            top=round(display.menu_bar_height * display.scale),
            bottom=round(display.taskbar_height * display.scale),
        )

    def generate_args(self, plan: LaunchPlan) -> list[str]:
        """
        Generate Chrome switches of a launch.
        """
        # Chrome deletes the cookies without an expiry date, which hold the login of many sites, at
        # every start that does not go on with the last session.
        args: list[str] = ['--restore-last-session']
        # Chrome opens its profile that a person used last. 'Profile 1' has neither the cookies nor
        # the WebRTC policy of 'Default'.
        args.append('--profile-directory=Default')
        # Headless Chrome cuts a saved window to its 800x600 screen. With this switch its popups are
        # large too: window.open(url, '', 'width=500,height=400') of a page opens at 1536x930.
        if plan.window and plan.headless and not plan.headless_display:
            args.append(f'--window-size={plan.window[0]},{plan.window[1]}')
        if plan.headless_display:
            args.append(self._generate_screen_info(plan.headless_display))
        if plan.headless and not self.is_headless_mode(plan):
            args += WINDOWLESS_LINUX_ARGS
        if plan.client_hints:
            args.append(f'--user-agent={plan.client_hints.user_agent}')
        # Chrome on macOS takes the UI language from the system and ignores --lang.
        if plan.display_language and sys.platform != 'darwin':
            args.append(f'--lang={plan.display_language}')
        if plan.cdp:
            args.append('--remote-debugging-port=0')
        if sys.platform == 'win32':
            args.append(WINDOWS_ADMIN_ARG)
        # Chrome drops keys, clicks and wheel turns that come before the first paint of a page. In a
        # window they come from a person, and a page could see one that was not dropped.
        if plan.headless:
            args.append('--allow-pre-commit-input')
        # patchright drops its own '--mute-audio' by the whole text, REMOVED_DEFAULT_ARGS has it.
        if plan.muted:
            args.append('--mute-audio=1')
        # Chromium hides its bar about unsupported switches with --test-type: patchright passes
        # --disable-blink-features=AutomationControlled and --no-sandbox, both raise it.
        if self.is_test_type_needed(plan):
            args.append('--test-type')
        switch_paths: list[str] = self._list_switch_extensions(plan)
        if switch_paths:
            switch: str = EXTENSION_SWITCH_BY_BROWSER[plan.profile.browser]
            args.append(f'{switch}={",".join(switch_paths)}')
            # Chrome waits at its start until a person closes 'Extension error' about a folder.
            args.append('--noerrdialogs')
        field_trials: list[FieldTrial] = self._list_field_trials(plan)
        enabled_features: list[str] = self.determine_enabled_features(
            plan=plan,
            field_trials=field_trials,
        )
        if enabled_features:
            args.append(f'--enable-features={",".join(enabled_features)}')
        disabled_features: list[str] = self.determine_disabled_features(
            plan=plan,
            field_trials=field_trials,
        )
        if disabled_features:
            args.append(f'--disable-features={",".join(disabled_features)}')
        if plan.exit_country:
            args.append(COUNTRY_ARG.format(country=plan.exit_country))
        is_native: bool = self.is_identity_native(plan.profile)
        if sys.platform == 'darwin' and not is_native:
            args.append(MAC_SHADER_CACHE_ARG)
        platform: FingerprintPlatform | None = self.determine_foreign_platform(
            plan.profile,
        )
        is_identity: bool = self.is_identity_enabled(plan.profile)
        if platform and is_identity and not is_native:
            args.append(EDITING_ARG_BY_PLATFORM[platform])
        if self.is_model_class_needed(plan.profile):
            args.append(AI_MODEL_CLASS_ARG)
        if plan.browser_proxy and plan.profile.browser is not BrowserKind.ABS:
            proxy_host: str = self.determine_proxy_host(plan.browser_proxy)
            args.append(RESOLVER_RULES_ARG.format(host=proxy_host))
        if plan.profile.browser is BrowserKind.ABS:
            fingerprint_path: Path = plan.user_data_dir / FINGERPRINT_FILE
            args.append(f'--fingerprint-config={fingerprint_path}')
        # Chromium 158 turns Manifest V2 off, abs takes them back with this switch.
        if plan.extension_paths and plan.profile.browser is BrowserKind.ABS:
            args.append('--allow-legacy-extension-manifests')
        if plan.profile.lean:
            args += LEAN_ARGS
        if plan.profile.lean and plan.is_first_start:
            args += LEAN_FIRST_START_ARGS

        return args

    def _generate_windows_keys(
        self,
        plan: LaunchPlan,
        media_names: dict[str, JsonValue],
    ) -> dict[str, JsonValue]:
        """
        Generate the WebGL limits, voices, device names and fonts of Chrome on Windows, on Windows
        itself only the names.
        """
        identity: WindowsIdentity = WindowsIdentity()
        if self.is_other_pc(plan.profile):
            foreign_language: str | None = self._find_foreign_language(plan)
            display_language: str = HostDevice.determine_display_language()
            pc_keys: dict[str, JsonValue] = {
                'media_devices': identity.translate_media_names(
                    media_names=media_names,
                    language=foreign_language or display_language,
                ),
            }
            if foreign_language:
                pc_keys['voices'] = identity.generate_voices(foreign_language)

            return pc_keys

        language: str = plan.display_language or 'en-US'
        keys: dict[str, JsonValue] = {}
        # Workaround: abs before 159.0.8154.113 drops a name like 'Głośniki (…)' and shows the
        # devices of the Mac. Its pages have the en-US voices on a German PC and the WebGL limits of
        # Metal, later builds know both: MAX_SAMPLES of an Intel GPU is 16.
        if self.is_identity_native(plan.profile):
            keys['media_devices'] = identity.translate_media_names(
                media_names=media_names,
                language=language,
            )
        else:
            keys = identity.generate_webgl()
            keys['voices'] = identity.generate_voices(language)
        if self._is_abs_since(ABS_FONTS_VERSION):
            version: str | None = DeviceCatalog().find_version(
                profile=plan.profile,
                platform=FingerprintPlatform.WINDOWS,
            )
            keys |= identity.generate_fonts(
                profile=plan.profile,
                version=version,
            )

        return keys

    def _find_foreign_language(self, plan: LaunchPlan) -> str | None:
        """
        Find the language of a profile that this Windows does not speak, None for its own one.
        """
        language: str | None = plan.display_language
        if not language:
            return None

        # Voices and words are the same in 'de-AT' and 'de-DE'.
        prefixes: set[str] = {
            tag.split('-', maxsplit=1)[0].lower()
            for tag in (language, HostDevice.determine_display_language())
        }

        return language if len(prefixes) > 1 else None

    def _generate_own_pc_keys(self, plan: LaunchPlan) -> dict[str, JsonValue]:
        """
        Generate the voices and the names of the microphone and speakers of this Windows PC in the
        language of a profile, nothing when Windows has the same one.
        """
        platform: FingerprintPlatform = self.determine_platform(plan.profile)
        is_own_pc: bool = DeviceCatalog.is_own_pc(platform)
        if not is_own_pc or not self.is_identity_native(plan.profile):
            return {}

        language: str | None = self._find_foreign_language(plan)
        if not language:
            return {}

        identity: WindowsIdentity = WindowsIdentity()
        catalog: DeviceCatalog = DeviceCatalog()

        return {
            'voices': identity.generate_voices(language),
            'media_devices': identity.translate_media_names(
                media_names=catalog.generate_audio_names(plan.profile.seed),
                language=language,
            ),
        }

    def _find_linux_version(self, profile: Profile) -> str | None:
        """
        Find the version of Chrome for Linux that a Linux identity names, None for that of abs.
        """
        if self.determine_platform(profile) is not FingerprintPlatform.LINUX:
            return None
        abs_version: tuple[int, ...] = self._find_abs_version() or ()

        return LINUX_VERSION_BY_ABS_VERSION.get(abs_version[:4])

    def generate_fingerprint(self, plan: LaunchPlan) -> dict[str, JsonValue]:
        """
        Generate the identity of abs: seed, OS and device of the profile, location of the exit IP,
        then the own keys of the profile.
        """
        fingerprint: dict[str, JsonValue] = {'seed': plan.profile.seed}
        for revision, table in TABLE_BY_REVISION.items():
            if plan.profile.device_table >= table:
                fingerprint['revision'] = revision
        # A page catches the audio noise: 0.5 of a ConstantSourceNode comes back as another number.
        # abs from 159.0.8154.113 on has it only with {"noise": true}.
        if not self.is_identity_native(plan.profile):
            fingerprint['disable_spoofing'] = 'audio'
        if plan.profile.fingerprint_platform:
            fingerprint['platform'] = plan.profile.fingerprint_platform.value
        platform: FingerprintPlatform | None = self.determine_device_platform(
            plan.profile,
        )
        if platform:
            catalog: DeviceCatalog = DeviceCatalog()
            device_keys: dict[str, JsonValue] = catalog.generate_device_keys(
                profile=plan.profile,
                platform=platform,
            )
            system_keys: dict[str, JsonValue] = catalog.generate_system_keys(
                profile=plan.profile,
                platform=platform,
                headless=plan.headless,
            )
            if not plan.screen:
                device_keys.pop('screen_width', None)
                device_keys.pop('screen_height', None)
            fingerprint.update(device_keys | system_keys)
        if platform is FingerprintPlatform.WINDOWS:
            windows_keys: dict[str, JsonValue] = self._generate_windows_keys(
                plan=plan,
                media_names=system_keys['media_devices'],
            )
            fingerprint.update(windows_keys)
        if not platform:
            fingerprint.update(self._generate_own_pc_keys(plan))
        if plan.screen:
            fingerprint['screen_width'] = plan.screen[0]
            fingerprint['screen_height'] = plan.screen[1]
        if plan.host_display:
            display_keys: dict[str, JsonValue]
            display_keys = DeviceCatalog.generate_host_display_keys(
                plan.host_display,
            )
            fingerprint.update(display_keys)
        if plan.timezone:
            fingerprint['timezone'] = plan.timezone
        if plan.display_language:
            fingerprint['locale'] = plan.display_language
        if plan.geolocation:
            fingerprint['geolocation'] = f'{plan.geolocation[0]},{plan.geolocation[1]}'
        elif not plan.profile.geolocation:
            fingerprint['geolocation'] = 'real'
        if plan.webrtc_ip:
            fingerprint['webrtc_ip'] = plan.webrtc_ip
        linux_version: str | None = self._find_linux_version(plan.profile)
        if linux_version:
            fingerprint['brand_version'] = linux_version
        # abs skips a null key: {"webrtc_ip": null} leaves WebRTC without candidates again.
        fingerprint.update(plan.profile.fingerprint_config)

        return fingerprint

    def determine_virtual_screen(self, plan: LaunchPlan) -> str:
        """
        Return the size of a virtual display for the window of a profile in pixels: '2560x1440x24'.
        """
        if not plan.screen:
            return VIRTUAL_SCREEN

        # Chrome on Xvfb gives a page in full screen the size of the display: 1920x1080 on a claimed
        # screen of 1536x864.
        fingerprint: dict[str, JsonValue] = self.generate_fingerprint(plan)
        scale: JsonValue = fingerprint.get('force_device_scale_factor')
        if not isinstance(scale, int | float) or scale <= 0:
            scale = 1.0
        width, height = (round(side * scale) for side in plan.screen)

        return f'{width}x{height}x24'

    def generate_env(self, plan: LaunchPlan) -> dict[str, str]:
        """
        Generate the environment: TZ sets the timezone of every Chrome process except on Windows.
        abs gets the login of its SOCKS5 proxy and the exit IP for WebRTC, off the command line.
        """
        env: dict[str, str] = dict(os.environ)
        env.pop(ABS_QUIC_PROXY_ENV, None)
        env.pop(ABS_SOCKS5_PROXY_ENV, None)
        env.pop(ABS_WEBRTC_IP_ENV, None)
        if plan.timezone and sys.platform != 'win32':
            env['TZ'] = plan.timezone
        # Chrome on Linux ignores --lang: Intl says en-US while navigator.languages says de-DE.
        if plan.display_language and sys.platform == 'linux':
            env['LANGUAGE'] = plan.display_language
        if plan.client_hints:
            env[CLIENT_HINTS_ENV] = json.dumps(plan.client_hints.metadata)
        if plan.native_downloads:
            env[NATIVE_DOWNLOADS_ENV] = '1'
        proxy: Proxy | None = plan.reached_proxy
        if plan.profile.browser is not BrowserKind.ABS or not proxy:
            return env

        is_relayed: bool = plan.browser_proxy != proxy.server
        if proxy.has_auth and not is_relayed:
            env[ABS_SOCKS5_PROXY_ENV] = proxy.url
        if plan.proxied_quic:
            env[ABS_QUIC_PROXY_ENV] = proxy.server
        if plan.exit_ip:
            env[ABS_WEBRTC_IP_ENV] = plan.exit_ip

        return env

    def determine_window_origin(self, plan: LaunchPlan) -> tuple[int, int]:
        """
        Return where the first window of a profile opens.
        """
        # Chrome moves a window from under a bar at the top of Windows or Linux by itself. On a Mac
        # it would put the window right at the menu bar, its own first window is lower.
        if sys.platform != 'darwin':
            left: int = WINDOW_OFFSET
            # Workaround: abs subtracts the frame of Windows, 8 px, and a page would see 2 in place
            # of 10.
            profile: Profile = plan.profile
            claimed: FingerprintPlatform | None
            claimed = self.determine_foreign_platform(profile)
            if claimed is FingerprintPlatform.WINDOWS and not plan.headless:
                left += WINDOWS_FRAME_WIDTH

            return left, WINDOW_OFFSET

        if plan.headless_display:
            top: int = plan.headless_display.menu_bar_height + MAC_WINDOW_OFFSET

            return MAC_WINDOW_OFFSET, top

        display: str = HostDevice.determine_main_display()
        menu_bar_height: int = HostDevice.determine_menu_bar_height(display)
        if not plan.screen:
            return MAC_WINDOW_OFFSET, menu_bar_height + MAC_WINDOW_OFFSET

        # The menu bar covers 10, 10, where Chrome opens its first window on Windows and Linux. One
        # other place in every profile would show a site that they are of one app. abs moves a
        # window that does not fit into the claimed screen by itself.
        mac_width, mac_height = (int(side) for side in display.split('x'))
        bars_height: int = TASKBAR_HEIGHT_BY_PLATFORM[FingerprintPlatform.MACOS]
        last_left: int = (
            min(plan.screen[0], mac_width)
            - plan.window[0]
            - WINDOW_OFFSET
        )
        last_top: int = (
            min(plan.screen[1], mac_height)
            - plan.window[1]
            - bars_height
        )
        place: random.Random = random.Random(plan.profile.seed)

        return (
            place.randint(WINDOW_OFFSET, max(WINDOW_OFFSET, last_left)),
            place.randint(menu_bar_height, max(menu_bar_height, last_top)),
        )

    def _generate_placement(
        self,
        plan: LaunchPlan,
        saved: dict[str, int | bool],
    ) -> dict[str, int | bool]:
        """
        Generate the place and the size of the main window the way Chrome keeps them.
        """
        placement: dict[str, int | bool] = dict(saved)
        if plan.window:
            left, top = (
                (saved['left'], saved['top'])
                if saved
                else self.determine_window_origin(plan)
            )
            placement |= {
                'left': left,
                'top': top,
                'right': left + plan.window[0],
                'bottom': top + plan.window[1],
                'maximized': False,
            }
        if plan.profile.browser is BrowserKind.ABS:
            return placement

        # Chrome fits a window into the display only when the saved work area is another one, else
        # 1680x1050 at 10, 10 goes under the taskbar of a display of 1920x1080.
        work_area: dict[str, int] = {
            f'work_area_{side}': placement[side]
            for side in ('left', 'top', 'right', 'bottom')
        }

        return placement | work_area

    @staticmethod
    def _write_local_state(user_data_dir: Path):
        """
        Write the settings of the whole browser into 'Local State' the way Chrome keeps them.
        """
        state_path: Path = user_data_dir / 'Local State'
        try:
            state: dict = json.loads(state_path.read_text(encoding='utf-8'))

        except (FileNotFoundError, ValueError):
            state = {}
        state.setdefault('auth', {})['schemes'] = LOGIN_SCHEMES
        state.setdefault('profile', {}).update(OTHER_PROFILES_OFF)
        Store.write_atomic(path=state_path, text=json.dumps(state))

    @staticmethod
    def _write_look(preferences: dict, profile: Profile):
        """
        Write the name and the color of a profile into the frame of the browser, a theme that a
        person chose there stays.
        """
        profile_preferences: dict = preferences.setdefault('profile', {})
        profile_preferences['name'] = profile.name
        profile_preferences['using_default_name'] = False
        browser_preferences: dict = preferences.setdefault('browser', {})
        theme_preferences: dict = browser_preferences.setdefault('theme', {})
        own_colors: set[int] = {
            ProfileColors.parse_chrome_color(color)
            for color in PROFILE_COLORS.values()
        }
        chosen_color: int | None = theme_preferences.get('user_color2')
        store_theme: dict = preferences.get('extensions', {}).get('theme', {})
        # A theme of the Web Store has its id here: 'aghfnjkcakhmadgdomlmlhhaocbkloab'.
        if store_theme.get('id') or chosen_color not in {None, *own_colors}:
            return

        theme_preferences.pop('user_color2', None)
        color: str = ProfileColors().determine_hex(profile)
        if color:
            theme_preferences['user_color2'] = ProfileColors.parse_chrome_color(color)

    @staticmethod
    def _write_page_limits(preferences: dict, hides_files: bool):
        """
        Close the files of this computer and the pages of the browser, or open them again.
        """
        # Chrome takes this list of company policies from the settings of a profile too, and answers
        # 'net::ERR_BLOCKED_BY_ADMINISTRATOR' to a tab, a frame, a redirect and its developer tools.
        if hides_files:
            preferences['policy'] = {
                **preferences.get('policy', {}),
                'url_blocklist': list(FILE_PAGE_PATTERNS),
                'url_allowlist': list(SAFE_PAGE_PATTERNS),
            }
            return

        for name in ('url_blocklist', 'url_allowlist'):
            preferences.get('policy', {}).pop(name, None)

    @staticmethod
    def _write_file_question(preferences: dict, asks_for_files: bool):
        """
        Let pages give several files at once where nobody answers, or let Chrome ask again.
        """
        # Chrome gives the first file of five and shows 'Download multiple files' for the others.
        profile_preferences: dict = preferences.setdefault('profile', {})
        settings: dict[str, int] = profile_preferences.get(
            'default_content_setting_values',
            {},
        )
        if not asks_for_files:
            settings.setdefault(SEVERAL_FILES_SETTING, CONTENT_SETTING_ALLOW)
            profile_preferences['default_content_setting_values'] = settings
        # The page of settings has only 'ask' and 'block': 'allow' is from a start without a person.
        elif settings.get(SEVERAL_FILES_SETTING) == CONTENT_SETTING_ALLOW:
            del settings[SEVERAL_FILES_SETTING]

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
        elif plan.profile.browser is BrowserKind.ABS:
            # Programs add extensions to each profile in 'Software\Google\Chrome\Extensions'. In a
            # used profile this setting makes Chromium delete them, with those that a person took.
            preferences['extensions'] = {'block_external_extensions': True}
        if (
            plan.profile.browser is BrowserKind.ABS
            and self._is_abs_since(ABS_FEATURES_VERSION)
        ):
            # Chrome 160 puts the icon of each new extension on the toolbar, a gray 'S' for that of
            # the passkeys. A person turns this on in chrome://extensions, then it stays on.
            extension_preferences: dict = preferences.setdefault('extensions', {})
            extension_preferences.setdefault('pinned_by_default', False)
        if plan.languages:
            intl_preferences: dict = preferences.setdefault('intl', {})
            intl_preferences['accept_languages'] = ','.join(plan.languages)
            intl_preferences['selected_languages'] = ','.join(plan.languages)
        # Chrome keeps navigator.cpuPerformance in this setting, abs shows that of the real CPU.
        preferences.pop(CPU_TIER_PREFERENCE, None)
        platform: FingerprintPlatform | None = self.determine_device_platform(
            plan.profile,
        )
        if platform and self.is_identity_enabled(plan.profile):
            preferences[CPU_TIER_PREFERENCE] = (
                DeviceCatalog().determine_cpu_tier(
                    profile=plan.profile,
                    platform=platform,
                )
            )
        if self.is_widevine_revealing(plan.profile):
            # "Sites can play protected content" of chrome://settings/content/protectedContent. A
            # newer abs gets it on again, else the profile has no such video after a move to a Mac.
            webkit_preferences: dict = preferences.setdefault('webkit', {})
            web_preferences: dict = webkit_preferences.setdefault('webprefs', {})
            web_preferences['encrypted_media_enabled'] = self._is_abs_since(
                ABS_PROTECTED_VIDEO_VERSION,
            )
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
        browser_preferences: dict = preferences.setdefault('browser', {})
        placement: dict[str, int | bool] = browser_preferences.get(
            'window_placement',
            {},
        )
        is_cut: bool = plan.headless and not plan.headless_display
        if not is_cut and (plan.window or placement):
            browser_preferences['window_placement'] = self._generate_placement(
                plan=plan,
                saved=placement,
            )
        self._write_page_limits(
            preferences=preferences,
            hides_files=plan.hides_files,
        )
        self._write_file_question(
            preferences=preferences,
            asks_for_files=plan.asks_for_files,
        )
        # Without a clean exit Chrome greets the next start with "Restore pages?".
        profile_preferences: dict = preferences.setdefault('profile', {})
        profile_preferences['exit_type'] = 'Normal'
        profile_preferences['exited_cleanly'] = True
        self._write_look(preferences=preferences, profile=plan.profile)
        Store.write_atomic(path=preferences_path, text=json.dumps(preferences))
        self._write_local_state(plan.user_data_dir)

    @staticmethod
    def is_startup_setting_needed(user_data_dir: Path) -> bool:
        """
        Check if Chrome still has to be told to keep session cookies when its last window closes.
        """
        # Chrome on macOS goes on without windows and keeps them.
        if sys.platform == 'darwin':
            return False

        for file_name in ('Preferences', 'Secure Preferences'):
            try:
                preferences: dict = json.loads(
                    (user_data_dir / 'Default' / file_name).read_text(encoding='utf-8'),
                )

            except (OSError, ValueError):
                continue

            session_preferences: dict = preferences.get('session', {})
            if session_preferences.get('restore_on_startup') == RESTORE_ON_STARTUP_LAST:
                return False

        return True

    @staticmethod
    def forget_windows(plan: LaunchPlan):
        """
        Delete the windows of the last session, --restore-last-session opens them again.
        """
        # 'Sessions/Session_13442360816705340' and its copy in 'Sessions_Encrypted' hold the open
        # windows, 'Tabs_13442360816869108' next to them the closed tabs of the History menu.
        default_path: Path = plan.user_data_dir / 'Default'
        for session_path in default_path.glob('Sessions*/Session_*'):
            session_path.unlink(missing_ok=True)

    def determine_cookie_tag(self, browser: BrowserKind) -> str:
        """
        Return the tag of the cookies that a browser reads on macOS.
        """
        version: str = self._parse_bundled_chromium()['browserVersion']
        if browser is not BrowserKind.CHROMIUM:
            binary_path: str = self.find_abs_path() or ''
            if browser is BrowserKind.CHROME:
                binary_path = self.find_chrome_path() or ''
            version = self._read_app_info(Path(binary_path))['CFBundleShortVersionString']
        major_version: int = int(version.split('.')[0])

        return 'v11' if major_version >= FOLDER_KEY_MAJOR_VERSION else 'v10'

    def take_over_cookies(self, plan: LaunchPlan):
        """
        Make the cookies of the browser that ran the profile last readable for the next one.
        """
        if sys.platform != 'darwin':
            return

        try:
            tag: str = self.determine_cookie_tag(plan.profile.browser)

        except (OSError, KeyError, ValueError) as error:
            logger.warning('Version of the browser not found', error=str(error))
            return

        CookieConverter(plan.user_data_dir / 'Default').convert(tag)

    def _generate_look(self, profile: Profile) -> dict[str, JsonValue]:
        """
        Generate the name and the color that abs shows a person in its toolbar and on its icon.
        """
        if not self._is_abs_since(ABS_FEATURES_VERSION):
            return {}

        look: dict[str, JsonValue] = {'profile_name': profile.name}
        color: str = ProfileColors().determine_hex(profile)
        if color:
            look['profile_color'] = color

        return look

    def write_fingerprint(self, plan: LaunchPlan):
        """
        Write the identity file that abs reads at its start.
        """
        if plan.profile.browser is not BrowserKind.ABS:
            return

        identity: dict[str, JsonValue] = (
            self._generate_look(plan.profile)
            | self.generate_fingerprint(plan)
        )
        Store.write_atomic(
            path=plan.user_data_dir / FINGERPRINT_FILE,
            text=json.dumps(identity, indent=2),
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

    def determine_browser_target(self, browser: BrowserKind) -> dict[str, str]:
        """
        Return the binary or the channel of a launch.
        """
        executable: str | None = self.determine_executable(browser)
        if executable:
            return {'executable_path': executable}

        # Headless Chromium without a channel is chrome-headless-shell, the old headless mode.
        channel: str = 'chrome' if browser is BrowserKind.CHROME else 'chromium'

        return {'channel': channel}

    def _has_screen_info(self, browser: BrowserKind) -> bool:
        """
        Check if a browser without a window takes a display with a work area.
        """
        version: str | None = self.find_browser_version(browser)
        if not version:
            return False

        return AbsInstallation.parse_version(version) >= SCREEN_INFO_VERSION

    def is_headless_hidden(self, profile: Profile) -> bool:
        """
        Check if sites do not see that the browser of a profile runs without a window.
        """
        if self.is_identity_enabled(profile):
            return self.is_identity_native(profile)

        return sys.platform == 'linux' and self._has_screen_info(profile.browser)

    @staticmethod
    def _pick_display(profile: Profile) -> HeadlessDisplay:
        """
        Return the display that Chrome and Chromium show without a window.
        """
        return DisplayPicker(profile.seed).pick(
            window=(profile.window_width or 0, profile.window_height or 0),
        )

    def determine_headless_screen(
        self,
        profile: Profile,
    ) -> tuple[int, int] | None:
        """
        Return the screen that sites see only without a window, None when a window has it too.
        """
        if self.is_identity_enabled(profile):
            return None

        if not self.is_headless_hidden(profile):
            return None

        display: HeadlessDisplay = self._pick_display(profile)

        return display.width, display.height

    @staticmethod
    def _determine_display_window(
        plan: LaunchPlan,
        display: HeadlessDisplay,
    ) -> tuple[int, int] | None:
        """
        Return the window size on a display without a window: the profile's own, a seeded one that
        fits on the first start, else none.
        """
        if plan.profile.window_width and plan.profile.window_height:
            return plan.window

        if not plan.is_first_start:
            return None

        bars_height: int = display.menu_bar_height + display.taskbar_height
        fitting_sizes: list[tuple[int, int]] = [
            size
            for size in WINDOW_SIZES
            if size[0] <= display.width
            and size[1] <= display.height - bars_height
        ]

        return random.Random(plan.profile.seed).choice(fitting_sizes)

    def add_headless_display(self, plan: LaunchPlan) -> LaunchPlan:
        """
        Add the display and the client hints that Chrome without a window lacks.
        """
        if not plan.headless or self.is_identity_enabled(plan.profile):
            return plan

        browser: BrowserKind = plan.profile.browser
        is_supported: bool = (
            DriverPatcher.is_installed()
            and self._has_screen_info(browser)
        )
        if not is_supported:
            return plan

        display: HeadlessDisplay = self._pick_display(plan.profile)
        client_hints: ClientHints | None = None
        if sys.platform != 'linux':
            version: str = self.find_browser_version(browser)
            client_hints = ClientHintsReader(
                browser_target=self.determine_browser_target(browser),
                # '159.0.8154.113-1' of abs -> '159.0.8154.113', which its pages see.
                version=version.partition('-')[0],
                screen_info=self._generate_screen_info(display),
            ).find()
            if not client_hints:
                return plan

        return plan._replace(
            headless_display=display,
            client_hints=client_hints,
            window=self._determine_display_window(plan=plan, display=display),
        )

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
            host: str = self.determine_proxy_host(plan.browser_proxy)
            removed_args.append(SOCKS_RESOLVER_RULES_ARG.format(host=host))
        options: LaunchOptions = LaunchOptions(
            user_data_dir=str(plan.user_data_dir),
            headless=self.is_headless_mode(plan),
            no_viewport=True,
            args=self.generate_args(plan),
            env=self.generate_env(plan),
            ignore_default_args=removed_args,
            chromium_sandbox=self.is_sandbox_allowed(),
            # Real focus: a background tab is hidden and one tab has focus, see antidetect/focus.py.
            focus_control=plan.real_focus,
            # On Ctrl+C the driver closes Chrome by itself, and kills it when the app closes it too:
            # the cookies of the last 30 seconds are not on the disk yet.
            handle_sigint=False,
            handle_sigterm=False,
            handle_sighup=False,
            # patchright tells pages the light scheme and no reduced motion on any system.
            color_scheme='null',
            reduced_motion='null',
            forced_colors='null',
            contrast='null',
            **self.determine_browser_target(plan.profile.browser),
        )
        if plan.client_hints:
            options['user_agent'] = plan.client_hints.user_agent
        is_abs: bool = plan.profile.browser is BrowserKind.ABS
        if plan.browser_proxy:
            options['proxy'] = {'server': plan.browser_proxy}
            proxy_host: str | None = urlsplit(plan.browser_proxy).hostname
            # Playwright sends 'http://127.0.0.1:54321' of a page to the proxy unless it is in this
            # list. Past the proxy the resolver rule fails it in 1 ms, like a closed port.
            if proxy_host not in LOCAL_HOSTS and not is_abs:
                options['proxy']['bypass'] = OWN_COMPUTER_BYPASS
        # Windows Chrome ignores TZ: the timezone goes through CDP emulation there. abs takes the
        # timezone and the position from its identity file.
        if plan.timezone and sys.platform == 'win32' and not is_abs:
            options['timezone_id'] = plan.timezone
        if plan.geolocation and not is_abs:
            options['geolocation'] = {
                'latitude': plan.geolocation[0],
                'longitude': plan.geolocation[1],
            }

        return options
