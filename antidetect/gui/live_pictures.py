import asyncio
import base64
import io
from pathlib import Path
from time import monotonic

from fastapi import FastAPI
from nicegui import background_tasks
from patchright.async_api import (
    Error as PlaywrightError,
    Page,
)
from PIL import Image
from starlette.responses import Response

from antidetect.ai.agent import Agent
from antidetect.ai.structures import AiRun, CastFrame
from antidetect.ai.tab_cast import TabCast
from antidetect.constants import FOCUS_HIDDEN_STATE, FOCUS_VISIBILITY_SCRIPT
from antidetect.gui.run_pictures import RunPictures
from antidetect.gui.state import GuiState
from antidetect.gui.structures import LivePicture, SilentPage
from antidetect.gui.tab_devtools import TabDevtools
from antidetect.launcher import BrowserSession


class LivePictures:
    """
    Pictures of the pages in the running profiles, taken only while somebody looks at them.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state
        self.picture_by_id: dict[str, LivePicture] = {}
        self.shot_by_id: dict[str, asyncio.Task[None]] = {}
        self.slots: asyncio.Semaphore = asyncio.Semaphore(2)
        self.silent_slots: asyncio.Semaphore = asyncio.Semaphore(1)
        self.slot_time_s: float = 0.5
        self.fresh_time_s: float = 3.0
        self.busy_time_s: float = 20.0
        self.silent_page_by_id: dict[str, SilentPage] = {}
        self.silent_time_s: float = 15.0
        self.answer_timeout_s: float = 5.0
        self.request_time_s: float = 2.0
        self.small_side: int = 720
        self.full_side: int = 1600

    @staticmethod
    def generate_url(profile_id: str, size: str) -> str:
        """
        Generate the address of the picture of a profile: '/live-pictures/1f3c9a7e/small'.
        """
        return f'/live-pictures/{profile_id}/{size}'

    def _find_silent_page(
        self,
        profile_id: str,
        session: BrowserSession,
    ) -> SilentPage | None:
        """
        Return the page of this start of a profile that did not answer the last time.
        """
        silent_page: SilentPage | None = self.silent_page_by_id.get(profile_id)
        if not silent_page or silent_page.started_at != session.started_at:
            return None

        return silent_page

    def _shrink(self, picture: bytes) -> bytes:
        """
        Make a picture small enough for a card.
        """
        image: Image.Image = Image.open(io.BytesIO(picture))
        image.draft('RGB', (self.small_side, self.small_side))
        image.thumbnail((self.small_side, self.small_side))
        output: io.BytesIO = io.BytesIO()
        image.save(output, 'JPEG', quality=80)

        return output.getvalue()

    async def _find_front_page(self, session: BrowserSession) -> Page | None:
        """
        Return the tab that a person would see, None when the browser hides all of them.
        """
        pages: list[Page] = [
            page
            for page in (session.last_page, *reversed(session.context.pages))
            if page and not page.is_closed()
        ]
        if not session.plan.real_focus:
            return pages[0] if pages else None

        # A picture of a hidden tab paints its frames: the page sees 'visibility-state' entries that
        # no person makes.
        for page in dict.fromkeys(pages):
            visibility: str = await page.evaluate(FOCUS_VISIBILITY_SCRIPT)
            if visibility != FOCUS_HIDDEN_STATE:
                return page

        return None

    async def _shoot(self, page: Page) -> bytes:
        """
        Take a picture of a tab over CDP, page.screenshot() brings the tab to the front.
        """
        async with TabDevtools.attach(page) as devtools:
            # Trap: with 'clip' a tab in the background reads the size of the picture in outerWidth,
            # 504 instead of 1600, and another screenY after each one.
            answer: dict = await devtools.send(
                'Page.captureScreenshot',
                {'format': 'jpeg', 'quality': 60, 'optimizeForSpeed': True},
            )

        return base64.b64decode(answer['data'])

    async def _shoot_run(self, run: AiRun) -> bytes:
        """
        Take a picture of the tab where the AI works, an empty one when the browser hides it.
        """
        agent: Agent | None = self.state.ai.agent_by_run_id.get(
            run.run_id,
        )
        if not agent:
            return b''

        cast: TabCast = TabCast(page=agent.reader.page, side=self.full_side)
        try:
            await cast.start()
            frame: CastFrame | None = await cast.wait_frame()

        finally:
            background_tasks.create(cast.stop())

        return frame.picture if frame else b''

    async def _shoot_front_page(self, session: BrowserSession) -> bytes:
        """
        Take a picture of what a person would see, an empty one when the browser hides all tabs.
        """
        profile_id: str = session.profile.profile_id
        run: AiRun | None = self.state.find_working_run(profile_id)
        if run:
            return await self._shoot_run(run)

        page: Page | None = await self._find_front_page(session)

        return await self._shoot(page) if page else b''

    async def _shoot_in_slot(
        self,
        session: BrowserSession,
        slots: asyncio.Semaphore,
    ) -> bytes:
        """
        Take a picture in a slot, a slow page waits for its answer without it.
        """
        async with slots:
            shot: asyncio.Task[bytes] = asyncio.create_task(
                self._shoot_front_page(session),
            )
            await asyncio.wait([shot], timeout=self.slot_time_s)
        # Trap: an open alert() holds the answer of 'Page.captureScreenshot'.
        async with asyncio.timeout(self.answer_timeout_s):
            return await shot

    async def _take(self, profile_id: str, session: BrowserSession):
        """
        Take the next picture of a profile, the last one stays when its page does not answer.
        """
        is_silent: bool = bool(
            self._find_silent_page(profile_id=profile_id, session=session),
        )
        try:
            full: bytes = await self._shoot_in_slot(
                session=session,
                slots=self.silent_slots if is_silent else self.slots,
            )

        except TimeoutError:
            self.silent_page_by_id[profile_id] = SilentPage(
                started_at=session.started_at,
                asked_at=monotonic(),
            )
            return

        except PlaywrightError:
            return

        self.silent_page_by_id.pop(profile_id, None)
        if not full:
            return

        small: bytes = await asyncio.to_thread(self._shrink, full)
        self.picture_by_id = {
            running_id: picture
            for running_id, picture in self.picture_by_id.items()
            if self.state.manager.is_running(running_id)
        }
        self.picture_by_id[profile_id] = LivePicture(
            started_at=session.started_at,
            taken_at=monotonic(),
            full=full,
            small=small,
        )

    def _is_fresh(self, profile_id: str) -> bool:
        """
        Check if a picture is new enough, a warm-up is asked less often.
        """
        picture: LivePicture | None = self.picture_by_id.get(profile_id)
        if not picture:
            return False

        is_busy: bool = self.state.warm_up.is_busy(profile_id)
        time_s: float = self.busy_time_s if is_busy else self.fresh_time_s

        return monotonic() - picture.taken_at < time_s

    def _read_run_picture(self, run: AiRun) -> bytes | None:
        """
        Read the last screenshot of a run.
        """
        name: str | None = RunPictures.find_last(run)
        if not name:
            return None

        path: Path = self.state.ai.get_run_folder(run) / name

        return path.read_bytes() if path.is_file() else None

    async def find(self, profile_id: str) -> LivePicture | None:
        """
        Return the picture of a running profile, a new one when the last is old.
        """
        session: BrowserSession | None = self.state.manager.get_session(
            profile_id,
        )
        if not session:
            return None

        picture: LivePicture | None = self.picture_by_id.get(profile_id)
        if picture and picture.started_at != session.started_at:
            self.picture_by_id.pop(profile_id)
        shot: asyncio.Task[None] | None = self.shot_by_id.get(profile_id)
        silent_page: SilentPage | None = self._find_silent_page(
            profile_id=profile_id,
            session=session,
        )
        is_due: bool = (
            monotonic() - silent_page.asked_at >= self.silent_time_s
            if silent_page
            else not self._is_fresh(profile_id)
        )
        if not shot and is_due:
            shot = asyncio.create_task(
                self._take(profile_id=profile_id, session=session),
            )
            self.shot_by_id[profile_id] = shot
            shot.add_done_callback(
                lambda _: self.shot_by_id.pop(profile_id, None),
            )
        # Chrome opens six connections to '127.0.0.1:8188': six silent pages would hold them all.
        if shot and not silent_page:
            await asyncio.wait([shot], timeout=self.request_time_s)

        return self.picture_by_id.get(profile_id)

    async def serve(self, profile_id: str, size: str) -> Response:
        """
        Return the picture of a profile, an empty answer when there is none.
        """
        run: AiRun | None = self.state.find_working_run(profile_id)
        picture: LivePicture | None = await self.find(profile_id)
        body: bytes | None = None
        if picture:
            body = picture.full if size == 'full' else picture.small
        elif run:
            body = self._read_run_picture(run)
        if not body:
            return Response(status_code=204)

        return Response(
            content=body,
            media_type='image/jpeg',
            headers={'Cache-Control': 'no-store'},
        )

    def register(self, app: FastAPI):
        """
        Add the address of the pictures to the app.
        """
        app.add_api_route(
            '/live-pictures/{profile_id}/{size}',
            self.serve,
            methods=['GET'],
            include_in_schema=False,
        )
