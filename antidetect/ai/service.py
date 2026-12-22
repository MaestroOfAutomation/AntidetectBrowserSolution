import asyncio
import json
import random
import shutil
from collections import Counter
from functools import partial
from pathlib import Path
from time import monotonic

from loguru import logger
from patchright.async_api import BrowserContext, Page
from pydantic import ValidationError

from antidetect.ai.actions import ActionError
from antidetect.ai.agent import Agent, RunSlot
from antidetect.ai.catalog import ModelCatalog, ModelExam
from antidetect.ai.constants import (
    ACTIVE_STATUSES,
    AI_DIR,
    AI_LISTS_DIR,
    RUN_FILE,
    SECRET_ANSWERS,
    SITES_FILE,
    TALK_FILE,
    TASK_FILE,
)
from antidetect.ai.five_sim import FiveSimClient, FiveSimError, FiveSimSilentError
from antidetect.ai.model import ModelClient, ModelError
from antidetect.ai.page_reader import PageReader
from antidetect.ai.phone_line import PhoneLine
from antidetect.ai.profile_maker import NewProfilesError, ProfileMaker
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
    RentedNumber,
    RunEntry,
    RunStatus,
    TalkEntry,
    TaskPath,
    ValueKind,
    ValueSource,
    Verdict,
)
from antidetect.ai.value_book import ValueBook
from antidetect.ai.value_lists import ValueListError, ValueLists
from antidetect.ai.value_maker import PasswordMaker, ValueMaker
from antidetect.browser import ChromeSetup
from antidetect.constants import NEW_PROFILE_ID
from antidetect.humanize import attach_humanize
from antidetect.launcher import LAUNCH_ERRORS, BrowserSession
from antidetect.manager import ProfileManager
from antidetect.structures import (
    AiSource,
    GeoInfo,
    Profile,
    Settings,
    generate_short_id,
    utc_now,
)


class AiUnavailableError(RuntimeError):
    """
    A task cannot start: no model, no values, or the profile is busy.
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
        self.agent_by_run_id: dict[str, Agent] = {}
        self.job_by_run_id: dict[str, asyncio.Task[None]] = {}
        self.stopping_ids: set[str] = set()
        self.catalog: ModelCatalog = ModelCatalog()
        self.profile_maker: ProfileMaker = ProfileMaker(manager)
        self.models_by_access: dict[tuple[str, str], list[ModelInfo]] = {}
        self.lists: ValueLists = ValueLists(self.folder / AI_LISTS_DIR)
        self.sites: SiteBook = SiteBook(self.folder / SITES_FILE)
        self.version: int = 0
        self.max_start_delay_s: float = 4.0
        self._load()

    def mark_changed(self):
        """
        Make the open tabs of the GUI redraw the runs.
        """
        self.version += 1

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

    def _load(self):
        """
        Load the tasks and their runs, a broken file is left out.
        """
        for path in sorted(self.folder.glob(f'*/{TASK_FILE}')):
            try:
                task: AiTask = AiTask.model_validate_json(path.read_text(encoding='utf-8'))

            except (OSError, ValidationError):
                logger.exception('Task not loaded', path=str(path))
                continue

            self.task_by_id[task.task_id] = task
        for path in sorted(self.folder.glob(f'*/*/{RUN_FILE}')):
            try:
                run: AiRun = AiRun.model_validate_json(path.read_text(encoding='utf-8'))

            except (OSError, ValidationError):
                logger.exception('Run not loaded', path=str(path))
                continue

            # The app was closed or killed in the middle of the run.
            if run.status in ACTIVE_STATUSES:
                run.status = RunStatus.STOPPED
            if not run.verdict and run.has_steps:
                run.verdict = Verdict.UNCLEAR
                run.verdict_reason = 'The app was closed before the run ended'
            self.run_by_id[run.run_id] = run

    def save_task(self, task: AiTask):
        """
        Save a new or changed task.
        """
        self.task_by_id[task.task_id] = task
        self.manager.store.write_atomic(
            path=self._get_task_folder(task.task_id) / TASK_FILE,
            text=json.dumps(task.model_dump(mode='json'), ensure_ascii=False, indent=2),
        )
        self.mark_changed()

    def _save_run(self, run: AiRun):
        """
        Save a run with all its lines.
        """
        self.run_by_id[run.run_id] = run
        # Screenshots and the talk hold addresses and phones: other users of the computer see none.
        self.get_run_folder(run).mkdir(mode=0o700, parents=True, exist_ok=True)
        self.manager.store.write_atomic(
            path=self.get_run_folder(run) / RUN_FILE,
            text=json.dumps(run.model_dump(mode='json'), ensure_ascii=False, indent=2),
        )
        self.mark_changed()

    def _list_kind_names(self, run: AiRun, kind: ValueKind) -> list[str]:
        """
        Return the values of a run that come from one place.
        """
        # A task with a broken file is not loaded, its runs are.
        if run.task_id not in self.task_by_id:
            return []

        source_by_name: dict[str, ValueSource] = self.task_by_id[run.task_id].source_by_name

        return [
            name
            for name in ValueBook.list_names(run.entries[0].text)
            if source_by_name.get(name, ValueSource()).kind is kind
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

    async def close_left_numbers(self):
        """
        Close the numbers that runs before this start of the app have left open.
        """
        runs: list[AiRun] = [run for run in self.run_by_id.values() if run.open_order_ids]
        if not runs or not self.manager.store.settings.five_sim_key:
            return

        async with self.generate_sms_client() as sms:
            for run in runs:
                for number in [number for number in run.numbers if number.is_open]:
                    try:
                        await sms.give_back(number.order_id)

                    except FiveSimSilentError as error:
                        logger.warning(
                            'Number not given back yet',
                            order_id=number.order_id,
                            error=str(error),
                        )
                        continue

                    except FiveSimError as error:
                        logger.warning(
                            'Number is gone',
                            order_id=number.order_id,
                            error=str(error),
                        )

                    self._keep_number(
                        run=run,
                        number=number.model_copy(update={'is_open': False}),
                    )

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
    def list_result_names(runs: list[AiRun]) -> list[str]:
        """
        Return the names of what runs have found, the usual ones first.
        """
        counts: Counter[str] = Counter(name for run in runs for name in run.result_by_name)

        return [name for name, _ in counts.most_common()]

    def _find_result_names(self, task_id: str) -> list[str]:
        """
        Return the names that the runs of a task have given to what they found.
        """
        return self.list_result_names(self.list_runs(task_id))

    def list_batch(self, run: AiRun) -> list[AiRun]:
        """
        Return the runs that one start has made.
        """
        return [
            other
            for other in self.list_runs(run.task_id)
            if other.batch_id == run.batch_id
        ]

    def generate_sms_client(self) -> FiveSimClient:
        """
        Generate the client of 5sim with the key of the person.
        """
        return FiveSimClient(self.manager.store.settings.five_sim_key)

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

        return PhoneLine(
            sms=sms,
            book=book,
            number_names=number_names,
            code_names=self._list_kind_names(run=run, kind=ValueKind.CODE),
            find_choice=lambda: self.task_by_id[run.task_id].number,
            # Several runs of one start would buy a number for each account without a word.
            asks_always=len(self.list_batch(run)) > 1,
            on_number=partial(self._keep_number, run),
        )

    def count_asking(self) -> int:
        """
        Count the runs that wait for an answer of the person.
        """
        return sum(run.status is RunStatus.ASKING for run in self.run_by_id.values())

    def is_busy(self, run: AiRun) -> bool:
        """
        Check if a run works, checks its result or closes its browser.
        """
        job: asyncio.Task[None] | None = self.job_by_run_id.get(run.run_id)

        return run.status in ACTIVE_STATUSES or bool(job and not job.done())

    def count_busy(self) -> int:
        """
        Count the runs that work or wait, for their turn or for an answer.
        """
        return sum(self.is_busy(run) for run in self.run_by_id.values())

    def find_active_run(self, profile_id: str) -> AiRun | None:
        """
        Return the run that works in a profile now.
        """
        for run in self.run_by_id.values():
            if run.profile_id == profile_id and self.is_busy(run):
                return run

        return None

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

    def save_source(self, source: AiSource):
        """
        Add a connected AI or change it.
        """
        settings: Settings = self.manager.store.settings
        source_by_id: dict[str, AiSource] = {
            other.source_id: other
            for other in settings.ai_sources
        }
        source_by_id[source.source_id] = source
        self.manager.store.save_settings(
            settings.model_copy(update={'ai_sources': list(source_by_id.values())}),
        )
        self.mark_changed()

    def delete_source(self, source_id: str):
        """
        Forget a connected AI with its key.
        """
        settings: Settings = self.manager.store.settings
        sources: list[AiSource] = [
            source
            for source in settings.ai_sources
            if source.source_id != source_id
        ]
        self.manager.store.save_settings(settings.model_copy(update={'ai_sources': sources}))
        self.mark_changed()

    async def _open_browser(self, profile_id: str, headless: bool) -> BrowserSession:
        """
        Return the running browser of a profile, or start it, with the input of a person.
        """
        session: BrowserSession | None = self.manager.get_session(profile_id)
        if not session:
            session = await self.manager.start(profile_id=profile_id, headless=headless)
        attach_humanize(
            context=session.context,
            setting=True,
            os=ChromeSetup.determine_platform(session.profile).value,
            seed=session.profile.seed,
        )

        return session

    @staticmethod
    async def _choose_page(context: BrowserContext, is_continued: bool) -> Page:
        """
        Return the last tab for a run that goes on, an empty or a new one for a new run.
        """
        pages: list[Page] = context.pages
        if is_continued and pages:
            return pages[-1]

        for page in pages:
            if page.url == 'about:blank':
                return page

        return await context.new_page()

    @staticmethod
    def _group_list_sources(task: AiTask, prompt: str) -> dict[str, dict[str, ValueSource]]:
        """
        Return the values of each list: an email and its password come from one line.
        """
        sources_by_list: dict[str, dict[str, ValueSource]] = {}
        for name in ValueBook.list_names(prompt):
            source: ValueSource = task.source_by_name.get(name, ValueSource())
            if source.kind is ValueKind.LIST:
                sources_by_list.setdefault(source.list_name, {})[name] = source

        return sources_by_list

    def count_usable_lines(self, task: AiTask, list_name: str) -> int:
        """
        Count the lines of a list that a task can take.
        """
        sources: dict[str, ValueSource] = self._group_list_sources(task, task.prompt)[list_name]

        return len(
            self.lists.list_usable(
                list_name=list_name,
                parts=[source.part for source in sources.values()],
                line_format=next(iter(sources.values())).line_format,
            ),
        )

    def _take_lines(self, run: AiRun, task: AiTask) -> dict[str, str]:
        """
        Take one line out of each list of a task and return the values that are in them.
        """
        text_by_name: dict[str, str] = {}
        for list_name, sources in self._group_list_sources(task, run.entries[0].text).items():
            line_format: LineFormat = next(iter(sources.values())).line_format
            run.line_by_list[list_name] = self.lists.take(
                list_name=list_name,
                parts=[source.part for source in sources.values()],
                line_format=line_format,
            )
            for name, source in sources.items():
                text_by_name[name] = self.lists.get_part(
                    line=run.line_by_list[list_name],
                    part=source.part,
                    line_format=line_format,
                )

        return text_by_name

    def _list_used_texts(self, task: AiTask) -> list[str]:
        """
        Return the made values that the runs of a task had, the newest first.
        """
        names: set[str] = {
            name
            for name, source in task.source_by_name.items()
            if source.kind is ValueKind.MADE
        }

        return [
            text
            for run in self.list_runs(task.task_id)
            for name, text in run.text_by_name.items()
            if name in names
        ]

    async def _prepare_values(self, run: AiRun, task: AiTask, model: ModelClient):
        """
        Add the values from the lists, the generator and the model to the typed ones.
        """
        wish_by_name: dict[str, str] = {}
        run.secret_names = self._list_kind_names(run=run, kind=ValueKind.PASSWORD)
        for name in ValueBook.list_names(run.entries[0].text):
            source: ValueSource = task.source_by_name.get(name, ValueSource())
            if source.kind is ValueKind.PASSWORD:
                run.text_by_name[name] = PasswordMaker.make(source)
            elif source.kind is ValueKind.MADE:
                wish_by_name[name] = source.wish or name
        run.text_by_name |= self._take_lines(run=run, task=task)
        self._save_run(run)
        if not wish_by_name:
            return

        maker: ValueMaker = ValueMaker(model)
        try:
            run.text_by_name |= await maker.make(
                wish_by_name=wish_by_name,
                book=ValueBook(run.text_by_name, secret_names=run.secret_names),
                used_texts=self._list_used_texts(task),
            )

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
                used_texts=self._list_used_texts(task),
            )

        return made_by_name[name]

    def put_lines_back(self, run: AiRun):
        """
        Return the lines of a run to their lists.
        """
        for list_name, line in run.line_by_list.items():
            self.lists.put_back(list_name=list_name, line=line)
        run.line_by_list = {}
        self._save_run(run)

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

    async def _learn(self, run: AiRun, agent: Agent, is_new: bool):
        """
        Check a finished run and keep what the next ones can use.
        """
        if run.status is RunStatus.DONE:
            await agent.judge()
        else:
            run.verdict = Verdict.FAILED
            run.verdict_reason = run.entries[-1].text
        self._save_run(run)
        learned: LearnedNotes | None = await agent.learn()
        # The person can have changed the task while the run worked.
        task: AiTask = self.task_by_id[run.task_id]
        if run.verdict is Verdict.SUCCESS:
            # Words in the middle of a run are not in the prompt: a repeat must not do them.
            if is_new and not agent.is_led:
                task.path = agent.path.generate_path(run.run_id)
        elif run.verdict is Verdict.FAILED and run.recalled_count:
            task.path = TaskPath()
        if learned:
            task.notes = learned.task
            for host, text in learned.sites.items():
                self.sites.save(host=host, text=text)
        self.save_task(task)

    @staticmethod
    def _describe_browser(run: AiRun, session: BrowserSession):
        """
        Write into a run which browser and which exit it has.
        """
        run.browser = f'{session.profile.browser.value} {session.browser_version}'
        geo: GeoInfo | None = session.proxy_check.geo if session.proxy_check else None
        if geo:
            run.exit_ip = geo.ip
            run.exit_place = f'{geo.country_code} {geo.city or ""}'.strip()

    async def _work(self, run: AiRun, slot: RunSlot, is_continued: bool):
        """
        Run a task in the browser of its profile and keep what it has learned.
        """
        settings: Settings = self.manager.store.settings
        task: AiTask = self.task_by_id[run.task_id]
        async with (
            self.generate_model(self._get_source(run.source_id), model=run.model) as model,
            self.generate_sms_client() as sms,
        ):
            # A run that has done nothing yet has given its lines back to the lists.
            if not run.has_steps:
                await self._prepare_values(run=run, task=task, model=model)
            session: BrowserSession = await self._open_browser(
                profile_id=run.profile_id,
                headless=run.is_headless,
            )
            self._describe_browser(run=run, session=session)
            book: ValueBook = ValueBook(
                run.text_by_name,
                secret_names=run.secret_names,
                open_names=[
                    *self._list_kind_names(run=run, kind=ValueKind.NUMBER),
                    *self._list_kind_names(run=run, kind=ValueKind.CODE),
                ],
            )
            reader: PageReader = PageReader(
                context=session.context,
                page=await self._choose_page(context=session.context, is_continued=is_continued),
                book=book,
            )
            guard: SecretGuard = SecretGuard(
                book=book,
                find_trusted_hosts=lambda: self.task_by_id[run.task_id].trusted_hosts,
                on_trust=partial(self._trust_host, run.task_id),
            )
            phone: PhoneLine | None = self._generate_phone_line(run=run, sms=sms, book=book)
            agent: Agent = Agent(
                run=run,
                task=task,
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
                on_change=partial(self._save_run, run),
            )
            self.agent_by_run_id[run.run_id] = agent
            reader.attach()
            started_at: float = monotonic()
            try:
                await agent.work()

            finally:
                run.duration_s += monotonic() - started_at - agent.waited_s
                reader.detach()
                del self.agent_by_run_id[run.run_id]
                if phone:
                    await phone.give_back()

            await self._learn(run=run, agent=agent, is_new=not is_continued)

    def _forget_unused_values(self, run: AiRun):
        """
        Leave only the typed values in a run that has done nothing.
        """
        source_by_name: dict[str, ValueSource] = self.task_by_id[run.task_id].source_by_name
        run.text_by_name = {
            name: text
            for name, text in run.text_by_name.items()
            if source_by_name.get(name, ValueSource()).kind is ValueKind.OWN
        }

    def _fail(self, run: AiRun, status: RunStatus, text: str):
        """
        Write why a run has ended without a result.
        """
        # The work has ended before, only its check or its notes are missing.
        if run.status in (RunStatus.DONE, RunStatus.FAILED):
            run.verdict = run.verdict or Verdict.UNCLEAR
            run.verdict_reason = run.verdict_reason or f'Not checked: {text}'
            return

        run.status = status
        run.entries.append(RunEntry(kind=EntryKind.NOTE, text=text))
        run.verdict_reason = text
        # The last step can have done its work on the site before the error.
        if run.has_steps:
            run.verdict = Verdict.UNCLEAR
            return

        # A run that was stopped in the queue is no failure.
        run.verdict = None if status is RunStatus.STOPPED else Verdict.FAILED
        self._forget_unused_values(run)
        self.put_lines_back(run)

    @staticmethod
    def _is_browser_closed(run: AiRun) -> bool:
        """
        Check if the browser of an ended run closes, nobody sees one without a window.
        """
        if run.is_headless or run.after_run is AfterRun.CLOSE:
            return True

        return run.after_run is AfterRun.KEEP_UNSUCCESSFUL and run.verdict is Verdict.SUCCESS

    async def _run_job(
        self,
        run: AiRun,
        semaphore: asyncio.Semaphore,
        is_continued: bool,
        start_delay_s: float,
    ):
        """
        Run a task once it has a place, then close a browser that it has started.
        """
        slot: RunSlot = RunSlot(semaphore)
        was_running: bool = True
        try:
            await slot.acquire()
            was_running = self.manager.is_running(run.profile_id)
            await asyncio.sleep(start_delay_s)
            await self._work(run=run, slot=slot, is_continued=is_continued)

        except asyncio.CancelledError:
            self._fail(run=run, status=RunStatus.STOPPED, text='Stopped')
            raise

        except (
            ActionError,
            AiUnavailableError,
            ModelError,
            ValueListError,
            *LAUNCH_ERRORS,
        ) as error:
            self._fail(
                run=run,
                status=RunStatus.FAILED,
                text=str(error).splitlines()[0],
            )

        except Exception as error:
            logger.exception('Task failed', profile=run.profile_name)
            self._fail(run=run, status=RunStatus.FAILED, text=type(error).__name__)

        finally:
            try:
                self._save_run(run)
                if not was_running and self._is_browser_closed(run):
                    await self.manager.stop(run.profile_id)

            finally:
                slot.release()

    def _start_job(
        self,
        run: AiRun,
        semaphore: asyncio.Semaphore,
        is_continued: bool,
        start_delay_s: float,
    ) -> asyncio.Task[None]:
        """
        Start the work on a run in the background.
        """
        task: AiTask = self.task_by_id[run.task_id]
        run.is_headless = task.is_headless
        run.after_run = task.after_run
        run.status = RunStatus.WAITING
        self._save_run(run)
        job: asyncio.Task[None] = asyncio.create_task(
            self._run_job(
                run=run,
                semaphore=semaphore,
                is_continued=is_continued,
                start_delay_s=start_delay_s,
            ),
        )
        self.job_by_run_id[run.run_id] = job

        return job

    def _raise_if_unready(self, task: AiTask):
        """
        Check that a task has a model, its values and free profiles.
        """
        if not self.generate_model(self._get_source(task.source_id), model=task.model).is_ready:
            raise AiUnavailableError('Choose a model first, and give this AI its key in Settings')

        if not task.prompt.strip():
            raise AiUnavailableError('Write what to do first')

        if task.uses_new_profiles:
            try:
                self.profile_maker.check(task.new_profiles)

            except NewProfilesError as error:
                raise AiUnavailableError(str(error)) from error

        elif not task.profile_ids:
            raise AiUnavailableError('Choose a profile first')

        for name in ValueBook.list_names(task.prompt):
            self._raise_if_empty(task=task, name=name)
        for profile_id in [] if task.uses_new_profiles else task.profile_ids:
            if self.find_active_run(profile_id):
                profile: Profile = self.manager.store.get_profile(profile_id)
                raise AiUnavailableError(f'{profile.name} works on a task already')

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

    def _raise_if_empty(self, task: AiTask, name: str):
        """
        Check that every profile gets a value for a name.
        """
        source: ValueSource = task.source_by_name.get(name, ValueSource())
        if source.kind is ValueKind.LIST:
            if not source.list_name:
                raise AiUnavailableError(f'Choose a list for {{{name}}}')

            count: int = self.count_usable_lines(task=task, list_name=source.list_name)
            if count < task.run_count:
                raise AiUnavailableError(
                    f'{{{name}}}: the list {source.list_name} has {count} fitting lines for '
                    f'{task.run_count} runs',
                )

            return

        if source.kind in (ValueKind.NUMBER, ValueKind.CODE):
            self._raise_if_no_number(task=task, name=name)
        if source.kind is not ValueKind.OWN:
            return

        for profile_id in task.typed_ids:
            if not task.text_by_name_by_profile.get(profile_id, {}).get(name):
                raise AiUnavailableError(f'{{{name}}} has no value')

    def _list_typed_values(self, task: AiTask, profile_id: str) -> dict[str, str]:
        """
        Return the values that the person has typed for a profile.
        """
        typed_id: str = NEW_PROFILE_ID if task.uses_new_profiles else profile_id
        typed: dict[str, str] = task.text_by_name_by_profile.get(typed_id, {})

        return {
            name: typed[name]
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
                'notes': saved.notes,
                'path': saved.path,
                'trusted_hosts': saved.trusted_hosts,
                'used_at': saved.used_at,
            }
        changed: AiTask = task.model_copy(update=learned, deep=True)
        if changed != saved:
            self.save_task(changed)

    async def start(self, task: AiTask) -> list[AiRun]:
        """
        Start a task in its profiles, a few of them at once.
        """
        self._raise_if_unready(task)
        profile_ids: list[str] = task.profile_ids
        if task.uses_new_profiles:
            profile_ids = await self.profile_maker.make(task.new_profiles)
        self.save_form(task)
        task = self.task_by_id[task.task_id]
        task.used_at = utc_now()
        self.save_task(task)
        semaphore: asyncio.Semaphore = asyncio.Semaphore(task.parallel)
        batch_id: str = generate_short_id()
        runs: list[AiRun] = []
        for index, profile_id in enumerate(profile_ids):
            run: AiRun = AiRun(
                task_id=task.task_id,
                profile_id=profile_id,
                profile_name=self.manager.store.get_profile(profile_id).name,
                batch_id=batch_id,
                source_id=task.source_id,
                source_name=self._get_source(task.source_id).name,
                model=task.model,
                text_by_name=self._list_typed_values(task=task, profile_id=profile_id),
                entries=[RunEntry(kind=EntryKind.PERSON, text=task.prompt)],
            )
            self._start_job(
                run=run,
                semaphore=semaphore,
                is_continued=False,
                start_delay_s=random.uniform(0.5, self.max_start_delay_s) if index else 0.0,
            )
            runs.append(run)

        return runs

    def say(
        self,
        run: AiRun,
        text: str,
        source_id: str,
        model: str,
    ):
        """
        Answer a question of a run, add words to a working one or go on with an ended one.
        """
        agent: Agent | None = self.agent_by_run_id.get(run.run_id)
        if agent and agent.answer:
            agent.answer.set_result(text)
            return

        if agent and run.status in ACTIVE_STATUSES:
            agent.hear(text)
            return

        if self.find_active_run(run.profile_id):
            raise AiUnavailableError(f'{run.profile_name} works on a task already')

        source: AiSource = self._get_source(source_id)
        run.source_id = source.source_id
        run.source_name = source.name
        run.model = model
        run.verdict = None
        run.verdict_reason = ''
        run.is_verdict_by_person = False
        run.entries.append(RunEntry(kind=EntryKind.PERSON, text=text))
        self._start_job(
            run=run,
            semaphore=asyncio.Semaphore(1),
            is_continued=True,
            start_delay_s=0.0,
        )

    async def stop(self, run: AiRun):
        """
        Stop a run and wait until it has ended.
        """
        job: asyncio.Task[None] | None = self.job_by_run_id.get(run.run_id)
        if not job or job.done():
            return

        # Trap: a second click on Stop must not break off the closing of the browser.
        if run.run_id not in self.stopping_ids:
            self.stopping_ids.add(run.run_id)
            job.cancel()
        try:
            await asyncio.wait([job])

        finally:
            self.stopping_ids.discard(run.run_id)
        # A job cancelled before its first step never reaches its own handler.
        if run.status in ACTIVE_STATUSES:
            self._fail(run=run, status=RunStatus.STOPPED, text='Stopped')
            self._save_run(run)

    async def stop_all(self):
        """
        Stop every run.
        """
        await asyncio.gather(*(self.stop(run) for run in list(self.run_by_id.values())))

    async def stop_batch(self, run: AiRun):
        """
        Stop all runs that were started together with a run.
        """
        await asyncio.gather(*(self.stop(other) for other in self.list_batch(run)))

    async def delete_run(self, run: AiRun):
        """
        Stop a run and delete it with its screenshots, the task and the experience stay.
        """
        await self.stop(run)
        del self.run_by_id[run.run_id]
        shutil.rmtree(self.get_run_folder(run), ignore_errors=True)
        self.mark_changed()

    async def delete_task(self, task_id: str):
        """
        Stop the runs of a task and delete it with its screenshots.
        """
        for run in self.list_runs(task_id):
            await self.stop(run)
            del self.run_by_id[run.run_id]
        del self.task_by_id[task_id]
        shutil.rmtree(self._get_task_folder(task_id), ignore_errors=True)
        self.mark_changed()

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
        for line in path.read_text(encoding='utf-8').splitlines():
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
