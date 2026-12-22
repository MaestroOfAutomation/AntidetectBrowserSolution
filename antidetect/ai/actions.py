import asyncio
import random
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from urllib.parse import urlsplit

from patchright.async_api import (
    Dialog,
    Error as PlaywrightError,
    FileChooser,
    Locator,
    Page,
    TimeoutError as PlaywrightTimeoutError,
)

from antidetect.ai.constants import (
    ADDRESS_ANSWERS,
    CLICK_POINT_JS,
    DRAWN_ROLES,
    ERROR_PAGE_URL,
    FIELD_STATE_JS,
    FIELD_TRAITS_JS,
    FILE_ANSWERS,
    PICTURE_SIDE,
    POPUP_ROLES,
    SECRET_ANSWERS,
)
from antidetect.ai.five_sim import FiveSimError
from antidetect.ai.page_reader import PageReader
from antidetect.ai.phone_line import PhoneLine, PhoneLineError
from antidetect.ai.secret_guard import SecretGuard
from antidetect.ai.structures import (
    ActionKind,
    AgentAction,
    FieldState,
    FieldTraits,
    PageElement,
    PageView,
)
from antidetect.ai.typing_check import TypingCheck
from antidetect.ai.value_book import ValueBook
from antidetect.constants import DIALOG_ANSWER_MAX_S, DIALOG_ANSWER_MIN_S
from antidetect.network import NetworkCatalog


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
    ):
        self.task_text: str = task_text
        self.is_allowed_by_place: dict[str, bool] = {}
        self.reader: PageReader = reader
        self.book: ValueBook = reader.book
        self.guard: SecretGuard = guard
        self.phone: PhoneLine | None = phone
        self.ask_person: Callable[..., Awaitable[str]] = ask_person
        self.stalled: asyncio.Task[str] | None = None
        self.doubted_texts: set[tuple[str, str]] = set()
        self.action_timeout_ms: float = 10000.0
        self.drawn_timeout_ms: float = 3000.0
        self.read_timeout_ms: float = 1000.0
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

    async def _click_drawn(self, page: Page, target: Locator):
        """
        Click a control that a page draws, a layer of its own can lie on top.
        """
        try:
            await target.click(timeout=self.drawn_timeout_ms)

        except PlaywrightTimeoutError:
            point: list[float] | None = await target.evaluate(
                CLICK_POINT_JS,
                timeout=self.read_timeout_ms,
            )
            if not point:
                raise

            await page.mouse.click(*point)

    async def _click(self, page: Page, action: AgentAction, view: PageView):
        """
        Click an element, or a place of the screenshot.
        """
        if action.on is not None:
            target: Locator = await self._locate(page=page, action=action, view=view)
            if self._get_element(action=action, view=view).role in DRAWN_ROLES:
                await self._click_drawn(page=page, target=target)
            else:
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

    @staticmethod
    def _fit(text: str, traits: FieldTraits) -> str:
        """
        Return a text as its field takes it, a phone without signs where they have no place.
        """
        has_room: bool = traits.max_length < 0 or len(text) <= traits.max_length
        if TypingCheck.is_phone(text) and (traits.kind == 'number' or not has_room):
            text = re.sub(r'\D', '', text)
        if 0 <= traits.max_length < len(text):
            raise ActionError(
                f'nothing is typed: the field takes {traits.max_length} characters, the text has '
                f'{len(text)}. Type it in a shorter form, such as a phone number without the code '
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
        try:
            await field.fill(text, timeout=self.action_timeout_ms)

        except PlaywrightError as error:
            # An editor that a page draws by itself is no field for Playwright.
            if 'Element is not an' not in str(error):
                raise

            await field.click(timeout=self.action_timeout_ms)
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
        await field.click(timeout=self.action_timeout_ms)
        await page.keyboard.type(text)

        return await self._find_loss(field=field, text=text)

    def _generate_loss(self, action: AgentAction, text: str, state: FieldState) -> str:
        """
        Generate what a model has to know about a field that holds another text.
        """
        if not state.text:
            return (
                'the field is empty after it. Go on if the page has taken the text, else type it '
                'again'
            )

        if len(state.text) == 1:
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

    async def _type(self, page: Page, action: AgentAction, view: PageView) -> str:
        """
        Type a text in place of what a field holds, a number and a code come to it by themselves.
        """
        self._check_copy(action=action, view=view)
        field: Locator = await self._locate(page=page, action=action, view=view)
        if self.guard.list_secrets(action.text):
            # The form of a payment or of an ad is a frame of another site. about:blank has no host.
            frame_host: str = await field.evaluate('() => location.hostname')
            await self._ask_secret(
                text=action.text,
                host=frame_host or urlsplit(page.url).hostname or '',
            )
            field = await self._locate(page=page, action=action, view=view)
        news: str = ''
        if self.phone:
            news = await self.phone.prepare(text=action.text, ask_person=self.ask_person)
            # A page can draw its form again in the minutes until a message comes.
            field = await self._locate(page=page, action=action, view=view)
        text: str = self.book.fill(action.text)
        traits: FieldTraits = FieldTraits(
            *await field.evaluate(FIELD_TRAITS_JS, timeout=self.action_timeout_ms),
        )
        state: FieldState | None
        if traits.max_length == 1 and len(text) > 1:
            state = await self._type_digits(page=page, field=field, text=text)
        else:
            state = await self._fill_surely(
                page=page,
                field=field,
                text=self._fit(text=text, traits=traits),
            )
        if self.phone:
            self.phone.mark_typed(text)
        await self.reader.wait_suggestions()
        if state:
            loss: str = self._generate_loss(action=action, text=text, state=state)
            self._doubt(
                action=action,
                view=view,
                question=f'{news}, but {loss}' if news else loss,
            )

        return f'ok, {news}' if news else 'ok'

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

    def _parse_number(self, text: str) -> float:
        """
        Parse the length of a pause: '5' -> 5.0.
        """
        try:
            return min(max(float(text or 3), 0.0), self.max_wait_s)

        except ValueError:
            raise ActionError(f'{text!r} is no number of seconds') from None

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

    async def _run(self, action: AgentAction, view: PageView) -> str:
        """
        Run one action and return its outcome in words.
        """
        page: Page = await self.reader.get_page()
        if action.do is ActionKind.OPEN:
            await self._open(page=page, action=action)
        elif action.do is ActionKind.CLICK:
            await self._click(page=page, action=action, view=view)
        elif action.do is ActionKind.TYPE:
            return await self._type(page=page, action=action, view=view)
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
        elif action.do is ActionKind.NEW_NUMBER:
            if not self.phone:
                raise ActionError('this task rents no numbers: ask the person for one')

            return await self.phone.take_another()
        elif action.do is ActionKind.ASK:
            answer: str = await self.ask_person(action.text)

            return f'the person says: {answer}'

        return 'ok'

    async def run(self, action: AgentAction, view: PageView) -> str:
        """
        Run one action, stop waiting for it when the browser shows a window over the page.
        """
        task: asyncio.Task[str] = asyncio.create_task(
            self._run(action=action, view=view),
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
        if last_action.do is ActionKind.ASK:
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
