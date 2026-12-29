import asyncio
import base64
import io
from pathlib import Path
from time import monotonic

from fastapi import FastAPI
from patchright.async_api import (
    Error as PlaywrightError,
    Page,
)
from PIL import Image
from starlette.responses import Response

from antidetect.ai.structures import AiRun
from antidetect.constants import FOCUS_HIDDEN_STATE, FOCUS_VISIBILITY_SCRIPT
from antidetect.gui.run_pictures import RunPictures
from antidetect.gui.state import GuiState
from antidetect.gui.structures import LivePicture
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
        self.fresh_time_s: float = 3.0
        self.busy_time_s: float = 20.0
        self.silent_at_by_id: dict[str, float] = {}
        self.silent_time_s: float = 15.0
        self.answer_timeout_s: float = 5.0
        self.small_side: int = 720

    @staticmethod
    def generate_url(profile_id: str, size: str) -> str:
        """
        Generate the address of the picture of a profile: '/live-pictures/1f3c9a7e/small'.
        """
        return f'/live-pictures/{profile_id}/{size}'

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

    async def _take(self, profile_id: str, session: BrowserSession):
        """
        Take the next picture of a profile, the last one stays when its page does not answer.
        """
        async with self.slots:
            try:
                async with asyncio.timeout(self.answer_timeout_s):
                    page: Page | None = await self._find_front_page(session)
                    # Trap: an open alert() holds the answer of 'Page.captureScreenshot'.
                    full: bytes = await self._shoot(page) if page else b''

            except TimeoutError:
                self.silent_at_by_id[profile_id] = monotonic()
                return

            except PlaywrightError:
                return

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
        Check if a picture is new enough, a warm-up and a silent page are asked less often.
        """
        silent_at: float | None = self.silent_at_by_id.get(profile_id)
        if silent_at and monotonic() - silent_at < self.silent_time_s:
            return True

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
        if not shot and not self._is_fresh(profile_id):
            shot = asyncio.create_task(
                self._take(profile_id=profile_id, session=session),
            )
            self.shot_by_id[profile_id] = shot
            shot.add_done_callback(
                lambda _: self.shot_by_id.pop(profile_id, None),
            )
        if shot:
            await asyncio.wait([shot])

        return self.picture_by_id.get(profile_id)

    async def serve(self, profile_id: str, size: str) -> Response:
        """
        Return the picture of a profile, an empty answer when there is none.
        """
        run: AiRun | None = self.state.find_working_run(profile_id)
        body: bytes | None = None
        if run:
            body = self._read_run_picture(run)
        else:
            picture: LivePicture | None = await self.find(profile_id)
            if picture:
                body = picture.full if size == 'full' else picture.small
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
