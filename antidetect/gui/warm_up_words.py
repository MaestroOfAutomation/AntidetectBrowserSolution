from antidetect.gui.constants import (
    WARM_UP_BLOCKED_TEXT,
    WARM_UP_STARTS_TEXT,
    WARM_UP_WAITS_TEXT,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say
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
            return say('“{title}”', title=deed.text)

        return 'YouTube' if deed.kind is DeedKind.VIDEO else deed.text

    def _describe_wait(self, run: WarmUpRun) -> str:
        """
        Describe why a warm-up does not work yet.
        """
        if run.profile_id in self.state.manager.warm_up_stop_by_id:
            return say(WARM_UP_STARTS_TEXT)

        if self.state.manager.is_open(run.profile_id):
            return say(WARM_UP_BLOCKED_TEXT)

        return say(WARM_UP_WAITS_TEXT)

    @staticmethod
    def generate_progress(run: WarmUpRun) -> str:
        """
        Generate how much of its time a warm-up has had: '4 of 10 min'.
        """
        passed_s: float = (
            (run.ended_at or utc_now()) - run.started_at
        ).total_seconds()
        minutes: int = min(int(passed_s // 60), run.plan.minutes)

        return say(
            '{minutes} of {plan_minutes} min',
            minutes=minutes,
            plan_minutes=run.plan.minutes,
        )

    def _describe_progress(self, run: WarmUpRun) -> str:
        """
        Describe how far a warm-up is and what it does now: '4 of 10 min: chefkoch.de'.
        """
        progress: str = self.generate_progress(run)
        deeds: list[Deed] = [deed for deed in run.deeds if not deed.problem]
        if not deeds:
            return progress

        return say(
            '{title}: {details}',
            title=progress,
            details=self._describe_deed(deeds[-1]),
        )

    def generate_reason(self, run: WarmUpRun) -> str:
        """
        Generate why a warm-up has failed: 'The proxy does not answer (timeout). …'.
        """
        return Formatter.sentence(self.formatter.start_error(run.reason))

    def generate_text(self, run: WarmUpRun) -> str:
        """
        Generate the state of a warm-up: 'Warming up, 4 of 10 min: chefkoch.de'.
        """
        if run.status is WarmUpStatus.WAITING:
            return self._describe_wait(run)

        if run.status is WarmUpStatus.WORKING:
            return say('Warming up, {progress}', progress=self._describe_progress(run))

        if run.status is WarmUpStatus.FAILED:
            reason: str = self.generate_reason(run)
            if any(run.counts):
                return say(
                    'Warm-up ended after {progress}. {reason}',
                    progress=self.generate_progress(run),
                    reason=reason,
                )

            return say('Not warmed up. {reason}', reason=reason)

        day: str = self.formatter.day(run.ended_at)

        return say(
            'Warmed up {day}: {counts}',
            day=Formatter.lower_start(day),
            counts=self.formatter.deeds(run.counts),
        )

    def generate_details(self, run: WarmUpRun) -> str:
        """
        Generate the line under the state of a warm-up: '4 of 10 min: chefkoch.de'.
        """
        if run.status is WarmUpStatus.FAILED:
            return self.generate_reason(run)

        if run.status is not WarmUpStatus.WORKING:
            return self.generate_text(run)

        return self._describe_progress(run)

    @staticmethod
    def describe_queue(runs: list[WarmUpRun]) -> str:
        """
        Describe how the warm-ups of a queue have ended: '38 warmed up, 2 failed, 1 stopped'.
        """
        statuses: list[WarmUpStatus] = [run.status for run in runs]
        done_count: int = statuses.count(WarmUpStatus.DONE)
        if done_count == len(runs):
            return say('{count} profiles warmed up', count=done_count)

        count_by_text: dict[str, int] = {
            '{count} warmed up': done_count,
            'runs|{count} failed': statuses.count(WarmUpStatus.FAILED),
            '{count} stopped': statuses.count(WarmUpStatus.STOPPED),
        }

        return Formatter.join(
            say(text, count=count)
            for text, count in count_by_text.items()
            if count
        )

    def describe_end(self, runs: list[WarmUpRun]) -> tuple[str, str]:
        """
        Describe the end of a queue: ('Shop 1 is warmed up', '4 searches, 6 sites, 2 videos').
        """
        if len(runs) > 1:
            return say('Warm-ups have ended'), self.describe_queue(runs)

        run: WarmUpRun = runs[0]
        counts: str = self.formatter.deeds(run.counts)
        if run.status is WarmUpStatus.DONE:
            return say('{name} is warmed up', name=run.profile_name), counts

        title: str = say('{name} is not warmed up', name=run.profile_name)
        if counts:
            title = say('The warm-up of {name} ended early', name=run.profile_name)

        return title, self.generate_reason(run)
