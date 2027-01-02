import asyncio
import random
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Literal, NamedTuple, Self

from pydantic import (
    AliasChoices,
    Base64Bytes,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    JsonValue,
    ValidationError,
    ValidatorFunctionWrapHandler,
    field_validator,
    model_validator,
)

from antidetect.constants import NEW_PROFILE_ID
from antidetect.structures import (
    BrowserKind,
    FingerprintPlatform,
    PackedContents,
    ProxyEntry,
    Settings,
    StoredModel,
    TransferredProfile,
    TypedPart,
    generate_short_id,
    utc_now,
)


class RunStatus(StrEnum):
    """
    State of a task in one profile.
    """
    WAITING = 'waiting'
    RUNNING = 'running'
    ASKING = 'asking'
    DONE = 'done'
    FAILED = 'failed'
    STOPPED = 'stopped'


class EntryKind(StrEnum):
    """
    Who wrote a line of a run.
    """
    PERSON = 'person'
    STEP = 'step'
    NOTE = 'note'
    QUESTION = 'question'
    RESULT = 'result'


class Verdict(StrEnum):
    """
    How a run has ended for the person.
    """
    SUCCESS = 'success'
    FAILED = 'failed'
    UNCLEAR = 'unclear'


class ValueKind(StrEnum):
    """
    Where a run takes a value from.
    """
    OWN = 'own'
    LIST = 'list'
    MADE = 'made'
    PASSWORD = 'password'
    NUMBER = 'number'
    CODE = 'code'
    TWO_FACTOR = 'two_factor'
    LOGIN = 'login'
    FOUND = 'found'


class TroubleKind(StrEnum):
    """
    Reason why an AI answers no run now.
    """
    MONEY = 'money'
    KEY = 'key'
    DELETED = 'deleted'
    LIMIT = 'limit'
    NETWORK = 'network'

    @property
    def is_passing(self) -> bool:
        """
        Check if the AI can answer again without the person.
        """
        return self in (TroubleKind.LIMIT, TroubleKind.NETWORK)


class TalkKind(StrEnum):
    """
    What a model was asked for.
    """
    VALUES = 'values'
    NAMES = 'names'
    STEP = 'step'
    PHOTO = 'photo'
    VERDICT = 'verdict'
    NOTES = 'notes'


class ActionKind(StrEnum):
    """
    Word that a model writes into "do".
    """
    OPEN = 'open'
    CLICK = 'click'
    TYPE = 'type'
    SELECT = 'select'
    UPLOAD = 'upload'
    PRESS = 'press'
    SCROLL = 'scroll'
    FIND = 'find'
    LOOK = 'look'
    WAIT = 'wait'
    BACK = 'back'
    TAB = 'tab'
    DIALOG = 'dialog'
    NEW_NUMBER = 'new_number'
    ASK = 'ask'
    DONE = 'done'
    FAIL = 'fail'


def _write_out(raw_value: JsonValue) -> str:
    """
    Return a value of a model in words: true -> 'yes'.
    """
    if raw_value is None:
        return ''

    if isinstance(raw_value, bool):
        return 'yes' if raw_value else 'no'

    if isinstance(raw_value, list):
        return '; '.join(_write_out(raw_part) for raw_part in raw_value)

    if isinstance(raw_value, dict):
        return ', '.join(f'{name}: {_write_out(raw)}' for name, raw in raw_value.items())

    return str(raw_value)


def _parse_found(raw_values: JsonValue) -> dict[str, str]:
    """
    Parse what a model has found, without the empty values: {"price": 9.5, "size": null}.
    """
    if not isinstance(raw_values, dict):
        return {}

    text_by_name: dict[str, str] = {
        name: _write_out(raw_value).strip()
        for name, raw_value in raw_values.items()
    }

    return {
        name: text
        for name, text in text_by_name.items()
        # Models write {"price": "null"} too.
        if text not in ('', 'null')
    }


def _parse_mark(raw_mark: JsonValue) -> bool | None:
    """
    Parse if a thing is right, None for 'unknown' and other words.
    """
    word: str = str(raw_mark).strip().casefold()

    return {'true': True, 'yes': True, 'false': False, 'no': False}.get(word)


def _drop_words(raw_checks: JsonValue) -> list[JsonValue]:
    """
    Return the checks of a list without what is no check: ["all is right"] -> [].
    """
    if not isinstance(raw_checks, list):
        return []

    return [
        raw_check
        for raw_check in raw_checks
        if isinstance(raw_check, dict)
    ]


Words = Annotated[str, BeforeValidator(_write_out)]
FoundValues = Annotated[dict[str, str], BeforeValidator(_parse_found)]


class AgentAction(BaseModel):
    """
    One action of a model: {"do": "type", "on": 7, "text": "Ann Lee"}.
    """
    model_config = ConfigDict(extra='ignore', coerce_numbers_to_str=True)

    do: ActionKind
    on: int | None = None
    x: float | None = None
    y: float | None = None
    text: str = ''
    values: FoundValues = Field(
        default_factory=dict,
        validation_alias=AliasChoices('values', 'found'),
    )

    @field_validator('on', mode='before')
    @classmethod
    def _drop_brackets(cls, raw_number: JsonValue) -> JsonValue:
        """
        Return the number of a line as the page shows it: '[7]' -> '7'.
        """
        return raw_number.strip('[] ') or None if isinstance(raw_number, str) else raw_number

    @field_validator('text', mode='before')
    @classmethod
    def _replace_null(cls, raw_text: JsonValue) -> JsonValue:
        """
        Return an empty text for a null, models write it for fields that they do not need.
        """
        return '' if raw_text is None else raw_text


class AgentTurn(BaseModel):
    """
    Answer of a model: what it sees and the actions for this page.
    """
    model_config = ConfigDict(extra='ignore')

    seen: str = ''
    found: FoundValues = Field(
        default_factory=dict,
        validation_alias=AliasChoices('found', 'values'),
    )
    actions: list[AgentAction] = Field(min_length=1)


Box = tuple[float, float, float, float]


class PageElement(NamedTuple):
    """
    Control or text of a page, a text has no number.
    """
    number: int | None
    ref: str
    role: str
    name: str
    value: str
    nearby: str
    marks: tuple[str, ...]
    options: tuple[str, ...]
    box: Box
    placeholder: str = ''
    is_framed: bool = False
    url: str = ''

    @property
    def title(self) -> str:
        """
        Return a control in words: 'textbox "Date of birth" (DD/MM/YYYY)'.
        """
        title: str = f'{self.role} "{self.name}"' if self.name else self.role

        return f'{title} ({self.placeholder})' if self.placeholder else title

    @property
    def selector(self) -> str:
        """
        Return where a page has the element: 'e12' of its snapshot -> 'aria-ref=e12'.
        """
        return self.ref if '=' in self.ref else f'aria-ref={self.ref}'

    def is_inside(self, box: Box) -> bool:
        """
        Check if the element lies in a place of the page.
        """
        x, y, width, height = self.box
        left, top, box_width, box_height = box

        return (
            left <= x
            and top <= y
            and x + width <= left + box_width
            and y + height <= top + box_height
        )


class Point(NamedTuple):
    """
    Place of the window in CSS pixels.
    """
    x: float
    y: float


class HandStepKind(StrEnum):
    """
    Kind of a step that a person does over the live picture of a page.
    """
    ALIVE = 'alive'
    REST = 'rest'
    DOWN = 'down'
    DRAG = 'drag'
    UP = 'up'
    WHEEL = 'wheel'
    TEXT = 'text'
    KEY = 'key'
    PASTE = 'paste'


class HandStep(BaseModel):
    """
    Step of a person over the live picture, with its place in the points of the page.
    """
    kind: HandStepKind
    x: float = 0.0
    y: float = 0.0
    button: Literal['left', 'middle', 'right'] = 'left'
    count: int = 1
    dx: float = 0.0
    dy: float = 0.0
    # 'Shift', 'Control', 'Alt', 'Meta', as the keyboard of the person names them.
    modifiers: tuple[str, ...] = ()
    is_mac: bool = False
    # A name of KeyboardEvent.key, or the letter of the place of a key: 'Enter', 'a'.
    key: str = ''
    text: str = ''

    @property
    def place(self) -> Point:
        """
        Return the place of the step on the page.
        """
        return Point(self.x, self.y)


@dataclass
class PersonPress:
    """
    Press of a button that the person has begun over the live picture.
    """
    step: HandStep
    started_at: float
    point: Point | None = None
    is_over: bool = False
    has_news: asyncio.Event = field(default_factory=asyncio.Event)


class ListLine(BaseModel):
    """
    Line of a `<select>` of a page.
    """
    text: str
    is_chosen: bool
    is_locked: bool


class CastFrame(NamedTuple):
    """
    Picture of the window of a tab with the size that its page has, in the points of a mouse.
    """
    picture: bytes
    width: float
    height: float


@dataclass
class MouseTrail:
    """
    Way of the mouse over a screenshot, up to the first turn of the wheel.
    """
    points: list[Point] = field(default_factory=list)
    presses: list[Point] = field(default_factory=list)
    is_drawn: bool = False
    is_over: bool = False


class WheelPlace(NamedTuple):
    """
    Place of the window where the wheel moves a box of this height.
    """
    x: float
    y: float
    height: float
    can_move: bool


class ClickPoint(NamedTuple):
    """
    Place of the window where a click reaches a control, on the control itself or on its layer.
    """
    x: float
    y: float
    is_direct: bool


class FieldTraits(NamedTuple):
    """
    Type of an <input> with its longest text, -1 for any, and its autocomplete.
    """
    kind: str
    max_length: int
    purpose: str = ''
    is_locked: bool = False
    is_search: bool = False


class FieldState(NamedTuple):
    """
    What a field holds after typing, 'row_text' with the fields after it.
    """
    text: str
    row_text: str
    has_focus: bool


class PageView(NamedTuple):
    """
    What a model gets of the open page.
    """
    url: str
    text: str
    elements: list[PageElement]

    @property
    def element_by_number(self) -> dict[int, PageElement]:
        """
        Return the elements that an action can name.
        """
        return {
            element.number: element
            for element in self.elements
            if element.number is not None
        }


class AiProvider(NamedTuple):
    """
    Company or program that runs models, with the page where a person makes a key.
    """
    title: str
    url: str
    key_url: str


class ModelInfo(NamedTuple):
    """
    Model of a provider, None where the provider does not say it.
    """
    model_id: str
    name: str
    task_cost_usd: float | None
    can_see: bool | None
    is_private: bool | None


class ModelCheck(NamedTuple):
    """
    How a model did in a small task on a drawn page.
    """
    can_see: bool
    can_act: bool
    latency_s: float
    cost_usd: float | None


class ModelReply(NamedTuple):
    """
    Text of a model and its price, None when the provider does not say it.
    """
    text: str
    cost_usd: float | None


class ProviderFailure(NamedTuple):
    """
    Words of a provider in place of an answer, without a kind when it refuses one question.
    """
    status: int
    reason: str
    kind: TroubleKind | None
    pause_s: float

    @property
    def is_passing(self) -> bool:
        """
        Check if the same question can get an answer a moment later.
        """
        # A model that has said nothing: 200 {"choices": [{"message": {"content": ""}}]}.
        return self.kind.is_passing if self.kind else self.status == 200

    @property
    def is_picture_refused(self) -> bool:
        """
        Check if only this picture is wrong: 'Image dimensions exceed the maximum allowed.'.
        """
        if self.status == 413:
            return True

        return self.status in (400, 415, 422) and 'image' in self.reason.casefold()


class AfterRun(StrEnum):
    """
    What becomes of a browser with a window that a run has started.
    """
    CLOSE = 'close'
    KEEP_UNSUCCESSFUL = 'keep_unsuccessful'
    KEEP = 'keep'


class LineFormat(NamedTuple):
    """
    How the lines of a list are cut: 'ann@mail.example:password' is (':', 2).
    """
    separator: str
    part_count: int


class ValueSource(StoredModel):
    """
    Source of a value, such as a line of a list or an account of the page Logins.
    """
    kind: ValueKind = ValueKind.OWN
    list_name: str = ''
    # 0 is the whole line, 1 is 'ann@mail.example' of 'ann@mail.example:secret'.
    part: int = 0
    # The last line of a list does not show how many parts the others had.
    line_format: LineFormat = LineFormat(separator='', part_count=1)
    wish: str = ''
    login_ids: list[str] = Field(default_factory=list)
    login_part: TypedPart = TypedPart.LOGIN
    length: int = 12
    max_length: int = 16
    symbols: str = '!#%*-_.'

    @property
    def has_list(self) -> bool:
        """
        Check if the value is a part of a line, a 2FA key without a list is in an account.
        """
        return self.kind is ValueKind.LIST or (
            self.kind is ValueKind.TWO_FACTOR
            and bool(self.list_name)
        )

    @property
    def has_logins(self) -> bool:
        """
        Check if the value is a part of an account.
        """
        return self.kind is ValueKind.LOGIN or (
            self.kind is ValueKind.TWO_FACTOR
            and not self.list_name
        )

    @property
    def can_be_typed(self) -> bool:
        """
        Check if a person can type the value in place of its source.
        """
        return self.kind in (
            ValueKind.OWN,
            ValueKind.LIST,
            ValueKind.MADE,
            ValueKind.PASSWORD,
        )

    @property
    def is_hidden(self) -> bool:
        """
        Check if the value is a password or a code, whatever its name says.
        """
        if self.kind is ValueKind.LOGIN:
            return self.login_part is not TypedPart.LOGIN

        return self.kind in (
            ValueKind.PASSWORD,
            ValueKind.CODE,
            ValueKind.TWO_FACTOR,
        )

    @model_validator(mode='before')
    @classmethod
    def _read_old_password(cls, raw_source: JsonValue) -> JsonValue:
        """
        Read the password of 3.1.0: {"length": 14, "has_symbols": false}.
        """
        if not isinstance(raw_source, dict):
            return raw_source

        if 'length' in raw_source and 'max_length' not in raw_source:
            raw_source = raw_source | {'max_length': raw_source['length']}
        if raw_source.get('has_symbols') is False and 'symbols' not in raw_source:
            raw_source = raw_source | {'symbols': ''}

        return raw_source


class TryValue(NamedTuple):
    """
    Value of the next try, one without a text comes from its source again.
    """
    source: ValueSource
    text: str


class NewProfiles(StoredModel):
    """
    Profiles that each start of a task creates, one run in each.
    """
    count: int = 1
    name: str = 'Profile'
    browser: BrowserKind = BrowserKind.CHROME
    platform: FingerprintPlatform | None = None
    proxy: str = ''


class NumberChoice(StoredModel):
    """
    Phone number that a person has chosen at 5sim, with how long a run waits for its messages.
    """
    product: str = ''
    service_title: str = ''
    country: str = ''
    country_title: str = ''
    prefix: str = ''
    operator: str = ''
    max_price: float = 0.0
    resend_s: float = 60.0
    wait_s: float = 180.0
    max_numbers: int = 3

    @property
    def is_complete(self) -> bool:
        """
        Check if a run can rent the number.
        """
        return bool(self.product and self.country and self.operator)

    @property
    def title(self) -> str:
        """
        Return the choice in words: 'OpenAI / ChatGPT, England, operator virtual4'.
        """
        return f'{self.service_title}, {self.country_title}, operator {self.operator}'


class RentedNumber(StoredModel):
    """
    Phone number that a run has rented, one without a message costs nothing.
    """
    order_id: int
    phone: str
    product: str
    country: str
    price: float
    is_open: bool = True
    has_message: bool = False
    # A run of 5.0 has numbers without 'expires'.
    expires: datetime | None = None

    @property
    def is_expired(self) -> bool:
        """
        Check if the time of the number is over or not known.
        """
        return not self.expires or self.expires <= utc_now()


class TalkEntry(BaseModel):
    """
    One question to the model with its answer.
    """
    kind: TalkKind
    question: str
    answer: str
    cost_usd: float | None = None
    created_at: datetime = Field(default_factory=utc_now)


class VerdictCheck(BaseModel):
    """
    Thing of a task with what the run has done: {"wanted": "3 adults", "got": "2"}.
    """
    wanted: Words = ''
    got: Words = ''
    is_right: Annotated[bool | None, BeforeValidator(_parse_mark)] = None


class VerdictAnswer(BaseModel):
    """
    Answer of the model that checks a run: {"checks": [...], "verdict": "success"}.
    """
    checks: Annotated[list[VerdictCheck], BeforeValidator(_drop_words)] = Field(
        default_factory=list,
    )
    found: FoundValues = Field(default_factory=dict)
    verdict: Verdict
    reason: Words = ''

    @property
    def mistakes(self) -> str:
        """
        Return the wrong checks in words: 'no newsletter: not done'.
        """
        return '; '.join(
            f'{check.wanted}: {check.got or "not done"}'
            for check in self.checks
            if check.is_right is False
        )


class PhotoDetail(BaseModel):
    """
    Thing that a photo has to show: {"detail": "round case", "shown": "four corners", "fits": "no"}.
    """
    detail: Words = ''
    shown: Words = ''
    kind: Words = ''
    fits: Annotated[bool | None, BeforeValidator(_parse_mark)] = None

    @property
    def mark(self) -> str:
        """
        Return if a photo shows the detail in one word: 'yes', 'no', 'not seen'.
        """
        if self.fits:
            return 'yes'

        # A part that is nowhere: {"shown": "no levers are visible", "kind": null, "fits": "no"}.
        is_other_kind: bool = self.fits is False and bool(self.kind)

        return 'no' if is_other_kind else 'not seen'


class PhotoAnswer(BaseModel):
    """
    Answer of the model that looks at one photo in full size: {"details": [...]}.
    """
    details: Annotated[list[PhotoDetail], BeforeValidator(_drop_words)] = Field(
        min_length=1,
    )


class LearnedNotes(BaseModel):
    """
    Answer of the model that writes notes: {"task": "...", "sites": {"shop.example": "..."}}.
    """
    task: str
    sites: dict[str, str] = Field(default_factory=dict)


class SiteNotes(StoredModel):
    """
    What all tasks have learned about a site.
    """
    host: str
    text: str
    updated_at: datetime = Field(default_factory=utc_now)


class RunEntry(StoredModel):
    """
    One line of a run, a step has its outcome and a note can have other words for the model.
    """
    kind: EntryKind
    text: str
    outcome: str = ''
    # Buttons under a question.
    answers: tuple[str, ...] = ()
    seen: str = ''
    is_recalled: bool = False
    picture: str | None = None
    # Address of the page on the screenshot, without the secret values.
    page_url: str = ''
    # What a step has looked closer at: '004-closer.jpg'.
    close_up: str | None = None
    # Seconds of the run without its waits, older runs do not have them.
    at_s: float | None = None
    # How long the person has driven the page before it.
    driven_s: float = 0.0
    created_at: datetime = Field(default_factory=utc_now)


class TrashedTask(StoredModel):
    """
    Deleted task with its runs, or deleted runs of a task that stays.
    """
    trash_id: str = Field(default_factory=generate_short_id)
    task_id: str
    name: str
    has_task: bool
    run_count: int
    size_bytes: int
    deleted_at: datetime = Field(default_factory=utc_now)


class TrashedList(StoredModel):
    """
    Deleted list of values.
    """
    trash_id: str = Field(default_factory=generate_short_id)
    name: str
    line_count: int
    size_bytes: int
    deleted_at: datetime = Field(default_factory=utc_now)


class MadeUpValue(StoredModel):
    """
    Text that the AI has typed into a field by itself: 'Flavour', 'Strawberry'.
    """
    field_name: str
    text: str
    host: str = ''
    # 'Blau' on a German site for 'blue' in the task, 2 guests for 'me and my wife'.
    is_maybe_given: bool = False


class AiRun(StoredModel):
    """
    One go of a task in a profile.
    """
    run_id: str = Field(default_factory=generate_short_id)
    task_id: str
    profile_id: str
    profile_name: str
    # 'Shop {email}' of a new profile, a line of a list is known only when the run has its turn.
    name_template: str = ''
    row_id: str = ''
    batch_id: str = ''
    first_run_id: str = ''
    kept_names: list[str] = Field(default_factory=list)
    # Rows of the same start that wait until the person has seen this run: ['new-2', 'new-3'].
    waiting_row_ids: list[str] = Field(default_factory=list)
    is_from_script: bool = False
    is_planned: bool = Field(default=False, exclude=True)
    # The person can change the task while its browser is open.
    is_headless: bool = False
    after_run: AfterRun = AfterRun.KEEP_UNSUCCESSFUL
    source_id: str = ''
    source_name: str = ''
    model: str
    status: RunStatus = RunStatus.WAITING
    is_opening: bool = Field(default=False, exclude=True)
    is_page_taken: bool = Field(default=False, exclude=True)
    is_broken_off: bool = False
    verdict: Verdict | None = None
    verdict_reason: str = ''
    # The window translates the words of the program and leaves those of a model as they are.
    is_reason_by_ai: bool = False
    is_verdict_by_person: bool = False
    source_by_name: dict[str, ValueSource] = Field(default_factory=dict)
    number: NumberChoice = Field(default_factory=NumberChoice)
    text_by_name: dict[str, str] = Field(default_factory=dict)
    # Passwords that the app has made, '{pw}' too.
    secret_names: list[str] = Field(default_factory=list)
    line_by_list: dict[str, str] = Field(default_factory=dict)
    login_id_by_name: dict[str, str] = Field(default_factory=dict)
    exit_ip: str = ''
    exit_place: str = ''
    browser: str = ''
    hosts: list[str] = Field(default_factory=list)
    last_url: str = ''
    numbers: list[RentedNumber] = Field(default_factory=list)
    files: list[str] = Field(default_factory=list)
    entries: list[RunEntry] = Field(default_factory=list)
    result_by_name: dict[str, str] = Field(default_factory=dict)
    made_up_values: list[MadeUpValue] = Field(default_factory=list)
    turn_count: int = 0
    recalled_count: int = 0
    cost_usd: float = 0.0
    start_limit_usd: float | None = None
    duration_s: float = 0.0
    created_at: datetime = Field(default_factory=utc_now)

    @property
    def place_id(self) -> str:
        """
        Return the place of the run in its start, all its tries share it.
        """
        return self.first_run_id or self.run_id

    @property
    def own_answers(self) -> list[MadeUpValue]:
        """
        Return what the AI has surely made up.
        """
        return [
            value
            for value in self.made_up_values
            if not value.is_maybe_given
        ]

    @property
    def needs_person(self) -> bool:
        """
        Check if the run waits for an answer or for its page that the person has taken.
        """
        return self.status is RunStatus.ASKING or self.is_page_taken

    @property
    def is_cut_short(self) -> bool:
        """
        Check if the person or the end of the app has stopped the run before its outcome.
        """
        has_outcome: bool = self.verdict not in (None, Verdict.UNCLEAR)

        return (
            self.status is RunStatus.STOPPED
            and not has_outcome
            and not self.is_verdict_by_person
        )

    @property
    def has_steps(self) -> bool:
        """
        Check if the run has done something in the browser.
        """
        return any(entry.kind is EntryKind.STEP for entry in self.entries)

    @property
    def has_begun(self) -> bool:
        """
        Check if the run has come to a page, a stop in the queue or a dead proxy ends it earlier.
        """
        return (
            self.has_steps
            or bool(self.result_by_name)
            or self.verdict is Verdict.SUCCESS
        )

    @property
    def is_queued(self) -> bool:
        """
        Check if the run waits for its first turn.
        """
        is_waiting: bool = self.status is RunStatus.WAITING

        return is_waiting and not self.is_opening and not self.has_steps

    @property
    def open_order_ids(self) -> list[int]:
        """
        Return the orders of 5sim that nobody has closed.
        """
        return [number.order_id for number in self.numbers if number.is_open]


class PathAction(StoredModel):
    """
    Action of a good run with the words of its element, values are {names}.
    """
    do: ActionKind
    role: str = ''
    name: str = ''
    nearby: str = ''
    text: str = ''


class PathTurn(StoredModel):
    """
    Actions of a good run on one state of a page.
    """
    page_key: str
    actions: list[PathAction]
    # The site showed what the task asks to write down, or a photo decided: only the model can read
    # it again.
    has_found: bool = False


class TaskPath(StoredModel):
    """
    Way of the last good run of a task, the values are only hashes.
    """
    run_id: str = ''
    prompt: str = ''
    rules_hash: str = ''
    hash_by_name: dict[str, str] = Field(default_factory=dict)
    turns: list[PathTurn] = Field(default_factory=list)
    failure_count: int = 0


class ResultNames(StoredModel):
    """
    Names of what the text of a task asks to write down: 'price', 'delivery cost'.
    """
    prompt: str = ''
    names: list[str] = Field(default_factory=list)
    # Marks of the thing to find that only a photo shows: 'round steel case'. None before 5.1.
    looks: list[str] | None = None


class StartPlan(StoredModel):
    """
    Days and times when a task starts by itself, Monday is 0 and no days mean never.
    """
    week_days: list[int] = Field(default_factory=list)
    # [0, 2, 4] of a plan that is off, 6.2 reads only 'week_days' and starts nothing then.
    off_days: list[int] = Field(default_factory=list)
    clock_times: list[time] = Field(default_factory=lambda: [time(hour=9)])
    # 45 is '09:00, 09:45, 10:30' from the first to the last time, 0 is the times above.
    interval_min: int = 0
    first_time: time = time()
    last_time: time = time(hour=23, minute=59)
    max_delay_min: int = 0

    @property
    def is_on(self) -> bool:
        """
        Check if the plan starts its task at all.
        """
        return bool(self.week_days)

    @property
    def is_set(self) -> bool:
        """
        Check if the person has chosen days once, a plan that is off keeps them.
        """
        return bool(self.week_days or self.off_days)

    def switch(self, is_on: bool) -> Self:
        """
        Return the plan turned on or off, its days and times stay for the next time.
        """
        if is_on is self.is_on:
            return self

        if is_on:
            changes: dict[str, object] = {
                'week_days': self.off_days or list(range(7)),
                'off_days': [],
            }
        else:
            changes = {'week_days': [], 'off_days': self.week_days}

        return self.model_copy(update=changes)

    @property
    def is_over_midnight(self) -> bool:
        """
        Check if the hours of the plan end on the next day: '22:00–06:00'.
        """
        return self.first_time > self.last_time

    def is_open(self, moment: datetime) -> bool:
        """
        Check if a moment is on a day and within the hours of the plan.
        """
        local_moment: datetime = moment.astimezone()
        clock_time: time = local_moment.time().replace(second=0, microsecond=0)
        week_day: int = local_moment.weekday()
        is_after_midnight: bool = (
            self.is_over_midnight
            and clock_time <= self.last_time
        )
        # The night '22:00–06:00' of Friday ends on Saturday.
        if is_after_midnight:
            week_day = (week_day - 1) % 7
        if week_day not in self.week_days:
            return False

        if self.is_over_midnight:
            return is_after_midnight or clock_time >= self.first_time

        return self.first_time <= clock_time <= self.last_time

    def _find_clock_time(
        self,
        after: datetime,
        clock_times: list[time],
    ) -> datetime | None:
        """
        Return the first moment with one of the times on a day of the plan.
        """
        first_day: datetime = after.astimezone()
        moments: list[datetime] = []
        for index in range(8):
            day: datetime = first_day + timedelta(days=index)
            if day.weekday() not in self.week_days:
                continue

            # Trap: 24 hours later is another time of the clock on '2027-03-28' in Berlin.
            moments += [
                datetime.combine(day.date(), clock_time).astimezone()
                for clock_time in clock_times
            ]

        return min(
            (moment for moment in moments if moment > after),
            default=None,
        )

    def find_next(self, after: datetime) -> datetime | None:
        """
        Return the first time of the plan after a moment, by the clock of the computer.
        """
        max_delay: timedelta = timedelta(minutes=self.max_delay_min)
        delay_share: float = random.random()
        clock_times: list[time] = self.clock_times
        if self.interval_min:
            clock_times = [self.first_time]
            if self.is_open(after):
                after += timedelta(minutes=self.interval_min)
                delayed_at: datetime = after + max_delay * delay_share
                if self.is_open(delayed_at):
                    return delayed_at

        next_at: datetime | None = self._find_clock_time(
            after=after,
            clock_times=clock_times,
        )
        if not next_at:
            return None

        # Trap: of '09:00, 10:00' and up to 120 minutes later a start at 10:20 skips the second.
        later_at: datetime = self._find_clock_time(
            after=next_at,
            clock_times=clock_times,
        )

        return next_at + min(max_delay, later_at - next_at) * delay_share


class PlannedStart(StoredModel):
    """
    Next start by the plan of a task, with the one that did not happen.
    """
    next_at: datetime | None = None
    missed_at: datetime | None = None
    problem: str = ''


class ResultFormat(StrEnum):
    """
    File that the results of runs go into, by its suffix.
    """
    CSV = 'csv'
    EXCEL = 'xlsx'
    JSON = 'json'
    LINES = 'txt'


class ResultChoice(StoredModel):
    """
    Columns that a person has exported last, in their order in the file.
    """
    columns: list[str] = Field(default_factory=list)
    file_format: ResultFormat = ResultFormat.CSV
    separator: str = ':'


class AiTask(StoredModel):
    """
    Request of a person with the notes that its runs have left.
    """
    task_id: str = Field(default_factory=generate_short_id)
    name: str = ''
    prompt: str = ''
    profile_ids: list[str] = Field(default_factory=list)
    uses_new_profiles: bool = False
    new_profiles: NewProfiles = Field(default_factory=NewProfiles)
    text_by_name_by_profile: dict[str, dict[str, str]] = Field(default_factory=dict)
    source_by_name: dict[str, ValueSource] = Field(default_factory=dict)
    source_id: str = ''
    model: str = ''
    parallel: int = 3
    is_headless: bool = False
    after_run: AfterRun = AfterRun.KEEP_UNSUCCESSFUL
    start_limit_usd: float | None = None
    notes: str = ''
    path: TaskPath = Field(default_factory=TaskPath)
    result_names: ResultNames = Field(default_factory=ResultNames)
    result_choice: ResultChoice = Field(default_factory=ResultChoice)
    # Sites that may get the passwords and cards of the task besides those in its text.
    trusted_hosts: list[str] = Field(default_factory=list)
    number: NumberChoice = Field(default_factory=NumberChoice)
    plan: StartPlan = Field(default_factory=StartPlan)
    planned: PlannedStart = Field(default_factory=PlannedStart)
    created_at: datetime = Field(default_factory=utc_now)
    used_at: datetime = Field(default_factory=utc_now)

    @field_validator('path', mode='wrap')
    @classmethod
    def _forget_other_path(
        cls,
        raw_path: JsonValue | TaskPath,
        validate: ValidatorFunctionWrapHandler,
    ) -> TaskPath:
        """
        Forget a way with an action that this version does not have: 'rent_number' of 3.1.0.
        """
        try:
            return validate(raw_path)

        except ValidationError:
            return TaskPath()

    @property
    def title(self) -> str:
        """
        Return the name of the task, or its text when it has none.
        """
        return self.name or self.prompt

    @property
    def run_prompt(self) -> str:
        """
        Return the text that a model gets: 'Write down {price}' -> 'Write down price'.
        """
        prompt: str = self.prompt
        for name, source in self.source_by_name.items():
            if source.kind is ValueKind.FOUND:
                prompt = prompt.replace(f'{{{name}}}', name)

        return prompt

    @property
    def row_ids(self) -> list[str]:
        """
        Return the rows of the task, a run for each: its profiles, or 'new-1' and 'new-2'.
        """
        if not self.uses_new_profiles:
            return self.profile_ids

        return [f'{NEW_PROFILE_ID}-{index + 1}' for index in range(self.new_profiles.count)]

    @property
    def two_factor_lists(self) -> set[str]:
        """
        Return the lists with 2FA keys in their lines, no file of the app takes them out.
        """
        return {
            source.list_name
            for source in self.source_by_name.values()
            if source.kind is ValueKind.TWO_FACTOR and source.list_name
        }

    def get_typed_text(self, row_id: str, name: str) -> str:
        """
        Return the value that the person has typed for a row, new profiles can share one.
        """
        typed: dict[str, dict[str, str]] = self.text_by_name_by_profile
        text_by_name: dict[str, str] = typed.get(row_id, {})
        if self.uses_new_profiles:
            text_by_name = typed.get(NEW_PROFILE_ID, {}) | text_by_name

        return text_by_name.get(name, '')

    def has_typed_text(self, name: str) -> bool:
        """
        Check if the person has typed a value for a row.
        """
        return any(
            text_by_name.get(name)
            for text_by_name in self.text_by_name_by_profile.values()
        )

    def set_typed_text(self, row_id: str, name: str, text: str):
        """
        Keep the value that the person has typed for a row.
        """
        # 3.1 reads only the values of 'new', which all new profiles share.
        if self.uses_new_profiles and self.new_profiles.count == 1:
            self.text_by_name_by_profile.get(row_id, {}).pop(name, None)
            row_id = NEW_PROFILE_ID
        self.text_by_name_by_profile.setdefault(row_id, {})[name] = text


class ConfigExtension(BaseModel):
    """
    Extension of the app with its files as a .zip.
    """
    title: str
    is_shared: bool
    tags: list[str] = Field(default_factory=list)
    updates_itself: bool = False
    archive: Base64Bytes = Field(repr=False)


class FileHead(BaseModel):
    """
    First fields of an exported file: {"kind": "abs-config", "version": "4.1.0"}.
    """
    kind: str
    version: str


class ConfigFile(FileHead):
    """
    Settings, AIs, proxies, tasks and extensions that go to another computer.
    """
    kind: Literal['abs-config'] = 'abs-config'
    created_at: datetime = Field(default_factory=utc_now)
    settings: Settings
    proxies: list[ProxyEntry]
    tasks: list[AiTask]
    lines_by_list: dict[str, list[str]]
    site_notes: list[SiteNotes]
    extensions: list[ConfigExtension]


class ConfigExport(NamedTuple):
    """
    Text of a file for another computer, with what could not go into it.
    """
    text: str
    problems: list[str]


class MovedKind(StrEnum):
    """
    Part of what goes to another computer.
    """
    PROFILES = 'profiles'
    PROXIES = 'proxies'
    TASKS = 'tasks'
    RESULTS = 'results'
    SETTINGS = 'settings'


@dataclass
class MovedIds:
    """
    Ids that things of another computer have on this one.
    """
    profile_id_by_id: dict[str, str] = field(default_factory=dict)
    login_id_by_id: dict[str, str] = field(default_factory=dict)
    proxy_id_by_id: dict[str, str] = field(default_factory=dict)
    source_id_by_id: dict[str, str] = field(default_factory=dict)
    task_id_by_id: dict[str, str] = field(default_factory=dict)


class OpenedFile(NamedTuple):
    """
    File from another computer whose password fits, with what it has.
    """
    path: Path
    password: str = ''
    contents: PackedContents | None = None
    config: ConfigFile | None = None


class ComputerExported(NamedTuple):
    """
    Profiles that went into a file, with what could not go into it.
    """
    profiles: list[TransferredProfile]
    problems: list[str]


@dataclass
class ComputerImported:
    """
    Report of an import from another computer, with what is new here.
    """
    profiles: list[TransferredProfile] = field(default_factory=list)
    login_count: int = 0
    proxy_count: int = 0
    tasks: list[AiTask] = field(default_factory=list)
    run_count: int = 0
    problems: list[str] = field(default_factory=list)
    backup_path: Path | None = None


class SharedTask(FileHead):
    """
    Task for another person with what the AI has learned in its runs.
    """
    kind: Literal['abs-automation'] = 'abs-automation'
    task: AiTask
    ai_url: str = ''
    rules: str = ''
    site_notes: list[SiteNotes] = Field(default_factory=list)
    lines_by_list: dict[str, list[str]] = Field(default_factory=dict)


class CellReport(NamedTuple):
    """
    Rows that the cells of a spreadsheet have filled, with the cells that had no place.
    """
    row_ids: list[str]
    left_line_count: int
    left_columns: list[str]
    unknown_profiles: list[str]


class OrderStatus(StrEnum):
    """
    State of a rented number in the words of 5sim.
    """
    PENDING = 'PENDING'
    RECEIVED = 'RECEIVED'
    CANCELED = 'CANCELED'
    TIMEOUT = 'TIMEOUT'
    FINISHED = 'FINISHED'
    BANNED = 'BANNED'


class OperatorOffer(NamedTuple):
    """
    Numbers of one operator with the percents of them that have got their message.
    """
    operator: str
    price: float
    count: int
    rate: float | None
    rate_by_period: dict[str, float]


class CountryOffer(NamedTuple):
    """
    Numbers of a country for one service: all of them together and by operator.
    """
    country: str
    title: str
    iso_code: str
    prefix: str
    total: OperatorOffer
    operators: list[OperatorOffer]

    @property
    def rate(self) -> float | None:
        """
        Return the best rate of its operators.
        """
        return max(
            (offer.rate for offer in self.operators if offer.rate is not None),
            default=None,
        )

    def find_offer(self, operator: str) -> OperatorOffer | None:
        """
        Return the numbers of an operator, None when it has no more of them.
        """
        for offer in (self.total, *self.operators):
            if offer.operator == operator:
                return offer

        return None


class ServiceOffer(NamedTuple):
    """
    Site or app that 5sim has numbers for.
    """
    product: str
    title: str
    price: float


class SmsMessage(BaseModel):
    """
    Message to a rented number, 5sim cuts the code out of its text.
    """
    model_config = ConfigDict(extra='ignore')

    sender: str = ''
    text: str = ''
    code: str = ''


class SmsOrder(BaseModel):
    """
    Rented number with the messages that it has got.
    """
    model_config = ConfigDict(extra='ignore', populate_by_name=True)

    order_id: int = Field(alias='id')
    phone: str
    product: str
    country: str
    price: float
    status: OrderStatus
    expires: datetime
    messages: list[SmsMessage] = Field(alias='sms')
    prefix: str = ''

    @field_validator('messages', mode='before')
    @classmethod
    def _replace_null(cls, raw_messages: JsonValue) -> JsonValue:
        """
        Return an empty list for the "sms": null of a new order.
        """
        return raw_messages or []

    @property
    def local_phone(self) -> str:
        """
        Return the number without the code of its country: '+447700900123' -> '7700900123'.
        """
        return self.phone.removeprefix(self.prefix)

    @property
    def is_open(self) -> bool:
        """
        Check if the number can still get a message.
        """
        return self.status in (OrderStatus.PENDING, OrderStatus.RECEIVED)
