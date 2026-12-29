import re

from pydantic import JsonValue

from antidetect.moving.structures import SourceInfo, SourceKind
from antidetect.structures import FingerprintPlatform

DOLPHIN_URL = 'https://dolphin-anty-api.com'
DOLPHIN_PAGES_URL = 'https://apiv2.dolphin-anty-api.com/api/v2/homepages'
DOLPHIN_COOKIES_URL = 'https://darkwing.dolphin-anty-api.com/api/v1/cookies/export'
GOLOGIN_URL = 'https://api.gologin.com'
MULTILOGIN_URL = 'https://api.multilogin.com'
# 'launcher.mlx.yt' is 127.0.0.1, the app of Multilogin has the certificate for this name.
MULTILOGIN_APP_URL = 'https://launcher.mlx.yt:45001'
OCTO_URL = 'https://app.octobrowser.net/api/v2/automation'
VISION_URL = 'https://api.browser.vision/api/v1'
LOCAL_URL = 'http://127.0.0.1:{port}'

SOURCE_INFO_BY_KIND: dict[SourceKind, SourceInfo] = {
    SourceKind.DOLPHIN: SourceInfo(
        title='Dolphin{anty}',
        need='Needs a token',
        steps=(
            'Sign in at dolphin-anty.com and open the section API',
            'Give the token a name, choose how long it works and press Generate',
            'Copy the token: Dolphin shows it only once',
        ),
        note=(
            'Cookies come only from a paid plan and from profiles with cloud sync. You need not '
            'open Dolphin.'
        ),
        is_beta=True,
    ),
    SourceKind.ADSPOWER: SourceInfo(
        title='AdsPower',
        need='Needs its app open',
        steps=(
            'Open AdsPower on this computer and sign in: its API comes with a paid plan',
            'If security verification of the API is on there, copy the API key and paste it here',
        ),
        needs_token=False,
        port=50325,
        note='AdsPower gives the cookies of one profile a second.',
        is_beta=True,
    ),
    SourceKind.OCTO: SourceInfo(
        title='Octo Browser',
        need='Needs token and app',
        steps=(
            'Open Octo Browser on this computer and sign in',
            'Open Team settings → API tokens there',
            'Make a token with the right to see and edit profiles and copy it',
        ),
        port=58888,
        note=(
            'Octo gives cookies only from an open browser: it opens each profile without a window '
            'for a few seconds. Close the profiles that are open there.'
        ),
        is_beta=True,
    ),
    SourceKind.GOLOGIN: SourceInfo(
        title='GoLogin',
        need='Needs a token',
        steps=(
            'Open GoLogin, then the menu API & MCP',
            'Press New Token on the tab API',
            'Copy the token',
        ),
        note='The API comes with a paid plan, not with a free one or a trial.',
        is_beta=True,
    ),
    SourceKind.MULTILOGIN: SourceInfo(
        title='Multilogin',
        need='Needs token and app',
        steps=(
            'Open Multilogin on this computer and sign in',
            'Press Info at the bottom on the left',
            'Press Copy next to API token: it works for 30 minutes',
        ),
        note='Keep Multilogin open: its app gives the cookies.',
        is_beta=True,
    ),
    SourceKind.MORELOGIN: SourceInfo(
        title='MoreLogin',
        need='Needs its app open',
        steps=(
            'Open MoreLogin on this computer and sign in',
            'If Settings → API & MCP asks for a token there, copy it and paste it here',
        ),
        needs_token=False,
        port=40000,
        is_beta=True,
    ),
    SourceKind.VISION: SourceInfo(
        title='Vision',
        need='Needs a token',
        steps=(
            'Open Vision, then Settings there',
            'Press Copy next to X-Token',
        ),
        is_beta=True,
    ),
    SourceKind.UNDETECTABLE: SourceInfo(
        title='Undetectable',
        need='Needs its app open',
        steps=(
            'Open Undetectable on this computer and sign in',
            'If its settings show another port of the API, write it into “Another port”',
        ),
        takes_token=False,
        needs_token=False,
        port=25325,
        is_beta=True,
    ),
}
# A program of macOS is a folder 'Octo Browser.app', one of Windows has 'AdsPower Global.lnk'.
PROGRAM_PLACES_BY_PLATFORM: dict[str, tuple[tuple[str, str], ...]] = {
    'darwin': (
        ('/Applications', '*.app'),
        ('~/Applications', '*.app'),
    ),
    'win32': (
        (r'%ProgramData%\Microsoft\Windows\Start Menu\Programs', '**/*.lnk'),
        (r'%AppData%\Microsoft\Windows\Start Menu\Programs', '**/*.lnk'),
    ),
    'linux': (
        ('/usr/share/applications', '*.desktop'),
        ('~/.local/share/applications', '*.desktop'),
    ),
}
PROGRAM_PATTERN_BY_KIND: dict[SourceKind, re.Pattern] = {
    SourceKind.DOLPHIN: re.compile(r'dolphin[\W_]*anty', re.IGNORECASE),
    SourceKind.ADSPOWER: re.compile(r'adspower', re.IGNORECASE),
    SourceKind.OCTO: re.compile(r'octo[\W_]*browser', re.IGNORECASE),
    SourceKind.GOLOGIN: re.compile(r'gologin', re.IGNORECASE),
    SourceKind.MULTILOGIN: re.compile(r'multilogin', re.IGNORECASE),
    SourceKind.MORELOGIN: re.compile(r'morelogin', re.IGNORECASE),
    SourceKind.VISION: re.compile(r'^vision([\W_]*browser)?$', re.IGNORECASE),
    SourceKind.UNDETECTABLE: re.compile(r'undetectable', re.IGNORECASE),
}
PLATFORM_BY_NAME: dict[str, FingerprintPlatform] = {
    'windows': FingerprintPlatform.WINDOWS,
    'win': FingerprintPlatform.WINDOWS,
    'macos': FingerprintPlatform.MACOS,
    'mac': FingerprintPlatform.MACOS,
    'linux': FingerprintPlatform.LINUX,
    'lin': FingerprintPlatform.LINUX,
}
PHONE_NAMES: frozenset[str] = frozenset({'android', 'android-cloud', 'ios'})
MORELOGIN_SYSTEM_BY_NUMBER: dict[int, str] = {
    1: 'windows',
    2: 'macos',
    3: 'android',
    4: 'ios',
    5: 'linux',
}
MORELOGIN_SCHEME_BY_NUMBER: dict[int, str] = {0: 'http', 1: 'https', 2: 'socks5', 3: 'ssh'}
# 35000 and 99009 of MoreLogin come with HTTP 200, 'Too many request per second' of AdsPower too.
MORELOGIN_BUSY_CODES: frozenset[int] = frozenset({35000, 99008, 99009})
MORELOGIN_ACCESS_CODES: frozenset[int] = frozenset({99002, 99007, 99012})
ADSPOWER_BUSY_PATTERN: re.Pattern = re.compile(r'too many', re.IGNORECASE)
ADSPOWER_ACCESS_PATTERN: re.Pattern = re.compile(r'api[-_ ]?key|unauthori[sz]ed', re.IGNORECASE)
GOLOGIN_OWN_PROXY_KINDS: frozenset[str] = frozenset({'geolocation', 'gologin', 'tor'})
# GoLogin and Octo can name a folder only by its id: '64f1c0a2b7d3e80012345678'.
ENTRY_ID_PATTERN: re.Pattern = re.compile(r'[0-9a-f-]{24,36}')
REPORT_HEAD = 'Import from {title}: no {field}'
REPORT_BODY = (
    'App {version}. {title} has answered without: {fields}\n\n'
    'What I did and what I saw:\n'
)
ANSWER_ERRORS: tuple[type[Exception], ...] = (
    AttributeError,
    KeyError,
    TypeError,
    ValueError,
)
EMPTY_PROXY_VALUES: tuple[JsonValue, ...] = (None, 0, '', '0', 'none', {}, [])
# 'https://chromewebstore.google.com/detail/google-translate/aapb…', an old link has no name.
STORE_PAGE_PATTERN: re.Pattern = re.compile(
    r'(?:/detail/(?P<name>[^/?#]+))?/(?P<extension_id>[a-p]{32})(?![a-z])',
)
LANGUAGE_PATTERN: re.Pattern = re.compile(r'[a-z]{2,3}(?:-[A-Za-z]{4})?(?:-(?:[A-Z]{2}|\d{3}))?')

TOKEN_NEEDED_TEXT = 'Paste the token of {title}'
TOKEN_REFUSED_TEXT = '{title} does not accept the token. Copy it again, without spaces around it'
PLAN_TEXT = '{title} gives no access for programs on your plan, or the plan has ended'
COOKIE_PLAN_TEXT = '{title} gives cookies only on a paid plan. Move the profiles without cookies'
ACCESS_REFUSED_TEXT = '{title} does not allow this: {reason}'
REQUEST_REFUSED_TEXT = '{title} gives an error: {reason}'
APP_CLOSED_TEXT = (
    '{title} does not answer on port {port} of this computer. Open it and sign in'
)
SIGNED_OUT_TEXT = 'Sign in to {title} on this computer first'
NO_CONNECTION_TEXT = 'No connection to {title}. Check the internet and try again'
SILENT_TEXT = '{title} does not answer. Try again in a few minutes'
UNKNOWN_ANSWER_TEXT = (
    '{title} has answered something that this version does not know. Update the app and try again'
)
UNKNOWN_FIELD_TEXT = (
    '{title} has answered without the field {reason}. Update the app, or tell us about it'
)
UNCLEAR_PROXY_TEXT = 'Its proxy cannot be read: {title} has changed the field {reason}'
BETA_TEXT = (
    'Beta: this import is made by the documentation of {title}, nobody has tried it with a real '
    'account yet.'
)
BUSY_TEXT = '{title} asks to wait: too many requests. Try again in {minutes} min'
LOST_TOKEN_TEXT = (
    'GoLogin got too many requests in a minute and has switched this token off for good. Close '
    'other programs that use it, make a new token and go on'
)
OLD_LIST_TEXT = (
    'Dolphin{anty} has not given your account the new list of profiles yet. Ask its support to '
    'turn on cursor pagination'
)
MOVED_TEXT = 'It is here already: {name}'
ABSENT_TEXT = 'There is no profile with this id in {title}'
OWN_PROXY_TEXT = '{title} rents its proxy to you, and it works only there'
PROXY_TYPE_TEXT = 'Its {scheme} proxy does not work here, only HTTP and SOCKS5 do'
HIDDEN_PROXY_TEXT = '{title} does not show the address of its proxy'
HIDDEN_LOGIN_TEXT = '{title} hides the password of its proxy from you'
OWN_IP_TEXT = 'Without a proxy sites see your own IP'
PHONE_TEXT = 'It was a phone, here it is a computer'
PASSWORD_TEXT = '{title} keeps it under a password'
LOCAL_PROFILE_TEXT = 'Its cloud sync is off in {title}'
OPEN_PROFILE_TEXT = 'It is open in {title}: close it there'
