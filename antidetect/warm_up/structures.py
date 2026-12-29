from datetime import datetime
from enum import StrEnum
from itertools import groupby
from operator import attrgetter
from typing import Annotated, NamedTuple

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    computed_field,
)

from antidetect.ai.structures import StartPlan
from antidetect.cookie_files import CookieFileParser
from antidetect.network import NetworkCatalog
from antidetect.structures import StoredModel, generate_short_id, utc_now


def parse_site(text: str) -> str:
    """
    Parse the name of a public site: 'https://shop.example/sale' -> 'shop.example'.
    """
    site: str = CookieFileParser().parse_site(text)
    scheme: str = text.strip().lower().rpartition('://')[0]
    # Chrome opens an address, not a site, for '203.0.113.7', '127.1' and '0x7f.1'.
    is_address: bool = site.rpartition('.')[2][:1].isdigit()
    if (
            scheme not in ('', 'http', 'https')
            or is_address
            or NetworkCatalog.is_local_host(site)
    ):
        raise ValueError(f'"{text}" is not a public site. Write one like shop.example.')

    return site


SearchText = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=200),
]
SiteAddress = Annotated[
    str,
    StringConstraints(max_length=200),
    AfterValidator(parse_site),
]


class WarmUpStatus(StrEnum):
    """
    State of a warm-up.
    """
    WAITING = 'waiting'
    WORKING = 'working'
    DONE = 'done'
    STOPPED = 'stopped'
    FAILED = 'failed'


class DeedKind(StrEnum):
    """
    Kind of a deed during a warm-up.
    """
    SEARCH = 'search'
    SITE = 'site'
    VIDEO = 'video'


VERB_BY_DEED: dict[DeedKind, str] = {
    DeedKind.SEARCH: 'Searched',
    DeedKind.SITE: 'Read',
    DeedKind.VIDEO: 'Watched',
}


class WarmUpPlan(BaseModel):
    """
    Wishes of a person for a warm-up, everything that is empty comes from the profile itself.
    """
    model_config = ConfigDict(extra='forbid')

    minutes: int = Field(
        default=10,
        ge=1,
        le=120,
        description=(
            'How long the browser searches, reads and watches. 10 minutes load about 250 MB, '
            '130 MB without videos.'
        ),
    )
    videos: bool = Field(
        default=True,
        description='False: only searches and sites, no YouTube.',
    )
    searches: list[SearchText] = Field(
        default=[],
        max_length=50,
        description=(
            'Your own searches, each takes about a minute. The profile adds them to its own.'
        ),
        examples=[['camping with a dog']],
    )
    sites: list[SiteAddress] = Field(
        default=[],
        max_length=50,
        description=(
            'Your own sites, each takes about a minute. The profile adds them to its own.'
        ),
        examples=[['shop.example']],
    )


class WarmUpRequest(WarmUpPlan):
    """
    Start of a warm-up, a missing field has its default.
    """
    headless: bool = Field(
        default=False,
        description=(
            'True: without a window. Sites can notice that of Google Chrome and Chromium on macOS '
            'and Windows, not of ABS.'
        ),
    )
    parallel: int = Field(
        default=3,
        ge=1,
        le=50,
        description='How many profiles warm up at once, the others wait.',
    )
    allow_new_exit: bool = Field(
        default=False,
        description=(
            'True: go on when the exit is in another country than before, or when the profile has '
            'no proxy any more. False: refuse, no site sees the profile there.'
        ),
    )

    @property
    def plan(self) -> WarmUpPlan:
        """
        Return the wishes without the browser and the queue.
        """
        return WarmUpPlan.model_validate(
            self.model_dump(include=set(WarmUpPlan.model_fields)),
        )


class WarmUpSchedule(StoredModel):
    """
    Days and time when profiles warm up by themselves, with the start that did not happen.
    """
    schedule_id: str = Field(default_factory=generate_short_id)
    profile_ids: list[str]
    plan: StartPlan
    request: WarmUpRequest
    is_on: bool = True
    next_at: AwareDatetime | None = None
    missed_at: AwareDatetime | None = None
    missed_ids: list[str] = Field(default_factory=list)
    problem: str = ''


class DeedCounts(NamedTuple):
    """
    Numbers of the searches, sites and videos of a warm-up.
    """
    searches: int
    sites: int
    videos: int

    def describe(self, cookie_count: int = 0) -> str:
        """
        Describe a warm-up: '4 searches, 1 site, 2 videos, 143 new cookies'.
        """
        titles: list[tuple[int, str, str]] = [
            (self.searches, 'search', 'searches'),
            (self.sites, 'site', 'sites'),
            (self.videos, 'video', 'videos'),
            (cookie_count, 'new cookie', 'new cookies'),
        ]

        return ', '.join(
            f'{count} {title if count == 1 else plural_title}'
            for count, title, plural_title in titles
            if count
        )


class Deed(BaseModel):
    """
    Search, site or video of a warm-up: 'how to cook salmon', 'chefkoch.de', 'How to tie a tie'.
    """
    kind: DeedKind
    text: str = Field(
        description='Words of the search, name of the site or title of the video.',
        examples=['how to cook salmon'],
    )
    host: str = Field(default='', examples=['google.com'])
    at: AwareDatetime = Field(default_factory=utc_now)
    problem: str = Field(
        default='',
        description='Why it did not work out. Empty: the page opened.',
        examples=['', 'asks for a captcha'],
    )

    @staticmethod
    def describe_skipped(deeds: list['Deed']) -> str:
        """
        Describe what one problem has stopped: 'Skipped a.example, b.example: no time left'.
        """
        names: list[str] = [deed.host or deed.text for deed in deeds]
        rest: str = f' and {len(names) - 3} more' if len(names) > 3 else ''

        return f'Skipped {", ".join(names[:3])}{rest}: {deeds[0].problem}'

    def describe(self) -> str:
        """
        Describe a deed: 'Read chefkoch.de', 'Skipped shop.example: asks for a captcha'.
        """
        if self.problem:
            return self.describe_skipped([self])

        return f'{VERB_BY_DEED[self.kind]} {self.text}'


class DeedLine(NamedTuple):
    """
    Line about a deed, or about all that one problem has stopped in a row.
    """
    at: datetime
    text: str
    has_problem: bool


class WarmUpRun(BaseModel):
    """
    Warm-up of one profile.
    """
    run_id: str = Field(default_factory=generate_short_id, examples=['5b0d2c44'])
    profile_id: str = Field(examples=['3f9a1c2e'])
    profile_name: str = Field(examples=['Shop DE'])
    plan: WarmUpPlan
    headless: bool = Field(default=False, description='The browser has no window.')
    status: WarmUpStatus = Field(
        default=WarmUpStatus.WAITING,
        description=(
            'waiting: other warm-ups work, or the browser opens. working: the browser searches, '
            'reads and watches. done, stopped and failed: its browser is closed.'
        ),
    )
    created_at: AwareDatetime = Field(default_factory=utc_now)
    started_at: AwareDatetime | None = Field(
        default=None,
        description='When the browser was open. Null: not yet.',
    )
    ended_at: AwareDatetime | None = None
    deeds: list[Deed] = Field(
        default=[],
        description='What the profile has done, and what did not open.',
    )
    reason: str = Field(
        default='',
        description='Why it has ended before its time.',
        examples=['', 'Its browser was closed'],
    )
    new_cookie_count: int = Field(
        default=0,
        description='How many more cookies the profile has than before.',
    )
    warnings: list[str] = Field(
        default=[],
        description='What sites could notice about the browser.',
    )

    @property
    def counts(self) -> DeedCounts:
        """
        Count the deeds, without the places that did not open.
        """
        kinds: list[DeedKind] = [
            deed.kind
            for deed in self.deeds
            if not deed.problem
        ]

        return DeedCounts(
            searches=kinds.count(DeedKind.SEARCH),
            sites=kinds.count(DeedKind.SITE),
            videos=kinds.count(DeedKind.VIDEO),
        )

    def list_lines(self, start: int = 0) -> list[DeedLine]:
        """
        Describe the deeds from a place on, those with one problem in a row share a line.
        """
        lines: list[DeedLine] = []
        for problem, group in groupby(
            self.deeds[start:],
            key=attrgetter('problem'),
        ):
            deeds: list[Deed] = list(group)
            if problem:
                deed_line: DeedLine = DeedLine(
                    at=deeds[0].at,
                    text=Deed.describe_skipped(deeds),
                    has_problem=True,
                )
                lines.append(deed_line)
                continue

            lines += [
                DeedLine(at=deed.at, text=deed.describe(), has_problem=False)
                for deed in deeds
            ]

        return lines

    @computed_field(description='Searches that have worked out.')
    @property
    def search_count(self) -> int:
        """
        Return the number of the searches.
        """
        return self.counts.searches

    @computed_field(description='Sites that have opened.')
    @property
    def site_count(self) -> int:
        """
        Return the number of the sites.
        """
        return self.counts.sites

    @computed_field(description='Videos that have played.')
    @property
    def video_count(self) -> int:
        """
        Return the number of the videos.
        """
        return self.counts.videos


class Persona(BaseModel):
    """
    Habits of the person of a profile, the same in each of its warm-ups.
    """
    language: str
    country_code: str | None
    searches: list[str]
    videos: list[str]
    sites: list[str]
