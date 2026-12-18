from dataclasses import dataclass, field
from typing import Annotated, NamedTuple

from fastapi import Path
from pydantic import BaseModel, Field

from antidetect.constants import DEVICE_TABLE
from antidetect.structures import BrowserKind, ProfileStatus, WebRtcPolicy

ProfileReference = Annotated[
    str,
    Path(description='Id or name of the profile.', examples=['shop-1']),
]


@dataclass
class ProfileForm:
    """
    Fields of the profile editor bound to its widgets.
    """
    name: str = ''
    browser: BrowserKind = BrowserKind.CHROME
    proxy_id: str = ''
    new_proxy: str = ''
    tags: list[str] = field(default_factory=list)
    notes: str = ''
    start_urls: str = ''
    timezone: str | None = None
    language: str | None = None
    geolocation: bool = True
    webrtc: WebRtcPolicy = WebRtcPolicy.PROXY_ONLY
    seed: int = 1
    device_table: int = DEVICE_TABLE
    fingerprint_platform: str = ''
    device: str = ''
    gpu_renderer: str | None = None
    hardware_concurrency: int | None = None
    device_memory: int | None = None
    screen: str | None = None
    fingerprint_config: str = ''
    custom_window: bool = False
    window_width: int = 1440
    window_height: int = 900
    extensions: bool = True
    lean: bool = False
    cdp: bool = False


@dataclass
class ProxyForm:
    """
    Fields of the proxy dialogs bound to their widgets.
    """
    text: str = ''
    label: str = ''
    tags: list[str] = field(default_factory=list)
    rotate_url: str = ''
    check_after_add: bool = True
    name_prefix: str = 'Profile'
    only_free_profiles: bool = True


class SummaryLine(NamedTuple):
    """
    Line of the card of what sites see: 'CPU', '12 cores', 'real'.
    """
    title: str
    value: str
    source: str = ''
    tone: str = ''


class SummaryNote(NamedTuple):
    """
    Warning or footnote of the card of what sites see.
    """
    text: str
    tone: str = 'info'


class FingerprintSummary(NamedTuple):
    """
    Device and place of a profile as sites see them.
    """
    device_title: str
    system_title: str
    device_lines: list[SummaryLine]
    device_notes: list[SummaryNote]
    location_lines: list[SummaryLine]
    location_notes: list[SummaryNote]
    is_renewable: bool


class CreateProfileRequest(BaseModel):
    """
    Body of POST /api/profiles.
    """
    name: str = Field(description='Unique name of the profile.', examples=['shop-1'])
    proxy: str | None = Field(
        default=None,
        description=(
            'Proxy in one of the forms socks5://user:pass@host:port, http://host:port, '
            'host:port:user:pass, user:pass@host:port, user:pass:host:port. '
            'It is added to the proxy pool.'
        ),
        examples=['socks5://user:pass@203.0.113.10:1080'],
    )
    browser: BrowserKind | None = Field(
        default=None,
        description='Browser of the profile. Empty: the default browser of the settings.',
    )
    tags: list[str] = Field(default_factory=list, examples=[['shop']])


class ProfileSummary(BaseModel):
    """
    Profile with its running state as the API returns it.
    """
    profile_id: str = Field(description='Id of the profile, 8 hex digits.', examples=['3f9a1c2e'])
    name: str = Field(examples=['shop-1'])
    browser: BrowserKind
    tags: list[str] = Field(examples=[['shop']])
    status: ProfileStatus = Field(
        description='failed: the last start failed, the reason is in the GUI log.',
    )
    cdp_url: str | None = Field(
        description=(
            'DevTools address of Chrome on the API host, without a token check. '
            'Clients on other machines use cdp_path.'
        ),
        examples=['ws://127.0.0.1:53110/devtools/browser/6f1d2c3b-0a4e-4b8f-9c2d-1e5a7b9c0d3f'],
    )
    cdp_path: str | None = Field(
        description='Path of the CDP relay on the API port, with the access check of the API.',
        examples=['/cdp/3f9a1c2e'],
    )
    exit_ip: str | None = Field(
        description=(
            'Exit IP of the proxy at start, or its last known IP when the check failed. '
            'Null without a proxy.'
        ),
        examples=['203.0.113.7'],
    )
    timezone: str | None = Field(
        description='IANA timezone of the browser. Null: the timezone of the computer.',
        examples=['Europe/Berlin'],
    )


class DeletedProfile(BaseModel):
    """
    Answer of DELETE /api/profiles/{reference}.
    """
    deleted: str = Field(description='Id of the deleted profile.', examples=['3f9a1c2e'])


class ErrorBody(BaseModel):
    """
    Error answer of the API.
    """
    detail: str = Field(examples=['No profile shop-9'])
