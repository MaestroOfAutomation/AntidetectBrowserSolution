import asyncio

from patchright.async_api import (
    ElementHandle,
    Error as PlaywrightError,
    Frame,
    JSHandle,
    Page,
)
from pydantic import JsonValue

SCRIPT_TIMEOUT_S = 5.0


class PageScripts:
    """
    Questions to a page, a page that hangs gets some seconds for the answer.
    """

    @staticmethod
    async def read(
        owner: Page | Frame | JSHandle,
        script: str,
        argument: JsonValue = None,
    ) -> JsonValue:
        """
        Return what a script finds out about a page.
        """
        for left_count in range(2, -1, -1):
            try:
                async with asyncio.timeout(SCRIPT_TIMEOUT_S):
                    return await owner.evaluate(script, argument)

            except PlaywrightError as error:
                # 'Execution context was destroyed': a page that checks its guest opens again.
                if not left_count or 'context was destroyed' not in error.message:
                    raise

            await asyncio.sleep(1.0)

    @staticmethod
    async def find(
        owner: Page | Frame | JSHandle,
        script: str,
        argument: JsonValue = None,
    ) -> JSHandle:
        """
        Return the elements that a script finds on a page.
        """
        async with asyncio.timeout(SCRIPT_TIMEOUT_S):
            return await owner.evaluate_handle(script, argument)

    @staticmethod
    async def find_element(
        owner: Page | Frame | JSHandle,
        script: str,
        argument: JsonValue = None,
    ) -> ElementHandle | None:
        """
        Return the element that a script finds on a page, None without one.
        """
        async with asyncio.timeout(SCRIPT_TIMEOUT_S):
            found: JSHandle = await owner.evaluate_handle(script, argument)

        return found.as_element()
