import asyncio
import re
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from time import monotonic
from typing import NamedTuple
from urllib.parse import SplitResult, urlsplit

from patchright.async_api import BrowserContext, Dialog, Page

from antidetect.ai.actions import (
    ACTION_ERRORS,
    ActionError,
    ActionRunner,
    describe_error,
)
from antidetect.ai.api_structures import (
    DoneSteps,
    OpenPage,
    PageStep,
    PageText,
    StepKind,
    StepOutcome,
)
from antidetect.ai.constants import (
    CHANGED_LINES_TEXT,
    CONTROL_ROLES,
    FORM_ROLES,
    OWN_WINDOW_TEXT,
    PLACE_TITLES,
    SAME_LINES_TEXT,
    URL_LENGTH,
)
from antidetect.ai.made_up import MadeUpBook
from antidetect.ai.origin_check import OriginCheck
from antidetect.ai.page_reader import PageReader
from antidetect.ai.picture import PagePicture
from antidetect.ai.secret_guard import SecretGuard
from antidetect.ai.structures import (
    ActionKind,
    AgentAction,
    PageElement,
    PageView,
)
from antidetect.ai.value_book import ValueBook
from antidetect.browser import ChromeSetup
from antidetect.constants import LOCAL_HOSTS
from antidetect.humanize import attach_humanize
from antidetect.launcher import BrowserSession
from antidetect.structures import BrowserKind

TAB_STEPS: frozenset[StepKind] = frozenset({
    StepKind.TAB,
    StepKind.NEW_TAB,
    StepKind.CLOSE_TAB,
})
# Workaround for a tab with the window of the app: these lead away from it.
LEAVING_STEPS: frozenset[StepKind] = TAB_STEPS | {StepKind.OPEN, StepKind.BACK}


class Target(NamedTuple):
    """
    Element for a step with the page that it was found on.
    """
    element: PageElement
    view: PageView


class StepRunner(ActionRunner):
    """
    Hands of a program outside, what its steps name counts as given by its person.
    """

    def __init__(self, reader: PageReader, app_port: int):
        super().__init__(
            task_text='',
            reader=reader,
            guard=SecretGuard(
                book=reader.book,
                find_trusted_hosts=list,
                on_trust=lambda host, question: None,
            ),
            phone=None,
            ask_person=self._refuse,
            find_given_text=self.get_given_text,
        )
        self.app_port: int = app_port
        self.load_timeout_ms = 30000.0

    @staticmethod
    async def _refuse(question: str, answers: tuple[str, ...]) -> str:
        """
        Refuse what only the person can allow.
        """
        raise ActionError(f'{question} Your person has to say it, then name it in the step')

    def get_given_text(self) -> str:
        """
        Return the texts of the steps.
        """
        return self.task_text

    def start_batch(self, page_url: str, steps: list[PageStep]):
        """
        Take the texts of new steps and forget the words of the pages before.
        """
        self.task_text = '\n'.join((page_url, *(step.text for step in steps)))
        self.origin = OriginCheck(
            book=self.book,
            find_given_text=self.get_given_text,
        )
        self.made_up = MadeUpBook(self.origin)

    def is_own_window(self, url: str) -> bool:
        """
        Check if an address is the window of this app, which shows proxies and keys.
        """
        try:
            parts: SplitResult = urlsplit(url)
            return (
                parts.hostname in LOCAL_HOSTS
                and (parts.port or 80) == self.app_port
            )

        except ValueError:
            return False

    def _check_names(self, action: AgentAction, view: PageView):
        """
        Take braces as a part of the text: '{"size": 3}'.
        """

    async def _open(self, page: Page, action: AgentAction) -> str:
        """
        Open an address, but not the window of the app.
        """
        url: str = self._generate_address(
            text=action.text.strip(),
            page_url=page.url,
        )
        if self.is_own_window(url):
            raise ActionError(OWN_WINDOW_TEXT)

        return await super()._open(page=page, action=action)


class StableReader(PageReader):
    """
    Reader that leaves an element its number until it is gone.
    """

    def __init__(self, context: BrowserContext, page: Page, book: ValueBook):
        super().__init__(
            context=context,
            page=page,
            book=book,
        )
        self.numbered_url: str = ''
        self.number_by_ref: dict[str, int] = {}

    async def settle(self) -> list[PageElement]:
        """
        Return the elements of the page, the ones of before with their numbers of before.
        """
        elements: list[PageElement] = await super().settle()
        if self.page.url != self.numbered_url:
            self.numbered_url = self.page.url
            self.number_by_ref = {}
        used_numbers: set[int] = set(self.number_by_ref.values())
        next_number: int = max(used_numbers, default=0) + 1
        for element in elements:
            if element.number is None or element.ref in self.number_by_ref:
                continue

            number: int = element.number if not used_numbers else next_number
            self.number_by_ref[element.ref] = number
            next_number = number + 1

        return [
            element
            if element.number is None
            else element._replace(number=self.number_by_ref[element.ref])
            for element in elements
        ]


class PageDesk:
    """
    Tabs of an open profile for a program outside.
    """

    def __init__(self, session: BrowserSession, app_port: int):
        self.session: BrowserSession = session
        self.app_port: int = app_port
        self.lock: asyncio.Lock = asyncio.Lock()
        self.reader: StableReader | None = None
        self.runner: StepRunner | None = None
        self.view: PageView | None = None
        self.picture: PagePicture | None = None
        self.shown_text: str = ''
        self.max_batch_s: float = 40.0
        self.max_search_s: float = 5.0
        self.search_interval_s: float = 0.5
        self.near_line_count: int = 2

    def _forget_dialog(self, dialog: Dialog):
        """
        Forget a window of the page that the person has closed.
        """
        if self.reader.dialog is dialog:
            self.reader.dialog = None

    async def _open_reader(self):
        """
        Take over the newest tab of the browser with the hand of the profile.
        """
        session: BrowserSession = self.session
        attach_humanize(
            context=session.context,
            setting=True,
            os=ChromeSetup.determine_platform(session.profile).value,
            seed=session.profile.seed,
            languages=[
                session.plan.display_language or 'en-US',
                *session.plan.languages,
            ],
            is_abs=session.profile.browser is BrowserKind.ABS,
        )
        pages: list[Page] = session.context.pages
        reader: StableReader = StableReader(
            context=session.context,
            page=pages[-1] if pages else await session.context.new_page(),
            book=ValueBook({}),
        )
        # Nobody sees the window of Chrome in Xvfb.
        reader.mouse.is_shown = not (session.plan.headless or session.display)
        self.reader = reader
        self.runner = StepRunner(reader=reader, app_port=self.app_port)
        session.context.on('dialogclosed', self._forget_dialog)

    @asynccontextmanager
    async def _work(self) -> AsyncIterator[None]:
        """
        Work in all tabs of the browser, one program at a time, and leave them to the person.
        """
        async with self.lock:
            if not self.reader:
                await self._open_reader()
            self.reader.own_pages = self.session.context.pages
            self.reader.attach()
            try:
                yield

            finally:
                self.reader.detach()
                await self.reader.mouse.leave()

    async def _look(self):
        """
        Read the page that the next steps go by.
        """
        self.view, self.picture = await self.reader.read()
        if self.runner.is_own_window(self.view.url):
            self.view = self.view._replace(text=OWN_WINDOW_TEXT, elements=[])
            self.picture = None

    @staticmethod
    def _subtract(lines: list[str], known_lines: list[str]) -> list[str]:
        """
        Return the lines that are not among the known ones, each of these counts once.
        """
        count_by_line: Counter[str] = Counter(known_lines)
        left_lines: list[str] = []
        for line in lines:
            if count_by_line[line]:
                count_by_line[line] -= 1
            else:
                left_lines.append(line)

        return left_lines

    def _is_there(self, line: str) -> bool:
        """
        Check if the page still has what a line shows, maybe with another state or further below.
        """
        number: re.Match[str] | None = re.match(r'\[(\d+)\] ', line)
        if number:
            return int(number.group(1)) in self.view.element_by_number

        return any(f'text "{element.name}"' == line for element in self.view.elements)

    def _generate_page(self, changes_only: bool) -> OpenPage:
        """
        Generate the answer with the page, on request without the lines that were there before.
        """
        lines: list[str] = self.view.text.splitlines()
        address: str = f'Address: {self.view.url}'
        whole_page: OpenPage = OpenPage(
            url=self.view.url,
            text=self.view.text,
            is_changes_only=False,
        )
        if address not in lines:
            # A window of the browser stands before the page: 'The page shows a confirm window'.
            return whole_page

        old_lines: list[str] = self.shown_text.splitlines()
        self.shown_text = self.view.text
        new_lines: list[str] = [
            line
            for line in self._subtract(lines=lines, known_lines=old_lines)
            if not line.startswith(PLACE_TITLES)
        ]
        gone_lines: list[str] = [
            line
            for line in self._subtract(lines=old_lines, known_lines=lines)
            if not line.startswith(PLACE_TITLES) and not self._is_there(line)
        ]
        is_short: bool = 2 * (len(new_lines) + len(gone_lines)) < len(lines)
        if not changes_only or address not in old_lines or not is_short:
            return whole_page

        shown_lines: list[str] = [
            address,
            CHANGED_LINES_TEXT if new_lines or gone_lines else SAME_LINES_TEXT,
            *new_lines,
            *(f'gone: {line}' for line in gone_lines),
        ]

        return OpenPage(
            url=self.view.url,
            text='\n'.join(shown_lines),
            is_changes_only=True,
        )

    @staticmethod
    def _find_named(
        words: str,
        elements: list[PageElement],
        is_typing: bool,
    ) -> list[PageElement]:
        """
        Return the elements with a name, else those with these words in it or in the label beside.
        """
        name: str = ' '.join(words.split()).casefold()
        candidates: list[PageElement] = [
            element
            for element in elements
            if element.number is not None
        ]
        fields: list[PageElement] = [
            element
            for element in candidates
            if element.role in FORM_ROLES
        ]
        if is_typing and fields:
            candidates = fields
        exact: list[PageElement] = [
            element
            for element in candidates
            if name in (element.name.casefold(), element.placeholder.casefold())
        ]
        partial: list[PageElement] = [
            element
            for element in candidates
            if name in element.name.casefold()
        ]
        # A table of a login form: 'cell "username:"' and beside it a textbox without a name.
        beside: list[PageElement] = [
            element
            for element in fields
            if name in element.nearby.casefold()
        ]
        found: list[PageElement] = exact or partial or beside
        controls: list[PageElement] = [
            element
            for element in found
            if element.role in CONTROL_ROLES
        ]

        return controls or found

    async def _find_target(self, words: str, is_typing: bool) -> Target:
        """
        Find an element by its name on the page as it is now, a slow site gets some seconds.
        """
        deadline: float = monotonic() + self.max_search_s
        while True:
            elements: list[PageElement] = await self.reader.settle()
            found: list[PageElement] = self._find_named(
                words=words,
                elements=elements,
                is_typing=is_typing,
            )
            if found or monotonic() >= deadline:
                break

            await asyncio.sleep(self.search_interval_s)
        if not found:
            raise ActionError(f'the page has nothing with the name "{words}"')

        if len(found) > 1:
            numbers: str = ', '.join(f'[{element.number}]' for element in found[:10])
            raise ActionError(f'the page has {len(found)} of "{words}", name the number: {numbers}')

        page: Page = await self.reader.get_page()

        return Target(
            element=found[0],
            view=PageView(url=page.url, text='', elements=elements),
        )

    async def _act(self, step: PageStep, target: Target) -> str:
        """
        Do a step on an element, a text goes once more into a field that the page draws again.
        """
        action: AgentAction = AgentAction(
            do=ActionKind(step.do),
            on=target.element.number,
            text=step.text,
        )
        try:
            return await self.runner.run(action=action, view=target.view)

        except ACTION_ERRORS as error:
            if step.do is not StepKind.TYPE or not target.element.name:
                raise

            # Wikipedia: 'searchbox "Search Wikipedia"' becomes a new 'combobox' at the first click.
            try:
                redrawn: Target = await self._find_target(
                    words=target.element.name,
                    is_typing=True,
                )

            except ActionError:
                raise error from None

            if redrawn.element.ref == target.element.ref:
                raise

        return await self.runner.run(
            action=action.model_copy(update={'on': redrawn.element.number}),
            view=redrawn.view,
        )

    async def _change_tabs(self, step: PageStep) -> str:
        """
        Open or close a tab.
        """
        if step.do is StepKind.CLOSE_TAB:
            if len(self.reader.list_pages()) < 2:
                raise ActionError('it is the last tab: stop the profile to close its browser')

            page: Page = await self.reader.get_page()
            await page.close()

            return 'ok'

        page = await self.session.context.new_page()
        self.reader.take(page)
        if not step.text:
            return 'ok'

        return await self.runner.run(
            action=AgentAction(do=ActionKind.OPEN, text=step.text),
            view=PageView(url=page.url, text='', elements=[]),
        )

    async def _do(self, step: PageStep) -> str:
        """
        Do one step and return its outcome.
        """
        page: Page = await self.reader.get_page()
        if self.runner.is_own_window(page.url) and step.do not in LEAVING_STEPS:
            raise ActionError(OWN_WINDOW_TEXT)

        if step.do in (StepKind.NEW_TAB, StepKind.CLOSE_TAB):
            return await self._change_tabs(step)

        if isinstance(step.on, str):
            target: Target = await self._find_target(
                words=step.on,
                is_typing=step.do is StepKind.TYPE,
            )
            return await self._act(step=step, target=target)

        view: PageView = self.view or PageView(url=page.url, text='', elements=[])
        element: PageElement | None = view.element_by_number.get(step.on)
        if element and step.do is not StepKind.TAB:
            return await self._act(
                step=step,
                target=Target(element=element, view=view),
            )

        return await self.runner.run(
            action=AgentAction(
                do=ActionKind(step.do),
                on=step.on,
                x=step.x,
                y=step.y,
                text=step.text,
            ),
            view=view,
        )

    def _describe(self, step: PageStep) -> str:
        """
        Return a step in words, without a typed text: 'type textbox "Name"'.
        """
        if step.do in (StepKind.NEW_TAB, StepKind.CLOSE_TAB):
            return f'{step.do.value.replace("_", " ")} {step.text}'.strip()

        is_named: bool = isinstance(step.on, str)
        words: str = self.runner.describe(
            action=AgentAction(
                do=ActionKind(step.do),
                on=None if is_named else step.on,
                x=step.x,
                y=step.y,
                text='' if step.do is StepKind.TYPE else step.text,
            ),
            view=self.view or PageView(url='', text='', elements=[]),
        )

        return f'{words} on "{step.on}"' if is_named else words

    async def _find_obstacle(
        self,
        step: PageStep,
        last_step: PageStep,
    ) -> str | None:
        """
        Return why a step must not run after the one before it.
        """
        if isinstance(step.on, int) and step.do is not StepKind.TAB:
            if last_step.do in LEAVING_STEPS:
                return 'the page has changed, its numbers are new'

            return await self.runner.find_change(
                action=AgentAction(do=ActionKind(step.do), on=step.on),
                last_action=AgentAction(
                    do=ActionKind(last_step.do),
                    on=last_step.on if isinstance(last_step.on, int) else None,
                    text=last_step.text,
                ),
                view=self.view,
            )

        await self.reader.watch.wait_answer()
        if self.reader.dialog and step.do is not StepKind.DIALOG:
            return f'the browser shows a window: {self.reader.describe_window()}'

        return None

    async def _run_steps(
        self,
        steps: list[PageStep],
    ) -> tuple[list[StepOutcome], str | None]:
        """
        Run the steps until one fails or the page is another one, return why the rest did not run.
        """
        outcomes: list[StepOutcome] = []
        started_at: float = monotonic()
        for index, step in enumerate(steps):
            obstacle: str | None = None
            if index and not outcomes[-1].is_done:
                obstacle = 'the one before did not work'
            elif index and monotonic() - started_at > self.max_batch_s:
                obstacle = f'this has taken {self.max_batch_s:g} seconds, send them again'
            elif index:
                obstacle = await self._find_obstacle(
                    step=step,
                    last_step=steps[index - 1],
                )
            if obstacle:
                left_count: int = len(steps) - index
                noun: str = 'step' if left_count == 1 else 'steps'

                return outcomes, f'{left_count} {noun} did not run: {obstacle}'

            words: str = self._describe(step)
            try:
                outcome: str = await self._do(step)
                is_done: bool = True

            except ACTION_ERRORS as error:
                outcome = f'did not work: {describe_error(error)[:600]}'
                is_done = False
            outcomes.append(StepOutcome(
                step=words,
                outcome=outcome,
                is_done=is_done,
            ))

        return outcomes, None

    async def do_steps(
        self,
        steps: list[PageStep],
        changes_only: bool,
    ) -> DoneSteps:
        """
        Do steps on the page and return their outcomes with the page after them.
        """
        async with self._work():
            page: Page = await self.reader.get_page()
            self.runner.start_batch(page_url=page.url, steps=steps)
            await self.reader.mouse.follow(page)
            outcomes, left_out = await self._run_steps(steps)
            await self._look()

            return DoneSteps(
                steps=outcomes,
                left_out=left_out,
                page=self._generate_page(changes_only),
            )

    async def read(self, changes_only: bool) -> OpenPage:
        """
        Return the page as it is now.
        """
        async with self._work():
            await self._look()

            return self._generate_page(changes_only)

    def _generate_line(self, element: PageElement, has_links: bool) -> str:
        """
        Generate the words of an element: '# Lamps', 'Desk lamp </item/3>'.
        """
        if element.role in FORM_ROLES:
            return self.reader.describe_field(element)

        if element.role == 'heading':
            return f'# {element.name}'

        if has_links and element.url:
            return f'{element.name} <{element.url[:URL_LENGTH]}>'

        return element.name

    def _pick_lines(self, lines: list[str], words: str) -> list[str]:
        """
        Return the lines with the words and their neighbours, '…' between two places.
        """
        shown_indexes: set[int] = set()
        for index, line in enumerate(lines):
            if words.casefold() in line.casefold():
                shown_indexes.update(range(
                    max(index - self.near_line_count, 0),
                    min(index + self.near_line_count + 1, len(lines)),
                ))
        picked: list[str] = []
        last_index: int = -1
        for index in sorted(shown_indexes):
            if picked and index != last_index + 1:
                picked.append('…')
            picked.append(lines[index])
            last_index = index

        return picked

    async def read_text(
        self,
        words: str,
        has_links: bool,
        offset: int,
        limit: int,
    ) -> PageText:
        """
        Return the words of the whole page, or only the places with some words.
        """
        async with self._work():
            elements: list[PageElement] = await self.reader.settle()
            page: Page = await self.reader.get_page()
            if self.runner.is_own_window(page.url):
                return PageText(
                    url=page.url,
                    text=OWN_WINDOW_TEXT,
                    length=len(OWN_WINDOW_TEXT),
                    next_offset=None,
                )

            lines: list[str] = [
                self._generate_line(element=element, has_links=has_links)
                for element in elements
            ]
        if words:
            lines = self._pick_lines(lines=lines, words=words)
        text: str = '\n'.join(line for line in lines if line)
        end: int = offset + limit

        return PageText(
            url=page.url,
            text=text[offset:end],
            length=len(text),
            next_offset=end if end < len(text) else None,
        )

    async def get_picture(self, number: int | None) -> bytes:
        """
        Return the screenshot of the page that was read last, or one element of it in full size.
        """
        if not self.view:
            await self.read(changes_only=False)
        if number is None and self.picture:
            return self.picture.generate_page(self.reader.mouse.trail)

        return self.runner.cut_place(
            action=AgentAction(do=ActionKind.LOOK, on=number),
            view=self.view,
            picture=self.picture,
        )
