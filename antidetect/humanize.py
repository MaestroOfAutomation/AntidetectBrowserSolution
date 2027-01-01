"""
Human input for Playwright pages: myuri plans every move, press, wheel turn and key, with the mouse
paths of cursory, and patchright sends them as ordinary input events.

The wrapped methods of a page that humanize is on:

    mouse     Mouse.move / click / dblclick; click, dblclick, hover, check, uncheck, set_checked,
              drag_to and drag_and_drop of Page, Frame, Locator and ElementHandle, and the click
              that focuses a field before fill
    keyboard  Keyboard.type / press; fill, type, press and press_sequentially
    scroll    Mouse.wheel; Locator.scroll_into_view_if_needed and the scroll into view before
              an action

A click scrolls the element into view with the wheel, picks a point in its visible part, moves
there along a path, checks in the isolated world that nothing covers the point and presses with a
hold. tap, select_option and set_input_files stay Playwright's own.

The sync API runs the same flows on the event loop of patchright. Moves and turns of the wheel are
sent without waiting for the answer to the previous one, so they keep the rate of a mouse instead of
one event per frame.
"""
import asyncio
import inspect
import math
import secrets
import time
from collections.abc import Awaitable, Callable, Coroutine, Generator, Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from functools import partial, wraps
from itertools import chain, repeat
from typing import Any, Protocol

from loguru import logger
from patchright._impl._api_structures import FloatRect
from patchright._impl._dialog import Dialog
from patchright._impl._errors import (
    Error as PlaywrightError,
    TimeoutError as PlaywrightTimeoutError,
    rewrite_error,
)
from patchright.async_api import ElementHandle
from patchright.sync_api import ElementHandle as SyncElementHandle
from pydantic import JsonValue

from antidetect.constants import (
    API_NAME_PATTERN,
    FOCUS_CHECK_TIMEOUT_S,
    HUMANIZE_AIM_JS,
    HUMANIZE_CHANNELS,
    HUMANIZE_EDGE_JS,
    HUMANIZE_FILLED_JS,
    HUMANIZE_FRAME_ORIGIN_JS,
    HUMANIZE_HIT_JS,
    HUMANIZE_KEY_METHODS,
    HUMANIZE_LEAVE_JS,
    HUMANIZE_MAX_PENDING_EVENTS,
    HUMANIZE_MISSING_HINT,
    HUMANIZE_NEAREST_JS,
    HUMANIZE_PICKER_TYPES,
    HUMANIZE_PIECE_JS,
    HUMANIZE_POINT_WAY_JS,
    HUMANIZE_SCREEN_JS,
    HUMANIZE_WAY_JS,
    KEY_TO_KEY,
    KEYBOARD_LAYOUT_JS,
    KEYS_TO_MOUSE,
    MODIFIER_BY_KEY,
    MOUSE_TO_KEYS,
    PRESS_TO_MOVE,
    PRESS_TO_WHEEL,
    TEXT_TO_KEY,
)
from antidetect.focus import front, wait_for_paint
from antidetect.hand import ProfileHand
from antidetect.keyboard import ProfileKeyboard, TypedText
from antidetect.mouse import ProfileMouse
from antidetect.page_world import is_retried
from antidetect.structures import HandPause, KeyStroke, PageScreen

Flow = Generator[Any, Any, Any]
MoveSteps = list[tuple[str, float, float, float]]
HumanizeSetting = bool | dict[str, Any] | None

PAGE_ATTRIBUTE = '_antidetect_humanize'
# The element of a flow, if its exact middle is pressed and the `delay` of the call: a script can
# wait for a button in one task and go on with the page in another one.
TARGET: ContextVar[Any] = ContextVar('antidetect_target', default=None)
IS_EXACT: ContextVar[bool] = ContextVar('antidetect_is_exact', default=False)
DELAY: ContextVar[float | None] = ContextVar('antidetect_delay', default=None)
KEY_CHECK: ContextVar[Callable[[], Awaitable[None]] | None] = ContextVar(
    'antidetect_key_check',
    default=None,
)
LOCATOR_METHODS: tuple[str, ...] = (
    'click',
    'dblclick',
    'hover',
    'check',
    'uncheck',
    'set_checked',
    'drag_to',
    'fill',
    'type',
    'press',
    'press_sequentially',
    'scroll_into_view_if_needed',
)
# Selector methods of Page and Frame that act like the Locator method of the same name.
SELECTOR_METHODS: tuple[str, ...] = (
    'click',
    'dblclick',
    'hover',
    'check',
    'uncheck',
    'set_checked',
    'drag_and_drop',
    'fill',
    'type',
    'press',
)


class MouseListener(Protocol):
    """
    Who hears what the mouse of a page does.
    """

    def move(self, x: float, y: float):
        """
        Hear of a move to a place of the window.
        """

    def press(self):
        """
        Hear of a press of a button.
        """

    def scroll(self):
        """
        Hear of a turn of the wheel.
        """


class HumanizeOptions:
    """
    The humanize setting of a launch: True, or a dict of channels, seed and myuri settings.
    """

    def __init__(self, setting: HumanizeSetting):
        values: dict[str, Any] = {}
        if isinstance(setting, dict):
            values = dict(setting)
        elif setting is not True:
            raise ValueError(f'humanize takes True or a dict, not {setting!r}')

        unknown: set[str] = set(values) - {*HUMANIZE_CHANNELS, 'seed', 'settings'}
        if unknown:
            raise ValueError(
                f'Unknown humanize keys: {", ".join(sorted(unknown))}. '
                f'Known: {", ".join((*HUMANIZE_CHANNELS, "seed", "settings"))}',
            )

        self.channels: dict[str, bool] = {
            channel: bool(values.get(channel, True)) for channel in HUMANIZE_CHANNELS
        }
        self.seed: int = int(values.get('seed', secrets.randbits(32))) % 2**32
        settings: dict[str, Any] = values.get('settings') or {}
        self.settings: dict[str, Any] = settings | {
            'typing': {'mistake_multiplier': 0.0} | (settings.get('typing') or {}),
        }

    @staticmethod
    def is_enabled(setting: HumanizeSetting) -> bool:
        """
        Check if a setting turns humanize on.
        """
        return setting is True or isinstance(setting, dict)


class FrameTarget:
    """
    Element of a frame with the evaluate() of a locator.
    """

    def __init__(self, handle: Any):
        self.handle: Any = handle

    async def evaluate(self, fn: str, arg: Any, timeout: float | None) -> Any:
        """
        Run a page function on the element, in the isolated world.
        """
        return await self.handle.evaluate(fn, arg)


class HandleTarget:
    """
    ElementHandle with the calls of a locator that a flow makes.
    """

    def __init__(self, handle: Any):
        self.handle: Any = handle
        self._selector: str = str(handle)

    async def evaluate(
        self,
        fn: str,
        arg: Any = None,
        timeout: float | None = None,
    ) -> Any:
        """
        Run a page function on the element.
        """
        # A locator of Playwright finds the element again, the handle of a removed one never comes
        # back.
        if not await self.handle.evaluate('node => node.isConnected'):
            raise PlaywrightError('Element is not attached to the DOM')

        return await self.handle.evaluate(fn, arg)

    async def element_handle(self, timeout: float | None) -> Any:
        """
        Return the element itself.
        """
        return self.handle

    async def bounding_box(self, timeout: float | None) -> FloatRect | None:
        """
        Return the place of the element in the window.
        """
        return await self.handle.bounding_box()

    async def is_checked(self, timeout: float | None) -> bool:
        """
        Check if a checkbox is on.
        """
        return await self.handle.is_checked()

    async def is_editable(self, timeout: float | None) -> bool:
        """
        Check if a field takes a text.
        """
        return await self.handle.is_editable()

    async def focus(self, timeout: float | None):
        """
        Focus the element.
        """
        await self.handle.focus()

    async def select_text(self, force: bool | None, timeout: float | None):
        """
        Select the text of a field.
        """
        await self.handle.select_text(force=force, timeout=timeout)

    async def scroll_into_view_if_needed(self, timeout: float | None):
        """
        Scroll to the element without a wheel.
        """
        await self.handle.scroll_into_view_if_needed(timeout=timeout)


class PageHost:
    """
    The host myuri drives on one page: every event goes through the patchright page.
    """

    def __init__(self, page: Any):
        self.page: Any = page._impl_obj
        self.mouse: Any = self.page.mouse
        self.keyboard: Any = self.page.keyboard
        self.timeout: float | None = None
        self.pending: list[asyncio.Future] = []
        self.is_button_held: bool = False
        self.moved_at_ms: float = -math.inf
        self.released_at_ms: float = -math.inf
        self.pointed_at_ms: float = -math.inf
        self.held_keys: list[str] = []
        self.held_strokes: dict[str, dict[str, JsonValue]] = {}
        self.us_code_by_char: dict[str, str] = {}
        self.event_notch_px: float = 0.0
        self.place: tuple[float, float] | None = None
        self.listener: MouseListener | None = None
        self.session: Any = None
        self.closed_dialogs: list[Dialog] = []
        self.page.on('dialogclosed', self.closed_dialogs.append)

    async def drain(self):
        """
        Wait for the answers to the events sent ahead.
        """
        pending: list[asyncio.Future] = self.pending
        self.pending = []
        if pending:
            await asyncio.gather(*pending)

    async def _send_ahead(self, event: Coroutine):
        """
        Send an event of the mouse without waiting for its answer.
        """
        self.pending.append(asyncio.ensure_future(event))
        if len(self.pending) >= HUMANIZE_MAX_PENDING_EVENTS:
            await self.drain()

    async def move(self, x: float, y: float):
        """
        Move the mouse to a place.
        """
        self.place = (x, y)
        self.moved_at_ms = self.pointed_at_ms = self.now()
        if self.listener:
            self.listener.move(x, y)
        if self.is_button_held:
            # Trap: patchright looks for the start of a drag in every move with a button down, and
            # loses it when it gets the next move before the answer: no `dragover`, no `drop`.
            await self.mouse.move(x, y)
            return

        await self._send_ahead(self.mouse.move(x, y))

    async def click(self, button: str, click_count: int, hold_ms: float):
        """
        Press and release, holding the button hold_ms.
        """
        await self.drain()
        if self.listener:
            self.listener.press()
        try:
            await self.mouse.down(button=button, clickCount=click_count)
            await asyncio.sleep(hold_ms / 1000)

        finally:
            await self.mouse.up(button=button, clickCount=click_count)
            self.released_at_ms = self.pointed_at_ms = self.now()

    async def down(self, button: str):
        """
        Press a mouse button where the cursor is.
        """
        await self.drain()
        if self.listener:
            self.listener.press()
        self.is_button_held = True
        await self.mouse.down(button=button)

    async def up(self, button: str):
        """
        Release a mouse button.
        """
        await self.drain()
        self.is_button_held = False
        await self.mouse.up(button=button)
        self.pointed_at_ms = self.now()

    async def wheel(self, dx: float, dy: float):
        """
        Turn the wheel by dx and dy pixels.
        """
        self.pointed_at_ms = self.now()
        if self.listener:
            self.listener.scroll()
        event_count: int = 1
        if self.event_notch_px:
            event_count = max(1, round(abs(dx + dy) / self.event_notch_px))
        for _ in range(event_count):
            await self._send_ahead(self.mouse.wheel(
                deltaX=dx / event_count,
                deltaY=dy / event_count,
            ))

    async def check_key(self):
        """
        Let the guard of a secret text stop it before the next key.
        """
        check: Callable[[], Awaitable[None]] | None = KEY_CHECK.get()
        if check:
            await check()

    async def key_down(self, key: str):
        """
        Press a key.
        """
        await self.check_key()
        self.held_keys.append(key)
        await self.keyboard.down(key)

    async def key_up(self, key: str):
        """
        Release a key by its place: a released 'H' is 'h' for Chrome after its Shift.
        """
        await self.keyboard.up(self.us_code_by_char.get(key, key))
        self.held_keys.remove(key)

    async def release_keys(self):
        """
        Release the keys that a cancelled flow holds.
        """
        while self.held_keys:
            await self.keyboard.up(self.held_keys.pop())
        for params in reversed(list(self.held_strokes.values())):
            await self.send_key({
                name: params[name]
                for name in ('key', 'code', 'windowsVirtualKeyCode')
            } | {'type': 'keyUp'})

    async def insert_text(self, text: str):
        """
        Insert text that no key types.
        """
        await self.check_key()
        await self.keyboard.insert_text(text)

    async def open_session(self):
        """
        Open the protocol session of the page, once.
        """
        if self.session is None:
            self.session = await self.page.context.new_cdp_session(self.page)

    async def send(self, method: str, params: dict[str, JsonValue]):
        """
        Send a command that patchright has no method for.
        """
        # A 'keyUp' writes nothing, and a stopped flow has to release the held keys.
        if method in HUMANIZE_KEY_METHODS and params.get('type') != 'keyUp':
            await self.check_key()
        await self.open_session()
        await self.session.send(method, params)

    def has_dialog(self) -> bool:
        """
        Check if an open alert() or confirm() holds the page.
        """
        # Trap: patchright counts the listeners of 'dialog', and `DialogGuard` leaves a dialog with
        # another listener to the script. The object of a closed one stays for a while.
        return any(
            isinstance(owned, Dialog) and owned not in self.closed_dialogs
            for owned in self.page._objects.values()
        )

    async def wait_for_leave(self):
        """
        Wait until the page has gone where a press sends it.
        """
        limit_s: float | None = self.timeout / 1000 if self.timeout else None
        # Chrome holds the commands for a page that leaves until the next page, a 204 or a download
        # comes. Without the wait a script reads the page that it has just left.
        answer: asyncio.Task[None] = asyncio.create_task(
            self.send('Page.getLayoutMetrics', {}),
        )
        try:
            async with asyncio.timeout(limit_s):
                # 'setTimeout(() => confirm("Sure?"))' holds them too, and a script that expects the
                # dialog answers it after the click.
                while not answer.done() and not self.has_dialog():
                    await asyncio.wait({answer}, timeout=0.1)
            if answer.done():
                await answer

        except (PlaywrightError, TimeoutError) as error:
            # 'Target page, context or browser has been closed': the press has closed the tab.
            logger.debug('No answer of a page after a press', error=str(error))

        finally:
            answer.cancel()

    async def send_key(self, params: dict[str, JsonValue]):
        """
        Send an event of a key by its place on the keyboard.
        """
        code: str = params['code']
        if params['type'] == 'keyUp':
            self.held_strokes.pop(code, None)
        elif params['type'] != 'char':
            self.held_strokes[code] = params
        await self.send('Input.dispatchKeyEvent', params)

    async def read_keyboard(self) -> dict[str, str] | None:
        """
        Read the keyboard layout that the browser names to sites, None on a page without the API.
        """
        try:
            async with asyncio.timeout(FOCUS_CHECK_TIMEOUT_S):
                return await self.page.evaluate(KEYBOARD_LAYOUT_JS)

        except (PlaywrightError, TimeoutError) as error:
            logger.debug('Could not read the keyboard layout', error=str(error))
            return None

    async def evaluate(self, target: Any, fn: str, arg: Any) -> Any:
        """
        Run the page function (el, arg) => ... on the element, in the isolated world.
        """
        from myuri.page_functions import HIT_TEST_JS, SCROLL_PLAN_JS

        await self.drain()
        if fn == SCROLL_PLAN_JS:
            fn = f'(e, arg) => ({HUMANIZE_EDGE_JS})(e, arg, {SCROLL_PLAN_JS})'
        elif fn == HIT_TEST_JS:
            fn = f'(e, arg) => ({HUMANIZE_HIT_JS})(e, arg, {HIT_TEST_JS})'

        return await target.evaluate(fn, arg, timeout=self.timeout)

    async def offset(self, target: Any) -> tuple[float, float] | None:
        """
        Return the offset of the frame of an element from the page, None without the element.
        """
        await self.drain()
        origin: list[float] | None = await target.evaluate(
            HUMANIZE_FRAME_ORIGIN_JS,
            timeout=self.timeout,
        )
        if origin is None:
            return 0.0, 0.0

        box: FloatRect | None = await target.bounding_box(timeout=self.timeout)
        if box is None:
            return None

        return box['x'] - origin[0], box['y'] - origin[1]

    async def frames(self, target: Any) -> list[FrameTarget]:
        """
        Return the frame elements around an element, the innermost first.
        """
        handle: Any = await target.element_handle(timeout=self.timeout)
        frame: Any = await handle.owner_frame()
        elements: list[FrameTarget] = []
        while frame and frame.parent_frame:
            elements.append(FrameTarget(await frame.frame_element()))
            frame = frame.parent_frame

        return elements

    async def screen(self) -> PageScreen:
        """
        Return the size of the page and the scale of its screen.
        """
        return PageScreen(*await self.page.evaluate(HUMANIZE_SCREEN_JS))

    async def viewport(self) -> tuple[float, float]:
        """
        Return (width, height) of the page.
        """
        screen: PageScreen = await self.screen()

        return screen.width, screen.height

    @staticmethod
    def now() -> float:
        """
        Milliseconds on a monotonic clock.
        """
        return time.monotonic() * 1000

    @staticmethod
    async def sleep(ms: float):
        """
        Wait ms milliseconds.
        """
        await asyncio.sleep(ms / 1000)


class PageHumanizer:
    """
    The myuri actions of one page and the flows of the wrapped methods.
    """

    def __init__(
        self,
        page: Any,
        options: HumanizeOptions,
        keyboard: ProfileKeyboard,
        mouse: ProfileMouse,
        hand: ProfileHand,
        rng: Any,
        is_async: bool,
    ):
        from myuri import Actions

        self.options: HumanizeOptions = options
        self.keyboard: ProfileKeyboard = keyboard
        self.mouse: ProfileMouse = mouse
        self.hand: ProfileHand = hand
        self.is_async: bool = is_async
        self.host: PageHost = PageHost(page)
        self.hand_lock: asyncio.Lock = asyncio.Lock()
        self.hand_task: asyncio.Task | None = None
        self.script_keys: set[str] = set()
        self.typed_at_ms: float = -math.inf
        self.is_text_typed: bool = False
        self.rested_at_ms: float = -math.inf
        self.point_count: int = 8
        parts: dict[str, Callable] = {
            'move': self._move,
            'press': self._press,
            'point': self._aim,
            'reaches': self._check_point,
            'type': partial(self._use_keys, self._type),
            'key': partial(self._use_keys, self._press_key),
            'wheel': self._roll_wheel,
        }
        if not options.channels['mouse']:
            parts['move'] = self._jump
        parts['into_view'] = self._roll_into_view
        if not options.channels['scroll']:
            parts['into_view'] = self._scroll_into_view
        self.actions: Any = Actions(
            self.host,
            rng,
            os=keyboard.os,
            settings=hand.settings,
            asynchronous=True,
            parts=parts,
        )
        self.host.us_code_by_char = keyboard.us_code_by_char
        self.actions.scroll_passes = 1
        self.max_rolls: int = 6
        self.max_lost_rolls: int = 2
        self.max_follows: int = 4
        self.wheel_rest_s: float = 0.55
        scroll: Any = self.actions.settings.scroll
        self.notch_px: float = 0.0
        if scroll.device == 'mouse' and scroll.wheel.style == 'notched':
            self.notch_px = scroll.wheel.px_per_notch
        # Google Chrome gives every event of the protocol the wheelDelta of one notch, -120.
        if not mouse.is_abs:
            self.host.event_notch_px = self.notch_px

    def drives(self, channel: str) -> bool:
        """
        Check if myuri drives a channel: mouse, keyboard or scroll.
        """
        return self.options.channels[channel]

    async def _take_hand(self):
        """
        Wait until another action of the page lets the mouse and the keys go.
        """
        task: asyncio.Task | None = asyncio.current_task()
        # Trap: an action of Playwright waits for the handler of `add_locator_handler`, and that one
        # clicks in the same page from a task of its own.
        if self.hand_task is task or self.host.page._locator_handlers:
            return

        await self.hand_lock.acquire()
        self.hand_task = task

    async def _free_hand(self):
        """
        Release the keys of an action and let the next one of the page act.
        """
        if self.hand_task not in (None, asyncio.current_task()):
            return

        try:
            await self.host.drain()
            await self.host.release_keys()

        finally:
            if self.hand_task:
                self.hand_task = None
                self.hand_lock.release()

    async def _wait_since(self, at_ms: float, pause: HandPause):
        """
        Wait until a pause of the hand after a moment is over.
        """
        if math.isinf(at_ms):
            return

        rested_ms: float = self.host.now() - at_ms
        pause_ms: float = self.hand.draw_pause_ms(
            pause=pause,
            rng=self.actions.rng,
        )
        rest_ms: float = pause_ms - rested_ms
        await self.host.sleep(rest_ms)

    async def _use_mouse(self, pause: HandPause | None):
        """
        Wait until the hand has come from the keyboard or has rested after its last press.
        """
        host: PageHost = self.host
        if self.typed_at_ms > host.pointed_at_ms:
            await self._wait_since(
                at_ms=self.typed_at_ms,
                pause=KEYS_TO_MOUSE,
            )
        elif pause and host.pointed_at_ms == host.released_at_ms:
            await self._wait_since(at_ms=host.released_at_ms, pause=pause)

    async def _find_open_way(
        self,
        ways: list[MoveSteps],
    ) -> int:
        """
        Find the first way to the target that leaves a menu or a panel around the mouse open.
        """
        host: PageHost = self.host
        target: Any = TARGET.get()
        offset: tuple[float, float] | None = (0.0, 0.0)
        if target:
            offset = await host.offset(target)
        if offset is None:
            return 0

        left, top = offset
        start_x, start_y = host.place
        question: dict[str, JsonValue] = {
            'ways': [
                [[x - left, y - top] for _, x, y, _ in steps]
                for steps in ways
            ],
            'place': [start_x - left, start_y - top],
            'isHover': host.pointed_at_ms == host.moved_at_ms,
        }
        if target:
            return await host.evaluate(target, HUMANIZE_WAY_JS, question)

        await host.drain()

        return await host.page.evaluate(HUMANIZE_POINT_WAY_JS, question)

    async def _plan_move(
        self,
        x: float,
        y: float,
        rng: Any,
    ) -> MoveSteps:
        """
        Plan a move of the mouse, inside of an open menu around the lines that would close it.
        """
        host: PageHost = self.host
        generate_move: Callable[..., MoveSteps] = partial(
            self.mouse.generate_move,
            start=host.place,
            x=x,
            y=y,
            screen=await host.screen(),
            rng=rng,
            hand=self.hand,
        )
        if host.is_button_held:
            return generate_move(corners=[])

        steps: MoveSteps = generate_move()
        if (
            not steps
            or not host.place
            or await self._find_open_way([steps]) == 0
        ):
            return steps

        start_x, start_y = host.place
        straight_steps: MoveSteps = generate_move(corners=[])
        ways: list[MoveSteps] = [
            generate_move(),
            generate_move(),
            generate_move(),
            straight_steps,
            generate_move(corners=[(x, start_y)]),
            generate_move(corners=[(start_x, y)]),
        ]
        index: int = await self._find_open_way(ways)

        return straight_steps if index < 0 else ways[index]

    async def _move(
        self,
        host: PageHost,
        x: float,
        y: float,
        play: Callable[..., Coroutine],
        rng: Any,
        **_: Any,
    ):
        """
        Move the mouse along a path into the CSS pixel of a point.
        """
        await self._take_hand()
        steps: MoveSteps = await self._plan_move(x=x, y=y, rng=rng)
        await self._use_mouse(pause=PRESS_TO_MOVE if steps else None)
        await play(steps)

    def _is_double_click(self) -> bool:
        """
        Check if a press in place comes so soon that Chrome counts it as the second of two.
        """
        from myuri.plan import CLICK_RUN_MS

        released_ms: float = self.host.released_at_ms
        is_soon: bool = self.host.now() - released_ms < CLICK_RUN_MS

        return is_soon and released_ms > self.host.moved_at_ms

    def _leave_place(
        self,
        points: list[tuple[float, float]],
    ) -> list[tuple[float, float]]:
        """
        Return the points where a press starts a click of its own.
        """
        # ABS gives a `dblclick` for a second press up to 3 px away. Two calls of `click()` are two
        # clicks: a double one opens a file that they choose and leave.
        place_x, place_y = self.host.place

        return [
            (x, y)
            for x, y in points
            if max(abs(x - place_x), abs(y - place_y)) >= 5.0
        ]

    async def _rest(self, rng: Any):
        """
        Rest on the point of a press as long as the hand does.
        """
        from myuri import plan_click

        host: PageHost = self.host
        planned_ms: float = plan_click(rng, os=self.keyboard.os)['dwell_ms']
        moved_ms: float = host.now() - host.moved_at_ms
        rest_ms: float = self.hand.determine_rest_ms(planned_ms) - moved_ms
        await host.sleep(rest_ms)
        self.rested_at_ms = host.now()

    async def _check_point(
        self,
        host: PageHost,
        target: Any,
        x: float,
        y: float,
        pressing: bool,
        default: Callable[..., Coroutine],
        rng: Any,
        **_: Any,
    ) -> str | None:
        """
        Check that a press reaches an element, once more after the rest on it.
        """
        reason: str | None = await default(target, x, y, pressing)
        if reason or not pressing or host.released_at_ms > host.moved_at_ms:
            return reason

        await self._rest(rng)

        return await default(target, x, y, pressing)

    async def _press(
        self,
        host: PageHost,
        button: str,
        click_count: int,
        rng: Any,
        **_: Any,
    ):
        """
        Press a button after the rest and with the hold of the hand.
        """
        from myuri import plan_click

        is_in_place: bool = host.released_at_ms > host.moved_at_ms
        rested_ms: float = host.now() - host.released_at_ms
        first_count: int = 1 + self._is_double_click()
        click: dict[str, Any] = plan_click(
            rng,
            os=self.keyboard.os,
            click_count=click_count,
            since_release_ms=rested_ms if is_in_place else None,
        )
        if is_in_place:
            await host.sleep(click['dwell_ms'])
        elif self.rested_at_ms < host.moved_at_ms:
            await self._rest(rng)
        previous_up_ms: float = 0.0
        for count, (down_ms, up_ms) in enumerate(
            click['presses'],
            start=first_count,
        ):
            wait_ms: float = down_ms - previous_up_ms
            await host.sleep(wait_ms)
            await host.click(
                button=button,
                click_count=count,
                hold_ms=(
                    DELAY.get()
                    or self.hand.determine_press_ms(up_ms - down_ms)
                ),
            )
            previous_up_ms = up_ms

    async def _draw_point(
        self,
        box: Any,
        attempt: int,
        default: Callable[..., Coroutine],
        rng: Any,
    ) -> tuple[float, float]:
        """
        Draw a point in a box, not past its last pixel: myuri rounds 30.5 -> 31 in a box 30..31.
        """
        x, y = await default(box, attempt)
        if box.height >= 20.0 and (x, y) != self.host.place:
            y = round(
                self.hand.draw_height(
                    y=y,
                    top=box.y,
                    height=box.height,
                    side=2 * (x - box.x) / box.width - 1.0,
                    rng=rng,
                ),
            )

        return (
            min(x, math.ceil(box.x + box.width) - 1),
            min(y, math.ceil(box.y + box.height) - 1),
        )

    @staticmethod
    async def _find_piece(
        host: PageHost,
        box: Any,
        offset: tuple[float, float],
        hit_test: str,
    ) -> tuple[Any, tuple[int, int]]:
        """
        Find the part of an element that Playwright presses, return its box and the pixel.
        """
        from myuri import BoundingBox

        left, top = offset
        piece: list[float] | None = await host.evaluate(
            TARGET.get(),
            f'(e, arg) => ({HUMANIZE_PIECE_JS})(e, arg, {hit_test})',
            {
                'left': box.x - left,
                'top': box.y - top,
                'right': box.x - left + box.width,
                'bottom': box.y - top + box.height,
            },
        )
        x: float = box.x + box.width / 2
        y: float = box.y + box.height / 2
        if piece:
            x, y = piece[0] + left, piece[1] + top
            box = BoundingBox(piece[2] + left, piece[3] + top, *piece[4:])

        return box, (math.floor(x), math.floor(y))

    async def _aim(
        self,
        host: PageHost,
        box: Any,
        attempt: int,
        default: Callable[..., Coroutine],
        rng: Any,
        **_: Any,
    ) -> tuple[float, float]:
        """
        Pick a point in a box where a press does the same as in the middle of it.
        """
        from myuri.page_functions import HIT_TEST_JS

        hit_test: str = f'(e, at) => ({HUMANIZE_HIT_JS})(e, at, {HIT_TEST_JS})'
        target: Any = TARGET.get()
        left, top = await host.offset(target) or (0.0, 0.0)
        box, middle = await self._find_piece(
            host=host,
            box=box,
            offset=(left, top),
            hit_test=hit_test,
        )
        middle_x, middle_y = middle
        if host.is_button_held:
            # Trap: Chrome gives no `drop` without a `dragover`, that one comes with a move only.
            is_there: bool = middle == tuple(map(math.floor, host.place or ()))

            return middle_x + is_there, middle_y

        if IS_EXACT.get():
            return middle

        points: list[tuple[float, float]] = [
            await self._draw_point(
                box=box,
                attempt=max(attempt, min(number, 1)),
                default=default,
                rng=rng,
            )
            for number in range(self.point_count)
        ]
        near_points: list[tuple[float, float]] = [
            (
                self.hand.draw_near(middle=middle_x, size=box.width, rng=rng),
                self.hand.draw_near(middle=middle_y, size=box.height, rng=rng),
            )
            for _ in range(self.point_count)
        ]
        if self._is_double_click():
            points = self._leave_place(points)
            near_points = [*self._leave_place(near_points), host.place]
        index: int = await host.evaluate(
            target,
            f'(e, arg) => ({HUMANIZE_AIM_JS})(e, arg, {hit_test})',
            {
                'points': [[x - left, y - top] for x, y in (*points, *near_points)],
                'wideCount': len(points),
                'middle': [middle_x - left, middle_y - top],
            },
        )

        return middle if index < 0 else [*points, *near_points][index]

    @staticmethod
    def _jump(host: PageHost, x: float, y: float, *, play: Callable, **_: Any) -> Any:
        """
        A move of Playwright: one event straight to the point.
        """
        return play([('move', x, y, 0)])

    @staticmethod
    def _scroll_into_view(host: PageHost, target: Any, **_: Any) -> Any:
        return target.scroll_into_view_if_needed(timeout=host.timeout)

    async def _measure(self, target: Any) -> dict[str, Any] | None:
        """
        Return the place of an element with the way of the wheel to it, None for a hidden one.
        """
        from myuri import run_async

        return await run_async(self.actions.measure(target))

    async def _roll_into_view(
        self,
        host: PageHost,
        target: Any,
        default: Callable[..., Coroutine],
        **_: Any,
    ):
        """
        Turn the wheel until an element is in view, a script moves the page when no wheel does.
        """
        from myuri import run_async

        roll_count: int = 0
        lost_count: int = 0
        plan: dict[str, Any] | None = await self._measure(target)
        if host.is_button_held and host.place and plan and not plan['inView']:
            if plan['region']:
                return

            # Trap: Chrome starts no drag of a card that the wheel has taken away from the mouse.
            x, y = host.place
            shift: float = math.copysign(12.0, plan['deltaY'])
            await run_async(self.actions.move(x, y + shift))
        while plan and not plan['inView'] and abs(plan['deltaY']) >= 1.0:
            is_lost: bool = lost_count == self.max_lost_rolls
            if is_lost or roll_count == self.max_rolls:
                await target.evaluate(HUMANIZE_NEAREST_JS, timeout=host.timeout)
                return

            box: dict[str, float] = plan['box']
            await default(target)
            plan = await self._measure(target)
            roll_count += 1
            if plan and plan['box'] == box:
                # Trap: a list under the mouse keeps the wheel of ABS until a rest of 500 ms, at
                # its end too, as with a mouse in Chrome.
                lost_count += 1
                await asyncio.sleep(self.wheel_rest_s)

    async def _roll_wheel(
        self,
        host: PageHost,
        dx: float,
        dy: float,
        default: Callable[..., Coroutine],
        play: Callable[..., Coroutine],
        rng: Any,
        **_: Any,
    ):
        """
        Turn the wheel by whole notches, less than half of one is one event of that distance.
        """
        from myuri import plan_wheel

        await self._take_hand()
        await self._use_mouse(pause=PRESS_TO_WHEEL)
        await host.drain()
        if 0.0 < max(abs(dx), abs(dy)) < self.notch_px / 2:
            await host.wheel(dx, dy)
            return

        if dy:
            await default(0.0, dy)
        if dx:
            steps: MoveSteps = plan_wheel(
                0.0,
                dx,
                rng,
                os=self.keyboard.os,
                settings=self.hand.settings,
            )
            # Trap: with Shift Chrome on a Mac scrolls up and down, elsewhere it scrolls sideways.
            # A wheel that tilts and a touchpad need no key.
            await play([
                (kind, distance, 0.0, at_ms)
                for kind, _, distance, at_ms in steps
            ])

    async def _meet_keyboard(self):
        """
        Learn the layout of the browser from the first page that tells it.
        """
        if self.keyboard.is_met:
            return

        char_by_code: dict[str, str] | None = await self.host.read_keyboard()
        if char_by_code:
            self.keyboard.meet(char_by_code)

    @staticmethod
    def _generate_key_steps(steps: list[tuple[float, str, str]]) -> list[tuple]:
        """
        Generate the steps that Actions of myuri plays for a plan of keys.
        """
        return [
            ('text', key, at_ms)
            if action == 'insert'
            else ('key', key, action, at_ms)
            for at_ms, action, key in steps
        ]

    async def _play_text(
        self,
        text: str,
        steps: list[tuple[float, str, str]],
        play: Callable[..., Coroutine],
        rng: Any,
    ):
        """
        Play a plan of myuri for a text with the keys of the layouts of the profile.
        """
        await self._meet_keyboard()
        if self.script_keys or self.keyboard.is_typed_as_us(text):
            steps = self.keyboard.hold_keys(steps=steps, hand=self.hand)
            await play(self._generate_key_steps(steps))
            return

        typed_text: TypedText = TypedText(
            host=self.host,
            keyboard=self.keyboard,
            hand=self.hand,
            rng=rng,
        )
        typed_text.lay_out(steps)
        await typed_text.play()

    async def _type(
        self,
        host: PageHost,
        text: str,
        play: Callable[..., Coroutine],
        rng: Any,
        **_: Any,
    ):
        """
        Type a text at the speed of the hand.
        """
        from myuri import plan_type

        typing: Any = self.actions.settings.typing
        generate_plan: Callable[[], list[tuple[float, str, str]]] = partial(
            plan_type,
            text,
            rng,
            os=self.keyboard.os,
            wpm=typing.wpm,
            mistake_multiplier=typing.mistake_multiplier,
            pauses=typing.pauses,
        )
        await self._play_text(
            text=text,
            steps=self.keyboard.pace_keys(
                steps=generate_plan(),
                other_steps=generate_plan(),
                hand=self.hand,
            ),
            play=play,
            rng=rng,
        )

    @staticmethod
    def _hold_chord(
        steps: list[tuple[float, str, str]],
        hold_ms: float,
    ) -> list[tuple[float, str, str]]:
        """
        Hold the last key of a chord as long as a script asks with `delay`.
        """
        down_ms: float = max(
            at_ms
            for at_ms, action, _ in steps
            if action == 'down'
        )
        up_ms: float = min(
            at_ms
            for at_ms, action, key in steps
            if action == 'up' and key not in MODIFIER_BY_KEY
        )
        extra_ms: float = down_ms + hold_ms - up_ms

        return [
            (max(at_ms + extra_ms, down_ms), action, key)
            if action == 'up'
            else (at_ms, action, key)
            for at_ms, action, key in steps
        ]

    async def _press_key(
        self,
        host: PageHost,
        key: str,
        play: Callable[..., Coroutine],
        rng: Any,
        **_: Any,
    ):
        """
        Press a key or a chord, a letter of it where the layout of the profile has that letter.
        """
        from myuri import plan_press

        typing: Any = self.actions.settings.typing
        steps: list[tuple[float, str, str]] = plan_press(
            key,
            rng,
            os=self.keyboard.os,
            wpm=typing.wpm,
            pauses=typing.pauses,
        )
        *names, letter = [key] if len(key) == 1 else key.split('+')
        modifiers: set[int] = {
            MODIFIER_BY_KEY[name]
            for name in (*names, *self.script_keys)
            if name in MODIFIER_BY_KEY
        }
        delay_ms: float | None = DELAY.get()
        if len(key) == 1 and not modifiers and not delay_ms:
            await self._play_text(text=key, steps=steps, play=play, rng=rng)
            return

        if delay_ms:
            steps = self._hold_chord(steps=steps, hold_ms=delay_ms)
        elif not names:
            steps = self.keyboard.hold_keys(steps=steps, hand=self.hand)
        stroke: KeyStroke | None = None
        if len(letter) == 1 and not set(names) - MODIFIER_BY_KEY.keys():
            await self._meet_keyboard()
            stroke = self.keyboard.find_moved_letter(letter)
        if not stroke:
            await play(self._generate_key_steps(steps))
            return

        typed_text: TypedText = TypedText(
            host=host,
            keyboard=self.keyboard,
            hand=self.hand,
            rng=rng,
        )
        typed_text.lay_out_chord(
            steps=steps,
            stroke=stroke,
            modifiers=sum(modifiers),
        )
        await typed_text.play()

    async def _use_keys(
        self,
        act: Callable[..., Coroutine],
        host: PageHost,
        keys: str,
        **tools: Any,
    ):
        """
        Type once the hand has come from the mouse or from the keys of another call.
        """
        await self._take_hand()
        is_text: bool = act == self._type or len(keys) == 1
        if self.typed_at_ms > host.pointed_at_ms:
            is_next_key: bool = self.is_text_typed and not is_text
            await self._wait_since(
                at_ms=self.typed_at_ms,
                pause=TEXT_TO_KEY if is_next_key else KEY_TO_KEY,
            )
        elif self.drives('mouse'):
            await self._wait_since(
                at_ms=host.pointed_at_ms,
                pause=MOUSE_TO_KEYS,
            )
        await act(host, keys, **tools)
        self.typed_at_ms = host.now()
        self.is_text_typed = is_text

    def hold_key(self, original: Callable, key: str) -> Any:
        """
        Press a key for a script and keep its name, a chord can start with it.
        """
        self.script_keys.add(key)

        return original(key)

    def release_key(self, original: Callable, key: str) -> Any:
        """
        Release a key for a script.
        """
        self.script_keys.discard(key)

        return original(key)

    def hold_button(self, original: Callable, **kwargs: Any) -> Any:
        """
        Press a button of the mouse for a script.
        """
        self.host.is_button_held = True

        return original(**kwargs)

    def release_button(self, original: Callable, **kwargs: Any) -> Any:
        """
        Release a button of the mouse for a script.
        """
        self.host.is_button_held = False

        return original(**kwargs)

    def run(self, owner: Any, flow: Flow) -> Any:
        """
        Run a flow: an awaitable in the async API, its result in the sync API.
        """
        coroutine: Coroutine = self._run(flow)
        if self.is_async:
            return coroutine

        return owner._sync(coroutine)

    async def _run(self, flow: Flow) -> Any:
        from myuri import run_async

        async with front(self.host.page):
            await wait_for_paint(self.host.page)
            try:
                return await run_async(flow)

            finally:
                await self._free_hand()

    def _timed(self, timeout: float | None, flow: Flow) -> Flow:
        previous: float | None = self.host.timeout
        self.host.timeout = timeout
        try:
            return (yield from flow)

        finally:
            self.host.timeout = previous

    @staticmethod
    def _named(call_name: str, flow: Flow) -> Flow:
        """
        Run the flow of a method, its errors start with the name that the script has called.
        """
        try:
            return (yield from flow)

        except PlaywrightError as error:
            # 'Locator.evaluate: Timeout 1000ms exceeded.' of a step inside a click.
            reason: str = API_NAME_PATTERN.sub('', error.message)
            raise rewrite_error(error, f'{call_name}: {reason}') from None

    @staticmethod
    def hold(delay: float | None, flow: Flow) -> Flow:
        """
        Run a flow that holds the button or the key as long as a script asks with `delay`.
        """
        DELAY.set(delay)
        try:
            return (yield from flow)

        finally:
            DELAY.set(None)

    def _follow(self, target: Any, click: Callable[..., Flow]) -> Flow:
        """
        Bring the mouse onto an element that goes on moving: `force` presses it without a check.
        """
        for _ in range(self.max_follows):
            yield from click(attempts=1, press=False)
            box: FloatRect | None = yield target.bounding_box(
                timeout=self.host.timeout,
            )
            x, y = self.host.place
            if box and (
                0.0 <= x - box['x'] < box['width']
                and 0.0 <= y - box['y'] < box['height']
            ):
                return

    def _leave_panel(self, target: Any) -> Flow:
        """
        Take the mouse out of a panel that has opened under it over an element.
        """
        offset: tuple[float, float] | None = yield self.host.offset(target)
        if offset is None or not self.host.place:
            return

        left, top = offset
        x, y = self.host.place
        place: list[float] | None = yield self.host.evaluate(
            target,
            HUMANIZE_LEAVE_JS,
            {'place': [x - left, y - top]},
        )
        if place:
            yield from self.actions.move(place[0] + left, place[1] + top)

    def _reach_again(
        self,
        target: Any,
        click: Callable[..., Flow],
        timeout: float,
        limit_ms: float,
    ) -> Flow:
        """
        Try to click or to move onto an element after a miss until the time is over.
        """
        from myuri import Missed
        from myuri.actions import RETRY_MS

        for wait_ms in chain(RETRY_MS, repeat(RETRY_MS[-1])):
            try:
                return (yield from click(attempts=1))

            except Missed as missed:
                if self.host.now() >= limit_ms:
                    raise PlaywrightTimeoutError(
                        f'Timeout {timeout:g}ms exceeded: {target._selector}: {missed}',
                    ) from None

            # A script can close what covers the element in another task: 'asyncio.create_task()'.
            if not self.host.is_button_held:
                yield self._free_hand()
            yield self.host.sleep(wait_ms)

        return None

    def _reach(self, target: Any, name: str, params: dict[str, Any], timeout: float) -> Flow:
        """
        Click, double-click or, for hover, move onto an element; a miss raises Playwright's timeout.
        """
        from myuri import Missed

        is_forced: bool = bool(params.get('force'))
        click: Callable[..., Flow] = partial(
            self.actions.click,
            target,
            button=params.get('button') or 'left',
            click_count=params.get('click_count') or (2 if name == 'dblclick' else 1),
            modifiers=params.get('modifiers') or (),
            position=params.get('position'),
            force=is_forced,
            press=name != 'hover',
            timeout=timeout,
        )
        TARGET.set(target)
        IS_EXACT.set(bool(params.get('is_exact')))
        try:
            if is_forced and name != 'hover':
                yield from self._follow(target=target, click=click)
            return (yield from click(attempts=1))

        except (Missed, PlaywrightError) as error:
            limit_ms: float = self.host.now() + (timeout or math.inf)
            if isinstance(error, Missed):
                yield from self._leave_panel(target)
                # Workaround: the wheel of myuri goes up and down only. It does not reach a cell of
                # a wide table and an element that a frame below the window has to scroll to.
                yield target.evaluate(HUMANIZE_NEAREST_JS, timeout=timeout)
            # A redirect while the mouse is on its way: 'Execution context was destroyed'.
            elif not is_retried(error):
                raise

            return (yield from self._reach_again(
                target=target,
                click=click,
                timeout=timeout,
                limit_ms=limit_ms,
            ))

        finally:
            TARGET.set(None)
            IS_EXACT.set(False)

    def pointer_flow(
        self,
        target: Any,
        name: str,
        params: dict[str, Any],
        timeout: float,
        original: Callable[[], Any],
    ) -> Flow:
        """
        click, dblclick, hover, check and uncheck of a locator.
        """
        if not self.drives('mouse'):
            yield from self.actions.into_view(target)
            yield self._free_hand()
            return (yield original())

        is_checkbox: bool = name in ('check', 'uncheck')
        wanted: bool = name == 'check'
        if is_checkbox and (yield target.is_checked(timeout=timeout)) == wanted:
            return None

        can_leave: bool = name in ('click', 'dblclick') and not params.get('no_wait_after')
        if can_leave:
            yield self.host.open_session()
        yield from self.hold(
            params.get('delay'),
            self._reach(target, name, params, timeout),
        )
        if can_leave:
            yield self._free_hand()
            yield self.host.wait_for_leave()
        if is_checkbox and (yield target.is_checked(timeout=timeout)) != wanted:
            raise PlaywrightError(
                f'Clicking the checkbox did not change its state: {target._selector}',
            )

        return None

    def drag_flow(
        self,
        source: Any,
        target: Any,
        params: dict[str, Any],
        timeout: float,
    ) -> Flow:
        """
        Press on an element, take it to another one and release: `card.drag_to(column)`.
        """
        from myuri import plan_click

        yield from self._reach(
            source,
            'hover',
            {
                'position': params.get('source_position'),
                'force': params.get('force'),
                # A slider moves its knob by 'event.clientX - start': as far as from the press.
                'is_exact': bool(params.get('target_position')),
            },
            timeout,
        )
        press: dict[str, Any] = plan_click(
            self.actions.rng,
            os=self.actions.os,
        )
        # ABS counts a press soon after a click as the second one of a double click, as with a real
        # mouse, and Chrome then selects text instead of dragging.
        rest_ms: float = self.host.released_at_ms + 600.0 - self.host.now()
        yield self.host.sleep(max(press['dwell_ms'], rest_ms))
        yield self.host.down('left')
        try:
            # Trap: what the mouse drags lies over the target, 'force' leaves out the check of that.
            yield from self._reach(
                target,
                'hover',
                {'position': params.get('target_position'), 'force': True},
                timeout,
            )
            yield self.host.sleep(press['dwell_ms'])

        finally:
            yield self.host.up('left')

        return None

    def _is_typed(self, target: Any, text: str, timeout: float) -> Flow:
        """
        Check if keys can fill a field that is no date or color and not read-only.
        """
        if not (yield target.is_editable(timeout=timeout)):
            return False

        field_type: str = yield target.evaluate('e => e.type || ""', timeout=timeout)
        # Enter in an <input> sends its form, `fill()` drops the line break there.
        if '\n' in text and field_type not in ('', 'textarea'):
            return False

        return field_type not in HUMANIZE_PICKER_TYPES

    def _fill_at_once(
        self,
        target: Any,
        text: str,
        timeout: float,
        original: Callable[[], Any],
    ) -> Flow:
        """
        Fill a field without keys, a watched text goes only into the element that was checked.
        """
        yield self._free_hand()
        if not KEY_CHECK.get() or not text:
            return (yield original())

        # Trap: `fill()` of Playwright waits for a locked field, also on the next page of the tab.
        if not (yield target.is_editable(timeout=timeout)):
            raise PlaywrightError('Element is not editable')

        element: Any = yield target.element_handle(timeout=timeout)
        yield element.focus()
        yield self.host.check_key()

        return (yield element.fill(text, timeout=timeout))

    def press(self, key: str) -> Flow:
        """
        Press a key or a chord, patchright has no Shift in 'Control+A' and myuri adds one.
        """
        *names, letter = key.split('+')
        if names and 'Shift' not in names and len(letter) == 1:
            letter = letter.lower()

        return self.actions.key('+'.join([*names, letter]))

    def _type_lines(self, text: str) -> Flow:
        """
        Type a text with Shift+Enter between its lines, Enter alone sends a chat message.
        """
        for index, line in enumerate(text.replace('\r\n', '\n').split('\n')):
            if index:
                yield from self.actions.key('Shift+Enter')
            if line:
                yield from self.actions.type(line)

    def keys_flow(
        self,
        target: Any,
        kind: str,
        text: str,
        params: dict[str, Any],
        timeout: float,
        original: Callable[[], Any],
    ) -> Flow:
        """
        fill, type, press_sequentially and press of a locator.
        """
        from myuri import primary_modifier

        if self.drives('scroll') and kind != 'press':
            yield from self.actions.into_view(target)
        fill_at_once: Callable[[], Flow] = partial(
            self._fill_at_once,
            target=target,
            text=text,
            timeout=timeout,
            original=original,
        )
        if kind == 'fill' and not (yield from self._is_typed(target, text, timeout)):
            return (yield from fill_at_once())

        if kind == 'fill' and self.drives('mouse'):
            is_focused: bool = yield target.evaluate(
                'e => e.ownerDocument.activeElement === e',
                timeout=timeout,
            )
            if not is_focused:
                yield from self._reach(target, 'click', {'force': params.get('force')}, timeout)
        if not self.drives('keyboard') or text == '':
            return (yield from fill_at_once())

        yield self._take_hand()
        yield target.focus(timeout=timeout)
        if kind == 'press':
            yield self.host.open_session()
            yield from self.hold(params.get('delay'), self.press(text))
            if not params.get('no_wait_after'):
                yield self._free_hand()
                yield self.host.wait_for_leave()
            return None

        if kind == 'fill':
            # Typing replaces what the field held, as fill() does.
            if (yield target.evaluate(HUMANIZE_FILLED_JS, timeout=timeout)):
                yield from self.actions.key(f'{primary_modifier(self.actions.os)}+a')
                # Workaround: abs before 159.0.8154.113 on a Mac ignores Ctrl+A of a Windows or
                # Linux identity, and the text lands after the old one.
                yield target.select_text(force=params.get('force'), timeout=timeout)
            return (yield from self._type_lines(text))

        return (yield from self.actions.type(text))


class Humanizer:
    """
    Humanize on every page of a browser context, the pages opened later too.
    """

    def __init__(
        self,
        options: HumanizeOptions,
        os: str,
        seed: int | None,
        languages: list[str],
        is_abs: bool,
    ):
        try:
            from myuri import make_rng

        except ImportError as error:
            raise ImportError(HUMANIZE_MISSING_HINT) from error

        self.options: HumanizeOptions = options
        self.keyboard: ProfileKeyboard = ProfileKeyboard(
            os=os,
            languages=languages,
        )
        self.mouse: ProfileMouse = ProfileMouse(os=os, is_abs=is_abs)
        # One stream for every page, so two pages never replay the same draws.
        self.rng: Any = make_rng(options.seed)
        self.hand: ProfileHand = ProfileHand(
            seed=options.seed if seed is None else seed,
            start_seed=options.seed,
            os=os,
            settings=self.mouse.generate_settings(options.settings),
        )

    def attach(self, context: Any):
        """
        Wrap the input methods of the pages of a context, the new ones as they open.
        """
        is_async: bool = inspect.iscoroutinefunction(type(context).new_page)
        context.on('page', lambda page: self.attach_page(page, is_async))
        for page in context.pages:
            self.attach_page(page, is_async)

    def attach_page(self, page: Any, is_async: bool):
        """
        Wrap the input methods of one page.
        """
        if getattr(page, PAGE_ATTRIBUTE, None):
            return

        humanizer: PageHumanizer = PageHumanizer(
            page=page,
            options=self.options,
            keyboard=self.keyboard,
            mouse=self.mouse,
            hand=self.hand,
            rng=self.rng,
            is_async=is_async,
        )
        setattr(page, PAGE_ATTRIBUTE, humanizer)
        # An element knows the inner page of patchright only.
        setattr(page._impl_obj, PAGE_ATTRIBUTE, humanizer)
        self._wrap_locator_class(type(page.locator('html')))
        self._wrap_locator_class(
            ElementHandle if is_async else SyncElementHandle,
        )
        self._wrap_frame_class(type(page.main_frame))
        self._wrap_input(page, humanizer)
        for name in SELECTOR_METHODS:
            setattr(page, name, self._route_selector(page, name))

    @staticmethod
    def _wrap_input(page: Any, humanizer: PageHumanizer):
        """
        Wrap Mouse and Keyboard of a page.
        """
        mouse: Any = page.mouse
        keyboard: Any = page.keyboard
        actions: Any = humanizer.actions
        raw_move, raw_click, raw_dblclick = mouse.move, mouse.click, mouse.dblclick
        raw_wheel, raw_type, raw_press = mouse.wheel, keyboard.type, keyboard.press

        def driven(channel: str, original: Callable, flow: Callable[..., Flow]) -> Callable:
            @wraps(original)
            def method(*args: Any, **kwargs: Any) -> Any:
                if not humanizer.drives(channel):
                    return original(*args, **kwargs)

                return humanizer.run(page, flow(*args, **kwargs))

            return method

        def move(x: float, y: float, steps: int | None = None) -> Flow:
            return actions.move(x, y)

        def click(x: float, y: float, **kwargs: Any) -> Flow:
            button: str = kwargs.get('button') or 'left'

            return humanizer.hold(
                kwargs.get('delay'),
                actions.click_at(x, y, button, kwargs.get('click_count') or 1),
            )

        def dblclick(x: float, y: float, **kwargs: Any) -> Flow:
            return click(x, y, **kwargs, click_count=2)

        mouse.move = driven('mouse', raw_move, move)
        mouse.click = driven('mouse', raw_click, click)
        mouse.dblclick = driven('mouse', raw_dblclick, dblclick)
        mouse.down = partial(humanizer.hold_button, mouse.down)
        mouse.up = partial(humanizer.release_button, mouse.up)
        mouse.wheel = driven(
            'scroll',
            raw_wheel,
            lambda delta_x, delta_y: actions.wheel(delta_x, delta_y),
        )
        keyboard.type = driven(
            'keyboard',
            raw_type,
            lambda text, delay=None: actions.type(text),
        )
        keyboard.press = driven(
            'keyboard',
            raw_press,
            lambda key, delay=None: humanizer.hold(delay, humanizer.press(key)),
        )
        keyboard.down = partial(humanizer.hold_key, keyboard.down)
        keyboard.up = partial(humanizer.release_key, keyboard.up)

    @staticmethod
    def _route_selector(owner: Any, name: str) -> Callable:
        """
        page.click(selector) and the others: the flow of the locator, on the first match.
        """
        original: Callable = getattr(owner, name)

        @wraps(original)
        def method(*args: Any, **kwargs: Any) -> Any:
            params: dict[str, Any] = dict(
                inspect.signature(original).bind(*args, **kwargs).arguments,
            )
            strict: bool | None = params.pop('strict', None)
            is_drag: bool = name == 'drag_and_drop'
            locator: Any = owner.locator(params.pop('source' if is_drag else 'selector'))
            if is_drag:
                target: Any = owner.locator(params['target'])
                params['target'] = target if strict else target.first

            return getattr(
                locator if strict else locator.first,
                'drag_to' if is_drag else name,
            )(**params)

        return method

    @classmethod
    def _wrap_frame_class(cls, frame_class: type):
        if getattr(frame_class, PAGE_ATTRIBUTE, False):
            return

        setattr(frame_class, PAGE_ATTRIBUTE, True)
        for name in SELECTOR_METHODS:
            original: Callable = getattr(frame_class, name)

            def make(original: Callable, name: str) -> Callable:
                @wraps(original)
                def method(self: Any, *args: Any, **kwargs: Any) -> Any:
                    if not getattr(self.page, PAGE_ATTRIBUTE, None):
                        return original(self, *args, **kwargs)

                    return cls._route_selector(self, name)(*args, **kwargs)

                return method

            setattr(frame_class, name, make(original, name))

    @staticmethod
    def _wrap_locator_class(locator_class: type):
        if getattr(locator_class, PAGE_ATTRIBUTE, False):
            return

        setattr(locator_class, PAGE_ATTRIBUTE, True)
        for name in LOCATOR_METHODS:
            original: Callable | None = getattr(locator_class, name, None)
            # ElementHandle has no 'drag_to' and 'press_sequentially'.
            if original is None:
                continue

            def make(original: Callable, name: str) -> Callable:
                @wraps(original)
                def method(self: Any, *args: Any, **kwargs: Any) -> Any:
                    humanizer: PageHumanizer | None = getattr(
                        self._impl_obj._frame._page,
                        PAGE_ATTRIBUTE,
                        None,
                    )
                    params: dict[str, Any] = dict(
                        inspect.signature(original).bind(self, *args, **kwargs).arguments,
                    )
                    params.pop('self', None)
                    if not humanizer or params.get('trial'):
                        return original(self, **params)

                    flow: Flow | None = Humanizer._locator_flow(
                        humanizer,
                        self,
                        name,
                        params,
                    )
                    if flow is None:
                        return original(self, **params)

                    return humanizer.run(self, flow)

                return method

            setattr(locator_class, name, make(original, name))

    @staticmethod
    def _locator_flow(
        humanizer: PageHumanizer,
        locator: Any,
        name: str,
        params: dict[str, Any],
    ) -> Flow | None:
        """
        The flow of a wrapped Locator or ElementHandle method, None when humanize drives none of its
        channels.
        """
        inner: Any = locator._impl_obj
        is_handle: bool = isinstance(locator, ElementHandle | SyncElementHandle)
        target: Any = HandleTarget(inner) if is_handle else inner
        call_name: str = f'{"ElementHandle" if is_handle else "Locator"}.{name}'
        timeout: float = params.get('timeout')
        if timeout is None:
            timeout = inner._frame._page._timeout_settings.timeout()
        if name == 'set_checked':
            name = 'check' if params['checked'] else 'uncheck'
            params = {key: value for key, value in params.items() if key != 'checked'}

        def call_original() -> Any:
            return getattr(inner, name)(**_to_impl_params(params))

        if name in ('click', 'dblclick', 'hover', 'check', 'uncheck'):
            if not (humanizer.drives('mouse') or humanizer.drives('scroll')):
                return None

            flow: Flow = humanizer.pointer_flow(target, name, params, timeout, call_original)
        elif name == 'drag_to':
            if not humanizer.drives('mouse'):
                return None

            flow = humanizer.drag_flow(target, params['target']._impl_obj, params, timeout)
        elif name == 'scroll_into_view_if_needed':
            if not humanizer.drives('scroll'):
                return None

            flow = humanizer.actions.into_view(target)
        else:
            kind: str = 'type' if name == 'press_sequentially' else name
            text: str = params.get('value', params.get('text', params.get('key', '')))
            if not any(humanizer.drives(channel) for channel in HUMANIZE_CHANNELS):
                return None

            flow = humanizer.keys_flow(target, kind, text, params, timeout, call_original)

        return humanizer._timed(timeout, humanizer._named(call_name, flow))


def _to_impl_params(params: dict[str, Any]) -> dict[str, Any]:
    """
    Keyword arguments of a public method for its impl method: click_count -> clickCount.
    """
    impl_params: dict[str, Any] = {}
    for key, value in params.items():
        if value is None:
            continue

        head, *rest = key.split('_')
        impl_params[head + ''.join(word.title() for word in rest)] = value

    return impl_params


def listen_to_mouse(page: Any, listener: MouseListener):
    """
    Send a listener what humanize does with the mouse of a page.
    """
    humanizer: PageHumanizer = getattr(page, PAGE_ATTRIBUTE)
    humanizer.host.listener = listener


def leave_mouse(page: Any, listener: MouseListener):
    """
    Send a listener nothing more, another one of the page stays.
    """
    humanizer: PageHumanizer = getattr(page, PAGE_ATTRIBUTE)
    if humanizer.host.listener is listener:
        humanizer.host.listener = None


def find_wheel_notch(page: Any) -> float:
    """
    Return the distance of one notch of the wheel of a page, 0.0 for a touchpad.
    """
    humanizer: PageHumanizer = getattr(page, PAGE_ATTRIBUTE)

    return humanizer.notch_px


@contextmanager
def watch_keys(check: Callable[[], Awaitable[None]]) -> Iterator[None]:
    """
    Run a check before each key that this task presses with humanize, its error ends the typing.
    """
    token: Token = KEY_CHECK.set(check)
    try:
        yield

    finally:
        KEY_CHECK.reset(token)


def attach_humanize(
    context: Any,
    setting: HumanizeSetting,
    os: str,
    seed: int | None,
    languages: list[str],
    is_abs: bool,
):
    """
    Turn humanize on for a browser context of patchright, with the hand of the seed of a profile.
    """
    if not HumanizeOptions.is_enabled(setting):
        return

    options: HumanizeOptions = HumanizeOptions(setting)
    Humanizer(
        options=options,
        os=os,
        seed=seed,
        languages=languages,
        is_abs=is_abs,
    ).attach(context)
