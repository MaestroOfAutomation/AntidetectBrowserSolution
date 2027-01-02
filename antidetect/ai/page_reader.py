import asyncio
import base64
import contextlib
import re
from collections.abc import Callable
from functools import partial
from time import monotonic

from loguru import logger
from patchright._impl._page import Page as PageImpl
from patchright.async_api import (
    BrowserContext,
    CDPSession,
    Dialog,
    Error as PlaywrightError,
    FileChooser,
    Page,
)

from antidetect.ai.constants import (
    ABOVE_LINES_LIMIT,
    BARE_EDITORS,
    BARE_EDITORS_JS,
    BELOW_LINES_LIMIT,
    EDITOR_TEXT_JS,
    ERROR_CODE_PATTERN,
    ERROR_PAGE_URL,
    FIELD_NOTE_JS,
    FIELD_ROLES,
    FORM_BY_PICKER,
    FORM_ROLES,
    NAME_LENGTH,
    OPTIONS_LIMIT,
    SCREEN_LINES_LIMIT,
    SWITCH_ROLES,
    TEXT_LENGTH,
    VALUE_LENGTH,
    WORDS_BY_ERROR_CODE,
)
from antidetect.ai.mouse_watch import MouseWatch
from antidetect.ai.picture import PagePicture
from antidetect.ai.site_watch import SiteWatch
from antidetect.ai.snapshot import SnapshotParser
from antidetect.ai.structures import Box, PageElement, PageView
from antidetect.ai.value_book import ValueBook


class PageReader:
    """
    Eyes of a task: the open tab as numbered lines and as a picture.
    """

    def __init__(self, context: BrowserContext, page: Page, book: ValueBook):
        self.context: BrowserContext = context
        self.page: Page = page
        self.own_pages: list[Page] = [page]
        self.opened_page: Page | None = None
        self.crashed_pages: list[Page] = []
        self.is_opened_again: bool = False
        self.max_crashes: int = 3
        self.book: ValueBook = book
        self.watch: SiteWatch = SiteWatch(context=context, is_own=self._is_own)
        self.mouse: MouseWatch = MouseWatch(context)
        self.elements: list[PageElement] = []
        self.secret_boxes: list[Box] = []
        self.password_refs: set[str] = set()
        self.unsure_refs: set[str] = set()
        self.input_refs: set[str] = set()
        self.open_fields: set[tuple[str, str]] = set()
        self.dialog: Dialog | None = None
        self.chooser: FileChooser | None = None
        self.catches_files: bool = False
        self.snapshot_timeout_ms: float = 15000.0
        self.note_timeout_ms: float = 1000.0
        self.settle_timeout_s: float = 8.0
        self.settle_interval_s: float = 0.35
        self.clock_pause_s: float = 1.5
        self.suggestion_pause_s: float = 0.55
        self.type_timeout_ms: float = 1000.0
        self.picture_timeout_s: float = 15.0
        self.detach_timeout_s: float = 2.0
        self.editor_timeout_s: float = 2.0

    def _is_own(self, page: Page) -> bool:
        """
        Check if a tab is of the task: its first one or one that a site has opened from there.
        """
        # The events of a tab come to plain functions, and page.opener() is a coroutine.
        opener: PageImpl | None = page._impl_obj._opener

        return page in self.own_pages or opener in [
            own_page._impl_obj
            for own_page in self.own_pages
        ]

    def list_pages(self) -> list[Page]:
        """
        Return the open tabs of the task, the ones of the person are not among them.
        """
        return [page for page in self.own_pages if not page.is_closed()]

    def _receive_crash(self, page: Page):
        """
        Remember a tab that shows 'Aw, Snap!', Chrome does nothing in it any more.
        """
        self.crashed_pages.append(page)

    def _receive_chooser(self, chooser: FileChooser):
        """
        Keep the question of a site for a file.
        """
        self.chooser = chooser

    def catch_choosers(self):
        """
        Take the questions of the sites for a file.
        """
        if self.catches_files:
            return

        self.catches_files = True
        # Without a listener Chrome opens the window of the system, and nobody is there to close it.
        for page in self.list_pages():
            page.on('filechooser', self._receive_chooser)

    def release_choosers(self):
        """
        Let the person choose files in the tabs of the task.
        """
        self.catches_files = False
        for page in self.list_pages():
            page.remove_listener('filechooser', self._receive_chooser)

    def adopt(self, page: Page):
        """
        Add a tab to those of the task.
        """
        if page in self.own_pages:
            return

        self.own_pages.append(page)
        page.on('crash', self._receive_crash)
        if self.catches_files:
            page.on('filechooser', self._receive_chooser)

    def take(self, page: Page):
        """
        Go on in a tab, it is one of the task from now on.
        """
        self.adopt(page)
        self.page = page

    def _follow(self, page: Page):
        """
        Go on in a tab that the site has opened.
        """
        # Trap: window.open() and window.close() in one click leave a tab that nobody has opened,
        # as Ctrl+T of the person does: that one begins with 'chrome://new-tab-page/'.
        is_left_alone: bool = (
            page._impl_obj._opener is None
            and self.page.is_closed()
            and not page.url.startswith('chrome')
        )
        if is_left_alone or self._is_own(page):
            self.take(page)
            self.opened_page = page

    def _receive_dialog(self, dialog: Dialog):
        """
        Keep an alert() or confirm() of the task until the model answers it.
        """
        if not dialog.page or self._is_own(dialog.page):
            self.dialog = dialog

    def attach(self):
        """
        Listen to new tabs, dialogs and requests of the browser.
        """
        self.context.on('page', self._follow)
        self.context.on('dialog', self._receive_dialog)
        for page in self.list_pages():
            page.on('crash', self._receive_crash)
        self.catch_choosers()
        self.watch.attach()

    def detach(self):
        """
        Leave new tabs and dialogs to the person.
        """
        self.context.remove_listener('page', self._follow)
        self.context.remove_listener('dialog', self._receive_dialog)
        for page in self.list_pages():
            page.remove_listener('crash', self._receive_crash)
        self.release_choosers()
        self.watch.detach()

    async def _open_again(self):
        """
        Open the page of a crashed tab in a new one, a page that crashes each time ends the run.
        """
        crashed_page: Page = self.page
        address: str = crashed_page.url
        page: Page = await self.context.new_page()
        await crashed_page.close()
        self.take(page)
        if len(self.crashed_pages) >= self.max_crashes:
            raise PlaywrightError(
                f'The tab has crashed {len(self.crashed_pages)} times, the computer may have too '
                'little free memory',
            )

        self.is_opened_again = True
        with contextlib.suppress(PlaywrightError):
            await page.goto(address, wait_until='domcontentloaded')

    async def get_page(self) -> Page:
        """
        Return the tab of the task, its last open one when it was closed.
        """
        if self.page in self.crashed_pages and not self.page.is_closed():
            await self._open_again()
        if self.page.is_closed():
            pages: list[Page] = self.list_pages()
            self.take(pages[-1] if pages else await self.context.new_page())

        return self.page

    async def _find_passwords(self, page: Page, elements: list[PageElement]):
        """
        Find the filled fields for a password: only its type tells what 'Contraseña' is.
        """
        fields: list[PageElement] = [
            element
            for element in elements
            if element.role == 'textbox' and element.value
            and element.ref not in self.password_refs
            and (element.ref, element.value) not in self.open_fields
        ]
        self.unsure_refs = {element.ref for element in fields}
        for element in fields:
            try:
                field_type: str = await page.locator(element.selector).evaluate(
                    'e => e.type',
                    timeout=self.type_timeout_ms,
                )

            except PlaywrightError as error:
                # The page has drawn its form again: every old field would take the whole timeout.
                logger.debug('Fields not known yet', error=str(error))
                return

            self.unsure_refs.remove(element.ref)
            # The eye of a field turns it into type="text", it stays a password.
            if field_type == 'password':
                self.password_refs.add(element.ref)
            else:
                self.open_fields.add((element.ref, element.value))

    def is_secret_field(self, element: PageElement) -> bool:
        """
        Check if a field is for a password by its type or its label.
        """
        return element.ref in self.password_refs | self.unsure_refs or (
            self.book.is_secret_field(element.name)
            and not element.options
        )

    def _take_text(self, element: PageElement, raw_text: str) -> PageElement:
        """
        Return an editor with its text, the place of a password in it is covered.
        """
        text: str = ' '.join(raw_text.split())
        value: str = self.book.hide(text)
        if value != text:
            self.secret_boxes.append(element.box)

        return element._replace(value=value)

    async def _read_editor(
        self,
        page: Page,
        element: PageElement,
    ) -> PageElement:
        """
        Return a field with its text when it is an editor that a page draws of blocks.
        """
        try:
            text: str | None = await page.locator(element.selector).evaluate(
                EDITOR_TEXT_JS,
                timeout=self.type_timeout_ms,
            )

        except PlaywrightError:
            return element

        if text is None:
            self.input_refs.add(element.ref)
            return element

        return self._take_text(element=element, raw_text=text)

    async def _list_bare_editors(
        self,
        page: Page,
        count: int,
    ) -> list[PageElement]:
        """
        Return the editors that have no role, their numbers go on after the ones of the snapshot.
        """
        raw_editors: list[list | None] = await page.locator(
            BARE_EDITORS,
        ).evaluate_all(BARE_EDITORS_JS)
        editors: list[PageElement] = []
        for index, raw_editor in enumerate(raw_editors):
            if not raw_editor:
                continue

            name, text, box = raw_editor
            editor: PageElement = PageElement(
                number=count + len(editors) + 1,
                ref=f'{BARE_EDITORS} >> nth={index}',
                role='textbox',
                name=self.book.hide(' '.join(name.split()))[:NAME_LENGTH],
                value='',
                nearby='',
                marks=(),
                options=(),
                box=tuple(box),
            )
            editors.append(self._take_text(element=editor, raw_text=text))

        return editors

    async def _read_editors(
        self,
        page: Page,
        elements: list[PageElement],
    ) -> list[PageElement]:
        """
        Return the elements with all editors of messages and their texts.
        """
        fields: list[PageElement] = [
            element
            for element in elements
            if element.role == 'textbox'
            and element.ref
            and element.ref not in self.input_refs
        ]
        try:
            async with asyncio.timeout(self.editor_timeout_s):
                read_fields: list[PageElement] = await asyncio.gather(
                    *(
                        self._read_editor(page=page, element=field)
                        for field in fields
                    ),
                )
                bare: list[PageElement] = await self._list_bare_editors(
                    page=page,
                    count=len(elements),
                )

        except (PlaywrightError, TimeoutError) as error:
            # The page navigates, or a window of the site or a script holds it.
            logger.debug('Editors not read', error=str(error))
            return elements

        field_by_ref: dict[str, PageElement] = {
            field.ref: field
            for field in read_fields
        }

        return [
            field_by_ref.get(element.ref, element)
            for element in elements
        ] + bare

    async def read_elements(self) -> list[PageElement]:
        """
        Return the controls and texts of the page, none while it navigates.
        """
        self.secret_boxes = []
        page: Page = await self.get_page()
        try:
            snapshot: str = await page.aria_snapshot(
                mode='ai',
                boxes=True,
                timeout=self.snapshot_timeout_ms,
            )

        except PlaywrightError as error:
            logger.debug('Page has no snapshot yet', error=str(error))
            return []

        parser: SnapshotParser = SnapshotParser(snapshot=snapshot, book=self.book)
        self.secret_boxes = parser.secret_boxes
        elements: list[PageElement] = await self._read_editors(
            page=page,
            elements=parser.parse(),
        )
        await self._find_passwords(page=page, elements=elements)
        # A field for a password can hold one that the person has typed.
        fields: list[Box] = [
            element.box
            for element in elements
            if element.value and self.is_secret_field(element)
        ]
        self.secret_boxes += fields
        self.elements = elements

        return elements

    @staticmethod
    def _generate_key(
        element: PageElement,
        is_clock: bool,
    ) -> tuple[str, str, str]:
        """
        Generate what tells a state of an element from another, '19:59' has the one of '19:58'.
        """
        name: str = re.sub(r'\d+', '0', element.name) if is_clock else element.name

        return element.role, name, element.value

    async def wait_suggestions(self):
        """
        Wait until a site has answered to a typed text.
        """
        # Sites ask for suggestions 300-500 ms after the last key.
        await asyncio.sleep(self.suggestion_pause_s)
        if self.watch.is_loading():
            await self.settle()

    def _is_empty_tab(self) -> bool:
        """
        Check if the tab waits for an address, one that a site has opened gets its page by itself.
        """
        return self.page.url == 'about:blank' and self.page is not self.opened_page

    async def settle(self) -> list[PageElement]:
        """
        Wait until the page stops to change and return its elements.
        """
        started_at: float = monotonic()
        elements: list[PageElement] = []
        while not self.dialog:
            previous: list[PageElement] = elements
            elements = await self.read_elements()
            # The answer of a slow site brings a new page, which needs its own time.
            waited_s: float = monotonic() - max(
                started_at,
                self.watch.answered_at,
            )
            # A clock or a price of a site goes on for ever, a new page draws itself in its first
            # second.
            generate_key: Callable[[PageElement], tuple[str, ...]] = partial(
                self._generate_key,
                is_clock=waited_s > self.clock_pause_s,
            )
            keys: list[tuple[str, ...]] = [*map(generate_key, elements)]
            old_keys: list[tuple[str, ...]] = [*map(generate_key, previous)]
            is_still: bool = keys == old_keys and not self.watch.is_loading()
            if (elements and is_still) or self._is_empty_tab():
                break

            if waited_s > self.settle_timeout_s and not self.watch.is_sending():
                break

            await asyncio.sleep(self.settle_interval_s)

        return elements

    async def _mark_field(
        self,
        page: Page,
        element: PageElement,
    ) -> PageElement:
        """
        Add to a field what its lines do not say: 'cannot be typed into, click it'.
        """
        if element.number is None or element.role not in FORM_ROLES:
            return element

        try:
            note: str = await page.locator(element.selector).evaluate(
                FIELD_NOTE_JS,
                FORM_BY_PICKER,
                timeout=self.note_timeout_ms,
            )

        except PlaywrightError:
            return element

        if not note:
            return element

        return element._replace(marks=(*element.marks, note))

    def _hide_value(self, element: PageElement) -> str:
        """
        Return what a field holds without a password that a person has typed.
        """
        is_secret: bool = self.is_secret_field(element)
        is_known: bool = any(
            name in self.book.text_by_name
            for name in self.book.list_names(element.value)
        )
        if element.value and is_secret and not is_known:
            return 'filled'

        return element.value[:VALUE_LENGTH]

    def _generate_line(self, element: PageElement) -> str:
        """
        Generate the line of an element: '[7] textbox "Email" = "ann@mail.example"'.
        """
        line: str = element._replace(name=element.name[:TEXT_LENGTH]).title
        if len(element.name) > TEXT_LENGTH:
            line += f' and {len(element.name) - TEXT_LENGTH} characters more'
        if element.number is not None:
            line = f'[{element.number}] {line}'
        value: str = self._hide_value(element)
        if value:
            line += f' = "{value}"'
        if value != 'filled' and len(element.value) > VALUE_LENGTH:
            line += f' and {len(element.value) - VALUE_LENGTH} characters more'
        if element.marks:
            line += f' ({", ".join(element.marks)})'
        if element.nearby:
            line += f' near: {element.nearby}'
        if element.options:
            shown: str = ' | '.join(element.options[:OPTIONS_LIMIT])
            line += f' options: {shown}'
            if len(element.options) > OPTIONS_LIMIT:
                line += f' and {len(element.options) - OPTIONS_LIMIT} more'

        return line

    def describe_field(self, element: PageElement) -> str:
        """
        Return a field with what it holds: 'textbox "Email" = "ann@mail.example"'.
        """
        return self.book.hide(
            self._generate_line(element._replace(number=None, options=())),
        )

    def _generate_text(self, elements: list[PageElement], height: float) -> str:
        """
        Generate the lines of a page: what is on the screen, above and below it.
        """
        above: list[str] = []
        screen: list[str] = []
        below: list[str] = []
        for element in elements:
            x, y, width, box_height = element.box
            # Sites keep texts for screen readers far to the left: x = -9988. Of a check box that
            # is hidden so they draw a square of their own.
            is_hidden: bool = x + width <= 0 or box_height <= 1
            if is_hidden and element.role not in SWITCH_ROLES:
                continue

            line: str = self._generate_line(element)
            if y + box_height <= 0:
                above.append(line)
            elif y >= height:
                below.append(line)
            else:
                screen.append(line)
        parts: list[str] = []
        if above:
            parts.append(f'ABOVE THE SCREEN, last lines of {len(above)}:')
            parts += above[-ABOVE_LINES_LIMIT:]
        parts.append('ON THE SCREEN:')
        parts += screen[:SCREEN_LINES_LIMIT]
        if below:
            parts.append(f'BELOW THE SCREEN, first lines of {len(below)}:')
            parts += below[:BELOW_LINES_LIMIT]

        return self.book.hide('\n'.join(parts))

    def _list_tabs(self) -> str:
        """
        Return the open tabs of the task in a line when there are several.
        """
        pages: list[Page] = self.list_pages()
        if len(pages) < 2:
            return ''

        titles: list[str] = [
            f'{number} {self.book.hide(page.url)[:80]}{" (this one)" if page is self.page else ""}'
            for number, page in enumerate(pages, 1)
        ]

        return f'Tabs: {"; ".join(titles)}\n'

    async def _read_title(self, session: CDPSession) -> str:
        """
        Return the title of the tab in a line of its own, nothing for a page without one.
        """
        answer: dict = await session.send('Target.getTargetInfo')
        title: str = answer['targetInfo']['title']
        # Chrome gives the address in place of a missing title: 'shop.example/item/3'.
        if title in answer['targetInfo']['url']:
            return ''

        return f'Title: {self.book.hide(title)[:200]}\n'

    async def _take_picture(self, session: CDPSession) -> PagePicture:
        """
        Take a screenshot over CDP: page.screenshot() changes the styles of the fields for a moment.
        """
        metrics: dict = await session.send('Page.getLayoutMetrics')
        async with self.mouse.hide():
            answer: dict = await session.send('Page.captureScreenshot', {'format': 'png'})
        self.mouse.start_trail()
        # Trap: 'clientWidth' leaves out the scroll bar that a screenshot has, 1897 pixels of 1920.
        pixel_width: float = metrics['visualViewport']['clientWidth']

        return PagePicture(
            screenshot=base64.b64decode(answer['data']),
            pixel_ratio=pixel_width / metrics['cssVisualViewport']['clientWidth'],
        )

    async def _leave(self, session: CDPSession):
        """
        Detach from a tab, a crashed one and one with a window of the site never answer.
        """
        with contextlib.suppress(PlaywrightError, TimeoutError):
            async with asyncio.timeout(self.detach_timeout_s):
                await session.detach()

    @staticmethod
    def _is_in_window(box: Box, picture: PagePicture) -> bool:
        """
        Check if a picture of the window shows a place.
        """
        x, y, width, height = (side * picture.scale for side in box)
        is_beside: bool = x + width <= 0 or x >= picture.size[0]
        is_above: bool = y + height <= 0 or y >= picture.size[1]

        return not is_beside and not is_above

    def _mark_picture(
        self,
        picture: PagePicture,
        elements: list[PageElement],
        secret_boxes: list[Box],
    ):
        """
        Cover the secret values and number the controls without words.
        """
        for box in secret_boxes:
            picture.cover(box)
        icons: list[PageElement] = [
            element
            for element in elements
            if element.number is not None
            and element.role not in FIELD_ROLES
            and (element.role == 'icon' or not element.name)
            and self._is_in_window(box=element.box, picture=picture)
        ]
        for icon in icons:
            others: list[Box] = [other.box for other in icons if other is not icon]
            picture.add_number(element=icon, others=others)

    @staticmethod
    def describe_failure(text: str) -> str:
        """
        Return why a page did not open by the code of Chrome in a text, '' for a text without one.
        """
        code: re.Match[str] | None = re.search(ERROR_CODE_PATTERN, text)
        if not code:
            return ''

        for pattern, words in WORDS_BY_ERROR_CODE.items():
            if re.match(pattern, code.group()):
                return f'{words} ({code.group()})'

        return code.group()

    def describe_window(self) -> str:
        """
        Return what the window over the page says, 'Delete the order?' of a confirm().
        """
        if self.dialog.type == 'beforeunload':
            # Chrome gives no words of its 'Leave site?' window.
            return 'Leave this page? What was typed here can be lost'

        return self.book.hide(' '.join(self.dialog.message.split()))

    async def read(self) -> tuple[PageView, PagePicture | None]:
        """
        Wait until the page is still and return its lines and its picture.
        """
        elements: list[PageElement] = await self.settle()
        page: Page = await self.get_page()
        if self.dialog:
            text: str = f'The page shows a {self.dialog.type} window: {self.describe_window()}'
            return PageView(url=page.url, text=text, elements=[]), None

        if page.url == 'about:blank' and not elements:
            return PageView(url=page.url, text='An empty tab', elements=[]), None

        if page.url == ERROR_PAGE_URL:
            words: str = '\n'.join(element.name for element in elements)
            reason: str = self.describe_failure(words) or 'Chrome does not say why'
            text = (
                f'The page did not open: {reason}. Try http:// or another address, or ask the '
                'person.'
            )
            return PageView(url=page.url, text=text, elements=[]), None

        await self.mouse.follow(page)
        secret_boxes: list[Box] = self.secret_boxes
        elements = await asyncio.gather(
            *(
                self._mark_field(page=page, element=element)
                for element in elements
            ),
        )
        session: CDPSession = await self.context.new_cdp_session(page)
        try:
            async with asyncio.timeout(self.picture_timeout_s):
                picture: PagePicture = await self._take_picture(session)
                title: str = await self._read_title(session)

        except TimeoutError as error:
            # confirm() can open between the lines of a page and its picture.
            if self.dialog or page in self.crashed_pages:
                return await self.read()

            raise PlaywrightError('The tab does not answer, it has crashed') from error

        finally:
            await self._leave(session)

        # A page can show a password between its lines and its picture.
        await self.read_elements()
        self._mark_picture(
            picture=picture,
            elements=elements,
            secret_boxes=secret_boxes + self.secret_boxes,
        )
        height: float = picture.size[1] / picture.scale
        text = self._generate_text(elements=elements, height=height)
        if self.watch.is_unanswered():
            text = f'The page still waits for the answer of its server.\n{text}'
        view: PageView = PageView(
            url=page.url,
            text=f'{self._list_tabs()}Address: {page.url}\n{title}{text}',
            elements=elements,
        )

        return view, picture
