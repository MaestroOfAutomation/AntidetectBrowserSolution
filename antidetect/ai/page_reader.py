import asyncio
import base64
from time import monotonic

from loguru import logger
from patchright.async_api import (
    BrowserContext,
    CDPSession,
    Dialog,
    Error as PlaywrightError,
    Page,
    Request,
)

from antidetect.ai.constants import (
    ABOVE_LINES_LIMIT,
    BELOW_LINES_LIMIT,
    ERROR_PAGE_URL,
    LOADING_TYPES,
    OPTIONS_LIMIT,
    SCREEN_LINES_LIMIT,
    VALUE_LENGTH,
)
from antidetect.ai.picture import PagePicture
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
        self.book: ValueBook = book
        self.secret_boxes: list[Box] = []
        self.dialog: Dialog | None = None
        self.snapshot_timeout_ms: float = 15000.0
        self.started_at_by_request: dict[Request, float] = {}
        self.settle_timeout_s: float = 8.0
        self.settle_interval_s: float = 0.35
        self.max_request_s: float = 5.0
        self.suggestion_pause_s: float = 0.55

    def _follow(self, page: Page):
        """
        Go on in a tab that the site has opened.
        """
        self.page = page

    def _receive_dialog(self, dialog: Dialog):
        """
        Keep an alert() or confirm() until the model answers it.
        """
        self.dialog = dialog

    def _add_request(self, request: Request):
        """
        Remember a request that can change the page.
        """
        if request.resource_type in LOADING_TYPES:
            self.started_at_by_request[request] = monotonic()

    def _drop_request(self, request: Request):
        """
        Forget a request that has ended.
        """
        self.started_at_by_request.pop(request, None)

    def _is_loading(self) -> bool:
        """
        Check if the page waits for its server, a request of a chat stays open for minutes.
        """
        return any(
            monotonic() - started_at < self.max_request_s
            for started_at in self.started_at_by_request.values()
        )

    def attach(self):
        """
        Listen to new tabs, dialogs and requests of the browser.
        """
        self.context.on('page', self._follow)
        self.context.on('dialog', self._receive_dialog)
        self.context.on('request', self._add_request)
        self.context.on('requestfinished', self._drop_request)
        self.context.on('requestfailed', self._drop_request)

    def detach(self):
        """
        Leave new tabs and dialogs to the person.
        """
        self.context.remove_listener('page', self._follow)
        self.context.remove_listener('dialog', self._receive_dialog)
        self.context.remove_listener('request', self._add_request)
        self.context.remove_listener('requestfinished', self._drop_request)
        self.context.remove_listener('requestfailed', self._drop_request)

    async def get_page(self) -> Page:
        """
        Return the tab of the task, the last open one when it was closed.
        """
        if self.page.is_closed():
            pages: list[Page] = self.context.pages
            self.page = pages[-1] if pages else await self.context.new_page()

        return self.page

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
        elements: list[PageElement] = parser.parse()
        # A field for a password can hold one that the person has typed.
        fields: list[Box] = [
            element.box
            for element in elements
            if element.value and self.book.is_secret_field(element.name) and not element.options
        ]
        self.secret_boxes = parser.secret_boxes + fields

        return elements

    @staticmethod
    def _generate_key(elements: list[PageElement]) -> list[tuple[str, str, str]]:
        """
        Generate what tells one state of a page from another.
        """
        return [(element.role, element.name, element.value) for element in elements]

    async def wait_suggestions(self):
        """
        Wait until a site has answered to a typed text.
        """
        # Sites ask for suggestions 300-500 ms after the last key.
        await asyncio.sleep(self.suggestion_pause_s)
        if self._is_loading():
            await self.settle()

    async def settle(self) -> list[PageElement]:
        """
        Wait until the page stops to change and return its elements.
        """
        deadline: float = monotonic() + self.settle_timeout_s
        elements: list[PageElement] = []
        while not self.dialog:
            previous: list[PageElement] = elements
            elements = await self.read_elements()
            is_same: bool = self._generate_key(elements) == self._generate_key(previous)
            is_still: bool = bool(elements) and is_same and not self._is_loading()
            if is_still or monotonic() > deadline:
                break

            await asyncio.sleep(self.settle_interval_s)

        return elements

    def _hide_value(self, element: PageElement) -> str:
        """
        Return what a field holds without a password that a person has typed.
        """
        is_secret: bool = self.book.is_secret_field(element.name) and not element.options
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
        line: str = element.role
        if element.number is not None:
            line = f'[{element.number}] {line}'
        if element.name:
            line += f' "{element.name}"'
        value: str = self._hide_value(element)
        if value:
            line += f' = "{value}"'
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

    def _generate_text(self, elements: list[PageElement], height: float) -> str:
        """
        Generate the lines of a page: what is on the screen, above and below it.
        """
        above: list[str] = []
        screen: list[str] = []
        below: list[str] = []
        for element in elements:
            x, y, width, box_height = element.box
            # Sites keep texts for screen readers far to the left: x = -9988.
            if x + width <= 0 or box_height <= 1:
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
        Return the open tabs in a line when there are several.
        """
        pages: list[Page] = self.context.pages
        if len(pages) < 2:
            return ''

        titles: list[str] = [
            f'{number} {self.book.hide(page.url)[:80]}{" (this one)" if page is self.page else ""}'
            for number, page in enumerate(pages, 1)
        ]

        return f'Tabs: {"; ".join(titles)}\n'

    async def _take_picture(self, session: CDPSession) -> PagePicture:
        """
        Take a screenshot over CDP: page.screenshot() changes the styles of the fields for a moment.
        """
        metrics: dict = await session.send('Page.getLayoutMetrics')
        answer: dict = await session.send('Page.captureScreenshot', {'format': 'png'})
        viewport: dict = metrics['cssVisualViewport']

        return PagePicture(
            screenshot=base64.b64decode(answer['data']),
            width=viewport['clientWidth'],
            height=viewport['clientHeight'],
        )

    @staticmethod
    def _mark_picture(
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
            if element.number is not None and element.role == 'icon'
        ]
        for icon in icons:
            others: list[Box] = [other.box for other in icons if other is not icon]
            picture.add_number(element=icon, others=others)

    async def read(self) -> tuple[PageView, PagePicture | None]:
        """
        Wait until the page is still and return its lines and its picture.
        """
        elements: list[PageElement] = await self.settle()
        page: Page = await self.get_page()
        if self.dialog:
            text: str = f'The page shows a {self.dialog.type} window: {self.dialog.message}'
            return PageView(url=page.url, text=text, elements=[]), None

        if page.url == 'about:blank' and not elements:
            return PageView(url=page.url, text='An empty tab', elements=[]), None

        if page.url == ERROR_PAGE_URL:
            text = 'The page did not open. Try http:// or another address, or ask the person.'
            return PageView(url=page.url, text=text, elements=[]), None

        secret_boxes: list[Box] = self.secret_boxes
        session: CDPSession = await self.context.new_cdp_session(page)
        try:
            picture: PagePicture = await self._take_picture(session)

        finally:
            await session.detach()

        # A page can show a password between its lines and its picture.
        await self.read_elements()
        self._mark_picture(
            picture=picture,
            elements=elements,
            secret_boxes=secret_boxes + self.secret_boxes,
        )
        height: float = picture.size[1] / picture.scale
        text = self._generate_text(elements=elements, height=height)
        view: PageView = PageView(
            url=page.url,
            text=f'{self._list_tabs()}Address: {page.url}\n{text}',
            elements=elements,
        )

        return view, picture
