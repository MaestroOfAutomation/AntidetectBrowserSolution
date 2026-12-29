import asyncio
from math import ceil

from loguru import logger
from patchright.async_api import (
    CDPSession,
    Error as PlaywrightError,
    Page,
)

from antidetect.gui.formatter import Formatter
from antidetect.gui.state import GuiState
from antidetect.gui.structures import OpenWindow, WindowLayout, WindowPlace
from antidetect.gui.tab_devtools import TabDevtools
from antidetect.launcher import BrowserSession


class WindowPlanner:
    """
    Places for windows that keep their size: sites know the size of a window.
    """

    def __init__(self, screen: WindowPlace):
        self.screen: WindowPlace = screen
        self.gap: int = 8
        self.least_step: int = 48
        self.cascade_step: int = 32
        self.least_cascade: int = 6

    @staticmethod
    def _determine_step(free: int, size: int, count: int, gap: int) -> float:
        """
        Return how far from each other windows stand in a line, side by side when they fit.
        """
        if count < 2:
            return 0.0

        return min(free / (count - 1), size + gap)

    def _choose_columns(self, count: int, width: int, height: int) -> int:
        """
        Return in how many columns the windows cover each other the least, 0 when they do not fit.
        """
        best_columns: int = 0
        best_share: float = 0.0
        for columns in range(1, count + 1):
            rows: int = ceil(count / columns)
            share: float = 1.0
            is_seen: bool = True
            for free, size, line in (
                (self.screen.width - width, width, columns),
                (self.screen.height - height, height, rows),
            ):
                if line < 2:
                    continue

                step: float = self._determine_step(
                    free=free,
                    size=size,
                    count=line,
                    gap=self.gap,
                )
                is_seen = is_seen and step >= self.least_step
                share *= min(1.0, step / size)
            if is_seen and share >= best_share:
                best_columns, best_share = columns, share

        return best_columns

    def _cascade(self, sizes: list[tuple[int, int]]) -> list[tuple[int, int]]:
        """
        Return places one after another down the diagonal, from the corner again at the edge.
        """
        places: list[tuple[int, int]] = []
        for index, (width, height) in enumerate(sizes):
            free: int = min(
                self.screen.width - width,
                self.screen.height - height,
            )
            steps: int = max(self.least_cascade, free // self.cascade_step + 1)
            offset: int = index % steps * self.cascade_step
            places.append((self.screen.left + offset, self.screen.top + offset))

        return places

    def plan(
        self,
        sizes: list[tuple[int, int]],
        layout: WindowLayout,
    ) -> list[tuple[int, int]]:
        """
        Return the left and the top of each window.
        """
        width: int = max(size[0] for size in sizes)
        height: int = max(size[1] for size in sizes)
        columns: int = len(sizes)
        if layout is WindowLayout.GRID:
            columns = self._choose_columns(
                count=len(sizes),
                width=width,
                height=height,
            )
        if not columns:
            return self._cascade(sizes)

        left_step: float = self._determine_step(
            free=max(0, self.screen.width - width),
            size=width,
            count=columns,
            gap=self.gap,
        )
        if columns > 1 and left_step < self.least_step:
            return self._cascade(sizes)

        top_step: float = self._determine_step(
            free=max(0, self.screen.height - height),
            size=height,
            count=ceil(len(sizes) / columns),
            gap=self.gap,
        )

        return [
            (
                self.screen.left + round(index % columns * left_step),
                self.screen.top + round(index // columns * top_step),
            )
            for index in range(len(sizes))
        ]


class ProfileWindows:
    """
    Windows of the running profiles on the screen of this computer.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state
        self.answer_timeout_s: float = 3.0

    @staticmethod
    def has_window(session: BrowserSession) -> bool:
        """
        Check if a person can see the window of a browser, nobody sees a virtual display.
        """
        return (
            not session.plan.headless
            and not session.display
            and not session.is_windowless
        )

    def list_sessions(self) -> list[BrowserSession]:
        """
        Return the running browsers with a window by the name of their profiles.
        """
        sessions: list[BrowserSession | None] = [
            self.state.manager.get_session(profile.profile_id)
            for profile in self.state.manager.store.list_profiles()
        ]

        return sorted(
            (
                session
                for session in sessions
                if session and self.has_window(session)
            ),
            key=lambda session: Formatter.sort_name(session.profile.name),
        )

    @staticmethod
    def _find_page(session: BrowserSession) -> Page:
        """
        Return the tab that has opened a page last, its window comes forward with it.
        """
        page: Page | None = session.last_page
        if page and not page.is_closed():
            return page

        if not session.context.pages:
            raise PlaywrightError('The browser has no tab')

        return session.context.pages[-1]

    @staticmethod
    async def _read_window(
        devtools: CDPSession,
    ) -> tuple[int, WindowPlace, str]:
        """
        Return the id of the window of a tab, its place and its state: 'normal' or 'minimized'.
        """
        window: dict = await devtools.send('Browser.getWindowForTarget')
        bounds: dict = window['bounds']
        place: WindowPlace = WindowPlace(
            left=bounds['left'],
            top=bounds['top'],
            width=bounds['width'],
            height=bounds['height'],
        )

        return window['windowId'], place, bounds['windowState']

    @staticmethod
    async def _read_screen(devtools: CDPSession) -> WindowPlace:
        """
        Return the main display without the bars of the system.
        """
        # Trap: 'screen.availWidth' of a page in ABS is the one of its device, 1536 on 2560 points.
        answer: dict = await devtools.send('Emulation.getScreenInfos')
        screen: dict = next(screen for screen in answer['screenInfos'] if screen['isPrimary'])

        return WindowPlace(
            left=screen['availLeft'],
            top=screen['availTop'],
            width=screen['availWidth'],
            height=screen['availHeight'],
        )

    async def show(self, session: BrowserSession):
        """
        Bring the window of a profile over the others.
        """
        page: Page = self._find_page(session)
        async with (
            asyncio.timeout(self.answer_timeout_s),
            TabDevtools.attach(page) as devtools,
        ):
            window_id, _, window_state = await self._read_window(devtools)
            if window_state == 'minimized':
                await devtools.send(
                    'Browser.setWindowBounds',
                    {'windowId': window_id, 'bounds': {'windowState': 'normal'}},
                )
            await page.bring_to_front()

    async def _find_window(self, session: BrowserSession) -> OpenWindow | None:
        """
        Return the window of a profile with its screen, None for one that cannot move.
        """
        try:
            async with (
                asyncio.timeout(self.answer_timeout_s),
                TabDevtools.attach(self._find_page(session)) as devtools,
            ):
                window_id, place, window_state = (
                    await self._read_window(devtools)
                )
                screen: WindowPlace = await self._read_screen(devtools)

        except (PlaywrightError, TimeoutError) as error:
            logger.warning(
                'Window not found',
                profile=session.profile.name,
                error=str(error),
            )
            return None

        # Trap: Chrome opens a minimized window again when 'Browser.setWindowBounds' moves it.
        if window_state != 'normal':
            return None

        return OpenWindow(
            session=session,
            window_id=window_id,
            size=(place.width, place.height),
            screen=screen,
        )

    async def _move(self, window: OpenWindow, left: int, top: int) -> bool:
        """
        Move a window and bring it over the others, return whether it has moved.
        """
        try:
            page: Page = self._find_page(window.session)
            async with (
                asyncio.timeout(self.answer_timeout_s),
                TabDevtools.attach(page) as devtools,
            ):
                await devtools.send(
                    'Browser.setWindowBounds',
                    {
                        'windowId': window.window_id,
                        'bounds': {'left': left, 'top': top},
                    },
                )
                await page.bring_to_front()

        except (PlaywrightError, TimeoutError) as error:
            logger.warning(
                'Window not moved',
                profile=window.session.profile.name,
                error=str(error),
            )
            return False

        return True

    async def arrange(self, layout: WindowLayout) -> int:
        """
        Move the windows of the running profiles next to each other, return how many have moved.
        """
        opened: list[OpenWindow] = [
            window
            for session in self.list_sessions()
            if (window := await self._find_window(session))
        ]
        if not opened:
            return 0

        corners: list[tuple[int, int]] = WindowPlanner(opened[0].screen).plan(
            sizes=[window.size for window in opened],
            layout=layout,
        )

        return sum([
            await self._move(window=window, left=left, top=top)
            for window, (left, top) in zip(opened, corners, strict=True)
        ])
