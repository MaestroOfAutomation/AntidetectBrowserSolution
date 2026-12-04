from pathlib import Path

import aiohttp
from aiohttp_socks import ProxyConnectionError, ProxyError, ProxyTimeoutError

from antidetect.structures import InstallKind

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
