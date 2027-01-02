import asyncio
import json
import shutil
import sys
from asyncio.subprocess import DEVNULL, Process
from datetime import datetime

from nicegui import ui

from antidetect.ai.pause_book import SourcePause
from antidetect.ai.service import AiService
from antidetect.ai.start_planner import StartPlanner
from antidetect.ai.structures import AiRun, AiTask, RunStatus
from antidetect.gui.constants import NOTICE_COMMAND_BY_PLATFORM
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.run_words import RunWords
from antidetect.gui.state import GuiState
from antidetect.gui.structures import RunChange, RunChangeKind, RunNotice
from antidetect.gui.warm_up_words import WarmUpWords
from antidetect.gui.widgets import Toast
from antidetect.warm_up.service import WarmUpService
from antidetect.warm_up.structures import WarmUpRun, WarmUpStatus


class RunNews:
    """
    Messages of the system about runs and planned starts that have changed since the last look.
    """

    def __init__(self, state: GuiState):
        self.service: AiService = state.ai
        self.planner: StartPlanner = state.planner
        self.words: RunWords = RunWords(state.ai)
        self.asking_ids: set[str] = set(self._list_asking())
        self.pause_keys: set[tuple[str, str]] = set(self._list_pauses())
        self.stopped_batches: set[str] = set(self._list_stopped())
        self.missed_keys: set[tuple[str, datetime]] = set(self._list_missed())
        self.busy_ids_by_batch: dict[str, set[str]] = self._list_busy()

    def _list_asking(self) -> dict[str, AiRun]:
        """
        Return the runs that ask the person by their questions, a page is taken without a message.
        """
        return {
            f'{run.run_id} {len(run.entries)}': run
            for run in self.service.run_by_id.values()
            if run.status is RunStatus.ASKING and not run.is_page_taken
        }

    def _list_pauses(self) -> dict[tuple[str, str], SourcePause]:
        """
        Return the pauses with standing runs that only the person can end.
        """
        return {
            pause.key: pause
            for pause in self.service.list_pauses()
            if pause.needs_person and self.service.list_paused_runs(pause)
        }

    def _list_stopped(self) -> dict[str, list[AiRun]]:
        """
        Return the runs of the starts that have reached their limits by their starts.
        """
        return {
            runs[0].batch_id: runs
            for runs in self.service.list_stopped_starts()
        }

    def _list_missed(self) -> dict[tuple[str, datetime], AiTask]:
        """
        Return the tasks that did not start by their plans, by the task and its time.
        """
        return {
            (task.task_id, task.planned.missed_at): task
            for task in self.planner.list_missed()
        }

    def count(self) -> int:
        """
        Count the questions, the pauses, the full and the missed starts that wait for the person.
        """
        stopped_count: int = (
            len(self._list_pauses())
            + len(self._list_stopped())
            + len(self._list_missed())
        )

        return self.service.count_asking() + stopped_count

    def _list_busy(self) -> dict[str, set[str]]:
        """
        Return the runs that work by their starts.
        """
        ids_by_batch: dict[str, set[str]] = {}
        for run in self.service.run_by_id.values():
            if self.service.is_busy(run):
                ids_by_batch.setdefault(run.batch_id, set()).add(run.run_id)

        return ids_by_batch

    def _generate_question(self, new_runs: list[AiRun], asking_count: int) -> RunNotice:
        """
        Generate the message about the newest question.
        """
        newest_run: AiRun = max(
            new_runs,
            key=lambda run: run.entries[-1].created_at,
        )
        question: str = self.words.generate_text(newest_run)
        if asking_count == 1:
            return RunNotice(
                title=say('{name} asks', name=newest_run.profile_name),
                text=question,
                tag='asking',
                run_id=newest_run.run_id,
            )

        return RunNotice(
            title=say('{count} runs need you', count=asking_count),
            text=f'{newest_run.profile_name}: {question}',
            tag='asking',
            run_id=newest_run.run_id,
        )

    def _generate_stop(self, pause: SourcePause) -> RunNotice:
        """
        Generate the message about the runs that stand until the person does something.
        """
        runs: list[AiRun] = self.service.list_paused_runs(pause)

        return RunNotice(
            title=say('{count} runs wait for you', count=len(runs)),
            text=say_finished(pause.text),
            tag=f'pause {pause.source_id}',
            run_id=runs[0].run_id,
        )

    def _generate_limit(self, runs: list[AiRun]) -> RunNotice:
        """
        Generate the message about a start that has cost as much as the person allows.
        """
        task: AiTask = self.service.task_by_id[runs[0].task_id]

        return RunNotice(
            title=say('{count} runs wait for you', count=len(runs)),
            text=say(
                '{title}: {details}',
                title=Formatter.cut(text=task.title, limit=60),
                details=self.words.generate_limit(runs[0]),
            ),
            tag=f'limit {runs[0].batch_id}',
            run_id=runs[0].run_id,
        )

    @staticmethod
    def _generate_missed(task: AiTask) -> RunNotice:
        """
        Generate the message about a task that did not start by its plan.
        """
        moment: str = Formatter.at(task.planned.missed_at)
        problem: str = say_finished(task.planned.problem)

        return RunNotice(
            title=say(
                '{title} did not start',
                title=Formatter.cut(text=task.title, limit=60),
            ),
            text=say(
                '{title}: {details}',
                title=Formatter.upper_start(moment),
                details=Formatter.sentence(problem),
            ),
            tag=f'missed {task.task_id}',
            run_id='',
        )

    def _generate_end(self, runs: list[AiRun]) -> RunNotice:
        """
        Generate the message about a start that has ended.
        """
        run: AiRun = runs[0]
        if len(runs) > 1:
            return RunNotice(
                title=say('{count} runs have ended', count=len(runs)),
                text=self.words.generate_counts(runs),
                tag=run.batch_id,
                run_id=run.run_id,
            )

        text: str = self.words.generate_text(run)
        waiting_count: int = len(self.service.list_waiting_rows(run))
        if waiting_count:
            text = Formatter.sentences([
                say('{count} more wait.', count=waiting_count),
                text,
            ])

        return RunNotice(
            title=f'{run.profile_name}: {self.words.describe(run)[0]}',
            text=text,
            tag=run.run_id,
            run_id=run.run_id,
        )

    def _generate_notice(self, change: RunChange) -> RunNotice:
        """
        Generate the message of the system about a change.
        """
        if change.kind is RunChangeKind.ASKING:
            return self._generate_question(
                new_runs=change.runs,
                asking_count=len(self.asking_ids),
            )

        if change.pause:
            return self._generate_stop(change.pause)

        if change.kind is RunChangeKind.PAUSED:
            return self._generate_limit(change.runs)

        if change.kind is RunChangeKind.MISSED:
            return self._generate_missed(change.task)

        return self._generate_end(change.runs)

    def _take_questions(self) -> list[RunChange]:
        """
        Return the new questions, all in one change.
        """
        asking_runs: dict[str, AiRun] = self._list_asking()
        new_runs: list[AiRun] = [
            run
            for key, run in asking_runs.items()
            if key not in self.asking_ids
        ]
        self.asking_ids = set(asking_runs)

        if not new_runs:
            return []

        return [RunChange(kind=RunChangeKind.ASKING, runs=new_runs)]

    def _take_pauses(self) -> list[RunChange]:
        """
        Return the new pauses that only the person can end.
        """
        pause_by_key: dict[tuple[str, str], SourcePause] = self._list_pauses()
        changes: list[RunChange] = [
            RunChange(
                kind=RunChangeKind.PAUSED,
                runs=self.service.list_paused_runs(pause),
                pause=pause,
            )
            for key, pause in pause_by_key.items()
            if key not in self.pause_keys
        ]
        self.pause_keys = set(pause_by_key)

        return changes

    def _take_stopped(self) -> list[RunChange]:
        """
        Return the starts that have just reached their limits.
        """
        runs_by_batch: dict[str, list[AiRun]] = self._list_stopped()
        changes: list[RunChange] = [
            RunChange(kind=RunChangeKind.PAUSED, runs=runs)
            for batch_id, runs in runs_by_batch.items()
            if batch_id not in self.stopped_batches
        ]
        self.stopped_batches = set(runs_by_batch)

        return changes

    def _take_missed(self) -> list[RunChange]:
        """
        Return the tasks that have not started by their plans.
        """
        missed_by_key: dict[tuple[str, datetime], AiTask] = self._list_missed()
        changes: list[RunChange] = [
            RunChange(kind=RunChangeKind.MISSED, runs=[], task=task)
            for key, task in missed_by_key.items()
            if key not in self.missed_keys
        ]
        self.missed_keys = set(missed_by_key)

        return changes

    def _take_ends(self) -> list[RunChange]:
        """
        Return the starts that have ended, unless the person has stopped them.
        """
        changes: list[RunChange] = []
        busy_ids_by_batch: dict[str, set[str]] = self._list_busy()
        for batch_id, run_ids in self.busy_ids_by_batch.items():
            if batch_id in busy_ids_by_batch:
                busy_ids_by_batch[batch_id] |= run_ids
                continue

            runs: list[AiRun] = [
                self.service.run_by_id[run_id]
                for run_id in run_ids
                if run_id in self.service.run_by_id
            ]
            is_ended_by_person: bool = all(
                run.status is RunStatus.STOPPED
                for run in runs
            )
            if not is_ended_by_person:
                changes.append(RunChange(kind=RunChangeKind.ENDED, runs=runs))
        self.busy_ids_by_batch = busy_ids_by_batch

        return changes

    def take_changes(self) -> list[RunChange]:
        """
        Return what has happened to runs and plans since the last call.
        """
        return [
            *self._take_questions(),
            *self._take_pauses(),
            *self._take_stopped(),
            *self._take_missed(),
            *self._take_ends(),
        ]

    def take(self) -> list[RunNotice]:
        """
        Return the messages about what has happened since the last call.
        """
        return [self._generate_notice(change) for change in self.take_changes()]

    def show(self):
        """
        Show the messages unless the person looks at the page.
        """
        for notice in self.take():
            ui.run_javascript(f'showNotice({json.dumps(notice._asdict())})')


class WarmUpNews:
    """
    Message about warm-ups, one for all that were in the queue together.
    """

    def __init__(self, state: GuiState):
        self.service: WarmUpService = state.warm_up
        self.words: WarmUpWords = WarmUpWords(state)
        self.told_id: str = self._find_ended_id()

    def _find_ended_id(self) -> str:
        """
        Return the last warm-up of a queue that has ended, empty while one goes on.
        """
        if not self.service.queue or self.service.list_busy_runs():
            return ''

        return self.service.queue[-1].run_id

    def take(self) -> RunNotice | None:
        """
        Return the message about a queue that has ended since the last call.
        """
        ended_id: str = self._find_ended_id()
        if not ended_id or ended_id == self.told_id:
            return None

        self.told_id = ended_id
        runs: list[WarmUpRun] = self.service.queue
        if all(run.status is WarmUpStatus.STOPPED for run in runs):
            return None

        title, text = self.words.describe_end(runs)

        return RunNotice(
            title=title,
            text=text,
            tag='warm-up',
            run_id='',
            page='profiles',
        )

    def show(self):
        """
        Show the message in the page, and by the system unless the person looks at it.
        """
        notice: RunNotice | None = self.take()
        if not notice:
            return

        Toast.show(f'{notice.title}: {notice.text}')
        ui.run_javascript(f'showNotice({json.dumps(notice._asdict())})')


class SystemNotice:
    """
    Message of the system in place of a notification of the browser.
    """

    @staticmethod
    async def show(title: str, text: str):
        """
        Show a message with the program of the system, if it has one.
        """
        if sys.platform not in NOTICE_COMMAND_BY_PLATFORM:
            return

        command: tuple[str, ...] = NOTICE_COMMAND_BY_PLATFORM[sys.platform]
        if not shutil.which(command[0]):
            return

        process: Process = await asyncio.create_subprocess_exec(
            *command,
            title,
            text,
            stdin=DEVNULL,
            stdout=DEVNULL,
            stderr=DEVNULL,
        )
        await process.wait()
