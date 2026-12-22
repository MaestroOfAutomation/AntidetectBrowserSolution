import asyncio
import random
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit

from loguru import logger
from patchright.async_api import (
    Dialog,
    Error as PlaywrightError,
    FileChooser,
    Locator,
    Page,
)

from antidetect.ai.constants import (
    ADDRESS_ANSWERS,
    ERROR_PAGE_URL,
    FILE_ANSWERS,
    PICTURE_SIDE,
    POPUP_ROLES,
    SECRET_ANSWERS,
)
from antidetect.ai.five_sim import FiveSimClient, FiveSimError
from antidetect.ai.page_reader import PageReader
from antidetect.ai.secret_guard import SecretGuard
from antidetect.ai.structures import (
    ActionKind,
    AgentAction,
    PageElement,
    PageView,
    RentedNumber,
    SmsLimits,
    SmsMessage,
    SmsOrder,
)
from antidetect.ai.value_book import ValueBook
from antidetect.constants import DIALOG_ANSWER_MAX_S, DIALOG_ANSWER_MIN_S
from antidetect.network import NetworkCatalog
from antidetect.structures import utc_now


class ActionError(RuntimeError):
    """
    An action did not work, the text goes to the model.
    """


# The actions after these need the number, the code or the words that come back.
ANSWERED_ACTIONS: frozenset[ActionKind] = frozenset({
    ActionKind.ASK,
    ActionKind.RENT_NUMBER,
    ActionKind.WAIT_SMS,
})
ACTION_ERRORS: tuple[type[Exception], ...] = (ActionError, FiveSimError, PlaywrightError)


class ActionRunner:
    """
    Hands of a task: runs the actions of a model with the mouse and the keys of humanize.
    """

    def __init__(
        self,
        task_text: str,
        reader: PageReader,
        guard: SecretGuard,
        sms: FiveSimClient | None,
        sms_limits: SmsLimits,
        on_number: Callable[[RentedNumber], None],
        ask_person: Callable[..., Awaitable[str]],
    ):
        self.task_text: str = task_text
        self.is_allowed_by_place: dict[str, bool] = {}
        self.reader: PageReader = reader
        self.book: ValueBook = reader.book
        self.guard: SecretGuard = guard
        self.sms: FiveSimClient | None = sms
        self.sms_limits: SmsLimits = sms_limits
        self.on_number: Callable[[RentedNumber], None] = on_number
        self.ask_person: Callable[..., Awaitable[str]] = ask_person
        self.order: SmsOrder | None = None
        self.seen_sms_count: int = 0
        self.rent_count: int = 0
        self.is_number_used: bool = False
        self.wait_deadline: float | None = None
        self.is_resend_asked: bool = False
        self.expiry_guard: asyncio.Task[None] | None = None
        self.expiry_margin_s: float = 20.0
        self.stalled: asyncio.Task[str] | None = None
        self.action_timeout_ms: float = 10000.0
        self.load_timeout_ms: float = 45000.0
        self.max_wait_s: float = 30.0
        self.dialog_poll_s: float = 0.1

    @staticmethod
    def _get_element(action: AgentAction, view: PageView) -> PageElement:
        """
        Return the element that an action names by its number.
        """
        element: PageElement | None = view.element_by_number.get(action.on)
        if not element:
            raise ActionError(f'the page has no [{action.on}]')

        return element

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
        Return an action in words: 'type {email} into textbox "Email"'.
        """
        target: str = ''
        if action.do is ActionKind.TAB:
            target = str(action.on)
        elif action.on is not None:
            element: PageElement | None = view.element_by_number.get(action.on)
            target = f'[{action.on}]'
            if element:
                target = f'{element.role} "{element.name}"' if element.name else element.role
        elif action.x is not None:
            target = f'the point {action.x:g}, {action.y or 0:g}'
        parts: list[str] = [action.do.value.replace('_', ' ')]
        if action.text:
            parts.append(action.text)
        if action.country:
            parts.append(action.country)
        if target:
            parts.append(f'in {target}' if action.text else target)

        return ' '.join(parts)

    @staticmethod
    def _is_site(url: str) -> bool:
        """
        Check if an address leads to a site and not to a file or to a page of Chrome.
        """
        return urlsplit(url).scheme in ('http', 'https')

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

    async def _ask_leave(self, place: str, question: str, answers: tuple[str, ...], refusal: str):
        """
        Ask the person about a step that the task does not name, a no holds to the end of the run.
        """
        if place not in self.is_allowed_by_place:
            answer: str = await self.ask_person(question, answers)
            self.is_allowed_by_place[place] = self.guard.is_yes(answer)
        if not self.is_allowed_by_place[place]:
            raise ActionError(refusal)

    async def _locate(self, page: Page, action: AgentAction, view: PageView) -> Locator:
        """
        Return the element of an action, also after the page has drawn it again.
        """
        element: PageElement = self._get_element(action=action, view=view)
        locator: Locator = page.locator(f'aria-ref={element.ref}')
        if await locator.count():
            return locator

        matches: list[PageElement] = [
            other
            for other in await self.reader.read_elements()
            if other.number is not None and self._is_same(element=element, other=other)
        ]
        if len(matches) != 1:
            raise ActionError(f'{element.role} "{element.name}" is gone from the page')

        return page.locator(f'aria-ref={matches[0].ref}')

    async def _click(self, page: Page, action: AgentAction, view: PageView):
        """
        Click an element, or a place of the screenshot.
        """
        if action.on is not None:
            target: Locator = await self._locate(page=page, action=action, view=view)
            await target.click(timeout=self.action_timeout_ms)
            return

        if action.x is None or action.y is None:
            raise ActionError('click needs "on" or "x" and "y"')

        size: dict[str, int] = await page.evaluate(
            '({width: window.innerWidth, height: window.innerHeight})',
        )
        scale: float = max(size['width'], size['height']) / PICTURE_SIDE
        await page.mouse.click(action.x * scale, action.y * scale)

    async def _ask_secret(self, text: str, host: str):
        """
        Ask the person before a site that the task does not name gets a secret value.
        """
        secrets: list[str] = self.guard.list_secrets(text)
        if not secrets or self.guard.is_trusted(host=host, task_text=self.task_text):
            return

        names: str = ', '.join(f'{{{name}}}' for name in secrets)
        question: str = f'{host} asks for {names}. The task does not name this site. Type it there?'
        await self._ask_leave(
            place=f'secrets of {host}',
            question=question,
            answers=SECRET_ANSWERS,
            refusal=f'the person does not give {names} to {host}',
        )
        self.guard.on_trust(host, question)

    async def _type(self, page: Page, action: AgentAction, view: PageView):
        """
        Type a text into a field in place of what it holds.
        """
        field: Locator = await self._locate(page=page, action=action, view=view)
        if self.guard.list_secrets(action.text):
            # The form of a payment or of an ad is a frame of another site. about:blank has no host.
            frame_host: str = await field.evaluate('() => location.hostname')
            await self._ask_secret(
                text=action.text,
                host=frame_host or urlsplit(page.url).hostname or '',
            )
            field = await self._locate(page=page, action=action, view=view)
        text: str = self.book.fill(action.text)
        digits: str = ''.join(letter for letter in text if letter.isdigit())
        if self.order and len(digits) > 5 and self.order.phone.endswith(digits.lstrip('0')):
            self.is_number_used = True
        try:
            await field.fill(text, timeout=self.action_timeout_ms)

        except PlaywrightError as error:
            # An editor that a page draws by itself is no field for Playwright.
            if 'Element is not an' not in str(error):
                raise

            await field.click(timeout=self.action_timeout_ms)
            await page.keyboard.type(text)
        await self.reader.wait_suggestions()

    async def _select(self, page: Page, action: AgentAction, view: PageView):
        """
        Choose an option of a <select> by its words.
        """
        element: PageElement = self._get_element(action=action, view=view)
        if not element.options:
            raise ActionError('this list has no options yet: click it, then click an option')

        wanted: str = ' '.join(self.book.fill(action.text).split()).casefold()
        matches: list[str] = [
            option
            for option in element.options
            if option.casefold() == wanted
        ] or [option for option in element.options if wanted in option.casefold()]
        if not matches:
            raise ActionError(f'the list has no {action.text!r}')

        field: Locator = await self._locate(page=page, action=action, view=view)
        index: int = element.options.index(matches[0])
        await field.select_option(index=index, timeout=self.action_timeout_ms)

    async def _upload(self, page: Page, action: AgentAction, view: PageView):
        """
        Give a site a file that the task names, as a value or in its words, another after a yes.
        """
        # Models write '{photo}' and '{/home/ann/photo.png}'.
        name: str = action.text.strip().strip('{}')
        path_text: str = self.book.text_by_name.get(name, name)
        path: Path = Path(path_text).expanduser()
        if not path.is_file():
            raise ActionError(f'the person has given no file {action.text}')

        # A page can ask for any file of this computer.
        if path_text == name and (len(name) < 4 or name not in self.task_text):
            host: str = urlsplit(page.url).hostname or ''
            await self._ask_leave(
                place=f'{path} for {host}',
                question=f'{host} asks for the file {path}. Give it?',
                answers=FILE_ANSWERS,
                refusal=f'the person does not give {path}',
            )
        button: Locator = await self._locate(page=page, action=action, view=view)
        async with page.expect_file_chooser(timeout=self.action_timeout_ms) as chooser_info:
            await button.click(timeout=self.action_timeout_ms)
        chooser: FileChooser = await chooser_info.value
        await chooser.set_files(path)

    async def _scroll(self, page: Page, action: AgentAction, view: PageView):
        """
        Turn the wheel for most of the window, or until an element is on the screen.
        """
        if action.on is not None:
            target: Locator = await self._locate(page=page, action=action, view=view)
            await target.scroll_into_view_if_needed(timeout=self.action_timeout_ms)
            return

        height: float = await page.evaluate('window.innerHeight')
        await page.mouse.wheel(0, height * (-0.8 if action.text == 'up' else 0.8))

    def _switch_tab(self, action: AgentAction) -> Page:
        """
        Return the tab with the number of an action.
        """
        pages: list[Page] = self.reader.context.pages
        if action.on is None or not 0 < action.on <= len(pages):
            raise ActionError(f'there are {len(pages)} tabs')

        return pages[action.on - 1]

    async def _answer_dialog(self, page: Page, action: AgentAction):
        """
        Answer an alert(), confirm() or prompt() after the time a person needs to read it.
        """
        dialog: Dialog | None = self.reader.dialog
        if not dialog:
            raise ActionError('there is no such window')

        await self._ask_secret(text=action.text, host=urlsplit(page.url).hostname or '')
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

    def _report_number(self, is_open: bool):
        """
        Tell the run what has become of the rented number.
        """
        self.on_number(
            RentedNumber(
                order_id=self.order.order_id,
                phone=self.order.phone,
                product=self.order.product,
                country=self.order.country,
                price=self.order.price,
                is_open=is_open,
                has_message=self.seen_sms_count > 0,
            ),
        )

    def _count_left_seconds(self) -> float:
        """
        Return how long 5sim keeps the number open.
        """
        return (self.order.expires - utc_now()).total_seconds() - self.expiry_margin_s

    async def _guard_expiry(self):
        """
        Cancel the number before it expires while a run waits for the person.
        """
        # 5sim returns the money of a cancelled number always, of an expired one only sometimes.
        await asyncio.sleep(max(self._count_left_seconds() + self.expiry_margin_s / 2, 0.0))
        if self.seen_sms_count == 0:
            self.expiry_guard = None
            await self.give_back_number()

    async def _rent_number(self, action: AgentAction) -> str:
        """
        Rent a phone number and give back the one before it.
        """
        if not self.sms:
            raise ActionError('this run rents no numbers: ask the person for one')

        if self.rent_count >= self.sms_limits.max_numbers:
            raise ActionError(
                f'this run has rented {self.rent_count} numbers already: ask the person whether '
                'to rent more',
            )

        await self.give_back_number()
        self.order = await self.sms.rent(
            product=action.text,
            country=action.country,
            max_price=self.sms_limits.max_price,
        )
        self.rent_count += 1
        self.is_number_used = False
        self.is_resend_asked = False
        self.wait_deadline = None
        self.seen_sms_count = 0
        self._report_number(is_open=True)
        self.expiry_guard = asyncio.create_task(self._guard_expiry())
        logger.info('Number rented', order_id=self.order.order_id, price=self.order.price)

        self.book.text_by_name |= {
            'phone': self.order.phone,
            'phone_local': self.order.local_phone,
        }

        return (
            f'rented {{phone}} = {self.order.phone}, {{phone_local}} = {self.order.local_phone} '
            'is the same without the code of the country'
        )

    def _read_message(self, message: SmsMessage) -> str:
        """
        Keep the code of a message and return the message in words.
        """
        self.seen_sms_count += 1
        # The next message of the same number gets the whole time again.
        self.wait_deadline = None
        self.is_resend_asked = False
        if message.code:
            self.book.text_by_name['sms_code'] = message.code

        text: str = message.text or message.code

        return f'message: {text}, {{sms_code}} = {message.code or "unknown"}'

    async def _end_wait(self, order_id: int) -> str:
        """
        Cancel the number that has got no message in time.
        """
        if self.seen_sms_count:
            raise ActionError('no new message has come, the number stays open')

        order: SmsOrder = await self.sms.cancel(order_id)
        if order.messages:
            return self._read_message(order.messages[-1])

        logger.info('Number cancelled without a message', order_id=order_id)
        self._forget_number(is_open=False)
        left_count: int = self.sms_limits.max_numbers - self.rent_count
        advice: str = 'ask the person whether to rent more'
        if left_count > 0:
            advice = f'rent another one without asking, the person allows {left_count} more'

        raise ActionError(f'no message in time, the number is cancelled: {advice}')

    def _parse_number(self, text: str) -> float:
        """
        Parse the length of a pause: '5' -> 5.0.
        """
        try:
            return min(max(float(text or 3), 0.0), self.max_wait_s)

        except ValueError:
            raise ActionError(f'{text!r} is no number of seconds') from None

    def _determine_sms_wait(self, text: str, orders: str) -> float:
        """
        Return the wait of the settings, or the minutes that the person has named in the task.
        """
        # Models like to send "10" by themselves: the settings of the person come first.
        if not text or not re.search(rf'\b{re.escape(text)}\s*[mм]', orders, re.IGNORECASE):
            return self.sms_limits.wait_s

        return self._parse_number(text) * 60

    async def _wait_sms(self, action: AgentAction, orders: str) -> str:
        """
        Wait for the next message to the rented number, cancel the number when none comes.
        """
        if not self.order:
            raise ActionError('no number is rented')

        if not self.is_number_used:
            raise ActionError('the site does not have the number yet: type it there and send it')

        order_id: int = self.order.order_id
        if self.wait_deadline is None:
            wait_s: float = self._determine_sms_wait(text=action.text, orders=orders)
            self.wait_deadline = monotonic() + min(wait_s, self._count_left_seconds())
        timeout_s: float = max(self.wait_deadline - monotonic(), 0.0)
        is_resend_ahead: bool = (
            not self.is_resend_asked
            and 0.0 < self.sms_limits.resend_s < timeout_s
        )
        if is_resend_ahead:
            timeout_s = self.sms_limits.resend_s
        message: SmsMessage | None = await self.sms.wait_message(
            order_id=order_id,
            seen_count=self.seen_sms_count,
            timeout_s=timeout_s,
        )
        if message:
            return self._read_message(message)

        if is_resend_ahead:
            self.is_resend_asked = True
            raise ActionError(
                'no message yet: press the button of the site that sends it again if there is '
                'one, then wait_sms again. The number is cancelled by itself later',
            )

        return await self._end_wait(order_id)

    def _forget_number(self, is_open: bool):
        """
        Leave a number, one that is still open stays in the run for the next start of the app.
        """
        if self.order:
            self._report_number(is_open=is_open)
        self.order = None
        if self.expiry_guard:
            self.expiry_guard.cancel()
            self.expiry_guard = None

    async def give_back_number(self):
        """
        Close the order of the rented number, without a message its money comes back.
        """
        if not self.order:
            return

        order_id: int = self.order.order_id
        is_open: bool = False
        try:
            await self.sms.give_back(order_id)

        except FiveSimError as error:
            logger.warning('Number not given back', order_id=order_id, error=str(error))
            is_open = True

        self._forget_number(is_open=is_open)

    async def _open(self, page: Page, action: AgentAction):
        """
        Open an address, one of this computer or its network only when the person agrees.
        """
        is_named: bool = self.guard.is_address_named(
            address=action.text,
            task_text=self.task_text,
        )
        if self.guard.list_secrets(action.text) and not is_named:
            raise ActionError('only the task can put a secret value into an address')

        text: str = self.book.fill(action.text)
        url: str = text if '://' in text else f'https://{text}'
        if not self._is_site(url):
            raise ActionError('this address is not open to tasks')

        if not self.is_open_address(url):
            place: str = urlsplit(url).netloc
            await self._ask_leave(
                place=place,
                question=f'{place} is on this computer or in its network. Open it?',
                answers=ADDRESS_ANSWERS,
                refusal=f'the person does not open {place}',
            )
        await page.goto(url, wait_until='domcontentloaded', timeout=self.load_timeout_ms)

    async def _run(self, action: AgentAction, view: PageView, orders: str) -> str:
        """
        Run one action and return its outcome in words.
        """
        page: Page = await self.reader.get_page()
        if action.do is ActionKind.OPEN:
            await self._open(page=page, action=action)
        elif action.do is ActionKind.CLICK:
            await self._click(page=page, action=action, view=view)
        elif action.do is ActionKind.TYPE:
            await self._type(page=page, action=action, view=view)
        elif action.do is ActionKind.SELECT:
            await self._select(page=page, action=action, view=view)
        elif action.do is ActionKind.UPLOAD:
            await self._upload(page=page, action=action, view=view)
        elif action.do is ActionKind.PRESS:
            await page.keyboard.press(action.text)
        elif action.do is ActionKind.SCROLL:
            await self._scroll(page=page, action=action, view=view)
        elif action.do is ActionKind.WAIT:
            await asyncio.sleep(self._parse_number(action.text))
        elif action.do is ActionKind.BACK:
            await page.go_back(wait_until='domcontentloaded', timeout=self.load_timeout_ms)
        elif action.do is ActionKind.TAB:
            self.reader.page = self._switch_tab(action)
            await self.reader.page.bring_to_front()
        elif action.do is ActionKind.DIALOG:
            await self._answer_dialog(page=page, action=action)
        elif action.do is ActionKind.RENT_NUMBER:
            return await self._rent_number(action)
        elif action.do is ActionKind.WAIT_SMS:
            return await self._wait_sms(action=action, orders=orders)
        elif action.do is ActionKind.ASK:
            answer: str = await self.ask_person(action.text)
            if self.rent_count >= self.sms_limits.max_numbers:
                self.rent_count = 0

            return f'the person says: {answer}'

        return 'ok'

    async def run(self, action: AgentAction, view: PageView, orders: str) -> str:
        """
        Run one action, stop waiting for it when the browser shows a window over the page.
        """
        task: asyncio.Task[str] = asyncio.create_task(
            self._run(action=action, view=view, orders=orders),
        )
        try:
            while not task.done():
                await asyncio.wait([task], timeout=self.dialog_poll_s)
                # A click that opens an alert() ends only after the answer to it.
                if self.reader.dialog and action.do is not ActionKind.DIALOG and not task.done():
                    self.stalled = task
                    return 'the browser shows a window'

        except asyncio.CancelledError:
            task.cancel()
            raise

        return task.result()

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
        if last_action.do is ActionKind.TYPE:
            typed_words = {word for word in last_action.text.casefold().split() if len(word) > 2}
        for element in elements:
            if element.number is None or element.name in known_names:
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
        if last_action.do in ANSWERED_ACTIONS:
            return 'they depend on this answer'

        page: Page = await self.reader.get_page()
        if self.reader.dialog:
            return 'the browser shows a window'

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
