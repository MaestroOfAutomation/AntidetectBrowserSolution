import json
import re
import secrets
import zoneinfo
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from string import ascii_lowercase, digits
from typing import Annotated, Literal, NamedTuple, TypedDict
from urllib.parse import quote

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    field_validator,
    model_validator,
)


class BrowserKind(StrEnum):
    """
    Browser a profile runs in.
    """
    CHROME = 'chrome'
    CHROMIUM = 'chromium'
    ABS = 'abs'


class FingerprintPlatform(StrEnum):
    """
    Operating system that the identity of ABS claims.
    """
    WINDOWS = 'windows'
    MACOS = 'macos'
    LINUX = 'linux'


class ProfileColor(StrEnum):
    """
    Color that tells a profile apart in the app and in the frame of its browser.
    """
    TEAL = 'teal'
    ORANGE = 'orange'
    VIOLET = 'violet'
    GREEN = 'green'
    PINK = 'pink'
    BLUE = 'blue'
    YELLOW = 'yellow'
    RED = 'red'
    BROWN = 'brown'
    GRAY = 'gray'
    NONE = 'none'


class DevicePreset(NamedTuple):
    """
    Device that the identity of ABS claims in place of this computer.
    """
    name: str
    label: str
    gpu_renderer: str
    hardware_concurrency: int
    device_memory: int
    screen_width: int
    screen_height: int
    weight: int
    table: int
    screen_scale: float | None = None
    platform_version: str | None = None
    has_panel: bool = False

    @property
    def is_laptop(self) -> bool:
        """
        Check the form in the label: 'Laptop · Intel Iris Xe Graphics · Core i7-1255U'.
        """
        return self.label.startswith('Laptop')


class CpuShare(NamedTuple):
    """
    Processor that a graphics card comes with and its weight.
    """
    name: str
    threads: int
    weight: int


class DisplayShare(NamedTuple):
    """
    Screen in CSS pixels with its scale and its weight.
    """
    width: int
    height: int
    scale: float
    weight: int


class ShownDevice(NamedTuple):
    """
    Device that sites see with its graphics card: 'This Mac', 'Apple M4 Pro'.
    """
    title: str
    gpu_name: str


class DisplayCard(NamedTuple):
    """
    Graphics card of a Windows PC: 'NVIDIA', '2882', 'NVIDIA GeForce RTX 4060'.
    """
    vendor: str
    card_id: str
    name: str


class DeviceBase(NamedTuple):
    """
    Graphics card with the processors, memory, screens and OS versions of the PCs that have it.
    """
    gpu_renderer: str
    form: str
    weight: int
    cpus: tuple[CpuShare, ...]
    memory_weights: dict[int, int]
    displays: tuple[DisplayShare, ...]
    version_weights: dict[str, int]


class MacBase(NamedTuple):
    """
    Model of a Mac with one chip, its cores, memory and the scaled sizes of its own display.
    """
    gpu_renderer: str
    model: str
    weight: int
    core_weights: dict[int, int]
    memory_weights: dict[int, int]
    panel_displays: tuple[DisplayShare, ...]
    first_macos: tuple[int, ...]
    unsold_memory: dict[int, list[int]]


class DrawnMac(NamedTuple):
    """
    Mac of the catalogue with one number of cores and one size of memory.
    """
    base: MacBase
    cores: int
    memory_gb: int


class WindowsVoices(NamedTuple):
    """
    Voices that Windows installs with a display language: 'de-DE', 'German (Germany)', ['Hedda'].
    """
    lang: str
    language: str
    names: list[str]


class PageScreen(NamedTuple):
    """
    Size of a page in CSS pixels and the pixels of the screen in one of them.
    """
    width: float
    height: float
    pixel_ratio: float


class HandTrait(NamedTuple):
    """
    Habit of a hand as a factor of the average of myuri, with its spreads between people and starts.
    """
    spread: float
    low: float
    high: float
    drift: float
    median: float = 1.0


class HandPause(NamedTuple):
    """
    Pause of a hand between two actions, the spread is that of its logarithm.
    """
    median_ms: float
    spread: float
    low_ms: float
    high_ms: float


class MediaNames(NamedTuple):
    """
    Names of the cameras and of the microphone and speakers pairs of laptops or desktops.
    """
    audio: list[tuple[str, str]]
    cameras: list[str]


class FieldTrial(NamedTuple):
    """
    Experiment that turns features of Google Chrome on or off, up to a version not in it.
    """
    features: tuple[str, ...]
    is_enabled: bool
    first_version: tuple[int, ...]
    end_version: tuple[int, ...]
    is_linux_only: bool = False


class AbsRelease(NamedTuple):
    """
    Build of abs for this computer on GitHub Releases.
    """
    version: str
    asset_name: str
    asset_url: str
    size_bytes: int
    sha256: str | None
    page_url: str


class AbsArchive(NamedTuple):
    """
    Size and SHA-256 of an abs archive that the package knows without asking GitHub.
    """
    size_bytes: int
    sha256: str


class AbsBuild(NamedTuple):
    """
    Build of abs unpacked in the abs folder of the app.
    """
    version: str
    path: Path
    binary_path: Path


class GoogleParts(NamedTuple):
    """
    Parts of Google Chrome that an abs build took from the Google Chrome of this computer.
    """
    widevine_version: str | None
    has_model_library: bool


@dataclass(slots=True)
class AbsProgress:
    """
    Stage of the running download or install of abs.
    """
    stage: str = ''
    done_bytes: int = 0
    total_bytes: int = 0


class EngineFile(NamedTuple):
    """
    Archive of the tunnel program for one system on its page of releases.
    """
    name: str
    size_bytes: int
    sha256: str


class InstallKind(StrEnum):
    """
    Way the running app was installed.
    """
    CHECKOUT = 'checkout'
    DOCKER = 'docker'
    UV_TOOL = 'uv_tool'
    UVX = 'uvx'
    PIPX = 'pipx'
    PIP = 'pip'


class WebRtcPolicy(StrEnum):
    """
    Addresses that WebRTC may reveal.
    """
    PROXY_ONLY = 'proxy_only'
    REAL = 'real'
    DISABLED = 'disabled'


class StartPageKind(StrEnum):
    """
    First tab of a window whose profile has no saved tabs and no start pages.
    """
    PROFILE = 'profile'
    NEW_TAB = 'new_tab'
    ADDRESSES = 'addresses'


class GuiTheme(StrEnum):
    """
    Colours of the GUI.
    """
    SYSTEM = 'system'
    LIGHT = 'light'
    DARK = 'dark'


class ProfileStatus(StrEnum):
    """
    State of a profile in the manager.
    """
    STOPPED = 'stopped'
    STARTING = 'starting'
    RUNNING = 'running'
    FAILED = 'failed'


def generate_short_id() -> str:
    """
    Return a random id of 8 hex digits.
    """
    return secrets.token_hex(4)


def generate_seed() -> int:
    """
    Return a random positive seed of a profile.
    """
    return secrets.randbelow(2 ** 31 - 1) + 1


def generate_sticky_key() -> str:
    """
    Return the random secret that the session ids of a profile come from.
    """
    return secrets.token_hex(16)


def utc_now() -> datetime:
    """
    Return the current time in UTC.
    """
    return datetime.now(UTC)


def replace_half_emoji(record: JsonValue) -> JsonValue:
    """
    Replace half of an emoji in every text of a record: 'Shop \\ud83d' -> 'Shop ?'.
    """
    # Trap: json.loads() takes '"\ud83d"', no page of the window and no file in UTF-8 takes it.
    clean_text: bytes = json.dumps(record, ensure_ascii=False).encode(errors='replace')

    return json.loads(clean_text)


def parse_language(text: str) -> str | None:
    """
    Parse a language code: 'fr_ca' -> 'fr-CA', 'zh-hant-tw' -> 'zh-Hant-TW', None for a word.
    """
    code: re.Match[str] | None = re.fullmatch(
        pattern=r'([a-z]{2,3})(?:[-_]([a-z]{4}))?(?:[-_]([a-z]{2}|\d{3}))?',
        string=text.strip().casefold(),
    )
    if not code:
        return None

    language, script, region = code.groups(default='')

    return '-'.join(filter(None, (language, script.title(), region.upper())))


def clean_lines(lines: list[str]) -> list[str]:
    """
    Return the texts of a list as the window saves them: [' https://a.example ', ''].
    """
    return [line.strip() for line in lines if line.strip()]


def clean_tags(tags: list[str]) -> list[str]:
    """
    Return the tags of a list as the window saves them: ['shop ', 'shop', ''] -> ['shop'].
    """
    return list(dict.fromkeys(clean_lines(tags)))


LineList = Annotated[list[str], AfterValidator(clean_lines)]
TagList = Annotated[list[str], AfterValidator(clean_tags)]


class StoredModel(BaseModel):
    """
    Record of a file in the data folder with the fields that a newer version of the app added.
    """
    model_config = ConfigDict(extra='allow')


class SecretModel(StoredModel):
    """
    Record with secret texts, an error about a wrong field does not quote them.
    """
    model_config = ConfigDict(hide_input_in_errors=True)


class GeoInfo(StoredModel):
    """
    Location of an exit IP.
    """
    ip: str
    country_code: str
    timezone: str
    latitude: float | None = None
    longitude: float | None = None
    city: str | None = None
    # Number and owner of the network of the IP: 64500, 'Example Hosting GmbH'.
    asn: int | None = None
    network: str | None = None
    source: str = ''
    checked_at: datetime = Field(default_factory=utc_now)

    @property
    def place(self) -> str:
        """
        Return the country and city: 'DE Berlin'.
        """
        return f'{self.country_code} {self.city or ""}'.strip()

    def is_moved_from(self, known_geo: 'GeoInfo') -> bool:
        """
        Check if an exit is in another country, two services can put one IP into two countries.
        """
        return (
            self.ip != known_geo.ip
            and self.country_code != known_geo.country_code
        )


class ExitFailure(StrEnum):
    """
    Why the exit of a proxy cannot be used.
    """
    # The server of the proxy does not take a connection.
    DOWN = 'down'
    BAD_LOGIN = 'bad_login'
    NO_TRAFFIC = 'no_traffic'
    TOO_MANY = 'too_many'
    # The proxy works, this one exit does not.
    DEAD = 'dead'
    TAKEN = 'taken'
    NOT_CHANGED = 'not_changed'
    BUSY = 'busy'
    # This computer has no program for the link of the server, nobody has asked the server.
    NO_TUNNEL = 'no_tunnel'


class ProxyCheck(StoredModel):
    """
    Result of the last check of a proxy.
    """
    is_ok: bool
    geo: GeoInfo | None = None
    latency_ms: int | None = None
    error: str = ''
    failure: ExitFailure | None = None
    ip_changes: bool | None = None
    checked_at: datetime = Field(default_factory=utc_now)


class StickyState(StrEnum):
    """
    State of the session id in the proxy login of a profile.
    """
    OFF = 'off'
    ACTIVE = 'active'
    OWN = 'own'
    UNKNOWN = 'unknown'
    NO_LOGIN = 'no_login'
    NO_PROXY = 'no_proxy'
    FULL = 'full'


class ExitState(StrEnum):
    """
    Exit IP of a sticky profile compared with the one seen before.
    """
    SAME = 'same'
    CHANGED = 'changed'
    SILENT = 'silent'


class StrictSession(NamedTuple):
    """
    Parts of a login that ask for an error, not for another IP, when its device is gone.
    """
    session_mark: str = ''
    options: tuple[tuple[str, str], ...] = ()
    ending: str = ''


class StickyProvider(NamedTuple):
    """
    Place of a session id in the logins of a proxy provider, from its documentation.
    """
    name: str
    hosts: tuple[str, ...]
    docs_url: str
    session_mark: str
    own_pattern: str
    is_in_password: bool = False
    login_pattern: str = ''
    login_prefix: str = ''
    ports: tuple[range, ...] = ()
    id_length: int = 12
    id_characters: str = ascii_lowercase + digits
    options: tuple[tuple[str, str], ...] = ()
    later_marks: tuple[str, ...] = ()
    ending: str = ''
    # '(?!)' matches no text.
    removed_pattern: str = '(?!)'
    weak_mark_pattern: str = '(?!)'
    strict: StrictSession = StrictSession()
    first_separator: str = ''
    separator: str = ''
    lifetime_s: int | None = None
    idle_limit_s: int | None = None


class GivenSession(NamedTuple):
    """
    Session id that a pasted login has: 'mine1234' of 'bob-session-mine1234'.
    """
    field_name: str
    start: int
    end: int
    session_id: str
    provider: StickyProvider | None


class OldFingerprint(StoredModel):
    """
    Fingerprint that a profile had before a new one.
    """
    seed: int
    device: str | None
    device_table: int
    fingerprint_config: dict[str, JsonValue]
    claims_screen: bool | None = None
    replaced_at: datetime = Field(default_factory=utc_now)


class StickyExit(StoredModel):
    """
    Last exit that a profile had with one login of its proxy.
    """
    login_id: str
    geo: GeoInfo | None = None
    ip_changes: bool | None = None
    changed_at: datetime | None = None
    failed_at: datetime | None = None
    error: str = ''


class FamilyKind(StrEnum):
    """
    Way of a saved proxy to give its profiles their exits.
    """
    SINGLE = 'single'
    SESSION = 'session'
    PORTS = 'ports'
    ROTATION = 'rotation'


class ExitOutcome(StrEnum):
    """
    Effect of a reset of the browser data on the exit of a profile.
    """
    SESSION = 'session'
    PORT = 'port'
    NO_PORT = 'no_port'
    OWN = 'own'
    SINGLE = 'single'
    LINK = 'link'
    OFF = 'off'
    KEPT = 'kept'
    NO_PROXY = 'no_proxy'
    PROXY_GONE = 'proxy_gone'


class ExitChange(BaseModel):
    """
    Exit IP of a profile after a reset of its browser data.
    """
    profile_id: str
    is_new: bool = Field(
        description='The next start takes another exit of the proxy. Nothing has checked it yet.',
    )
    outcome: ExitOutcome = Field(
        description=(
            'session: a new session id. port: another port of the range. The IP stays with every '
            'other value. no_port: every other port has a profile. own: the login has a session '
            'id of its own. single: the proxy has no sessions or ports. link: only the rotation '
            'link of the proxy changes the IP. off: "Keep one IP" is off, the provider picks the '
            'IP. kept: the caller asked to keep it. no_proxy: the profile has no proxy. '
            'proxy_gone: its saved proxy is deleted.'
        ),
    )
    text: str = Field(description='The outcome in words, for the user.')


class ExitForecast(NamedTuple):
    """
    Exit IPs of profiles after a reset, with one sentence about all of them.
    """
    changes: list[ExitChange]
    new_count: int
    text: str


class ProxyChild(BaseModel):
    """
    Exit that one profile has of its proxy.
    """
    profile_id: str
    profile_name: str
    session_id: str = ''
    port: int | None = None
    ip: str | None = None
    country_code: str | None = None
    city: str | None = None
    checked_at: datetime | None = None
    changed_at: datetime | None = None
    is_alive: bool | None = None
    error: str = ''


class ExitReport(BaseModel):
    """
    Exit IP of a sticky profile with its last change.
    """
    state: ExitState = Field(
        description=(
            'same: no change. changed: the provider gave another IP, during this run or since '
            'the last one. silent: two checks in a row failed.'
        ),
    )
    ip: str = Field(description='Last seen exit IP.', examples=['203.0.113.7'])
    country_code: str = Field(examples=['DE'])
    timezone: str = Field(examples=['Europe/Berlin'])
    city: str | None = Field(default=None, examples=['Berlin'])
    previous_ip: str | None = Field(
        default=None,
        description='Exit IP before the change.',
        examples=['203.0.113.6'],
    )
    previous_country_code: str | None = Field(default=None, examples=['DE'])
    changed_at: datetime | None = Field(default=None, description='When the app noticed it.')
    checked_at: datetime
    text: str = Field(description='What happened, for the user.')
    warnings: list[str] = Field(
        default_factory=list,
        description='What the running browser still shows of the old exit.',
    )
    needs_restart: bool = Field(
        default=False,
        description='Only a restart of the profile repairs the warnings.',
    )
    pages_stopped: bool = Field(
        default=False,
        description='Always false since 6.2: a new IP stops no pages. Scripts can still read it.',
    )


class StickyStatus(BaseModel):
    """
    Sticky session of a profile.
    """
    enabled: bool = Field(description='Switch of the profile.')
    state: StickyState = Field(
        description=(
            'off: the switch is off. active: the app adds a session id to the proxy login. '
            'own: the login has a session id already, the app keeps it. unknown: the app does '
            'not know the login format, the login stays as it is. no_login: the proxy has no '
            'user name. no_proxy: the profile has no proxy. full: every port of the proxy has '
            'another profile.'
        ),
    )
    provider: str | None = Field(
        default=None,
        description='Recognised provider of the proxy.',
        examples=['Oxylabs'],
    )
    lifetime_s: int | None = Field(
        default=None,
        description='Longest time of a session that the provider documents. Null: it has none.',
        examples=[86400],
    )
    text: str = Field(description='The state in words, for the user.')
    current_exit: ExitReport | None = Field(
        default=None,
        description='Exit IP of the running browser, else the last known one.',
    )
    is_pending: bool = Field(
        default=False,
        description='The running browser keeps its old login until its next start.',
    )
    next_exit: ExitReport | None = Field(
        default=None,
        description='Exit IP after the restart that is_pending asks for, when it is known.',
    )


class RequestBody(BaseModel):
    """
    Body of a request to the local API.
    """
    # Workaround: pydantic looks into a text only with a limit, and lets '"\\ud83d"' in: half of an
    # emoji. A window with it answers 500.
    model_config = ConfigDict(extra='forbid', str_min_length=0)


class StickyUpdate(RequestBody):
    """
    Body of PATCH /api/profiles/{reference}/sticky, a missing field stays as it is.
    """
    enabled: bool | None = Field(default=None, description='Keep one exit IP for the profile.')
    template: str | None = Field(
        default=None,
        description=(
            'Login of a provider that the app does not know, with {user}, {password} and '
            '{session}. It belongs to the saved proxy: every profile of the proxy gets it. '
            'Null takes it away.'
        ),
        examples=['{user}-session-{session}'],
    )


class ProxyEntry(StoredModel):
    """
    Saved proxy that profiles use.
    """
    proxy_id: str = Field(default_factory=generate_short_id)
    url: str
    label: str = ''
    tags: list[str] = Field(default_factory=list)
    rotate_url: str | None = None
    sticky_template: str | None = None
    subscription_url: str | None = None
    check: ProxyCheck | None = None
    given_port: int | None = None
    throwaway: bool = False
    created_at: datetime = Field(default_factory=utc_now)


class LegacyInfo(StoredModel):
    """
    Identity a profile had in version 1.x.
    """
    user_agent: str = ''
    platform: str = ''
    screen_width: int | None = None
    screen_height: int | None = None
    converted_at: datetime = Field(default_factory=utc_now)


class LegacyState(StoredModel):
    """
    Names of 1.x profiles converted already.
    """
    profile_id_by_name: dict[str, str] = Field(default_factory=dict)


class Profile(StoredModel):
    """
    Browser identity with its storage, proxy and location.
    """
    profile_id: str = Field(default_factory=generate_short_id)
    name: str
    browser: BrowserKind = BrowserKind.CHROME
    proxy_id: str | None = None
    needs_proxy: bool = False
    tags: list[str] = Field(default_factory=list)
    notes: str = ''
    color: str | None = None
    start_urls: list[str] = Field(default_factory=list)
    tabs: list[str] = Field(default_factory=list)
    seed: int = Field(default_factory=generate_seed)
    fingerprint_platform: FingerprintPlatform | None = None
    device: str | None = None
    device_table: int = 6
    fingerprint_config: dict[str, JsonValue] = Field(default_factory=dict)
    window_width: int | None = None
    window_height: int | None = None
    language: str | None = None
    timezone: str | None = None
    geolocation: bool = True
    webrtc: WebRtcPolicy = WebRtcPolicy.PROXY_ONLY
    allows_own_ip: bool = False
    sticky_session: bool = False
    replaces_session: bool = False
    sticky_key: str = Field(default_factory=generate_sticky_key)
    sticky_exit: StickyExit | None = None
    proxy_port: int | None = None
    extensions: bool = True
    extension_names: list[str] | None = None
    extensions_left_out: list[str] | None = None
    cdp: bool = False
    lean: bool = False
    data_dir: str | None = None
    legacy: LegacyInfo | None = None
    moved_from: str = ''
    throwaway: bool = False
    created_at: datetime = Field(default_factory=utc_now)
    last_started_at: datetime | None = None
    last_started_headless: bool = False
    claims_screen: bool | None = None
    old_fingerprint: OldFingerprint | None = None


class ProfileTemplate(StoredModel):
    """
    Settings that new profiles take, without anything that belongs to one of them.
    """
    name: str
    browser: BrowserKind
    fingerprint_platform: FingerprintPlatform | None = None
    tags: list[str] = Field(default_factory=list)
    start_urls: list[str] = Field(default_factory=list)
    window_width: int | None = None
    window_height: int | None = None
    language: str | None = None
    timezone: str | None = None
    geolocation: bool = True
    webrtc: WebRtcPolicy = WebRtcPolicy.PROXY_ONLY
    extensions: bool = True
    extension_names: list[str] | None = None
    extensions_left_out: list[str] | None = None
    cdp: bool = False
    lean: bool = False


class SharedLink(StoredModel):
    """
    Bookmark that profiles share, 'folder' is its way inside their folder: 'Shops / Germany'.
    """
    title: str
    url: str
    folder: str = ''


class SharedBookmarks(StoredModel):
    """
    Folder of bookmarks for all profiles, or for those with one of the tags.
    """
    title: str = 'Shared'
    links: list[SharedLink] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)


class FoundFolder(NamedTuple):
    """
    Folder in the bookmarks of a profile and its place in the list of its parent.
    """
    siblings: list[dict[str, JsonValue]]
    index: int
    folder: dict[str, JsonValue]


class TrashMark(StoredModel):
    """
    When a profile went into the trash and how much it takes there, None until that is counted.
    """
    deleted_at: datetime = Field(default_factory=utc_now)
    size_bytes: int | None = None


class TrashedProfile(NamedTuple):
    """
    Deleted profile that can still come back.
    """
    trash_id: str
    name: str
    deleted_at: datetime
    expires_at: datetime
    size_bytes: int | None


class RestoredProfile(NamedTuple):
    """
    Profile that came back from the trash and what it could not keep.
    """
    profile: Profile
    changes: list[str]


class Extension(NamedTuple):
    """
    Unpacked extension of the app, 'problem' says why no browser loads it.
    """
    name: str
    title: str
    extension_id: str
    path: Path
    is_shared: bool
    version: str = ''
    manifest_version: int = 3
    permissions: tuple[str, ...] = ()
    pages: tuple[str, ...] = ()
    problem: str = ''
    tags: tuple[str, ...] = ()
    icon: str = ''
    is_visible: bool = False
    is_from_store: bool = False


class ExtensionRecord(StoredModel):
    """
    Place and updates of an extension, which its folder does not have.
    """
    every_profile: bool | None = None
    tags: list[str] = Field(default_factory=list)
    updates_itself: bool = False
    checked_at: datetime | None = None
    new_version: str = ''
    new_rights: list[str] = Field(default_factory=list)
    allowed_rights: list[str] = Field(default_factory=list)
    refused_version: str = ''
    is_gone: bool = False


class ExtensionPlace(NamedTuple):
    """
    Profiles that load an extension.
    """
    every_profile: bool = False
    tags: tuple[str, ...] = ()
    profile_ids: tuple[str, ...] = ()


class StoreVersion(NamedTuple):
    """
    Answer of the Chrome Web Store about an extension, without a version when it has no newer one.
    """
    version: str = ''
    is_gone: bool = False


class InstallPages(StoredModel):
    """
    Pages that an extension has opened in a profile after its installation, without their queries.
    """
    version: str
    urls: list[str] = Field(default_factory=list)


class TwoFactorKey(SecretModel):
    """
    Key of an authenticator app, the codes of 2FA come from it and from the time.
    """
    # Without 'repr=False' the key goes into every log line and traceback with the model.
    secret: str = Field(repr=False)
    algorithm: Literal['SHA1', 'SHA256', 'SHA512'] = 'SHA1'
    digit_count: int = Field(default=6, ge=6, le=8)
    period_s: int = Field(default=30, ge=10, le=300)
    site: str = ''
    account: str = ''


class TypedPart(StrEnum):
    """
    Part of an account that goes into a form, in the order in which sites ask for them.
    """
    LOGIN = 'login'
    PASSWORD = 'password'
    CODE = 'code'


class KeyPlace(StrEnum):
    """
    Place where a computer keeps the key of the vault.
    """
    KEYCHAIN = 'keychain'
    DPAPI = 'dpapi'
    SECRET_SERVICE = 'secret_service'
    FILE = 'file'


class VaultState(NamedTuple):
    """
    State of the vault for the window, 'problem' says why it is closed.
    """
    problem: str = ''
    is_damaged: bool = False
    has_password: bool = False
    place: KeyPlace | None = None


class Passkey(SecretModel):
    """
    Passkey of an account, it opens the account in every profile that may use the account.
    """
    # base64url without padding, as sites get them: 'k3J9xQ'.
    passkey_id: str
    rp_id: str
    user_id: str = Field(repr=False)
    user_name: str = ''
    display_name: str = ''
    # PKCS #8 in base64: 'MIGHAgEAMBMG…', a P-256 key.
    private_key: str = Field(repr=False)
    created_at: datetime = Field(default_factory=utc_now)


class PasskeyAction(StrEnum):
    """
    Request of a site for a passkey, as WebAuthn calls it.
    """
    CREATE = 'create'
    GET = 'get'


class PasskeyRequest(NamedTuple):
    """
    Request of a site to create a passkey or to sign in with one.
    """
    request_id: int
    action: PasskeyAction
    rp_id: str
    origin: str
    is_cross_origin: bool
    challenge: str
    user_id: str
    user_name: str
    display_name: str
    algorithms: list[int]
    # Passkeys that the site knows: a new one is not for them, a sign-in takes only them.
    listed_ids: list[str]
    extension_names: list[str]
    needs_other_device: bool


class PasskeyEvent(NamedTuple):
    """
    News of the extension with passkeys: 'create', 'get', 'choice' or 'end' of a request.
    """
    kind: str
    request_id: int
    text: str


class NewPasskey(NamedTuple):
    """
    New passkey with the answer that its site gets.
    """
    passkey: Passkey
    answer: str


class SiteLogin(SecretModel):
    """
    Account on a site with everything that signs in to it.
    """
    login_id: str = Field(default_factory=generate_short_id)
    site: str
    # Page with the login form, empty for the first page of the site.
    address: str = ''
    login: str = ''
    # Without 'repr=False' the secrets go into every log line and traceback with the model.
    password: str = Field(default='', repr=False)
    two_factor: TwoFactorKey | None = Field(default=None, repr=False)
    backup_codes: list[str] = Field(default_factory=list, repr=False)
    used_codes: list[str] = Field(default_factory=list, repr=False)
    passkeys: list[Passkey] = Field(default_factory=list, repr=False)
    note: str = Field(default='', repr=False)
    # '[]' in both means every profile.
    profile_ids: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    used_at_by_profile: dict[str, datetime] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=utc_now)
    changed_at: datetime = Field(default_factory=utc_now)

    @property
    def title(self) -> str:
        """
        Return the account without words of a language: 'github.com (ann@mail.example)'.
        """
        return f'{self.site} ({self.login})' if self.login else self.site

    def has_part(self, part: TypedPart) -> bool:
        """
        Check if the account has something for a field of a form.
        """
        text_by_part: dict[TypedPart, object] = {
            TypedPart.LOGIN: self.login,
            TypedPart.PASSWORD: self.password,
            TypedPart.CODE: self.two_factor,
        }

        return bool(text_by_part[part])

    @property
    def is_limited(self) -> bool:
        """
        Check if only some profiles may use the account.
        """
        return bool(self.profile_ids or self.tags)


class DeletedLogin(SecretModel):
    """
    Account in the trash, or a passkey of it with the names of its account.
    """
    deleted_id: str = Field(default_factory=generate_short_id)
    login: SiteLogin = Field(repr=False)
    is_passkey: bool = False
    deleted_at: datetime = Field(default_factory=utc_now)


class LoginRecords(SecretModel):
    """
    Accounts of the vault, the disk has them only encrypted.
    """
    logins: list[SiteLogin] = Field(default_factory=list, repr=False)
    deleted: list[DeletedLogin] = Field(default_factory=list, repr=False)
    is_link_told: bool = False


class SignInEnd(NamedTuple):
    """
    Parts that a profile has typed into a site and the one that the site still asks for.
    """
    typed: list[TypedPart]
    refused: TypedPart | None = None


class VaultCopy(NamedTuple):
    """
    Copy of the vault with the number of its accounts, None when its key is not here.
    """
    name: str
    made_at: datetime
    login_count: int | None


class RestoredCopy(NamedTuple):
    """
    Numbers of the accounts that a copy has brought back and of those that it has changed.
    """
    returned_count: int
    changed_count: int


class LoginColumn(StrEnum):
    """
    Column of a table with accounts.
    """
    SITE = 'site'
    LOGIN = 'login'
    PASSWORD = 'password'
    TWO_FACTOR = 'two_factor'
    BACKUP_CODES = 'backup_codes'
    NOTE = 'note'


class ParsedLogin(NamedTuple):
    """
    Line of a table with its account, or why there is none.
    """
    number: int
    login: SiteLogin | None = None
    problem: str = ''


class LoginTable(NamedTuple):
    """
    Rows of a table with the numbers of their lines, 'columns' are the places of the known ones.
    """
    rows: list[tuple[int, list[str]]]
    columns: dict[LoginColumn, list[int]]
    has_header: bool = False


class LoginChange(StrEnum):
    """
    Change that an account of a table brings to the page Logins.
    """
    NEW = 'new'
    CHANGED = 'changed'
    SAME = 'same'


class ComputerSlot(StoredModel):
    """
    Way of one computer to the key of the vault, Windows keeps the encrypted key in 'sealed_key'.
    """
    place: KeyPlace
    sealed_key: str = Field(default='', repr=False)


class TakenLogins(NamedTuple):
    """
    Count of the accounts of a file with the ids here of those that were here already.
    """
    added_count: int
    united_count: int
    id_by_id: dict[str, str]


class PasswordSlot(StoredModel):
    """
    Key of the vault under the recovery password.
    """
    salt: str
    nonce: str
    sealed_key: str = Field(repr=False)


class VaultFile(StoredModel):
    """
    File with the encrypted accounts and with the ways to their key.
    """
    kind: Literal['abs-logins'] = 'abs-logins'
    format_number: int = 1
    # It becomes a file name and an argument of 'security', a file of a stranger has it too.
    vault_id: str = Field(pattern='^[0-9a-f]{16}$')
    computers: list[ComputerSlot] = Field(default_factory=list)
    password: PasswordSlot | None = None
    nonce: str
    sealed: str = Field(repr=False)


class TwoFactorBatch(NamedTuple):
    """
    Keys of one QR code, an export of Google Authenticator can be several codes.
    """
    keys: list[TwoFactorKey]
    left_count: int = 0
    part_count: int = 1
    part_index: int = 0


class TwoFactorCode(NamedTuple):
    """
    Code of an authenticator app, the period it belongs to and the seconds that it still lives.
    """
    text: str
    period_index: int
    left_s: float


class FindingCode(StrEnum):
    """
    Problem that a check of a profile finds.
    """
    NO_PROXY = 'no_proxy'
    PROXY_FAILED = 'proxy_failed'
    WEBRTC_LEAK = 'webrtc_leak'
    EXTENSION_PROXY = 'extension_proxy'
    EXTENSION_WEBRTC = 'extension_webrtc'
    TIMEZONE_DIFFERS = 'timezone_differs'
    KEY_REFUSED = 'key_refused'
    PAGE_DIFFERS = 'page_differs'
    COUNTRY_CHANGED = 'country_changed'
    SAME_DEVICE = 'same_device'
    REAL_DEVICE = 'real_device'
    DATA_CENTER_IP = 'data_center_ip'


class FindingFix(StrEnum):
    """
    Setting of a profile that repairs a problem.
    """
    PROXY = 'proxy'
    WEBRTC = 'webrtc'
    EXTENSIONS = 'extensions'
    TIMEZONE = 'timezone'
    KEYS = 'keys'
    FINGERPRINT = 'fingerprint'
    BROWSER = 'browser'


class HistoryEventKind(StrEnum):
    """
    Kind of an event in the history of a profile.
    """
    STARTED = 'started'
    EXIT_CHANGED = 'exit_changed'
    COOKIES_IMPORTED = 'cookies_imported'
    VISITS_IMPORTED = 'visits_imported'
    WARMED_UP = 'warmed_up'
    RESET = 'reset'


class HistoryChangeCode(StrEnum):
    """
    Change that sites saw since the start before.
    """
    COUNTRY = 'country'
    OWN_IP = 'own_ip'
    PROXY = 'proxy'
    DEVICE = 'device'
    FINGERPRINT = 'fingerprint'
    BROWSER = 'browser'
    WINDOW = 'window'
    EXTENSIONS = 'extensions'


class HistoryChange(BaseModel):
    """
    Change that sites saw, with what was there before.
    """
    code: HistoryChangeCode = Field(
        description=(
            'country: the exit IP is in another country. own_ip: the IP of the computer, before '
            'that a proxy. proxy: the other way round. device: another device. fingerprint: the '
            'same device with another `seed` or `fingerprint_config`. browser: another browser. '
            'window: no window after a start with one, or the other way round, when sites see '
            'it. extensions: another set of unpacked extensions.'
        ),
    )
    before: str | None = Field(
        default=None,
        description='What was there before, in words. Null for fingerprint.',
        examples=['DE Berlin'],
    )


class HistoryEvent(StoredModel):
    """
    Start of a profile with what sites saw, a new exit IP, an import, a warm-up or a reset.
    """
    event: HistoryEventKind = Field(
        description=(
            'started: the browser opened. exit_changed: the exit IP changed while it was open. '
            'cookies_imported: cookies came from a file. visits_imported: the browsing history of '
            'another browser came. warmed_up: a warm-up ended, by itself or before its time. '
            'reset: cookies, logins and tabs were deleted.'
        ),
    )
    at: AwareDatetime
    stopped_at: AwareDatetime | None = Field(
        default=None,
        description='Null: the browser runs, or the app or the script quit before it.',
    )
    browser: BrowserKind | None = None
    browser_version: str | None = Field(default=None, examples=['159.0.8154.113-1'])
    headless: bool | None = Field(default=None, description='The browser had no window.')
    device: str | None = Field(
        default=None,
        description='Device that sites saw.',
        examples=['Windows · Laptop · Core i7-13650HX'],
    )
    fingerprint: str | None = Field(
        default=None,
        description=(
            'Mark of the fingerprint: another one after a change of `seed`, `device` or '
            '`fingerprint_config`. Null: Chrome and Chromium show the computer itself.'
        ),
        examples=['5f1c09ab'],
    )
    screen_width: int | None = Field(
        default=None,
        description='Null: sites saw the screen of the computer.',
        examples=[1920],
    )
    screen_height: int | None = Field(default=None, examples=[1080])
    has_proxy: bool | None = Field(
        default=None,
        description='False: sites saw the IP of the computer, which is not kept here.',
    )
    geo: GeoInfo | None = Field(
        default=None,
        description=(
            'Exit IP that sites saw, with its place. Null with a proxy: it did not answer at '
            'the start.'
        ),
    )
    ip_changes: bool | None = Field(
        default=None,
        description=(
            'True: the proxy gives another IP with each request, and sites saw more than this '
            'one. Null: no check has told it.'
        ),
    )
    extension_names: list[str] = Field(
        default=[],
        description='Folders of the unpacked extensions that the browser loaded.',
        examples=[['sample-wallet']],
    )
    cookie_count: int | None = Field(
        default=None,
        description='Imported cookies, or the new ones after a warm-up.',
    )
    visit_count: int | None = Field(
        default=None,
        description='Imported visits of the browsing history.',
    )
    search_count: int | None = Field(default=None, description='Searches of a warm-up.')
    site_count: int | None = Field(default=None, description='Sites of a warm-up.')
    video_count: int | None = Field(default=None, description='Videos of a warm-up.')
    changes: list[HistoryChange] = Field(
        default=[],
        description=(
            'What sites saw changed since the start before. They often ask to confirm a login '
            'then.'
        ),
    )

    @model_validator(mode='after')
    def check_browser(self) -> 'HistoryEvent':
        """
        Refuse a start without its browser.
        """
        if self.event is HistoryEventKind.STARTED and not self.browser:
            raise ValueError('No browser of a start.')

        return self


class LastOpen(NamedTuple):
    """
    Last start from a history file, with the time and the size that the file had then.
    """
    changed_at_ns: int
    size_bytes: int
    event: HistoryEvent | None


class ProfileFinding(BaseModel):
    """
    Problem of a profile with the way to repair it.
    """
    code: FindingCode
    title: str = Field(examples=['The time zone is not the one of the proxy'])
    text: str = Field(
        examples=['A page sees Europe/Moscow, the exit IP is in America/New_York.'],
    )
    fix: FindingFix | None = Field(
        default=None,
        description='Setting of the profile that repairs it. Null: the advice names another way.',
    )
    advice: str = Field(
        description='What to do, in words.',
        examples=['Let the time zone follow the proxy.'],
    )


class PageValues(BaseModel):
    """
    Values that a page or its worker reads, null for one that an extension took away.
    """
    user_agent: str | None
    platform_version: str | None
    gpu_renderer: str | None
    hardware_concurrency: int | None
    device_memory: int | float | None
    timezone: str
    languages: list[str]


class PageReport(BaseModel):
    """
    Everything that the page of a check reads.
    """
    page: PageValues
    worker: PageValues
    screen_width: int
    screen_height: int
    webrtc_hosts: list[str]


class SeenDevice(BaseModel):
    """
    Device and place that a page saw in a check of a profile.
    """
    gpu_renderer: str | None = Field(
        description='Graphics card as WebGL names it. Null: no WebGL.',
        examples=['ANGLE (Apple, ANGLE Metal Renderer: Apple M3 Pro, Unspecified Version)'],
    )
    hardware_concurrency: int | None = Field(examples=[12])
    device_memory: int | float | None = Field(
        description='Memory in GB as Chrome rounds it.',
        examples=[16],
    )
    screen_width: int | None = Field(
        description='Null: a window shows the screen of this computer.',
        examples=[2560],
    )
    screen_height: int | None = Field(examples=[1440])
    timezone: str | None = Field(
        description='Null: the exit of the proxy is not known, and the time zone comes from it.',
        examples=['Europe/Berlin'],
    )
    languages: list[str] | None = Field(
        description='Null: the exit of the proxy is not known.',
        examples=[['de-DE', 'de', 'en-US', 'en']],
    )
    webrtc_ips: list[str] | None = Field(
        description=(
            'IP addresses in WebRTC. Empty: a page gets none. '
            'Null: no proxy, or WebRTC goes past it.'
        ),
        examples=[['203.0.113.7']],
    )


class ProfileCheck(BaseModel):
    """
    Check of a profile with what a page saw and what to repair.
    """
    profile_id: str
    findings: list[ProfileFinding] = Field(description='Empty: no problems found.')
    seen: SeenDevice
    geo: GeoInfo | None = Field(
        description='Location of the exit IP. Null: no proxy, or its exit is not known yet.',
    )
    is_exit_checked: bool = Field(
        description=(
            'The proxy gave its exit IP during this check. False: no proxy, it does not answer, '
            'or an open browser uses it: the check leaves such a proxy alone and takes the last '
            'known exit.'
        ),
    )
    checked_at: datetime = Field(default_factory=utc_now)


class HealthState(StrEnum):
    """
    Outcome of one check of antidetect doctor.
    """
    OK = 'ok'
    WARNING = 'warning'
    FAILED = 'failed'


class HealthFact(BaseModel):
    """
    Line of antidetect doctor.
    """
    state: HealthState
    name: str
    text: str

    @property
    def line(self) -> str:
        """
        Return the fact as a line: 'ok       disk           120 GB free in /tmp'.
        """
        return f'{self.state.value:<8} {self.name:<14} {self.text}'


class AlikeProfiles(NamedTuple):
    """
    Other profiles that show sites the device of a profile, of a claimed device those on the same
    exit IP when there are any.
    """
    oldest: Profile
    count: int
    # Devices of the same OS that nobody shows yet, 0: only another proxy parts them.
    free_count: int
    is_real: bool
    # None: the exit of a proxy is not known yet.
    is_exit_shared: bool | None
    is_kept: bool


class WindowSize(BaseModel):
    """
    Size of a browser window in pixels.
    """
    width: int = Field(ge=200, le=10000, examples=[1440])
    height: int = Field(ge=200, le=10000, examples=[900])


class ProfileFields(RequestBody):
    """
    Settings of a profile that a program gives, a missing one stays as it is.
    """
    proxy: str | None = Field(
        default=None,
        description=(
            'Proxy in one of the forms socks5://user:pass@host:port, http://host:port, '
            'host:port:user:pass, user:pass@host:port, user:pass:host:port, or the proxy_id of a '
            'saved one. A new address joins the saved proxies. Null takes the proxy away: the '
            'browser goes out with the IP of the computer.'
        ),
        examples=['socks5://user:pass@203.0.113.10:1080'],
    )
    sticky_session: bool | None = Field(
        default=None,
        description='Keep one exit IP of a rotating proxy for this profile (experimental).',
        examples=[True],
    )
    browser: BrowserKind | None = Field(
        default=None,
        description=(
            'Browser of the profile. Without it os, device, seed and fingerprint_config choose '
            'ABS, and any other new profile gets default_browser of GET /api/info.'
        ),
        examples=['abs'],
    )
    os: FingerprintPlatform | None = Field(
        default=None,
        description=(
            'OS that sites see, ABS only. Another OS than that of the computer gets a device '
            'drawn from the seed. Null: the OS of the computer.'
        ),
        examples=['windows'],
    )
    device: str | None = Field(
        default=None,
        description=(
            'Name of a device from GET /api/devices, ABS only. Null: the one that the seed draws. '
            '"host" shows the real Mac on a Mac.'
        ),
        examples=['windows-rtx-3060'],
    )
    seed: int | None = Field(
        default=None,
        ge=1,
        le=2**32 - 1,
        description=(
            'Number that the device and the noise of canvas and WebGL come from, ABS only. A new '
            'profile without it draws a device that no other profile shows.'
        ),
        examples=[1234567],
    )
    fingerprint_config: dict[str, JsonValue] | None = Field(
        default=None,
        description='Own identity keys of ABS, they win over the device. {} takes them away.',
        examples=[{'device_memory': 16}],
    )
    timezone: str | None = Field(
        default=None,
        description='IANA time zone of the browser. Null: the one of the exit IP.',
        examples=['Europe/Paris'],
    )
    language: str | None = Field(
        default=None,
        description='First language of the browser. Null: the one of the country of the exit IP.',
        examples=['fr-FR'],
    )
    geolocation: bool | None = Field(
        default=None,
        description=(
            'A site that may read the location gets the one of the exit IP. False: the one of '
            'the computer.'
        ),
        examples=[True],
    )
    webrtc: WebRtcPolicy | None = Field(
        default=None,
        description=(
            'proxy_only: WebRTC never goes past the proxy. real: it can show the real IP. '
            'disabled: no WebRTC addresses.'
        ),
        examples=['proxy_only'],
    )
    start_urls: LineList | None = Field(
        default=None,
        description=(
            'Pages that open with the browser. The app and POST …/start open the saved tabs '
            'instead when the profile has them.'
        ),
        examples=[['https://example.com']],
    )
    window: WindowSize | None = Field(
        default=None,
        description='Size of the window. Null: a common one inside the screen of the device.',
    )
    lean: bool | None = Field(
        default=None,
        description='Less memory for each browser, for many profiles at once.',
        examples=[True],
    )
    extensions: bool | None = Field(
        default=None,
        description=(
            'Load unpacked extensions: those of extension_names, or all shared ones. True alone '
            'after an empty list loads the shared ones again.'
        ),
        examples=[True],
    )
    extension_names: list[str] | None = Field(
        default=None,
        description=(
            'Only these extensions, names from GET /api/extensions. Null: each one from the '
            'extensions folder of the app. Without extensions in the same request a list turns '
            'them on, [] off.'
        ),
        examples=[['sample-wallet']],
    )
    tags: TagList | None = Field(default=None, examples=[['shop']])
    color: ProfileColor | None = Field(
        default=None,
        description=(
            'Color of the profile in the app and of the frame of its browser, which gets it at '
            'the next start. A new profile without it gets one that few others have.'
        ),
        examples=['teal'],
    )
    notes: str | None = Field(default=None, examples=['Paid until March'])

    @model_validator(mode='before')
    @classmethod
    def drop_save_traffic(cls, fields: JsonValue | bytes) -> JsonValue | bytes:
        """
        Drop a 'save_traffic' that is off.
        """
        # 3.0.1 answers "save_traffic": "off" in the settings of every profile, and a script can
        # send them back. A body without 'Content-Type: application/json' comes as bytes.
        if not isinstance(fields, dict) or fields.get('save_traffic', '') not in ('off', None):
            return fields

        return {
            field_name: value
            for field_name, value in fields.items()
            if field_name != 'save_traffic'
        }

    @field_validator('timezone')
    @classmethod
    def check_timezone(cls, timezone: str | None) -> str | None:
        """
        Refuse a time zone that Chrome does not know.
        """
        if (
                timezone is not None
                and timezone not in zoneinfo.available_timezones()
        ):
            raise ValueError(f'No time zone "{timezone}". Write one like Europe/Berlin.')

        return timezone

    @field_validator('language')
    @classmethod
    def check_language(cls, language: str | None) -> str | None:
        """
        Write a language as Chrome does: 'fr_ca' -> 'fr-CA', refuse a word.
        """
        if language is None:
            return None

        code: str | None = parse_language(language)
        if not code:
            raise ValueError(f'No language code "{language}". Write one like fr-CA.')

        return code


class FileStamp(NamedTuple):
    """
    Time and size of a file, other ones after each write.
    """
    written_at_ns: int
    size_bytes: int


class FolderVersion(BaseModel):
    """
    Newest version of the app that has opened a data folder.
    """
    version: str = '2.10.0'
    is_announced: bool = True
    old_version: str | None = None


class AiSource(StoredModel):
    """
    Provider of models that the person has connected, with its key and its usual model.
    """
    source_id: str = Field(default_factory=generate_short_id)
    name: str
    url: str
    key: str = Field(default='', repr=False)
    model: str = ''


class OneTimeChoice(StoredModel):
    """
    Proxy and template of the last one-time profile, the next one takes them too.
    """
    proxy_id: str | None = None
    template: str = ''


class Settings(StoredModel):
    """
    Settings shared by all profiles.
    """
    default_browser: BrowserKind = BrowserKind.CHROME
    is_browser_chosen: bool = False
    is_chromium_automatic: bool = False
    chrome_path: str | None = None
    abs_path: str | None = None
    gui_port: int = 8188
    restore_tabs: bool = True
    start_page: StartPageKind = StartPageKind.PROFILE
    start_urls: list[str] = Field(default_factory=list)
    check_updates: bool = True
    theme: GuiTheme = GuiTheme.SYSTEM
    language: str = ''
    renew_deletes_data: bool = False
    renew_takes_ip: bool = True
    never_own_ip: bool = False
    legacy_converted: int = 0
    is_warm_up_known: bool = False
    one_time: OneTimeChoice | None = None
    ai_sources: list[AiSource] = Field(default_factory=list)
    ai_rules: str = ''
    ai_max_cost_usd: float = 0.5
    five_sim_key: str = Field(default='', repr=False)
    # None is on where no site notices it: in an abs that hides the vault.
    has_passkeys: bool | None = None
    takes_saved_passwords: bool = True
    webhook_url: str = Field(default='', repr=False)
    agent_folders: list[str] = Field(default_factory=list)
    agents_open_network: bool = False


class Proxy(NamedTuple):
    """
    Upstream proxy parsed from a string.
    """
    scheme: str
    host: str
    port: int
    username: str | None = None
    password: str | None = None
    last_port: int | None = None
    # 'vless://uuid@203.0.113.7:443?security=tls', a server behind a tunnel, see tunnel.py.
    link: str | None = None

    @property
    def has_auth(self) -> bool:
        """
        Check if the proxy needs a login.
        """
        return bool(self.username)

    @property
    def ports(self) -> range:
        """
        Return the ports of the proxy, one without a range.
        """
        return range(self.port, (self.last_port or self.port) + 1)

    @property
    def server(self) -> str:
        """
        Return the address without credentials: socks5://1.2.3.4:1080, http://1.2.3.4:10000-10099.
        """
        host: str = f'[{self.host}]' if ':' in self.host else self.host
        port_text: str = str(self.port)
        if self.last_port:
            port_text = f'{self.port}-{self.last_port}'

        return f'{self.scheme}://{host}:{port_text}'

    @property
    def url(self) -> str:
        """
        Return the address with quoted credentials.
        """
        if self.link:
            return self.link

        if not self.has_auth:
            return self.server

        username: str = quote(self.username, safe='')
        password: str = quote(self.password or '', safe='')

        return self.server.replace('://', f'://{username}:{password}@', 1)

    @property
    def masked(self) -> str:
        """
        Return the address with the password hidden.
        """
        if self.link:
            return self.server.replace('://', '://***@', 1)

        if not self.has_auth:
            return self.server

        return self.server.replace('://', f'://{self.username}:***@', 1)

    def take_port(self, port: int) -> 'Proxy':
        """
        Return the proxy on one port of its range.
        """
        return self._replace(port=port, last_port=None)


class ServerLink(NamedTuple):
    """
    Link of a server, one text for all its spellings, with its name and what the tunnel needs of it.
    """
    proxy: Proxy
    label: str
    options: dict[str, JsonValue]


class SubscriptionChange(NamedTuple):
    """
    Saved proxies that a new load of a subscription has changed.
    """
    added_ids: list[str]
    changed_ids: list[str]
    removed_count: int
    left_ids: list[str]
    skipped_count: int = 0


class SchemeProbe(NamedTuple):
    """
    First bytes of the other scheme for a proxy that failed, and what its answer to them means.
    """
    failures: frozenset[ExitFailure]
    greeting: bytes
    answer_start: bytes
    reason: str


class CookieFormat(StrEnum):
    """
    Format of a file with cookies.
    """
    JSON = 'json'
    PLAYWRIGHT = 'playwright'
    NETSCAPE = 'netscape'


class RawCookie(NamedTuple):
    """
    Fields of a cookie as a file has them, before any check.
    """
    item: int
    name: JsonValue
    value: JsonValue
    domain: JsonValue
    path: JsonValue
    date: JsonValue
    is_http_only: bool
    is_secure: bool
    same_site: JsonValue
    is_host_only: bool | None = None
    partition: JsonValue = None
    has_cross_site_ancestor: bool | None = None


class SiteCookie(NamedTuple):
    """
    Cookie that a browser keeps, its text has no value.
    """
    name: str
    value: str
    domain: str
    path: str = '/'
    expires: float = -1.0
    is_http_only: bool = False
    is_secure: bool = False
    same_site: str | None = None
    partition_site: str | None = None
    has_cross_site_ancestor: bool = False

    def __repr__(self) -> str:
        return f'{self.name} of {self.domain}{self.path}'

    @property
    def key(self) -> tuple[str, str, str, str | None, bool]:
        """
        Return the fields that tell two cookies of a browser apart.
        """
        return (
            self.name,
            self.domain,
            self.path,
            self.partition_site,
            self.has_cross_site_ancestor,
        )

    @property
    def host(self) -> str:
        """
        Return the domain without its dot: '.shop.example' -> 'shop.example'.
        """
        return self.domain.removeprefix('.')

    @property
    def mark(self) -> tuple[str, str, str, bool]:
        """
        Return the fields that a browser keeps as a file has them.
        """
        # Chrome turns the path '/a b' into '/a%20b', the domain '.co.uk' into 'co.uk' and the
        # partition 'https://www.shop.example' into 'https://shop.example'.
        return self.name, self.value, self.host, bool(self.partition_site)


class StateCookie(BaseModel):
    """
    Cookie as storage_state() of Playwright returns it and add_cookies() takes it.
    """
    model_config = ConfigDict(populate_by_name=True)

    name: str = Field(examples=['sid'])
    value: str = Field(examples=['Zm9vYmFy'])
    domain: str = Field(
        description='The subdomains get a cookie with a leading dot too.',
        examples=['shop.example'],
    )
    path: str = Field(examples=['/'])
    expires: float = Field(
        description='Unix time in seconds, -1 for a cookie that lives until the browser closes.',
        examples=[1800532535],
    )
    http_only: bool = Field(alias='httpOnly')
    secure: bool
    same_site: str | None = Field(
        default=None,
        alias='sameSite',
        description='Strict, Lax or None. Missing when the site did not set it.',
        examples=['Lax'],
    )
    partition_key: str | None = Field(
        default=None,
        alias='partitionKey',
        description='Site that a partitioned cookie works inside of.',
        examples=['https://shop.example'],
    )
    has_cross_site_ancestor: bool | None = Field(
        default=None,
        alias='_crHasCrossSiteAncestor',
        description='Whether a frame of another site set a partitioned cookie.',
    )


class StorageState(BaseModel):
    """
    Cookies of a profile, a script can give them to storage_state of Playwright.
    """
    cookies: list[StateCookie]
    origins: list[JsonValue] = Field(
        default=[],
        description='Always empty: the app does not read localStorage.',
    )
    bound_sites: list[str] = Field(
        default=[],
        description=(
            'Sites that tie the login to this profile: it stops working in another browser within '
            'minutes.'
        ),
        examples=[['bank.example']],
    )
    unreadable_count: int = Field(
        default=0,
        description=(
            'Cookies of the whole profile that its browser cannot read: another computer or a '
            'newer browser saved them.'
        ),
    )


class SkippedCookie(BaseModel):
    """
    Given cookie that is not in the profile.
    """
    item: int = Field(
        description='Number of the cookie in the list or of its line in the text, from 1.',
        examples=[3],
    )
    name: str = Field(examples=['sid'])
    domain: str = Field(examples=['shop.example'])
    reason: str = Field(
        description='Why the browser does not keep it, for a person.',
        examples=['it has expired'],
    )


class SavedCookies(BaseModel):
    """
    Result of an import of cookies.
    """
    saved: int = Field(description='How many cookies the browser took.', examples=[41])
    skipped: list[SkippedCookie] = Field(description='Given cookies that it did not take.')


class CookieCount(NamedTuple):
    """
    Number of the cookies of a profile and of the sites that have set them.
    """
    cookies: int
    sites: int


class ParsedCookies(NamedTuple):
    """
    Cookies of a file, the ones that no browser takes apart from the others.
    """
    cookie_format: CookieFormat
    cookies: list[SiteCookie]
    skipped: list[SkippedCookie]
    item_by_key: dict[tuple, int]
    storage_count: int = 0


class TableLine(NamedTuple):
    """
    Cells of a profile in a table, a column without a title has one by what its cells have.
    """
    line: int
    text_by_title: dict[str, str]
    has_titles: bool = True
    warnings: tuple[str, ...] = ()


class PackedAccount(NamedTuple):
    """
    Login and proxy of a line with several values in one cell.
    """
    name: str
    proxy: str
    has_rest: bool


class ListedProfile(NamedTuple):
    """
    Profile of a table or of another program that can be added, 'warnings' say what it loses.
    """
    line: int
    name: str
    fields: ProfileFields
    proxy: str
    cookies: ParsedCookies | None
    warnings: list[str]
    moved_from: str = ''
    needs_proxy: bool = False


class ImportFile(NamedTuple):
    """
    File that a person gives to the import of profiles.
    """
    name: str
    content: bytes


class LeftOutProfile(NamedTuple):
    """
    Profile of a table that cannot be added.
    """
    line: int
    name: str
    reason: str
    has_taken_name: bool = False


class ProfileList(NamedTuple):
    """
    Profiles of a table and the columns that profiles have no place for.
    """
    profiles: list[ListedProfile]
    left_out: list[LeftOutProfile]
    unknown_columns: list[str]
    has_lines: bool = True

    @property
    def without_proxy_count(self) -> int:
        """
        Return how many profiles come without a proxy.
        """
        return sum(not listed.proxy for listed in self.profiles)


class AddedProfile(NamedTuple):
    """
    New profile of a table and what it lost.
    """
    line: int
    profile_id: str
    name: str
    warnings: list[str]
    cookie_count: int = 0


class ProfileCookies(NamedTuple):
    """
    Cookies that the browser of a profile returned.
    """
    cookies: list[SiteCookie]
    bound_sites: list[str]
    unreadable_count: int = 0


class SealedFileHead(BaseModel):
    """
    First line of a file under a password, the only one that everybody can read.
    """
    kind: str
    format_number: int
    version: str
    salt: str
    password_mark: str


class ShownIdentity(BaseModel):
    """
    Device that ABS shows sites in a profile on this computer.
    """
    platform: FingerprintPlatform
    keys: dict[str, JsonValue]


class PackedProfile(BaseModel):
    """
    Profile on its way to another computer, its files and extensions follow it in the file.
    """
    profile: Profile
    identity: ShownIdentity | None = None
    proxy: ProxyEntry | None = None
    # Without 'repr=False' logins go into every traceback with the model.
    cookies: list[SiteCookie] = Field(default_factory=list, repr=False)
    preferences: dict[str, JsonValue] = Field(default_factory=dict, repr=False)


class PackedTitle(BaseModel):
    """
    Name and browser of a profile at the start of a file with profiles.
    """
    name: str
    browser: BrowserKind
    browser_version: str = ''


class PackedContents(BaseModel):
    """
    First record of a file with profiles.
    """
    titles: list[PackedTitle]
    # System of the other computer as Python calls it: 'darwin', 'win32', 'linux'.
    system: str = ''
    # Accounts of the page Logins, without 'repr=False' they go into every traceback.
    logins: list[SiteLogin] = Field(default_factory=list, repr=False)
    run_count: int = 0


class PartKind(StrEnum):
    """
    Kind of a record in a file with profiles.
    """
    CONTENTS = 'contents'
    CONFIG = 'config'
    PROFILE = 'profile'
    EXTENSION = 'extension'
    FILE = 'file'
    RUN = 'run'
    RUN_FILE = 'run_file'


class PackedPart(BaseModel):
    """
    Head of a record in a file with profiles, its bytes follow.
    """
    kind: PartKind
    size: int = Field(ge=0)
    name: str = ''


class TransferredProfile(NamedTuple):
    """
    Profile that went into a file or came out of it, with what the person has to know.
    """
    name: str
    notes: list[str]
    profile_id: str = ''
    # Name in the file, empty for one that was free here.
    taken_name: str = ''
    is_from_other_system: bool = False


class SiteVisit(NamedTuple):
    """
    Visit of a page that a browser remembers, `transition` as Chrome writes it.
    """
    url: str
    title: str
    time_us: int
    transition: int


class ParsedVisits(NamedTuple):
    """
    Visits of a history file with the count of those that no browser keeps.
    """
    visits: list[SiteVisit]
    old_count: int = 0
    wrong_count: int = 0


class SavedVisits(BaseModel):
    """
    Result of an import of browsing history.
    """
    saved: int = Field(
        description='How many visits the history of the profile has got.',
        examples=[4120],
    )
    known: int = Field(
        default=0,
        description='Visits that it had already.',
        examples=[0],
    )
    old: int = Field(
        default=0,
        description=(
            'Visits older than 90 days, left out: the browser keeps nothing older.'
        ),
        examples=[958],
    )
    wrong: int = Field(
        default=0,
        description='Entries without a web address or a right time, left out.',
        examples=[3],
    )


class FoundHistory(NamedTuple):
    """
    History file of a browser on this computer.
    """
    browser: str
    person: str
    path: Path


class PastedProxy(NamedTuple):
    """
    Line of a pasted list: a proxy, the link that changes its IP and the name that a server has.
    """
    proxy: Proxy
    rotate_url: str | None = None
    label: str = ''


class StickyLogin(NamedTuple):
    """
    Proxy of a profile with the session id in its login, or with the login as it is saved.
    """
    state: StickyState
    proxy: Proxy | None = None
    session_id: str = ''
    provider: str | None = None
    lifetime_s: int | None = None
    idle_limit_s: int | None = None
    port: int | None = None


class ExitProbe(NamedTuple):
    """
    Exit IPs that several connections at once got in time, with the count of the others.
    """
    ips: frozenset[str]
    missing_count: int


class SessionTrial(NamedTuple):
    """
    Check of a login with a session id, with the fields of the profile that the check changes.
    """
    check: ProxyCheck
    changes: dict[str, object]
    is_refused: bool


# 'virtual' opens a window on an Xvfb screen. Without one Chrome refuses permission prompts at once.
HeadlessMode = bool | Literal['virtual']
# ('ANGLE (Apple, ...)', '14', '16'): graphics card, cores and memory.
DeviceTraits = tuple[str | int | float | None, ...]


class ShownTraits(NamedTuple):
    """
    Signs that tell two profiles of this computer apart on a site, the strongest one first.
    """
    hardware: DeviceTraits
    visitor: DeviceTraits
    look: DeviceTraits


class HeadlessDisplay(NamedTuple):
    """
    Display that a browser without a window shows to pages, in CSS pixels.
    """
    width: int
    height: int
    scale: float
    menu_bar_height: int
    taskbar_height: int


class HostDisplay(NamedTuple):
    """
    Display with the menu bar of this Mac, in points.
    """
    width: int
    height: int
    scale: float
    refresh_rate: int
    is_built_in: bool
    is_wide_gamut: bool


class ClientHints(BaseModel):
    """
    User-Agent and client hints of a browser with a window.
    """
    version: str
    system: str
    user_agent: str
    metadata: dict[str, JsonValue]


class LaunchPlan(NamedTuple):
    """
    Everything resolved for one launch of a profile.
    """
    profile: Profile
    settings: Settings
    user_data_dir: Path
    proxy: Proxy | None
    browser_proxy: str | None
    timezone: str | None
    display_language: str | None
    languages: list[str]
    geolocation: tuple[float, float] | None
    webrtc_ip: str | None
    screen: tuple[int, int] | None
    window: tuple[int, int] | None
    headless: bool
    cdp: bool
    extension_paths: list[str]
    exit_ip: str | None = None
    exit_country: str | None = None
    proxied_udp: bool | None = None
    proxied_quic: bool = False
    real_focus: bool = False
    is_first_start: bool = False
    # abs itself says '159.0.8154.113', without the number of its build.
    abs_build: str | None = None
    headless_display: HeadlessDisplay | None = None
    host_display: HostDisplay | None = None
    client_hints: ClientHints | None = None
    muted: bool = False
    local_proxy: Proxy | None = None
    hides_files: bool = False
    native_downloads: bool = False
    asks_for_files: bool = True

    @property
    def reached_proxy(self) -> Proxy | None:
        """
        Return the proxy that programs of this computer log in to, for a server link the end of its
        tunnel.
        """
        return self.local_proxy or self.proxy


class KeyboardTable(BaseModel):
    """
    Keyboard layout of `keyboard_layouts.json`, one row for each level of its keys.

    A combining mark in a row is a dead key: `dead` has its own sign and the letters of the mark.
    """
    rows: list[str]
    dead: dict[str, str] = {}
    keycodes: dict[str, int] = {}


class KeyStroke(NamedTuple):
    """
    Key of a layout with its modifiers: 'KeyZ', KEY_SHIFT, 'Y' and 89 on a German one.
    """
    code: str
    level: int
    char: str
    keycode: int


@dataclass
class PlannedKey:
    """
    Key of a plan of myuri, a character or a name: 'a', 'é', 'Enter'.
    """
    key: str
    at_ms: float
    hold_ms: float


class ModifierKey(NamedTuple):
    """
    Modifier key as Chrome names it, with the modifiers that only its own events have.
    """
    key: str
    code: str
    keycode: int
    location: int
    down_modifiers: int = 0
    up_modifiers: int = 0


class UpdatePlan(TypedDict):
    """
    What the updater runs after the GUI quits: the update, then the start of the GUI.
    """
    update: list[str]
    start: list[str]
    cwd: str
    log_path: str
    env: dict[str, str]
    program_paths: list[str]


class LaunchOptions(TypedDict, total=False):
    """
    Keyword arguments of launch_persistent_context.
    """
    user_data_dir: str
    headless: bool
    no_viewport: bool
    args: list[str]
    env: dict[str, str]
    ignore_default_args: list[str]
    user_agent: str
    chromium_sandbox: bool
    focus_control: bool
    handle_sigint: bool
    handle_sigterm: bool
    handle_sighup: bool
    color_scheme: str
    reduced_motion: str
    forced_colors: str
    contrast: str
    channel: str
    executable_path: str
    proxy: dict[str, str]
    timezone_id: str
    geolocation: dict[str, float]
