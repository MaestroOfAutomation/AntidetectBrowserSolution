from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum
from typing import NamedTuple, TypedDict

from patchright.async_api import Page
from pydantic import BaseModel, Field

from antidetect.ai.pause_book import SourcePause
from antidetect.ai.structures import AiRun, AiTask, MovedKind, ValueKind
from antidetect.constants import DEVICE_TABLE
from antidetect.launcher import BrowserSession
from antidetect.structures import (
    BrowserKind,
    Extension,
    ExtensionRecord,
    GeoInfo,
    GuiTheme,
    LaunchPlan,
    StartPageKind,
    StickyStatus,
    WebRtcPolicy,
)


class AppWindowPlace(NamedTuple):
    """
    Size and place of the app window in points from the top left corner of the main screen.
    """
    width: int
    height: int
    x: int
    y: int
    is_maximized: bool = False


class ScreenArea(NamedTuple):
    """
    Part of a screen that a window can take.
    """
    x: int
    y: int
    width: int
    height: int

    def measure_overlap(self, place: AppWindowPlace) -> int:
        """
        Return how many square points of a window lie in the area.
        """
        left: int = max(self.x, place.x)
        right: int = min(self.x + self.width, place.x + place.width)
        top: int = max(self.y, place.y)
        bottom: int = min(self.y + self.height, place.y + place.height)

        return max(right - left, 0) * max(bottom - top, 0)

    def fit(self, place: AppWindowPlace) -> AppWindowPlace:
        """
        Return the nearest place where the whole window lies in the area.
        """
        width: int = min(place.width, self.width)
        height: int = min(place.height, self.height)

        return place._replace(
            width=width,
            height=height,
            x=min(max(place.x, self.x), self.x + self.width - width),
            y=min(max(place.y, self.y), self.y + self.height - height),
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


class TaskActions(NamedTuple):
    """
    Actions of the header over the runs of a task.
    """
    go_back: Callable[[], object]
    show_last: Callable[[], object]
    stop_all: Callable[[], object]
    start_all: Callable[[], object]
    start_trial: Callable[[], object]
    start_waiting: Callable[[], object]
    try_again: Callable[[list[AiRun]], object]
    try_unclear: Callable[[], object]
    edit: Callable[[], object]
    show_starts: Callable[[], object]
    show_results: Callable[[], object]
    export: Callable[[], object]
    share: Callable[[], object]
    show_script: Callable[[], object]
    delete_runs: Callable[[], object]
    delete_task: Callable[[], object]


class FormActions(NamedTuple):
    """
    Actions of the header over the fields of a task.
    """
    go_back: Callable[[], object]
    show_notes: Callable[[], object]
    share: Callable[[], object]
    show_script: Callable[[], object]
    open_import: Callable[[], object]
    delete_task: Callable[[], object]


class StartRow(NamedTuple):
    """
    Profile of the next start with what it gets: 'Shop DE 1', 'Round steel watch'.
    """
    name: str
    color: str
    text: str


class FailureGroup(NamedTuple):
    """
    Failed runs of a start with one reason.
    """
    text: str
    runs: list[AiRun]
    is_proxy_failure: bool = False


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


class ShelfEntry(NamedTuple):
    """
    Known extension of the Chrome Web Store, its icon says what it is for.
    """
    extension_id: str
    title: str
    text: str
    icon: str


class ExtensionRow(NamedTuple):
    """
    Extension on its page with what the app keeps about it.
    """
    extension: Extension
    record: ExtensionRecord
    place_text: str
    user_names: tuple[str, ...]
    waiting_names: tuple[str, ...]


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
    color: str | None = None
    start_urls: str = ''
    timezone: str | None = None
    language: str | None = None
    geolocation: bool = True
    webrtc: WebRtcPolicy = WebRtcPolicy.PROXY_ONLY
    allows_own_ip: bool = False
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
    extensions_left_out: list[str] | None = None
    lean: bool = False
    cdp: bool = False
    problem_by_field: dict[str, str] = field(default_factory=dict)


@dataclass
class SeveralProfilesForm:
    """
    Fields of the dialog that makes many profiles, nobody has typed 'offered_name' and its number.
    """
    name: str = 'Profile'
    offered_name: str = 'Profile'
    profile_count: float | None = 5
    offered_count: float | None = 5
    has_proxies: bool = False
    proxy_text: str = ''
    is_shared: bool | None = None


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
    never_own_ip: bool = False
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


class BrowserRepairKind(StrEnum):
    """
    What a person can do in place of a start in an older browser.
    """
    SWITCH = 'switch'
    DOWNLOAD = 'download'
    UPDATE_ABS = 'update_abs'
    GET_CHROME = 'get_chrome'


class BrowserRepair(NamedTuple):
    """
    Browser that opens the data of a profile without a loss.
    """
    kind: BrowserRepairKind
    browser: BrowserKind
    major_version: int


class StartChange(NamedTuple):
    """
    Change that sites would see at a start: now 'PL Warsaw', at the last one 'DE Berlin'.
    """
    risk: StartRisk
    now: str
    before: str
    repair: BrowserRepair | None = None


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
    risky_title: str = ''
    on_risk: Callable[[], object] | None = None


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
    language: str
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


class PlannedLaunch(NamedTuple):
    """
    Launch plan of a profile with its exit, without a place the profile stays closed.
    """
    plan: LaunchPlan
    geo: GeoInfo | None
    has_place: bool


class ProfileCard(NamedTuple):
    """
    Card of a profile, the value in large letters and lines under it: 'Berlin, DE', '203.0.113.7'.
    """
    value: str
    lines: list[SummaryNote]
    tone: str = ''
    # 'en-GB', the browser of the person knows its name in their language.
    language: str = ''


class SettingText(NamedTuple):
    """
    Words of a closed row of settings: 'shop.example, mail.example', '3 logins'.
    """
    text: str
    note: str = ''
    tone: str = ''


class ProfileEvent(NamedTuple):
    """
    Line of what happened in a profile, a run of the AI opens from it.
    """
    at: datetime
    text: str
    tone: str = ''
    run_id: str = ''


class ScheduleLine(NamedTuple):
    """
    Planned warm-up in the list of all, with the traffic of a week.
    """
    schedule_id: str
    profile_ids: list[str]
    names: str
    times_text: str
    next_text: str
    week_mb: float
    is_on: bool


class SilentPage(NamedTuple):
    """
    Page of a running profile that did not answer when its picture was due.
    """
    started_at: datetime
    asked_at: float


class LivePicture(NamedTuple):
    """
    Picture of the page that a running profile shows.
    """
    started_at: datetime
    taken_at: float
    full: bytes
    small: bytes


class ScreenSize(StrEnum):
    """
    Size of the live screen of a page in the window.
    """
    SMALL = 'small'
    FULL = 'full'


class ScreenMode(StrEnum):
    """
    State of the live screen of a page by the one who works there.
    """
    LIVE = 'live'
    TAKING = 'taking'
    DRIVEN = 'driven'
    FINISHING = 'finishing'
    HELD = 'held'
    STEP = 'step'
    ENDED = 'ended'


class ScreenTab(NamedTuple):
    """
    Tab over the live screen, the one of a screenshot has no page.
    """
    title: str
    is_shown: bool
    page: Page | None


class ShownStep(NamedTuple):
    """
    Screenshot of a step in place of the live page.
    """
    number: int
    picture_url: str
    address: str
    time_text: str


class Worker(NamedTuple):
    """
    Who works in a running profile in place of the person, 'text' says what it does now.
    """
    icon: str
    text: str
    needs_person: bool = False


class Command(NamedTuple):
    """
    Line of the palette, 'words' are found too. 'copied_path' or the 2FA code of 'code_login_id'
    goes to the clipboard. 'ask' works in place of 'run' until the query has the whole 'name', a
    note only says why nothing fits.
    """
    key: str
    title: str
    icon: str
    words: str
    run: Callable[[], object] | None = None
    ask: Callable[[], object] | None = None
    name: str = ''
    is_note: bool = False
    copied_text: str = ''
    copied_note: str = ''
    hint: str = ''
    color: str = ''
    bonus: float = 0.0
    copied_path: str = ''
    code_login_id: str = ''


class SideMenu(NamedTuple):
    """
    Actions of the left side of the window for the palette, a server has no 'quit_app'.
    """
    open_help: Callable[[], None]
    show_news: Callable[[], None]
    show_report: Callable[[], object]
    show_setting: Callable[[str], None]
    show_agents: Callable[[], object]
    choose_theme: Callable[[GuiTheme], None]
    quit_app: Callable[[], None] | None


class FirstWay(NamedTuple):
    """
    Another way to begin on the page without profiles.
    """
    title: str
    text: str
    icon: str
    open_way: Callable[[], None] | None


class MovedPart(NamedTuple):
    """
    Part of a computer in the window of the move, with its size and hints.
    """
    kind: MovedKind
    words: str
    hints: list[str]


class WindowLayout(StrEnum):
    """
    Order of the windows on the screen.
    """
    GRID = 'grid'
    ROW = 'row'


class WindowPlace(NamedTuple):
    """
    Rectangle on the screen in points.
    """
    left: int
    top: int
    width: int
    height: int


class OpenWindow(NamedTuple):
    """
    Window of a running profile that can move.
    """
    session: BrowserSession
    window_id: int
    size: tuple[int, int]
    screen: WindowPlace


class Deletion(NamedTuple):
    """
    Id that a deleted profile has in the trash, or the reason why it stays.
    """
    trash_id: str = ''
    refusal: str = ''


class Renewal(NamedTuple):
    """
    Exit of a profile after a renewal, or the reason why it keeps the old one.
    """
    status: StickyStatus | None = None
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


class TableLook(BaseModel):
    """
    Columns of a table as a person has set them.
    """
    widths: dict[str, int] = Field(default_factory=dict)
    space: int = 0
    overflow: int = 0
    is_shown_by_column: dict[str, bool] = Field(default_factory=dict)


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


class Amount(NamedTuple):
    """
    Number of a short text with its unit: '1 104 €' -> 1104.0, '€'.
    """
    number: float
    unit: str


class RunActions(NamedTuple):
    """
    Work that the page of a run leaves to the page with the tasks.
    """
    go_back: Callable[[], object]
    open_run: Callable[[str], object]
    try_again: Callable[[AiRun], object]
    start_again: Callable[[], object]
    start_waiting: Callable[[], object]
    open_rows: Callable[[list[AiRun]], object]
    edit_task: Callable[[], object]
    share: Callable[[], object]
    show_script: Callable[[], object]
    delete_run: Callable[[], object]
    delete_task: Callable[[], object]
