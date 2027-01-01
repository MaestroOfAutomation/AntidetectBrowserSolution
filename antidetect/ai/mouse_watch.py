import asyncio
import contextlib
from collections.abc import AsyncIterator
from time import monotonic

from loguru import logger
from patchright.async_api import (
    BrowserContext,
    CDPSession,
    Error as PlaywrightError,
    Page,
)

from antidetect.ai.constants import MOUSE_COLOR
from antidetect.ai.structures import MouseTrail, Point
from antidetect.humanize import leave_mouse, listen_to_mouse


class MouseWatch:
    """
    Way of the mouse of a task over the last screenshot, with a circle in the window of a profile.
    """

    def __init__(self, context: BrowserContext):
        self.context: BrowserContext = context
        self.is_shown: bool = False
        self.is_painted: bool = False
        self.page: Page | None = None
        self.place: Point | None = None
        self.trail: MouseTrail = MouseTrail()
        self.press_count: int = 0
        self.session: CDPSession | None = None
        self.painter: asyncio.Task[None] | None = None
        self.paint_lock: asyncio.Lock = asyncio.Lock()
        self.has_moved: asyncio.Event = asyncio.Event()
        self.is_pressed: bool = False
        self.release_timer: asyncio.TimerHandle | None = None
        self.press_s: float = 0.25
        self.radius: int = 9
        self.press_radius: int = 15
        self.paint_interval_s: float = 0.016
        self.leave_timeout_s: float = 2.0

    def start_trail(self):
        """
        Begin the way of the mouse again for a new screenshot.
        """
        self.trail = MouseTrail(points=[self.place] if self.place else [])

    def move(self, x: float, y: float):
        """
        Follow the mouse to a place of the window.
        """
        self.place = Point(x, y)
        if not self.trail.is_over:
            self.trail.points.append(self.place)
            self.trail.is_drawn = False
        self.has_moved.set()

    def _release(self):
        """
        End a press of a button.
        """
        self.is_pressed = False
        self.has_moved.set()

    def press(self):
        """
        Mark a press of a button where the mouse stands.
        """
        if self.place and not self.trail.is_over:
            self.trail.presses.append(self.place)
            self.trail.is_drawn = False
        if self.release_timer:
            self.release_timer.cancel()
        self.press_count += 1
        self.is_pressed = True
        self.release_timer = asyncio.get_running_loop().call_later(self.press_s, self._release)
        self.has_moved.set()

    def scroll(self):
        """
        End the way of the mouse over the screenshot.
        """
        self.trail.is_over = True

    async def _paint(self):
        """
        Draw a circle at the mouse over the page, one that nobody sees before the first move.
        """
        radius: int = self.press_radius if self.is_pressed else self.radius
        x, y = (max(0, round(side)) for side in self.place or (0.0, 0.0))
        red, green, blue = bytes.fromhex(MOUSE_COLOR.removeprefix('#'))
        # Trap: after `Overlay.enable`, which `highlightQuad` needs, a page gets each move at once,
        # not with the next frame. This command draws without it.
        await self.session.send(
            'Overlay.setShowDisplayCutout',
            {
                'displayCutoutConfig': {
                    'rect': {
                        'x': max(0, x - radius),
                        'y': max(0, y - radius),
                        'width': 2 * radius,
                        'height': 2 * radius,
                    },
                    'shape': 'circle',
                    'cx': x,
                    'cy': y,
                    'radius': radius,
                    'contentColor': {
                        'r': red,
                        'g': green,
                        'b': blue,
                        'a': 0.7 if self.place else 0.0,
                    },
                },
            },
        )
        self.is_painted = True

    async def _paint_worker(self):
        """
        Keep the circle at the mouse until the task leaves the tab.
        """
        while True:
            await self.has_moved.wait()
            self.has_moved.clear()
            started_at: float = monotonic()
            async with self.paint_lock:
                try:
                    await self._paint()

                except PlaywrightError as error:
                    # A closed tab, or an old Chrome without this command.
                    logger.debug('Mouse not drawn', error=str(error))
                    return

            # Chrome without a graphics card draws a circle for 200 ms when the computer is busy.
            paint_s: float = monotonic() - started_at
            await asyncio.sleep(max(self.paint_interval_s, 4.0 * paint_s))

    @contextlib.asynccontextmanager
    async def hide(self) -> AsyncIterator[None]:
        """
        Take the circle off the page while the model gets its screenshot.
        """
        async with self.paint_lock:
            was_painted: bool = self.is_painted
            if was_painted:
                await self.session.send('Overlay.setShowDisplayCutout')
                self.is_painted = False
            yield

        if was_painted:
            self.has_moved.set()

    async def leave(self):
        """
        Take the circle off the tab and let its mouse go.
        """
        if self.page:
            leave_mouse(page=self.page, listener=self)
        if self.painter:
            self.painter.cancel()
        if self.session:
            # Chrome answers for a closed tab with an error, for a crashed one never.
            with contextlib.suppress(PlaywrightError, TimeoutError):
                async with asyncio.timeout(self.leave_timeout_s):
                    await self.session.detach()
        self.page = None
        self.place = None
        self.painter = None
        self.session = None
        self.is_painted = False

    async def follow(self, page: Page):
        """
        Watch the mouse of the tab that the task goes on in.
        """
        if page is self.page:
            return

        await self.leave()
        self.page = page
        listen_to_mouse(page=page, listener=self)
        if self.is_shown:
            self.session = await self.context.new_cdp_session(page)
            # Trap: the first circle on a page stops its scripts for 30-120 ms. Chrome draws one now
            # that nobody sees, or a page could tie the pause to the first move of the mouse.
            self.has_moved.set()
            self.painter = asyncio.create_task(self._paint_worker())
