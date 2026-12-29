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
    The field of a secret text, its page or its focus is gone, the rest of the text is not typed.
    """


class TypingGuard:
    """
    Guard of a secret text: each key goes only into the document and the field that were checked.
    """

    def __init__(
        self,
        field: ElementHandle,
        is_allowed: Callable[[str], bool],
        is_row: bool = False,
    ):
        self.field: ElementHandle = field
        self.is_allowed: Callable[[str], bool] = is_allowed
        # A code can have a field for each digit, the page moves the focus along them.
        self.is_row: bool = is_row
        self.frame_elements: list[ElementHandle] = []
        self.answer_limit_s: float = 10.0

    async def _find_frames(self):
        """
        Find the elements of the frames around the field.
        """
        frame: Frame | None = await self.field.owner_frame()
        while frame and frame.parent_frame:
            self.frame_elements.append(await frame.frame_element())
            frame = frame.parent_frame

    async def _is_in_place(self) -> bool:
        """
        Check the address of the document with the field and where the next key goes.
        """
        # The element belongs to its document: after a navigation it answers with an error.
        address, is_focused = await self.field.evaluate(TYPING_PLACE_JS, self.is_row)
        if not is_focused or not self.is_allowed(address):
            return False

        for element in self.frame_elements:
            if not await element.evaluate(FOCUSED_FRAME_JS):
                return False

        return True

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
