from enum import StrEnum
from typing import Annotated

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from antidetect.structures import generate_short_id, utc_now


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


class WarmUpPlan(BaseModel):
    """
    Wishes of a person for a warm-up, everything that is empty comes from the profile itself.
    """
    model_config = ConfigDict(extra='forbid')

    minutes: Annotated[int, Field(ge=1, le=120)] = 10
    videos: bool = True
    searches: list[str] = []
    sites: list[str] = []


class Deed(BaseModel):
    """
    Search, site or video of a warm-up: 'how to cook salmon', 'chefkoch.de', 'How to tie a tie'.
    """
    kind: DeedKind
    text: str
    host: str = ''
    at: AwareDatetime = Field(default_factory=utc_now)


class WarmUpRun(BaseModel):
    """
    Warm-up of one profile.
    """
    run_id: str = Field(default_factory=generate_short_id)
    profile_id: str
    profile_name: str
    plan: WarmUpPlan
    is_headless: bool = False
    status: WarmUpStatus = WarmUpStatus.WAITING
    created_at: AwareDatetime = Field(default_factory=utc_now)
    started_at: AwareDatetime | None = None
    ended_at: AwareDatetime | None = None
    deeds: list[Deed] = []
    reason: str = ''


class Persona(BaseModel):
    """
    Habits of the person of a profile, the same in each of its warm-ups.
    """
    language: str
    country_code: str | None
    searches: list[str]
    videos: list[str]
    sites: list[str]
