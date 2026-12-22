"""
Real focus and visibility of tabs, with real_focus (on by default without a window).

By default Playwright turns on the focus emulation of Chrome: every tab stays visible and focused,
two tabs at once say document.hasFocus(), and a tab in the background never gets blur or
visibilitychange. With real_focus the browser starts with focus control instead, so Chrome hides a
background tab and focuses one tab, as for a person.

A hidden tab paints no animation frames, and the actionability checks of Playwright wait for them:
a click in a background tab would hang. Before an action on a hidden tab the tab comes to the front,
the way a person switches to it before clicking, and it stays there until the action ends, also
while the action waits for its element. The actions of one tab run together, as without real
focus, and the tabs of one context take turns, so tabs driven at once all get done. An action that
waits for what another tab must do first waits out its timeout. wait_for_function polls by time
instead of by animation frame, so it needs no front and holds none.

A covered or minimized window hides all its tabs, so with a window real_focus is off by default.

Keys, clicks and wheel turns also wait until a new document shows its first text or picture: Chrome
drops them before that. Only in the contexts that this package opens.
"""
import asyncio
from collections import deque
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from functools import partial, wraps
from typing import Any

from loguru import logger
from patchright._impl._element_handle import ElementHandle as ElementHandleImpl
from patchright._impl._errors import Error as PlaywrightError
from patchright._impl._frame import Frame as FrameImpl
from patchright._impl._input import Keyboard, Mouse, Touchscreen
from patchright._impl._locator import Locator as LocatorImpl
from patchright._impl._page import Page as PageImpl

from antidetect.constants import (
    FOCUS_CHECK_TIMEOUT_S,
    FOCUS_HIDDEN_STATE,
    FOCUS_POLLING_MS,
    FOCUS_VISIBILITY_SCRIPT,
    PAGE_PAINTED_JS,
    PAGE_PAINTED_POLLING_MS,
)
from antidetect.page_world import wait_for_function_async

FRAME_ACTIONS: tuple[str, ...] = (
    '_click', 'dblclick', 'tap', '_fill', 'focus', 'hover', 'drag_and_drop', '_drop',
    'select_option', 'set_input_files', 'type', 'press', 'check', 'uncheck', 'set_checked',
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
# Waits on animation frames of its element, with no polling to choose.
LOCATOR_ACTIONS: tuple[str, ...] = ('wait_for_function',)
# Not hover and select_option: Chrome drops no moves, and an option is chosen by a script.
PAINTED_ACTIONS: frozenset[str] = frozenset({
    '_click', '_fill', 'check', 'click', 'dblclick', 'down', 'drag_and_drop', 'fill', 'insert_text',
    'press', 'set_checked', 'tap', 'type', 'uncheck', 'wheel',
})
MARKER = '__antidetect_front__'
# The FrontLock of a browser context with real focus: one of its tabs is in front at a time.
LOCK_ATTRIBUTE = '_antidetect_front_lock'
# Set on a context that this package opens: another patchright of the same script waits for nothing.
PAINT_ATTRIBUTE = '_antidetect_waits_for_paint'
PAINTED_ATTRIBUTE = '_antidetect_is_painted'
# Set while a flow that has already brought its tab to the front sends its events.
IN_FRONT: ContextVar[bool] = ContextVar('antidetect_in_front', default=False)


def find_page(owner: Any) -> PageImpl | None:
    """
    Return the page of a frame, a locator, an element handle, the mouse, the keyboard or a page.
    """
    channel: Any = getattr(owner, '_channel', None)
    if isinstance(owner, (Mouse, Keyboard, Touchscreen)):
        owner = getattr(channel, '_object', None)

    while owner is not None:
        if isinstance(owner, PageImpl):
            return owner

        if isinstance(owner, FrameImpl):
            return owner._page

        if isinstance(owner, LocatorImpl):
            owner = owner._frame
            continue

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
        # 'asyncio.wait_for' of Python 3.11 loses a cancel that comes with the answer of the page.
        async with asyncio.timeout(FOCUS_CHECK_TIMEOUT_S):
            state: str = await page.main_frame.evaluate(
                FOCUS_VISIBILITY_SCRIPT,
                isolatedContext=True,
            )
        if state == FOCUS_HIDDEN_STATE:
            await page.bring_to_front()

    except (PlaywrightError, TimeoutError) as error:
        logger.debug('Could not check the visibility of a tab', error=str(error))


def forget_paint(page: PageImpl, event: dict[str, Any]):
    """
    Let the next input of a page wait for the paint of its new document.
    """
    # patchright sends the event for history.pushState() too, without 'newDocument'.
    if 'newDocument' in event:
        setattr(page, PAINTED_ATTRIBUTE, False)


async def wait_for_paint(owner: Any):
    """
    Wait until the document of owner shows something, once for a document.
    """
    page: PageImpl | None = find_page(owner)
    context: Any = getattr(page, '_browser_context', None)
    is_painted: bool | None = getattr(page, PAINTED_ATTRIBUTE, None)
    if is_painted or not getattr(context, PAINT_ATTRIBUTE, False):
        return

    if is_painted is None:
        page.main_frame._event_emitter.on('navigated', partial(forget_paint, page))
        setattr(page, PAINTED_ATTRIBUTE, False)
    try:
        async with asyncio.timeout(FOCUS_CHECK_TIMEOUT_S):
            await wait_for_function_async(
                target=page,
                expression=PAGE_PAINTED_JS,
                arg=None,
                timeout=0.0,
                interval=PAGE_PAINTED_POLLING_MS,
                deadline=None,
            )

    except (PlaywrightError, TimeoutError) as error:
        logger.debug('Could not check the paint of a page', error=str(error))

    setattr(page, PAINTED_ATTRIBUTE, True)


class FrontLock:
    """
    The tab of a context that is in front. Any number of actions of that tab hold it together; the
    actions of the other tabs queue, and the last holder hands the front to the first of them, with
    the queued actions of its tab, so a tab acting in a loop cannot keep the others out.
    """

    def __init__(self):
        self.page: PageImpl | None = None
        self.holders: int = 0
        self.waiters: deque[tuple[PageImpl, asyncio.Future]] = deque()

    async def acquire(self, page: PageImpl) -> bool:
        """
        Hold the front for page; True for the first holder, which brings the tab forward.
        """
        if self.page is None:
            self.page = page
            self.holders = 1
            return True

        if self.page is page:
            self.holders += 1
            return False

        waiter: asyncio.Future = asyncio.get_running_loop().create_future()
        self.waiters.append((page, waiter))
        try:
            return await waiter

        except asyncio.CancelledError:
            if waiter.done() and not waiter.cancelled():
                # Handed the front just before the cancel: give it on.
                self.release()
            raise

    def release(self):
        """
        Let go of the front; the last holder hands it to the first queued tab.
        """
        self.holders -= 1
        if self.holders:
            return

        self.page = None
        queued: list[tuple[PageImpl, asyncio.Future]] = [
            (page, waiter) for page, waiter in self.waiters if not waiter.done()
        ]
        self.waiters.clear()
        if not queued:
            return

        self.page = queued[0][0]
        for page, waiter in queued:
            if page is self.page:
                self.holders += 1
                waiter.set_result(self.holders == 1)
            else:
                self.waiters.append((page, waiter))


def find_lock(owner: Any) -> FrontLock | None:
    """
    Return the lock of the context of owner, None when the context has no real focus.
    """
    page: PageImpl | None = find_page(owner)
    context: Any = getattr(page, '_browser_context', None)

    return getattr(context, LOCK_ATTRIBUTE, None)


@asynccontextmanager
async def front(owner: Any) -> AsyncIterator[None]:
    """
    Keep the tab of owner in front while the actions inside run: the other tabs of its context wait.
    """
    lock: FrontLock | None = None if IN_FRONT.get() else find_lock(owner)
    page: PageImpl | None = find_page(owner)
    if lock is None or page is None:
        yield
        return

    is_first: bool = await lock.acquire(page)
    try:
        if is_first:
            await bring_to_front(page)
        with in_front():
            yield

    finally:
        lock.release()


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
    Wraps the actions of patchright so a hidden tab comes to the front first and stays there, and
    input waits for the paint of the page.
    """

    @classmethod
    def attach(cls, context: Any, has_real_focus: bool):
        """
        Guard the input of a context of patchright, the sync or the async one, and its real focus.
        """
        cls.install()
        setattr(context._impl_obj, PAINT_ATTRIBUTE, True)
        if has_real_focus:
            setattr(context._impl_obj, LOCK_ATTRIBUTE, FrontLock())

    @staticmethod
    def wrap(owner: type, name: str):
        """
        Replace the method name of the class owner with one that runs with its tab in front.
        """
        original: Callable = getattr(owner, name)
        if getattr(original, MARKER, False):
            return

        needs_paint: bool = name in PAINTED_ACTIONS

        @wraps(original)
        async def action(self: Any, *args: Any, **kwargs: Any) -> Any:
            async with front(self):
                if needs_paint:
                    await wait_for_paint(self)
                return await original(self, *args, **kwargs)

        setattr(action, MARKER, True)
        setattr(owner, name, action)

    @staticmethod
    def wrap_wait_for_function():
        """
        Let wait_for_function poll by time with real focus: a hidden tab paints no animation frames,
        and a wait that held the front could keep another tab from doing what it waits for.
        """
        original: Callable = FrameImpl.wait_for_function
        if getattr(original, MARKER, False):
            return

        @wraps(original)
        async def wait_for_function(
            self: FrameImpl,
            expression: str,
            arg: Any = None,
            timeout: float | None = None,
            polling: float | str | None = None,
        ) -> Any:
            if polling in (None, 'raf') and find_lock(self) is not None:
                polling = FOCUS_POLLING_MS
            return await original(self, expression, arg, timeout=timeout, polling=polling)

        setattr(wait_for_function, MARKER, True)
        FrameImpl.wait_for_function = wait_for_function

    @classmethod
    def install(cls):
        """
        Wrap every action once per process.
        """
        cls.wrap_wait_for_function()
        for name in FRAME_ACTIONS:
            cls.wrap(FrameImpl, name)
        for name in ELEMENT_ACTIONS:
            cls.wrap(ElementHandleImpl, name)
        for name in LOCATOR_ACTIONS:
            cls.wrap(LocatorImpl, name)
        for input_class, names in INPUT_ACTIONS.items():
            for name in names:
                cls.wrap(input_class, name)
