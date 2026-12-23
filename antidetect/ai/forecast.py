from statistics import mean

from antidetect.ai.constants import ACTIVE_STATUSES
from antidetect.ai.structures import AiRun


class RunForecast:
    """
    Price and time of the runs that are still to come, by those that have ended.
    """

    def __init__(self, runs: list[AiRun]):
        self.ended_runs: list[AiRun] = [
            run
            for run in runs
            if run.status not in ACTIVE_STATUSES and run.duration_s
        ]

    @property
    def is_known(self) -> bool:
        """
        Check if a run has ended after some work.
        """
        return bool(self.ended_runs)

    def calculate_cost(self, count: int) -> float:
        """
        Calculate the price of more runs in dollars.
        """
        return mean(run.cost_usd for run in self.ended_runs) * count

    def calculate_time(self, count: int, parallel: int) -> float:
        """
        Calculate how many seconds more runs take, a few of them at once.
        """
        mean_s: float = mean(run.duration_s for run in self.ended_runs)

        return mean_s * max(count / parallel, 1.0)
