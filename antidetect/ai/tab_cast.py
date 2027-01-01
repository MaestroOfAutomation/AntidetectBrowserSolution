import asyncio
import base64
import contextlib

from loguru import logger
from patchright.async_api import (
    CDPSession,
    Error as PlaywrightError,
    Page,
)

from antidetect.ai.structures import CastFrame


class TabCast:
    """
    Pictures of a tab that Chrome sends by itself each time the tab has changed.
    """

    def __init__(self, page: Page, side: int):
        self.page: Page = page
        self.side: int = side
        self.frame: CastFrame | None = None
        self.is_hidden: bool = False
        self.has_news: asyncio.Event = asyncio.Event()
        self.taken_numbers: asyncio.Queue[int] = asyncio.Queue()
        self.devtools: CDPSession | None = None
        self.asker: asyncio.Task[None] | None = None
        self.interval_s: float = 0.1
        self.leave_timeout_s: float = 5.0

    def _receive_frame(self, event: dict):
        """
        Keep the newest picture: {"data": "/9j/4A…", "metadata": {"deviceWidth": 1280}, …}.
        """
        metadata: dict = event['metadata']
        self.frame = CastFrame(
            picture=base64.b64decode(event['data']),
            width=metadata['deviceWidth'],
            height=metadata['deviceHeight'],
        )
        self.has_news.set()
        self.taken_numbers.put_nowait(event['sessionId'])

    def _receive_visibility(self, event: dict):
        """
        Remember if Chrome hides the tab, such a tab has no pictures.
        """
        self.is_hidden = not event['visible']
        self.has_news.set()

    async def _ask_worker(self):
        """
        Ask for the next picture after a pause, Chrome sends the newest one then.
        """
        while True:
            number: int = await self.taken_numbers.get()
            await asyncio.sleep(self.interval_s)
            try:
                await self.devtools.send(
                    'Page.screencastFrameAck',
                    {'sessionId': number},
                )

            except PlaywrightError as error:
                logger.debug('Tab sends no more pictures', error=str(error))
                return

    async def start(self):
        """
        Begin to get pictures, the first one comes at once.
        """
        self.devtools = await self.page.context.new_cdp_session(self.page)
        self.devtools.on('Page.screencastFrame', self._receive_frame)
        self.devtools.on(
            'Page.screencastVisibilityChanged',
            self._receive_visibility,
        )
        self.asker = asyncio.create_task(self._ask_worker())
        # Trap: 'Page.captureScreenshot' makes Chrome draw the page again: requestAnimationFrame()
        # misses frames, a hidden tab gets {"entryType": "visibility-state"}. This command does not.
        await self.devtools.send(
            'Page.startScreencast',
            {
                'format': 'jpeg',
                'quality': 60,
                'maxWidth': self.side,
                'maxHeight': self.side,
                'maxFramesInFlight': 1,
                'sendLastFrame': True,
            },
        )

    async def stop(self):
        """
        Let the tab go.
        """
        if self.asker:
            self.asker.cancel()
        if not self.devtools:
            return

        # Trap: 'detach()' of a tab with an open alert() or 'while (true)' waits for the page.
        with contextlib.suppress(PlaywrightError, TimeoutError):
            async with asyncio.timeout(self.leave_timeout_s):
                await self.devtools.send('Page.stopScreencast')
                await self.devtools.detach()

    async def wait_frame(self) -> CastFrame | None:
        """
        Return the first picture, None for a tab that Chrome hides.
        """
        while not self.frame and not self.is_hidden:
            self.has_news.clear()
            await self.has_news.wait()

        return self.frame

    @classmethod
    async def prepare(cls, page: Page):
        """
        Take a picture of an empty tab before a site is there.
        """
        # Trap: the first 'Page.startScreencast' of a browser stops requestAnimationFrame() of its
        # page for 100 ms, the next ones do not.
        cast: TabCast = cls(page=page, side=960)
        with contextlib.suppress(PlaywrightError, TimeoutError):
            async with asyncio.timeout(1.0):
                await cast.start()
                await cast.wait_frame()
        await cast.stop()
