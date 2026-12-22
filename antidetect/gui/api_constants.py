from patchright.async_api import Error as PlaywrightError

from antidetect.browser import BrowserUnavailableError, FingerprintConfigError
from antidetect.constants import TOKEN_COOKIE, TOKEN_ENV
from antidetect.cookie_files import CookieFormatError
from antidetect.cookie_jar import UnreadableCookiesError
from antidetect.display import VirtualDisplayError
from antidetect.extensions import ExtensionNotFoundError
from antidetect.geo import GeoLookupError
from antidetect.gui.api_structures import ErrorCode, ErrorFact
from antidetect.gui.constants import REPOSITORY_URL
from antidetect.manager import (
    ProfileAlreadyRunningError,
    ProfileStartCancelledError,
)
from antidetect.profile_writer import IdentityConflictError
from antidetect.proxy import ProxyFormatError
from antidetect.relay import RelayError
from antidetect.sticky import StickySessionError, StickyTemplateError
from antidetect.store import (
    DuplicateNameError,
    DuplicateProxyError,
    ProfileNotFoundError,
    ProxyNotFoundError,
    ProxyPortsTakenError,
)
from antidetect.structures import CookieFormat, ExitFailure

TOKEN_REQUIRED_TEXT = (
    'Token required: send the X-Token header or open this address with ?token=<token> once.'
)
NOT_LOCAL_TEXT = 'Without --token only http://127.0.0.1 and http://localhost are served.'
FOREIGN_LINK_TEXT = (
    'A link of another site cannot open the API. Paste the address into the address bar.'
)
PROGRAM_PATHS: tuple[str, ...] = ('/api/', '/cdp')
MISSING_PROFILE_HINT = 'GET /api/profiles lists all, PUT /api/profiles/<name> makes one'
NAMELESS_ADDRESS_TEXT = (
    'No profile name in the address: write /cdp/<name>, or /cdp without the last slash for a '
    'profile that vanishes with the script'
)
# The first type that fits names the error: a failed proxy lookup is an OSError too.
ERROR_CODE_BY_TYPE: tuple[tuple[type[Exception], ErrorCode], ...] = (
    (ProfileNotFoundError, ErrorCode.PROFILE_NOT_FOUND),
    (ProxyNotFoundError, ErrorCode.PROXY_GONE),
    (ProxyPortsTakenError, ErrorCode.PROXY_PORTS_TAKEN),
    (DuplicateNameError, ErrorCode.NAME_TAKEN),
    (DuplicateProxyError, ErrorCode.PROXY_TAKEN),
    (ProxyFormatError, ErrorCode.BAD_PROXY),
    (IdentityConflictError, ErrorCode.BAD_IDENTITY),
    (FingerprintConfigError, ErrorCode.BAD_IDENTITY),
    (StickyTemplateError, ErrorCode.BAD_TEMPLATE),
    (CookieFormatError, ErrorCode.BAD_COOKIES),
    (UnreadableCookiesError, ErrorCode.COOKIES_UNREADABLE),
    (ExtensionNotFoundError, ErrorCode.BAD_EXTENSION),
    (StickySessionError, ErrorCode.NO_OTHER_EXIT),
    (ProfileStartCancelledError, ErrorCode.START_CANCELLED),
    (ProfileAlreadyRunningError, ErrorCode.OPEN_ELSEWHERE),
    (BrowserUnavailableError, ErrorCode.BROWSER_MISSING),
    (GeoLookupError, ErrorCode.PROXY_FAILED),
    (RelayError, ErrorCode.PROXY_FAILED),
    (VirtualDisplayError, ErrorCode.LAUNCH_FAILED),
    (PlaywrightError, ErrorCode.LAUNCH_FAILED),
    (TimeoutError, ErrorCode.LAUNCH_FAILED),
    (OSError, ErrorCode.DISK_ERROR),
)
ERROR_CODE_BY_EXIT_FAILURE: dict[ExitFailure, ErrorCode] = {
    ExitFailure.DOWN: ErrorCode.PROXY_FAILED,
    ExitFailure.BAD_LOGIN: ErrorCode.PROXY_FAILED,
    ExitFailure.NO_TRAFFIC: ErrorCode.PROXY_FAILED,
    ExitFailure.TOO_MANY: ErrorCode.PROXY_FAILED,
    ExitFailure.DEAD: ErrorCode.EXIT_NOT_CHANGED,
    ExitFailure.TAKEN: ErrorCode.EXIT_NOT_CHANGED,
    ExitFailure.NOT_CHANGED: ErrorCode.EXIT_NOT_CHANGED,
    ExitFailure.BUSY: ErrorCode.PROXY_BUSY,
}
ERROR_FACT_BY_CODE: dict[ErrorCode, ErrorFact] = {
    ErrorCode.BAD_PROXY: ErrorFact(
        status_code=400,
        meaning='The proxy has an unknown form or a hidden password.',
        example=(
            'This is not a proxy. Write socks5://user:pass@host:port, http://host:port, '
            'host:port:user:pass, user:pass@host:port, or the proxy_id of a saved one.'
        ),
    ),
    ErrorCode.BAD_IDENTITY: ErrorFact(
        status_code=400,
        meaning='Browser, OS, device and own keys contradict each other, or abs has no such one.',
        example='windows-rtx-3060 is a windows device, not linux',
    ),
    ErrorCode.BAD_TEMPLATE: ErrorFact(
        status_code=400,
        meaning='The template of the sticky session has no {session}.',
        example='The session template needs {session}',
    ),
    ErrorCode.BAD_COOKIES: ErrorFact(
        status_code=400,
        meaning='The text has no cookies in a known format.',
        example=(
            'This is a Cookie header: it does not say which site a cookie belongs to. Export '
            'JSON or cookies.txt.'
        ),
    ),
    ErrorCode.BAD_EXTENSION: ErrorFact(
        status_code=400,
        meaning='The app has no extension with this name.',
        example='The app has no extension "sample-walet". It has: sample-wallet',
    ),
    ErrorCode.NAME_TAKEN: ErrorFact(
        status_code=400,
        meaning='Another profile has the name.',
        example='Profile shop-1 exists already',
    ),
    ErrorCode.PROXY_TAKEN: ErrorFact(
        status_code=400,
        meaning='Another saved proxy has the address.',
        example='Proxy socks5://user:***@203.0.113.10:1080 is saved already',
    ),
    ErrorCode.NO_OTHER_EXIT: ErrorFact(
        status_code=400,
        meaning='The app has no other exit IP for this profile: nothing was asked or changed.',
        example=(
            'The app cannot change the IP of http://203.0.113.10:8080: add the link that changes '
            'it, or paste an address with a session id or a range of ports.'
        ),
    ),
    ErrorCode.TOKEN_REQUIRED: ErrorFact(
        status_code=401,
        meaning='The app runs with a token and the request has no valid one.',
        example=TOKEN_REQUIRED_TEXT,
    ),
    ErrorCode.NOT_LOCAL: ErrorFact(
        status_code=403,
        meaning=(
            'The app runs without a token and the request is not addressed to this computer or '
            'comes from a page of another site.'
        ),
        example=NOT_LOCAL_TEXT,
    ),
    ErrorCode.PROFILE_NOT_FOUND: ErrorFact(
        status_code=404,
        meaning='No profile has this id or name.',
        example=f'No profile shop-9: {MISSING_PROFILE_HINT}',
    ),
    ErrorCode.PROXY_NOT_FOUND: ErrorFact(
        status_code=404,
        meaning='No saved proxy has this id.',
        example='No proxy 9c1f22ab: GET /api/proxies lists all',
    ),
    ErrorCode.PATH_NOT_FOUND: ErrorFact(
        status_code=404,
        meaning='The API has no such path.',
        example='No path /api/profile/shop-1: GET /api/openapi.json lists all of them',
    ),
    ErrorCode.METHOD_NOT_ALLOWED: ErrorFact(
        status_code=405,
        meaning='The path takes another method.',
        example='/api/profiles/shop-1/start takes POST, not GET',
    ),
    ErrorCode.WAIT_TIMEOUT: ErrorFact(
        status_code=408,
        meaning='The profile did not get into the state in time. Ask again.',
        example='shop-1 is running after 60 seconds, not stopped or failed',
    ),
    ErrorCode.PROFILE_NOT_RUNNING: ErrorFact(
        status_code=409,
        meaning='The browser of the profile is closed.',
        example=(
            'shop-1 is not running: add ?start=true to the address or call '
            'POST /api/profiles/shop-1/start first'
        ),
    ),
    ErrorCode.PROFILE_WITHOUT_CDP: ErrorFact(
        status_code=409,
        meaning='The browser runs without a CDP port: a person started it in the window.',
        example='shop-1 runs without a CDP port: stop it and connect again with ?start=true',
    ),
    ErrorCode.NEEDS_RESTART: ErrorFact(
        status_code=409,
        meaning=(
            'The browser is open with the proxy from before a change, so sites would see the old '
            'IP. Only /cdp/{reference}?start=true answers this.'
        ),
        example='shop-1 is open with its old proxy: POST /api/profiles/shop-1/stop first',
    ),
    ErrorCode.OPEN_ELSEWHERE: ErrorFact(
        status_code=409,
        meaning='The browser of the profile runs in another program.',
        example='shop-1 runs in another program: close it there first',
    ),
    ErrorCode.START_CANCELLED: ErrorFact(
        status_code=409,
        meaning='Somebody stopped the profile while it started.',
        example='Profile shop-1 was stopped while it started',
    ),
    ErrorCode.COOKIES_UNREADABLE: ErrorFact(
        status_code=409,
        meaning=(
            'The browser of the profile cannot read the cookies that it has, an import would '
            'delete them. Nothing was changed.'
        ),
        example=(
            'Cookies of shop-1 that abs cannot read: 3. Another computer or a newer browser saved '
            'them. A start of the profile deletes them for good. Start it once, then import again.'
        ),
    ),
    ErrorCode.PROXY_BUSY: ErrorFact(
        status_code=409,
        meaning=(
            'Other profiles are open through this mobile proxy, and a new IP would change it '
            'there too. The text names them.'
        ),
        example=(
            'A new IP of http://203.0.113.10:8080 would change it in open profiles too: shop-2. '
            'Close them first.'
        ),
    ),
    ErrorCode.PROXY_IN_USE: ErrorFact(
        status_code=409,
        meaning='Profiles have this proxy: give them another one first.',
        example='Profiles have this proxy: shop-1, shop-2. Give them another one first.',
    ),
    ErrorCode.INVALID_REQUEST: ErrorFact(
        status_code=422,
        meaning='A field or a parameter is missing, unknown or has a wrong value.',
        example='No time zone "Europe/Pariss". Write one like Europe/Berlin.',
    ),
    ErrorCode.WEBSOCKET_ONLY: ErrorFact(
        status_code=426,
        meaning='The path is a websocket.',
        example="This address is a websocket: connect_over_cdp('ws://127.0.0.1:8188/cdp/shop-1')",
    ),
    ErrorCode.PROXY_FAILED: ErrorFact(
        status_code=500,
        meaning='The proxy does not work.',
        example=(
            'Proxy socks5://user:***@203.0.113.10:1080 does not work: cannot connect to the proxy'
        ),
    ),
    ErrorCode.PROXY_GONE: ErrorFact(
        status_code=500,
        meaning='The saved proxy of the profile is deleted.',
        example='The saved proxy 9c1f22ab is gone: pick another proxy for the profile',
    ),
    ErrorCode.PROXY_PORTS_TAKEN: ErrorFact(
        status_code=500,
        meaning='Every port of the proxy has another profile.',
        example=(
            'Every port of 203.0.113.10 has another profile. Add ports in the settings of the '
            'proxy.'
        ),
    ),
    ErrorCode.EXIT_NOT_CHANGED: ErrorFact(
        status_code=500,
        meaning='The provider gave no new exit IP that works. The profile keeps the old one.',
        example='The IP of http://203.0.113.10:8080 does not change, it is still 203.0.113.7.',
    ),
    ErrorCode.BROWSER_MISSING: ErrorFact(
        status_code=500,
        meaning='The browser of the profile is not installed.',
        example='abs is not downloaded: get it in Settings or run antidetect abs install',
    ),
    ErrorCode.LAUNCH_FAILED: ErrorFact(
        status_code=500,
        meaning='The browser did not start or does not answer.',
        example='The browser of shop-1 does not answer: stop the profile and start it again',
    ),
    ErrorCode.DISK_ERROR: ErrorFact(
        status_code=500,
        meaning='The app could not write or delete its files.',
        example='[Errno 28] No space left on device',
    ),
}
NO_STORE_HEADERS: dict[str, str] = {'Cache-Control': 'no-store'}
MEDIA_TYPE_BY_COOKIE_FORMAT: dict[CookieFormat, str] = {
    CookieFormat.JSON: 'application/json',
    CookieFormat.NETSCAPE: 'text/plain; charset=utf-8',
}
FONT_TABLE_KEYS: frozenset[str] = frozenset({'font_aliases', 'fonts'})
API_METHODS: tuple[str, ...] = (
    'GET',
    'HEAD',
    'POST',
    'PUT',
    'PATCH',
    'DELETE',
    'OPTIONS',
)
# A list in the address of a throwaway profile: '?tags=shop&tags=paid'.
REPEATED_PARAMETERS: frozenset[str] = frozenset({'extension_names', 'start_urls', 'tags'})
COMMON_ERROR_CODES: tuple[ErrorCode, ...] = (
    ErrorCode.TOKEN_REQUIRED,
    ErrorCode.NOT_LOCAL,
    ErrorCode.INVALID_REQUEST,
)
START_ERROR_CODES: tuple[ErrorCode, ...] = (
    ErrorCode.BAD_IDENTITY,
    ErrorCode.OPEN_ELSEWHERE,
    ErrorCode.START_CANCELLED,
    ErrorCode.PROXY_FAILED,
    ErrorCode.PROXY_GONE,
    ErrorCode.PROXY_PORTS_TAKEN,
    ErrorCode.BROWSER_MISSING,
    ErrorCode.LAUNCH_FAILED,
    ErrorCode.DISK_ERROR,
)
COOKIE_ERROR_CODES: tuple[ErrorCode, ...] = (
    ErrorCode.PROFILE_NOT_FOUND,
    ErrorCode.OPEN_ELSEWHERE,
    ErrorCode.COOKIES_UNREADABLE,
    ErrorCode.BROWSER_MISSING,
    ErrorCode.LAUNCH_FAILED,
    ErrorCode.DISK_ERROR,
)
WRITE_ERROR_CODES: tuple[ErrorCode, ...] = (
    ErrorCode.BAD_PROXY,
    ErrorCode.BAD_IDENTITY,
    ErrorCode.BAD_EXTENSION,
    ErrorCode.NAME_TAKEN,
)

API_DESCRIPTION = (
    'Profiles of AntidetectBrowserSolution over HTTP and their browsers over CDP.\n\n'
    'The API listens on the GUI port, by default http://127.0.0.1:8188. Without a token it '
    'serves only requests addressed to localhost and refuses web pages of other sites. With '
    '`--token` or `ANTIDETECT_TOKEN` every request needs the token.\n\n'
    '**The browser of a profile is a websocket**, which OpenAPI does not describe:\n\n'
    '- `ws://127.0.0.1:8188/cdp/{reference}?start=true&headless=true&stop=true` starts the '
    'profile, connects to it and closes it when the client leaves. `start`, `headless` '
    '(`true`, `false` or `virtual`), `stop` and `raw` are `false` by default, without `start` the '
    'profile has to run already. `headless=true` is for profiles on abs, on Linux for Google '
    'Chrome and Chromium too: on macOS and Windows sites can notice that those have no window.\n'
    '- `ws://127.0.0.1:8188/cdp?os=windows&headless=true` makes a throwaway profile, which '
    'vanishes with its data when the client leaves. It takes the fields of a profile as '
    'parameters, except `window` and `fingerprint_config`.\n\n'
    'Give both to `connect_over_cdp` of Playwright with `timeout=120_000`: the check of a slow '
    'proxy takes up to 45 seconds. The relay hides Playwright and Puppeteer from pages, '
    '`raw=true` turns that off. A refused handshake answers with the status and the body of an '
    'error of this API.\n\n'
    'An error answer is `{"detail": "<text for a person>", "code": "<stable name>"}`. A 422 '
    'answer has a list of wrong fields in `detail`. An unknown field or parameter is a 422 too. '
    'No GET changes anything.'
)
API_CONTACT: dict[str, str] = {
    'name': 'GitHub issues',
    'url': f'{REPOSITORY_URL}/issues',
}
API_TAGS: list[dict[str, str]] = [
    {
        'name': 'profiles',
        'description': 'Create, change, start, stop and delete profiles.',
    },
    {
        'name': 'proxies',
        'description': 'Add, check, rotate and delete saved proxies.',
    },
    {
        'name': 'app',
        'description': 'What this app can do: its version, browsers and devices.',
    },
]
API_SERVERS: list[dict[str, str]] = [
    {
        'url': 'http://127.0.0.1:8188',
        'description': 'Default address of the app',
    },
]
API_SECURITY_SCHEMES: dict[str, dict[str, str]] = {
    'token_header': {
        'type': 'apiKey',
        'in': 'header',
        'name': 'X-Token',
        'description': f'Token of --token or {TOKEN_ENV}.',
    },
    'token_query': {
        'type': 'apiKey',
        'in': 'query',
        'name': 'token',
        'description': 'The same token in the address. The answer sets the token cookie.',
    },
    'token_cookie': {
        'type': 'apiKey',
        'in': 'cookie',
        'name': TOKEN_COOKIE,
        'description': 'Cookie that the answer to a request with ?token= sets.',
    },
}
API_SECURITY: list[dict[str, list[str]]] = [
    {},
    {'token_header': []},
    {'token_query': []},
    {'token_cookie': []},
]
START_DESCRIPTION = (
    'Start the browser of a profile with CDP on and answer when it runs. A running profile is '
    'returned as it is. Connect Playwright or Puppeteer to its connect_url. The check of a slow '
    'proxy takes up to 45 seconds: give the request 2 minutes.'
)
