from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import NamedTuple, TypedDict

from antidetect.ai.structures import ValueKind
from antidetect.constants import DEVICE_TABLE
from antidetect.structures import (
    BrowserKind,
    StartPageKind,
    WebRtcPolicy,
)


class ScriptExample(NamedTuple):
    """
    Script of a client in the examples folder.
    """
    language: str
    code: str


class TaskExample(NamedTuple):
    """
    Ready task with the places and the texts of its values.
    """
    title: str
    prompt: str
    kind_by_name: dict[str, ValueKind]
    text_by_name: dict[str, str]
    needs_own_profiles: bool = False


class RunNotice(NamedTuple):
    """
    Message about a run, one with the tag of an earlier message replaces it.
    """
    title: str
    text: str
    tag: str
    run_id: str


class ExitNotice(NamedTuple):
    """
    Words about an exit IP with their tone and the offer of a new IP.
    """
    text: str = ''
    is_warning: bool = False
    has_new_ip: bool = False


@dataclass
class ProfileForm:
    """
    Fields of the profile editor bound to its widgets.
    """
    name: str = ''
    browser: BrowserKind = BrowserKind.CHROME
    proxy_id: str | None = ''
    tags: list[str] = field(default_factory=list)
    notes: str = ''
    start_urls: str = ''
    timezone: str | None = None
    language: str | None = None
    geolocation: bool = True
    webrtc: WebRtcPolicy = WebRtcPolicy.PROXY_ONLY
    sticky_session: bool = False
    replaces_session: bool = False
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
    extension_names: list[str] | None = None
    lean: bool = False
    cdp: bool = False
    problem_by_field: dict[str, str] = field(default_factory=dict)


@dataclass
class ProxyForm:
    """
    Fields of the proxy dialogs bound to their widgets.
    """
    text: str = ''
    label: str = ''
    tags: list[str] = field(default_factory=list)
    rotate_url: str = ''
    sticky_template: str = ''
    check_after_add: bool = True
    name_prefix: str = 'Profile'
    profile_count: float | None = 1
    system: str = ''
    only_free_profiles: bool = True
    profile_tag: str | None = None


@dataclass
class SettingsForm:
    """
    Fields of the Settings page bound to their widgets.
    """
    default_browser: BrowserKind = BrowserKind.ABS
    chrome_path: str = ''
    abs_path: str = ''
    restore_tabs: bool = True
    start_page: StartPageKind = StartPageKind.PROFILE
    start_urls: str = ''
    stops_pages_on_new_ip: bool = False
    check_updates: bool = True


class StartRisk(StrEnum):
    """
    Way of a start in which sites can take a profile for another visitor than before.
    """
    OWN_IP = 'own_ip'
    COUNTRY = 'country'
    NO_WINDOW = 'no_window'
    WINDOW = 'window'


class StartChange(NamedTuple):
    """
    Change that sites would see at a start: now 'PL Warsaw', at the last one 'DE Berlin'.
    """
    risk: StartRisk
    now: str
    before: str


class StartQuestion(NamedTuple):
    """
    Question before profiles start with a risk.
    """
    profile_ids: list[str]
    title: str
    text: str
    on_confirm: Callable[[], object]


class FormValues(NamedTuple):
    """
    Valid fields of a form ready to save and the reasons why the others are not.
    """
    values: dict[str, object]
    problems: dict[str, str]


class ChildCounts(NamedTuple):
    """
    Profiles of a proxy counted by the state of their exits.
    """
    working: int
    failed: int
    same_ip: int
    unchecked: int


class SummaryLine(NamedTuple):
    """
    Line of what sites see: 'Screen', '1920 × 1080'.
    """
    title: str
    value: str
    tone: str = ''


class SummaryNote(NamedTuple):
    """
    Sentence under the lines of what sites see, 'warn' for one that needs an action.
    """
    text: str
    tone: str = 'hint'


class RouteStop(NamedTuple):
    """
    Stop on the way from this computer to a site: 'Sites see', 'Berlin', ['198.51.100.24'].
    """
    title: str
    value: str
    lines: list[str] = []
    tone: str = ''
    country_code: str | None = None


class StartColumn(NamedTuple):
    """
    Column on the page of a profile, the page puts its own value in place of 'timezone'.
    """
    title: str
    value: str
    lines: list[str]


class StartFacts(TypedDict):
    """
    Texts on the page of a profile.
    """
    name: str
    tags: list[str]
    theme: str
    computer_offset_min: int
    route: list[dict[str, object]]
    notes: list[dict[str, str]]
    columns: list[dict[str, object]]


class FingerprintSummary(NamedTuple):
    """
    Device and place of a profile as sites see them.
    """
    lines: list[SummaryLine]
    notes: list[SummaryNote]


class TaskLine(NamedTuple):
    """
    Task in the list with the outcome of its last start and the colour of it.
    """
    task_id: str
    title: str
    text: str
    look: str
    plan_text: str
    is_missed: bool


class NumberRow(NamedTuple):
    """
    Field for a number, unit_s is how much of the saved value one unit has.
    """
    title: str
    field_name: str
    unit_s: float
    least: float
    most: float
    prefix: str
    suffix: str
