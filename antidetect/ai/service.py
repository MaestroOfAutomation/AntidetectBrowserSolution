import asyncio
import contextlib
import json
import random
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from time import monotonic

from loguru import logger
from patchright.async_api import (
    BrowserContext,
    Error as PlaywrightError,
    Page,
)
from pydantic import ValidationError

from antidetect.agents.agent_book import AgentBook
from antidetect.ai.actions import ActionError
from antidetect.ai.agent import Agent, RefusedError
from antidetect.ai.catalog import ModelCatalog, ModelExam
from antidetect.ai.constants import (
    ACTIVE_STATUSES,
    AI_DIR,
    AI_LISTS_DIR,
    BROKEN_OFF_TEXT,
    CLOSED_BROWSER_TEXT,
    LEARNED_TASK_FIELDS,
    MANY_WINDOWS_TEXT,
    MOVED_EXIT_TEXT,
    NO_PROXY_PLAN_TEXT,
    NO_PROXY_TEXT,
    OLD_PROXY_PLAN_TEXT,
    OLD_PROXY_TEXT,
    RUN_FILE,
    RUN_FILES_DIR,
    SECRET_ANSWERS,
    SILENT_PROXY_TEXT,
    SITE_PATTERN,
    SITES_FILE,
    START_ANSWERS,
    TALK_FILE,
    TASK_FILE,
)
from antidetect.ai.five_sim import (
    FiveSimAccessError,
    FiveSimClient,
    FiveSimError,
    FiveSimSilentError,
)
from antidetect.ai.handover import HandoverBook
from antidetect.ai.list_trash import ListTrash
from antidetect.ai.login_values import LoginValues
from antidetect.ai.model import ModelClient, ModelError, ProviderError
from antidetect.ai.next_try import NextTry
from antidetect.ai.page_drivers import PageDrivers
from antidetect.ai.page_reader import PageReader
from antidetect.ai.pause_book import PauseBook, SourcePause
from antidetect.ai.phone_line import PhoneLine
from antidetect.ai.profile_maker import NewProfilesError, ProfileMaker
from antidetect.ai.run_files import RunFiles
from antidetect.ai.run_model import RunModel
from antidetect.ai.run_queue import RunQueue, RunSlot
from antidetect.ai.secret_guard import SecretGuard
from antidetect.ai.site_book import SiteBook
from antidetect.ai.structures import (
    AfterRun,
    AiRun,
    AiTask,
    EntryKind,
    LearnedNotes,
    LineFormat,
    ModelCheck,
    ModelInfo,
    NumberChoice,
    PlannedStart,
    RentedNumber,
    ResultNames,
    RunEntry,
    RunStatus,
    StartPlan,
    TalkEntry,
    TaskPath,
    TrashedTask,
    TroubleKind,
    ValueKind,
    ValueSource,
    Verdict,
)
from antidetect.ai.tab_cast import TabCast
from antidetect.ai.task_trash import TaskTrash
from antidetect.ai.two_factor_values import TwoFactorValues
from antidetect.ai.value_book import ValueBook
from antidetect.ai.value_lists import ValueListError, ValueLists
from antidetect.ai.value_maker import PasswordMaker, ValueMaker
from antidetect.browser import ChromeSetup
from antidetect.constants import DELETED_PROFILE_TEXT
from antidetect.geo import GeoLookupError
from antidetect.humanize import attach_humanize
from antidetect.launcher import LAUNCH_ERRORS, BrowserSession, ExitMovedError
from antidetect.login_vault import VAULT_ERRORS, LoginVaultError
from antidetect.manager import (
    ProfileAlreadyRunningError,
    ProfileEvent,
    ProfileManager,
    ProfileStartCancelledError,
)
from antidetect.own_ip import LostProxyError, OwnIpGuard
from antidetect.sticky import ExitWatcher
from antidetect.store import ProfileNotFoundError
from antidetect.structures import (
    AiSource,
    BrowserKind,
    ExitFailure,
    GeoInfo,
    Profile,
    ProfileStatus,
    Settings,
    SiteLogin,
    TwoFactorKey,
    TypedPart,
    generate_short_id,
    utc_now,
)
from antidetect.two_factor import TwoFactorError, TwoFactorMaker


class AiUnavailableError(RuntimeError):
    """
    A task has no model, no values or no profile to start with.
    """


class AiService:
    """
    Tasks of a person for a model with their runs in the browsers of the profiles.
    """

    def __init__(self, manager: ProfileManager):
        self.manager: ProfileManager = manager
        self.folder: Path = manager.store.data_path / AI_DIR
        self.task_by_id: dict[str, AiTask] = {}
        self.run_by_id: dict[str, AiRun] = {}
        self.lost_runs: list[AiRun] = []
        self.deleted_run_by_id: dict[str, AiRun] = {}
        self.agent_by_run_id: dict[str, Agent] = {}
        self.job_by_run_id: dict[str, asyncio.Task[None]] = {}
        self.start_answer_by_run_id: dict[str, asyncio.Future[str]] = {}
        self.rent_lock: asyncio.Lock = asyncio.Lock()
        self.names_lock_by_task_id: defaultdict[str, asyncio.Lock] = defaultdict(
            asyncio.Lock,
        )
        self.stopping_ids: set[str] = set()
        self.corrected_at_by_task_id: dict[str, float] = {}
        self.is_closing: bool = False
        self.number_interval_s: float = 60.0
        self.pauses: PauseBook = PauseBook(
            try_model=self._try_model,
            on_change=self._pass_places,
        )
        self.queue: RunQueue = RunQueue(
            is_paused=lambda run: self.pauses.find(run) is not None,
            is_start_full=self._is_start_full,
            on_work=partial(manager.sleep_guard.keep, reason='task'),
        )
        self.catalog: ModelCatalog = ModelCatalog()
        self.handovers: HandoverBook = HandoverBook()
        self.drivers: PageDrivers = PageDrivers(
            manager=manager,
            handovers=self.handovers,
            agent_by_run_id=self.agent_by_run_id,
        )
        self.agents: AgentBook = AgentBook(manager.store)
        self.profile_maker: ProfileMaker = ProfileMaker(manager)
        self.models_by_access: dict[tuple[str, str], list[ModelInfo]] = {}
        self.lists: ValueLists = ValueLists(self.folder / AI_LISTS_DIR)
        self.sites: SiteBook = SiteBook(self.folder / SITES_FILE)
        self.logins: LoginValues = LoginValues(manager.logins)
        self.trash: TaskTrash = TaskTrash(manager.store)
        self.list_trash: ListTrash = ListTrash(
            store=manager.store,
            lists=self.lists,
        )
        self.version: int = 0
        self.trash_interval_s: float = 3600.0
        self.max_start_delay_s: float = 4.0
        self.max_left_windows: int = 20
        self.proxy_waits: int = 3
        self.proxy_pause_s: float = 10.0
        self._load()
        manager.subscribe(self._hear_profile)
        manager.deletion_listeners.append(self.stop_deleted)

    def mark_changed(self):
        """
        Make the open tabs of the GUI redraw the runs.
        """
        self.version += 1

    def _drop_unused_pauses(self):
        """
        Forget the pauses of the AIs that no run asks any more.
        """
        self.pauses.drop_unused([slot.run for slot in self.queue.slots])

    def _pass_places(self):
        """
        Let the runs go on whose AI answers again.
        """
        self.queue.give_places()
        self.mark_changed()

    def _get_task_folder(self, task_id: str) -> Path:
        """
        Return the folder of a task with its runs.
        """
        return self.folder / task_id

    def get_run_folder(self, run: AiRun) -> Path:
        """
        Return the folder of a run with its screenshots.
        """
        return self._get_task_folder(run.task_id) / run.run_id

    def get_files_folder(self, run: AiRun) -> Path:
        """
        Return the folder with the files that a run has downloaded.
        """
        return self.get_run_folder(run) / RUN_FILES_DIR

    def _remember_run(self, run: AiRun):
        """
        Keep a run that is on the disk, one from the trash is not deleted any more.
        """
        self.deleted_run_by_id.pop(run.run_id, None)
        self.run_by_id[run.run_id] = run

    def _load(self, folder_name: str = '*'):
        """
        Load the tasks and their runs, a broken file is left out.
        """
        for path in sorted(self.folder.glob(f'{folder_name}/{TASK_FILE}')):
            if path.parent.name in self.task_by_id:
                continue

            try:
                task: AiTask = AiTask.model_validate_json(path.read_bytes())

            except (OSError, ValidationError):
                logger.exception('Task not loaded', path=str(path))
                self.manager.store.broken_paths.add(path)
                continue

            self.task_by_id[task.task_id] = task
        for path in sorted(self.folder.glob(f'{folder_name}/*/{RUN_FILE}')):
            if path.parent.name in self.run_by_id:
                continue

            try:
                run: AiRun = AiRun.model_validate_json(path.read_bytes())

            except (OSError, ValidationError):
                logger.exception('Run not loaded', path=str(path))
                self.manager.store.broken_paths.add(path)
                continue

            # The app was closed or killed in the middle of the run.
            if run.status in ACTIVE_STATUSES:
                run.status = RunStatus.STOPPED
                # 3.1 left 'running' in the files of such runs, some of them are weeks old.
                worked_at: datetime = max([
                    run.created_at,
                    *(entry.created_at for entry in run.entries),
                ])
                run.is_broken_off = utc_now() - worked_at < timedelta(days=1)
            if not run.verdict and run.has_steps:
                run.verdict = Verdict.UNCLEAR
                run.verdict_reason = BROKEN_OFF_TEXT

            if run.task_id not in self.task_by_id:
                self.lost_runs.append(run)
                continue

            # A run of 3.1 has no sources of its own.
            if 'source_by_name' not in run.model_fields_set:
                run.source_by_name = self.task_by_id[run.task_id].source_by_name
                run.number = self.task_by_id[run.task_id].number
            self._remember_run(run)

    def find_saved_task(self, task: AiTask) -> AiTask | None:
        """
        Read a task as another open app has left it, None when it is deleted there.
        """
        task_file: Path = self._get_task_folder(task.task_id) / TASK_FILE
        try:
            return AiTask.model_validate_json(task_file.read_bytes())

        except FileNotFoundError:
            return None

        except (OSError, ValidationError) as error:
            # Windows: an antivirus holds a file for a moment, '[Errno 13] Permission denied'.
            logger.warning('Task not read', path=str(task_file), error=str(error))
            return task

    def save_task(self, task: AiTask):
        """
        Save a new or changed task.
        """
        self.manager.store.write_atomic(
            path=self._get_task_folder(task.task_id) / TASK_FILE,
            text=json.dumps(task.model_dump(mode='json'), ensure_ascii=False, indent=2),
        )
        self.task_by_id[task.task_id] = task
        self.mark_changed()

    def _save_run(self, run: AiRun):
        """
        Save a run with all its lines, one that is deleted stays deleted.
        """
        if run.run_id in self.deleted_run_by_id:
            return

        if run.task_id in self.task_by_id:
            self.run_by_id[run.run_id] = run
        # Screenshots and the talk hold addresses and phones: other users of the computer see none.
        self.get_run_folder(run).mkdir(mode=0o700, parents=True, exist_ok=True)
        self.manager.store.write_atomic(
            path=self.get_run_folder(run) / RUN_FILE,
            text=json.dumps(run.model_dump(mode='json'), ensure_ascii=False, indent=2),
        )
        self.mark_changed()

    def can_take(self, run: AiRun) -> bool:
        """
        Check if a run of another computer has its task here and is not here itself.
        """
        return (
            run.task_id in self.task_by_id
            and run.run_id not in self.run_by_id
            and run.run_id not in self.deleted_run_by_id
            and not (self.get_run_folder(run) / RUN_FILE).exists()
        )

    def take_run(self, run: AiRun):
        """
        Save a run of another computer, nothing of it goes on here.
        """
        if run.status in ACTIVE_STATUSES:
            run.status = RunStatus.STOPPED
        # The other computer gives its numbers back to 5sim.
        for number in run.numbers:
            number.is_open = False
        self._save_run(run)

    def _list_kind_names(self, run: AiRun, kind: ValueKind) -> list[str]:
        """
        Return the values of a run that come from one place.
        """
        return [
            name
            for name in ValueBook.list_names(run.entries[0].text)
            if run.source_by_name.get(name, ValueSource()).kind is kind
        ]

    def _keep_number(self, run: AiRun, number: RentedNumber):
        """
        Write a rented number into its run at once: the app can be killed before it is closed.
        """
        run.numbers = [
            other
            for other in run.numbers
            if other.order_id != number.order_id
        ] + [number]
        # A number that has got no message belongs to somebody else a minute later.
        is_kept: bool = number.is_open or number.has_message
        for name in self._list_kind_names(run=run, kind=ValueKind.NUMBER):
            if is_kept:
                run.text_by_name[name] = number.phone
            elif run.text_by_name.get(name) == number.phone:
                del run.text_by_name[name]
        self.profile_maker.rename(run)
        self._save_run(run)

    def _trust_host(self, task_id: str, host: str, question: str):
        """
        Keep a site for the secret values of a task and answer the same question of its other runs.
        """
        task: AiTask = self.task_by_id[task_id]
        if host not in task.trusted_hosts:
            task.trusted_hosts.append(host)
            self.save_task(task)
        for agent in self.agent_by_run_id.values():
            is_same: bool = agent.run.task_id == task_id and agent.run.entries[-1].text == question
            if is_same and agent.answer and not agent.answer.done():
                agent.answer.set_result(SECRET_ANSWERS[0])

    def list_tasks(self) -> list[AiTask]:
        """
        Return the tasks, the last used first.
        """
        return sorted(self.task_by_id.values(), key=lambda task: task.used_at, reverse=True)

    def list_runs(self, task_id: str) -> list[AiRun]:
        """
        Return the runs of a task, the newest first.
        """
        runs: list[AiRun] = [run for run in self.run_by_id.values() if run.task_id == task_id]

        return sorted(runs, key=lambda run: run.created_at, reverse=True)

    @staticmethod
    def keep_last_tries(runs: Iterable[AiRun]) -> list[AiRun]:
        """
        Return the last try of each place of the starts, the newest place first.
        """
        try_by_place: dict[str, AiRun] = {}
        for run in sorted(runs, key=lambda run: run.created_at):
            # Trap: a dict leaves a changed key in its place, {'a': 1, 'b': 2} -> {'a': 3, 'b': 2}.
            try_by_place[run.place_id] = run

        return list(try_by_place.values())[::-1]

    def list_tries(self, run: AiRun) -> list[AiRun]:
        """
        Return all tries of the place of a run, the first one first.
        """
        return [
            other
            for other in reversed(self.list_runs(run.task_id))
            if other.place_id == run.place_id
        ]

    def is_last_try(self, run: AiRun) -> bool:
        """
        Check that no other try has taken the place of a run.
        """
        return not any(
            other.place_id == run.place_id and other.created_at > run.created_at
            for other in self.run_by_id.values()
        )

    def list_with_tries(self, runs: list[AiRun]) -> list[AiRun]:
        """
        Return runs with the earlier tries that stand behind them.
        """
        known_runs: list[AiRun] = list(self.run_by_id.values())
        last_runs: list[AiRun] = self.keep_last_tries(known_runs)
        last_ids: set[str] = {run.run_id for run in last_runs}
        run_ids: set[str] = {run.run_id for run in runs}
        place_ids: set[str] = {
            run.place_id
            for run in runs
            if run.run_id in last_ids
        }

        return runs + [
            run
            for run in known_runs
            if run.place_id in place_ids and run.run_id not in run_ids
        ]

    def calculate_cost(self, runs: list[AiRun]) -> float:
        """
        Calculate what runs have cost in dollars, with their earlier tries.
        """
        return sum(run.cost_usd for run in self.list_with_tries(runs))

    def list_result_names(self, runs: list[AiRun]) -> list[str]:
        """
        Return the names of what runs have found, those of their tasks before the usual ones.
        """
        counts: Counter[str] = Counter(name for run in runs for name in run.result_by_name)
        asked_names: list[str] = [
            name
            for task_id in dict.fromkeys(run.task_id for run in runs)
            # A task with a broken 'task.json' is not loaded, its runs are.
            if task_id in self.task_by_id
            for name in self.task_by_id[task_id].result_names.names
            if name in counts
        ]
        usual_names: list[str] = [name for name, _ in counts.most_common()]

        return list(dict.fromkeys(asked_names + usual_names))

    def _find_result_names(self, task_id: str) -> list[str]:
        """
        Return the names that the runs of a task have given to what they found.
        """
        return self.list_result_names(self.list_runs(task_id))

    def list_batches(self, task_id: str) -> list[list[AiRun]]:
        """
        Return the last tries of a task by their starts, the newest start first.
        """
        runs_by_batch: dict[str, list[AiRun]] = {}
        for run in self.keep_last_tries(self.list_runs(task_id)):
            runs_by_batch.setdefault(run.batch_id, []).append(run)

        return [runs[::-1] for runs in runs_by_batch.values()]

    def group_last_runs(self) -> dict[str, list[AiRun]]:
        """
        Return the last tries of the last start of each task, the newest first.
        """
        runs_by_task: dict[str, list[AiRun]] = {}
        for run in self.keep_last_tries(self.run_by_id.values()):
            runs: list[AiRun] = runs_by_task.setdefault(run.task_id, [])
            if not runs or runs[0].batch_id == run.batch_id:
                runs.append(run)

        return runs_by_task

    def list_batch(self, run: AiRun) -> list[AiRun]:
        """
        Return the last tries of the runs that one start has made.
        """
        return [
            other
            for other in self.keep_last_tries(self.list_runs(run.task_id))
            if other.batch_id == run.batch_id
        ]

    def generate_sms_client(self) -> FiveSimClient:
        """
        Generate the client of 5sim with the key of the person.
        """
        return FiveSimClient(
            key=self.manager.store.settings.five_sim_key,
            rent_lock=self.rent_lock,
        )

    def _renew_choice(self, run: AiRun) -> NumberChoice:
        """
        Return the operator that the person has chosen in the task since the start of a run.
        """
        choice: NumberChoice = self.task_by_id[run.task_id].number
        # The task can be about another site by now.
        if choice.product == run.number.product:
            run.number = choice

        return run.number

    def _generate_phone_line(
        self,
        run: AiRun,
        sms: FiveSimClient,
        book: ValueBook,
    ) -> PhoneLine | None:
        """
        Generate the number of a run, None when its task has no value from 5sim.
        """
        number_names: list[str] = self._list_kind_names(run=run, kind=ValueKind.NUMBER)
        if not number_names:
            return None

        batch_count: int = len(self.list_batch(run)) + len(run.waiting_row_ids)

        return PhoneLine(
            sms=sms,
            book=book,
            number_names=number_names,
            code_names=self._list_kind_names(run=run, kind=ValueKind.CODE),
            find_choice=lambda: run.number,
            renew_choice=partial(self._renew_choice, run),
            # Several runs of one start would buy a number for each account without a word.
            asks_always=batch_count > 1 or bool(run.first_run_id),
            on_number=partial(self._keep_number, run),
        )

    def _generate_two_factor(
        self,
        run: AiRun,
        book: ValueBook,
        login_by_name: dict[str, SiteLogin],
    ) -> TwoFactorValues | None:
        """
        Generate the 2FA codes of a run, None when its task has none.
        """
        if not book.two_factor_names:
            return None

        key_by_name: dict[str, TwoFactorKey] = {
            name: login.two_factor
            for name, login in login_by_name.items()
            if name in book.two_factor_names
        }
        for name in book.two_factor_names:
            source: ValueSource = run.source_by_name[name]
            if not source.has_list:
                continue

            if source.list_name not in run.line_by_list:
                raise AiUnavailableError(
                    f'{{{name}}}: the line of this run is back in the list {source.list_name}, '
                    'start the task again',
                )

            key_text: str = self.lists.get_part(
                line=run.line_by_list[source.list_name],
                part=source.part,
                line_format=source.line_format,
            )
            try:
                key_by_name[name] = TwoFactorMaker().parse_key(key_text)

            except TwoFactorError as error:
                raise AiUnavailableError(
                    f'{{{name}}} from the list {source.list_name}: {error}',
                ) from error

        return TwoFactorValues(book=book, key_by_name=key_by_name)

    def count_asking(self) -> int:
        """
        Count the runs that wait for the person.
        """
        return sum(run.needs_person for run in self.run_by_id.values())

    def count_running(self) -> int:
        """
        Count the runs that work now.
        """
        return sum(
            run.status is RunStatus.RUNNING
            for run in self.run_by_id.values()
        )

    def is_busy(self, run: AiRun) -> bool:
        """
        Check if a run works, checks its result or closes its browser.
        """
        job: asyncio.Task[None] | None = self.job_by_run_id.get(run.run_id)

        return run.status in ACTIVE_STATUSES or bool(job and not job.done())

    def calculate_start_cost(self, run: AiRun) -> float:
        """
        Calculate what a start has cost in dollars, with the earlier tries of its runs.
        """
        return sum(
            other.cost_usd
            for other in self.run_by_id.values()
            if other.batch_id == run.batch_id
        )

    def _is_start_full(self, run: AiRun) -> bool:
        """
        Check if the runs of a start have cost as much as the person allows.
        """
        if run.start_limit_usd is None:
            return False

        return self.calculate_start_cost(run) >= run.start_limit_usd

    def list_stopped_starts(self) -> list[list[AiRun]]:
        """
        Return the runs that wait until the person allows more money, a list for each start.
        """
        runs_by_batch: dict[str, list[AiRun]] = {}
        for run in self.queue.list_stopped():
            runs_by_batch.setdefault(run.batch_id, []).append(run)

        return list(runs_by_batch.values())

    def is_start_stopped(self, run: AiRun) -> bool:
        """
        Check if a run waits until the person allows its start more money.
        """
        if run.start_limit_usd is None:
            return False

        return any(run is other for other in self.queue.list_stopped())

    def get_limit_step(self, run: AiRun) -> float:
        """
        Return how much more one word of the person allows a start.
        """
        task: AiTask | None = self.task_by_id.get(run.task_id)
        if task and task.start_limit_usd:
            return task.start_limit_usd

        return run.start_limit_usd

    def allow_more(self, run: AiRun):
        """
        Let the next runs of a start begin until they have cost as much again.
        """
        cost_usd: float = self.calculate_start_cost(run)
        limit_usd: float = cost_usd + self.get_limit_step(run)
        for other in self.list_batch(run):
            other.start_limit_usd = limit_usd
            self._save_run(other)
        self._pass_places()

    def _list_left_runs(self) -> list[AiRun]:
        """
        Return the ended runs with a number that is still open.
        """
        return [
            run
            for run in (
                *self.run_by_id.values(),
                *self.lost_runs,
                *self.deleted_run_by_id.values(),
            )
            if run.open_order_ids and not self.is_busy(run)
        ]

    async def _close_number(
        self,
        sms: FiveSimClient,
        run: AiRun,
        number: RentedNumber,
    ):
        """
        Close a number of an ended run, it stays open while 5sim does not answer.
        """
        try:
            await sms.give_back(number.order_id)

        except (FiveSimAccessError, FiveSimSilentError) as error:
            logger.warning(
                'Number not given back yet',
                order_id=number.order_id,
                error=str(error),
            )
            return

        except FiveSimError as error:
            logger.warning(
                'Number is gone',
                order_id=number.order_id,
                error=str(error),
            )

        # 'Go on' and 'Delete this run' work while 5sim answers.
        if run in self._list_left_runs():
            self._keep_number(
                run=run,
                number=number.model_copy(update={'is_open': False}),
            )

    async def close_left_numbers(self, is_start: bool):
        """
        Close the numbers that ended runs have left open, an expired one only at the start.
        """
        left_numbers: list[tuple[AiRun, RentedNumber]] = [
            (run, number)
            for run in self._list_left_runs()
            for number in run.numbers
            if number.is_open and (is_start or not number.is_expired)
        ]
        if not left_numbers or not self.manager.store.settings.five_sim_key:
            return

        async with self.generate_sms_client() as sms:
            for run, number in left_numbers:
                if not self.is_busy(run):
                    await self._close_number(sms=sms, run=run, number=number)

    async def left_numbers_worker(self):
        """
        Close left numbers at the start of the app and then every minute.
        """
        # The runs of another app with this folder look broken off here: 5sim cancels a number that
        # is given back, and the site sends its code to nobody.
        if not self.manager.store.is_first_app():
            logger.info('Another app works with this folder and closes its numbers')
            return

        is_start: bool = True
        while not self.is_closing:
            try:
                await self.close_left_numbers(is_start=is_start)

            except Exception:
                logger.exception('Failed to close left numbers')

            is_start = False
            await asyncio.sleep(self.number_interval_s)

    def count_busy(self) -> int:
        """
        Count the runs that work or wait, for their turn or for an answer.
        """
        return sum(self.is_busy(run) for run in self.run_by_id.values())

    def has_run(self, profile_id: str) -> bool:
        """
        Check if a run works in a profile or waits for its turn there.
        """
        return any(
            run.profile_id == profile_id and self.is_busy(run)
            for run in self.run_by_id.values()
        )

    def list_working_runs(self) -> list[AiRun]:
        """
        Return the runs whose browsers are open or opening.
        """
        return [
            run
            for run in self.run_by_id.values()
            if self.is_busy(run) and not run.is_queued
        ]

    def find_source(self, source_id: str) -> AiSource | None:
        """
        Return a connected AI.
        """
        for source in self.manager.store.settings.ai_sources:
            if source.source_id == source_id:
                return source

        return None

    def _get_source(self, source_id: str) -> AiSource:
        """
        Return a connected AI or tell the person to choose one.
        """
        source: AiSource | None = self.find_source(source_id)
        if not source:
            raise AiUnavailableError('Choose an AI first, Settings has the list of them')

        return source

    @staticmethod
    def generate_model(source: AiSource, model: str) -> ModelClient:
        """
        Generate the client of a model.
        """
        return ModelClient(url=source.url, key=source.key, model=model)

    def _raise_if_no_access(self, source: AiSource, model: str):
        """
        Check that a model can be asked.
        """
        if not self.generate_model(source, model=model).is_ready:
            raise AiUnavailableError(
                'Choose a model first, and give this AI its key in Settings',
            )

    def _get_run_source(self, source_id: str, source_name: str) -> AiSource:
        """
        Return the AI of a run, one that the person has deleted stops its runs.
        """
        source: AiSource | None = self.find_source(source_id)
        if not source:
            raise ProviderError(
                kind=TroubleKind.DELETED,
                name=source_name,
                reason='it is deleted in Settings',
            )

        return source

    def _generate_run_model(self, run: AiRun, slot: RunSlot) -> RunModel:
        """
        Generate the client of the model that a run asks.
        """
        return RunModel(
            run=run,
            slot=slot,
            pauses=self.pauses,
            get_source=self._get_run_source,
            on_change=self.mark_changed,
        )

    async def _try_model(self, pause: SourcePause):
        """
        Ask a paused model for one word to see if its AI answers again.
        """
        source: AiSource = self._get_run_source(
            pause.source_id,
            pause.source_name,
        )
        async with self.generate_model(source, model=pause.model) as model:
            model.retry_pauses_s = ()
            await model.ask(prompt='Answer with one word', text='Are you there?')

    def find_pause(self, run: AiRun) -> SourcePause | None:
        """
        Return the pause of a run that stands, None while it works or asks the person.
        """
        if run.status in (RunStatus.RUNNING, RunStatus.ASKING):
            return None

        if not self.is_busy(run):
            return None

        return self.pauses.find(run)

    def list_pauses(self) -> list[SourcePause]:
        """
        Return the pauses of all AIs, the ones that need the person first.
        """
        return sorted(
            self.pauses.pause_by_key.values(),
            key=lambda pause: not pause.needs_person,
        )

    def list_paused_runs(self, pause: SourcePause) -> list[AiRun]:
        """
        Return the runs that stand in a pause, the ones in the queue too.
        """
        return [
            run
            for run in self.run_by_id.values()
            if self.find_pause(run) is pause
        ]

    def list_ai_runs(self, pause: SourcePause) -> list[AiRun]:
        """
        Return the runs with the AI of a pause, those that still work come to it next.
        """
        return [
            run
            for run in self.run_by_id.values()
            if self.is_busy(run)
            and (run.source_id, run.model) == pause.key
        ]

    def retry_source(self, source_id: str):
        """
        Ask an AI again now, its runs go on when it answers.
        """
        self.pauses.retry(source_id)

    def find_blocking_run(self, run: AiRun) -> AiRun | None:
        """
        Return the run that uses the profile of a waiting one.
        """
        return self.queue.find_blocking_run(run)

    def change_ai(self, runs: list[AiRun], source_id: str, model: str):
        """
        Let working and waiting runs go on with another AI.
        """
        source: AiSource = self._get_source(source_id)
        self._raise_if_no_access(source=source, model=model)
        for run in runs:
            run.source_id = source.source_id
            run.source_name = source.name
            run.model = model
            self._save_run(run)
        self._drop_unused_pauses()
        self._pass_places()

    def save_source(self, source: AiSource):
        """
        Add a connected AI or change it.
        """
        with self.manager.store.lock_settings() as settings:
            source_by_id: dict[str, AiSource] = {
                other.source_id: other
                for other in settings.ai_sources
            }
            source_by_id[source.source_id] = source
            sources: list[AiSource] = list(source_by_id.values())
            self.manager.store.save_settings(
                settings.model_copy(update={'ai_sources': sources}),
            )
        self.retry_source(source.source_id)
        self.mark_changed()

    def delete_source(self, source_id: str):
        """
        Forget a connected AI with its key.
        """
        with self.manager.store.lock_settings() as settings:
            sources: list[AiSource] = [
                source
                for source in settings.ai_sources
                if source.source_id != source_id
            ]
            self.manager.store.save_settings(
                settings.model_copy(update={'ai_sources': sources}),
            )
        self.retry_source(source_id)
        self.mark_changed()

    @staticmethod
    def _describe_exit(geo: GeoInfo) -> str:
        """
        Return an exit in words: '203.0.113.7 (DE)'.
        """
        return f'{geo.ip} ({geo.country_code})'

    async def _ask_before_start(
        self,
        run: AiRun,
        slot: RunSlot,
        question: str,
    ) -> str:
        """
        Ask the person about a run that has no browser yet and wait for the answer.
        """
        answer: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self.start_answer_by_run_id[run.run_id] = answer
        run.status = RunStatus.ASKING
        run.is_opening = False
        run.entries.append(
            RunEntry(
                kind=EntryKind.QUESTION,
                text=question,
                answers=START_ANSWERS,
                at_s=run.duration_s,
            ),
        )
        self._save_run(run)
        slot.release()
        try:
            text: str = await answer

        finally:
            del self.start_answer_by_run_id[run.run_id]
            run.status = RunStatus.WAITING
        run.entries.append(
            RunEntry(kind=EntryKind.PERSON, text=text, at_s=run.duration_s),
        )
        self._save_run(run)
        await slot.acquire()
        run.is_opening = True
        self.mark_changed()

        return text

    async def _agree_exit(self, run: AiRun, slot: RunSlot, question: str):
        """
        Ask the person until a yes to another IP of a profile, a no ends the run.
        """
        answer: str = ''
        while not SecretGuard.is_yes(answer):
            answer = await self._ask_before_start(
                run=run,
                slot=slot,
                question=question,
            )
            if SecretGuard.is_no(answer):
                raise RefusedError(
                    f'{run.profile_name} was not started with another IP',
                )

    async def _start_browser(
        self,
        run: AiRun,
        known_geo: GeoInfo | None,
        allow_own_ip: bool,
    ) -> BrowserSession:
        """
        Start the browser of a run, or return the one that a person opened a moment earlier.
        """
        try:
            session: BrowserSession = await self.manager.start(
                profile_id=run.profile_id,
                headless=run.is_headless,
                opens_pages=False,
                known_geo=known_geo,
                allow_own_ip=allow_own_ip,
                is_task=True,
            )

        except ProfileAlreadyRunningError:
            opened_session: BrowserSession | None = self.manager.get_session(
                run.profile_id,
            )
            if not opened_session:
                raise

            return opened_session

        session.run_id = run.run_id

        return session

    async def _open_browser(
        self,
        run: AiRun,
        known_geo: GeoInfo | None,
        allow_own_ip: bool,
    ) -> BrowserSession:
        """
        Return the running browser of a profile, or start it, with the input of a person.
        """
        session: BrowserSession | None = self.manager.get_session(
            run.profile_id,
        )
        if not session:
            session = await self._start_browser(
                run=run,
                known_geo=known_geo,
                allow_own_ip=allow_own_ip,
            )
        attach_humanize(
            context=session.context,
            setting=True,
            os=ChromeSetup.determine_platform(session.profile).value,
            seed=session.profile.seed,
            languages=[
                session.plan.display_language or 'en-US',
                *session.plan.languages,
            ],
            is_abs=session.profile.browser is BrowserKind.ABS,
        )

        return session

    def _describe_lost_proxy(
        self,
        text: str,
        placeless_text: str,
        name: str,
        known_geo: GeoInfo | None,
    ) -> str:
        """
        Generate the text about a profile without its proxy, the place is not always known.
        """
        if not known_geo:
            return placeless_text.format(name=name)

        return text.format(name=name, before=self._describe_exit(known_geo))

    async def _open_known_browser(
        self,
        run: AiRun,
        slot: RunSlot,
    ) -> BrowserSession:
        """
        Open the browser of a run, in another country or without its proxy only after a yes.
        """
        await self.manager.end_warm_up(run.profile_id)
        profile: Profile = self.manager.store.get_profile(run.profile_id)
        guard: OwnIpGuard = self.manager.own_ip
        known_geo: GeoInfo | None = guard.find_known_geo(profile)
        has_lost_proxy: bool = guard.has_lost_proxy(profile)
        is_open: bool = self.manager.get_session(run.profile_id) is not None
        allow_own_ip: bool = False
        if has_lost_proxy and not is_open and not guard.is_forbidden(profile):
            if run.is_planned:
                raise LostProxyError(
                    self._describe_lost_proxy(
                        text=NO_PROXY_PLAN_TEXT,
                        placeless_text=OLD_PROXY_PLAN_TEXT,
                        name=run.profile_name,
                        known_geo=known_geo,
                    ),
                )

            await self._agree_exit(
                run=run,
                slot=slot,
                question=self._describe_lost_proxy(
                    text=NO_PROXY_TEXT,
                    placeless_text=OLD_PROXY_TEXT,
                    name=run.profile_name,
                    known_geo=known_geo,
                ),
            )
            allow_own_ip = True
        while True:
            try:
                return await self._open_browser(
                    run=run,
                    known_geo=known_geo,
                    allow_own_ip=allow_own_ip,
                )

            except ExitMovedError as error:
                await self._agree_exit(
                    run=run,
                    slot=slot,
                    question=MOVED_EXIT_TEXT.format(
                        name=run.profile_name,
                        before=self._describe_exit(error.known_geo),
                        after=self._describe_exit(error.geo),
                    ),
                )
                known_geo = error.geo

    @staticmethod
    async def _choose_page(context: BrowserContext) -> Page:
        """
        Return an empty tab or a new one.
        """
        for page in context.pages:
            if page.url == 'about:blank':
                return page

        return await context.new_page()

    async def _open_reader(
        self,
        run: AiRun,
        session: BrowserSession,
        book: ValueBook,
    ) -> PageReader:
        """
        Return the eyes of a run in its own tabs, in one with its last address when they are gone.
        """
        pages: list[Page] = [
            page
            for page in session.pages_by_run_id.get(run.run_id, [])
            if not page.is_closed()
        ]
        if not pages:
            pages = [await self._choose_page(session.context)]
            await TabCast.prepare(pages[0])
            if run.last_url:
                with contextlib.suppress(PlaywrightError):
                    await pages[0].goto(book.fill(run.last_url), wait_until='domcontentloaded')
        reader: PageReader = PageReader(
            context=session.context,
            page=pages[-1],
            book=book,
        )
        reader.own_pages = pages
        # Nobody sees the window of Chrome in Xvfb.
        reader.mouse.is_shown = not (session.plan.headless or session.display)
        session.pages_by_run_id[run.run_id] = pages

        return reader

    @staticmethod
    def _group_list_sources(
        prompt: str,
        source_by_name: dict[str, ValueSource],
    ) -> dict[str, dict[str, ValueSource]]:
        """
        Return the values of each list: an email and its password come from one line.
        """
        sources_by_list: dict[str, dict[str, ValueSource]] = {}
        for name in ValueBook.list_names(prompt):
            source: ValueSource = source_by_name.get(name, ValueSource())
            if source.has_list:
                sources_by_list.setdefault(source.list_name, {})[name] = source

        return sources_by_list

    def count_usable_lines(self, task: AiTask, list_name: str) -> int:
        """
        Count the lines of a list that a task can take.
        """
        sources: dict[str, ValueSource] = self._group_list_sources(
            prompt=task.prompt,
            source_by_name=task.source_by_name,
        )[list_name]

        return len(
            self.lists.list_usable(
                list_name=list_name,
                parts=[source.part for source in sources.values()],
                line_format=next(iter(sources.values())).line_format,
            ),
        )

    def list_takers(self, list_name: str) -> list[AiTask]:
        """
        Return the tasks whose runs take lines of a list, the last used first.
        """
        return [
            task
            for task in self.list_tasks()
            if list_name in self._group_list_sources(
                prompt=task.prompt,
                source_by_name=task.source_by_name,
            )
        ]

    def _take_lines(self, run: AiRun) -> dict[str, str]:
        """
        Take one line out of each list of a run and return the values that are in them.
        """
        text_by_name: dict[str, str] = {}
        sources_by_list: dict[str, dict[str, ValueSource]] = (
            self._group_list_sources(
                prompt=run.entries[0].text,
                source_by_name=run.source_by_name,
            )
        )
        for list_name, sources in sources_by_list.items():
            line_format: LineFormat = next(iter(sources.values())).line_format
            # A model can refuse in its first answer: the run that goes on has its line still.
            if list_name not in run.line_by_list:
                run.line_by_list[list_name] = self.lists.take(
                    list_name=list_name,
                    parts=[source.part for source in sources.values()],
                    line_format=line_format,
                )
            for name, source in sources.items():
                if source.kind is ValueKind.TWO_FACTOR:
                    continue

                text_by_name[name] = self.lists.get_part(
                    line=run.line_by_list[list_name],
                    part=source.part,
                    line_format=line_format,
                )

        return text_by_name

    def _list_used_texts(self, task_id: str) -> list[str]:
        """
        Return the made values that the runs of a task had, the newest first.
        """
        return [
            run.text_by_name[name]
            for run in self.list_runs(task_id)
            for name in self._list_kind_names(run=run, kind=ValueKind.MADE)
            if name in run.text_by_name
        ]

    def _pick_logins(self, run: AiRun):
        """
        Give a run the accounts of its profile, or free ones that no run of its start has.
        """
        sources: dict[str, ValueSource] = self.logins.list_sources(
            prompt=run.entries[0].text,
            source_by_name=run.source_by_name,
        )
        if not sources:
            return

        taken_ids: set[str] = {
            login_id
            for other in self.list_runs(run.task_id)
            if other.batch_id == run.batch_id and other.place_id != run.place_id
            for login_id in other.login_id_by_name.values()
        }
        login_by_name: dict[str, SiteLogin] = self.logins.pick(
            sources=sources,
            profile=self.manager.store.get_profile(run.profile_id),
            taken_ids=taken_ids,
        )
        for name, login in login_by_name.items():
            run.login_id_by_name[name] = login.login_id
            part: TypedPart = self.logins.determine_part(sources[name])
            if part is TypedPart.LOGIN:
                run.text_by_name[name] = login.login
            elif name not in run.secret_names:
                run.secret_names.append(name)

    async def _prepare_values(self, run: AiRun, model: ModelClient):
        """
        Add the values from the lists, the generator and the model to the typed ones.
        """
        wish_by_name: dict[str, str] = {}
        run.secret_names = list(dict.fromkeys([
            *run.secret_names,
            *self._list_kind_names(run=run, kind=ValueKind.PASSWORD),
            *self._list_kind_names(run=run, kind=ValueKind.TWO_FACTOR),
        ]))
        for name in ValueBook.list_names(run.entries[0].text):
            if name in run.kept_names:
                continue

            source: ValueSource = run.source_by_name.get(name, ValueSource())
            if source.kind is ValueKind.PASSWORD:
                run.text_by_name[name] = PasswordMaker.make(source)
            elif source.kind is ValueKind.MADE:
                wish_by_name[name] = source.wish or name
        self._pick_logins(run)
        run.text_by_name |= self._take_lines(run)
        self._save_run(run)
        if not wish_by_name:
            return

        maker: ValueMaker = ValueMaker(model)
        try:
            run.text_by_name |= await maker.make(
                wish_by_name=wish_by_name,
                book=ValueBook(run.text_by_name, secret_names=run.secret_names),
                list_used_texts=partial(self._list_used_texts, run.task_id),
            )

        except ModelError as error:
            run.cost_usd += error.cost_usd
            raise

        finally:
            for entry in maker.talk:
                Agent.write_talk(run=run, folder=self.get_run_folder(run), entry=entry)

    async def make_example(self, task: AiTask, name: str) -> str:
        """
        Make a value once to show the person what the AI makes of the wish.
        """
        source: AiSource = self._get_source(task.source_id)
        async with self.generate_model(source, model=task.model) as model:
            if not model.is_ready:
                raise AiUnavailableError('Choose an AI and its model first')

            made_by_name: dict[str, str] = await ValueMaker(model).make(
                wish_by_name={name: task.source_by_name[name].wish or name},
                book=ValueBook({}),
                list_used_texts=partial(self._list_used_texts, task.task_id),
            )

        return made_by_name[name]

    def put_lines_back(self, run: AiRun):
        """
        Return the lines of a run to their lists, its other tries have the same ones.
        """
        line_by_list: dict[str, str] = run.line_by_list
        for list_name, line in line_by_list.items():
            self.lists.put_back(list_name=list_name, line=line)
        for other in self.list_tries(run):
            other.line_by_list = {
                list_name: line
                for list_name, line in other.line_by_list.items()
                if line_by_list.get(list_name) != line
            }
            self._save_run(other)

    def set_verdict(self, run: AiRun, verdict: Verdict):
        """
        Keep the verdict of the person, a way that did not lead to the goal is not repeated.
        """
        run.verdict = verdict
        run.is_verdict_by_person = True
        task: AiTask = self.task_by_id[run.task_id]
        if verdict is not Verdict.SUCCESS and task.path.run_id == run.run_id:
            task.path = TaskPath()
            self.save_task(task)
        self._save_run(run)

    def list_hosts(self, task: AiTask) -> list[str]:
        """
        Return the sites that a task names or its runs have visited.
        """
        hosts: list[str] = [
            host.casefold().removeprefix('www.')
            for host in re.findall(SITE_PATTERN, task.prompt)
        ]
        for run in self.list_runs(task.task_id):
            hosts += run.hosts

        return list(dict.fromkeys(hosts))

    def _forget_path(self, task: AiTask):
        """
        Forget the way of a task that was found without the corrected notes.
        """
        self.corrected_at_by_task_id[task.task_id] = monotonic()
        if task.path.run_id:
            task.path = TaskPath()
            self.save_task(task)

    def correct_notes(self, task_id: str, text: str):
        """
        Save the notes of a task that the person has changed.
        """
        task: AiTask = self.task_by_id[task_id]
        if text.strip() == task.notes.strip():
            return

        task.notes = text
        self.save_task(task)
        self._forget_path(task)

    def correct_site_notes(self, host: str, text: str):
        """
        Save the notes about a site that the person has changed, an empty text deletes them.
        """
        if text.strip() == self.sites.find_text(host):
            return

        self.sites.save(host=host, text=text)
        self.mark_changed()
        for task in self.list_tasks():
            if host in self.list_hosts(task):
                self._forget_path(task)

    def _is_task_rewritten(self, run: AiRun) -> bool:
        """
        Check if the person has given the task another text since the start of a run.
        """
        return self.task_by_id[run.task_id].run_prompt != run.entries[0].text

    def _keep_path(self, run: AiRun, agent: Agent, is_new: bool):
        """
        Keep the way of a good run for the next ones, forget one that has led to a failure.
        """
        if self._is_task_rewritten(run):
            return

        task: AiTask = self.task_by_id[run.task_id]
        if run.verdict is Verdict.SUCCESS:
            corrected_at: float = self.corrected_at_by_task_id.get(
                task.task_id,
                0.0,
            )
            is_outdated: bool = corrected_at >= agent.path.started_at
            # Words in the middle of a run are not in the prompt: a repeat must not do them.
            if is_new and not agent.is_led and not is_outdated:
                task.path = agent.path.generate_path(run.run_id)
        elif run.verdict is Verdict.FAILED and run.recalled_count:
            # 'Wrong password' is about the account, three failures in a row are about the way.
            task.path.failure_count += 1
            if agent.path.has_failed or task.path.failure_count == 3:
                task.path = TaskPath()
        self.save_task(task)

    async def _learn(self, run: AiRun, agent: Agent, is_new: bool):
        """
        Check a finished run and keep what the next ones can use.
        """
        if run.status is RunStatus.DONE:
            await agent.judge()
        else:
            run.verdict = Verdict.FAILED
            run.verdict_reason = run.entries[-1].text
            run.is_reason_by_ai = run.entries[-1].kind is EntryKind.RESULT
        self._save_run(run)
        self._keep_path(run=run, agent=agent, is_new=is_new)
        agent.notes = self.task_by_id[run.task_id].notes
        text_by_host: dict[str, str] = {
            host: self.sites.find_text(host)
            for host in run.hosts
        }
        learned: LearnedNotes | None = await agent.learn()
        if not learned:
            return

        task: AiTask = self.task_by_id[run.task_id]
        if task.notes == agent.notes and not self._is_task_rewritten(run):
            task.notes = learned.task
            self.save_task(task)
        for host, text in learned.sites.items():
            if self.sites.find_text(host) == text_by_host[host]:
                self.sites.save(host=host, text=text)

    @staticmethod
    def _keep_exit(run: AiRun, geo: GeoInfo):
        """
        Write into a run which IP the sites see.
        """
        run.exit_ip = geo.ip
        run.exit_place = f'{geo.country_code} {geo.city or ""}'.strip()

    def _describe_browser(self, run: AiRun, session: BrowserSession):
        """
        Write into a run which browser and which exit it has.
        """
        run.browser = f'{session.profile.browser.value} {session.browser_version}'
        if session.proxy_check and session.proxy_check.geo:
            self._keep_exit(run=run, geo=session.proxy_check.geo)

    async def _check_proxy(self, run: AiRun, session: BrowserSession):
        """
        Raise when the proxy of a run takes no connections.
        """
        if not session.plan.proxy:
            return

        try:
            await self.manager.locator.get_exit_ip(session.plan.proxy)

        except GeoLookupError as error:
            # A proxy can refuse the sites that tell an IP and still open the site of the task.
            if error.failure is ExitFailure.DEAD:
                return

            raise AiUnavailableError(
                SILENT_PROXY_TEXT.format(name=run.profile_name, reason=error),
            ) from error

    async def _wait_proxy(self, run: AiRun, session: BrowserSession):
        """
        Give a proxy that has gone silent in the middle of a run some time to come back.
        """
        for _ in range(self.proxy_waits):
            with contextlib.suppress(AiUnavailableError):
                await self._check_proxy(run=run, session=session)
                return

            await asyncio.sleep(self.proxy_pause_s)
        await self._check_proxy(run=run, session=session)

    def _hear_profile(self, event: ProfileEvent):
        """
        Write a new exit IP of a profile into its runs, leave the page of a closed browser.
        """
        if event.status is ProfileStatus.STOPPED:
            self.drivers.forget(event.profile_id)
        watcher: ExitWatcher | None = self.manager.sticky.watcher_by_id.get(
            event.profile_id,
        )
        if not watcher:
            return

        for agent in self.agent_by_run_id.values():
            if agent.run.profile_id == event.profile_id:
                self._keep_exit(run=agent.run, geo=watcher.geo)

    async def _find_asked_names(self, run: AiRun, agent: Agent) -> ResultNames:
        """
        Return the names for what a task asks to write down, one run makes them for the others.
        """
        prompt: str = run.entries[0].text
        async with self.names_lock_by_task_id[run.task_id]:
            result_names: ResultNames = self.task_by_id[run.task_id].result_names
            if result_names.prompt == prompt and result_names.looks is not None:
                return result_names

            try:
                result_names = await agent.name_results()

            except (ModelError, ValueError) as error:
                logger.warning(
                    'Results not named',
                    run_id=run.run_id,
                    error=str(error)[:300],
                )
                return ResultNames()

            task: AiTask = self.task_by_id[run.task_id]
            task.result_names = result_names
            self.save_task(task)

            return result_names

    def _list_passkey_sites(
        self,
        session: BrowserSession,
        logins: Iterable[SiteLogin],
    ) -> list[str]:
        """
        Return the sites where a run signs in with the passkey of its account.
        """
        sites: list[str] = sorted({
            login.site
            for login in logins
            if login.passkeys
        })
        if sites and self.manager.passkeys.is_attached(session):
            return sites

        return []

    def _mark_logins(self, run: AiRun, used_names: set[str]):
        """
        Remember that the profile of a run has used the accounts whose secrets it has typed.
        """
        login_ids: set[str] = {
            login_id
            for name, login_id in run.login_id_by_name.items()
            if name in used_names
        }
        for login_id in login_ids:
            try:
                self.manager.logins.mark_used(
                    login_id=login_id,
                    profile_id=run.profile_id,
                )

            except VAULT_ERRORS as error:
                logger.warning('Use of a login not saved', error=str(error))
                continue

    async def _work(self, run: AiRun, slot: RunSlot, is_continued: bool):
        """
        Run a task in the browser of its profile and keep what it has learned.
        """
        settings: Settings = self.manager.store.settings
        async with (
            self._generate_run_model(run=run, slot=slot) as model,
            self.generate_sms_client() as sms,
        ):
            # A run that has done nothing yet has given its lines back to the lists.
            if not run.has_steps:
                await self._prepare_values(run=run, model=model)
                self.profile_maker.rename(run)
                self._save_run(run)
            await model.wait()
            session: BrowserSession = await self._open_known_browser(
                run=run,
                slot=slot,
            )
            self._describe_browser(run=run, session=session)
            if session.proxy_check and not session.proxy_check.is_ok:
                await self._check_proxy(run=run, session=session)
            login_by_name: dict[str, SiteLogin] = {
                name: self.manager.logins.get_login(login_id)
                for name, login_id in run.login_id_by_name.items()
            }
            password_by_name: dict[str, str] = {
                name: login.password
                for name, login in login_by_name.items()
                if self.logins.is_password(run.source_by_name[name])
            }
            book: ValueBook = ValueBook(
                run.text_by_name | password_by_name,
                secret_names=run.secret_names,
                vault_names=password_by_name,
                open_names=[
                    *self._list_kind_names(run=run, kind=ValueKind.NUMBER),
                    *self._list_kind_names(run=run, kind=ValueKind.CODE),
                ],
                two_factor_names=self._list_kind_names(
                    run=run,
                    kind=ValueKind.TWO_FACTOR,
                ),
            )
            two_factor: TwoFactorValues | None = self._generate_two_factor(
                run=run,
                book=book,
                login_by_name=login_by_name,
            )
            reader: PageReader = await self._open_reader(
                run=run,
                session=session,
                book=book,
            )
            guard: SecretGuard = SecretGuard(
                book=book,
                find_trusted_hosts=lambda: self.task_by_id[run.task_id].trusted_hosts,
                on_trust=partial(self._trust_host, run.task_id),
                site_by_name={
                    name: login.site
                    for name, login in login_by_name.items()
                },
            )
            phone: PhoneLine | None = self._generate_phone_line(run=run, sms=sms, book=book)
            agent: Agent = Agent(
                run=run,
                task=self.task_by_id[run.task_id],
                model=model,
                reader=reader,
                guard=guard,
                phone=phone,
                max_cost_usd=settings.ai_max_cost_usd,
                rules=settings.ai_rules,
                sites=self.sites,
                find_result_names=partial(self._find_result_names, run.task_id),
                run_folder=self.get_run_folder(run),
                slot=slot,
                wait_proxy=partial(self._wait_proxy, run=run, session=session),
                on_change=partial(self._save_run, run),
                two_factor=two_factor,
                passkey_sites=self._list_passkey_sites(
                    session=session,
                    logins=login_by_name.values(),
                ),
            )
            self.agent_by_run_id[run.run_id] = agent
            self.mark_changed()
            files: RunFiles = RunFiles(
                run=run,
                reader=reader,
                downloads=session.downloads,
                folder=self.get_files_folder(run),
                on_change=partial(self._save_run, run),
                is_page_taken=lambda: agent.actions.is_page_taken,
            )
            reader.attach()
            session.login_ids_by_run_id[run.run_id] = set(
                run.login_id_by_name.values(),
            )
            model.paused_s = 0.0
            agent.started_at = monotonic()
            try:
                await files.attach()
                asked: ResultNames = await self._find_asked_names(
                    run=run,
                    agent=agent,
                )
                agent.asked_names = asked.names
                agent.looks = asked.looks or []
                run.is_opening = False
                await agent.work()
                await files.wait()

            finally:
                run.duration_s = agent.worked_s
                run.is_page_taken = False
                files.detach()
                await self.drivers.cut(run.profile_id)
                reader.detach()
                del self.agent_by_run_id[run.run_id]
                session.login_ids_by_run_id.pop(run.run_id, None)
                self._mark_logins(
                    run=run,
                    used_names=agent.actions.used_secrets,
                )
                if phone:
                    await phone.give_back()
                await reader.mouse.leave()

            await self._learn(run=run, agent=agent, is_new=not is_continued)

    def _forget_unused_values(self, run: AiRun):
        """
        Leave only the typed values and those of an earlier try in a run that has done nothing.
        """
        run.text_by_name = {
            name: text
            for name, text in run.text_by_name.items()
            if name in run.kept_names
            or run.source_by_name.get(name, ValueSource()).kind is ValueKind.OWN
        }
        run.login_id_by_name = {}

    def _give_back_values(self, run: AiRun):
        """
        Give the lines that a run without steps has taken back to their lists.
        """
        self._forget_unused_values(run)
        self.profile_maker.rename(run)
        # The site can know the email of an earlier try already.
        kept_lists: set[str] = {
            run.source_by_name[name].list_name
            for name in run.kept_names
        }
        for list_name in run.line_by_list.keys() - kept_lists:
            self.lists.put_back(
                list_name=list_name,
                line=run.line_by_list.pop(list_name),
            )
        self._save_run(run)

    def _fail(self, run: AiRun, status: RunStatus, text: str):
        """
        Write why a run has ended without a result.
        """
        if self.manager.is_deleted(run.profile_id):
            status = RunStatus.STOPPED
            text = DELETED_PROFILE_TEXT
        # The work has ended before, only its check or its notes are missing.
        if run.status in (RunStatus.DONE, RunStatus.FAILED):
            run.verdict = run.verdict or Verdict.UNCLEAR
            run.verdict_reason = run.verdict_reason or f'Not checked: {text}'
            return

        run.status = status
        run.entries.append(
            RunEntry(kind=EntryKind.NOTE, text=text, at_s=run.duration_s),
        )
        run.verdict_reason = text
        # The last step can have done its work on the site before the error.
        if run.has_steps:
            run.verdict = Verdict.UNCLEAR
            return

        # A run that was stopped in the queue is no failure.
        run.verdict = None if status is RunStatus.STOPPED else Verdict.FAILED
        self._give_back_values(run)

    def _write_stop(self, run: AiRun):
        """
        Write that the person has stopped a run, or that the end of the app has broken it off.
        """
        run.is_broken_off = self.is_closing and run.status in ACTIVE_STATUSES
        self._fail(
            run=run,
            status=RunStatus.STOPPED,
            text=BROKEN_OFF_TEXT if run.is_broken_off else 'Stopped',
        )

    @staticmethod
    def _generate_error_text(run: AiRun, error: Exception) -> str:
        """
        Generate why a run has ended: 'The browser of Shop DE was closed'.
        """
        if CLOSED_BROWSER_TEXT in str(error):
            return f'The browser of {run.profile_name} was closed'

        return str(error).splitlines()[0]

    def _count_left_windows(self) -> int:
        """
        Count the browsers that ended runs have left open.
        """
        count: int = 0
        for run in self.run_by_id.values():
            session: BrowserSession | None = self.manager.get_session(
                run.profile_id,
            )
            count += bool(
                session
                and session.run_id == run.run_id
                and not self.is_busy(run),
            )

        return count

    def _is_browser_closed(self, run: AiRun) -> bool:
        """
        Check if an ended run closes a browser, only the one that it has opened itself.
        """
        session: BrowserSession | None = self.manager.get_session(run.profile_id)
        if not session or session.run_id != run.run_id:
            return False

        if session.plan.headless:
            # 'Leave it open' is about windows: nobody sees a browser without one.
            return True

        # A tab of the person keeps the window open.
        if session.list_tabs():
            return False

        if run.after_run is not AfterRun.KEEP_UNSUCCESSFUL:
            return run.after_run is AfterRun.CLOSE

        if run.verdict is Verdict.SUCCESS:
            return True

        # A site that lets none of 100 profiles in would leave 100 windows.
        left_count: int = self._count_left_windows()

        return left_count >= self.max_left_windows

    def _explain_closed_window(self, run: AiRun, session: BrowserSession):
        """
        Write into an unsuccessful run why its window does not stay as the person has chosen.
        """
        is_usually_left: bool = (
            run.after_run is AfterRun.KEEP_UNSUCCESSFUL
            and run.verdict is not Verdict.SUCCESS
        )
        if is_usually_left and not session.plan.headless:
            # The last line of a run says why it has ended: 'The AI did the same 6 times and nothing
            # on the page changed'.
            run.entries.insert(
                -1,
                RunEntry(
                    kind=EntryKind.NOTE,
                    text=MANY_WINDOWS_TEXT,
                    at_s=run.duration_s,
                ),
            )
            self._save_run(run)

    async def _end_job(self, run: AiRun, slot: RunSlot):
        """
        Close a browser that an ended run has started and give its place to the next one.
        """
        session: BrowserSession | None = self.manager.get_session(
            run.profile_id,
        )
        try:
            if self._is_browser_closed(run):
                await self.manager.stop(run.profile_id)
                self._explain_closed_window(run=run, session=session)

        finally:
            slot.leave()
            self._drop_unused_pauses()

    async def _run_job(
        self,
        run: AiRun,
        limit: int,
        is_continued: bool,
        start_delay_s: float,
    ):
        """
        Run a task once it has a place, then close a browser that it has started.
        """
        slot: RunSlot = self.queue.join(
            run=run,
            limit=limit,
            is_continued=is_continued,
        )
        try:
            await slot.acquire()
            run.is_opening = True
            self.mark_changed()
            await asyncio.sleep(start_delay_s)
            await self._work(run=run, slot=slot, is_continued=is_continued)

        except asyncio.CancelledError:
            self._write_stop(run)
            raise

        except (ProfileStartCancelledError, RefusedError) as error:
            self._fail(run=run, status=RunStatus.STOPPED, text=str(error))

        except (
            ActionError,
            AiUnavailableError,
            LoginVaultError,
            ModelError,
            ProfileAlreadyRunningError,
            ProfileNotFoundError,
            ValueListError,
            *LAUNCH_ERRORS,
        ) as error:
            self._fail(
                run=run,
                status=RunStatus.FAILED,
                text=self._generate_error_text(run=run, error=error),
            )

        except Exception as error:
            logger.exception('Task failed', profile=run.profile_name)
            self._fail(run=run, status=RunStatus.FAILED, text=type(error).__name__)

        finally:
            try:
                self._save_run(run)

            finally:
                await self._end_job(run=run, slot=slot)

    def _start_job(
        self,
        run: AiRun,
        limit: int,
        is_continued: bool,
        start_delay_s: float,
    ) -> asyncio.Task[None]:
        """
        Start the work on a run in the background.
        """
        run.status = RunStatus.WAITING
        run.is_opening = False
        run.is_broken_off = False
        job: asyncio.Task[None] = asyncio.create_task(
            self._run_job(
                run=run,
                limit=limit,
                is_continued=is_continued,
                start_delay_s=start_delay_s,
            ),
        )
        self.job_by_run_id[run.run_id] = job
        job.add_done_callback(lambda _job: self.mark_changed())
        # Trap: a full disk raises '[Errno 28] No space left on device' here, and a run without its
        # job would wait for ever.
        self._save_run(run)

        return job

    def _raise_if_no_number(self, task: AiTask, name: str):
        """
        Check that 5sim can send a number and its codes.
        """
        kinds: set[ValueKind] = {
            task.source_by_name.get(other, ValueSource()).kind
            for other in ValueBook.list_names(task.prompt)
        }
        if ValueKind.NUMBER not in kinds:
            raise AiUnavailableError(
                f'{{{name}}} is a code from 5sim: take the phone number from 5sim too',
            )

        if not task.number.is_complete:
            raise AiUnavailableError(f'{{{name}}}: choose a number at 5sim first')

        if not self.manager.store.settings.five_sim_key:
            raise AiUnavailableError(f'{{{name}}}: add the key of your 5sim account first')

    def _raise_if_no_login(self, task: AiTask, row_ids: list[str]):
        """
        Check that every row of a task gets the accounts that its values need.
        """
        sources: dict[str, ValueSource] = self.logins.list_sources(
            prompt=task.prompt,
            source_by_name=task.source_by_name,
        )
        if not sources:
            return

        taken_ids: set[str] = set()
        for row_id in row_ids:
            try:
                login_by_name: dict[str, SiteLogin] = self.logins.pick(
                    sources=sources,
                    profile=self.manager.store.profile_by_id.get(row_id),
                    taken_ids=taken_ids,
                )

            except VAULT_ERRORS as error:
                raise AiUnavailableError(str(error)) from error

            taken_ids |= {login.login_id for login in login_by_name.values()}

    def _raise_if_empty(self, task: AiTask, name: str, row_ids: list[str]):
        """
        Check that every row has a value for a name.
        """
        source: ValueSource = task.source_by_name.get(name, ValueSource())
        if source.has_list:
            if not source.list_name:
                raise AiUnavailableError(f'Choose a list for {{{name}}}')

            problem: str | None = self.lists.find_problem(source.list_name)
            if problem:
                raise AiUnavailableError(problem)

            count: int = self.count_usable_lines(task=task, list_name=source.list_name)
            if count < len(row_ids):
                raise AiUnavailableError(
                    f'{{{name}}}: the list {source.list_name} has {count} fitting lines for '
                    f'{len(row_ids)} runs',
                )

            return

        if source.kind in (ValueKind.NUMBER, ValueKind.CODE):
            self._raise_if_no_number(task=task, name=name)
        if source.kind is not ValueKind.OWN:
            return

        if name in ValueBook.list_old_found(task):
            raise AiUnavailableError(
                f'{{{name}}} has no value: open the task and save it, then the AI finds it',
            )

        empty_count: int = sum(
            not task.get_typed_text(row_id=row_id, name=name)
            for row_id in row_ids
        )
        if empty_count:
            place: str = f' in {empty_count} of {len(row_ids)} runs' if len(row_ids) > 1 else ''
            raise AiUnavailableError(f'{{{name}}} has no value{place}')

    def raise_if_unready(self, task: AiTask, row_ids: list[str]):
        """
        Check that a task has a model, the profiles and the values of the rows.
        """
        self._raise_if_no_access(
            source=self._get_source(task.source_id),
            model=task.model,
        )
        if not task.prompt.strip():
            raise AiUnavailableError('Write what to do first')

        if not row_ids:
            raise AiUnavailableError('Choose a profile first')

        if task.uses_new_profiles:
            try:
                self.profile_maker.pick_proxies(
                    task.new_profiles.model_copy(update={'count': len(row_ids)}),
                )

            except NewProfilesError as error:
                raise AiUnavailableError(str(error)) from error

            problem: str | None = self.profile_maker.find_name_problem(task)
            if problem:
                raise AiUnavailableError(problem)

        elif not self.manager.store.profile_by_id.keys() >= set(row_ids):
            raise AiUnavailableError('A profile of this task is deleted: choose the profiles again')

        for name in ValueBook.list_names(task.prompt):
            self._raise_if_empty(task=task, name=name, row_ids=row_ids)
        self._raise_if_no_login(task=task, row_ids=row_ids)

    def find_refusal(self, task: AiTask) -> str:
        """
        Find why a task cannot start now, empty when it can.
        """
        try:
            self.raise_if_unready(task=task, row_ids=task.row_ids)

        except AiUnavailableError as error:
            return str(error)

        return ''

    def list_browsers(self, task: AiTask, row_ids: list[str]) -> list[BrowserKind]:
        """
        Return the browsers that rows of a task start.
        """
        if task.uses_new_profiles:
            return [task.new_profiles.browser]

        return sorted({
            self.manager.store.get_profile(profile_id).browser
            for profile_id in row_ids
        })

    def _raise_if_no_browser(self, task: AiTask, row_ids: list[str]):
        """
        Check that the browsers of the rows are on this computer.
        """
        setup: ChromeSetup = ChromeSetup(self.manager.store.settings)
        for browser in self.list_browsers(task=task, row_ids=row_ids):
            problem: str | None = setup.check_browser(browser)
            if problem:
                raise AiUnavailableError(problem)

    @staticmethod
    def _list_typed_values(task: AiTask, row_id: str) -> dict[str, str]:
        """
        Return the values that the person has typed for a row.
        """
        return {
            name: task.get_typed_text(row_id=row_id, name=name)
            for name in ValueBook.list_names(task.prompt)
            if task.source_by_name.get(name, ValueSource()).kind is ValueKind.OWN
        }

    def save_form(self, task: AiTask):
        """
        Save what the person has changed in a task, runs can have changed its notes meanwhile.
        """
        saved: AiTask | None = self.task_by_id.get(task.task_id)
        learned: dict[str, object] = {}
        if saved:
            learned = {
                name: getattr(saved, name)
                for name in LEARNED_TASK_FIELDS
            }
        changed: AiTask = task.model_copy(update=learned, deep=True)
        if not saved or changed.plan != saved.plan:
            changed.planned = PlannedStart(
                next_at=changed.plan.find_next(utc_now()),
            )
        if changed != saved:
            self.save_task(changed)

    def switch_plan(self, task_id: str, is_on: bool):
        """
        Turn the schedule of a task on or off.
        """
        task: AiTask = self.task_by_id[task_id]
        plan: StartPlan = task.plan.switch(is_on=is_on)
        self.save_form(task.model_copy(update={'plan': plan}))

    def list_left_rows(self, task: AiTask) -> list[str]:
        """
        Return the rows of a task without those of deleted profiles.
        """
        if task.uses_new_profiles:
            return task.row_ids

        return [
            profile_id
            for profile_id in task.profile_ids
            if profile_id in self.manager.store.profile_by_id
        ]

    def list_waiting_rows(self, run: AiRun) -> list[str]:
        """
        Return the rows that wait for a run and are still in its task.
        """
        # A task with a broken 'task.json' is not loaded, its runs are.
        if not run.waiting_row_ids or run.task_id not in self.task_by_id:
            return []

        if not self.is_last_try(run):
            return []

        left_ids: list[str] = self.list_left_rows(self.task_by_id[run.task_id])

        return [row_id for row_id in run.waiting_row_ids if row_id in left_ids]

    def _forget_waiting(self, task_id: str, row_ids: list[str]):
        """
        Take rows that start now away from the earlier runs that they waited for.
        """
        for run in self.list_runs(task_id):
            left_ids: list[str] = [
                row_id
                for row_id in run.waiting_row_ids
                if row_id not in row_ids
            ]
            if left_ids != run.waiting_row_ids:
                run.waiting_row_ids = left_ids
                self._save_run(run)

    def _choose_start_delay(self, is_first: bool) -> float:
        """
        Choose how long a run waits after the one before it, the first one starts at once.
        """
        return 0.0 if is_first else random.uniform(0.5, self.max_start_delay_s)

    def _save_start(self, task: AiTask, is_from_script: bool) -> AiTask:
        """
        Save a task that starts now, a script leaves the form and the schedule of the person alone.
        """
        if not is_from_script or task.task_id not in self.task_by_id:
            self.save_form(task)
        saved: AiTask = self.task_by_id[task.task_id]
        saved.used_at = utc_now()
        if not is_from_script:
            saved.planned = PlannedStart(next_at=saved.planned.next_at)
        self.save_task(saved)
        if is_from_script:
            return task.model_copy(update={'used_at': saved.used_at})

        return saved

    async def start(
        self,
        task: AiTask,
        row_ids: list[str] | None = None,
        waiting_row_ids: Sequence[str] = (),
        batch_id: str = '',
        is_from_script: bool = False,
        is_planned: bool = False,
    ) -> list[AiRun]:
        """
        Start all rows of a task or some of them, a few runs at once.
        """
        started_ids: list[str] = task.row_ids if row_ids is None else row_ids
        self.raise_if_unready(task=task, row_ids=started_ids)
        self._raise_if_no_browser(task=task, row_ids=started_ids)
        profile_ids: list[str] = started_ids
        if task.uses_new_profiles:
            profile_ids = await self.profile_maker.make(
                task.new_profiles.model_copy(update={'count': len(started_ids)}),
            )
        task = self._save_start(task=task, is_from_script=is_from_script)
        self._forget_waiting(
            task_id=task.task_id,
            row_ids=[*started_ids, *waiting_row_ids],
        )
        batch_id = batch_id or generate_short_id()
        runs: list[AiRun] = []
        for row_id, profile_id in zip(started_ids, profile_ids, strict=True):
            run: AiRun = AiRun(
                task_id=task.task_id,
                profile_id=profile_id,
                profile_name=self.manager.store.get_profile(profile_id).name,
                name_template=task.new_profiles.name if task.uses_new_profiles else '',
                row_id=row_id,
                batch_id=batch_id,
                waiting_row_ids=list(waiting_row_ids),
                is_from_script=is_from_script,
                is_planned=is_planned,
                is_headless=task.is_headless,
                after_run=task.after_run,
                start_limit_usd=task.start_limit_usd,
                source_id=task.source_id,
                source_name=self._get_source(task.source_id).name,
                model=task.model,
                source_by_name=task.source_by_name,
                number=task.number,
                text_by_name=self._list_typed_values(task=task, row_id=row_id),
                entries=[
                    RunEntry(
                        kind=EntryKind.PERSON,
                        text=task.run_prompt,
                        at_s=0.0,
                    ),
                ],
                # The clock of Windows stands still for 16 ms at a time in Python 3.11.
                created_at=task.used_at + timedelta(microseconds=len(runs)),
            )
            self.profile_maker.rename(run)
            self._start_job(
                run=run,
                limit=task.parallel,
                is_continued=False,
                start_delay_s=self._choose_start_delay(is_first=not runs),
            )
            runs.append(run)

        return runs

    def can_try_again(self, run: AiRun) -> bool:
        """
        Check if a run has ended without a success and its profile is still there.
        """
        return (
            run.task_id in self.task_by_id
            and run.profile_id in self.manager.store.profile_by_id
            and run.verdict is not Verdict.SUCCESS
            and not self.is_busy(run)
            and self.is_last_try(run)
        )

    def _raise_if_deleted(self, run: AiRun):
        """
        Check that the profile of an ended run is still there.
        """
        if run.profile_id not in self.manager.store.profile_by_id:
            raise AiUnavailableError(
                f'The profile {run.profile_name} is deleted: start the task in another one',
            )

    def plan_next_try(self, run: AiRun) -> NextTry:
        """
        Return what another try of a run begins with.
        """
        self._raise_if_deleted(run)
        if self.is_busy(run) or not self.is_last_try(run):
            raise AiUnavailableError('This run has another try already')

        return NextTry(
            run=run,
            task=self.task_by_id[run.task_id],
            profile=self.manager.store.get_profile(run.profile_id),
        )

    def _raise_if_no_next_try(self, run: AiRun, task: AiTask):
        """
        Check that another try gets all that the earlier one has not left.
        """
        asked_task: AiTask = task.model_copy(
            update={
                'prompt': run.entries[0].text,
                'source_by_name': run.source_by_name,
                'number': run.number,
            },
        )
        row_ids: list[str] = [run.profile_id]
        for name in ValueBook.list_names(asked_task.prompt):
            if name in run.text_by_name or name in run.kept_names:
                continue

            self._raise_if_empty(
                task=asked_task,
                name=name,
                row_ids=row_ids,
            )
        self._raise_if_no_login(task=asked_task, row_ids=row_ids)
        setup: ChromeSetup = ChromeSetup(self.manager.store.settings)
        profile: Profile = self.manager.store.get_profile(run.profile_id)
        problem: str | None = setup.check_browser(profile.browser)
        if problem:
            raise AiUnavailableError(problem)

    def _keep_changed_texts(self, run: AiRun, text_by_name: dict[str, str]):
        """
        Write the texts that the person has changed for another try into the task.
        """
        task: AiTask = self.task_by_id[run.task_id].model_copy(deep=True)
        row_id: str = run.row_id if task.uses_new_profiles else run.profile_id
        for name, text in text_by_name.items():
            source: ValueSource = task.source_by_name.get(name, ValueSource())
            if text and source.kind is ValueKind.OWN:
                task.set_typed_text(row_id=row_id, name=name, text=text)
        self.save_form(task)

    def try_again(
        self,
        run: AiRun,
        text_by_name: dict[str, str] | None = None,
        start_delay_s: float = 0.0,
    ) -> AiRun:
        """
        Start another try of an ended run in its place, with the texts that the person has changed.
        """
        next_try: NextTry = self.plan_next_try(run)
        source: AiSource = self._get_source(next_try.origin.source_id)
        self._raise_if_no_access(source=source, model=next_try.origin.model)
        next_run: AiRun = next_try.generate(
            ai_source=source,
            text_by_name=text_by_name or {},
        )
        self._raise_if_no_next_try(run=next_run, task=next_try.task)
        if text_by_name and not run.is_from_script:
            self._keep_changed_texts(run=run, text_by_name=text_by_name)
        self._start_job(
            run=next_run,
            limit=next_try.task.parallel,
            is_continued=False,
            start_delay_s=start_delay_s,
        )

        return next_run

    def try_all_again(self, runs: list[AiRun]) -> list[str]:
        """
        Start another try of several runs and return why some of them do not start.
        """
        problems: list[str] = []
        for run in runs:
            is_first: bool = run is runs[0]
            start_delay_s: float = self._choose_start_delay(is_first=is_first)
            try:
                self.try_again(run=run, start_delay_s=start_delay_s)

            except AiUnavailableError as error:
                problems.append(f'{run.profile_name}: {error}')

        return problems

    async def start_waiting(self, run: AiRun) -> list[AiRun]:
        """
        Start the rows that wait for a run, together with it they are one start.
        """
        return await self.start(
            task=self.task_by_id[run.task_id],
            row_ids=self.list_waiting_rows(run),
            batch_id=run.batch_id,
        )

    def say(
        self,
        run: AiRun,
        text: str,
        source_id: str,
        model: str,
        start_delay_s: float = 0.0,
    ):
        """
        Answer a question of a run, add words to a working one or go on with an ended one.
        """
        agent: Agent | None = self.agent_by_run_id.get(run.run_id)
        answer: asyncio.Future[str] | None = self.start_answer_by_run_id.get(
            run.run_id,
        )
        if agent and agent.answer:
            answer = agent.answer
        if answer:
            # A double click on 'Yes' sends both before the run takes the first one.
            if not answer.done():
                answer.set_result(text)
            return

        if agent and run.status in ACTIVE_STATUSES:
            agent.hear(text)
            return

        self._raise_if_deleted(run)
        if not self.is_last_try(run):
            raise AiUnavailableError('This run has another try already')

        if self.is_busy(run):
            raise AiUnavailableError('This run ends just now: wait for its check or stop it first')

        source: AiSource = self._get_source(source_id)
        run.source_id = source.source_id
        run.source_name = source.name
        run.model = model
        run.verdict = None
        run.verdict_reason = ''
        run.is_reason_by_ai = False
        run.is_verdict_by_person = False
        run.is_planned = False
        run.entries.append(
            RunEntry(kind=EntryKind.PERSON, text=text, at_s=run.duration_s),
        )
        task: AiTask = self.task_by_id[run.task_id]
        if not run.is_from_script:
            run.is_headless = task.is_headless
            run.after_run = task.after_run
        self._start_job(
            run=run,
            limit=task.parallel,
            is_continued=True,
            start_delay_s=start_delay_s,
        )

    def answer(self, run: AiRun, question: RunEntry, text: str):
        """
        Answer a question with its button, one that the run does not ask now takes no answer.
        """
        if run.status is RunStatus.ASKING and run.entries[-1] is question:
            self.say(
                run=run,
                text=text,
                source_id=run.source_id,
                model=run.model,
            )

    def list_broken_off(self) -> list[AiRun]:
        """
        Return the runs that the end of the app has broken off, the oldest first.
        """
        return sorted(
            (
                run
                for run in self.run_by_id.values()
                if run.is_broken_off and run.task_id in self.task_by_id
            ),
            key=lambda run: run.created_at,
        )

    def go_on(self, runs: list[AiRun]) -> list[str]:
        """
        Go on with ended runs, as many at once as their tasks say, and return why some do not.
        """
        problems: list[str] = []
        for run in runs:
            start_delay_s: float = self._choose_start_delay(
                is_first=run is runs[0],
            )
            try:
                self.say(
                    run=run,
                    text='Go on',
                    source_id=run.source_id,
                    model=run.model,
                    start_delay_s=start_delay_s,
                )

            except AiUnavailableError as error:
                problems.append(str(error))

        return problems

    def leave(self, runs: list[AiRun]):
        """
        Leave broken off runs as they have ended.
        """
        for run in runs:
            run.is_broken_off = False
            if run.has_steps:
                self._save_run(run)
            else:
                self._give_back_values(run)

    def _finish_stop(self, run: AiRun, _job: asyncio.Task[None]):
        """
        Write the end of a job that was stopped before its first step.
        """
        self.stopping_ids.discard(run.run_id)
        if run.status in ACTIVE_STATUSES:
            self._write_stop(run)
            self._save_run(run)

    def _cancel(self, run: AiRun) -> asyncio.Task[None] | None:
        """
        Break off the job of a run and return it, None when it has ended.
        """
        job: asyncio.Task[None] | None = self.job_by_run_id.get(run.run_id)
        if not job or job.done():
            return None

        # Trap: a second click on Stop must not break off the closing of the browser.
        if run.run_id not in self.stopping_ids:
            self.stopping_ids.add(run.run_id)
            job.add_done_callback(partial(self._finish_stop, run))
            job.cancel()

        return job

    async def stop(self, run: AiRun):
        """
        Stop a run and wait until it has ended.
        """
        job: asyncio.Task[None] | None = self._cancel(run)
        if job:
            await asyncio.wait([job])

    def stop_deleted(self):
        """
        Stop the runs in deleted profiles, those that the end of the app broke off are left.
        """
        deleted_runs: list[AiRun] = [
            run
            for run in self.run_by_id.values()
            if run.profile_id not in self.manager.store.profile_by_id
        ]
        broken_runs: list[AiRun] = [
            run
            for run in deleted_runs
            if run.is_broken_off
        ]
        # Trap: a run that works in another app with this folder has 'is_broken_off' here too.
        if broken_runs and self.manager.store.is_first_app():
            self.leave(broken_runs)
        for run in deleted_runs:
            if run.status in ACTIVE_STATUSES:
                self._cancel(run)

    async def stop_all(self):
        """
        Break off every run before the app ends.
        """
        self.is_closing = True
        await asyncio.gather(*(self.stop(run) for run in list(self.run_by_id.values())))

    async def stop_batch(self, run: AiRun):
        """
        Stop all runs that were started together with a run.
        """
        await asyncio.gather(*(self.stop(other) for other in self.list_batch(run)))

    def _forget_run(self, run: AiRun):
        """
        Forget a run, its number that is still open waits here until 5sim answers.
        """
        self.run_by_id.pop(run.run_id, None)
        if run.open_order_ids:
            self.deleted_run_by_id[run.run_id] = run

    async def _put_away(
        self,
        task: AiTask,
        runs: list[AiRun],
        has_task: bool,
        is_forever: bool,
    ) -> str | None:
        """
        Move the files of a task or of its runs into the trash, None when they are gone for good.
        """
        try:
            trash_id: str = await asyncio.to_thread(
                self.trash.put,
                task=task,
                runs=runs,
                has_task=has_task,
            )

        except FileNotFoundError:
            return None

        except OSError:
            if has_task:
                self.task_by_id[task.task_id] = task
            for run in runs:
                self._remember_run(run)
            self.mark_changed()
            raise

        if not is_forever:
            return trash_id

        await asyncio.to_thread(self.trash.remove, trash_id)

        return None

    async def delete_runs(
        self,
        runs: Sequence[AiRun],
        is_forever: bool = False,
    ) -> list[str]:
        """
        Stop runs and move them into the trash, the tasks and the experience stay.
        """
        await asyncio.gather(*(self.stop(run) for run in runs))
        # A second click on 'Delete' or another tab was faster.
        known_runs: list[AiRun] = [
            run
            for run in runs
            if run.run_id in self.run_by_id
        ]
        tasks: dict[str, AiTask] = {
            run.task_id: self.task_by_id[run.task_id]
            for run in known_runs
        }
        for run in known_runs:
            self._forget_run(run)
        self.mark_changed()
        trash_ids: list[str | None] = [
            await self._put_away(
                task=task,
                runs=[run for run in known_runs if run.task_id == task_id],
                has_task=False,
                is_forever=is_forever,
            )
            for task_id, task in tasks.items()
        ]

        return [trash_id for trash_id in trash_ids if trash_id]

    def measure_runs(self, runs: list[AiRun]) -> int:
        """
        Return how many bytes the screenshots and the other files of runs take on the disk.
        """
        size_bytes: int = 0
        for run in runs:
            for path in self.get_run_folder(run).rglob('*'):
                # A run that works now replaces its files: '.tmp-ccpswohk' becomes 'run.json'.
                with contextlib.suppress(FileNotFoundError):
                    size_bytes += path.stat().st_size

        return size_bytes

    async def delete_task(
        self,
        task_id: str,
        is_forever: bool = False,
    ) -> str | None:
        """
        Stop the runs of a task and move it with them into the trash, return its id there.
        """
        runs: list[AiRun] = self.list_runs(task_id)
        for run in runs:
            await self.stop(run)
            self._forget_run(run)
        task: AiTask | None = self.task_by_id.pop(task_id, None)
        self.mark_changed()
        if not task:
            return None

        return await self._put_away(
            task=task,
            runs=runs,
            has_task=True,
            is_forever=is_forever,
        )

    async def restore_deleted(self, trash_id: str) -> TrashedTask:
        """
        Take a deleted task with its runs or deleted runs back.
        """
        trashed: TrashedTask = await asyncio.to_thread(self.trash.get, trash_id)
        task_id: str = trashed.task_id
        if not trashed.has_task and task_id not in self.task_by_id:
            deleted_task: TrashedTask | None = await asyncio.to_thread(
                self.trash.find_task,
                task_id,
            )
            if deleted_task:
                await self.restore_deleted(deleted_task.trash_id)
        is_new: bool = task_id not in self.task_by_id
        await asyncio.to_thread(self.trash.restore, trash_id)
        self._load(task_id)
        task: AiTask | None = self.task_by_id.get(task_id)
        if task and is_new:
            if not trashed.has_task:
                task.plan = StartPlan()
            task.planned = PlannedStart(next_at=task.plan.find_next(utc_now()))
            self.save_task(task)
        self.mark_changed()

        return trashed

    async def trash_worker(self):
        """
        Delete the tasks, runs and lists for good whose days in the trash are over.
        """
        while not self.is_closing:
            try:
                count: int = await asyncio.to_thread(self.trash.clean)
                count += await asyncio.to_thread(self.list_trash.clean)
                if count:
                    logger.info('Old deleted tasks are gone for good', count=count)

            except Exception:
                logger.exception('Failed to clean the trash of tasks')

            await asyncio.sleep(self.trash_interval_s)

    async def fetch_models(self, source: AiSource) -> list[ModelInfo]:
        """
        Fetch the models of a connected AI, once until it changes.
        """
        access: tuple[str, str] = (source.url, source.key)
        if not self.models_by_access.get(access):
            self.models_by_access[access] = await self.catalog.fetch(
                url=source.url,
                key=source.key,
            )

        return self.models_by_access[access]

    async def check_model(self, source: AiSource, model: str) -> ModelCheck:
        """
        Give a model a small task.
        """
        async with self.generate_model(source, model=model) as client:
            return await ModelExam(client).run()

    def read_talk(self, run: AiRun) -> list[TalkEntry]:
        """
        Read the talk of a run with the model.
        """
        path: Path = self.get_run_folder(run) / TALK_FILE
        if not path.is_file():
            return []

        talk: list[TalkEntry] = []
        # Trap: splitlines() cuts at a U+2028 in the text of a page too, bytes only at '\n'.
        for line in path.read_bytes().splitlines():
            try:
                talk.append(TalkEntry.model_validate_json(line))

            except ValidationError:
                # A process killed in the middle of a write leaves half a line.
                logger.warning('Line of a talk not read', run_id=run.run_id)
                continue

        return talk

    async def fetch_sms_balance(self) -> float:
        """
        Fetch the money on the account of 5sim.
        """
        async with self.generate_sms_client() as sms:
            return await sms.fetch_balance()
