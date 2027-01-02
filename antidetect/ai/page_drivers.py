import asyncio
from collections.abc import Coroutine
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from patchright.async_api import (
    Error as PlaywrightError,
    Page,
)

from antidetect.ai.agent import Agent
from antidetect.ai.constants import ACTIVE_STATUSES
from antidetect.ai.handover import HandoverBook
from antidetect.ai.page_driver import PageDriver
from antidetect.ai.page_reader import PageReader
from antidetect.ai.value_book import ValueBook
from antidetect.browser import ChromeSetup
from antidetect.constants import FOCUS_HIDDEN_STATE, FOCUS_VISIBILITY_SCRIPT
from antidetect.humanize import attach_humanize
from antidetect.launcher import BrowserSession
from antidetect.manager import ProfileManager
from antidetect.structures import BrowserKind, FingerprintPlatform


class PageNotGivenError(RuntimeError):
    """
    Refusal to give a page to a person, its text says why.
    """


class PageDrivers:
    """
    Pages of the open profiles that a person watches, drives and gives back.
    """

    def __init__(
        self,
        manager: ProfileManager,
        handovers: HandoverBook,
        agent_by_run_id: dict[str, Agent],
    ):
        self.manager: ProfileManager = manager
        self.handovers: HandoverBook = handovers
        self.agent_by_run_id: dict[str, Agent] = agent_by_run_id
        self.driver_by_profile: dict[str, PageDriver] = {}
        self.reader_by_profile: dict[str, PageReader] = {}
        self.held_ids: set[str] = set()
        self.jobs: set[asyncio.Task[None]] = set()
        self.folder_by_profile: dict[str, TemporaryDirectory[str]] = {}
        self.answer_timeout_s: float = 1.0
        self.watch_interval_s: float = 0.5

    def find_agent(self, profile_id: str) -> Agent | None:
        """
        Return the AI that works in a profile.
        """
        for agent in self.agent_by_run_id.values():
            if (
                agent.run.profile_id == profile_id
                and agent.run.status in ACTIVE_STATUSES
            ):
                return agent

        return None

    def find_driver(self, profile_id: str) -> PageDriver | None:
        """
        Return the person who drives the page of a profile now.
        """
        return self.driver_by_profile.get(profile_id)

    def is_given_to_person(self, profile_id: str) -> bool:
        """
        Check if the AI of a profile waits until the person gives its page back.
        """
        agent: Agent | None = self.find_agent(profile_id)

        return bool(agent) and agent.actions.is_page_taken

    def find_reader(self, profile_id: str) -> PageReader | None:
        """
        Return the eyes on the page of an open profile, those of the AI that works there first.
        """
        agent: Agent | None = self.find_agent(profile_id)
        if agent:
            return agent.reader

        session: BrowserSession | None = self.manager.get_session(profile_id)
        reader: PageReader | None = self.reader_by_profile.get(profile_id)
        if reader and session and reader.context is session.context:
            return reader

        self.reader_by_profile.pop(profile_id, None)
        pages: list[Page] = session.context.pages if session else []
        if not pages:
            return None

        reader = PageReader(
            context=session.context,
            page=session.last_page or pages[-1],
            book=ValueBook({}),
        )
        self.reader_by_profile[profile_id] = reader

        return reader

    async def find_front_page(self, profile_id: str) -> Page | None:
        """
        Return the tab that a person would see, None when the browser hides all of them.
        """
        session: BrowserSession | None = self.manager.get_session(profile_id)
        if not session:
            return None

        pages: list[Page] = [
            page
            for page in (session.last_page, *reversed(session.context.pages))
            if page and not page.is_closed()
        ]
        for page in dict.fromkeys(pages):
            # A page with an open alert() or a script in a circle does not answer: it is in front.
            try:
                async with asyncio.timeout(self.answer_timeout_s):
                    visibility: str = await page.evaluate(
                        FOCUS_VISIBILITY_SCRIPT,
                    )

            except TimeoutError:
                return page

            except PlaywrightError:
                continue

            if visibility != FOCUS_HIDDEN_STATE:
                return page

        return None

    def list_tabs(self, profile_id: str) -> list[Page]:
        """
        Return the tabs that the person can go on in, in those of a task while its AI waits.
        """
        reader: PageReader | None = self.find_reader(profile_id)
        if not reader:
            return []

        if not self.find_agent(profile_id):
            for page in reader.context.pages:
                reader.adopt(page)

        return reader.list_pages()

    async def _open_plain(
        self,
        profile_id: str,
        session: BrowserSession,
    ) -> PageReader:
        """
        Take over the front tab of a profile without a task, no program works there meanwhile.
        """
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
        reader: PageReader | None = self.find_reader(profile_id)
        page: Page | None = await self.find_front_page(profile_id)
        if not reader or not page:
            raise PageNotGivenError('This browser has no open tab')

        self.list_tabs(profile_id)
        reader.page = page
        reader.attach()
        if profile_id not in self.handovers.handover_by_profile:
            self.held_ids.add(profile_id)
            self.handovers.ask(
                profile_id=profile_id,
                profile_name=session.profile.name,
                text='',
            )

        return reader

    def _run_soon(self, work: Coroutine[None, None, None]):
        """
        Do some work without waiting for it.
        """
        job: asyncio.Task[None] = asyncio.create_task(work)
        self.jobs.add(job)
        job.add_done_callback(self.jobs.discard)

    async def leave(self, profile_id: str):
        """
        End the driving, the AI of the profile goes on waiting for its page.
        """
        driver: PageDriver | None = self.driver_by_profile.pop(profile_id, None)
        if not driver:
            return

        await driver.stop()
        agent: Agent | None = self.find_agent(profile_id)
        if agent:
            agent.driven_s += monotonic() - driver.started_at
        if profile_id in self.held_ids:
            self.held_ids.discard(profile_id)
            self.handovers.give_back(profile_id)
        if driver.reader is self.reader_by_profile.get(profile_id):
            driver.reader.detach()
            await driver.reader.mouse.leave()

    async def _watch_worker(self, profile_id: str, driver: PageDriver):
        """
        End the driving of a window that is silent for too long, the person looks elsewhere.
        """
        while self.find_driver(profile_id) is driver:
            if driver.is_lost:
                await self.leave(profile_id)
                return

            await asyncio.sleep(self.watch_interval_s)

    async def take(self, profile_id: str, holder: str) -> PageDriver:
        """
        Let the person of a window of the app drive the page of a profile.
        """
        session: BrowserSession | None = self.manager.get_session(profile_id)
        if not session:
            raise PageNotGivenError('The browser of this profile is closed')

        if profile_id in self.manager.warm_up_stop_by_id:
            raise PageNotGivenError('The profile warms up now: stop the warm-up first')

        known: PageDriver | None = self.find_driver(profile_id)
        if (
            known
            and known.holder != holder
            and not (known.is_lost or known.is_idle)
        ):
            raise PageNotGivenError('Another window of the app drives this page now')

        if known:
            await self.leave(profile_id)
        agent: Agent | None = self.find_agent(profile_id)
        driver: PageDriver = PageDriver(
            reader=self.find_reader(profile_id),
            is_mac=(
                ChromeSetup.determine_platform(session.profile)
                is FingerprintPlatform.MACOS
            ),
            # Nobody sees the window of Chrome in Xvfb.
            has_window=not (session.plan.headless or session.display),
            holder=holder,
        )
        self.driver_by_profile[profile_id] = driver
        try:
            if agent:
                await agent.give_page()
            else:
                driver.reader = await self._open_plain(
                    profile_id=profile_id,
                    session=session,
                )

        except (PlaywrightError, PageNotGivenError) as error:
            self.driver_by_profile.pop(profile_id, None)
            raise PageNotGivenError(str(error).splitlines()[0]) from error

        if (
            self.find_driver(profile_id) is not driver
            or self.find_agent(profile_id) is not agent
        ):
            await self.leave(profile_id)
            raise PageNotGivenError('The page is not free now: try again')

        driver.start()
        self._run_soon(self._watch_worker(profile_id=profile_id, driver=driver))

        return driver

    async def give_back(self, profile_id: str, text: str = ''):
        """
        End the driving and let the AI of the profile go on, with the words of the person.
        """
        agent: Agent | None = self.find_agent(profile_id)
        await self.leave(profile_id)
        if agent and agent.actions.is_page_taken:
            agent.take_page(text)

    def leave_soon(self, profile_id: str):
        """
        End the driving of a window that is gone.
        """
        self._run_soon(self.leave(profile_id))

    def get_files_folder(self, profile_id: str) -> Path:
        """
        Return the folder for the files that the person gives to sites in a profile.
        """
        if profile_id not in self.folder_by_profile:
            self.folder_by_profile[profile_id] = TemporaryDirectory(prefix='given-files-')

        return Path(self.folder_by_profile[profile_id].name)

    def forget(self, profile_id: str):
        """
        Forget the page of a browser that has closed.
        """
        if self.find_driver(profile_id):
            self.leave_soon(profile_id)
        self.reader_by_profile.pop(profile_id, None)
        # Chrome reads a chosen file only when the site sends it.
        folder: TemporaryDirectory[str] | None = self.folder_by_profile.pop(
            profile_id,
            None,
        )
        if folder:
            folder.cleanup()
