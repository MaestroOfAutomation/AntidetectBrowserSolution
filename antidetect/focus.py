"""
Real focus and visibility of tabs, with real_focus=True.

By default Playwright turns on the focus emulation of Chrome: every tab stays visible and focused,
two tabs at once say document.hasFocus(), and a tab in the background never gets blur or
visibilitychange. With real_focus the browser starts with focus control instead, so Chrome hides a
background tab and focuses one tab, as for a person.

A hidden tab paints no animation frames, and the actionability checks of Playwright wait for them:
a click in a background tab would hang. Before an action on a hidden tab the tab comes to the front,
the way a person switches to it before clicking. So one tab of a window acts at a time, and a
covered or minimized window hides all its tabs: real_focus is off by default.
"""
import asyncio
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from typing import Any

from loguru import logger
from patchright._impl._element_handle import ElementHandle as ElementHandleImpl
from patchright._impl._errors import Error as PlaywrightError
from patchright._impl._frame import Frame as FrameImpl
from patchright._impl._input import Keyboard, Mouse, Touchscreen
from patchright._impl._page import Page as PageImpl

from antidetect.constants import FOCUS_CHECK_TIMEOUT_S, FOCUS_HIDDEN_STATE, FOCUS_VISIBILITY_SCRIPT

FRAME_ACTIONS: tuple[str, ...] = (
    '_click', 'dblclick', 'tap', '_fill', 'focus', 'hover', 'drag_and_drop', '_drop',
    'select_option', 'set_input_files', 'type', 'press', 'check', 'uncheck', 'set_checked',
    'wait_for_function',
)
ELEMENT_ACTIONS: tuple[str, ...] = (
    'scroll_into_view_if_needed', 'hover', 'click', 'dblclick', 'select_option', 'tap', 'fill',
    'select_text', 'set_input_files', 'focus', 'type', 'press', 'set_checked', 'check', 'uncheck',
    'screenshot',
)
# Not move: humanize sends moves ahead without waiting, its flows come to the front by themselves.
INPUT_ACTIONS: dict[type, tuple[str, ...]] = {
    Mouse: ('down', 'up', '_click', 'wheel'),
    Keyboard: ('down', 'up', 'insert_text', 'type', 'press'),
    Touchscreen: ('tap',),
}
MARKER = '__antidetect_front__'
# Set while a flow that has already brought its tab to the front sends its events.
IN_FRONT: ContextVar[bool] = ContextVar('antidetect_in_front', default=False)


def find_page(owner: Any) -> PageImpl | None:
    """
    Return the page of a frame, an element handle, the mouse, the keyboard or the page itself.
    """
    channel: Any = getattr(owner, '_channel', None)
    if isinstance(owner, (Mouse, Keyboard, Touchscreen)):
        owner = getattr(channel, '_object', None)

    while owner is not None:
        if isinstance(owner, PageImpl):
            return owner

        if isinstance(owner, FrameImpl):
            return owner._page

        owner = getattr(owner, '_parent', None)

    return None


async def bring_to_front(owner: Any):
    """
    Bring the tab of owner to the front when Chrome hides it.
    """
    page: PageImpl | None = find_page(owner)
    if page is None or page.is_closed():
        return

    try:
        state: str = await asyncio.wait_for(
            page.main_frame.evaluate(FOCUS_VISIBILITY_SCRIPT, isolatedContext=True),
            FOCUS_CHECK_TIMEOUT_S,
        )
        if state == FOCUS_HIDDEN_STATE:
            await page.bring_to_front()

    except (PlaywrightError, TimeoutError) as error:
        logger.debug('Could not check the visibility of a tab', error=str(error))


@contextmanager
def in_front() -> Iterator[None]:
    """
    Let the actions inside skip the check: their tab is already in front.
    """
    token = IN_FRONT.set(True)
    try:
        yield

    finally:
        IN_FRONT.reset(token)


class FocusGuard:
    """
    Wraps the actions of patchright so a hidden tab comes to the front first.
    """

    installed: bool = False

    @staticmethod
    def wrap(owner: type, name: str):
        """
        Replace the method name of the class owner with one that brings its tab to the front first.
        """
        original: Callable = getattr(owner, name)
        if getattr(original, MARKER, False):
            return

        @wraps(original)
        async def action(self: Any, *args: Any, **kwargs: Any) -> Any:
            if not IN_FRONT.get():
                await bring_to_front(self)
            return await original(self, *args, **kwargs)

        setattr(action, MARKER, True)
        setattr(owner, name, action)

    @classmethod
    def install(cls):
        """
        Wrap every action once per process.
        """
        cls.installed = True
        for name in FRAME_ACTIONS:
            cls.wrap(FrameImpl, name)
        for name in ELEMENT_ACTIONS:
            cls.wrap(ElementHandleImpl, name)
        for input_class, names in INPUT_ACTIONS.items():
            for name in names:
                cls.wrap(input_class, name)
