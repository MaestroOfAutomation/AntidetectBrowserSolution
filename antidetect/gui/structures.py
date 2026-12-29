from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from typing import NamedTuple, TypedDict

from pydantic import BaseModel, Field

from antidetect.ai.pause_book import SourcePause
from antidetect.ai.structures import AiRun, AiTask, ValueKind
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


class ChangelogNote(NamedTuple):
    """
    Change of a version, or a line of text between the changes, in Markdown.
    """
    text: str
    is_change: bool


class ChangelogSection(NamedTuple):
    """
    Notes below a title such as 'Added', the ones above the first title have none.
    """
    title: str
    notes: list[ChangelogNote]


class ChangelogRelease(NamedTuple):
    """
    Released version of the app with its changes.
    """
    version: str
    released_on: date | None
    sections: list[ChangelogSection]

    @property
    def change_count(self) -> int:
        """
        Return how many changes a version has.
        """
        return sum(
            note.is_change
            for section in self.sections
            for note in section.notes
        )


class TaskExample(NamedTuple):
    """
    Ready task with the places and the texts of its values.
    """
    title: str
    prompt: str
    kind_by_name: dict[str, ValueKind]
    text_by_name: dict[str, str]
    needs_own_profiles: bool = False


class RunChangeKind(StrEnum):
    """
    Kind of the news about runs, a program at the webhook reads these words.
    """
    ASKING = 'question'
    PAUSED = 'paused'
    MISSED = 'not_started'
    ENDED = 'ended'


class RunChange(NamedTuple):
    """
    News about runs of the AI, a planned start that was missed has a task and no runs.
    """
    kind: RunChangeKind
    runs: list[AiRun]
    pause: SourcePause | None = None
    task: AiTask | None = None


class WebhookProfile(BaseModel):
    """
    Profile of a message to the webhook with the state of its run: 'success', 'asking'.
    """
    name: str
    state: str


class WebhookMessage(BaseModel):
    """
    Message about runs for the webhook of the person.
    """
    event: str
    task: str = ''
    profiles: list[WebhookProfile] = Field(default_factory=list)
    text: str


class RunNotice(NamedTuple):
    """
    Message about a run, one with the tag of an earlier message replaces it.
    """
    title: str
    text: str
    tag: str
    run_id: str
    page: str = 'tasks'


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
class SeveralProfilesForm:
    """
    Fields of the dialog that makes many profiles, 'offered_name' is the one nobody has typed.
    """
    name: str = 'Profile'
    offered_name: str = 'Profile'
    profile_count: float | None = 5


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


@dataclass
class WarmUpForm:
    """
    Fields of the warm-up dialog bound to its widgets.
    """
    minutes: float | None = 10
    videos: bool = True
    shows_browser: bool = False
    parallel: float | None = 3
    searches: str = ''
    sites: str = ''


class StartRisk(StrEnum):
    """
    Way of a start in which sites can take a profile for another visitor than before.
    """
    OWN_IP = 'own_ip'
    COUNTRY = 'country'
    OLDER_BROWSER = 'older_browser'


class StartChange(NamedTuple):
    """
    Change that sites would see at a start: now 'PL Warsaw', at the last one 'DE Berlin'.
    """
    risk: StartRisk
    now: str
    before: str


class StartWish(NamedTuple):
    """
    Button that a person has pressed for profiles, its word and what follows a yes.
    """
    verb: str
    go_on: Callable[..., Awaitable[None]]


class StartQuestion(NamedTuple):
    """
    Question before profiles start with a risk.
    """
    profile_ids: list[str]
    title: str
    text: str
    button_title: str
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
    title: str = ''


class StartLine(TypedDict, total=False):
    """
    Line on the page of a profile: 'IP address', '198.51.100.24'. The page fills a value that
    'read' names: 'timezone'.
    """
    title: str
    value: str
    read: str
    look: str
    mark: str
    hint: str
    state: str
    tone: str


class StartGroup(TypedDict, total=False):
    """
    Place or device that sites see on the page of a profile.
    """
    title: str
    value: str
    city: str | None
    country_code: str
    mark: str
    is_old: bool
    lines: list[StartLine]


class StartFacts(TypedDict):
    """
    What the page of a profile shows.
    """
    name: str
    tags: list[str]
    notes: str
    theme: str
    computer_offset_min: int
    alerts: list[dict[str, str]]
    known_city: str | None
    known_country_code: str | None
    seen_title: str
    groups: list[StartGroup]
    more_lines: list[StartLine]
    own_lines: list[StartLine]
    has_links: bool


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


class Deletion(NamedTuple):
    """
    Id that a deleted profile has in the trash, or the reason why it stays.
    """
    trash_id: str = ''
    refusal: str = ''


class PagePlace(TypedDict, total=False):
    """
    Place that a tab shows, as its address names it: '?page=tasks&tab=results&search=shop'.
    """
    page: str
    search: str
    shown_filter: str
    tags: str
    sort_by: str
    table_page: str
    expanded_ids: str
    profile_id: str
    tab: str
    task_id: str
    batch_id: str
    run_id: str
    view: str
    list_name: str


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
