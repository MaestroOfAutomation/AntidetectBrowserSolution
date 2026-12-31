import asyncio
import contextlib
import heapq
from collections import defaultdict
from collections.abc import Callable
from functools import partial
from typing import NamedTuple

from loguru import logger
from patchright.async_api import Page

from antidetect.browser import BrowserUnavailableError, ChromeSetup
from antidetect.constants import (
    AI_WORKS_THERE_TEXT,
    CLOSED_WARM_UP_TEXT,
    DELETED_PROFILE_TEXT,
    EMPTY_WARM_UP_TEXT,
    IMPORT_GOES_ON_TEXT,
    MOVED_EXIT_WARM_UP_TEXT,
    NEW_IP_WARM_UP_TEXT,
    NO_PROXY_WARM_UP_TEXT,
    OLD_PROXY_WARM_UP_TEXT,
    OPEN_PROFILE_WARM_UP_TEXT,
    OPENED_WARM_UP_TEXT,
    WARM_UP_GOES_ON_TEXT,
)
from antidetect.humanize import attach_humanize
from antidetect.launcher import (
    DEAD_BROWSER_ERRORS,
    LAUNCH_ERRORS,
    BrowserSession,
    ExitMovedError,
)
from antidetect.manager import (
    ProfileAlreadyRunningError,
    ProfileManager,
    ProfileOpenError,
    ProfileStartCancelledError,
)
from antidetect.store import ProfileNotFoundError
from antidetect.structures import (
    BrowserKind,
    GeoInfo,
    Profile,
    SiteCookie,
    utc_now,
)
from antidetect.warm_up.persona import PersonaMaker
from antidetect.warm_up.search_gate import SearchGate
from antidetect.warm_up.structures import (
    Persona,
    WarmUpPlan,
    WarmUpRequest,
    WarmUpRun,
    WarmUpStatus,
)
from antidetect.warm_up.visitor import Visitor, WarmUpError


class ProfileBusyError(RuntimeError):
    """
    Profile that a task, an import or another warm-up works with.
    """


class NewExitError(RuntimeError):
    """
    Exit that sites do not know a profile by: another country, or no proxy any more.
    """


class ClosedBrowserError(RuntimeError):
    """
    Browser of a warm-up that somebody else has closed.
    """


class WarmUpSlot(NamedTuple):
    """
    Place of a warm-up in the queue.
    """
    limit: int
    place: asyncio.Future[None]


class WarmUpService:
    """
    Queue of the warm-ups with their browsers.
    """

    def __init__(
        self,
        manager: ProfileManager,
        has_task: Callable[[str], bool] | None = None,
    ):
        self.manager: ProfileManager = manager
        self.has_task: Callable[[str], bool] | None = has_task
        self.persona_maker: PersonaMaker = PersonaMaker()
        self.run_by_profile: dict[str, WarmUpRun] = {}
        self.job_by_profile: dict[str, asyncio.Task[None]] = {}
        self.queue: list[WarmUpRun] = []
        self.closing_ids: set[str] = set()
        self.slots: list[WarmUpSlot] = []
        self.gate_by_exit: defaultdict[str, SearchGate] = defaultdict(
            SearchGate,
        )
        self.version: int = 0
        self.spare_time_s: float = 120.0
        self.close_wait_s: float = 1.0
        self.leave_wait_s: float = 10.0
        self.cookies_wait_s: float = 5.0

    def mark_changed(self):
        """
        Make the open tabs of the GUI redraw the warm-ups.
        """
        self.version += 1

    def is_busy(self, profile_id: str) -> bool:
        """
        Check if a profile waits for its warm-up, warms up or closes the browser of it.
        """
        job: asyncio.Task[None] | None = self.job_by_profile.get(profile_id)

        return bool(job) and not job.done()

    def list_busy_runs(self) -> list[WarmUpRun]:
        """
        Return the warm-ups that wait or work, in the order of their start.
        """
        busy_runs: list[WarmUpRun] = [
            run
            for profile_id, run in self.run_by_profile.items()
            if self.is_busy(profile_id)
        ]

        return sorted(busy_runs, key=lambda run: run.created_at)

    def calculate_left_s(self) -> float:
        """
        Calculate the time until the last warm-up of the queue ends.
        """
        ends_s: list[float] = [0.0] * max(
            (slot.limit for slot in self.slots),
            default=1,
        )
        for run in self.list_busy_runs():
            passed_s: float = 0.0
            if run.started_at:
                passed_s = (utc_now() - run.started_at).total_seconds()
            left_s: float = max(run.plan.minutes * 60.0 - passed_s, 0.0)
            heapq.heapreplace(ends_s, ends_s[0] + left_s)

        return max(ends_s)

    def _give_places(self):
        """
        Let the next warm-ups begin, the largest limit in the queue is the one of all.
        """
        limit: int = max((slot.limit for slot in self.slots), default=0)
        for slot in self.slots[:limit]:
            if not slot.place.done():
                slot.place.set_result(None)
        self.manager.sleep_guard.keep(
            is_needed=any(slot.place.done() for slot in self.slots),
            reason='warm-up',
        )

    def _join(self, limit: int) -> WarmUpSlot:
        """
        Add a warm-up to the end of the queue.
        """
        slot: WarmUpSlot = WarmUpSlot(
            limit=limit,
            place=asyncio.get_running_loop().create_future(),
        )
        self.slots.append(slot)
        self._give_places()

        return slot

    def _raise_if_busy(self, profile: Profile):
        """
        Check that nobody works with a profile.
        """
        text: str = ''
        if self.has_task and self.has_task(profile.profile_id):
            text = AI_WORKS_THERE_TEXT
        elif profile.profile_id in self.manager.importing_ids:
            text = IMPORT_GOES_ON_TEXT
        if text:
            raise ProfileBusyError(text.format(profile=profile.name))

        if self.manager.is_open(profile.profile_id):
            raise ProfileOpenError(
                OPEN_PROFILE_WARM_UP_TEXT.format(profile=profile.name),
            )

    def _raise_if_unready(self, profile: Profile, allow_new_exit: bool):
        """
        Check that a profile is free and has its browser and the proxy that sites know.
        """
        self._raise_if_busy(profile)
        setup: ChromeSetup = ChromeSetup(self.manager.store.settings)
        missing: str | None = setup.check_browser(profile.browser)
        if missing:
            raise BrowserUnavailableError(missing)

        self.manager.own_ip.raise_if_forbidden(profile)
        if allow_new_exit or not self.manager.own_ip.has_lost_proxy(profile):
            return

        known_geo: GeoInfo | None = self.manager.own_ip.find_known_geo(profile)
        if not known_geo:
            raise NewExitError(
                OLD_PROXY_WARM_UP_TEXT.format(profile=profile.name),
            )

        raise NewExitError(
            NO_PROXY_WARM_UP_TEXT.format(
                profile=profile.name,
                place=known_geo.place,
            ),
        )

    async def _open_browser(
        self,
        run: WarmUpRun,
        allow_new_exit: bool,
    ) -> BrowserSession:
        """
        Start the browser of a warm-up, without sound and with the input of a person.
        """
        profile: Profile = self.manager.store.get_profile(run.profile_id)
        self._raise_if_unready(
            profile=profile,
            allow_new_exit=allow_new_exit,
        )
        known_geo: GeoInfo | None = None
        if not allow_new_exit:
            known_geo = self.manager.own_ip.find_known_geo(profile)
        session: BrowserSession = await self.manager.start(
            profile_id=run.profile_id,
            headless=run.headless,
            restore_tabs=not run.headless,
            opens_pages=False,
            known_geo=known_geo,
            allow_own_ip=allow_new_exit,
            is_warm_up=True,
        )
        session.run_id = run.run_id
        run.warnings = session.warnings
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

    def _find_gate(self, session: BrowserSession) -> SearchGate:
        """
        Return the count of searches of an exit IP, one for all browsers without a proxy.
        """
        exit_name: str = ''
        if session.plan.proxy:
            exit_name = session.plan.exit_ip or session.plan.proxy.server

        return self.gate_by_exit[exit_name]

    def draw_persona(
        self,
        profile: Profile,
        country_code: str | None,
        languages: list[str],
        plan: WarmUpPlan,
    ) -> Persona:
        """
        Draw the habits of a profile, a new fingerprint gives it other ones.
        """
        return self.persona_maker.draw(
            key=f'{profile.profile_id}-{profile.seed}',
            country_code=country_code,
            languages=languages,
            plan=plan,
        )

    async def _live(self, run: WarmUpRun, session: BrowserSession):
        """
        Let the person of a profile search, read and watch in its open browser.
        """
        page: Page = session.context.pages[0]
        geo: GeoInfo | None = None
        if session.proxy_check:
            geo = session.proxy_check.geo
        persona: Persona = self.draw_persona(
            profile=session.profile,
            country_code=geo.country_code if geo else None,
            languages=await page.evaluate('() => [...navigator.languages]'),
            plan=run.plan,
        )
        visitor: Visitor = Visitor(
            context=session.context,
            downloads=session.downloads,
            run=run,
            persona=persona,
            gate=self._find_gate(session),
            on_change=self.mark_changed,
        )
        session.pages_by_run_id[run.run_id] = visitor.pages
        run.status = WarmUpStatus.WORKING
        run.started_at = utc_now()
        self.mark_changed()
        await visitor.work()

    async def _is_left(self, run: WarmUpRun, session: BrowserSession) -> bool:
        """
        Check if somebody has closed the browser of a warm-up or all its tabs.
        """
        # patchright says 'Target page, context or browser has been closed' before its 'close'.
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(session.closed.wait(), self.close_wait_s)
        pages: list[Page] = session.pages_by_run_id.get(run.run_id, [])
        has_no_tabs: bool = bool(pages) and all(
            page.is_closed()
            for page in pages
        )

        return (
            session.closed.is_set()
            or session.is_windowless
            or has_no_tabs
        )

    async def _work(self, run: WarmUpRun, session: BrowserSession):
        """
        Warm a profile up until the time, its browser or its IP is gone.
        """
        new_ip: asyncio.Event = asyncio.Event()
        if self.manager.store.settings.stops_pages_on_new_ip:
            self.manager.sticky.guard_pages(
                session=session,
                on_stop=new_ip.set,
            )
        visit: asyncio.Task[None] = asyncio.create_task(
            self._live(run=run, session=session),
        )
        waits: list[asyncio.Task[object]] = [
            visit,
            asyncio.create_task(session.closed.wait()),
            asyncio.create_task(new_ip.wait()),
        ]
        try:
            # Trap: patchright has no time limit for page.evaluate(), a site can hang in it.
            await asyncio.wait(
                waits,
                timeout=run.plan.minutes * 60.0 + self.spare_time_s,
                return_when=asyncio.FIRST_COMPLETED,
            )

        finally:
            for wait in waits:
                wait.cancel()
            await asyncio.wait(waits, timeout=self.leave_wait_s)

        is_ended: bool = visit.done() and not visit.cancelled()
        error: BaseException | None = visit.exception() if is_ended else None
        is_broken_off: bool = not is_ended or error is not None
        if is_broken_off and await self._is_left(run=run, session=session):
            raise ClosedBrowserError(CLOSED_WARM_UP_TEXT) from error

        if new_ip.is_set():
            raise WarmUpError(NEW_IP_WARM_UP_TEXT) from error

        if error:
            raise error

        if not any(run.counts):
            raise WarmUpError(EMPTY_WARM_UP_TEXT)

    async def _find_cookie_keys(
        self,
        session: BrowserSession,
    ) -> set[tuple[object, ...]] | None:
        """
        Return the cookies of a browser without their values, None when it does not answer.
        """
        try:
            async with asyncio.timeout(self.cookies_wait_s):
                cookies: list[SiteCookie] = (
                    await self.manager.cookie_jar.list_open(session)
                )

        except (*DEAD_BROWSER_ERRORS, TimeoutError) as error:
            logger.debug('Cookies of a warm-up not counted', error=str(error))
            return None

        return {cookie.key for cookie in cookies}

    async def _visit(self, run: WarmUpRun, session: BrowserSession):
        """
        Warm a profile up and count the cookies that it has got.
        """
        old_keys: set[tuple[object, ...]] | None = (
            await self._find_cookie_keys(session)
        )
        try:
            await self._work(run=run, session=session)

        finally:
            new_keys: set[tuple[object, ...]] | None = (
                await self._find_cookie_keys(session)
            )
            if old_keys is not None and new_keys is not None:
                run.new_cookie_count = len(new_keys - old_keys)

    def _end(
        self,
        run: WarmUpRun,
        status: WarmUpStatus,
        reason: str = '',
    ):
        """
        Write how a warm-up has ended, into the history of its profile too.
        """
        run.status = status
        run.reason = reason
        run.ended_at = utc_now()
        if any(run.counts):
            self.manager.history.add_warm_up(
                profile_id=run.profile_id,
                counts=run.counts,
                cookie_count=run.new_cookie_count,
            )
        logger.info(
            'Warm-up ended',
            profile=run.profile_name,
            status=status.value,
            reason=reason,
        )
        self.mark_changed()

    async def stop(self, profile_id: str, reason: str = ''):
        """
        Stop the warm-up of a profile and wait until its browser is closed.
        """
        if not self.is_busy(profile_id):
            return

        run: WarmUpRun = self.run_by_profile[profile_id]
        job: asyncio.Task[None] = self.job_by_profile[profile_id]
        # Trap: a second click on 'Stop' would break off the closing of the browser.
        if run.run_id not in self.closing_ids and not job.cancelling():
            run.reason = reason
            job.cancel()
        await asyncio.wait([job])
        # Trap: a job cancelled before its first step never gets to its 'except' and 'finally'.
        if not run.ended_at:
            self._end(run=run, status=WarmUpStatus.STOPPED, reason=reason)

    async def _close_browser(self, run: WarmUpRun):
        """
        Close the browser of a warm-up, only its own tabs when a person has others there.
        """
        session: BrowserSession | None = self.manager.get_session(
            run.profile_id,
        )
        if not session or session.run_id != run.run_id:
            return

        is_hidden: bool = session.plan.headless or bool(session.display)
        if is_hidden or not session.list_tabs():
            await self.manager.stop(run.profile_id)
            return

        for page in session.pages_by_run_id.get(run.run_id, []):
            with contextlib.suppress(*DEAD_BROWSER_ERRORS):
                await page.close()

    async def _warm_up(self, run: WarmUpRun, allow_new_exit: bool):
        """
        Warm a profile up in a browser that anybody else can end, then close it.
        """
        self.manager.warm_up_stop_by_id[run.profile_id] = partial(
            self.stop,
            profile_id=run.profile_id,
            reason=OPENED_WARM_UP_TEXT,
        )
        try:
            session: BrowserSession = await self._open_browser(
                run=run,
                allow_new_exit=allow_new_exit,
            )
            await self._visit(run=run, session=session)

        except ExitMovedError as error:
            raise NewExitError(
                MOVED_EXIT_WARM_UP_TEXT.format(
                    profile=run.profile_name,
                    place=error.geo.place,
                    old_place=error.known_geo.place,
                ),
            ) from error

        finally:
            self.closing_ids.add(run.run_id)
            await self._close_browser(run)

    def _fail(self, run: WarmUpRun, error: Exception):
        """
        Write why a warm-up has ended before its time.
        """
        status: WarmUpStatus = WarmUpStatus.FAILED
        reason: str = str(error).partition('\n')[0] or type(error).__name__
        if isinstance(error, ProfileNotFoundError):
            status = WarmUpStatus.STOPPED
            reason = DELETED_PROFILE_TEXT
        elif isinstance(
            error,
            (ClosedBrowserError, ProfileStartCancelledError),
        ):
            status = WarmUpStatus.STOPPED
            reason = CLOSED_WARM_UP_TEXT
        elif isinstance(error, ProfileOpenError):
            status = WarmUpStatus.STOPPED
        self._end(run=run, status=status, reason=reason)

    async def _run_job(self, run: WarmUpRun, request: WarmUpRequest):
        """
        Warm a profile up once it has a place, then give the place to the next one.
        """
        slot: WarmUpSlot = self._join(request.parallel)
        try:
            await slot.place
            await self._warm_up(
                run=run,
                allow_new_exit=request.allow_new_exit,
            )
            self._end(run=run, status=WarmUpStatus.DONE)

        except asyncio.CancelledError:
            self._end(
                run=run,
                status=WarmUpStatus.STOPPED,
                reason=run.reason,
            )
            raise

        except (
            ClosedBrowserError,
            NewExitError,
            ProfileAlreadyRunningError,
            ProfileBusyError,
            ProfileNotFoundError,
            ProfileStartCancelledError,
            WarmUpError,
            *LAUNCH_ERRORS,
        ) as error:
            self._fail(run=run, error=error)

        except Exception as error:
            logger.exception('Warm-up failed', profile=run.profile_name)
            self._fail(run=run, error=error)

        finally:
            self.manager.warm_up_stop_by_id.pop(run.profile_id, None)
            self.closing_ids.discard(run.run_id)
            self.slots.remove(slot)
            self._give_places()

    def _mark_known(self):
        """
        Remember that the person knows warm-ups, the window offers none for new profiles then.
        """
        if self.manager.store.settings.is_warm_up_known:
            return

        try:
            self.manager.store.update_settings({'is_warm_up_known': True})

        except OSError as error:
            logger.warning('First warm-up not remembered', error=str(error))

    def start(self, profile_id: str, request: WarmUpRequest) -> WarmUpRun:
        """
        Put a closed profile into the queue, or raise why it cannot be warmed up.
        """
        profile: Profile = self.manager.store.get_profile(profile_id)
        if self.is_busy(profile.profile_id):
            raise ProfileBusyError(
                WARM_UP_GOES_ON_TEXT.format(profile=profile.name),
            )

        self._raise_if_unready(
            profile=profile,
            allow_new_exit=request.allow_new_exit,
        )
        run: WarmUpRun = WarmUpRun(
            profile_id=profile.profile_id,
            profile_name=profile.name,
            plan=request.plan,
            headless=request.headless,
        )
        if not self.list_busy_runs():
            self.queue = []
        self.queue.append(run)
        self.run_by_profile[run.profile_id] = run
        self.job_by_profile[run.profile_id] = asyncio.create_task(
            self._run_job(run=run, request=request),
        )
        self._mark_known()
        self.mark_changed()

        return run

    async def wait(
        self,
        profile_id: str,
        timeout_s: float | None = None,
    ) -> WarmUpRun:
        """
        Wait until the last warm-up of a profile has ended and its browser is closed.
        """
        if self.is_busy(profile_id):
            await asyncio.wait(
                [self.job_by_profile[profile_id]],
                timeout=timeout_s,
            )

        return self.run_by_profile[profile_id]

    async def run(
        self,
        profile_ids: list[str],
        request: WarmUpRequest,
    ) -> list[WarmUpRun]:
        """
        Warm profiles up and wait until the last one has ended.
        """
        for profile_id in profile_ids:
            self.start(profile_id=profile_id, request=request)

        return [
            await self.wait(profile_id)
            for profile_id in profile_ids
        ]

    async def stop_all(self):
        """
        Empty the queue and end the warm-ups that work.
        """
        await asyncio.gather(*map(self.stop, self.job_by_profile))
