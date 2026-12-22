from datetime import datetime
from enum import StrEnum
from typing import NamedTuple

from pydantic import (
    BaseModel,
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
    StoredModel,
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


class TalkKind(StrEnum):
    """
    What a model was asked for.
    """
    VALUES = 'values'
    STEP = 'step'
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
    WAIT = 'wait'
    BACK = 'back'
    TAB = 'tab'
    DIALOG = 'dialog'
    NEW_NUMBER = 'new_number'
    ASK = 'ask'
    DONE = 'done'
    FAIL = 'fail'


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
    values: dict[str, str] = Field(default_factory=dict)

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


class FieldTraits(NamedTuple):
    """
    What a field takes: the type of an <input> and its longest text, -1 for any.
    """
    kind: str
    max_length: int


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
    Source of a value: typed per profile, a line of a list, made by the model or a password.
    """
    kind: ValueKind = ValueKind.OWN
    list_name: str = ''
    # 0 is the whole line, 1 is 'ann@mail.example' of 'ann@mail.example:secret'.
    part: int = 0
    # The last line of a list does not show how many parts the others had.
    line_format: LineFormat = LineFormat(separator='', part_count=1)
    wish: str = ''
    length: int = 12
    max_length: int = 16
    symbols: str = '!#%*-_.'

    @model_validator(mode='before')
    @classmethod
    def _read_old_password(cls, raw_source: JsonValue) -> JsonValue:
        """
        Read the password of 3.1.0: {"length": 14, "has_symbols": false}.
        """
        if 'length' in raw_source and 'max_length' not in raw_source:
            raw_source = raw_source | {'max_length': raw_source['length']}
        if raw_source.get('has_symbols') is False and 'symbols' not in raw_source:
            raw_source = raw_source | {'symbols': ''}

        return raw_source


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


class TalkEntry(BaseModel):
    """
    One question to the model with its answer.
    """
    kind: TalkKind
    question: str
    answer: str
    cost_usd: float | None = None
    created_at: datetime = Field(default_factory=utc_now)


class VerdictAnswer(BaseModel):
    """
    Answer of the model that checks a run: {"verdict": "success", "reason": "..."}.
    """
    verdict: Verdict
    reason: str = ''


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
    One line of a run, a step has its outcome.
    """
    kind: EntryKind
    text: str
    outcome: str = ''
    # Buttons under a question.
    answers: tuple[str, ...] = ()
    seen: str = ''
    is_recalled: bool = False
    picture: str | None = None
    created_at: datetime = Field(default_factory=utc_now)


class AiRun(StoredModel):
    """
    One go of a task in a profile.
    """
    run_id: str = Field(default_factory=generate_short_id)
    task_id: str
    profile_id: str
    profile_name: str
    batch_id: str = ''
    # The person can change the task while its browser is open.
    is_headless: bool = False
    after_run: AfterRun = AfterRun.KEEP_UNSUCCESSFUL
    source_id: str = ''
    source_name: str = ''
    model: str
    status: RunStatus = RunStatus.WAITING
    verdict: Verdict | None = None
    verdict_reason: str = ''
    is_verdict_by_person: bool = False
    text_by_name: dict[str, str] = Field(default_factory=dict)
    # Passwords that the app has made, '{pw}' too.
    secret_names: list[str] = Field(default_factory=list)
    line_by_list: dict[str, str] = Field(default_factory=dict)
    exit_ip: str = ''
    exit_place: str = ''
    browser: str = ''
    hosts: list[str] = Field(default_factory=list)
    numbers: list[RentedNumber] = Field(default_factory=list)
    entries: list[RunEntry] = Field(default_factory=list)
    result_by_name: dict[str, str] = Field(default_factory=dict)
    turn_count: int = 0
    recalled_count: int = 0
    cost_usd: float = 0.0
    duration_s: float = 0.0
    created_at: datetime = Field(default_factory=utc_now)

    @property
    def has_steps(self) -> bool:
        """
        Check if the run has done something in the browser.
        """
        return any(entry.kind is EntryKind.STEP for entry in self.entries)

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


class TaskPath(StoredModel):
    """
    Way of the last good run of a task, the values are only hashes.
    """
    run_id: str = ''
    prompt: str = ''
    hash_by_name: dict[str, str] = Field(default_factory=dict)
    turns: list[PathTurn] = Field(default_factory=list)


class AiTask(StoredModel):
    """
    Request of a person with the notes that its runs have left.
    """
    task_id: str = Field(default_factory=generate_short_id)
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
    notes: str = ''
    path: TaskPath = Field(default_factory=TaskPath)
    # Sites that may get the passwords and cards of the task besides those in its text.
    trusted_hosts: list[str] = Field(default_factory=list)
    number: NumberChoice = Field(default_factory=NumberChoice)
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
    def run_count(self) -> int:
        """
        Return how many runs a start makes.
        """
        return self.new_profiles.count if self.uses_new_profiles else len(self.profile_ids)

    @property
    def typed_ids(self) -> list[str]:
        """
        Return the profiles that values are typed for, new ones share one set.
        """
        return [NEW_PROFILE_ID] if self.uses_new_profiles else self.profile_ids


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
