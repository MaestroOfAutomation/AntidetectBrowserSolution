import asyncio
from time import monotonic

from fastapi import FastAPI, Request
from loguru import logger
from nicegui import background_tasks
from patchright.async_api import (
    Error as PlaywrightError,
    Page,
)
from starlette.responses import Response

from antidetect.ai.mouse_watch import MouseWatch
from antidetect.ai.page_drivers import PageDrivers
from antidetect.ai.page_reader import PageReader
from antidetect.ai.structures import CastFrame, Point
from antidetect.ai.tab_cast import TabCast
from antidetect.gui.constants import SCREEN_SIDE_BY_SIZE
from antidetect.gui.structures import ScreenSize


class PageScreen:
    """
    Live pictures of the page of an open profile, for as long as somebody looks.
    """

    def __init__(self, drivers: PageDrivers, profile_id: str):
        self.drivers: PageDrivers = drivers
        self.profile_id: str = profile_id
        self.cast: TabCast | None = None
        self.frame: CastFrame | None = None
        self.frame_count: int = 0
        self.asked_at_by_side: dict[int, float] = {}
        self.follower: asyncio.Task[None] | None = None
        self.looked_for_front_at: float = 0.0
        self.look_time_s: float = 2.0
        self.follow_interval_s: float = 0.1
        self.front_interval_s: float = 1.0
        self.start_timeout_s: float = 5.0
        self.watch_pause_s: float = 0.1
        self.drive_pause_s: float = 0.03

    def _determine_side(self) -> int:
        """
        Return the longest side that somebody looks at now, 0 when nobody does.
        """
        now: float = monotonic()

        return max(
            (
                side
                for side, asked_at in self.asked_at_by_side.items()
                if now - asked_at < self.look_time_s
            ),
            default=0,
        )

    @property
    def is_watched(self) -> bool:
        """
        Check if somebody looks at the pictures now.
        """
        return self._determine_side() > 0

    def _leave(self):
        """
        End the pictures of the tab.
        """
        if self.cast:
            background_tasks.create(self.cast.stop())
        self.cast = None

    async def _find_page(self) -> Page | None:
        """
        Return the tab where the AI works or the person drives, else the one in front.
        """
        reader: PageReader | None = self.drivers.find_reader(self.profile_id)
        if not reader:
            return None

        has_hand: bool = bool(
            self.drivers.find_agent(self.profile_id)
            or self.drivers.find_driver(self.profile_id),
        )
        known_s: float = monotonic() - self.looked_for_front_at
        is_late: bool = known_s > self.front_interval_s
        if not has_hand and is_late:
            self.looked_for_front_at = monotonic()
            front_page: Page | None = await self.drivers.find_front_page(
                self.profile_id,
            )
            reader.page = front_page or reader.page

        return reader.page

    async def _follow(self, side: int):
        """
        Take pictures of the tab where somebody works now.
        """
        page: Page | None = await self._find_page()
        is_same: bool = (
            self.cast is not None
            and self.cast.page is page
            and self.cast.side == side
        )
        if not page or page.is_closed():
            return

        if not is_same:
            self._leave()
            self.cast = TabCast(page=page, side=side)
        is_driven: bool = bool(self.drivers.find_driver(self.profile_id))
        self.cast.interval_s = (
            self.drive_pause_s
            if is_driven
            else self.watch_pause_s
        )
        if is_same:
            return

        try:
            async with asyncio.timeout(self.start_timeout_s):
                await self.cast.start()

        except (PlaywrightError, TimeoutError) as error:
            logger.debug('Screen of a page not shown', error=str(error))
            self._leave()

    async def _follow_worker(self):
        """
        Go from tab to tab with the one who works there until nobody looks.
        """
        try:
            while side := self._determine_side():
                await self._follow(side)
                await asyncio.sleep(self.follow_interval_s)

        finally:
            self._leave()
            self.frame = None
            self.follower = None

    def look(self, side: int):
        """
        Keep the pictures coming, the first look starts them.
        """
        self.asked_at_by_side[side] = monotonic()
        if not self.follower:
            self.follower = background_tasks.create(self._follow_worker())
        if self.cast and self.cast.frame and self.cast.frame is not self.frame:
            self.frame = self.cast.frame
            self.frame_count += 1

    def generate_mark(self) -> str:
        """
        Generate the number of the picture, the size of its page and the place of the mouse.

        '12 1280 720 0.2873 0.3714 2'
        """
        reader: PageReader | None = self.drivers.find_reader(self.profile_id)
        if not reader or not self.frame or not self.cast or self.cast.is_hidden:
            return ''

        mark: str = f'{self.frame_count} {self.frame.width:g} {self.frame.height:g}'
        mouse: MouseWatch = reader.mouse
        # Chrome with a window paints the circle of 'Overlay.setShowDisplayCutout' into the picture.
        has_own_mark: bool = mouse.is_shown or mouse.page is not self.cast.page
        if has_own_mark or not mouse.place:
            return mark

        left: float = mouse.place.x / self.frame.width
        top: float = mouse.place.y / self.frame.height

        return f'{mark} {left:.4f} {top:.4f} {mouse.press_count}'


class PageScreens:
    """
    Live screens of the open profiles, each has an address in the app.
    """

    def __init__(self, drivers: PageDrivers):
        self.drivers: PageDrivers = drivers
        self.screen_by_profile: dict[str, PageScreen] = {}
        self.news_time_s: float = 5.0
        self.news_interval_s: float = 0.04

    @staticmethod
    def generate_url(profile_id: str, size: ScreenSize) -> str:
        """
        Generate the address of the screen of a profile: '/page-screens/1f3c9a7e/small'.
        """
        return f'/page-screens/{profile_id}/{size}'

    def is_watched(self, profile_id: str) -> bool:
        """
        Check if somebody looks at the page of a profile now.
        """
        screen: PageScreen | None = self.screen_by_profile.get(profile_id)

        return screen is not None and screen.is_watched

    def find_share(self, profile_id: str, place: Point) -> Point | None:
        """
        Return a place of the page in shares of its picture: (640, 180) -> (0.5, 0.25).
        """
        screen: PageScreen | None = self.screen_by_profile.get(profile_id)
        if not screen or not screen.frame:
            return None

        return Point(
            x=place.x / screen.frame.width,
            y=place.y / screen.frame.height,
        )

    def _find_screen(self, profile_id: str) -> PageScreen | None:
        """
        Return the screen of a profile while its browser is open.
        """
        if not self.drivers.find_reader(profile_id):
            self.screen_by_profile.pop(profile_id, None)
            return None

        return self.screen_by_profile.setdefault(
            profile_id,
            PageScreen(drivers=self.drivers, profile_id=profile_id),
        )

    async def _wait_news(
        self,
        request: Request,
        profile_id: str,
        side: int,
        seen: str,
    ) -> tuple[str, PageScreen | None]:
        """
        Wait until the screen shows something else than what the window has seen.
        """
        deadline: float = monotonic() + self.news_time_s
        while True:
            screen: PageScreen | None = self._find_screen(profile_id)
            if not screen:
                return '', None

            screen.look(side)
            mark: str = screen.generate_mark()
            is_late: bool = monotonic() > deadline
            if mark != seen or is_late or await request.is_disconnected():
                return mark, screen

            await asyncio.sleep(self.news_interval_s)

    async def serve(
        self,
        request: Request,
        profile_id: str,
        size: ScreenSize,
        seen: str = '',
    ) -> Response:
        """
        Return the next picture of a page, or only the place of its mouse when nothing else is new.
        """
        # A page of another port sends 'Sec-Fetch-Site: same-site' for '<img src="http://127.0.0.1:8188/…">'.
        if request.headers.get('sec-fetch-site', 'same-origin') != 'same-origin':
            return Response(status_code=403)

        mark, screen = await self._wait_news(
            request=request,
            profile_id=profile_id,
            side=SCREEN_SIDE_BY_SIZE[size],
            seen=seen,
        )
        if not mark:
            return Response(status_code=204, headers={'Cache-Control': 'no-store'})

        headers: dict[str, str] = {'Cache-Control': 'no-store', 'x-screen': mark}
        if mark.partition(' ')[0] == seen.partition(' ')[0]:
            return Response(status_code=204, headers=headers)

        return Response(
            content=screen.frame.picture,
            media_type='image/jpeg',
            headers=headers,
        )

    def register(self, app: FastAPI):
        """
        Add the address of the screens to the app.
        """
        app.add_api_route(
            '/page-screens/{profile_id}/{size}',
            self.serve,
            methods=['GET'],
            include_in_schema=False,
        )
