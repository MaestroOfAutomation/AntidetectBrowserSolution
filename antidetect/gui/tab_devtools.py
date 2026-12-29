import asyncio
import contextlib
from collections.abc import AsyncIterator

from nicegui import background_tasks
from patchright.async_api import (
    CDPSession,
    Error as PlaywrightError,
    Page,
)


class TabDevtools:
    """
    DevTools of a tab for a few commands.
    """

    @staticmethod
    async def _detach(devtools: CDPSession):
        """
        Let a tab go.
        """
        with contextlib.suppress(PlaywrightError, TimeoutError):
            async with asyncio.timeout(5.0):
                await devtools.detach()

    @classmethod
    @contextlib.asynccontextmanager
    async def attach(cls, page: Page) -> AsyncIterator[CDPSession]:
        """
        Attach to a tab until the end of the block.
        """
        devtools: CDPSession = await page.context.new_cdp_session(page)
        try:
            yield devtools

        finally:
            # Trap: 'detach()' of a tab with an open alert() or 'while (true)' waits for the page.
            background_tasks.create(cls._detach(devtools))
