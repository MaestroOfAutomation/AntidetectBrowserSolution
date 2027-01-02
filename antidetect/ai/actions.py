import asyncio
import random
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from decimal import Decimal
from functools import partial
from pathlib import Path
from time import monotonic
from urllib.parse import urljoin, urlsplit

from patchright.async_api import (
    Dialog,
    Error as PlaywrightError,
    FloatRect,
    Locator,
    Page,
    TimeoutError as PlaywrightTimeoutError,
)

from antidetect.ai.constants import (
    ADDRESS_ANSWERS,
    ASK_ADDRESS_TEXT,
    ASK_FILE_TEXT,
    ASK_FOCUS_TEXT,
    ASK_FRAME_FILE_TEXT,
    ASK_FRAME_SECRET_TEXT,
    ASK_SECRET_TEXT,
    ASK_SITE_SECRET_TEXT,
    ASK_WINDOW_SECRET_TEXT,
    CLICK_POINT_JS,
    DRAWN_ROLES,
    ERROR_PAGE_URL,
    FIELD_ROLES,
    FIELD_STATE_JS,
    FIELD_TRAITS_JS,
    FILE_ANSWERS,
    FORM_BY_PICKER,
    KEY_BY_WORD,
    LINE_ROLES,
    NEXT_CELLS,
    OUTER_LINES_JS,
    PICTURE_SIDE,
    POPUP_ROLES,
    ROW_CODE_JS,
    SCROLL_STATE_JS,
    SECRET_ANSWERS,
    SLIDER_STEP_JS,
    TEXT_LENGTH,
    VALUE_LENGTH,
    WHEEL_PLACE_JS,
    WORDS_BY_BROWSER_ERROR,
)
from antidetect.ai.five_sim import FiveSimError
from antidetect.ai.made_up import MadeUpBook
from antidetect.ai.origin_check import OriginCheck
from antidetect.ai.page_reader import PageReader
from antidetect.ai.phone_line import PhoneLine, PhoneLineError
from antidetect.ai.picture import PagePicture
from antidetect.ai.press_book import Press, PressBook, PressKey
from antidetect.ai.secret_guard import SecretGuard
from antidetect.ai.structures import (
    ActionKind,
    AgentAction,
    Box,
    ClickPoint,
    FieldState,
    FieldTraits,
    PageElement,
    PageView,
    WheelPlace,
)
from antidetect.ai.two_factor_values import TwoFactorValues
from antidetect.ai.typing_check import TypingCheck
from antidetect.ai.value_book import ValueBook
from antidetect.constants import (
    DIALOG_ANSWER_MAX_S,
    DIALOG_ANSWER_MIN_S,
    FIELD_ORIGIN_JS,
)
from antidetect.network import NetworkCatalog
from antidetect.typing_guard import (
    FocusTakenError,
    TypingGuard,
    TypingStoppedError,
)


class ActionError(RuntimeError):
    """
    An action did not work, the text goes to the model.
    """


ACTION_ERRORS: tuple[type[Exception], ...] = (
    ActionError,
    FiveSimError,
    PhoneLineError,
    PlaywrightError,
)


def describe_error(error: Exception) -> str:
    """
    Return why something did not work, 'net::ERR_CONNECTION_REFUSED at …' in plain words.
    """
    text: str = str(error).splitlines()[0]
    if not isinstance(error, PlaywrightError):
        return text

    code: str = PageReader.describe_failure(text)
    if code:
        return code

    for pattern, words in WORDS_BY_BROWSER_ERROR.items():
        if re.search(pattern, text):
            return words

    return text


class PageTakenError(ActionError):
    """
    Step of a run that a person has stopped by taking its page.
    """


class ActionRunner:
    """
    Hands of a task: runs the actions of a model with the mouse and the keys of humanize.
    """

    def __init__(
        self,
        task_text: str,
        reader: PageReader,
        guard: SecretGuard,
        phone: PhoneLine | None,
        ask_person: Callable[..., Awaitable[str]],
        find_given_text: Callable[[], str],
        two_factor: TwoFactorValues | None = None,
    ):
        self.task_text: str = task_text
        self.is_allowed_by_place: dict[str, bool] = {}
        self.focus_loss_count: int = 0
        self.reader: PageReader = reader
        self.book: ValueBook = reader.book
        self.guard: SecretGuard = guard
        self.phone: PhoneLine | None = phone
        self.two_factor: TwoFactorValues | None = two_factor
        self.ask_person: Callable[..., Awaitable[str]] = ask_person
        self.presses: PressBook = PressBook(reader)
        self.origin: OriginCheck = OriginCheck(
            book=reader.book,
            find_given_text=find_given_text,
        )
        self.made_up: MadeUpBook = MadeUpBook(self.origin)
        self.stalled: asyncio.Task[str] | None = None
        self.is_page_idle: bool = False
        self.is_page_taken: bool = False
        self.used_secrets: set[str] = set()
        self.doubted_texts: set[tuple[str, str]] = set()
        self.doubted_presses: set[PressKey] = set()
        self.scroll_count: int = 0
        self.rolled_at: float = 0.0
        self.wheel_rest_s: float = 0.55
        self.typed_refs: set[str] = set()
        self.row_view: PageView | None = None
        self.row_refs: set[str] = set()
        self.action_timeout_ms: float = 10000.0
        self.reach_timeout_ms: float = 2500.0
        self.min_target_px: float = 8.0
        self.read_timeout_ms: float = 1000.0
        self.load_timeout_ms: float = 45000.0
        self.max_wait_s: float = 30.0
        self.max_find_s: float = 25.0
        self.found_line_count: int = 4
        self.line_interval_s: float = 0.25
        self.line_polls: int = 8
        self.chooser_polls: int = 20
        self.dialog_poll_s: float = 0.1
        self.action_limit_s: float = 180.0

    @staticmethod
    def _get_element(action: AgentAction, view: PageView) -> PageElement:
        """
        Return the element that an action names by its number.
        """
        element: PageElement | None = view.element_by_number.get(action.on)
        if not element:
            raise ActionError(f'the page has no [{action.on}]')

        return element

    def _is_tiny(self, element: PageElement) -> bool:
        """
        Check if the mouse of humanize misses an element: '<input>' of 2 pixels in a drawn list.
        """
        return min(element.box[2:]) < self.min_target_px

    @staticmethod
    def _is_same(element: PageElement, other: PageElement) -> bool:
        """
        Check if an element is another one drawn again.
        """
        return (element.role, element.name, element.nearby) == (
            other.role,
            other.name,
            other.nearby,
        )

    @staticmethod
    def describe(action: AgentAction, view: PageView) -> str:
        """
        Return an action in words: 'click button "Add to cart" near: Lamp, $9.99'.
        """
        target: str = ''
        if action.do is ActionKind.TAB:
            target = str(action.on)
        elif action.on is not None:
            element: PageElement | None = view.element_by_number.get(action.on)
            target = f'[{action.on}]'
            if element:
                target = element.title[:TEXT_LENGTH]
            if element and element.nearby:
                target += f' near: {element.nearby}'
        elif action.x is not None:
            target = f'the point {action.x:g}, {action.y or 0:g}'
        if action.do is ActionKind.LOOK:
            wish: str = f' for {action.text}' if action.text else ''
            return f'look closer at {target}{wish}'

        parts: list[str] = [action.do.value.replace('_', ' ')]
        if action.text:
            parts.append(action.text)
        if target:
            parts.append(f'in {target}' if action.text else target)

        return ' '.join(parts)

    @staticmethod
    def _is_site(url: str) -> bool:
        """
        Check if an address leads to a site and not to a file or to a page of Chrome.
        """
        try:
            return urlsplit(url).scheme in ('http', 'https')

        except ValueError:
            # 'https://[shop].example/' of a model: only an IPv6 address has brackets.
            return False

    def is_open_address(self, url: str) -> bool:
        """
        Check if a task may work at an address, on this computer and its network only a named one.
        """
        if not self._is_site(url):
            return url in ('about:blank', ERROR_PAGE_URL)

        parts = urlsplit(url)
        # Chrome reads '\' as '/': 'http://127.0.0.1\@shop.example/' opens this computer.
        is_local: bool = (
            NetworkCatalog.is_local_host(parts.hostname or '')
            or '\\' in parts.netloc
        )
        # '127.0.0.1:81' is not named by 'http://127.0.0.1:8188/'.
        name_pattern: str = rf'(?<![\w.-]){re.escape(parts.netloc)}(?![\w:-]|\.\w)'

        return (
            not is_local
            or bool(re.search(name_pattern, self.book.fill(self.task_text)))
            or self.is_allowed_by_place.get(parts.netloc, False)
        )

    @contextmanager
    def _leave_page(self) -> Iterator[None]:
        """
        Mark that an action waits for the person or for a message and not for the page.
        """
        self.is_page_idle = True
        try:
            yield

        finally:
            self.is_page_idle = False
        # Trap: a password typed now would go where the person has clicked meanwhile.
        if self.is_page_taken:
            raise PageTakenError('the person has taken the page')

    @staticmethod
    def _list_shown(names: list[str]) -> str:
        """
        Return names of values as a prompt has them: '{login}, {password}'.
        """
        return ', '.join(f'{{{name}}}' for name in names)

    async def _ask_leave(self, place: str, question: str, answers: tuple[str, ...], refusal: str):
        """
        Ask the person about a step that the task does not name, a no holds to the end of the run.
        """
        if place not in self.is_allowed_by_place:
            with self._leave_page():
                answer: str = await self.ask_person(question, answers)
            self.is_allowed_by_place[place] = self.guard.is_yes(answer)
        if not self.is_allowed_by_place[place]:
            raise ActionError(refusal)

    async def _find_same(self, element: PageElement) -> PageElement:
        """
        Return an element of the page as it is now, a site can have drawn it again.
        """
        matches: list[PageElement] = [
            other
            for other in await self.reader.read_elements()
            if other.number is not None
            and self._is_same(element=element, other=other)
        ]
        if len(matches) != 1:
            raise ActionError(f'{element.role} "{element.name}" is gone from the page')

        return matches[0]

    async def _locate(self, page: Page, action: AgentAction, view: PageView) -> Locator:
        """
        Return the element of an action, also after the page has drawn it again.
        """
        element: PageElement = self._get_element(action=action, view=view)
        locator: Locator = page.locator(element.selector)
        try:
            is_there: bool = bool(await locator.count())

        except PlaywrightError:
            # 'Invalid frame in aria-ref selector': the page has loaded once more by itself.
            is_there = False

        if is_there:
            return locator

        if page.url != view.url:
            raise ActionError('the page has changed')

        same: PageElement = await self._find_same(element)

        return page.locator(same.selector)

    @staticmethod
    def _name_page(page: Page) -> str:
        """
        Return the site of a tab for the person, 'about:blank' without one.
        """
        return urlsplit(page.url).hostname or page.url[:TEXT_LENGTH]

    async def _read_origin(self, target: Locator) -> str:
        """
        Return the origin of an element, a frame with a payment or an ad has its own.
        """
        return await target.evaluate(
            FIELD_ORIGIN_JS,
            timeout=self.action_timeout_ms,
        )

    @staticmethod
    def _determine_host(origin: str) -> str:
        """
        Return the site of an origin, nothing for 'null 1798516824698.7' of a sandbox.
        """
        return urlsplit(origin).hostname or ''

    @asynccontextmanager
    async def _follow_press(
        self,
        action: AgentAction,
        view: PageView,
        host: str,
    ) -> AsyncIterator[None]:
        """
        Stop a press that would send the same order twice, remember one that has worked.
        """
        press: Press = self.presses.generate_press(
            step=self.describe(action=action, view=view),
            element=view.element_by_number.get(action.on),
            view=view,
        )
        if self.presses.is_unanswered(press):
            raise ActionError(
                'nothing is pressed: the site has not answered to the last press yet, a second one '
                'could send it twice. Wait',
            )

        is_doubted: bool = press.key in self.doubted_presses
        if self.presses.is_repeated(press) and not is_doubted:
            self.doubted_presses.add(press.key)
            raise ActionError(
                'nothing is pressed: the same press with the same fields was done before and the '
                'site went on after it, so an order or a form would be sent twice. When the task '
                'asks for a second one, press it once more',
            )

        self.reader.watch.start_press(host)
        try:
            yield

        except asyncio.CancelledError:
            # Chrome has given the click to a page that hangs: its form goes out later.
            self.presses.add(press)
            raise

        self.presses.add(press)

    @staticmethod
    async def _roll_to_middle(page: Page, y: float) -> bool:
        """
        Turn the wheel until a place is near the middle of the window, return if the page moves.
        """
        height: float = await page.evaluate('window.innerHeight')
        distance: float = y - height * 0.4
        if abs(distance) < 60.0:
            return False

        await page.mouse.wheel(0, distance)
        await asyncio.sleep(0.4)

        return True

    async def _move_to_middle(self, page: Page, target: Locator) -> bool:
        """
        Scroll an element away from a banner at an edge of the window, return if it has moved.
        """
        box: FloatRect | None = await target.bounding_box(
            timeout=self.read_timeout_ms,
        )
        if not box:
            return False

        return await self._roll_to_middle(page=page, y=box['y'] + box['height'] / 2)

    async def _reach(
        self,
        page: Page,
        target: Locator,
        act: Callable[[], Awaitable[None]],
    ):
        """
        Click or fill an element, once more from the middle of the window when something covers it.
        """
        try:
            await act()

        except PlaywrightTimeoutError:
            if not await self._move_to_middle(page=page, target=target):
                raise

            await act()

    async def _find_point(
        self,
        page: Page,
        target: Locator,
    ) -> ClickPoint | None:
        """
        Find where a click reaches a control that a page draws itself.
        """
        await target.scroll_into_view_if_needed(timeout=self.reach_timeout_ms)
        point: list | None = await target.evaluate(
            CLICK_POINT_JS,
            timeout=self.read_timeout_ms,
        )
        if not point and await self._move_to_middle(page=page, target=target):
            point = await target.evaluate(
                CLICK_POINT_JS,
                timeout=self.read_timeout_ms,
            )

        return ClickPoint(*point) if point else None

    async def _click_in_place(self, page: Page, element: PageElement):
        """
        Click where an element is, a page with live prices draws it again before the mouse comes.
        """
        _, y, _, height = (await self._find_same(element)).box
        await self._roll_to_middle(page=page, y=y + height / 2)
        x, y, width, height = (await self._find_same(element)).box
        point: tuple[float, float] = (x + width / 2, y + height / 2)
        window_height: float = await page.evaluate('window.innerHeight')
        # Trap: Chrome takes a click below its window without an error, and nothing is pressed.
        if not 0.0 < point[1] < window_height:
            raise ActionError(f'{element.role} "{element.name}" is outside of the window')

        await page.mouse.move(*point)
        same: PageElement = await self._find_same(element)
        if not same._replace(box=(*point, 0.0, 0.0)).is_inside(same.box):
            raise ActionError(f'the page moves {element.role} "{element.name}" all the time')

        await page.mouse.click(*point)

    async def _click_element(
        self,
        page: Page,
        target: Locator,
        element: PageElement,
    ):
        """
        Click an element, one that is tiny or drawn by the page through its own layer or its label.
        """
        if self._is_tiny(element) or element.role in DRAWN_ROLES:
            point: ClickPoint | None = await self._find_point(
                page=page,
                target=target,
            )
            if point and (self._is_tiny(element) or not point.is_direct):
                await page.mouse.click(point.x, point.y)
                return

        click: Callable[[], Awaitable[None]] = partial(
            target.click,
            timeout=self.reach_timeout_ms,
        )
        try:
            await self._reach(page=page, target=target, act=click)

        except PlaywrightTimeoutError:
            if await target.count():
                raise

            await self._click_in_place(page=page, element=element)

    async def _click_number(
        self,
        page: Page,
        action: AgentAction,
        view: PageView,
    ):
        """
        Click the element that an action names by its number.
        """
        target: Locator = await self._locate(
            page=page,
            action=action,
            view=view,
        )
        origin: str = await self._read_origin(target)
        # The requests of a sandbox go to the site around it.
        press_url: str = origin if self._determine_host(origin) else page.url
        host: str = self._determine_host(press_url)
        element: PageElement = self._get_element(action=action, view=view)
        async with self._follow_press(action=action, view=view, host=host):
            await self._click_element(page=page, target=target, element=element)

    async def _click_place(
        self,
        page: Page,
        action: AgentAction,
        view: PageView,
    ):
        """
        Click a place of the screenshot.
        """
        if action.x is None or action.y is None:
            raise ActionError('click needs "on" or "x" and "y"')

        size: dict[str, int] = await page.evaluate(
            '({width: window.innerWidth, height: window.innerHeight})',
        )
        scale: float = max(size['width'], size['height']) / PICTURE_SIDE
        host: str = self._determine_host(page.url)
        async with self._follow_press(action=action, view=view, host=host):
            await page.mouse.click(action.x * scale, action.y * scale)

    async def _click(
        self,
        page: Page,
        action: AgentAction,
        view: PageView,
    ) -> str:
        """
        Click an element or a place, return if the site asks for a file after it.
        """
        if action.on is None:
            await self._click_place(page=page, action=action, view=view)
        else:
            await self._click_number(page=page, action=action, view=view)
            self.made_up.pick(
                element=self._get_element(action=action, view=view),
                view=view,
            )
        # Chrome tells that a site asks for a file 1-2 ms after the click.
        await asyncio.sleep(0.05)
        if self.reader.chooser:
            return 'ok, the site asks for a file here: give it with upload on the same thing'

        return 'ok'

    @staticmethod
    def _name_place(origin: str) -> str:
        """
        Name what a yes for secret values holds for: a site, or one document without a site.
        """
        return f'secrets of {urlsplit(origin).hostname or origin}'

    async def _ask_focus(self, page: Page, text: str):
        """
        Ask the person before a text goes on in a page that has taken its focus away.
        """
        if not self.focus_loss_count:
            return

        host: str = self._name_page(page)
        names: str = self._list_shown(self.guard.list_secrets(text))
        await self._ask_leave(
            place=f'focus {self.focus_loss_count} at {host}',
            question=ASK_FOCUS_TEXT.format(host=host, names=names),
            answers=SECRET_ANSWERS,
            refusal=f'the person does not type {names} at {host} again',
        )

    async def _ask_secret(self, page: Page, text: str, origin: str):
        """
        Ask the person before a site that the task does not name gets a secret value.
        """
        host: str = self._determine_host(origin)
        foreign: list[str] = self.guard.list_foreign(
            text=text,
            host=host,
            task_text=self.task_text,
        )
        if not foreign:
            return

        names: str = self._list_shown(foreign)
        site: str | None = self.guard.site_by_name.get(foreign[0])
        question: str = ASK_SECRET_TEXT.format(host=host, names=names)
        if not host:
            question = ASK_FRAME_SECRET_TEXT.format(
                host=self._name_page(page),
                names=names,
            )
        elif site:
            question = ASK_SITE_SECRET_TEXT.format(
                host=host,
                names=names,
                site=site,
            )
        await self._ask_leave(
            place=self._name_place(origin),
            question=question,
            answers=SECRET_ANSWERS,
            refusal=f'the person does not give {names} to {host or "this frame"}',
        )
        if host:
            self.guard.on_trust(host, question)

    async def _prepare_secrets(self, page: Page, text: str, origin: str):
        """
        Make the 2FA codes of a text once its site may have them.
        """
        await self._ask_secret(page=page, text=text, origin=origin)
        if not self.two_factor:
            return

        with self._leave_page():
            await self.two_factor.prepare(text)

    def _doubt(self, action: AgentAction, view: PageView, question: str):
        """
        Stop an action that looks wrong, the same one goes through when the model repeats it.
        """
        # The next code of a site is another text with the same name.
        text: str = self.book.fill(action.text)
        doubt: tuple[str, str] = (self._get_element(action=action, view=view).name, text)
        if doubt not in self.doubted_texts:
            self.doubted_texts.add(doubt)
            raise ActionError(question)

    def _check_names(self, action: AgentAction, view: PageView):
        """
        Stop a name in braces that the task does not have: '+49{mobile}' would go to the site.
        """
        names: set[str] = {
            *self.book.text_by_name,
            *(self.phone.names if self.phone else ()),
        }
        shown: str = ', '.join(f'{{{name}}}' for name in sorted(names)) or 'no names in braces'
        for name in self.book.list_names(action.text):
            if name in names:
                continue

            self._doubt(
                action=action,
                view=view,
                question=(
                    f'nothing is typed: the task has {shown}, not {{{name}}}. Type plain words. '
                    'Are the braces a part of the text, give it once more'
                ),
            )

    def _check_copy(self, action: AgentAction, view: PageView):
        """
        Stop a value that the model has copied by hand with a slip: '770900123' of '7700900123'.
        """
        open_texts: dict[str, str] = {
            name: text
            for name, text in self.book.text_by_name.items()
            if not self.book.is_secret(name)
        }
        name: str | None = TypingCheck.find_slip(text=action.text, text_by_name=open_texts)
        if name:
            self._doubt(
                action=action,
                view=view,
                question=(
                    f'this is {{{name}}} with a slip, nothing is typed: write its name, '
                    f'{{{name}}}, and the browser types the value. Is it another text, give it '
                    'once more'
                ),
            )

    def _list_awaited_codes(self) -> list[str]:
        """
        Return the codes of the rented number that have not come yet.
        """
        if not self.phone:
            return []

        return [
            name
            for name in self.phone.code_names
            if name not in self.book.text_by_name
        ]

    async def _check_code(
        self,
        target: Locator,
        action: AgentAction,
        view: PageView,
        traits: FieldTraits,
    ):
        """
        Stop a code that the model makes up before the message with the right one has come.
        """
        codes: list[str] = self._list_awaited_codes()
        is_code_field: bool = self.origin.is_code_field(
            element=self._get_element(action=action, view=view),
            traits=traits,
        )
        if not codes or not is_code_field:
            return

        text: str = self.book.fill(action.text)
        if traits.max_length == 1 and len(text) == 1:
            text = await target.evaluate(
                ROW_CODE_JS,
                text,
                timeout=self.action_timeout_ms,
            )
        if not re.fullmatch(r'\w{4,8}', text) or self.origin.is_known_code(text):
            return

        self._doubt(
            action=action,
            view=view,
            question=(
                'nothing is typed: the message has not come yet, this code is made up. Type '
                f'{{{codes[0]}}} into its field, the first one of several, and the browser waits '
                'for the message. Is it another text, give it once more'
            ),
        )

    async def _read_traits(self, target: Locator) -> FieldTraits:
        """
        Return what a field says about the text that it takes.
        """
        traits: list = await target.evaluate(
            FIELD_TRAITS_JS,
            timeout=self.action_timeout_ms,
        )

        return FieldTraits(*traits)

    @staticmethod
    def _fit(text: str, traits: FieldTraits, is_secret: bool) -> str:
        """
        Return a text as its field takes it, a phone without signs where they have no place.
        """
        form: str | None = FORM_BY_PICKER.get(traits.kind)
        if form:
            text = text.strip()
            if traits.kind == 'datetime-local':
                text = text.replace(' ', 'T', 1)
            pattern: str = re.sub(r'\d', r'\\d', form)
            if not re.fullmatch(rf'{pattern}(:\d\d)?', text):
                raise ActionError(f'nothing is typed: this field takes it as {form} only')

            return text

        has_room: bool = traits.max_length < 0 or len(text) <= traits.max_length
        if TypingCheck.is_phone(text) and (traits.kind == 'number' or not has_room):
            text = re.sub(r'\D', '', text)
        if 0 <= traits.max_length < len(text):
            part: str = '' if is_secret else f', this one "{text[:traits.max_length]}"'
            raise ActionError(
                f'nothing is typed: the field takes {traits.max_length} characters, the text has '
                f'{len(text)}. When several fields in a row are for this text, type its part into '
                f'each{part}. Else type a shorter form, such as a phone number without the code '
                'of its country',
            )

        return text

    async def _find_loss(self, field: Locator, text: str) -> FieldState | None:
        """
        Return what a field holds when that is not the text typed into it.
        """
        try:
            values: list | None = await field.evaluate(
                FIELD_STATE_JS,
                timeout=self.read_timeout_ms,
            )

        except PlaywrightError:
            # The page has drawn the field again or has gone on to the next one.
            return None

        if not values:
            return None

        state: FieldState = FieldState(*values)
        is_kept: bool = TypingCheck.is_kept(text=text, kept=state.text)

        return None if is_kept or TypingCheck.is_in_row(text=text, state=state) else state

    async def _fill(self, page: Page, field: Locator, text: str) -> FieldState | None:
        """
        Type a text in place of what a field holds, return what it holds instead.
        """
        fill: Callable[[], Awaitable[None]] = partial(
            field.fill,
            text,
            timeout=self.reach_timeout_ms,
        )
        try:
            await self._reach(page=page, target=field, act=fill)

        except PlaywrightError as error:
            # An editor that a page draws by itself is no field for Playwright.
            if 'Element is not an' not in str(error):
                raise

            await field.click(timeout=self.reach_timeout_ms)
            await page.keyboard.type(text)
            return None

        return await self._find_loss(field=field, text=text)

    async def _fill_surely(self, page: Page, field: Locator, text: str) -> FieldState | None:
        """
        Type a text, once more when a page that still loads has lost letters of it.
        """
        state: FieldState | None = await self._fill(page=page, field=field, text=text)
        if not state or not TypingCheck.is_safe_to_repeat(text=text, state=state):
            return state

        return await self._fill(page=page, field=field, text=text)

    async def _type_digits(self, page: Page, field: Locator, text: str) -> FieldState | None:
        """
        Type a code that has a field for each digit: the page moves the focus by itself.
        """
        click: Callable[[], Awaitable[None]] = partial(
            field.click,
            timeout=self.reach_timeout_ms,
        )
        await self._reach(page=page, target=field, act=click)
        await page.keyboard.type(text)
        state: FieldState | None = await self._find_loss(field=field, text=text)
        if not state or not state.text or state.row_text.startswith(text):
            return state

        next_cells: list[Locator] = await field.locator(NEXT_CELLS).all()
        cells: list[Locator] = [field, *next_cells][:len(text)]
        if len(cells) < len(text):
            return state

        # Trap: a full '<input maxlength="1">' takes no digit, and some sites send each full row.
        for cell in reversed(cells):
            await self._fill(page=page, field=cell, text='')
        for cell, letter in zip(cells, text, strict=True):
            await self._fill(page=page, field=cell, text=letter)

        return await self._find_loss(field=field, text=text)

    @staticmethod
    def _list_row_refs(
        element: PageElement,
        view: PageView,
        length: int,
    ) -> set[str]:
        """
        Return the fields after the first one of a code that has a field for each digit.
        """
        next_index: int = view.elements.index(element) + 1
        next_refs: list[str] = [
            field.ref
            for field in view.elements[next_index:]
            if field.role in FIELD_ROLES
        ]

        return set(next_refs[:length - 1])

    def _generate_loss(self, action: AgentAction, text: str, state: FieldState) -> str:
        """
        Generate what a model has to know about a field that holds another text.
        """
        if not state.text:
            return (
                'the field is empty after it. Go on if the page has taken the text, else type it '
                'again'
            )

        # '482193' leaves '4' in the first field of a code, '3 pcs' leaves '3' in a number.
        is_cut: bool = len(state.text) == 1 and ' ' not in text.strip()
        if is_cut:
            return (
                'the fields after it do not hold the whole text. Look at them and type what is '
                'missing, one character a field'
            )

        is_secret: bool = bool(self.guard.list_secrets(action.text))
        shown: str = f'"{state.text[:80]}"'
        if is_secret:
            shown = f'{len(state.text)} characters of {len(text)}'

        return (
            f'the field holds {shown} after it. Go on if that is right, else type it in another '
            'form'
        )

    def _is_secret_place(self, text: str, origin: str) -> bool:
        """
        Check that a document may get the secret values of a text without a question.
        """
        foreign: list[str] = self.guard.list_foreign(
            text=text,
            host=self._determine_host(origin),
            task_text=self.task_text,
        )

        return not foreign or self.is_allowed_by_place.get(
            self._name_place(origin),
            False,
        )

    @asynccontextmanager
    async def _keep_secret(
        self,
        text_field: Locator,
        action: AgentAction,
        is_row: bool,
    ) -> AsyncIterator[None]:
        """
        Let the keys of a secret value go only into the field and the site that were checked.
        """
        if not self.guard.list_secrets(action.text):
            yield
            return

        try:
            guard: TypingGuard = TypingGuard(
                text_field=await text_field.element_handle(
                    timeout=self.action_timeout_ms,
                ),
                is_allowed=partial(self._is_secret_place, action.text),
                is_row=is_row,
            )
            async with guard.watch():
                yield

        except FocusTakenError:
            self.focus_loss_count += 1
            raise ActionError(
                'another frame of the page has taken the focus, nothing else is typed. The person '
                'decides when you type it once more',
            ) from None

        except TypingStoppedError:
            raise ActionError(
                'the page has changed under the hand, nothing else is typed. Look at it again',
            ) from None

        except PlaywrightError as error:
            # Trap: Playwright writes the typed text into its error, 'fill("Kq7-violet")'.
            raise ActionError(self.book.hide(describe_error(error))) from None

    async def _type_text(
        self,
        page: Page,
        action: AgentAction,
        view: PageView,
        traits: FieldTraits,
    ):
        """
        Type the text of an action into its field and look what the field holds after it.
        """
        # A site can draw its form again in the minutes until a message or an answer comes.
        field: Locator = await self._locate(page=page, action=action, view=view)
        element: PageElement = self._get_element(action=action, view=view)
        text: str = self.book.fill(action.text)
        refusal: str | None = self.origin.find_refusal(
            text=text,
            element=element,
            traits=traits,
        )
        if refusal:
            raise ActionError(refusal)

        if self._is_tiny(element):
            await self._click_element(page=page, target=field, element=element)
        state: FieldState | None
        is_row: bool = traits.max_length == 1 and len(text) > 1
        async with self._keep_secret(
            text_field=field,
            action=action,
            is_row=is_row,
        ):
            if is_row:
                row_refs: set[str] = self._list_row_refs(
                    element=element,
                    view=view,
                    length=len(text),
                )
                if self.guard.list_secrets(action.text):
                    self.reader.password_refs |= {element.ref, *row_refs}
                state = await self._type_digits(
                    page=page,
                    field=field,
                    text=text,
                )
                if not state:
                    self.row_view = view
                    self.row_refs = row_refs
            else:
                fitted_text: str = self._fit(
                    text=text,
                    traits=traits,
                    is_secret=bool(self.guard.list_secrets(action.text)),
                )
                state = await self._fill_surely(
                    page=page,
                    field=field,
                    text=fitted_text,
                )
        self.origin.keep(text)
        # With 'select' a field gets the words of a line that the site has in its list.
        if action.do is ActionKind.TYPE:
            self.made_up.keep(
                text=text,
                element=element,
                traits=traits,
                view=view,
            )
        if self.phone:
            self.phone.mark_number(text)
        await self.reader.wait_suggestions()
        if state:
            self._doubt(
                action=action,
                view=view,
                question=self._generate_loss(
                    action=action,
                    text=text,
                    state=state,
                ),
            )
        if self.phone:
            self.phone.mark_code(text)

    async def _move_slider(self, slider: Locator, text: str) -> str:
        """
        Move a slider to the step that is the nearest to a number: '8,000 miles' -> 8000.
        """
        amount: Decimal | None = TypingCheck.parse_amount(text)
        if amount is None:
            raise ActionError(f'a slider takes one number, not {text!r}')

        value: str = await slider.evaluate(
            SLIDER_STEP_JS,
            str(amount),
            timeout=self.action_timeout_ms,
        )
        await slider.fill(value, timeout=self.reach_timeout_ms)

        return f'ok, it stands at {value}'

    async def _type(self, page: Page, action: AgentAction, view: PageView) -> str:
        """
        Type a text in place of what a field holds, a number and a code come to it by themselves.
        """
        element: PageElement = self._get_element(action=action, view=view)
        if element.role in ('button', 'link'):
            raise ActionError(
                f'nothing is typed: {element.role} "{element.name}" takes no text. Click it first '
                'if it opens a field',
            )

        if view is self.row_view and element.ref in self.row_refs:
            # One answer of a model: {code} into 'Digit 1', {code} or a made-up 0 into 'Digit 2'.
            return 'ok, the text before has filled this field too'

        self._check_names(action=action, view=view)
        self._check_copy(action=action, view=view)
        field: Locator = await self._locate(page=page, action=action, view=view)
        traits: FieldTraits = await self._read_traits(field)
        if traits.is_locked:
            raise ActionError(
                'nothing is typed: this field takes no typing. Click it, a list or a calendar can '
                'open',
            )

        await self._check_code(
            target=field,
            action=action,
            view=view,
            traits=traits,
        )
        if element.role == 'slider' and traits.kind != 'range':
            raise ActionError(
                'this slider takes no typing. Click it, then press ArrowRight or ArrowLeft',
            )

        if self.guard.list_secrets(action.text):
            self.used_secrets.update(self.guard.list_secrets(action.text))
            await self._ask_focus(page=page, text=action.text)
            await self._prepare_secrets(
                page=page,
                text=action.text,
                origin=await self._read_origin(field),
            )
        if traits.kind == 'range':
            amount: str = self.book.fill(action.text)
            outcome: str = await self._move_slider(slider=field, text=amount)
            self.made_up.keep(
                text=amount,
                element=element,
                traits=traits,
                view=view,
            )

            return outcome

        news: str = ''
        if self.phone:
            with self._leave_page():
                news = await self.phone.prepare(
                    text=action.text,
                    ask_person=self.ask_person,
                )
        try:
            await self._type_text(
                page=page,
                action=action,
                view=view,
                traits=traits,
            )

        except (ActionError, PlaywrightError) as error:
            if not news:
                raise

            # Trap: a message has lines of its own, 'Your code is 528797.\nNever share it'.
            reason: str = describe_error(error)
            raise ActionError(f'{" ".join(news.split())}, but {reason}') from error

        if news:
            return f'ok, {news}'

        # Many sites check a field when the focus leaves it.
        is_corrected: bool = element.ref in self.typed_refs
        self.typed_refs.add(element.ref)
        # A list with suggestions takes 'Maths' and then 'Physics': that corrects nothing.
        if is_corrected and element.role != 'combobox':
            return (
                'ok, but an old error can stay until you leave the field: click an empty place '
                'and look again'
            )

        return 'ok'

    def _find_option(self, options: tuple[str, ...], text: str) -> int | None:
        """
        Return the option that a text means: 'India' -> 'India (+91)', not 'British Indian Ocean'.
        """
        wanted: str = re.escape(' '.join(self.book.fill(text).split()))
        for pattern in (wanted, rf'{wanted}\b.*', rf'.*\b{wanted}\b.*', rf'.*{wanted}.*'):
            indexes: list[int] = [
                index
                for index, option in enumerate(options)
                if re.fullmatch(pattern, ' '.join(option.split()), re.IGNORECASE)
            ]
            if len(indexes) == 1 or (indexes and pattern == wanted):
                return indexes[0]

            if indexes:
                shown: str = ' | '.join(options[index] for index in indexes[:12])
                raise ActionError(f'several options have {text!r}, give all words of one: {shown}')

        return None

    def _find_line(
        self,
        elements: list[PageElement],
        text: str,
    ) -> PageElement | None:
        """
        Return the line of an opened list that a text means.
        """
        lines: list[PageElement] = [
            element
            for element in elements
            if element.number is not None and element.name
        ]
        # Many sites draw a list of plain blocks without a role.
        options: list[PageElement] = [
            line
            for line in lines
            if line.role in LINE_ROLES
        ] or lines
        index: int | None = self._find_option(
            options=tuple(option.name for option in options),
            text=text,
        )

        return None if index is None else options[index]

    async def _wait_line(
        self,
        known: set[tuple[str, str]],
        text: str,
    ) -> PageElement | None:
        """
        Wait until a page shows a new line that a text means.
        """
        for _ in range(self.line_polls):
            await asyncio.sleep(self.line_interval_s)
            elements: list[PageElement] = [
                element
                for element in await self.reader.read_elements()
                if (element.role, element.name) not in known
            ]
            line: PageElement | None = self._find_line(
                elements=elements,
                text=text,
            )
            if line:
                return line

        return None

    async def _select_drawn(
        self,
        page: Page,
        action: AgentAction,
        view: PageView,
    ):
        """
        Open a list that a page draws itself and click its line, a field with a list gets the words.
        """
        elements: list[PageElement] = await self.reader.read_elements()
        known: set[tuple[str, str]] = {
            (element.role, element.name)
            for element in elements
        }
        # A site closes its open list at a second click.
        line: PageElement | None = self._find_line(
            elements=[
                element
                for element in elements
                if element.role in LINE_ROLES
            ],
            text=action.text,
        )
        if not line:
            await self._click_number(page=page, action=action, view=view)
            line = await self._wait_line(known=known, text=action.text)
        if not line:
            words_field: Locator = await self._locate(
                page=page,
                action=action,
                view=view,
            )
            traits: FieldTraits = await self._read_traits(words_field)
            if traits.kind in ('text', 'search') and not traits.is_locked:
                await self._type(page=page, action=action, view=view)
                line = await self._wait_line(known=known, text=action.text)
        if not line:
            raise ActionError(f'no line of the list has {action.text!r}, look at what it shows now')

        target: Locator = page.locator(line.selector)
        await self._click_element(page=page, target=target, element=line)

    async def _select_outer(
        self,
        page: Page,
        action: AgentAction,
        view: PageView,
    ) -> bool:
        """
        Type the line of a list that Chrome draws outside of the page, return if there is one.
        """
        words_field: Locator = await self._locate(
            page=page,
            action=action,
            view=view,
        )
        lines: list[tuple[str, str]] = await words_field.evaluate(
            OUTER_LINES_JS,
            timeout=self.action_timeout_ms,
        )
        index: int | None = self._find_option(
            options=tuple(label for label, _ in lines),
            text=action.text,
        )
        if index is None:
            return False

        await self._type(
            page=page,
            action=action.model_copy(update={'text': lines[index][1]}),
            view=view,
        )

        return True

    async def _select(
        self,
        page: Page,
        action: AgentAction,
        view: PageView,
    ) -> str:
        """
        Choose a line of a list by its words, a slider gets its number.
        """
        if not action.text.strip():
            raise ActionError('select needs the words of a line in "text"')

        element: PageElement = self._get_element(action=action, view=view)
        if element.role == 'slider':
            return await self._type(page=page, action=action, view=view)

        if not element.options:
            if not await self._select_outer(
                page=page,
                action=action,
                view=view,
            ):
                await self._select_drawn(page=page, action=action, view=view)

            return 'ok'

        # A site fills the list of states for the chosen country after the model has read the page.
        shown: PageElement = next(
            (
                other
                for other in self.reader.elements
                if other.ref == element.ref
            ),
            element,
        )
        index: int | None = self._find_option(
            options=shown.options or element.options,
            text=action.text,
        )
        if index is None:
            raise ActionError(f'the list has no {action.text!r}')

        field: Locator = await self._locate(page=page, action=action, view=view)
        await field.select_option(index=index, timeout=self.action_timeout_ms)

        return 'ok'

    async def _ask_file(self, page: Page, path: Path, origin: str):
        """
        Ask the person before a site gets a file that the task does not name.
        """
        host: str = self._determine_host(origin)
        question: str = ASK_FILE_TEXT.format(host=host, path=path)
        if not host:
            question = ASK_FRAME_FILE_TEXT.format(
                host=self._name_page(page),
                path=path,
            )
        await self._ask_leave(
            place=f'{path} for {host or origin}',
            question=question,
            answers=FILE_ANSWERS,
            refusal=f'the person does not give {path}',
        )

    async def _upload(self, page: Page, action: AgentAction, view: PageView):
        """
        Give a site a file that the task names, as a value or in its words, another after a yes.
        """
        # Models write '{photo}' and '{/home/ann/photo.png}'.
        name: str = action.text.strip().strip('{}')
        path_text: str = self.book.text_by_name.get(name, name)
        try:
            path: Path = Path(path_text).expanduser()
            is_there: bool = path.is_file()

        except (OSError, RuntimeError):
            # '~nobody/photo.png', or a name of 300 letters: 'File name too long'.
            is_there = False
        if not is_there:
            raise ActionError(f'the person has given no file {action.text}')

        # A page can ask for any file of this computer.
        is_value: bool = path_text in self.book.text_by_name.values()
        if not is_value and (len(name) < 4 or name not in self.task_text):
            await self._ask_file(
                page=page,
                path=path,
                origin=await self._read_origin(
                    await self._locate(page=page, action=action, view=view),
                ),
            )
        button: Locator = await self._locate(page=page, action=action, view=view)
        element: PageElement = self._get_element(action=action, view=view)
        await self._click_element(page=page, target=button, element=element)
        for _ in range(self.chooser_polls):
            if self.reader.chooser:
                break

            await asyncio.sleep(0.1)
        else:
            raise ActionError(
                'this does not ask for a file: upload with the number of the button that does',
            )

        await self.reader.chooser.set_files(path)

    @staticmethod
    def _parse_keys(text: str) -> str:
        """
        Parse the keys that people name in their own way: 'ctrl + page down' -> 'Control+PageDown'.
        """
        if not text.strip():
            raise ActionError('press needs the name of a key in "text", such as Enter')

        return '+'.join(
            KEY_BY_WORD.get(''.join(word.split()).casefold(), word.strip())
            for word in text.split('+')
        )

    async def _find_wheel_place(
        self,
        page: Page,
        way: float,
        is_lost: bool = False,
    ) -> WheelPlace:
        """
        Find where the wheel moves lines down or up, elsewhere when the last turn has moved nothing.
        """
        x, y = self.reader.mouse.place or (None, None)
        place: list = await page.evaluate(WHEEL_PLACE_JS, [x, y, way, is_lost])

        return WheelPlace(*place)

    async def _roll_wheel(
        self,
        page: Page,
        place: WheelPlace,
        distance: float,
    ):
        """
        Turn the wheel at a place of the window.
        """
        if self.reader.mouse.place != (place.x, place.y):
            await page.mouse.move(place.x, place.y)
        # Chrome gives the wheel to the list that it began over until a rest of 500 ms, at the end
        # of the list too: the page below did not move.
        rest_s: float = self.rolled_at + self.wheel_rest_s - monotonic()
        await asyncio.sleep(rest_s)
        await page.mouse.wheel(0, distance)
        self.rolled_at = monotonic()

    def _list_indexes(
        self,
        elements: list[PageElement],
        words: str,
    ) -> list[int]:
        """
        Return the lines that have the words, else the places where a few lines share them.
        """
        lines: list[str] = [
            ' '.join(element.name.split()).casefold()
            for element in elements
        ]
        indexes: list[int] = [
            index
            for index, line in enumerate(lines)
            if words in line
        ]
        if indexes:
            return indexes

        # A post has two lines for them: 'Ann Lee 2 h ago', 'I ran my first marathon today!'.
        parts: list[str] = [word.strip('.,:;!?"\'()') for word in words.split()]
        starts: set[int] = set()
        for index in range(len(lines)):
            text: str = ' '.join(lines[index:index + self.found_line_count])
            if all(part in text for part in parts):
                starts.add(index)

        return sorted(index for index in starts if index + 1 not in starts)

    async def _scroll(
        self,
        page: Page,
        action: AgentAction,
        view: PageView,
    ) -> str:
        """
        Turn the wheel for most of the window, or until an element is on the screen.
        """
        if action.on is not None:
            target: Locator = await self._locate(page=page, action=action, view=view)
            await target.scroll_into_view_if_needed(timeout=self.action_timeout_ms)
            return 'ok'

        way: float = -1.0 if action.text == 'up' else 1.0
        place: WheelPlace = await self._find_wheel_place(page=page, way=way)
        await self._roll_wheel(
            page=page,
            place=place,
            distance=way * place.height * 0.8,
        )
        self.scroll_count += 1
        if self.scroll_count == 1:
            return 'ok'

        return 'ok, but to look for words use find: one find goes over the whole page'

    async def _show_line(self, page: Page, lines: list[PageElement]):
        """
        Bring the first line into the window, by the next ones when a text has no reference.
        """
        target: PageElement | None = next(
            (line for line in lines if line.ref),
            None,
        )
        if target:
            await page.locator(target.selector).scroll_into_view_if_needed(
                timeout=self.action_timeout_ms,
            )
            return

        way: float = 1.0 if lines[0].box[1] > 0.0 else -1.0
        place: WheelPlace = await self._find_wheel_place(page=page, way=way)
        await self._roll_wheel(
            page=page,
            place=place,
            distance=lines[0].box[1] - place.height / 2,
        )

    async def _find(self, page: Page, action: AgentAction) -> str:
        """
        Go to words anywhere on a page, one that loads more on the way is scrolled to its end.
        """
        words: str = ' '.join(self.book.fill(action.text).split()).casefold()
        if not words:
            raise ActionError('find needs the words in "text"')

        deadline: float = monotonic() + self.max_find_s
        still_count: int = 0
        last_state: float | None = None
        last_names: set[str] = set()
        elements: list[PageElement] = await self.reader.read_elements()
        while not self._list_indexes(elements=elements, words=words):
            state: float = await page.evaluate(SCROLL_STATE_JS)
            still_count = still_count + 1 if state == last_state else 0
            place: WheelPlace = await self._find_wheel_place(
                page=page,
                way=1.0,
                is_lost=still_count > 0,
            )
            if still_count > (1 if place.can_move else 0):
                raise ActionError(
                    f'the whole page has no {action.text!r}: try other or fewer words',
                )

            if monotonic() >= deadline:
                raise ActionError(
                    f'no {action.text!r} so far and the page goes on: find it once more to look '
                    'further down',
                )

            # A site can keep only the rows around the window: a big step jumps over some.
            names: set[str] = {element.name for element in elements}
            is_whole: bool = bool(last_names) and last_names <= names
            await self._roll_wheel(
                page=page,
                place=place,
                distance=place.height * (3.0 if is_whole else 0.9),
            )
            last_state, last_names = state, names
            elements = await self.reader.settle()
        indexes: list[int] = self._list_indexes(elements=elements, words=words)
        await self._show_line(
            page=page,
            lines=elements[indexes[0]:indexes[0] + self.found_line_count],
        )
        places: list[str] = [
            ', '.join(
                element.name[:60]
                for element in elements[index:index + self.found_line_count]
            )
            for index in indexes[:3]
        ]

        return f'ok, found {len(indexes)}: {" / ".join(places)}'

    async def _press(self, page: Page, action: AgentAction, view: PageView):
        """
        Press a key, Enter sends the form of its field.
        """
        keys: str = self._parse_keys(action.text)
        if keys != 'Enter':
            await page.keyboard.press(keys)
            return

        host: str = self._determine_host(page.url)
        async with self._follow_press(action=action, view=view, host=host):
            await page.keyboard.press(keys)

    def _switch_tab(self, action: AgentAction) -> Page:
        """
        Return the tab with the number of an action.
        """
        pages: list[Page] = self.reader.list_pages()
        if action.on is None or not 0 < action.on <= len(pages):
            raise ActionError(f'there are {len(pages)} tabs')

        return pages[action.on - 1]

    async def _ask_window(self, page: Page, dialog: Dialog, text: str):
        """
        Ask the person before a window of a page with frames of other sites gets a secret value.
        """
        # Trap: Chrome opens prompt() of any frame, Playwright does not tell which one has asked. An
        # ad can move its own frame to 'blob:', 'data:' or 'about:blank' and ask from there.
        is_doubtful: bool = any(
            self.guard.list_foreign(
                text=text,
                host=self._determine_host(frame.url),
                task_text=self.task_text,
            )
            for frame in page.frames
            if frame.parent_frame
        )
        if not is_doubtful:
            return

        host: str = self._name_page(page)
        names: str = self._list_shown(self.guard.list_secrets(text))
        await self._ask_leave(
            place=f'window of {host}: {dialog.message}',
            question=ASK_WINDOW_SECRET_TEXT.format(host=host, names=names),
            answers=SECRET_ANSWERS,
            refusal=f'the person does not give {names} to this window',
        )

    async def _answer_dialog(self, page: Page, action: AgentAction):
        """
        Answer an alert(), confirm() or prompt() after the time a person needs to read it.
        """
        dialog: Dialog | None = self.reader.dialog
        if not dialog:
            raise ActionError('there is no such window')

        await self._ask_window(page=page, dialog=dialog, text=action.text)
        await self._prepare_secrets(
            page=page,
            text=action.text,
            origin=page.url,
        )
        await asyncio.sleep(random.uniform(DIALOG_ANSWER_MIN_S, DIALOG_ANSWER_MAX_S))
        self.reader.dialog = None
        if action.text == 'dismiss':
            await dialog.dismiss()
        elif dialog.type == 'prompt' and action.text != 'accept':
            await dialog.accept(self.book.fill(action.text))
        else:
            await dialog.accept()
        if self.stalled:
            await asyncio.wait([self.stalled], timeout=self.action_timeout_ms / 1000)
            self.stalled = None

    def _parse_number(self, text: str) -> float:
        """
        Parse the length of a pause: '5' -> 5.0.
        """
        try:
            return min(max(float(text or 3), 0.0), self.max_wait_s)

        except ValueError:
            raise ActionError(f'{text!r} is no number of seconds') from None

    async def _wait(self, text: str) -> str:
        """
        Wait some seconds and say how a code comes if there is one to wait for.
        """
        await asyncio.sleep(self._parse_number(text))
        codes: list[str] = self._list_awaited_codes()
        if not codes or not self.phone.is_number_typed:
            return 'ok'

        return (
            f'ok, but no pause brings the message: type {{{codes[0]}}} into its field and the '
            'browser waits for it'
        )

    @staticmethod
    def _generate_address(text: str, page_url: str) -> str:
        """
        Return a whole address: '/cart' on https://shop.example/ -> 'https://shop.example/cart'.
        """
        if text.startswith(('/', '?', '#')):
            return urljoin(page_url, text)

        # 'javascript:' and 'mailto:' lead to no site, 'shop.example:8080' has a port.
        has_scheme: bool = bool(re.match(r'[a-z][a-z\d+.-]*:(?!\d)', text, re.IGNORECASE))

        return text if has_scheme else f'https://{text}'

    async def _open(self, page: Page, action: AgentAction) -> str:
        """
        Open an address, one of this computer or its network only when the person agrees.
        """
        is_named: bool = self.guard.is_address_named(
            address=action.text,
            task_text=self.task_text,
        )
        if self.guard.list_secrets(action.text) and not is_named:
            raise ActionError('only the task can put a secret value into an address')

        text: str = self.book.fill(action.text).strip()
        if not text:
            raise ActionError('there is no address to open')

        url: str = self._generate_address(text=text, page_url=page.url)
        if not self._is_site(url):
            raise ActionError('this address is not open to tasks')

        if not self.is_open_address(url):
            place: str = urlsplit(url).netloc
            await self._ask_leave(
                place=place,
                question=ASK_ADDRESS_TEXT.format(place=place),
                answers=ADDRESS_ANSWERS,
                refusal=f'the person does not open {place}',
            )
        try:
            await page.goto(
                url,
                wait_until='domcontentloaded',
                timeout=self.load_timeout_ms,
            )

        except PlaywrightError as error:
            # Page.goto fails with 'Download is starting' when the site gives a file.
            if 'Download is starting' not in error.message:
                raise

            return 'ok, the site gives a file at this address, not a page'

        return 'ok'

    async def _ask(self, text: str) -> str:
        """
        Ask the person, but not for a password of the task or a code that comes to its number.
        """
        words: set[str] = set(re.findall(r'\w+', text.casefold()))
        kept_names: set[str] = {
            *self._list_awaited_codes(),
            *filter(self.book.is_secret, self.book.text_by_name),
        }
        for name in sorted(kept_names - self.used_secrets):
            if not set(re.findall(r'\w+', name.casefold())) <= words:
                continue

            self.used_secrets.add(name)
            raise ActionError(
                f'the person is not asked: the browser keeps {{{name}}}. Write {{{name}}} into its '
                'field and the browser types it',
            )

        with self._leave_page():
            answer: str = await self.ask_person(text)
        self.origin.hear()

        return f'the person says: {answer}'

    @staticmethod
    def cut_place(
        action: AgentAction,
        view: PageView,
        picture: PagePicture | None,
    ) -> bytes:
        """
        Return the place of an action in full size, out of the screenshot that the model has seen.
        """
        if not picture:
            raise ActionError('there is no screenshot of this page')

        element: PageElement | None = view.element_by_number.get(action.on)
        box: Box
        if element:
            box = element.box
        elif action.x is not None and action.y is not None:
            box = (action.x / picture.scale, action.y / picture.scale, 0.0, 0.0)
        else:
            raise ActionError('a photo without a number needs "x" and "y"')

        image: bytes | None = picture.generate_close_up(box)
        if not image:
            raise ActionError('it is not on the screen: scroll to it first')

        return image

    async def _run(self, action: AgentAction, view: PageView) -> str:
        """
        Run one action and return its outcome in words.
        """
        page: Page = await self.reader.get_page()
        self.reader.chooser = None
        if action.do not in (ActionKind.SCROLL, ActionKind.WAIT):
            self.scroll_count = 0
        if action.do in (ActionKind.CLICK, ActionKind.OPEN, ActionKind.PRESS):
            self.typed_refs.clear()
        if action.do is ActionKind.BACK:
            await page.go_back(wait_until='domcontentloaded', timeout=self.load_timeout_ms)
        elif action.do is ActionKind.OPEN:
            return await self._open(page=page, action=action)
        elif action.do is ActionKind.CLICK:
            return await self._click(page=page, action=action, view=view)
        elif action.do is ActionKind.TYPE:
            return await self._type(page=page, action=action, view=view)
        elif action.do is ActionKind.SELECT:
            return await self._select(page=page, action=action, view=view)
        elif action.do is ActionKind.UPLOAD:
            await self._upload(page=page, action=action, view=view)
        elif action.do is ActionKind.PRESS:
            await self._press(page=page, action=action, view=view)
        elif action.do is ActionKind.SCROLL:
            return await self._scroll(page=page, action=action, view=view)
        elif action.do is ActionKind.FIND:
            return await self._find(page=page, action=action)
        elif action.do is ActionKind.WAIT:
            return await self._wait(action.text)
        elif action.do is ActionKind.TAB:
            self.reader.page = self._switch_tab(action)
            await self.reader.page.bring_to_front()
        elif action.do is ActionKind.DIALOG:
            await self._answer_dialog(page=page, action=action)
        elif action.do is ActionKind.NEW_NUMBER:
            if not self.phone:
                raise ActionError('this task rents no numbers: ask the person for one')

            return await self.phone.take_another()
        elif action.do is ActionKind.ASK:
            return await self._ask(action.text)

        return 'ok'

    def _describe_window(self) -> str:
        """
        Return why an action waits: 'the browser shows a window: Delete the order?'.
        """
        words: str = self.reader.describe_window()

        return f'the browser shows a window: {words[:VALUE_LENGTH]}'

    async def run(self, action: AgentAction, view: PageView) -> str:
        """
        Run one action, stop waiting for it when the browser shows a window over the page.
        """
        self.presses.follow(view)
        self.origin.follow(view)
        self.made_up.follow(view)
        task: asyncio.Task[str] = asyncio.create_task(
            self._run(action=action, view=view),
        )
        # A site gets a long text letter by letter, 0.1-0.3 seconds each.
        limit_s: float = self.action_limit_s + len(self.book.fill(action.text))
        started_at: float = monotonic()
        try:
            while True:
                await asyncio.wait([task], timeout=self.dialog_poll_s)
                if task.done():
                    return task.result()

                if self.is_page_idle:
                    # Sites open alert() by a timer too, while the person thinks about a question.
                    started_at = monotonic()
                    continue

                # A click that opens an alert() ends only after the answer to it.
                is_covered: bool = bool(self.reader.dialog)
                if is_covered and action.do is not ActionKind.DIALOG:
                    self.stalled = task
                    return self._describe_window()

                if monotonic() - started_at > limit_s:
                    # Chrome never answers to a click while a script of the page runs in a circle.
                    task.cancel()
                    raise ActionError('the page does not answer, a script of it hangs')

        except asyncio.CancelledError:
            task.cancel()
            raise

    @staticmethod
    def _find_news(
        last_action: AgentAction,
        view: PageView,
        elements: list[PageElement],
    ) -> PageElement | None:
        """
        Return a list or a window that has appeared, or a suggestion with a word of a typed text.
        """
        known_names: set[str] = {element.name for element in view.element_by_number.values()}
        typed_words: set[str] = set()
        editor: PageElement | None = None
        if last_action.do is ActionKind.TYPE:
            typed_words = {word for word in last_action.text.casefold().split() if len(word) > 2}
            typed_field: PageElement | None = view.element_by_number.get(
                last_action.on,
            )
            editor = next(
                (
                    element
                    for element in elements
                    if typed_field and element.ref == typed_field.ref
                ),
                None,
            )
        for element in elements:
            if element.number is None or element.name in known_names:
                continue

            # An editor shows a typed text as a line of the page: '<p>Hi Ann</p>'.
            is_typed: bool = bool(editor) and element.is_inside(editor.box)
            if is_typed:
                continue

            words: set[str] = set(element.name.casefold().replace(',', ' ').split())
            if element.role in POPUP_ROLES or words & typed_words:
                return element

        return None

    async def find_change(
        self,
        action: AgentAction,
        last_action: AgentAction,
        view: PageView,
    ) -> str | None:
        """
        Return why an action planned for an earlier state of the page must not run any more.
        """
        if last_action.do is ActionKind.ASK:
            return 'they depend on this answer'

        is_look: bool = action.do is ActionKind.LOOK
        if is_look != (last_action.do is ActionKind.LOOK):
            return 'a closer look has an answer of its own'

        await self.reader.watch.wait_answer()
        page: Page = await self.reader.get_page()
        if self.reader.dialog:
            return self._describe_window()

        if page.url != view.url:
            return 'the page has changed'

        elements: list[PageElement] = await self.reader.read_elements()
        news: PageElement | None = self._find_news(
            last_action=last_action,
            view=view,
            elements=elements,
        )
        if news:
            return f'the page now shows {news.role} "{news.name}"'

        if action.on is None or action.do is ActionKind.TAB:
            return None

        target: PageElement | None = view.element_by_number.get(action.on)
        if not target:
            return f'the page has no [{action.on}]'

        for element in elements:
            if element.ref == target.ref or self._is_same(element=target, other=element):
                return None

        return f'the page has no {target.role} "{target.name}" any more'
