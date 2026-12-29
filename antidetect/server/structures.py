from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from time import monotonic

from pydantic import BaseModel, Field

from antidetect.gui.api_structures import RelayOptions
from antidetect.structures import (
    BrowserKind,
    FingerprintPlatform,
    GeoInfo,
    HeadlessMode,
    Profile,
    ProfileFields,
    utc_now,
)


class ServerErrorCode(StrEnum):
    """
    Stable name of an error that only the browser server has.
    """
    TOO_MANY_SESSIONS = 'too_many_sessions'
    SESSION_NOT_FOUND = 'session_not_found'
    SESSION_OPEN = 'session_open'


class SessionOptions(RelayOptions):
    """
    Parameters of a session in its address beside the fields of a profile.
    """
    start: bool = True
    headless: HeadlessMode = True
    stop: bool = True
    profile: str | None = None


class SessionBody(ProfileFields):
    """
    Session that a program asks for, with the fields of its profile.
    """
    profile: str | None = Field(
        default=None,
        description=(
            'Name of a saved profile, made when there is none yet: its cookies and its device stay '
            'for the next session. Null: a browser that leaves nothing behind.'
        ),
        examples=['shop-1'],
    )
    headless: HeadlessMode = Field(
        default=True,
        description=(
            'true: no window. virtual: a window on a screen that nobody sees, on Linux with Xvfb. '
            'false: a window on the screen of the server.'
        ),
    )


@dataclass(slots=True)
class ServerSession:
    """
    Browser of the server with the client that asked for it.
    """
    profile: Profile
    client: str
    is_kept: bool = False
    is_opened: bool = False
    opened_at: datetime = field(default_factory=utc_now)
    started_at: float = field(default_factory=monotonic)
    left_at: float | None = None
    reason: str | None = None


class SessionInfo(BaseModel):
    """
    Open session as the server returns it.
    """
    session_id: str = Field(examples=['3f9a1c2e'])
    cdp_url: str = Field(
        description='Address for connect_over_cdp of Playwright or connect of Puppeteer.',
        examples=['ws://127.0.0.1:9222/cdp/3f9a1c2e'],
    )
    profile: str | None = Field(description='Null: a browser that leaves nothing behind.')
    browser: BrowserKind
    os: FingerprintPlatform = Field(description='System that sites see.')
    proxy: str | None = Field(
        description='Proxy without its password.',
        examples=['socks5://user:***@203.0.113.10:1080'],
    )
    exit: GeoInfo | None = Field(
        description='Location of the exit IP. Null: no proxy, or the browser still starts.',
    )
    client: str = Field(description='IP address that asked for the session.')
    client_count: int = Field(description='Clients that are connected now.')
    opened_at: datetime


class SessionList(BaseModel):
    """
    Open sessions of the server with their limit.
    """
    limit: int
    sessions: list[SessionInfo]


class HealthAnswer(BaseModel):
    """
    State of the server for a health check, readable without the token.
    """
    status: str = Field(examples=['ok'])
    problem: str | None = None
