from datetime import datetime
from enum import StrEnum
from typing import Annotated, NamedTuple

from fastapi import Path
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    SecretStr,
    StringConstraints,
    ValidationInfo,
    field_validator,
)
from pydantic_core import PydanticCustomError

from antidetect.constants import (
    EXTENSION_PAGE_URL,
    IMPORT_NUMBERED_TEXT,
    IMPORT_TAKEN_TEXT,
    RESTORED_NAME_TEXT,
)
from antidetect.cookie_files import CookieFileParser
from antidetect.moving.constants import MOVED_TEXT, PHONE_TEXT
from antidetect.structures import (
    BrowserKind,
    FingerprintPlatform,
    GeoInfo,
    HeadlessMode,
    ProfileColor,
    ProfileFields,
    ProfileStatus,
    RequestBody,
    TagList,
    WebRtcPolicy,
    WindowSize,
)

ProfileReference = Annotated[
    str,
    Path(description='Id or name of the profile.', examples=['shop-1']),
]
TrashReference = Annotated[
    str,
    Path(description='Id or name of the deleted profile.', examples=['shop-1']),
]
ProxyReference = Annotated[
    str,
    Path(description='Id of the saved proxy.', examples=['9c1f22ab']),
]
ProfileName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=200),
]
NewProfileName = Annotated[
    ProfileName,
    Path(description='Name of the profile, or the id of an existing one.', examples=['shop-1']),
]
SiteName = Annotated[str, AfterValidator(CookieFileParser().parse_site)]


class ErrorCode(StrEnum):
    """
    Stable name of an error of the API.
    """
    BAD_PROXY = 'bad_proxy'
    BAD_IDENTITY = 'bad_identity'
    BAD_TEMPLATE = 'bad_template'
    BAD_COOKIES = 'bad_cookies'
    BAD_HISTORY = 'bad_history'
    BAD_EXTENSION = 'bad_extension'
    BAD_LIST = 'bad_list'
    SOURCE_REFUSED = 'source_refused'
    NAME_TAKEN = 'name_taken'
    PROXY_TAKEN = 'proxy_taken'
    NO_OTHER_EXIT = 'no_other_exit'
    TOKEN_REQUIRED = 'token_required'
    NOT_LOCAL = 'not_local'
    PROFILE_NOT_FOUND = 'profile_not_found'
    TRASH_NOT_FOUND = 'trash_not_found'
    PROXY_NOT_FOUND = 'proxy_not_found'
    TASK_NOT_FOUND = 'task_not_found'
    RUN_NOT_FOUND = 'run_not_found'
    WARM_UP_NOT_FOUND = 'warm_up_not_found'
    FILE_NOT_FOUND = 'file_not_found'
    ELEMENT_NOT_FOUND = 'element_not_found'
    PATH_NOT_FOUND = 'path_not_found'
    METHOD_NOT_ALLOWED = 'method_not_allowed'
    PROFILE_NOT_RUNNING = 'profile_not_running'
    PROFILE_WITHOUT_CDP = 'profile_without_cdp'
    NEEDS_RESTART = 'needs_restart'
    PROFILE_OPEN = 'profile_open'
    PROFILE_BUSY = 'profile_busy'
    PERSON_HAS_PAGE = 'person_has_page'
    AGENT_DISCONNECTED = 'agent_disconnected'
    PROFILE_DAMAGED = 'profile_damaged'
    OPEN_ELSEWHERE = 'open_elsewhere'
    START_CANCELLED = 'start_cancelled'
    NEW_EXIT = 'new_exit'
    LOST_PROXY = 'lost_proxy'
    OWN_IP_FORBIDDEN = 'own_ip_forbidden'
    OLDER_BROWSER = 'older_browser'
    COOKIES_UNREADABLE = 'cookies_unreadable'
    TASK_NOT_READY = 'task_not_ready'
    RUN_NOT_ASKING = 'run_not_asking'
    RUN_NOT_ENDED = 'run_not_ended'
    WAIT_TIMEOUT = 'wait_timeout'
    PROXY_BUSY = 'proxy_busy'
    PROXY_IN_USE = 'proxy_in_use'
    TOO_LARGE = 'too_large'
    INVALID_REQUEST = 'invalid_request'
    WEBSOCKET_ONLY = 'websocket_only'
    SOURCE_FAILED = 'source_failed'
    PROXY_FAILED = 'proxy_failed'
    PROXY_GONE = 'proxy_gone'
    PROXY_PORTS_TAKEN = 'proxy_ports_taken'
    EXIT_NOT_CHANGED = 'exit_not_changed'
    BROWSER_MISSING = 'browser_missing'
    TUNNEL_MISSING = 'tunnel_missing'
    LAUNCH_FAILED = 'launch_failed'
    DISK_ERROR = 'disk_error'


class ErrorFact(NamedTuple):
    """
    HTTP status of an error code, what it means and an example of its text.
    """
    status_code: int
    meaning: str
    example: str


class ErrorBody(BaseModel):
    """
    Error answer of the API.
    """
    detail: str = Field(
        description='What happened and what to do, for a person.',
        examples=['No profile shop-9'],
    )
    code: ErrorCode = Field(description='Stable name of the error, for a program.')


class FieldProblem(BaseModel):
    """
    Field of a request that the API does not take.
    """
    loc: list[str | int] = Field(
        description='Where the field is: in the body, the query or the path, then its name.',
        examples=[['body', 'timezone']],
    )
    msg: str = Field(examples=['No time zone "Europe/Pariss". Write one like Europe/Berlin.'])
    type: str = Field(examples=['value_error'])


class InvalidRequestBody(BaseModel):
    """
    Error answer with the wrong fields of a request.
    """
    detail: list[FieldProblem]
    code: ErrorCode = Field(
        description='Always invalid_request.',
        examples=[ErrorCode.INVALID_REQUEST],
    )


class CreateProfileRequest(ProfileFields):
    """
    Body of POST /api/profiles.
    """
    model_config = ConfigDict(
        json_schema_extra={
            'examples': [
                {
                    'name': 'shop-1',
                    'proxy': 'socks5://user:pass@203.0.113.10:1080',
                    'os': 'windows',
                    'tags': ['shop'],
                },
            ],
        },
    )

    throwaway: bool = Field(
        default=False,
        description=(
            'The profile and its data vanish when its browser closes or its last CDP client '
            'leaves, or after 10 minutes without a browser. It needs no name.'
        ),
    )
    name: ProfileName | None = Field(
        default=None,
        validate_default=True,
        description='Unique name of the profile. Only a throwaway one can go without.',
        examples=['shop-1'],
    )

    @field_validator('name')
    @classmethod
    def check_name(cls, name: str | None, info: ValidationInfo) -> str | None:
        """
        Refuse a profile without a name unless it is a throwaway one.
        """
        if name is None and not info.data.get('throwaway'):
            raise PydanticCustomError('missing', 'Field required')

        return name


class PutProfileRequest(ProfileFields):
    """
    Body of PUT /api/profiles/{name}, a missing field of an existing profile stays as it is.
    """
    model_config = ConfigDict(
        json_schema_extra={
            'examples': [
                {
                    'proxy': 'socks5://user:pass@203.0.113.10:1080',
                    'os': 'windows',
                    'tags': ['shop'],
                },
            ],
        },
    )


class UpdateProfileRequest(ProfileFields):
    """
    Body of PATCH /api/profiles/{reference}, a missing field stays as it is.
    """
    model_config = ConfigDict(
        json_schema_extra={
            'examples': [{'timezone': 'Europe/Paris', 'tags': ['shop', 'paid']}],
        },
    )

    name: ProfileName | None = Field(
        default=None,
        description='New unique name of the profile.',
        examples=['shop-2'],
    )


class CloneProfileRequest(RequestBody):
    """
    Body of POST /api/profiles/{reference}/clone.
    """
    name: ProfileName | None = Field(
        default=None,
        description='Name of the copy. Without it the app numbers the old name: shop-1 2.',
        examples=['shop-2'],
    )


class SaveCookiesRequest(BaseModel):
    """
    Body of PUT /api/profiles/{reference}/cookies, the answer of GET fits too.
    """
    model_config = ConfigDict(
        extra='forbid',
        json_schema_extra={
            'examples': [
                {
                    'cookies': [
                        {
                            'name': 'sid',
                            'value': 'Zm9vYmFy',
                            'domain': 'shop.example',
                            'path': '/',
                            'expires': 1800532535,
                            'httpOnly': True,
                            'secure': True,
                            'sameSite': 'Lax',
                        },
                    ],
                    'replace': False,
                },
            ],
        },
    )

    cookies: list[dict[str, JsonValue]] | str = Field(
        description=(
            'List of cookies as storage_state, Cookie-Editor, EditThisCookie, Puppeteer or '
            'Selenium has them, or the text of a file: such a JSON or cookies.txt.'
        ),
    )
    replace: bool = Field(
        default=False,
        description='Delete the old cookies of the same sites first.',
    )
    origins: list[JsonValue] = Field(
        default=[],
        description='Not used: the app does not write localStorage.',
    )
    bound_sites: list[str] = Field(default=[], description='Not used.')
    unreadable_count: int = Field(default=0, description='Not used.')


class RelayOptions(BaseModel):
    """
    Parameters of a CDP relay in its address.
    """
    model_config = ConfigDict(extra='forbid')

    start: bool = False
    headless: HeadlessMode = False
    stop: bool = False
    raw: bool = False
    allow_own_ip: bool = False


class ProfileSettings(BaseModel):
    """
    Saved settings of a profile under the names that PATCH takes.
    """
    timezone: str | None = Field(
        description='Null: the time zone of the exit IP.',
        examples=['Europe/Paris'],
    )
    language: str | None = Field(
        description='Null: the language of the country of the exit IP.',
        examples=['fr-FR'],
    )
    geolocation: bool
    webrtc: WebRtcPolicy
    sticky_session: bool
    start_urls: list[str]
    window: WindowSize | None
    lean: bool
    extensions: bool
    extension_names: list[str] | None = Field(
        description='Null: every extension from the extensions folder of the app.',
        examples=[['sample-wallet']],
    )
    fingerprint_config: dict[str, JsonValue]
    notes: str


class ProfileSummary(BaseModel):
    """
    Profile with its running state as the API returns it.
    """
    profile_id: str = Field(description='Id of the profile, 8 hex digits.', examples=['3f9a1c2e'])
    name: str = Field(examples=['shop-1'])
    browser: BrowserKind
    tags: list[str] = Field(examples=[['shop']])
    color: ProfileColor = Field(
        description='Color of the profile in the app and of the frame of its browser.',
        examples=['teal'],
    )
    os: FingerprintPlatform | None = Field(
        description='OS that sites see on ABS. Null: the OS of the computer.',
        examples=['windows'],
    )
    device: str | None = Field(
        description=(
            'Device of ABS. Null: the one that the seed draws, or the real PC for Windows on '
            'Windows.'
        ),
        examples=['windows-rtx-3060'],
    )
    seed: int = Field(examples=[1234567])
    status: ProfileStatus = Field(
        description='failed: the last start failed, error has the reason.',
    )
    error: str | None = Field(
        description='Why the last start failed. Null for any other status.',
        examples=[
            'Proxy socks5://user:***@203.0.113.10:1080 does not work: cannot connect to the proxy',
        ],
    )
    connect_url: str | None = Field(
        description=(
            'Address for connect_over_cdp of Playwright and connect of Puppeteer, null for a '
            'closed browser. A page cannot notice the client there. With a token add '
            '?token=<token> or send the X-Token header.'
        ),
        examples=['ws://127.0.0.1:8188/cdp/3f9a1c2e'],
    )
    cdp_path: str | None = Field(
        description=(
            'Path of connect_url. ?raw=true turns off the filter that hides the client from pages.'
        ),
        examples=['/cdp/3f9a1c2e'],
    )
    cdp_url: str | None = Field(
        description=(
            'DevTools address of Chrome itself, only on the computer of the app and without a '
            'token check. It has no filter: a page can tell that Playwright or Puppeteer drives '
            'the browser. Connect to connect_url instead.'
        ),
        examples=['ws://127.0.0.1:53110/devtools/browser/6f1d2c3b-0a4e-4b8f-9c2d-1e5a7b9c0d3f'],
    )
    headless: HeadlessMode | None = Field(
        description='How the browser runs, null for a closed one. virtual: a window on Xvfb.',
        examples=[True],
    )
    warnings: list[str] = Field(
        description='What sites can notice about the open browser and what to do about it.',
        examples=[[]],
    )
    needs_restart: bool = Field(
        description='The browser still runs with the settings from before a change.',
        examples=[False],
    )
    exit_ip: str | None = Field(
        description=(
            'Exit IP of the proxy at start, or its last known IP when the check failed. '
            'Null without a proxy or a browser.'
        ),
        examples=['203.0.113.7'],
    )
    timezone: str | None = Field(
        description=(
            'IANA timezone of the running browser, settings.timezone is the saved one. Null: no '
            'browser, or the timezone of the computer.'
        ),
        examples=['Europe/Berlin'],
    )
    proxy: str | None = Field(
        description='Address of the proxy without its password. Give proxy_id to other profiles.',
        examples=['socks5://user:***@203.0.113.10:1080'],
    )
    proxy_id: str | None = Field(examples=['9c1f22ab'])
    settings: ProfileSettings
    throwaway: bool = Field(
        description='The profile vanishes with its browser.',
        examples=[False],
    )
    created_at: datetime = Field(examples=['2026-12-22T10:00:00Z'])
    last_started_at: datetime | None = Field(examples=['2026-12-22T10:05:00Z'])


class DeletedProfile(BaseModel):
    """
    Answer of DELETE /api/profiles/{reference}.
    """
    deleted: str = Field(description='Id of the deleted profile.', examples=['3f9a1c2e'])


class TrashedSummary(BaseModel):
    """
    Deleted profile that can still come back.
    """
    trash_id: str = Field(
        description='The profile_id that it had.',
        examples=['3f9a1c2e'],
    )
    name: str = Field(examples=['shop-1'])
    deleted_at: datetime
    expires_at: datetime = Field(description='When the app deletes it for good.')
    size_bytes: int | None = Field(
        description='What it takes on the disk. Null: not counted yet.',
        examples=[18_400_000],
    )


class RestoredSummary(BaseModel):
    """
    Answer of POST /api/trash/{reference}/restore.
    """
    profile: ProfileSummary
    changes: list[str] = Field(
        description='What the profile could not keep, for a person. Empty: it is as it was.',
        examples=[[RESTORED_NAME_TEXT.format(name='shop-1', new_name='shop-1 2')]],
    )


class EmptiedTrash(BaseModel):
    """
    Answer of POST /api/trash/empty.
    """
    deleted: int = Field(description='How many profiles are gone.', examples=[3])


class ImportedLine(BaseModel):
    """
    Profile of a line of the table.
    """
    line: int = Field(
        description='Number of the line in the file, from 1.',
        examples=[2],
    )
    profile_id: str | None = Field(
        default=None,
        description='Id of the new profile, null in a dry run.',
        examples=['3f9a1c02'],
    )
    name: str = Field(examples=['shop-1'])
    cookie_count: int = Field(
        description='How many cookies the profile has got, in a dry run those of the file.',
        examples=[41],
    )
    warnings: list[str] = Field(
        description='What the profile could not take, for a person.',
        examples=[[IMPORT_NUMBERED_TEXT.format(name='shop-1 2')]],
    )


class LeftOutLine(BaseModel):
    """
    Line of the table without a profile.
    """
    line: int = Field(examples=[3])
    name: str = Field(examples=['shop-2'])
    reason: str = Field(examples=[IMPORT_TAKEN_TEXT])


class ImportedList(BaseModel):
    """
    Answer of POST /api/profiles/import.
    """
    profiles: list[ImportedLine]
    left_out: list[LeftOutLine]
    unknown_columns: list[str] = Field(
        description='Columns with something in them that a profile has no place for.',
        examples=[['username', 'password']],
    )
    without_proxy_count: int = Field(
        description='How many of the profiles have no proxy, sites see your own IP in them.',
        examples=[0],
    )


class MoveRequest(BaseModel):
    """
    Body of POST /api/profiles/move/{source}.
    """
    model_config = ConfigDict(extra='forbid')

    token: SecretStr = Field(
        default=SecretStr(''),
        description=(
            'Token or API key of your account in the other browser. It is used for this request '
            'and saved nowhere.'
        ),
        examples=['<token>'],
    )
    port: int | None = Field(
        default=None,
        ge=1,
        le=65535,
        description='Port of its app on this computer, null for the usual one.',
        examples=[50325],
    )
    source_ids: list[str] | None = Field(
        default=None,
        description='Ids of the profiles to add, from a dry run. Null adds all.',
        examples=[['81234567', '81234568']],
    )
    cookies: bool = Field(
        default=True,
        description='Take the cookies too, they keep you signed in on sites.',
    )
    without_proxy: bool = Field(
        default=False,
        description=(
            'Add a profile whose proxy cannot come too. Sites see your own IP until you give it '
            'another proxy.'
        ),
    )
    dry_run: bool = Field(
        default=False,
        description='Only show what would be added.',
    )


class MovedLine(BaseModel):
    """
    Profile of another browser that is added.
    """
    source_id: str = Field(
        description='Id of the profile in the other browser.',
        examples=['81234567'],
    )
    profile_id: str | None = Field(
        default=None,
        description='Id of the new profile, null in a dry run.',
        examples=['3f9a1c02'],
    )
    name: str = Field(examples=['shop-1'])
    proxy: str = Field(
        description='Its proxy without the password, empty for a profile without one.',
        examples=['socks5://user:***@203.0.113.5:1080'],
    )
    cookie_count: int = Field(
        default=0,
        description='How many cookies the profile has got, 0 in a dry run.',
        examples=[41],
    )
    warnings: list[str] = Field(
        description='What the profile could not take, for a person.',
        examples=[[PHONE_TEXT]],
    )


class StayedLine(BaseModel):
    """
    Profile of another browser that is not added.
    """
    source_id: str = Field(examples=['81234568'])
    name: str = Field(examples=['shop-2'])
    reason: str = Field(examples=[MOVED_TEXT.format(name='shop-2')])


class MissingExtension(BaseModel):
    """
    Extension of the other browser that the app does not have.
    """
    title: str = Field(
        description='Its name, empty when the other browser gives only the address.',
        examples=[''],
    )
    url: str = Field(
        description='Its page in the Chrome Web Store, empty when only the name is known.',
        examples=[
            EXTENSION_PAGE_URL.format(
                extension_id='nkbihfbeogaeaoehlefnkodbefgpgknn',
            ),
        ],
    )


class MovedList(BaseModel):
    """
    Answer of POST /api/profiles/move/{source}.
    """
    profiles: list[MovedLine]
    left_out: list[StayedLine]
    missing_extensions: list[MissingExtension] = Field(
        description='Add them in the app, then choose them in the profiles.',
    )
    problem: str = Field(
        description=(
            'Why the move ended early, for a person. The added profiles stay: send the request '
            'again for the rest. Empty: it went to the end.'
        ),
        examples=[''],
    )


class IdentityLine(BaseModel):
    """
    Line of what sites see: 'Screen', '1920 × 1080'.
    """
    title: str = Field(examples=['Graphics'])
    value: str = Field(examples=['NVIDIA GeForce RTX 3060'])


class IdentityNote(BaseModel):
    """
    Sentence about what sites see.
    """
    text: str = Field(examples=['Sites see the real hardware of this computer.'])
    is_warning: bool = Field(description='It needs an action.', examples=[True])


class ProfileIdentity(BaseModel):
    """
    Device, place and languages that sites see at the next start of a profile.
    """
    fingerprint: dict[str, JsonValue] = Field(
        description=(
            'Identity keys of ABS without its tables of fonts. Empty for Chrome and Chromium: they '
            'show the computer.'
        ),
        examples=[
            {
                'seed': 1234567,
                'platform': 'windows',
                'hardware_concurrency': 12,
                'device_memory': 16,
            },
        ],
    )
    timezone: str | None = Field(
        description='Null: the one of the computer.',
        examples=['Europe/Berlin'],
    )
    languages: list[str] = Field(
        description='Empty: those of the computer.',
        examples=[['de-DE', 'de', 'en-US', 'en']],
    )
    exit: GeoInfo | None = Field(
        description=(
            'Exit IP and place from the last check of the proxy. Null without a proxy or before '
            'its first check.'
        ),
    )
    summary: list[IdentityLine] = Field(description='The same in words, as the window shows it.')
    notes: list[IdentityNote]


class DeviceSummary(BaseModel):
    """
    Device that a profile of ABS can show.
    """
    name: str = Field(
        description='Value of the device field of a profile.',
        examples=['windows-rtx-3060'],
    )
    os: FingerprintPlatform
    label: str = Field(examples=['Desktop · NVIDIA GeForce RTX 3060 · Core i5-12400F'])
    gpu_renderer: str = Field(
        examples=[
            'ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 (0x00002504) Direct3D11 vs_5_0 ps_5_0, D3D11)',
        ],
    )
    hardware_concurrency: int = Field(examples=[12])
    device_memory: int = Field(examples=[16])
    screen_width: int = Field(examples=[1920])
    screen_height: int = Field(examples=[1080])


class ExtensionSummary(BaseModel):
    """
    Unpacked extension that profiles can load.
    """
    name: str = Field(
        description='Name for extension_names of a profile.',
        examples=['sample-wallet'],
    )
    title: str = Field(examples=['Sample Wallet'])
    version: str = Field(description='Empty for a broken one.', examples=['1.2.0'])
    extension_id: str | None = Field(
        description='Its pages have it: chrome-extension://<id>/popup.html. Null for a broken one.',
        examples=['pmpfpnafgoajehacekmnpibboiphcaml'],
    )
    manifest_version: int = Field(
        description='Google Chrome and Chromium do not load 2, ABS does.',
        examples=[3],
    )
    permissions: list[str] = Field(
        description='What it may do and the pages that it reads and changes.',
        examples=[['storage', 'https://*/*']],
    )
    every_profile: bool = Field(
        description='It loads in each profile whose extension_names is null.',
    )
    tags: list[str] = Field(
        description='It loads in the profiles with one of these tags too.',
        examples=[['shop']],
    )
    is_visible_to_sites: bool = Field(
        description='Any site can ask for one of its files and find out that it is there.',
    )
    new_version: str | None = Field(
        description='Version of the Chrome Web Store that is not in the app yet.',
        examples=['1.3.0'],
    )
    profile_ids: list[str] = Field(
        description='Profiles that load it.',
        examples=[['3f9a1c2e']],
    )
    problem: str | None = Field(
        description='Why no browser loads it.',
        examples=['manifest.json is broken at line 3.'],
    )


class BrowserInfo(BaseModel):
    """
    Browser that profiles can run on.
    """
    browser: BrowserKind
    is_ready: bool = Field(description='A profile on this browser can start.')
    version: str | None = Field(
        description='Null for a browser that is not ready or does not tell its version.',
        examples=['159.0.8154.113-1'],
    )
    problem: str | None = Field(
        description='What to do when the browser is not ready.',
        examples=['ABS is not downloaded: get it in Settings or run antidetect abs install'],
    )


class AppInfo(BaseModel):
    """
    Answer of GET /api/info.
    """
    version: str = Field(description='Version of the app.', examples=['3.0.0'])
    browsers: list[BrowserInfo]
    default_browser: BrowserKind = Field(
        description=(
            'Browser of a new profile without browser, os, device and seed: the one picked in '
            'Settings, else ABS if it is installed, else Google Chrome or Chromium.'
        ),
    )


class ProxyCheckSummary(BaseModel):
    """
    Result of the last check of a proxy.
    """
    is_ok: bool
    ip: str | None = Field(examples=['203.0.113.7'])
    country_code: str | None = Field(examples=['DE'])
    city: str | None = Field(examples=['Berlin'])
    timezone: str | None = Field(examples=['Europe/Berlin'])
    asn: int | None = Field(
        description='Number of the network of the exit IP, null when the check did not learn it.',
        examples=[64500],
    )
    network: str | None = Field(
        description='Owner of this network.',
        examples=['Example Hosting GmbH'],
    )
    is_known_data_center: bool = Field(
        description=(
            'True: the owner is a hosting company, sites block such an IP or ask for a captcha '
            'more often. False says only that the network is not in the list of the app.'
        ),
    )
    latency_ms: int | None = Field(examples=[412])
    error: str | None = Field(
        description='Why the proxy does not work, null for one that does.',
        examples=['wrong login or password'],
    )
    checked_at: datetime = Field(examples=['2026-12-22T10:00:00Z'])


class ProxySummary(BaseModel):
    """
    Saved proxy as the API returns it.
    """
    proxy_id: str = Field(
        description='Give it to profiles as their proxy.',
        examples=['9c1f22ab'],
    )
    address: str = Field(
        description='Address without the password.',
        examples=['socks5://user:***@203.0.113.10:1080'],
    )
    label: str = Field(examples=['Berlin 1'])
    tags: list[str] = Field(examples=[['mobile']])
    has_rotate_url: bool = Field(
        description='The proxy has a link that changes its IP. The link itself is a secret.',
    )
    sticky_template: str | None = Field(
        description='Own form of a login with a session id.',
        examples=['{user}-session-{session}'],
    )
    profile_ids: list[str] = Field(
        description='Profiles with this proxy.',
        examples=[['3f9a1c2e']],
    )
    check: ProxyCheckSummary | None = Field(description='Null before the first check.')
    created_at: datetime = Field(examples=['2026-12-22T10:00:00Z'])


class AddProxiesRequest(RequestBody):
    """
    Body of POST /api/proxies.
    """
    proxies: list[str] = Field(
        min_length=1,
        description=(
            'Addresses in any form: socks5://user:pass@host:port, host:port:user:pass, '
            'user:pass@host:port, host:port, http://user:pass@host:10000-10099 for a range of '
            'ports. A link in square brackets after an address changes its IP: '
            'host:port:user:pass[https://provider.example/rotate?key=1]. A link of a VPN server '
            'works too: vless, vmess, trojan, ss and hysteria2.'
        ),
        examples=[['socks5://user:pass@203.0.113.10:1080', '203.0.113.11:8080:user:pass']],
    )
    tags: TagList = Field(
        default_factory=list,
        description='Tags of the new proxies.',
        examples=[['mobile']],
    )


class BadLine(BaseModel):
    """
    Given line that is not a proxy.
    """
    line: int = Field(
        description='Number of the line, the first item of proxies is 1.',
        examples=[2],
    )
    text: str = Field(
        description='Start of the line, cut where a password can be.',
        examples=['http://user***'],
    )


class AddedProxies(BaseModel):
    """
    Answer of POST /api/proxies.
    """
    proxies: list[ProxySummary] = Field(
        description='Entries of all accepted lines, with those that were saved before.',
    )
    bad_lines: list[BadLine] = Field(description='Given lines that are not a proxy.')


class UpdateProxyRequest(RequestBody):
    """
    Body of PATCH /api/proxies/{proxy_id}, a missing field stays as it is.
    """
    proxy: str | None = Field(
        default=None,
        description='New address in any form.',
        examples=['socks5://user:pass@203.0.113.12:1080'],
    )
    label: str | None = Field(default=None, examples=['Berlin 1'])
    tags: TagList | None = Field(default=None, examples=[['mobile']])
    rotate_url: str | None = Field(
        default=None,
        pattern=r'^https?://\S+$',
        description='Link of the provider that changes the IP. Null takes it away.',
        examples=['https://provider.example/rotate?key=1'],
    )
    sticky_template: str | None = Field(
        default=None,
        description=(
            'Login of the proxy with {user} and {session} in it, for a provider that the app '
            'does not know. Null takes it away.'
        ),
        examples=['{user}-session-{session}'],
    )


class CheckProxiesRequest(RequestBody):
    """
    Body of POST /api/proxies/check.
    """
    proxy_ids: list[str] | None = Field(
        default=None,
        description='Proxies to check. Null or no body: all of them.',
        examples=[['9c1f22ab']],
    )


class DeletedProxy(BaseModel):
    """
    Answer of DELETE /api/proxies/{proxy_id}.
    """
    deleted: str = Field(description='Id of the deleted proxy.', examples=['9c1f22ab'])
