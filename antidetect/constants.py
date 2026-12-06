from pathlib import Path

import aiohttp
from aiohttp_socks import ProxyConnectionError, ProxyError, ProxyTimeoutError

from antidetect.structures import DevicePreset, FingerprintPlatform, InstallKind

APP_TITLE = 'AntidetectBrowserSolution'
APP_DESCRIPTION = 'Antidetect Chrome profiles with their own proxy, location and storage'
APP_BUNDLE_ID = 'com.maestroofautomation.antidetect'
PACKAGE_NAME = 'antidetect'
GUI_SCRIPT = 'antidetect-gui'
PYPI_JSON_URL = f'https://pypi.org/pypi/{PACKAGE_NAME}/json'
UPDATE_COMMAND_BY_INSTALL_KIND: dict[InstallKind, str] = {
    InstallKind.CHECKOUT: 'git pull',
    InstallKind.DOCKER: 'docker pull ghcr.io/maestroofautomation/antidetect-browser-solution',
    InstallKind.UV_TOOL: f'uv tool upgrade {PACKAGE_NAME}',
    InstallKind.UVX: f'uvx {PACKAGE_NAME}@latest',
    InstallKind.PIPX: f'pipx upgrade {PACKAGE_NAME}',
    InstallKind.PIP: f'pip install -U {PACKAGE_NAME}',
}
# uv and pipx leave a file in the environment of a tool: '.../uv/tools/antidetect/uv-receipt.toml'.
INSTALL_KIND_BY_MARKER_FILE: dict[str, InstallKind] = {
    'uv-receipt.toml': InstallKind.UV_TOOL,
    'pipx_metadata.json': InstallKind.PIPX,
}
DOCKER_MARKER_PATH: Path = Path('/.dockerenv')
# The folder of the uv installer, out of PATH of an app started from a shortcut.
UV_INSTALL_PATH: Path = Path.home() / '.local' / 'bin'
UPDATER_PATH: Path = Path(__file__).resolve().parent / 'updater.py'
UPDATED_TO_ENV = 'ANTIDETECT_UPDATED_TO'
UPDATE_LOG_FILE = 'update.log'
ICONS_PATH: Path = Path(__file__).resolve().parent / 'icons'
DESKTOP_ENTRY_FILE = 'antidetect-browser-solution.desktop'

ROOT_PATH: Path = Path(__file__).resolve().parent.parent
CHECKOUT_DATA_PATH: Path = ROOT_PATH / 'user_data'
CHECKOUT_EXTENSIONS_PATH: Path = ROOT_PATH / 'extensions'
HOME_DATA_DIR = '.antidetect-browser-solution'
DATA_PATH_ENV = 'ANTIDETECT_HOME'
NO_SANDBOX_ENV = 'ANTIDETECT_NO_SANDBOX'
TOKEN_ENV = 'ANTIDETECT_TOKEN'
LOGS_DIR = 'logs'
GUI_LOG_FILE = 'gui.log'
NATIVE_WINDOW_PLATFORMS: frozenset[str] = frozenset({
    'win32',
    'darwin',
})

PROFILES_DIR = 'profiles'
PROFILE_FILE = 'profile.json'
PROXIES_FILE = 'proxies.json'
SETTINGS_FILE = 'settings.json'
BROWSER_DIR = 'browser'
DEVTOOLS_PORT_FILE = 'DevToolsActivePort'
EXTENSIONS_DIR = 'extensions'
LEGACY_PICKLE_FILE = 'profiles.pkl'
LEGACY_STATE_FILE = 'legacy.json'

PROXY_SCHEMES: frozenset[str] = frozenset({
    'http',
    'https',
    'socks5',
    'socks5h',
})
# Sellers write https:// for an HTTP proxy that tunnels HTTPS, not for TLS to the proxy itself.
PROXY_SCHEME_BY_ALIAS: dict[str, str] = {
    'https': 'http',
    'socks5h': 'socks5',
}

GEO_SOURCE_URL_BY_NAME: dict[str, str] = {
    'ipwho.is': 'https://ipwho.is/',
    'ipinfo.io': 'https://ipinfo.io/json',
    'ip-api.com': 'http://ip-api.com/json/?fields=status,query,countryCode,timezone,lat,lon,city',
}
# Through a proxy these come only when the proxy itself does not take the connection.
PROXY_DOWN_ERRORS: tuple[type[Exception], ...] = (
    aiohttp.ClientProxyConnectionError,
    aiohttp.ConnectionTimeoutError,
    ProxyConnectionError,
    ProxyTimeoutError,
)
PROXY_REFUSAL_ERRORS: tuple[type[Exception], ...] = (
    aiohttp.ClientHttpProxyError,
    ProxyError,
)
GEO_FAILURE_BY_ERROR: dict[type[Exception], str] = {
    aiohttp.ConnectionTimeoutError: 'the proxy does not answer',
    ProxyTimeoutError: 'the proxy does not answer',
    aiohttp.ClientProxyConnectionError: 'cannot connect to the proxy',
    ProxyConnectionError: 'cannot connect to the proxy',
    aiohttp.ClientHttpProxyError: 'the proxy refused',
    ProxyError: 'the proxy refused',
    TimeoutError: 'timed out',
    aiohttp.ClientError: 'connection broke',
    ValueError: 'unexpected answer',
    KeyError: 'unexpected answer',
}

LANGUAGE_BY_COUNTRY: dict[str, str] = {
    'AE': 'ar-AE',
    'AM': 'hy-AM',
    'AR': 'es-AR',
    'AT': 'de-AT',
    'AU': 'en-AU',
    'BE': 'fr-BE',
    'BG': 'bg-BG',
    'BR': 'pt-BR',
    'BY': 'ru-BY',
    'CA': 'en-CA',
    'CH': 'de-CH',
    'CL': 'es-CL',
    'CN': 'zh-CN',
    'CO': 'es-CO',
    'CY': 'el-CY',
    'CZ': 'cs-CZ',
    'DE': 'de-DE',
    'DK': 'da-DK',
    'EE': 'et-EE',
    'EG': 'ar-EG',
    'ES': 'es-ES',
    'FI': 'fi-FI',
    'FR': 'fr-FR',
    'GB': 'en-GB',
    'GE': 'ka-GE',
    'GR': 'el-GR',
    'HK': 'zh-HK',
    'HR': 'hr-HR',
    'HU': 'hu-HU',
    'ID': 'id-ID',
    'IE': 'en-IE',
    'IL': 'he-IL',
    'IN': 'en-IN',
    'IT': 'it-IT',
    'JP': 'ja-JP',
    'KR': 'ko-KR',
    'KZ': 'ru-KZ',
    'LT': 'lt-LT',
    'LU': 'fr-LU',
    'LV': 'lv-LV',
    'MX': 'es-MX',
    'MY': 'ms-MY',
    'NG': 'en-NG',
    'NL': 'nl-NL',
    'NO': 'nb-NO',
    'NZ': 'en-NZ',
    'PE': 'es-PE',
    'PH': 'en-PH',
    'PL': 'pl-PL',
    'PT': 'pt-PT',
    'RO': 'ro-RO',
    'RS': 'sr-RS',
    'RU': 'ru-RU',
    'SA': 'ar-SA',
    'SE': 'sv-SE',
    'SG': 'en-SG',
    'SI': 'sl-SI',
    'SK': 'sk-SK',
    'TH': 'th-TH',
    'TR': 'tr-TR',
    'TW': 'zh-TW',
    'UA': 'uk-UA',
    'US': 'en-US',
    'VN': 'vi-VN',
    'ZA': 'en-ZA',
}

CHROME_PATHS_BY_PLATFORM: dict[str, tuple[str, ...]] = {
    'darwin': (
        '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
    ),
    'linux': (
        '/opt/google/chrome/chrome',
        '/usr/bin/google-chrome',
        '/usr/bin/google-chrome-stable',
    ),
    # Chrome installed without admin rights lives in LOCALAPPDATA: patchright looks there too.
    'win32': (
        r'${LOCALAPPDATA}\Google\Chrome\Application\chrome.exe',
        r'${PROGRAMFILES}\Google\Chrome\Application\chrome.exe',
        r'${PROGRAMFILES(X86)}\Google\Chrome\Application\chrome.exe',
    ),
}

ABS_PATHS_BY_PLATFORM: dict[str, tuple[str, ...]] = {
    'darwin': (
        '/Applications/abs.app/Contents/MacOS/abs',
        '~/Applications/abs.app/Contents/MacOS/abs',
    ),
}
ABS_MISSING_HINT = 'abs is not downloaded: get it in Settings or run antidetect abs install'
ABS_INSTALL_PATH: Path = Path.home() / HOME_DATA_DIR / 'abs'
# The copy of the driver of patchright without the traces of automation, see antidetect/driver.py.
DRIVER_DIR: Path = Path.home() / HOME_DATA_DIR / 'driver'
DRIVER_PATCHED_MARKER = 'ANTIDETECT_PATCHED'
DRIVER_LOCAL_BROWSERS = '.local-browsers'
# antidetect/focus.py: the state of a tab Chrome hides in the background.
FOCUS_VISIBILITY_SCRIPT = 'document.visibilityState'
FOCUS_HIDDEN_STATE = 'hidden'
FOCUS_CHECK_TIMEOUT_S = 5
# wait_for_function with real focus polls this often instead of on every animation frame.
FOCUS_POLLING_MS = 100
ABS_DOWNLOADS_DIR = '.downloads'
ABS_PARTIAL_PREFIX = '.partial-'
ABS_RELEASES_URL = (
    'https://api.github.com/repos/MaestroOfAutomation/AntidetectBrowserSolution/releases'
    '?per_page=100'
)
ABS_TAG_PREFIX = 'abs-'
ABS_ARCHIVE_SUFFIX = '.tar.xz'
ABS_TARGET_BY_SYSTEM: dict[tuple[str, str], str] = {
    ('darwin', 'arm64'): 'macos-arm64',
}
ABS_BINARY_BY_PLATFORM: dict[str, str] = {
    'darwin': 'abs.app/Contents/MacOS/abs',
}
ABS_APP_DIR = 'abs.app'
ABS_APP_BINARY = 'Contents/MacOS/abs'
ABS_FRAMEWORK_PATH = 'Contents/Frameworks/abs Framework.framework'
CHROME_FRAMEWORK_PATH = 'Contents/Frameworks/Google Chrome Framework.framework'
WIDEVINE_DIR = 'WidevineCdm'
MODEL_LIBRARY_FILE = 'liboptimization_guide_internal.dylib'
GITHUB_API_HEADERS: dict[str, str] = {
    'Accept': 'application/vnd.github+json',
    'User-Agent': PACKAGE_NAME,
    'X-GitHub-Api-Version': '2022-11-28',
}
# With a seed abs keeps navigator.webdriver false by itself. Without this switch Chrome raises no
# bar about unsupported switches, and --test-type, which hides the bar, takes the 19 Google voices
# out of speechSynthesis.getVoices(): fingerprint.com flags noise of abs as anti_detect_browser.
ABS_REMOVED_DEFAULT_ARGS: tuple[str, ...] = ('--disable-blink-features=AutomationControlled',)
# Playwright adds this switch for a SOCKS5 proxy, word for word. Chrome shows a bar about an
# unsupported switch over the page, which takes the height of the window from the page. A SOCKS5
# proxy resolves the names of the pages itself: without the switch Chrome looks up names only in
# its cache and the hosts file.
SOCKS_RESOLVER_RULES_ARG = '--host-resolver-rules="MAP * ~NOTFOUND , EXCLUDE {host}"'
# From this build abs logs in to a SOCKS5 proxy by itself, with the login of ABS_SOCKS5_PROXY, and
# sends the UDP of WebRTC through the proxy, showing the exit IP of ABS_WEBRTC_IP as its network.
# The version of an own build of the settings is unknown: it keeps the relay.
ABS_PROXY_VERSION: tuple[int, ...] = (159, 0, 8154, 59, 3)
ABS_SOCKS5_PROXY_ENV = 'ABS_SOCKS5_PROXY'
ABS_WEBRTC_IP_ENV = 'ABS_WEBRTC_IP'
# Seeds that abs reads as none, and then it ignores the whole identity file.
SEED_OFF_VALUES: frozenset[str] = frozenset({'off', 'false', '0', 'disable', 'disabled'})
FINGERPRINT_FILE = 'fingerprint.json'
FINGERPRINT_PLATFORM_BY_SYSTEM: dict[str, FingerprintPlatform] = {
    'darwin': FingerprintPlatform.MACOS,
    'linux': FingerprintPlatform.LINUX,
    'win32': FingerprintPlatform.WINDOWS,
}
# Strings as Chrome reports them through WEBGL_debug_renderer_info: kWindowsGpus, kLinuxGpus
# of abs.
WINDOWS_RTX_3060 = (
    'ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 (0x00002504) Direct3D11 vs_5_0 ps_5_0, D3D11)'
)
WINDOWS_GTX_1650 = (
    'ANGLE (NVIDIA, NVIDIA GeForce GTX 1650 (0x00001F82) Direct3D11 vs_5_0 ps_5_0, D3D11)'
)
WINDOWS_UHD_620 = (
    'ANGLE (Intel, Intel(R) UHD Graphics 620 (0x00005917) Direct3D11 vs_5_0 ps_5_0, D3D11)'
)
WINDOWS_RADEON = (
    'ANGLE (AMD, AMD Radeon(TM) Graphics (0x00001638) Direct3D11 vs_5_0 ps_5_0, D3D11)'
)
LINUX_UHD_620 = 'ANGLE (Intel, Mesa Intel(R) UHD Graphics 620 (KBL GT2), OpenGL 4.6)'
LINUX_GTX_1660_SUPER = (
    'ANGLE (NVIDIA Corporation, NVIDIA GeForce GTX 1660 SUPER/PCIe/SSE2, OpenGL 4.5.0)'
)
# Devices of the identity of another OS. The macOS ones are kMacs of abs in its order: abs takes
# the menu bar height of the Mac it draws itself, so Auto has to draw the same one.
DEVICE_PRESETS_BY_PLATFORM: dict[FingerprintPlatform, tuple[DevicePreset, ...]] = {
    FingerprintPlatform.WINDOWS: (
        DevicePreset(
            name='windows-rtx-3060',
            label='Desktop · NVIDIA GeForce RTX 3060',
            gpu_renderer=WINDOWS_RTX_3060,
            hardware_concurrency=12,
            device_memory=16,
            screen_width=1920,
            screen_height=1080,
        ),
        DevicePreset(
            name='windows-rtx-3060-qhd',
            label='Desktop · NVIDIA GeForce RTX 3060 · 2560 × 1440',
            gpu_renderer=WINDOWS_RTX_3060,
            hardware_concurrency=16,
            device_memory=32,
            screen_width=2560,
            screen_height=1440,
        ),
        DevicePreset(
            name='windows-gtx-1650',
            label='Desktop · NVIDIA GeForce GTX 1650',
            gpu_renderer=WINDOWS_GTX_1650,
            hardware_concurrency=8,
            device_memory=16,
            screen_width=1920,
            screen_height=1080,
        ),
        DevicePreset(
            name='windows-uhd-620',
            label='Laptop · Intel UHD Graphics 620',
            gpu_renderer=WINDOWS_UHD_620,
            hardware_concurrency=8,
            device_memory=8,
            screen_width=1536,
            screen_height=864,
        ),
        DevicePreset(
            name='windows-uhd-620-hd',
            label='Laptop · Intel UHD Graphics 620 · 1366 × 768',
            gpu_renderer=WINDOWS_UHD_620,
            hardware_concurrency=4,
            device_memory=8,
            screen_width=1366,
            screen_height=768,
        ),
        DevicePreset(
            name='windows-radeon',
            label='Laptop · AMD Radeon Graphics',
            gpu_renderer=WINDOWS_RADEON,
            hardware_concurrency=12,
            device_memory=16,
            screen_width=1920,
            screen_height=1080,
        ),
    ),
    FingerprintPlatform.MACOS: (
        DevicePreset(
            name='macbook-air-13-m1-8',
            label='MacBook Air 13″ · M1 · 8 GB',
            gpu_renderer='ANGLE (Apple, ANGLE Metal Renderer: Apple M1, Unspecified Version)',
            hardware_concurrency=8,
            device_memory=8,
            screen_width=1440,
            screen_height=900,
        ),
        DevicePreset(
            name='macbook-air-13-m1-16',
            label='MacBook Air 13″ · M1 · 16 GB',
            gpu_renderer='ANGLE (Apple, ANGLE Metal Renderer: Apple M1, Unspecified Version)',
            hardware_concurrency=8,
            device_memory=16,
            screen_width=1440,
            screen_height=900,
        ),
        DevicePreset(
            name='macbook-air-136-m2-8',
            label='MacBook Air 13.6″ · M2 · 8 GB',
            gpu_renderer='ANGLE (Apple, ANGLE Metal Renderer: Apple M2, Unspecified Version)',
            hardware_concurrency=8,
            device_memory=8,
            screen_width=1470,
            screen_height=956,
        ),
        DevicePreset(
            name='macbook-air-136-m2-16',
            label='MacBook Air 13.6″ · M2 · 16 GB',
            gpu_renderer='ANGLE (Apple, ANGLE Metal Renderer: Apple M2, Unspecified Version)',
            hardware_concurrency=8,
            device_memory=16,
            screen_width=1470,
            screen_height=956,
        ),
        DevicePreset(
            name='macbook-air-136-m3-16',
            label='MacBook Air 13.6″ · M3 · 16 GB',
            gpu_renderer='ANGLE (Apple, ANGLE Metal Renderer: Apple M3, Unspecified Version)',
            hardware_concurrency=8,
            device_memory=16,
            screen_width=1470,
            screen_height=956,
        ),
        DevicePreset(
            name='macbook-air-136-m4-16',
            label='MacBook Air 13.6″ · M4 · 16 GB',
            gpu_renderer='ANGLE (Apple, ANGLE Metal Renderer: Apple M4, Unspecified Version)',
            hardware_concurrency=10,
            device_memory=16,
            screen_width=1470,
            screen_height=956,
        ),
        DevicePreset(
            name='macbook-pro-14-m1-pro-16',
            label='MacBook Pro 14″ · M1 Pro · 16 GB',
            gpu_renderer='ANGLE (Apple, ANGLE Metal Renderer: Apple M1 Pro, Unspecified Version)',
            hardware_concurrency=10,
            device_memory=16,
            screen_width=1512,
            screen_height=982,
        ),
        DevicePreset(
            name='macbook-pro-14-m2-pro-16',
            label='MacBook Pro 14″ · M2 Pro · 16 GB',
            gpu_renderer='ANGLE (Apple, ANGLE Metal Renderer: Apple M2 Pro, Unspecified Version)',
            hardware_concurrency=10,
            device_memory=16,
            screen_width=1512,
            screen_height=982,
        ),
        DevicePreset(
            name='macbook-pro-14-m3-8',
            label='MacBook Pro 14″ · M3 · 8 GB',
            gpu_renderer='ANGLE (Apple, ANGLE Metal Renderer: Apple M3, Unspecified Version)',
            hardware_concurrency=8,
            device_memory=8,
            screen_width=1512,
            screen_height=982,
        ),
        DevicePreset(
            name='macbook-pro-14-m3-pro-16',
            label='MacBook Pro 14″ · M3 Pro · 16 GB',
            gpu_renderer='ANGLE (Apple, ANGLE Metal Renderer: Apple M3 Pro, Unspecified Version)',
            hardware_concurrency=11,
            device_memory=16,
            screen_width=1512,
            screen_height=982,
        ),
        DevicePreset(
            name='macbook-pro-14-m4-16',
            label='MacBook Pro 14″ · M4 · 16 GB',
            gpu_renderer='ANGLE (Apple, ANGLE Metal Renderer: Apple M4, Unspecified Version)',
            hardware_concurrency=10,
            device_memory=16,
            screen_width=1512,
            screen_height=982,
        ),
        DevicePreset(
            name='macbook-pro-14-m4-pro-16',
            label='MacBook Pro 14″ · M4 Pro · 16 GB',
            gpu_renderer='ANGLE (Apple, ANGLE Metal Renderer: Apple M4 Pro, Unspecified Version)',
            hardware_concurrency=12,
            device_memory=16,
            screen_width=1512,
            screen_height=982,
        ),
        DevicePreset(
            name='macbook-pro-16-m1-max-32',
            label='MacBook Pro 16″ · M1 Max · 32 GB',
            gpu_renderer='ANGLE (Apple, ANGLE Metal Renderer: Apple M1 Max, Unspecified Version)',
            hardware_concurrency=10,
            device_memory=32,
            screen_width=1728,
            screen_height=1117,
        ),
        DevicePreset(
            name='macbook-pro-16-m3-max-32',
            label='MacBook Pro 16″ · M3 Max · 32 GB',
            gpu_renderer='ANGLE (Apple, ANGLE Metal Renderer: Apple M3 Max, Unspecified Version)',
            hardware_concurrency=14,
            device_memory=32,
            screen_width=1728,
            screen_height=1117,
        ),
        DevicePreset(
            name='macbook-pro-16-m4-pro-32',
            label='MacBook Pro 16″ · M4 Pro · 32 GB',
            gpu_renderer='ANGLE (Apple, ANGLE Metal Renderer: Apple M4 Pro, Unspecified Version)',
            hardware_concurrency=14,
            device_memory=32,
            screen_width=1728,
            screen_height=1117,
        ),
        DevicePreset(
            name='imac-24-m1-8',
            label='iMac 24″ · M1 · 8 GB',
            gpu_renderer='ANGLE (Apple, ANGLE Metal Renderer: Apple M1, Unspecified Version)',
            hardware_concurrency=8,
            device_memory=8,
            screen_width=2240,
            screen_height=1260,
        ),
        DevicePreset(
            name='imac-24-m3-16',
            label='iMac 24″ · M3 · 16 GB',
            gpu_renderer='ANGLE (Apple, ANGLE Metal Renderer: Apple M3, Unspecified Version)',
            hardware_concurrency=8,
            device_memory=16,
            screen_width=2240,
            screen_height=1260,
        ),
        DevicePreset(
            name='mac-mini-m2-8',
            label='Mac mini · M2 · 8 GB · 1920 × 1080 display',
            gpu_renderer='ANGLE (Apple, ANGLE Metal Renderer: Apple M2, Unspecified Version)',
            hardware_concurrency=8,
            device_memory=8,
            screen_width=1920,
            screen_height=1080,
        ),
        DevicePreset(
            name='mac-mini-m4-16',
            label='Mac mini · M4 · 16 GB · 2560 × 1440 display',
            gpu_renderer='ANGLE (Apple, ANGLE Metal Renderer: Apple M4, Unspecified Version)',
            hardware_concurrency=10,
            device_memory=16,
            screen_width=2560,
            screen_height=1440,
        ),
        DevicePreset(
            name='mac-studio-m2-max-32',
            label='Mac Studio · M2 Max · 32 GB · 2560 × 1440 display',
            gpu_renderer='ANGLE (Apple, ANGLE Metal Renderer: Apple M2 Max, Unspecified Version)',
            hardware_concurrency=12,
            device_memory=32,
            screen_width=2560,
            screen_height=1440,
        ),
    ),
    FingerprintPlatform.LINUX: (
        DevicePreset(
            name='linux-uhd-620',
            label='Laptop · Intel UHD Graphics 620',
            gpu_renderer=LINUX_UHD_620,
            hardware_concurrency=8,
            device_memory=16,
            screen_width=1920,
            screen_height=1080,
        ),
        DevicePreset(
            name='linux-gtx-1660-super',
            label='Desktop · NVIDIA GeForce GTX 1660 SUPER',
            gpu_renderer=LINUX_GTX_1660_SUPER,
            hardware_concurrency=16,
            device_memory=16,
            screen_width=2560,
            screen_height=1440,
        ),
    ),
}
# kSaltDevice of abs: the salt of its own draw of a Mac.
DEVICE_SALT = 6
# Keys of the identity file that a device sets.
DEVICE_KEYS: tuple[str, ...] = (
    'gpu_renderer',
    'hardware_concurrency',
    'device_memory',
    'screen_width',
    'screen_height',
)
HARDWARE_CONCURRENCY_CHOICES: tuple[int, ...] = (2, 4, 6, 8, 10, 11, 12, 14, 16, 20, 24, 32)
# Chrome 158 reports 2..32 GB on desktop (approximated_device_memory.cc).
DEVICE_MEMORY_CHOICES: tuple[int, ...] = (2, 4, 8, 16, 32)
# Height that abs takes from its screen for the taskbar: Windows 11 at 100 %, the macOS menu bar
# and dock.
TASKBAR_HEIGHT_BY_PLATFORM: dict[FingerprintPlatform, int] = {
    FingerprintPlatform.WINDOWS: 48,
    FingerprintPlatform.MACOS: 95,
    FingerprintPlatform.LINUX: 0,
}
# Keys of the identity file of abs: its --fingerprint-* switches without the prefix.
FINGERPRINT_KEYS: frozenset[str] = frozenset({
    'accept_lang',
    'audio_base_latency',
    'audio_sample_rate',
    'battery',
    'brand',
    'brand_version',
    'color_depth',
    'color_gamut',
    'device_memory',
    'disable_spoofing',
    'font_aliases',
    'fonts',
    'force_device_scale_factor',
    'geolocation',
    'gpu_renderer',
    'gpu_vendor',
    'hardware_concurrency',
    'hdr',
    'keyboard_layout',
    'lang',
    'locale',
    'media_devices',
    'noise',
    'noise_scope',
    'platform',
    'platform_version',
    'screen_height',
    'screen_width',
    'scrollbars',
    'seed',
    'taskbar_height',
    'timezone',
    'voices',
    'webauthn_platform',
    'webgl_extensions',
    'webgl_parameters',
    'webgpu',
    'webgpu_architecture',
    'webgpu_vendor',
    'webrtc_ip',
})

# patchright without its Chromium: "Executable doesn't exist at …/chromium-1248/…" and a boxed hint.
MISSING_EXECUTABLE_TEXT = "Executable doesn't exist"
CHROMIUM_MISSING_HINT = (
    'Chromium is not downloaded: press Download in Settings or run antidetect browsers --install'
)
# PLAYWRIGHT_BROWSERS_PATH moves the browsers of patchright, "0" puts them inside the package.
BROWSERS_PATH_ENV = 'PLAYWRIGHT_BROWSERS_PATH'
LIBRARY_PATH_ENV = 'LD_LIBRARY_PATH'
ORIGINAL_LIBRARY_PATH_ENV = 'LD_LIBRARY_PATH_ORIG'
BROWSERS_DIR = 'ms-playwright'
# The driver writes this file into chromium-<revision>/ when a download completes.
INSTALLATION_MARKER_FILE = 'INSTALLATION_COMPLETE'

# Humanize of the library: channels myuri drives, and the page functions of its host.
HUMANIZE_CHANNELS: tuple[str, ...] = ('mouse', 'keyboard', 'scroll')
HUMANIZE_MISSING_HINT = 'humanize needs myuri: pip install "antidetect[humanize]"'
HUMANIZE_VIEWPORT_JS = '() => [innerWidth, innerHeight]'
# The client origin of an element in its frame, null in the top window, whose viewport is the page.
HUMANIZE_FRAME_ORIGIN_JS = (
    'e => { if (window === window.top) return null; '
    'const r = e.getBoundingClientRect(); return [r.x, r.y]; }'
)
# Moves sent before waiting for their answers: a path keeps the rate of a mouse, not of frames.
HUMANIZE_MAX_PENDING_MOVES = 64

# Identity for an HTTP client: curl_cffi target and the navigator values of the headers.
HTTP_IDENTITY_IMPERSONATE = 'chrome'
# A secure context for the Client Hints, fulfilled in the browser without a request.
HTTP_IDENTITY_PAGE_URL = 'https://identity.invalid/'
HTTP_IDENTITY_MISSING_HINT = 'The HTTP session needs curl_cffi: pip install "antidetect[http]"'
HTTP_IDENTITY_JS = (
    '() => { const data = navigator.userAgentData; return { userAgent: navigator.userAgent, '
    'brands: data ? data.brands : [], mobile: data ? data.mobile : false, '
    'platform: data ? data.platform : "", languages: [...navigator.languages] }; }'
)

# Lean profiles: tabs of one site share one renderer (-18 % memory with two tabs per site), and
# a new profile skips the In-App Payments app (-112 MB idle), which sites cannot reach. Pages see
# neither. --disable-default-apps goes only to the first start, as it decides what gets installed.
LEAN_ARGS: tuple[str, ...] = ('--process-per-site',)
LEAN_FIRST_START_ARGS: tuple[str, ...] = ('--disable-default-apps',)

# Switches patchright adds for test runs: a user's Chrome has none of them, and without field
# trials and background networking Chrome sends no X-Client-Data and keeps stale components.
REMOVED_DEFAULT_ARGS: tuple[str, ...] = (
    '--disable-extensions',
    '--disable-field-trial-config',
    '--disable-background-networking',
    '--disable-background-timer-throttling',
    '--disable-backgrounding-occluded-windows',
    '--disable-renderer-backgrounding',
    '--force-color-profile=srgb',
    '--disable-hang-monitor',
    '--disable-prompt-on-repost',
    '--export-tagged-pdf',
    '--hide-scrollbars',
    '--mute-audio',
    '--blink-settings=primaryHoverType=2,availableHoverTypes=2,primaryPointerType=4,availablePointerTypes=4',
)

WINDOW_SIZES: tuple[tuple[int, int], ...] = (
    (1280, 720),
    (1280, 800),
    (1366, 768),
    (1440, 900),
    (1536, 864),
    (1600, 900),
    (1680, 1050),
    (1920, 1080),
)

IGNORED_TAB_PREFIXES: tuple[str, ...] = (
    'about:',
    'chrome:',
    'chrome-extension:',
    'devtools:',
    'edge:',
)

LOCAL_HOSTS: frozenset[str] = frozenset({
    '127.0.0.1',
    'localhost',
    '::1',
})
TOKEN_COOKIE = 'antidetect_token'

SOCKS_VERSION = 5
SOCKS_REPLY_SUCCEEDED = 0
SOCKS_REPLY_FAILURE = 1
SOCKS_REPLY_COMMAND_NOT_SUPPORTED = 7
SOCKS_COMMAND_CONNECT = 1
SOCKS_COMMAND_UDP_ASSOCIATE = 3
SOCKS_METHOD_NO_AUTH = 0
SOCKS_METHOD_PASSWORD = 2
SOCKS_METHOD_REFUSED = 0xFF
SOCKS_ADDRESS_IPV4 = 1
SOCKS_ADDRESS_DOMAIN = 3
SOCKS_ADDRESS_IPV6 = 4

LEGACY_MODULE_PREFIXES: tuple[str, ...] = (
    'profile_manager',
    'browserforge',
)
LEGACY_SAFE_GLOBALS: frozenset[tuple[str, str]] = frozenset({
    ('builtins', 'bytearray'),
    ('builtins', 'dict'),
    ('builtins', 'frozenset'),
    ('builtins', 'list'),
    ('builtins', 'object'),
    ('builtins', 'set'),
    ('builtins', 'tuple'),
    ('collections', 'OrderedDict'),
    ('copyreg', '_reconstructor'),
    ('datetime', 'date'),
    ('datetime', 'datetime'),
    ('datetime', 'timedelta'),
    ('datetime', 'timezone'),
})
CLONED_PROFILE_FIELDS: frozenset[str] = frozenset({
    'browser',
    'cdp',
    'extensions',
    'fingerprint_platform',
    'geolocation',
    'language',
    'notes',
    'proxy_id',
    'start_urls',
    'tags',
    'timezone',
    'webrtc',
    'window_height',
    'window_width',
})
LEGACY_TAG = '1.x'

WEBRTC_PROXY_ONLY_POLICY = 'disable_non_proxied_udp'
PATCHRIGHT_FEATURES_START = 'disabledFeatures = ['
PATCHRIGHT_FEATURES_END = '].filter((feature) => feature && feature !== "MediaRouter")'

# A content script in its world: send() queues until Python gives the world its binding and calls
# the flush, see antidetect/content.py. Placeholders: binding, flush (JSON strings), script.
CONTENT_SOURCE_TEMPLATE = """(() => {{
  const queue = [];
  const deliver = data => {{
    const binding = globalThis[{binding}];
    if (typeof binding !== 'function') return false;
    try {{ binding(data); }} catch {{}}
    return true;
  }};
  const send = value => {{
    // JSON.stringify gives undefined for a function or a symbol: that goes as null.
    const data = JSON.stringify(value) ?? 'null';
    if (queue.length || !deliver(data)) queue.push(data);
  }};
  Object.defineProperty(globalThis, {flush}, {{
    value: () => {{ while (queue.length && deliver(queue[0])) queue.shift(); }},
    configurable: true,
  }});
  (send => {{
{script}
  }})(send);
}})();"""

# antidetect.wait_for_function: the defaults of Playwright for the timeout, a poll every 100 ms,
# every 16 ms for polling='raf', as often as a screen of 60 Hz paints.
PAGE_WORLD_TIMEOUT_MS = 30_000
PAGE_WORLD_POLLING_MS = 100
PAGE_WORLD_FRAME_MS = 16
# The condition of antidetect.wait_for_function in the isolated world, with the truth of JavaScript:
# an expression gives its value, a function is called with arg, as page.wait_for_function does.
PAGE_WORLD_WAIT_SCRIPT = r"""async ([source, arg]) => {
  const text = /^(async)?\s*function(\s|\()/.test(source.trim()) ? `(${source})` : source;
  let value = await (0, eval)(text);
  if (typeof value === 'function') value = await value(arg);
  return value ? [true, value] : [false, null];
}"""
# Errors of evaluate during a navigation: the condition is polled again in the new document.
PAGE_WORLD_RETRIED_ERRORS = (
    'Execution context was destroyed',
    'Cannot find context with specified id',
)
