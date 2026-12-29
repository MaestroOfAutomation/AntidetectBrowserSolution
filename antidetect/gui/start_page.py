import asyncio
from pathlib import Path

from loguru import logger
from patchright.async_api import (
    CDPSession,
    Error as PlaywrightError,
    JSHandle,
    Page,
)
from pydantic import JsonValue

from antidetect.gui.language import say_template
from antidetect.gui.start_facts import StartFactsGenerator
from antidetect.gui.structures import StartFacts
from antidetect.launcher import BrowserSession, Launcher
from antidetect.manager import ProfileManager
from antidetect.store import Store
from antidetect.structures import (
    Settings,
    SiteCookie,
    StartPageKind,
)


class StartTab:
    """
    Blank first tab of a window with the page of its profile, its address stays blank.
    """

    def __init__(self, page: Page):
        self.page: Page = page
        script_path: Path = Path(__file__).with_name('start_page.js')
        markup_path: Path = script_path.with_suffix('.html')
        self.script: str = say_template(script_path.read_text(encoding='utf-8'))
        self.markup: str = say_template(markup_path.read_text(encoding='utf-8'))
        self.devtools: CDPSession | None = None
        self.entry_id: int | None = None
        self.view: JSHandle | None = None
        self.facts: StartFacts | None = None
        self.loaded: asyncio.Event = asyncio.Event()
        page.on('domcontentloaded', self._forget_view)

    def _forget_view(self, _: Page):
        """
        Let the page show again after a reload or the Back button.
        """
        self.view = None
        self.loaded.set()

    async def _is_first_entry(self) -> bool:
        """
        Check if the tab is at the blank page that the window opened with.
        """
        if not self.devtools:
            self.devtools = await self.page.context.new_cdp_session(self.page)
        history: dict[str, JsonValue] = await self.devtools.send('Page.getNavigationHistory')
        entries: list[dict[str, JsonValue]] = history['entries']
        if self.entry_id is None and len(entries) == 1:
            self.entry_id = entries[0]['id']
        entry: dict[str, JsonValue] = entries[history['currentIndex']]

        return entry['url'] == 'about:blank' and entry['id'] == self.entry_id

    async def show(self, facts: StartFacts):
        """
        Show the page of a profile, or what has changed on it.
        """
        if self.view and facts == self.facts:
            return

        if not self.view:
            self.view = await self.page.evaluate_handle(
                self.script,
                self.markup,
            )
        # Chrome ends a view with its document: the facts do not reach a site that opens meanwhile.
        view: JSHandle = self.view
        # A blank page that a site leaves in the tab can be read by the popups of the site.
        if not await self._is_first_entry():
            self.view = None
            return

        await view.evaluate('(view, facts) => view.show(facts)', facts)
        self.facts = facts


class StartPage:
    """
    First tab of a window that a person opens.
    """

    def __init__(self, manager: ProfileManager):
        self.manager: ProfileManager = manager
        self.store: Store = manager.store
        self.interval_s: float = 5.0
        self.timeout_s: float = 5.0

    async def _show(self, session: BrowserSession, tab: StartTab):
        """
        Show the page of a profile in its tab.
        """
        cookies: list[SiteCookie]
        cookies = await self.manager.cookie_jar.list_open(session)
        generator: StartFactsGenerator = StartFactsGenerator(
            manager=self.manager,
            session=session,
        )
        await tab.show(generator.generate(cookies))

    async def _update_worker(self, session: BrowserSession, tab: StartTab):
        """
        Show the page of a profile and keep it up to date while its tab has no site.
        """
        with self.manager.hold_job():
            while not session.closed.is_set() and not tab.page.is_closed():
                tab.loaded.clear()
                try:
                    if tab.page.url == 'about:blank':
                        # Chrome that hangs answers no command. 'asyncio.wait_for' of Python 3.11
                        # loses a cancel that comes together with the answer.
                        async with asyncio.timeout(self.timeout_s):
                            await self._show(session=session, tab=tab)

                except (PlaywrightError, TimeoutError) as error:
                    tab.view = None
                    logger.debug('Page of a profile not updated', error=str(error))

                except Exception:
                    logger.exception('Failed to show the page of a profile')
                    return

                try:
                    async with asyncio.timeout(self.interval_s):
                        await tab.loaded.wait()

                except TimeoutError:
                    continue

    async def _open_tab(self, session: BrowserSession):
        """
        Open what the settings ask for in a window without tabs of its own.
        """
        settings: Settings = self.store.settings
        launcher: Launcher = Launcher(settings)
        if settings.start_page is StartPageKind.NEW_TAB:
            await launcher.open_new_tab(session)
            return

        is_own_page: bool = settings.start_page is StartPageKind.ADDRESSES
        if is_own_page and settings.start_urls:
            await launcher.open_pages(
                session=session,
                urls=settings.start_urls,
            )
            return

        for page in launcher.list_blank_pages(session.context)[:1]:
            tab: StartTab = StartTab(page)
            asyncio.create_task(
                self._update_worker(session=session, tab=tab),
            )

    async def _open_stop_tab(self, session: BrowserSession):
        """
        Open the page of a profile over the pages that do not load any more.
        """
        try:
            page: Page = await session.context.new_page()

        except PlaywrightError as error:
            logger.warning(
                'Tab about the new IP not opened',
                profile=session.profile.name,
                error=error.message,
            )
            return

        await self._update_worker(session=session, tab=StartTab(page))

    def show_stop(self, session: BrowserSession):
        """
        Show the person at the window why the pages do not load.
        """
        asyncio.create_task(self._open_stop_tab(session))

    async def open_first_tab(self, session: BrowserSession):
        """
        Open the first tab of a window that a person has started, saved tabs and pages stay.
        """
        has_window: bool = not session.plan.headless and not session.display
        if not has_window or session.profile.start_urls or session.list_tabs():
            return

        try:
            await self._open_tab(session)

        except PlaywrightError as error:
            logger.warning(
                'First tab not opened',
                profile=session.profile.name,
                error=error.message,
            )

        except Exception:
            logger.exception('Failed to open the first tab', profile=session.profile.name)
