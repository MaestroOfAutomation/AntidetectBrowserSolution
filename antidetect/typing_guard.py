import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from patchright.async_api import (
    ElementHandle,
    Error as PlaywrightError,
    Frame,
)

from antidetect.constants import FOCUSED_FRAME_JS, TYPING_PLACE_JS
from antidetect.humanize import watch_keys


class TypingStoppedError(ValueError):
    """
    Field, page or focus of a secret text is gone, the rest of the text is not typed.
    """


class FocusTakenError(TypingStoppedError):
    """
    Another frame has the focus of a secret text, it can have got a letter of it.
    """


class TypingGuard:
    """
    Guard that lets each key of a secret text only into the checked field of the checked document.
    """

    def __init__(
        self,
        text_field: ElementHandle,
        is_allowed: Callable[[str], bool],
        is_row: bool = False,
    ):
        self.text_field: ElementHandle = text_field
        self.is_allowed: Callable[[str], bool] = is_allowed
        self.is_row: bool = is_row
        self.frame_elements: list[ElementHandle] = []
        self.answer_limit_s: float = 10.0

    async def _find_frames(self):
        """
        Find the elements of the frames around the field.
        """
        frame: Frame | None = await self.text_field.owner_frame()
        while frame and frame.parent_frame:
            self.frame_elements.append(await frame.frame_element())
            frame = frame.parent_frame

    async def _is_in_place(self) -> bool:
        """
        Check the site of the document with the field and where the next key goes.
        """
        # After a navigation it raises 'Execution context was destroyed'.
        origin, is_focused, is_taken = await self.text_field.evaluate(
            TYPING_PLACE_JS,
            self.is_row,
        )
        for element in self.frame_elements:
            is_taken = is_taken or not await element.evaluate(FOCUSED_FRAME_JS)
        if is_taken:
            raise FocusTakenError('Another frame of the page has the focus.')

        return is_focused and self.is_allowed(origin)

    async def check(self):
        """
        Stop the typing when the next key would go to another place.
        """
        try:
            async with asyncio.timeout(self.answer_limit_s):
                is_in_place: bool = await self._is_in_place()

        except (PlaywrightError, TimeoutError):
            is_in_place = False
        if not is_in_place:
            raise TypingStoppedError('The page has changed, nothing else is typed.')

    @asynccontextmanager
    async def watch(self) -> AsyncIterator[None]:
        """
        Check the place before each key that is pressed inside.
        """
        try:
            await self._find_frames()

        except PlaywrightError:
            raise TypingStoppedError('The page has changed, nothing is typed.') from None

        with watch_keys(self.check):
            yield
