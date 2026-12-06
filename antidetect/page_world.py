"""
Calls of patchright that run in the world of the page, and their replacements.

Most of patchright works in an isolated world that the page cannot see. A few calls run in the
world of the page by their contract, because they must see its JavaScript objects:

- wait_for_function starts the helper script of Playwright in the page world, with its timers or
  animation frames, and runs the condition there;
- eval_on_selector and the eval_on_selector_all of an element handle run the function in the page
  world, and so does the eval_on_selector_all of a page with isolated_context=False;
- add_script_tag puts a script element into the document;
- expose_function and expose_binding put a global function and its wrapper into the page world.

With an identity of abs the first call of each warns with PageWorldWarning and names the
replacement. wait_for_function below polls a condition in the isolated world instead.
"""
import asyncio
import inspect
import time
import warnings
from collections.abc import Callable
from functools import wraps
from typing import Any, NamedTuple

from patchright._impl._browser_context import BrowserContext as ContextImpl
from patchright._impl._element_handle import ElementHandle as ElementHandleImpl
from patchright._impl._errors import (
    Error as PlaywrightError,
    TimeoutError as PlaywrightTimeoutError,
)
from patchright._impl._frame import Frame as FrameImpl
from patchright._impl._locator import Locator as LocatorImpl
from patchright._impl._page import Page as PageImpl

from antidetect.constants import (
    PAGE_WORLD_FRAME_MS,
    PAGE_WORLD_POLLING_MS,
    PAGE_WORLD_RETRIED_ERRORS,
    PAGE_WORLD_TIMEOUT_MS,
    PAGE_WORLD_WAIT_SCRIPT,
)

CONTENT_HINT = 'antidetect.add_content_script, which runs in a world of its own'
POLLING_HINT = 'antidetect.wait_for_function, which polls in the isolated world'
EXPOSE = 'expose_function and expose_binding'


class PageWorldCall(NamedTuple):
    """
    A method of patchright that runs in the page world.
    """
    owner: type
    method: str
    # The name of the call in the warning: expose_function goes through expose_binding.
    label: str
    replacement: str
    # Runs in the page world only with isolatedContext=False.
    is_optional: bool = False


CALLS: tuple[PageWorldCall, ...] = (
    PageWorldCall(FrameImpl, 'wait_for_function', 'wait_for_function', POLLING_HINT),
    PageWorldCall(LocatorImpl, 'wait_for_function', 'wait_for_function', POLLING_HINT),
    PageWorldCall(
        FrameImpl, 'eval_on_selector', 'eval_on_selector', 'page.locator(selector).first.evaluate',
    ),
    PageWorldCall(
        ElementHandleImpl, 'eval_on_selector', 'eval_on_selector',
        'locator.locator(selector).first.evaluate',
    ),
    PageWorldCall(
        ElementHandleImpl, 'eval_on_selector_all', 'eval_on_selector_all of an element handle',
        'locator.locator(selector).evaluate_all',
    ),
    PageWorldCall(
        FrameImpl, 'eval_on_selector_all', 'eval_on_selector_all with isolated_context=False',
        'eval_on_selector_all without isolated_context', is_optional=True,
    ),
    PageWorldCall(FrameImpl, 'add_script_tag', 'add_script_tag', CONTENT_HINT),
    PageWorldCall(PageImpl, 'expose_binding', EXPOSE, CONTENT_HINT),
    PageWorldCall(ContextImpl, 'expose_binding', EXPOSE, CONTENT_HINT),
)
MARKER = '__antidetect_page_world__'
# Set on a context of patchright that runs with an identity.
IDENTITY_ATTRIBUTE = '_antidetect_identity'


class PageWorldWarning(UserWarning):
    """
    A call of patchright runs in the world of the page, where the page can notice it.
    """


def find_context(owner: Any) -> Any:
    """
    Return the context of patchright of a frame, a locator, an element handle, a page or a context.
    """
    while owner is not None:
        if isinstance(owner, ContextImpl):
            return owner

        if isinstance(owner, PageImpl):
            return owner._browser_context

        if isinstance(owner, FrameImpl):
            return owner._page._browser_context if owner._page else None

        if isinstance(owner, LocatorImpl):
            owner = owner._frame
            continue

        owner = getattr(owner, '_parent', None)

    return None


class PageWorldGuard:
    """
    Warns once per call about the calls that run in the page world, in contexts with an identity.
    """

    @staticmethod
    def wrap(call: PageWorldCall):
        """
        Replace the method of a call with one that warns first.
        """
        original: Callable = getattr(call.owner, call.method)
        if getattr(original, MARKER, False):
            return

        message: str = (
            f'{call.label} runs in the world of the page, where the page can notice it: '
            f'use {call.replacement}'
        )

        @wraps(original)
        async def method(self: Any, *args: Any, **kwargs: Any) -> Any:
            is_page_world: bool = not call.is_optional or kwargs.get('isolatedContext') is False
            if is_page_world and getattr(find_context(self), IDENTITY_ATTRIBUTE, False):
                warnings.warn(message, PageWorldWarning, stacklevel=2)
            return await original(self, *args, **kwargs)

        setattr(method, MARKER, True)
        setattr(call.owner, call.method, method)

    @classmethod
    def attach(cls, context: Any):
        """
        Warn about the page-world calls in a context of patchright, the sync or the async one.
        """
        for call in CALLS:
            cls.wrap(call)
        setattr(context._impl_obj, IDENTITY_ATTRIBUTE, True)


def is_retried(error: PlaywrightError) -> bool:
    """
    Tell whether an error of evaluate came from a navigation: the next poll runs in the new one.
    """
    return any(text in str(error) for text in PAGE_WORLD_RETRIED_ERRORS)


def wait_for_function(
    target: Any,
    expression: str,
    arg: Any = None,
    timeout: float | None = None,
    polling: float | str | None = None,
) -> Any:
    """
    Wait until expression is truthy in the isolated world of a page or a frame and return its value.
    The condition sees the DOM and not the JavaScript objects of the page. A function is called
    with arg. timeout and polling are in milliseconds, 30 000 and 100 by default; timeout=0 waits
    without end, polling='raf' polls as often as a screen paints. In the async API it returns an
    awaitable.
    """
    if not hasattr(target, 'wait_for_timeout'):
        raise TypeError('wait_for_function takes a page or a frame of patchright')

    timeout = PAGE_WORLD_TIMEOUT_MS if timeout is None else timeout
    polling = PAGE_WORLD_POLLING_MS if polling is None else polling
    interval: float = PAGE_WORLD_FRAME_MS if polling == 'raf' else float(polling)
    deadline: float | None = time.monotonic() + timeout / 1000 if timeout else None
    if inspect.iscoroutinefunction(type(target).evaluate):
        return wait_for_function_async(target, expression, arg, timeout, interval, deadline)

    while True:
        try:
            is_true, value = target.evaluate(PAGE_WORLD_WAIT_SCRIPT, [expression, arg])
            if is_true:
                return value

        except PlaywrightError as error:
            if not is_retried(error):
                raise

        check_deadline(timeout, deadline)
        # Unlike time.sleep, the wait of patchright lets the events of the browser come in.
        target.wait_for_timeout(interval)


async def wait_for_function_async(
    target: Any,
    expression: str,
    arg: Any,
    timeout: float,
    interval: float,
    deadline: float | None,
) -> Any:
    """
    The async wait_for_function.
    """
    while True:
        try:
            is_true, value = await target.evaluate(PAGE_WORLD_WAIT_SCRIPT, [expression, arg])
            if is_true:
                return value

        except PlaywrightError as error:
            if not is_retried(error):
                raise

        check_deadline(timeout, deadline)
        await asyncio.sleep(interval / 1000)


def check_deadline(timeout: float, deadline: float | None):
    """
    Raise the TimeoutError of patchright once the deadline of a wait has passed.
    """
    if deadline is not None and time.monotonic() >= deadline:
        raise PlaywrightTimeoutError(f'wait_for_function: Timeout {timeout}ms exceeded.')
