import asyncio
import re
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from difflib import get_close_matches
from pathlib import Path
from time import monotonic
from typing import NamedTuple
from urllib.parse import SplitResult, urlsplit

from loguru import logger
from patchright.async_api import (
    BrowserContext,
    CDPSession,
    Dialog,
    Download,
    Error as PlaywrightError,
    Page,
    TimeoutError as PlaywrightTimeoutError,
)

from antidetect.ai.actions import (
    ACTION_ERRORS,
    ActionError,
    ActionRunner,
    describe_error,
)
from antidetect.ai.api_structures import (
    DoneSteps,
    OpenPage,
    PageDetail,
    PageStep,
    PageText,
    StepKind,
    StepOutcome,
    StepRefusal,
)
from antidetect.ai.constants import (
    CONTROL_ROLES,
    FORM_ROLES,
    NETWORK_WINDOW_TEXT,
    OWN_WINDOW_TEXT,
    SILENT_SITE_TEXT,
    URL_LENGTH,
)
from antidetect.ai.handover import HandedOverError, Handover, HandoverBook
from antidetect.ai.made_up import MadeUpBook
from antidetect.ai.origin_check import OriginCheck
from antidetect.ai.page_digest import PageDigest
from antidetect.ai.page_reader import PageReader
from antidetect.ai.picture import PagePicture
from antidetect.ai.secret_guard import SecretGuard
from antidetect.ai.site_files import SiteFiles, StepError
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
from antidetect.network import NetworkCatalog
from antidetect.store import Store
from antidetect.structures import BrowserKind

TAB_STEPS: frozenset[StepKind] = frozenset({
    StepKind.TAB,
    StepKind.NEW_TAB,
    StepKind.CLOSE_TAB,
})
# Workaround for a tab with the window of the app: these lead away from it.
LEAVING_STEPS: frozenset[StepKind] = TAB_STEPS | {
    StepKind.OPEN,
    StepKind.BACK,
}
PRESSING_STEPS: frozenset[StepKind] = frozenset({
    StepKind.CLICK,
    StepKind.PRESS,
})
OWN_STEPS: frozenset[StepKind] = frozenset({
    StepKind.NEW_TAB,
    StepKind.CLOSE_TAB,
    StepKind.WAIT_FOR,
    StepKind.WAIT_GONE,
    StepKind.ASK_PERSON,
})
FIELD_LINE_PATTERN: str = rf'\[\d+\] (?:{"|".join(sorted(FORM_ROLES))})\b'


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

    def __init__(self, reader: PageReader, app_port: int, files: SiteFiles):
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
        self.files: SiteFiles = files
        self.load_timeout_ms = 20000.0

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

    def find_closed_text(self, url: str) -> str | None:
        """
        Return why a program outside does not see an address, None for an open one.
        """
        if self.is_own_window(url):
            return OWN_WINDOW_TEXT

        host: str = urlsplit(url).hostname or ''
        is_open: bool = (
            self.files.store.settings.agents_open_network
            or host in LOCAL_HOSTS
            or host.endswith('.localhost')
            or not self._is_site(url)
            or not NetworkCatalog.is_local_host(host)
        )

        return None if is_open else NETWORK_WINDOW_TEXT

    def is_open_address(self, url: str) -> bool:
        """
        Check if a step may open an address.
        """
        return self.find_closed_text(url) is None

    def _check_names(self, action: AgentAction, view: PageView):
        """
        Take braces as a part of the text: '{"size": 3}'.
        """

    async def _open(self, page: Page, action: AgentAction) -> str:
        """
        Open an address, but not the window of the app and the network of the person.
        """
        url: str = self._generate_address(
            text=action.text.strip(),
            page_url=page.url,
        )
        closed_text: str | None = self.find_closed_text(url)
        if closed_text:
            raise StepError(code=StepRefusal.ADDRESS_CLOSED, text=closed_text)

        try:
            return await super()._open(page=page, action=action)

        except PlaywrightTimeoutError as error:
            # Trap: a tab that still loads answers nobody, 'The tab does not answer'.
            await self.reader.stop_loading(page)
            raise StepError(
                code=StepRefusal.SITE_SILENT,
                text=SILENT_SITE_TEXT,
            ) from error

    async def _upload(self, page: Page, action: AgentAction, view: PageView):
        """
        Give a site a file from the folders that the person has opened to agents.
        """
        path: Path = self.files.find_file(action.text)
        self.task_text += f'\n{path}'
        await super()._upload(
            page=page,
            action=action.model_copy(update={'text': str(path)}),
            view=view,
        )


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
        self.is_site_silent: bool = False
        self.site_wait_s: float = 20.0
        self.stop_timeout_s: float = 5.0
        self.dialog_interval_s: float = 0.2

    async def stop_loading(self, page: Page):
        """
        Stop a tab that waits for a silent site, its page of before stays.
        """
        session: CDPSession = await self.context.new_cdp_session(page)
        try:
            async with asyncio.timeout(self.stop_timeout_s):
                await session.send('Page.stopLoading')

        except TimeoutError:
            logger.warning('A tab still loads', url=page.url)

        finally:
            await self._leave(session)

    async def _is_answering(self, page: Page, wait_s: float) -> bool:
        """
        Check if a tab answers in some time, one with a window of the site needs no answer.
        """
        # Chrome keeps every command for a tab until the site that it goes to has answered.
        session: CDPSession = await self.context.new_cdp_session(page)
        question: asyncio.Task[dict] = asyncio.create_task(
            session.send('Page.getLayoutMetrics'),
        )
        deadline: float = monotonic() + wait_s
        try:
            while not (question.done() or self.dialog) and monotonic() < deadline:
                await asyncio.wait({question}, timeout=self.dialog_interval_s)

            return question.done() or self.dialog is not None

        finally:
            question.cancel()
            await asyncio.gather(question, return_exceptions=True)
            await self._leave(session)

    async def wait_site(self, waited_s: float = 0.0):
        """
        Wait for the site that a step leads to, after some time the page of before comes back.
        """
        page: Page = await self.get_page()
        is_answering: bool = await self._is_answering(
            page=page,
            wait_s=max(self.site_wait_s - waited_s, 1.0),
        )
        if is_answering:
            return

        await self.stop_loading(page)
        self.is_site_silent = True
        if not await self._is_answering(page=page, wait_s=self.stop_timeout_s):
            raise PlaywrightError(
                'The tab does not answer, a script of the page hangs or it has crashed. Open the '
                'address again, or stop the profile and start it',
            )

    async def read_elements(self) -> list[PageElement]:
        """
        Return the controls and texts of the page once its site has answered.
        """
        await self.wait_site()

        return await super().read_elements()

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

    def __init__(
        self,
        session: BrowserSession,
        app_port: int,
        store: Store,
        handovers: HandoverBook,
    ):
        self.session: BrowserSession = session
        self.app_port: int = app_port
        self.files: SiteFiles = SiteFiles(
            store=store,
            profile_name=session.profile.name,
        )
        self.handovers: HandoverBook = handovers
        self.lock: asyncio.Lock = asyncio.Lock()
        self.reader: StableReader | None = None
        self.runner: StepRunner | None = None
        self.view: PageView | None = None
        self.picture: PagePicture | None = None
        self.shown_text: str = ''
        self.known_url: str = ''
        self.max_batch_s: float = 30.0
        self.max_wait_s: float = 20.0
        self.max_answer_s: float = 2.0
        self.max_search_s: float = 5.0
        self.search_interval_s: float = 0.5
        self.near_line_count: int = 1

    def _forget_dialog(self, dialog: Dialog):
        """
        Forget a window of the page that the person has closed.
        """
        if self.reader.dialog is dialog:
            self.reader.dialog = None

    def _receive(self, download: Download):
        """
        Take a file that a site gives during the steps.
        """
        self.files.receive(download)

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
        self.runner = StepRunner(
            reader=reader,
            app_port=self.app_port,
            files=self.files,
        )
        session.context.on('dialogclosed', self._forget_dialog)

    @asynccontextmanager
    async def _work(self) -> AsyncIterator[None]:
        """
        Work in all tabs of the browser, one program at a time, and leave them to the person.
        """
        async with self.lock:
            handover: Handover | None = self.handovers.handover_by_profile.get(
                self.session.profile.profile_id,
            )
            if handover:
                raise HandedOverError(handover)

            if not self.reader:
                await self._open_reader()
            self.reader.own_pages = self.session.context.pages
            self.reader.attach()
            self.session.context.on('download', self._receive)
            try:
                yield

            finally:
                self.session.context.remove_listener('download', self._receive)
                self.reader.detach()
                await self.reader.mouse.leave()

    async def _look(self):
        """
        Read the page that the next steps go by.
        """
        self.view, self.picture = await self.reader.read()
        closed_text: str | None = self.runner.find_closed_text(self.view.url)
        if closed_text:
            self.view = self.view._replace(text=closed_text, elements=[])
            self.picture = None

    def _generate_page(self, detail: PageDetail) -> OpenPage:
        """
        Generate the answer with as much of the page as a program wants.
        """
        url: str = self.view.url
        if detail is PageDetail.NONE:
            # Trap: '[7]' of the page before would press the seventh thing of this one.
            if url != self.known_url:
                self.view = self.view._replace(elements=[])

            return OpenPage(url=url, text='', is_changes_only=False)

        digest: PageDigest = PageDigest(self.view)
        changes: str | None = None
        if detail is PageDetail.CHANGES:
            changes = digest.find_changes(self.shown_text)
        self.known_url = url
        # A window of the browser stands before the page: 'The page shows a confirm window'.
        if digest.address in digest.lines:
            self.shown_text = digest.text
        text: str = digest.text
        if detail is PageDetail.WHOLE:
            text = self.view.text

        return OpenPage(
            url=url,
            text=text if changes is None else changes,
            is_changes_only=changes is not None,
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

    def _find_titled(
        self,
        words: str,
        elements: list[PageElement],
    ) -> list[PageElement]:
        """
        Return the elements that somebody names as the page shows them: 'button "Log in"'.
        """
        titled: re.Match[str] | None = re.fullmatch(
            r'(?:\[\d+\] )?([a-z]+) "?(.+?)"?',
            words.strip(),
        )
        if not titled:
            return []

        role, name = titled.groups()

        return self._find_named(
            words=name,
            elements=[element for element in elements if element.role == role],
            is_typing=False,
        )

    @staticmethod
    def _describe_alike(words: str, elements: list[PageElement]) -> str:
        """
        Return the elements with a name like the wanted one: '. It has: [2] button "Log in"'.
        """
        element_by_name: dict[str, PageElement] = {
            element.name.casefold(): element
            for element in elements
            if element.number is not None and element.name
        }
        names: list[str] = get_close_matches(
            words.casefold(),
            element_by_name,
            n=3,
        )
        if not names:
            return ''

        titles: str = ', '.join(
            f'[{element_by_name[name].number}] {element_by_name[name].title}'
            for name in names
        )

        return f'. It has: {titles}'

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
            ) or self._find_titled(words=words, elements=elements)
            if found or monotonic() >= deadline:
                break

            await asyncio.sleep(self.search_interval_s)
        if not found:
            raise ActionError(
                f'the page has nothing with the name "{words}"'
                f'{self._describe_alike(words=words, elements=elements)}',
            )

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

        old_page: Page = await self.reader.get_page()
        page = await self.session.context.new_page()
        self.reader.take(page)
        if not step.text:
            return 'ok'

        try:
            return await self.runner.run(
                action=AgentAction(do=ActionKind.OPEN, text=step.text),
                view=PageView(url=page.url, text='', elements=[]),
            )

        except ACTION_ERRORS:
            await page.close()
            self.reader.take(old_page)
            raise

    async def _is_there(self, step: PageStep) -> bool:
        """
        Check if the page has the words or the element that a step waits for.
        """
        elements: list[PageElement] = await self.reader.settle()
        page: Page = await self.reader.get_page()
        if isinstance(step.on, int):
            return page.url == self.view.url and any(
                element.number == step.on
                for element in elements
            )

        words: str = (step.text or step.on).casefold()
        if '/' in words and words in page.url.casefold():
            return True

        return any(
            words in f'{element.name}\n{element.value}'.casefold()
            for element in elements
        )

    async def _wait(self, step: PageStep) -> str:
        """
        Wait until the page has something, or has it no more.
        """
        what: str | int | None = step.text or step.on
        if not what or (isinstance(step.on, int) and not self.view):
            raise ActionError('say in text what to wait for')

        is_wanted: bool = step.do is StepKind.WAIT_FOR
        deadline: float = monotonic() + self.max_wait_s
        while await self._is_there(step) is not is_wanted:
            if monotonic() >= deadline:
                state: str = 'has no' if is_wanted else 'still has'
                raise ActionError(
                    f'after {self.max_wait_s:g} seconds the page {state} "{what}"',
                )

            await asyncio.sleep(self.search_interval_s)

        return 'ok'

    def _ask_person(self, step: PageStep) -> str:
        """
        Give the page to the person with what to do there.
        """
        if self.session.plan.headless or self.session.display:
            raise ActionError(
                'nobody sees a browser without a window: stop the profile, start it with a '
                'window and ask then',
            )

        if not step.text:
            raise ActionError('say in text what the person has to do')

        self.handovers.ask(
            profile_id=self.session.profile.profile_id,
            profile_name=self.session.profile.name,
            text=step.text[:300],
        )

        return 'the person has the page now, read it to wait for them'

    async def _do(self, step: PageStep) -> str:
        """
        Do one step and return its outcome.
        """
        page: Page = await self.reader.get_page()
        closed_text: str | None = self.runner.find_closed_text(page.url)
        if closed_text and step.do not in LEAVING_STEPS:
            raise StepError(code=StepRefusal.ADDRESS_CLOSED, text=closed_text)

        if step.do in (StepKind.NEW_TAB, StepKind.CLOSE_TAB):
            return await self._change_tabs(step)

        if step.do in (StepKind.WAIT_FOR, StepKind.WAIT_GONE):
            return await self._wait(step)

        if step.do is StepKind.ASK_PERSON:
            return self._ask_person(step)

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
        if step.do in OWN_STEPS:
            title: str = step.do.value.replace('_', ' ')
            return f'{title} {step.text or step.on or ""}'.strip()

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

    @staticmethod
    def _determine_kind(step: PageStep) -> ActionKind:
        """
        Return the action of AI automation that touches a page like a step.
        """
        if step.do in OWN_STEPS:
            return ActionKind.WAIT

        return ActionKind(step.do)

    async def _find_obstacle(
        self,
        step: PageStep,
        last_step: PageStep,
    ) -> str | None:
        """
        Return why a step must not run after the one before it.
        """
        if last_step.do is StepKind.ASK_PERSON:
            return 'the person has the page now'

        if isinstance(step.on, int) and step.do is not StepKind.TAB:
            if last_step.do in LEAVING_STEPS:
                return 'the page has changed, its numbers are new'

            change: str | None = await self.runner.find_change(
                action=AgentAction(do=self._determine_kind(step), on=step.on),
                last_action=AgentAction(
                    do=self._determine_kind(last_step),
                    on=last_step.on if isinstance(last_step.on, int) else None,
                    text=last_step.text,
                ),
                view=self.view,
            )

            return SILENT_SITE_TEXT if self.reader.is_site_silent else change

        started_at: float = monotonic()
        await self.reader.watch.wait_answer()
        await self.reader.wait_site(waited_s=monotonic() - started_at)
        if self.reader.is_site_silent:
            return SILENT_SITE_TEXT

        if self.reader.dialog and step.do is not StepKind.DIALOG:
            return f'the browser shows a window: {self.reader.describe_window()}'

        return None

    async def _run_steps(
        self,
        steps: list[PageStep],
        is_cancelled: Callable[[], bool] | None,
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
            elif index and is_cancelled and is_cancelled():
                obstacle = 'they were cancelled'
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
            refusal: StepRefusal | None = None
            try:
                outcome: str = await self._do(step)
                is_done: bool = True

            except ACTION_ERRORS as error:
                outcome = f'did not work: {describe_error(error)[:600]}'
                is_done = False
                if isinstance(error, StepError):
                    refusal = error.code
            outcomes.append(StepOutcome(
                step=words,
                outcome=outcome,
                is_done=is_done,
                refusal=refusal,
            ))

        return outcomes, None

    @staticmethod
    def _list_answer_lines(view: PageView | None) -> list[str]:
        """
        Return the lines of a page without its fields, which show only what was typed.
        """
        if not view:
            return []

        return [
            line
            for line in view.text.splitlines()
            if not re.match(FIELD_LINE_PATTERN, line)
        ]

    async def _look_for_answer(self, last_step: PageStep):
        """
        Read the page after the steps, once more when the last one seems to have done nothing.
        """
        old_lines: list[str] = self._list_answer_lines(self.view)
        deadline: float = monotonic() + self.max_answer_s
        await self._look()
        # Trap: a form without a request shows 'Email is taken' 0.8 s after the click.
        while (
            last_step.do in PRESSING_STEPS
            and self._list_answer_lines(self.view) == old_lines
            and monotonic() < deadline
        ):
            await asyncio.sleep(self.search_interval_s)
            await self._look()

    async def do_steps(
        self,
        steps: list[PageStep],
        detail: PageDetail,
        client_path: Path | None = None,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> DoneSteps:
        """
        Do steps on the page and return their outcomes with the page after them.
        """
        async with self._work():
            self.files.client_path = client_path
            page: Page = await self.reader.get_page()
            self.runner.start_batch(page_url=page.url, steps=steps)
            self.reader.is_site_silent = False
            await self.reader.mouse.follow(page)
            outcomes, left_out = await self._run_steps(
                steps=steps,
                is_cancelled=is_cancelled,
            )
            await self._look_for_answer(steps[len(outcomes) - 1])
            if self.reader.is_site_silent and outcomes[-1].is_done:
                outcomes[-1] = outcomes[-1].model_copy(update={
                    'outcome': f'did not work: {SILENT_SITE_TEXT}',
                    'is_done': False,
                    'refusal': StepRefusal.SITE_SILENT,
                })

            done: DoneSteps = DoneSteps(
                steps=outcomes,
                left_out=left_out,
                page=self._generate_page(detail),
                files=await self.files.take_new(),
            )
            # Trap: after the person '[7]' of the page before can be another thing.
            profile_id: str = self.session.profile.profile_id
            if profile_id in self.handovers.handover_by_profile:
                self.view = self.view._replace(elements=[])

            return done

    async def read(self, detail: PageDetail) -> OpenPage:
        """
        Return the page as it is now.
        """
        async with self._work():
            await self._look()

            return self._generate_page(detail)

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
            closed_text: str | None = self.runner.find_closed_text(page.url)
            if closed_text:
                return PageText(
                    url=page.url,
                    text=closed_text,
                    length=len(closed_text),
                    next_offset=None,
                )

        lines: list[str] = PageDigest(
            PageView(url=page.url, text='', elements=elements),
        ).join_words([
            (element, self._generate_line(element=element, has_links=has_links))
            for element in elements
        ])
        if words:
            lines = self._pick_lines(lines=lines, words=words)
        text: str = '\n'.join(lines)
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
            await self.read(PageDetail.WHOLE)
        if number is None and self.picture:
            return self.picture.generate_page(self.reader.mouse.trail)

        return self.runner.cut_place(
            action=AgentAction(do=ActionKind.LOOK, on=number),
            view=self.view,
            picture=self.picture,
        )
