from patchright.async_api import Error as PlaywrightError
from pydantic import JsonValue

from antidetect.ai.service import AiUnavailableError
from antidetect.browser import (
    BrowserUnavailableError,
    FingerprintConfigError,
    OlderBrowserError,
)
from antidetect.constants import (
    AI_WORKS_THERE_TEXT,
    EMPTY_IMPORT_TEXT,
    ENGINE_MISSING_TEXT,
    LOST_PROXY_TEXT,
    NO_PROXY_WARM_UP_TEXT,
    NO_VISITS_TEXT,
    OLDER_BROWSER_TEXT,
    OPEN_PROFILE_VISITS_TEXT,
    OWN_IP_FORBIDDEN_TEXT,
    TOKEN_COOKIE,
    TOKEN_ENV,
    UNREADABLE_TRASH_TEXT,
)
from antidetect.cookie_files import CookieFormatError
from antidetect.cookie_jar import UnreadableCookiesError
from antidetect.display import VirtualDisplayError
from antidetect.extensions import ExtensionNotFoundError
from antidetect.geo import GeoLookupError
from antidetect.gui.api_structures import ErrorCode, ErrorFact
from antidetect.gui.constants import REPOSITORY_URL
from antidetect.manager import (
    ProfileAlreadyRunningError,
    ProfileOpenError,
    ProfileStartCancelledError,
)
from antidetect.moving.constants import APP_CLOSED_TEXT, TOKEN_REFUSED_TEXT
from antidetect.moving.source import SourceAccessError, SourceError
from antidetect.own_ip import LostProxyError, OwnIpForbiddenError
from antidetect.profile_writer import IdentityConflictError
from antidetect.proxy import ProxyFormatError
from antidetect.relay import RelayError
from antidetect.spreadsheet import CellFileError
from antidetect.sticky import StickySessionError, StickyTemplateError
from antidetect.store import (
    DuplicateNameError,
    DuplicateProxyError,
    ProfileNotFoundError,
    ProxyNotFoundError,
    ProxyPortsTakenError,
)
from antidetect.structures import CookieFormat, ExitFailure
from antidetect.trash import (
    DamagedProfileError,
    NotInTrashError,
    TrashBusyError,
)
from antidetect.visit_files import VisitFormatError
from antidetect.warm_up.service import NewExitError, ProfileBusyError

TOKEN_REQUIRED_TEXT = (
    'Token required: send the X-Token header or open this address with ?token=<token> once.'
)
NOT_LOCAL_TEXT = 'Without --token only http://127.0.0.1 and http://localhost are served.'
FOREIGN_LINK_TEXT = (
    'A link of another site cannot open the API. Paste the address into the address bar.'
)
FRAME_TEXT = 'The app does not open inside another page. Open its address in a tab of its own.'
FRAME_DESTINATIONS: frozenset[str] = frozenset({'iframe', 'frame', 'embed', 'object'})
API_PATH = '/api/'
MCP_PATH = '/mcp'
PROGRAM_PATHS: tuple[str, ...] = (API_PATH, '/cdp', MCP_PATH)
BODY_SIZE_LIMIT = 50_000_000
HISTORY_BODY_SIZE_LIMIT = 500_000_000
HISTORY_PATH_END = '/browsing-history'
LARGE_BODY_TEXT = 'The body of the request is over {limit} MB'
MISSING_TRASH_HINT = 'GET /api/trash lists all'
MISSING_PROFILE_HINT = 'GET /api/profiles lists all, PUT /api/profiles/<name> makes one'
JSON_BODY_TEXT = 'Send a JSON object with the header Content-Type: application/json'
TAKEN_NAME_HINT = 'choose another name, PUT /api/profiles/<name> changes the saved one'
NAMELESS_ADDRESS_TEXT = (
    'No profile name in the address: write /cdp/<name>, or /cdp without the last slash for a '
    'profile that vanishes with the script'
)
# The first type that fits names the error: a failed proxy lookup is an OSError too.
ERROR_CODE_BY_TYPE: tuple[tuple[type[Exception], ErrorCode], ...] = (
    (ProfileNotFoundError, ErrorCode.PROFILE_NOT_FOUND),
    (NotInTrashError, ErrorCode.TRASH_NOT_FOUND),
    (DamagedProfileError, ErrorCode.PROFILE_DAMAGED),
    (ProxyNotFoundError, ErrorCode.PROXY_GONE),
    (ProxyPortsTakenError, ErrorCode.PROXY_PORTS_TAKEN),
    (DuplicateNameError, ErrorCode.NAME_TAKEN),
    (DuplicateProxyError, ErrorCode.PROXY_TAKEN),
    (ProxyFormatError, ErrorCode.BAD_PROXY),
    (IdentityConflictError, ErrorCode.BAD_IDENTITY),
    (FingerprintConfigError, ErrorCode.BAD_IDENTITY),
    (StickyTemplateError, ErrorCode.BAD_TEMPLATE),
    (CookieFormatError, ErrorCode.BAD_COOKIES),
    (VisitFormatError, ErrorCode.BAD_HISTORY),
    (CellFileError, ErrorCode.BAD_LIST),
    (SourceAccessError, ErrorCode.SOURCE_REFUSED),
    (SourceError, ErrorCode.SOURCE_FAILED),
    (UnreadableCookiesError, ErrorCode.COOKIES_UNREADABLE),
    (ExtensionNotFoundError, ErrorCode.BAD_EXTENSION),
    (AiUnavailableError, ErrorCode.TASK_NOT_READY),
    (StickySessionError, ErrorCode.NO_OTHER_EXIT),
    (ProfileStartCancelledError, ErrorCode.START_CANCELLED),
    (ProfileOpenError, ErrorCode.PROFILE_OPEN),
    (ProfileBusyError, ErrorCode.PROFILE_BUSY),
    (NewExitError, ErrorCode.NEW_EXIT),
    (LostProxyError, ErrorCode.LOST_PROXY),
    (OwnIpForbiddenError, ErrorCode.OWN_IP_FORBIDDEN),
    (ProfileAlreadyRunningError, ErrorCode.OPEN_ELSEWHERE),
    (TrashBusyError, ErrorCode.OPEN_ELSEWHERE),
    (OlderBrowserError, ErrorCode.OLDER_BROWSER),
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
    ExitFailure.NO_TUNNEL: ErrorCode.TUNNEL_MISSING,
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
        meaning='Browser, OS, device and own keys contradict each other, or ABS has no such one.',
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
    ErrorCode.BAD_HISTORY: ErrorFact(
        status_code=400,
        meaning='The file has no browsing history in a known format.',
        example=NO_VISITS_TEXT,
    ),
    ErrorCode.BAD_LIST: ErrorFact(
        status_code=400,
        meaning='The file has no table of profiles.',
        example=EMPTY_IMPORT_TEXT,
    ),
    ErrorCode.SOURCE_REFUSED: ErrorFact(
        status_code=400,
        meaning='The other browser does not take the token, or your plan there has no API.',
        example=TOKEN_REFUSED_TEXT.format(title='AdsPower'),
    ),
    ErrorCode.SOURCE_FAILED: ErrorFact(
        status_code=502,
        meaning='The other browser does not answer or gives no profiles.',
        example=APP_CLOSED_TEXT.format(title='AdsPower', port=50325),
    ),
    ErrorCode.TOO_LARGE: ErrorFact(
        status_code=413,
        meaning='The body is over 50 MB, or over 500 MB for a browsing history.',
        example=LARGE_BODY_TEXT.format(limit=50),
    ),
    ErrorCode.BAD_EXTENSION: ErrorFact(
        status_code=400,
        meaning='The app has no extension with this name.',
        example='The app has no extension "sample-walet". It has: sample-wallet',
    ),
    ErrorCode.NAME_TAKEN: ErrorFact(
        status_code=400,
        meaning='Another profile has the name.',
        example=f'Profile shop-1 exists already: {TAKEN_NAME_HINT}',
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
    ErrorCode.TRASH_NOT_FOUND: ErrorFact(
        status_code=404,
        meaning='The trash has no profile with this id or name.',
        example='No deleted profile shop-9: GET /api/trash lists all',
    ),
    ErrorCode.PROXY_NOT_FOUND: ErrorFact(
        status_code=404,
        meaning='No saved proxy has this id.',
        example='No proxy 9c1f22ab: GET /api/proxies lists all',
    ),
    ErrorCode.TASK_NOT_FOUND: ErrorFact(
        status_code=404,
        meaning='AI automation has no task with this id or name.',
        example='No task Check the balance: GET /api/tasks lists all',
    ),
    ErrorCode.RUN_NOT_FOUND: ErrorFact(
        status_code=404,
        meaning='No run has this id, or it is deleted.',
        example='No run 1f3c9a7e: GET /api/runs lists all',
    ),
    ErrorCode.WARM_UP_NOT_FOUND: ErrorFact(
        status_code=404,
        meaning='The profile has had no warm-up since the app started.',
        example=(
            'shop-1 has had no warm-up since the app started: POST /api/profiles/shop-1/warm-up '
            'starts one'
        ),
    ),
    ErrorCode.FILE_NOT_FOUND: ErrorFact(
        status_code=404,
        meaning='The run has not downloaded a file with this name.',
        example='The run 1f3c9a7e has no file report.pdf. It has: invoice.pdf',
    ),
    ErrorCode.ELEMENT_NOT_FOUND: ErrorFact(
        status_code=404,
        meaning='The page that was read last has no such element or no screenshot.',
        example='the page has no [42]',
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
        meaning='The profile or the run did not get into the state in time. Ask again.',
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
    ErrorCode.PROFILE_OPEN: ErrorFact(
        status_code=409,
        meaning='The browser of the profile is open, and this needs it closed.',
        example=OPEN_PROFILE_VISITS_TEXT.format(profile='shop-1'),
    ),
    ErrorCode.PROFILE_BUSY: ErrorFact(
        status_code=409,
        meaning=(
            'The profile warms up, takes a file, or has a task of AI automation. The text says '
            'which.'
        ),
        example=AI_WORKS_THERE_TEXT.format(profile='shop-1'),
    ),
    ErrorCode.PERSON_HAS_PAGE: ErrorFact(
        status_code=409,
        meaning='A step ask_person gave the page to the person, who has not pressed Done yet.',
        example=(
            'The person has shop-1 now: "Solve the captcha". They press Done in the window of the '
            'app, until then ask again'
        ),
    ),
    ErrorCode.AGENT_DISCONNECTED: ErrorFact(
        status_code=403,
        meaning='The person has disconnected the program with this X-Agent key.',
        example='The person has disconnected this program in the app',
    ),
    ErrorCode.OLDER_BROWSER: ErrorFact(
        status_code=409,
        meaning='A newer browser has written the data of the profile, this one can delete them.',
        example=OLDER_BROWSER_TEXT.format(
            profile='shop-1',
            data_version='160.0.8195.85',
            browser='ABS',
            version='159.0.8154.113',
        ),
    ),
    ErrorCode.PROFILE_DAMAGED: ErrorFact(
        status_code=409,
        meaning='The file of the deleted profile does not load, so it cannot come back.',
        example=UNREADABLE_TRASH_TEXT.format(name='shop-1'),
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
    ErrorCode.NEW_EXIT: ErrorFact(
        status_code=409,
        meaning=(
            'Sites know the profile by the exit of a proxy that it does not have any more. '
            'allow_new_exit=true goes on without it.'
        ),
        example=NO_PROXY_WARM_UP_TEXT.format(profile='shop-1', place='DE Berlin'),
    ),
    ErrorCode.LOST_PROXY: ErrorFact(
        status_code=409,
        meaning=(
            'The profile had a proxy before and has none now, sites would see the IP '
            'of the computer. allow_own_ip=true starts it so.'
        ),
        example=LOST_PROXY_TEXT.format(profile='shop-1', place='DE Berlin'),
    ),
    ErrorCode.OWN_IP_FORBIDDEN: ErrorFact(
        status_code=409,
        meaning=(
            'The profile has no proxy, and the settings of the app never open one with the IP of '
            'the computer. Only a person can allow it in the window.'
        ),
        example=OWN_IP_FORBIDDEN_TEXT.format(profile='shop-1'),
    ),
    ErrorCode.TASK_NOT_READY: ErrorFact(
        status_code=409,
        meaning=(
            'The task cannot start or go on: it lacks an AI, a model, a browser, a value or a line '
            'of a list. The text says which.'
        ),
        example='{product} has no value in 1 of 2 runs',
    ),
    ErrorCode.RUN_NOT_ASKING: ErrorFact(
        status_code=409,
        meaning='The run asks nothing now, or something else than before.',
        example='The run 1f3c9a7e asks nothing now',
    ),
    ErrorCode.RUN_NOT_ENDED: ErrorFact(
        status_code=409,
        meaning='The run still works or asks, only an ended one goes on with new words.',
        example='The run 1f3c9a7e has not ended: it is running',
    ),
    ErrorCode.COOKIES_UNREADABLE: ErrorFact(
        status_code=409,
        meaning=(
            'The browser of the profile cannot read the cookies that it has, an import would '
            'delete them. Nothing was changed.'
        ),
        example=(
            'Cookies of shop-1 that ABS cannot read: 3. Another computer or a newer browser saved '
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
        example='ABS is not downloaded: get it in Settings or run antidetect abs install',
    ),
    ErrorCode.TUNNEL_MISSING: ErrorFact(
        status_code=500,
        meaning='The proxy is a link of a VPN server, and the program for such links is not there.',
        example=ENGINE_MISSING_TEXT.format(megabytes=23),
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
# Trap: a page that a site has given as a file would call the API from its scripts.
FILE_HEADERS: dict[str, str] = NO_STORE_HEADERS | {'X-Content-Type-Options': 'nosniff'}
MEDIA_TYPE_BY_COOKIE_FORMAT: dict[CookieFormat, str] = {
    CookieFormat.JSON: 'application/json',
    CookieFormat.NETSCAPE: 'text/plain; charset=utf-8',
}
HISTORY_FILE_BODY: dict[str, JsonValue] = {
    'requestBody': {
        'required': True,
        'description': 'The history file as it is.',
        'content': {
            'application/octet-stream': {
                'schema': {'type': 'string', 'format': 'binary'},
            },
        },
    },
}
HISTORY_FORM_TEXT = (
    'The body of the request is a form. Send the file itself: requests.put(url, data=file) or '
    'curl -T places.sqlite'
)
LIST_FILE_BODY: dict[str, JsonValue] = {
    'requestBody': {
        'required': True,
        'description': 'The .xlsx, CSV or text file as it is.',
        'content': {
            'application/octet-stream': {
                'schema': {'type': 'string', 'format': 'binary'},
            },
        },
    },
}
LIST_FORM_TEXT = (
    'The body of the request is a form. Send the file itself: requests.post(url, data=file) or '
    'curl --data-binary @profiles.csv'
)
# Scripts look for 'Place', the window has said 'Location' since 6.2.
API_TITLE_BY_LINE: dict[str, str] = {'Location': 'Place'}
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
    ErrorCode.LOST_PROXY,
    ErrorCode.OWN_IP_FORBIDDEN,
    ErrorCode.OLDER_BROWSER,
    ErrorCode.PROXY_FAILED,
    ErrorCode.PROXY_GONE,
    ErrorCode.PROXY_PORTS_TAKEN,
    ErrorCode.BROWSER_MISSING,
    ErrorCode.TUNNEL_MISSING,
    ErrorCode.LAUNCH_FAILED,
    ErrorCode.DISK_ERROR,
)
LIST_ERROR_CODES: tuple[ErrorCode, ...] = (
    ErrorCode.BAD_LIST,
    ErrorCode.TOO_LARGE,
    ErrorCode.NAME_TAKEN,
    ErrorCode.DISK_ERROR,
)
MOVE_ERROR_CODES: tuple[ErrorCode, ...] = (
    ErrorCode.SOURCE_REFUSED,
    ErrorCode.SOURCE_FAILED,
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
HISTORY_ERROR_CODES: tuple[ErrorCode, ...] = (
    ErrorCode.BAD_HISTORY,
    ErrorCode.TOO_LARGE,
    ErrorCode.PROFILE_NOT_FOUND,
    ErrorCode.PROFILE_OPEN,
    ErrorCode.OPEN_ELSEWHERE,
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
    'profile has to run already. `headless=true` is for profiles on ABS, on Linux for Google '
    'Chrome and Chromium too: on macOS and Windows sites can notice that those have no window.\n'
    '- `ws://127.0.0.1:8188/cdp?os=windows&headless=true` makes a throwaway profile, which '
    'vanishes with its data when the client leaves. It takes the fields of a profile as '
    'parameters, except `window` and `fingerprint_config`.\n\n'
    'Give both to `connect_over_cdp` of Playwright with `timeout=120_000`: the check of a slow '
    'proxy takes up to 45 seconds. The relay hides Playwright and Puppeteer from pages, '
    '`raw=true` turns that off. A refused handshake answers with the status and the body of an '
    'error of this API.\n\n'
    '**AI automation** does a task in plain words: `POST /api/runs` starts it, `GET '
    '/api/runs/{run_id}/wait` answers when it has ended or asks something.\n\n'
    '**The page of a running profile** comes as text with numbered elements: `GET '
    '/api/profiles/{reference}/page` reads it, `POST /api/profiles/{reference}/page/steps` clicks '
    'and types there. `/mcp` gives the same to an AI agent such as Claude Code.\n\n'
    '**A warm-up** searches, reads sites and watches videos in a profile, no AI is needed: `POST '
    '/api/profiles/{reference}/warm-up`.\n\n'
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
        'name': 'ai',
        'description': 'Give a task in plain words to an AI and read what it has found.',
    },
    {
        'name': 'page',
        'description': 'Read the page of a running profile as text and use it by short steps.',
    },
    {
        'name': 'warm-up',
        'description': 'Let a profile search, read sites and watch videos by itself.',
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
        'description': (
            'Cookie that the answer to a request with ?token= sets. Only GET takes it.'
        ),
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
RUNS_DESCRIPTION = (
    'An AI does the task in the browser of each profile, as **AI automation** in the window does: '
    'it reads the page, clicks, types and downloads, then checks the result. The answer comes at '
    'once with a run for each profile, wait for them with GET /api/runs/{run_id}/wait.\n\n'
    'The same prompt is the same task: it shows up once in the window, and its next runs repeat '
    'the way of the last good one for less money. So put what changes into values, not into the '
    'text. Lists, passwords that the app makes and phone numbers come from a task of the window: '
    'start it by its name.'
)
STEPS_DESCRIPTION = (
    'Do up to 20 steps on the page of a running profile and get the page after them. The mouse '
    'and the keyboard are those of a person, so a long text takes its time: give the request 2 '
    'minutes. The steps stop at the first one that does not work, and before a number of a page '
    'that has changed. An element can be named by its number in brackets or by its whole name.\n\n'
    'A step that did not work is no error of the request: read `outcome`. The window of this app '
    'is not open to steps.'
)
WARM_UP_DESCRIPTION = (
    'The browser of a closed profile searches, reads sites and watches videos in the language of '
    'its exit, without sound, then closes. Its cookies and history stay in the profile. The answer '
    'comes at once, wait for the end with GET /api/profiles/{reference}/warm-up/wait.\n\n'
    'Every field of the body has a default, the body can be left out. A start of the profile, by a '
    'person or by a script, ends its warm-up first. When the exit turns out to be in another '
    'country than before, no page opens: the warm-up is `failed` and its `reason` says so.'
)
