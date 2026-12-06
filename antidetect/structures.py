import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Literal, NamedTuple, TypedDict
from urllib.parse import quote

from pydantic import BaseModel, Field, JsonValue


class BrowserKind(StrEnum):
    """
    Browser a profile runs in.
    """
    CHROME = 'chrome'
    CHROMIUM = 'chromium'
    ABS = 'abs'


class FingerprintPlatform(StrEnum):
    """
    Operating system that the identity of abs claims.
    """
    WINDOWS = 'windows'
    MACOS = 'macos'
    LINUX = 'linux'


class DevicePreset(NamedTuple):
    """
    Device that the identity of abs claims for an OS other than the one of this computer.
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


def utc_now() -> datetime:
    """
    Return the current time in UTC.
    """
    return datetime.now(UTC)


class GeoInfo(BaseModel):
    """
    Location of an exit IP.
    """
    ip: str
    country_code: str
    timezone: str
    latitude: float | None = None
    longitude: float | None = None
    city: str | None = None
    source: str = ''
    checked_at: datetime = Field(default_factory=utc_now)


class ProxyCheck(BaseModel):
    """
    Result of the last check of a proxy.
    """
    is_ok: bool
    geo: GeoInfo | None = None
    latency_ms: int | None = None
    error: str = ''
    checked_at: datetime = Field(default_factory=utc_now)


class ProxyEntry(BaseModel):
    """
    Saved proxy that profiles use.
    """
    proxy_id: str = Field(default_factory=generate_short_id)
    url: str
    label: str = ''
    tags: list[str] = Field(default_factory=list)
    rotate_url: str | None = None
    check: ProxyCheck | None = None
    created_at: datetime = Field(default_factory=utc_now)


class LegacyInfo(BaseModel):
    """
    Identity a profile had in version 1.x.
    """
    user_agent: str = ''
    platform: str = ''
    screen_width: int | None = None
    screen_height: int | None = None
    converted_at: datetime = Field(default_factory=utc_now)


class LegacyState(BaseModel):
    """
    Names of 1.x profiles converted already.
    """
    profile_id_by_name: dict[str, str] = Field(default_factory=dict)


class Profile(BaseModel):
    """
    Browser identity with its storage, proxy and location.
    """
    profile_id: str = Field(default_factory=generate_short_id)
    name: str
    browser: BrowserKind = BrowserKind.CHROME
    proxy_id: str | None = None
    tags: list[str] = Field(default_factory=list)
    notes: str = ''
    start_urls: list[str] = Field(default_factory=list)
    tabs: list[str] = Field(default_factory=list)
    seed: int = Field(default_factory=generate_seed)
    fingerprint_platform: FingerprintPlatform | None = None
    device: str | None = None
    device_table: int = 2
    fingerprint_config: dict[str, JsonValue] = Field(default_factory=dict)
    window_width: int | None = None
    window_height: int | None = None
    language: str | None = None
    timezone: str | None = None
    geolocation: bool = True
    webrtc: WebRtcPolicy = WebRtcPolicy.PROXY_ONLY
    extensions: bool = True
    cdp: bool = False
    lean: bool = False
    data_dir: str | None = None
    legacy: LegacyInfo | None = None
    created_at: datetime = Field(default_factory=utc_now)
    last_started_at: datetime | None = None


class Settings(BaseModel):
    """
    Settings shared by all profiles.
    """
    default_browser: BrowserKind = BrowserKind.CHROME
    chrome_path: str | None = None
    abs_path: str | None = None
    gui_port: int = 8188
    restore_tabs: bool = True
    check_updates: bool = True
    legacy_converted: int = 0


class Proxy(NamedTuple):
    """
    Upstream proxy parsed from a string.
    """
    scheme: str
    host: str
    port: int
    username: str | None = None
    password: str | None = None

    @property
    def has_auth(self) -> bool:
        """
        Check if the proxy needs a login.
        """
        return bool(self.username)

    @property
    def server(self) -> str:
        """
        Return the address without credentials: socks5://1.2.3.4:1080.
        """
        host: str = f'[{self.host}]' if ':' in self.host else self.host

        return f'{self.scheme}://{host}:{self.port}'

    @property
    def url(self) -> str:
        """
        Return the address with quoted credentials.
        """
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
        if not self.has_auth:
            return self.server

        return self.server.replace('://', f'://{self.username}:***@', 1)


# 'virtual' opens a window on an Xvfb screen: headless Chrome says HeadlessChrome in its User-Agent.
HeadlessMode = bool | Literal['virtual']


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
    languages: list[str]
    geolocation: tuple[float, float] | None
    webrtc_ip: str | None
    screen: tuple[int, int] | None
    window: tuple[int, int] | None
    headless: bool
    cdp: bool
    extension_paths: list[str]
    exit_ip: str | None = None
    proxied_udp: bool = False
    real_focus: bool = False


class UpdatePlan(TypedDict):
    """
    What the updater runs after the GUI quits: the update, then the start of the GUI.
    """
    update: list[str]
    start: list[str]
    cwd: str
    log_path: str
    env: dict[str, str]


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
    chromium_sandbox: bool
    focus_control: bool
    channel: str
    executable_path: str
    proxy: dict[str, str]
    timezone_id: str
    geolocation: dict[str, float]
