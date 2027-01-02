from collections import Counter
from datetime import datetime, timedelta

from antidetect.ai.constants import (
    ACTIVE_STATUSES,
    DRIVEN_LOG_TEXT,
    SILENT_PROXY_TEXT,
)
from antidetect.ai.pause_book import SourcePause
from antidetect.ai.service import AiService
from antidetect.ai.structures import (
    AiRun,
    AiTask,
    EntryKind,
    RunEntry,
    RunStatus,
    Verdict,
)
from antidetect.gui.ai_settings import ModelField
from antidetect.gui.constants import (
    OPENING_RUN_TITLE,
    RUN_COUNT_TEXT_BY_GROUP,
    RUN_GROUP_BY_STATUS,
    RUN_GROUP_TITLES,
    RUN_LOOK_BY_STATUS,
    RUN_RANK_BY_GROUP,
    RUN_TITLE_BY_STATUS,
    RUN_WORK_TEXT_BY_GROUP,
    VERDICT_LOOK_BY_VALUE,
    VERDICT_TITLES,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.step_words import StepWords


class RunWords:
    """
    Words and colours for the state of a run, the same on every page.
    """

    def __init__(self, service: AiService):
        self.service: AiService = service

    @staticmethod
    def is_working(run: AiRun) -> bool:
        """
        Check if a run has no outcome yet, the check of its result belongs to the work.
        """
        is_in_check: bool = run.status is RunStatus.DONE and not run.verdict

        return run.status in ACTIVE_STATUSES or is_in_check

    def generate_start_text(self, run: AiRun) -> str:
        """
        Generate when a run gets its turn: 'Starts after one of the 3 that work'.
        """
        working_count: int = sum(
            agent.run.status is RunStatus.RUNNING
            for agent in self.service.agent_by_run_id.values()
            if agent.run.task_id == run.task_id
        )
        if not working_count:
            return say('Waits for its turn')

        return say('Starts after one of the {count} that work', count=working_count)

    def generate_limit(self, run: AiRun) -> str:
        """
        Generate why no more runs of a start begin: '$2.01 is spent, as much as you allow.'.
        """
        return say(
            '{cost} is spent, as much as you allow one start.',
            cost=ModelField.format_cost(self.service.calculate_start_cost(run)),
        )

    def is_driven(self, run: AiRun) -> bool:
        """
        Check if a window of the app drives the page of a run now.
        """
        return self.service.drivers.find_driver(run.profile_id) is not None

    def generate_wait(self, run: AiRun) -> str:
        """
        Generate what a run waits for: 'Waits for OpenRouter', empty for one that works.
        """
        if run.verdict:
            return ''

        pause: SourcePause | None = self.service.find_pause(run)
        if pause:
            return say('Waits for {name}', name=pause.source_name)

        if run.status is not RunStatus.WAITING or run.is_opening:
            return ''

        if run.run_id in self.service.agent_by_run_id:
            return say('Waits for its turn')

        if self.service.is_start_stopped(run):
            return say('Waits for your word')

        blocking_run: AiRun | None = self.service.find_blocking_run(run)
        if not blocking_run and self.service.queue.needs_answers():
            return say('Waits until you answer other runs')

        if not blocking_run:
            return self.generate_start_text(run)

        if blocking_run.task_id == run.task_id:
            return say('Waits for an earlier run in the same profile')

        task: AiTask = self.service.task_by_id[blocking_run.task_id]
        title: str = Formatter.cut(text=task.title, limit=50)

        return say('Waits for “{title}” in the same profile', title=title)

    def describe(self, run: AiRun) -> tuple[str, str]:
        """
        Return the outcome of a run, or its state while it works, and the colour of it.
        """
        if run.is_page_taken:
            return say('You drive') if self.is_driven(run) else say('Needs you'), 'warn'

        if run.is_cut_short:
            return say(RUN_TITLE_BY_STATUS[RunStatus.STOPPED]), 'muted'

        if run.verdict:
            return (
                say(VERDICT_TITLES[run.verdict]),
                VERDICT_LOOK_BY_VALUE[run.verdict],
            )

        pause: SourcePause | None = self.service.find_pause(run)
        if pause:
            look: str = 'warn' if pause.needs_person else 'muted'
            return say(RUN_TITLE_BY_STATUS[RunStatus.WAITING]), look

        if self.service.is_start_stopped(run):
            return say(RUN_TITLE_BY_STATUS[RunStatus.WAITING]), 'warn'

        if run.is_opening:
            return say(OPENING_RUN_TITLE), 'muted'

        return say(RUN_TITLE_BY_STATUS[run.status]), RUN_LOOK_BY_STATUS[
            run.status
        ]

    @staticmethod
    def generate_line(entry: RunEntry) -> str:
        """
        Generate the words of a line of a run, those of the program in the language of the window.
        """
        # A question of a model has no answers to press.
        is_own_question: bool = entry.kind is EntryKind.QUESTION and bool(entry.answers)
        if entry.kind is EntryKind.NOTE or is_own_question:
            return say_finished(entry.text)

        return entry.text

    @staticmethod
    def find_proxy_reason(run: AiRun) -> str:
        """
        Find why a proxy has failed: 'Proxy http://… does not work: timeout' -> 'timeout'.
        """
        advice: str = SILENT_PROXY_TEXT.rpartition('{reason}')[2]
        start, mark, reason = run.verdict_reason.partition(' does not work: ')
        if not mark or run.is_reason_by_ai or 'proxy' not in start.casefold():
            return ''

        return reason.removesuffix(advice)

    @classmethod
    def generate_reason(cls, run: AiRun) -> str:
        """
        Generate why a run has its outcome, in the words of the model or in those of the program.
        """
        if run.is_reason_by_ai:
            return run.verdict_reason

        proxy_reason: str = cls.find_proxy_reason(run)
        if proxy_reason:
            return say(
                'The proxy does not work: {reason}',
                reason=Formatter.proxy_error(proxy_reason),
            )

        return say_finished(run.verdict_reason)

    def generate_text(self, run: AiRun) -> str:
        """
        Generate the last words of a run: 'price: 749 €', 'The site has sent a code. What is it?'.
        """
        if run.is_page_taken:
            return say('You took control')

        if run.status is RunStatus.ASKING:
            return self.generate_line(run.entries[-1])

        if run.verdict:
            found: str = ', '.join(f'{name}: {text}' for name, text in run.result_by_name.items())
            return found or self.generate_reason(run)

        wait: str = self.generate_wait(run)
        if wait:
            return wait

        if run.is_opening:
            return say(OPENING_RUN_TITLE)

        if len(run.entries) < 2:
            return ''

        last_entry: RunEntry = run.entries[-1]
        is_by_person: bool = (
            last_entry.kind in (EntryKind.PERSON, EntryKind.QUESTION)
            or last_entry.text == DRIVEN_LOG_TEXT
        )
        if is_by_person:
            return say('Looks at the page')

        if last_entry.seen:
            return last_entry.seen

        line: str = self.generate_line(last_entry)
        if last_entry.kind is EntryKind.STEP:
            return StepWords.describe(line)

        return line

    def determine_group(self, run: AiRun) -> str:
        """
        Return the state of a run among the buttons that pick the shown ones.
        """
        if run.is_page_taken:
            return RUN_GROUP_BY_STATUS[RunStatus.ASKING]

        if run.is_cut_short:
            return RUN_GROUP_BY_STATUS[RunStatus.STOPPED]

        if run.verdict:
            return run.verdict

        if self.service.find_pause(run):
            return 'waiting'

        return 'working' if run.is_opening else RUN_GROUP_BY_STATUS[run.status]

    def count(self, runs: list[AiRun]) -> dict[str, int]:
        """
        Count the runs in each state.
        """
        counts: Counter[str] = Counter(map(self.determine_group, runs))

        return {group: counts[group] for group in RUN_GROUP_TITLES} | {'all': len(runs)}

    def list_retries(self, runs: list[AiRun]) -> list[AiRun]:
        """
        Return the failed and the stopped runs that the main button of an ended start tries again.
        """
        is_working: bool = any(map(self.is_working, runs))
        if not runs or is_working or self.service.list_waiting_rows(runs[0]):
            return []

        return [
            run
            for run in filter(self.service.can_try_again, runs)
            if run.verdict is not Verdict.UNCLEAR or run.is_cut_short
        ]

    def generate_progress(self, runs: list[AiRun]) -> str:
        """
        Generate how many runs of a start have ended: '5 of 12 done'.
        """
        return say(
            '{done_count} of {count} done',
            done_count=sum(not self.is_working(run) for run in runs),
            count=len(runs),
        )

    def generate_work(self, runs: list[AiRun]) -> str:
        """
        Generate what the others do: '3 work, 3 wait'.
        """
        count_by_group: dict[str, int] = self.count(runs)

        return Formatter.join(
            Formatter.glue(say(text, count=count_by_group[group]))
            for group, text in RUN_WORK_TEXT_BY_GROUP.items()
            if count_by_group[group]
        )

    def generate_outcomes(
        self,
        runs: list[AiRun],
        most_count: int | None = None,
    ) -> str:
        """
        Generate how the ended runs went, the failed ones first: '1 failed, 1 unclear, 8 success'.
        """
        count_by_group: dict[str, int] = self.count(runs)
        groups: list[str] = [
            group
            for group in sorted(
                RUN_COUNT_TEXT_BY_GROUP,
                key=RUN_RANK_BY_GROUP.get,
            )
            if count_by_group[group]
        ]

        return Formatter.join(
            Formatter.glue(say(
                RUN_COUNT_TEXT_BY_GROUP[group],
                count=count_by_group[group],
            ))
            for group in groups[:most_count]
        )

    def determine_look(self, runs: list[AiRun]) -> str:
        """
        Return the colour of an ended start, a failure shows before anything else.
        """
        looks: set[str] = {self.describe(run)[1] for run in runs}

        return next(
            (look for look in ('bad', 'warn', 'ok') if look in looks),
            'muted',
        )

    @staticmethod
    def _find_last_moment(run: AiRun) -> datetime:
        """
        Return when something has happened in a run for the last time.
        """
        return run.entries[-1].created_at if run.entries else run.created_at

    def find_end(self, runs: list[AiRun]) -> datetime:
        """
        Return when the last run of a start has ended.
        """
        return max(map(self._find_last_moment, runs))

    def measure_work(self, runs: list[AiRun]) -> timedelta:
        """
        Return how long the runs of a start took, the pause before another try does not count.
        """
        length: timedelta = timedelta()
        busy_until: datetime | None = None
        for run in sorted(runs, key=lambda run: run.created_at):
            ended_at: datetime = self._find_last_moment(run)
            begun_at: datetime = run.created_at
            if busy_until:
                begun_at = max(begun_at, busy_until)
            length += max(ended_at - begun_at, timedelta())
            busy_until = max(ended_at, busy_until or ended_at)

        return length

    def generate_counts(self, runs: list[AiRun]) -> str:
        """
        Generate how the runs of a start go: '2 need you · 5 of 30 done', '25 success · 5 failed'.
        """
        count_by_group: dict[str, int] = self.count(runs)
        asking_count: int = count_by_group['asking']
        active_count: int = asking_count + count_by_group['working'] + count_by_group['waiting']
        if not active_count:
            return ' · '.join(
                say(RUN_COUNT_TEXT_BY_GROUP[group], count=count)
                for group, count in count_by_group.items()
                if count and group in RUN_COUNT_TEXT_BY_GROUP
            )

        progress: str = say(
            '{done_count} of {count} done',
            done_count=len(runs) - active_count,
            count=len(runs),
        )
        if not asking_count:
            return progress

        return f'{say("{count} need you", count=asking_count)} · {progress}'
