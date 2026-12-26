from antidetect.gui.constants import (
    WARM_UP_BLOCKED_TEXT,
    WARM_UP_STARTS_TEXT,
    WARM_UP_WAITS_TEXT,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.state import GuiState
from antidetect.structures import utc_now
from antidetect.warm_up.service import WarmUpService
from antidetect.warm_up.structures import (
    Deed,
    DeedKind,
    WarmUpRun,
    WarmUpStatus,
)


class WarmUpWords:
    """
    Texts about warm-ups in the rows, the journal and the messages.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state
        self.service: WarmUpService = state.warm_up
        self.formatter: Formatter = Formatter()

    @staticmethod
    def _describe_deed(deed: Deed) -> str:
        """
        Describe what a profile does now: '“how to cook salmon”', 'chefkoch.de', 'YouTube'.
        """
        if deed.kind is DeedKind.SEARCH:
            return f'“{deed.text}”'

        return 'YouTube' if deed.kind is DeedKind.VIDEO else deed.text

    def _describe_wait(self, run: WarmUpRun) -> str:
        """
        Describe why a warm-up does not work yet.
        """
        if run.profile_id in self.state.manager.warm_up_stop_by_id:
            return WARM_UP_STARTS_TEXT

        if self.state.manager.is_open(run.profile_id):
            return WARM_UP_BLOCKED_TEXT

        return WARM_UP_WAITS_TEXT

    @staticmethod
    def generate_progress(run: WarmUpRun) -> str:
        """
        Generate how much of its time a warm-up has had: '4 of 10 min'.
        """
        passed_s: float = (
            (run.ended_at or utc_now()) - run.started_at
        ).total_seconds()
        minutes: int = min(int(passed_s // 60), run.plan.minutes)

        return f'{minutes} of {run.plan.minutes} min'

    def generate_reason(self, run: WarmUpRun) -> str:
        """
        Generate why a warm-up has failed: 'The proxy does not answer (timeout). …'.
        """
        return f'{self.formatter.start_error(run.reason).rstrip(".")}.'

    def generate_text(self, run: WarmUpRun) -> str:
        """
        Generate the state of a warm-up: 'Warming up, 4 of 10 min: chefkoch.de'.
        """
        if run.status is WarmUpStatus.WAITING:
            return self._describe_wait(run)

        if run.status is WarmUpStatus.WORKING:
            text: str = f'Warming up, {self.generate_progress(run)}'
            deeds: list[Deed] = [deed for deed in run.deeds if not deed.problem]
            return f'{text}: {self._describe_deed(deeds[-1])}' if deeds else text

        if run.status is WarmUpStatus.FAILED:
            reason: str = self.generate_reason(run)
            if any(run.counts):
                return f'Warm-up ended after {self.generate_progress(run)}. {reason}'

            return f'Not warmed up. {reason}'

        day: str = self.formatter.day(run.ended_at)

        return f'Warmed up {day[0].lower()}{day[1:]}: {run.counts.describe()}'

    def generate_cells(self, run: WarmUpRun) -> dict:
        """
        Generate the second line of a row about a warm-up, with the button that shows its journal.
        """
        text: str = self.generate_text(run)
        text_class: str = 'muted'
        if run.status is WarmUpStatus.FAILED:
            text_class = 'warn' if any(run.counts) else 'bad'

        return {
            'reason': text,
            'reason_class': text_class,
            'reason_title': text,
            'has_warm_up': True,
        }

    @staticmethod
    def describe_queue(runs: list[WarmUpRun]) -> str:
        """
        Describe how the warm-ups of a queue have ended: '38 warmed up, 2 failed, 1 stopped'.
        """
        statuses: list[WarmUpStatus] = [run.status for run in runs]
        counts: list[tuple[int, str]] = [
            (statuses.count(WarmUpStatus.DONE), 'warmed up'),
            (statuses.count(WarmUpStatus.FAILED), 'failed'),
            (statuses.count(WarmUpStatus.STOPPED), 'stopped'),
        ]
        if counts[0][0] == len(runs):
            return f'{len(runs)} profiles warmed up'

        return ', '.join(f'{count} {title}' for count, title in counts if count)

    def describe_end(self, runs: list[WarmUpRun]) -> tuple[str, str]:
        """
        Describe the end of a queue: ('Shop 1 is warmed up', '4 searches, 6 sites, 2 videos').
        """
        if len(runs) > 1:
            return 'Warm-ups have ended', self.describe_queue(runs)

        run: WarmUpRun = runs[0]
        counts: str = run.counts.describe()
        if run.status is WarmUpStatus.DONE:
            return f'{run.profile_name} is warmed up', counts

        title: str = f'{run.profile_name} is not warmed up'
        if counts:
            title = f'The warm-up of {run.profile_name} ended early'

        return title, self.generate_reason(run)
