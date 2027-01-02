import asyncio
import contextlib
import random
import re
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from time import monotonic
from urllib.parse import quote_plus

from loguru import logger
from patchright.async_api import (
    Dialog,
    ElementHandle,
    Error as PlaywrightError,
    FileChooser,
    Frame,
    Page,
)
from pydantic import TypeAdapter

from antidetect.ai.constants import (
    CODE_FIELD_PATTERN,
    DRIVEN_KEYS,
    EDIT_CHORDS,
    FOCUSED_FIELD_JS,
    FRAME_PLACE_JS,
    LIST_AT_POINT_JS,
    LIST_LINES_JS,
    SELECTED_TEXT_JS,
    TYPED_KINDS,
    WRITE_CLIPBOARD_JS,
)
from antidetect.ai.page_reader import PageReader
from antidetect.ai.structures import (
    HandStep,
    HandStepKind,
    ListLine,
    PersonPress,
    Point,
)
from antidetect.ai.value_book import ValueBook
from antidetect.humanize import find_wheel_notch

LIST_LINES: TypeAdapter[list[ListLine] | None] = TypeAdapter(
    list[ListLine] | None,
)


class PageDriver:
    """
    Person at the live picture of a page, whose clicks and keys go through the hand of the profile.
    """

    def __init__(
        self,
        reader: PageReader,
        is_mac: bool,
        has_window: bool,
        holder: str,
    ):
        self.reader: PageReader = reader
        self.is_mac: bool = is_mac
        self.has_window: bool = has_window
        self.holder: str = holder
        self.on_copy: Callable[[str], object] | None = None
        self.steps: deque[HandStep | PersonPress] = deque()
        self.has_steps: asyncio.Event = asyncio.Event()
        self.press: PersonPress | None = None
        self.job: asyncio.Task[None] | None = None
        self.job_step: HandStep | None = None
        self.worker: asyncio.Task[None] | None = None
        self.watcher: asyncio.Task[None] | None = None
        self.last_press: HandStep | None = None
        self.last_press_at: float = 0.0
        self.lines: list[ListLine] = []
        self.list_element: ElementHandle | None = None
        self.list_place: Point | None = None
        self.secret_by_field: dict[str, str] = {}
        self.is_silent: bool = False
        self.is_ending: bool = False
        self.is_cut: bool = False
        self.has_lost: bool = False
        self.had_typing: bool = False
        self.ending: asyncio.Task[bool] | None = None
        self.started_at: float = monotonic()
        self.heard_at: float = self.started_at
        self.used_at: float = monotonic()
        self.max_steps: int = 60
        self.poll_s: float = 0.05
        self.step_limit_s: float = 20.0
        self.letter_limit_s: float = 0.6
        self.hold_limit_s: float = 3.0
        self.lost_limit_s: float = 8.0
        self.idle_limit_s: float = 120.0
        self.long_press_s: float = 0.35
        self.double_click_s: float = 0.6
        self.same_place_px: float = 5.0
        self.wheel_place_px: float = 10.0
        self.wheel_pause_s: float = 0.1
        self.load_timeout_ms: float = 30000.0
        self.leave_timeout_s: float = 3.0
        self.action_by_kind: dict[
            HandStepKind,
            Callable[[Page, HandStep], Awaitable[None]],
        ] = {
            HandStepKind.REST: self._rest,
            HandStepKind.WHEEL: self._roll,
            HandStepKind.TEXT: self._type,
            HandStepKind.KEY: self._press_key,
            HandStepKind.PASTE: self._paste,
        }

    @property
    def is_lost(self) -> bool:
        """
        Check if the window of the person is silent for too long.
        """
        return monotonic() - self.heard_at > self.lost_limit_s

    @property
    def is_idle(self) -> bool:
        """
        Check if the person has left the page alone for some time.
        """
        return monotonic() - self.used_at > self.idle_limit_s

    @property
    def is_working(self) -> bool:
        """
        Check if the hand has not done all steps of the person yet.
        """
        return bool(self.steps or self.job_step)

    @property
    def is_typing(self) -> bool:
        """
        Check if letters or keys of the person are not on the page yet.
        """
        return any(
            isinstance(step, HandStep) and step.kind in TYPED_KINDS
            for step in (self.job_step, *self.steps)
        )

    @property
    def dialog(self) -> Dialog | None:
        """
        Return the open alert(), confirm() or prompt() of the page.
        """
        return self.reader.dialog

    @property
    def chooser(self) -> FileChooser | None:
        """
        Return the question of the page for a file.
        """
        return self.reader.chooser

    @staticmethod
    def _is_near(first: Point, second: Point, distance_px: float) -> bool:
        """
        Check if two places are one for a hand.
        """
        dx: float = abs(first.x - second.x)
        dy: float = abs(first.y - second.y)

        return max(dx, dy) < distance_px

    def _generate_chord(self, step: HandStep) -> str:
        """
        Generate the chord of the system of the profile: Cmd+A of a Mac -> 'Control+a' of Windows.
        """
        modifiers: list[str] = [name for name in step.modifiers if name != 'Shift']
        shift: list[str] = [name for name in step.modifiers if name == 'Shift']
        chord: str = '+'.join([*modifiers, step.key])
        if step.is_mac != self.is_mac:
            chords: dict[str, str] = {
                own if step.is_mac else other: other if step.is_mac else own
                for own, other in EDIT_CHORDS
            }
            primary: tuple[str, str] = ('Meta', 'Control')
            if self.is_mac:
                primary = ('Control', 'Meta')
            own_modifiers: list[str] = [
                primary[1] if name == primary[0] else name
                for name in modifiers
            ]
            chord = chords.get(chord) or '+'.join([*own_modifiers, step.key])

        return '+'.join([*shift, chord])

    @staticmethod
    def generate_address(text: str) -> str | None:
        """
        Generate the address for the words of the address bar, None for one that no tab opens.
        """
        words: str = text.strip()
        # 'localhost:8080' has a port, 'chrome://settings' and 'file:///etc' have a scheme.
        scheme: re.Match[str] | None = re.match(r'([a-z][a-z\d+.-]*):(?!\d)', words, re.IGNORECASE)
        if scheme:
            return words if scheme[1].lower() in ('http', 'https') else None

        host: str = re.split(r'[/?#]', words, maxsplit=1)[0]
        is_address: bool = ' ' not in host and bool(
            re.search(r'[^.]\.[^.]', host) or re.match(r'localhost(:\d+)?$', host),
        )
        if is_address:
            return f'https://{words}'

        return f'https://www.google.com/search?q={quote_plus(words)}' if words else None

    def _leave_rest(self, step: HandStep):
        """
        Stop on the way to where the pointer of the person has rested, a click there keeps it.
        """
        rest: HandStep | None = self.job_step
        if not rest or rest.kind is not HandStepKind.REST:
            return

        is_same_place: bool = step.kind is HandStepKind.DOWN and self._is_near(
            first=step.place,
            second=rest.place,
            distance_px=self.same_place_px,
        )
        if not is_same_place:
            self.job.cancel()

    def _is_extra(self, step: HandStep) -> bool:
        """
        Check if a step repeats what a slow hand has too much of, like a held arrow.
        """
        if len(self.steps) < self.max_steps or step.kind is HandStepKind.DOWN:
            return False

        last_step: HandStep | PersonPress = self.steps[-1]
        if step.kind is not HandStepKind.KEY:
            return step.kind not in TYPED_KINDS

        return isinstance(last_step, HandStep) and last_step.key == step.key

    def _join(self, step: HandStep) -> HandStep | None:
        """
        Join a step with the last one that waits, None for one that stands alone.
        """
        if not self.steps:
            return None

        last_step: HandStep | PersonPress = self.steps[-1]
        if isinstance(last_step, PersonPress) or last_step.kind is not step.kind:
            return None

        if step.kind is HandStepKind.TEXT:
            return step.model_copy(update={'text': last_step.text + step.text})

        if step.kind is HandStepKind.WHEEL:
            return step.model_copy(
                update={'dx': last_step.dx + step.dx, 'dy': last_step.dy + step.dy},
            )

        return step if step.kind is HandStepKind.REST else None

    def _follow_press(self, step: HandStep):
        """
        Move the pressed button of the person or let it go.
        """
        if not self.press:
            return

        if step.kind is HandStepKind.DRAG:
            self.press.point = step.place
        self.press.is_over = self.press.is_over or step.kind is HandStepKind.UP
        self.press.has_news.set()

    def take(self, step: HandStep):
        """
        Take a step of the person, the hand does it after the ones before.
        """
        self.heard_at = monotonic()
        if step.kind is HandStepKind.ALIVE or self.is_ending:
            return

        self.used_at = self.heard_at
        if step.kind in (HandStepKind.DRAG, HandStepKind.UP):
            self._follow_press(step)
            return

        if self._is_extra(step):
            return

        joined_step: HandStep | None = self._join(step)
        if joined_step:
            self.steps[-1] = joined_step
        elif step.kind is HandStepKind.DOWN:
            self.press = PersonPress(step=step, started_at=self.heard_at)
            self.steps.append(self.press)
        else:
            self.steps.append(step)
        self._leave_rest(step)
        self.has_steps.set()

    async def _rest(self, page: Page, step: HandStep):
        """
        Bring the mouse to where the pointer of the person rests, menus open there.
        """
        if not self.steps:
            await page.mouse.move(step.x, step.y)

    async def _find_list(
        self,
        page: Page,
        place: Point,
    ) -> ElementHandle | None:
        """
        Find the list of a page under a point, in its frames too.
        """
        owner: Page | Frame = page
        x, y = place
        while True:
            handle: ElementHandle | None = (
                await owner.evaluate_handle(LIST_AT_POINT_JS, [x, y])
            ).as_element()
            if not handle:
                return None

            frame: Frame | None = await handle.content_frame()
            if not frame:
                return handle

            left, top = await handle.evaluate(FRAME_PLACE_JS)
            x, y = x - left, y - top
            owner = frame

    async def _read_list(self, page: Page, place: Point) -> bool:
        """
        Show the lines of a list under a point to the person, return if there is one.
        """
        element: ElementHandle | None = await self._find_list(
            page=page,
            place=place,
        )
        lines: list[ListLine] | None = None
        if element:
            lines = LIST_LINES.validate_python(
                await element.evaluate(LIST_LINES_JS),
            )
        if not lines:
            return False

        self.list_element = element
        self.list_place = place
        self.lines = lines

        return True

    @contextlib.asynccontextmanager
    async def _hold_modifiers(
        self,
        page: Page,
        step: HandStep,
    ) -> AsyncIterator[None]:
        """
        Hold Shift, Cmd or Ctrl during a click, as the person does.
        """
        chord: list[str] = self._generate_chord(step).split('+')[:-1]
        names: list[str] = [name for name in chord if name != 'Alt']
        held_names: list[str] = []
        try:
            for name in names:
                await page.keyboard.down(name)
                held_names.append(name)
                await asyncio.sleep(random.uniform(0.05, 0.12))
            yield

        finally:
            for name in reversed(held_names):
                await page.keyboard.up(name)

    async def _is_click(self, press: PersonPress) -> bool:
        """
        Wait for the end of a press, a long one and one that moves is not a click.
        """
        while not press.is_over and not press.point:
            left_s: float = press.started_at + self.long_press_s - monotonic()
            if left_s <= 0:
                return False

            press.has_news.clear()
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(left_s):
                    await press.has_news.wait()

        return not press.point

    async def _drag(self, page: Page, press: PersonPress):
        """
        Hold the button while the person does and take the mouse where they go.
        """
        # Trap: a press soon after a click in the same place is the second one of a double click.
        rest_s: float = self.last_press_at + self.double_click_s - monotonic()
        await asyncio.sleep(max(random.uniform(0.05, 0.15), rest_s))
        await page.mouse.down(button=press.step.button)
        self.reader.mouse.press()
        place: Point | None = None
        try:
            while True:
                press.has_news.clear()
                if press.point and press.point != place:
                    place = press.point
                    await page.mouse.move(*place)
                elif press.is_over:
                    return
                else:
                    await press.has_news.wait()

        finally:
            await page.mouse.up(button=press.step.button)

    async def _click(self, page: Page, press: PersonPress):
        """
        Press a button where the person does, a list of the page is shown in its own way.
        """
        step: HandStep = press.step
        place: Point = step.place
        # Chrome draws its menu of the right button over all windows of the computer.
        if step.button == 'right' and self.has_window:
            return

        # The second press of a double click goes where the first one was: a hand does not move.
        is_second: bool = (
            step.count > 1
            and self.last_press is not None
            and self._is_near(
                first=place,
                second=self.last_press.place,
                distance_px=self.same_place_px,
            )
        )
        if is_second:
            place = self.last_press.place
        async with self._hold_modifiers(page=page, step=step):
            finder: asyncio.Task[bool] = asyncio.create_task(
                self._read_list(page=page, place=place),
            )
            try:
                await page.mouse.move(*place)
                if await finder:
                    return

            finally:
                finder.cancel()
            if await self._is_click(press):
                await page.mouse.click(*place, button=step.button)
            else:
                await self._drag(page=page, press=press)
        self.last_press = step.model_copy(update={'x': place.x, 'y': place.y})
        self.last_press_at = monotonic()

    async def _roll(self, page: Page, step: HandStep):
        """
        Turn the wheel where the pointer of the person is, by whole notches of a mouse.
        """
        place: Point | None = self.reader.mouse.place
        is_there: bool = place is not None and self._is_near(
            first=place,
            second=step.place,
            distance_px=self.wheel_place_px,
        )
        if not is_there:
            await page.mouse.move(step.x, step.y)
        notch_px: float = find_wheel_notch(page)
        dx, dy = step.dx, step.dy
        while True:
            await asyncio.sleep(
                0 if max(abs(dx), abs(dy)) > notch_px else self.wheel_pause_s,
            )
            if not self.steps:
                break

            other: HandStep | PersonPress = self.steps[0]
            if isinstance(other, PersonPress) or other.kind is not step.kind:
                break

            self.steps.popleft()
            dx, dy = dx + other.dx, dy + other.dy
        if notch_px:
            # A touchpad of the person sends 3 pixels at a time, a mouse has whole notches only.
            dx = round(dx / notch_px) * notch_px
            dy = round(dy / notch_px) * notch_px
        if dx or dy:
            await page.mouse.wheel(dx, dy)

    async def _list_focused_frames(self, page: Page) -> list[Frame]:
        """
        Return the frames from the page to the one with the field in focus.
        """
        frames: list[Frame] = []
        for frame in page.frames:
            with contextlib.suppress(PlaywrightError):
                if await frame.evaluate('() => document.hasFocus()'):
                    frames.append(frame)

        return frames

    async def _note_secret(self, page: Page):
        """
        Remember a password or a code that the person has typed, no model gets it later.
        """
        for frame in await self._list_focused_frames(page):
            with contextlib.suppress(PlaywrightError):
                focused: list[str] | None = await frame.evaluate(
                    FOCUSED_FIELD_JS,
                )
                if not focused:
                    continue

                kind, names, text = focused
                is_secret: bool = (
                    kind == 'password'
                    or ValueBook.is_secret_field(names)
                    or bool(re.search(CODE_FIELD_PATTERN, names, re.IGNORECASE))
                )
                if is_secret and text:
                    self.secret_by_field[f'{frame.url} {names}'] = text

    async def _type(self, page: Page, step: HandStep):
        """
        Type letters in the rhythm of the hand.
        """
        await page.keyboard.type(step.text)
        await self._note_secret(page)

    async def _read_selection(self, page: Page) -> str:
        """
        Return the chosen text of a page, nothing for a field with a password.
        """
        for frame in await self._list_focused_frames(page):
            text: str = await frame.evaluate(SELECTED_TEXT_JS)
            if text:
                return text

        return ''

    async def _press_key(self, page: Page, step: HandStep):
        """
        Press a key or a chord, a copied text goes to the person too.
        """
        is_letter: bool = (
            len(step.key) == 1
            and step.key.isascii()
            and step.key.isalnum()
        )
        if step.key not in DRIVEN_KEYS and not (is_letter and step.modifiers):
            return

        chord: str = self._generate_chord(step)
        if chord in ('Control+c', 'Control+x', 'Meta+c', 'Meta+x') and self.on_copy:
            self.on_copy(await self._read_selection(page))
        await page.keyboard.press(chord)

    async def _write_clipboard(self, page: Page, text: str) -> bool:
        """
        Put a text on the clipboard of the browser, return if the page let it.
        """
        for frame in reversed(await self._list_focused_frames(page)):
            with contextlib.suppress(PlaywrightError):
                if await frame.evaluate(WRITE_CLIPBOARD_JS, text):
                    return True

        return False

    async def _paste(self, page: Page, step: HandStep):
        """
        Paste a text of the person with the keys of the profile, a page without HTTPS gets it typed.
        """
        primary: str = 'Meta' if self.is_mac else 'Control'
        # The clipboard is open to a page for a moment after a key: this one begins the chord.
        await page.keyboard.down(primary)
        try:
            is_written: bool = await self._write_clipboard(
                page=page,
                text=step.text,
            )
            if is_written:
                await page.keyboard.press('v')

        finally:
            await page.keyboard.up(primary)
        if not is_written:
            await page.keyboard.type(step.text)
        await self._note_secret(page)

    async def _do(self, step: HandStep | PersonPress):
        """
        Do a step in the tab where the person is now.
        """
        page: Page = await self.reader.get_page()
        await self.reader.mouse.follow(page)
        if isinstance(step, PersonPress):
            await self._click(page=page, press=step)
            return

        await self.action_by_kind[step.kind](page, step)

    def _determine_limit(self, step: HandStep) -> float:
        """
        Determine how long a page can take for a step.
        """
        return self.step_limit_s + self.letter_limit_s * len(step.text)

    async def _wait_job(self) -> bool:
        """
        Wait for the end of a step, return False when a page that does not answer has lost it.
        """
        deadline: float = monotonic() + self._determine_limit(self.job_step)
        while not self.job.done():
            await asyncio.wait([self.job], timeout=self.poll_s)
            press: PersonPress | None = self.press
            # A window of the site holds the answer to the click that has opened it.
            if self.dialog or (press and not press.is_over):
                deadline = monotonic() + self._determine_limit(self.job_step)
            if monotonic() > deadline:
                self.is_silent = True
                self.job.cancel()
                await asyncio.wait([self.job], timeout=self.leave_timeout_s)
                return False

        return True

    async def _work_worker(self):
        """
        Do the steps of the person one after another.
        """
        while True:
            if not self.steps:
                self.has_steps.clear()
                await self.has_steps.wait()
            step: HandStep | PersonPress = self.steps.popleft()
            self.job_step = step.step if isinstance(step, PersonPress) else step
            self.job = asyncio.create_task(self._do(step))
            is_taken: bool = await self._wait_job()
            # Trap: without a lost 'Tab' the password goes into the field before it.
            if self.is_ending and not is_taken:
                self.steps.clear()
                self.has_lost = True
            self.job_step = None
            if not self.job.done() or self.job.cancelled():
                continue

            error: BaseException | None = self.job.exception()
            self.is_silent = False
            if error:
                # Its text can have a letter of a password.
                logger.debug('Step of the person not done', error=type(error).__name__)

    async def _watch_worker(self):
        """
        Let the button go when the window of the person is silent.
        """
        while True:
            await asyncio.sleep(1.0)
            press: PersonPress | None = self.press
            is_held: bool = press is not None and not press.is_over
            if is_held and monotonic() - self.heard_at > self.hold_limit_s:
                press.is_over = True
                press.has_news.set()

    async def choose_line(self, index: int | None):
        """
        Choose a line of the shown list, None leaves it as it is.
        """
        element: ElementHandle | None = self.list_element
        self.list_element = None
        self.lines = []
        self.used_at = monotonic()
        if element and index is not None:
            with contextlib.suppress(PlaywrightError):
                await element.select_option(
                    index=index,
                    timeout=self.load_timeout_ms,
                )

    async def answer_dialog(self, is_yes: bool, text: str = ''):
        """
        Answer a window of the site.
        """
        dialog: Dialog | None = self.reader.dialog
        self.reader.dialog = None
        self.used_at = monotonic()
        if not dialog:
            return

        with contextlib.suppress(PlaywrightError):
            if not is_yes:
                await dialog.dismiss()
            elif dialog.type == 'prompt':
                await dialog.accept(text)
            else:
                await dialog.accept()

    async def give_files(self, paths: list[Path]):
        """
        Give a site the files that it asks for, none leaves its question without an answer.
        """
        chooser: FileChooser | None = self.reader.chooser
        self.reader.chooser = None
        self.used_at = monotonic()
        if chooser and paths:
            with contextlib.suppress(PlaywrightError):
                await chooser.set_files(paths)

    async def open_address(self, address: str):
        """
        Open an address in the tab.
        """
        self.used_at = monotonic()
        page: Page = await self.reader.get_page()
        # A site that does not answer shows the error page of Chrome.
        with contextlib.suppress(PlaywrightError):
            await page.goto(
                address,
                wait_until='commit',
                timeout=self.load_timeout_ms,
            )

    async def go_back(self):
        """
        Go to the page before.
        """
        self.used_at = monotonic()
        page: Page = await self.reader.get_page()
        with contextlib.suppress(PlaywrightError):
            await page.go_back(wait_until='commit', timeout=self.load_timeout_ms)

    async def go_forward(self):
        """
        Go to the page after this one.
        """
        self.used_at = monotonic()
        page: Page = await self.reader.get_page()
        with contextlib.suppress(PlaywrightError):
            await page.go_forward(wait_until='commit', timeout=self.load_timeout_ms)

    async def reload(self):
        """
        Load the page again.
        """
        self.used_at = monotonic()
        page: Page = await self.reader.get_page()
        with contextlib.suppress(PlaywrightError):
            await page.reload(wait_until='commit', timeout=self.load_timeout_ms)

    async def show_tab(self, page: Page):
        """
        Go on in another tab of the browser without a window.
        """
        self.used_at = monotonic()
        self.reader.take(page)
        with contextlib.suppress(PlaywrightError):
            await page.bring_to_front()

    async def add_tab(self):
        """
        Open an empty tab in the browser without a window.
        """
        with contextlib.suppress(PlaywrightError):
            await self.show_tab(await self.reader.context.new_page())

    async def close_tab(self, page: Page):
        """
        Close a tab, the last one stays: Chrome would end with it.
        """
        self.used_at = monotonic()
        others: list[Page] = [
            other
            for other in self.reader.list_pages()
            if other is not page
        ]
        if not others:
            return

        with contextlib.suppress(PlaywrightError):
            await page.close()
        if self.reader.page is page:
            await self.show_tab(others[-1])

    def start(self):
        """
        Begin to do the steps of the person.
        """
        self.reader.catch_choosers()
        self.started_at = self.heard_at = self.used_at = monotonic()
        self.worker = asyncio.create_task(self._work_worker())
        self.watcher = asyncio.create_task(self._watch_worker())

    def close(self):
        """
        Take nothing new from the person, a button that they still hold goes up.
        """
        if self.is_ending:
            return

        self.is_ending = True
        self.had_typing = self.is_typing
        self.steps = deque(
            step
            for step in self.steps
            if isinstance(step, PersonPress)
            or step.kind is not HandStepKind.REST
        )
        if self.job_step and self.job_step.kind is HandStepKind.REST:
            self.job.cancel()
        if self.press:
            self.press.is_over = True
            self.press.has_news.set()

    def drop(self):
        """
        Leave out the steps that are not done yet, the page goes at once.
        """
        self.close()
        self.is_cut = True
        self.steps.clear()

    async def finish(self, limit_s: float) -> bool:
        """
        Do what the person has begun, return if the page has taken all of it.
        """
        self.close()
        deadline: float = monotonic() + limit_s
        while self.is_working:
            if self.is_cut or monotonic() > deadline:
                return False

            # Trap: the 'Enter' that has opened an alert() ends only with its answer.
            if self.dialog:
                return not self.steps

            await asyncio.sleep(self.poll_s)

        return not (self.is_cut or self.has_lost)

    async def stop(self):
        """
        Let the page go, no key and no button stays pressed.
        """
        workers: list[asyncio.Task[None]] = list(
            filter(None, (self.worker, self.watcher)),
        )
        for worker in workers:
            worker.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
        if self.press:
            self.press.is_over = True
        if self.job and not self.job.done():
            self.job.cancel()
            # Chrome does not answer for a page with a script that runs in a circle.
            await asyncio.wait([self.job], timeout=self.leave_timeout_s)
        for text in self.secret_by_field.values():
            self.reader.book.keep_secret(name='typed by the person', text=text)
        self.reader.release_choosers()
