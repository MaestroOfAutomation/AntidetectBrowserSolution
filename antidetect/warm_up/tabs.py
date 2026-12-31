import asyncio
import contextlib
import random
from collections.abc import Callable
from time import monotonic
from typing import Any

from patchright._impl._page import Page as PageImpl
from patchright.async_api import (
    BrowserContext,
    CDPSession,
    Dialog,
    ElementHandle,
    Error as PlaywrightError,
    Page,
)

from antidetect.ai.constants import ERROR_PAGE_URL
from antidetect.downloads import SiteDownload, SiteDownloads
from antidetect.launcher import Launcher
from antidetect.warm_up.constants import FULL_PAGE_AD_MARK, START_URLS
from antidetect.warm_up.site_windows import SiteWindows


class Tabs:
    """
    Tabs of a warm-up, the ones of a person are left alone.
    """

    def __init__(
        self,
        context: BrowserContext,
        downloads: SiteDownloads,
        windows: SiteWindows,
    ):
        self.context: BrowserContext = context
        self.downloads: SiteDownloads = downloads
        self.windows: SiteWindows = windows
        self.pages: list[Page] = []
        self.dead_pages: list[Page] = []
        self.opened_pages: list[Page] = []
        self.is_clicking: bool = False
        self.was_minimized: bool = False
        self.opens_own_tab: bool = False
        self.jobs: set[asyncio.Task[None]] = set()
        self.max_tabs: int = 5
        self.leave_timeout_s: float = 15.0
        self.click_timeout_ms: float = 8000.0

    def list_open(self) -> list[Page]:
        """
        Return the tabs that still work, the one in front goes last.
        """
        return [
            page
            for page in self.pages
            if not page.is_closed() and page not in self.dead_pages
        ]

    async def _is_minimized(self, page: Page) -> bool:
        """
        Check if a person has minimized the window of a tab.
        """
        devtools: CDPSession = await self.context.new_cdp_session(page)
        window: dict[str, Any] = await devtools.send(
            'Browser.getWindowForTarget',
        )
        await devtools.detach()
        self.was_minimized = window['bounds']['windowState'] == 'minimized'

        return self.was_minimized

    async def _minimize(self, page: Page):
        """
        Minimize a window again that Chrome has put back on the screen for a new tab of a link.
        """
        with contextlib.suppress(PlaywrightError):
            devtools: CDPSession = await self.context.new_cdp_session(page)
            window: dict[str, Any] = await devtools.send(
                'Browser.getWindowForTarget',
            )
            await devtools.send(
                'Browser.setWindowBounds',
                {
                    'windowId': window['windowId'],
                    'bounds': {'windowState': 'minimized'},
                },
            )
            await devtools.detach()

    def _start_job(self, job: asyncio.Task[None]):
        """
        Hold a small job until it is done, asyncio itself forgets it.
        """
        self.jobs.add(job)
        job.add_done_callback(self.jobs.discard)

    async def _close_popup(self, page: Page):
        """
        Close a window that a site has opened by itself.
        """
        was_minimized: bool = self.was_minimized
        await asyncio.sleep(random.uniform(0.7, 2.0))
        with contextlib.suppress(PlaywrightError):
            await page.close()
        for other in self.list_open()[-1:]:
            if was_minimized:
                await self._minimize(other)

    async def _answer(self, dialog: Dialog):
        """
        Close an alert() or a 'Leave site?' after the time that a person needs to read it.
        """
        was_minimized: bool = self.was_minimized
        is_leaving: bool = dialog.type == 'beforeunload'
        # Chrome puts a minimized window back on the screen for 'Leave site?' until the answer.
        if not (is_leaving and was_minimized):
            await asyncio.sleep(random.uniform(0.8, 2.4))
        with contextlib.suppress(PlaywrightError):
            if is_leaving:
                await dialog.accept()
            else:
                await dialog.dismiss()
        if was_minimized and dialog.page:
            await self._minimize(dialog.page)

    async def _refuse(self, download: SiteDownload):
        """
        Leave nothing of a file that a page sends by itself, the ones of a person go on.
        """
        if await self.downloads.is_from(download=download, pages=self.pages):
            await self.downloads.refuse(download)

    def _receive_crash(self, page: Page):
        """
        Remember a tab that shows 'Aw, Snap!', Chrome does nothing in it any more.
        """
        self.dead_pages.append(page)

    def _receive_dialog(self, dialog: Dialog):
        """
        Answer a window of a page, in a browser with a window nobody else does it.
        """
        self._start_job(asyncio.ensure_future(self._answer(dialog)))

    def _receive_download(self, download: SiteDownload):
        """
        Refuse a file.
        """
        self._start_job(asyncio.ensure_future(self._refuse(download)))

    def _take(self, page: Page):
        """
        Add a tab to the ones of the warm-up.
        """
        self.pages.append(page)
        page.on('crash', self._receive_crash)
        page.on('dialog', self._receive_dialog)

    def _is_own(self, opener: PageImpl | None) -> bool:
        """
        Check if a new tab comes from the warm-up and not from a person.
        """
        if not opener:
            # Chrome names no opener for a tab of the middle button, as for Ctrl+T of a person.
            return self.opens_own_tab

        return any(opener is page._impl_obj for page in self.pages)

    def _receive_page(self, page: Page):
        """
        Take a new tab of the warm-up, close it when a site opens it by itself.
        """
        # The event of a tab calls a plain function, and page.opener() of patchright is a coroutine.
        opener: PageImpl | None = page._impl_obj._opener
        if page in self.pages or not self._is_own(opener):
            return

        self._take(page)
        if self.was_minimized:
            self._start_job(asyncio.ensure_future(self._minimize(page)))
        if self.is_clicking:
            self.opened_pages.append(page)
        elif opener:
            self._start_job(asyncio.ensure_future(self._close_popup(page)))

    async def attach(self):
        """
        Listen to new tabs and files of the browser.
        """
        self.context.on('page', self._receive_page)
        await self.downloads.listen(self._receive_download)

    def detach(self):
        """
        Stop to listen.
        """
        self.downloads.leave(self._receive_download)
        self.context.remove_listener('page', self._receive_page)
        for job in self.jobs:
            job.cancel()

    async def show(self, page: Page):
        """
        Put a tab in front.
        """
        self.pages.remove(page)
        self.pages.append(page)
        # Chrome puts a minimized window back on the screen for it.
        if not await self._is_minimized(page):
            await page.bring_to_front()

    async def close(self, page: Page):
        """
        Close a tab and show the one that was seen before it.
        """
        with contextlib.suppress(PlaywrightError):
            await page.close()
        for other in self.list_open()[-1:]:
            await self.show(other)

    def give_up(self, page: Page):
        """
        Leave a tab that shows nothing to a guest, the next new tab closes it.
        """
        if page not in self.dead_pages:
            self.dead_pages.append(page)

    async def _close_spare(self):
        """
        Close the tabs that show nothing and the oldest ones over the limit.
        """
        # Chrome without tabs ends itself on Windows and Linux: a new tab comes before this.
        open_pages: list[Page] = self.list_open()
        spare_pages: list[Page] = [
            page
            for page in self.dead_pages
            if not page.is_closed()
        ]
        for page in [*spare_pages, *open_pages[:-self.max_tabs]]:
            with contextlib.suppress(PlaywrightError):
                await page.close()

    async def _open_blank(self) -> Page:
        """
        Open a blank tab, a window that a person has minimized stays so.
        """
        for page in self.list_open()[-1:]:
            with contextlib.suppress(PlaywrightError):
                if await self._is_minimized(page):
                    return await Launcher.open_tab_behind(page)

        return await self.context.new_page()

    async def open_new(self) -> Page:
        """
        Open a tab, or take the empty one that a browser starts with.
        """
        page: Page | None = next(
            (
                page
                for page in self.context.pages
                if page.url in START_URLS and not self.pages
            ),
            None,
        )
        if page:
            self._take(page)
        else:
            self.opens_own_tab = True
            try:
                page = await self._open_blank()

            finally:
                self.opens_own_tab = False
        await self.show(page)
        await self._close_spare()

        return page

    async def _wait_for_place(
        self,
        page: Page,
        is_there: Callable[[str], bool],
    ) -> Page | None:
        """
        Return the tab where a link has opened, None when it leads nowhere.
        """
        ends_at: float = monotonic() + self.leave_timeout_s
        while monotonic() < ends_at:
            if page.url.endswith(FULL_PAGE_AD_MARK):
                await self.windows.close_ad(page)
            for tab in (page, *self.opened_pages):
                is_failed: bool = tab.url.startswith(ERROR_PAGE_URL)
                if not tab.is_closed() and (is_failed or is_there(tab.url)):
                    return tab

            await asyncio.sleep(0.1)

        return None

    async def follow(
        self,
        page: Page,
        link: ElementHandle,
        in_new_tab: bool,
        is_there: Callable[[str], bool],
    ) -> Page | None:
        """
        Click a link and return the tab where its page opens, None when it leads nowhere.
        """
        self.opened_pages = []
        await self._is_minimized(page)
        self.is_clicking = True
        self.opens_own_tab = in_new_tab
        try:
            # Chrome on a Mac opens a menu for Ctrl and a click.
            await link.click(
                button='middle' if in_new_tab else 'left',
                timeout=self.click_timeout_ms,
            )
            opened: Page | None = await self._wait_for_place(
                page=page,
                is_there=is_there,
            )

        finally:
            self.is_clicking = False
            self.opens_own_tab = False
        for tab in self.opened_pages:
            # A click on a site with ads opens one of them too.
            if tab is not opened:
                self._start_job(asyncio.ensure_future(self._close_popup(tab)))
        if opened and opened is not page:
            await asyncio.sleep(random.uniform(0.2, 1.2))
            await self.show(opened)
            await self._close_spare()

        return opened
