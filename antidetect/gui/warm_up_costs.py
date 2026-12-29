from datetime import timedelta
from math import ceil

from antidetect.ai.structures import StartPlan
from antidetect.gui.constants import (
    WARM_UP_MB_PER_MINUTE,
    WARM_UP_MB_WITHOUT_VIDEOS,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say
from antidetect.gui.structures import WarmUpForm
from antidetect.warm_up.structures import WarmUpRequest


class WarmUpCosts:
    """
    Traffic and time of warm-ups in a group of profiles, zero while a field of the form is empty.
    """

    def __init__(self, wishes: WarmUpForm | WarmUpRequest, profile_count: int):
        self.wishes: WarmUpForm | WarmUpRequest = wishes
        self.profile_count: int = profile_count

    @property
    def size_mb(self) -> float:
        """
        Return the traffic of one warm-up in each profile.
        """
        mb_per_minute: int = WARM_UP_MB_WITHOUT_VIDEOS
        if self.wishes.videos:
            mb_per_minute = WARM_UP_MB_PER_MINUTE

        return self.profile_count * (self.wishes.minutes or 0) * mb_per_minute

    @property
    def length(self) -> timedelta:
        """
        Return the time until the last of the profiles is done.
        """
        group_count: int = ceil(
            self.profile_count / (self.wishes.parallel or 1),
        )

        return timedelta(minutes=group_count * (self.wishes.minutes or 0))

    def estimate_week_mb(self, plan: StartPlan) -> float:
        """
        Return the traffic of a week by a plan.
        """
        return self.size_mb * len(plan.week_days) * len(plan.clock_times)

    @staticmethod
    def describe_size(size_mb: float) -> str:
        """
        Describe a traffic: '250 MB', '1.2 GB'.
        """
        if size_mb < 1000.0:
            return say('{size} MB', size=f'{size_mb:.0f}')

        return say('{size} GB', size=Formatter.decimal(size_mb / 1000.0))
