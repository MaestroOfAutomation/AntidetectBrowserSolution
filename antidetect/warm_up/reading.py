import asyncio
import random
from time import monotonic

from loguru import logger
from patchright.async_api import (
    ElementHandle,
    Error as PlaywrightError,
    JSHandle,
    Page,
    Response,
    TimeoutError as PlaywrightTimeoutError,
)

from antidetect.ai.constants import ERROR_PAGE_URL
from antidetect.ai.page_reader import PageReader
from antidetect.warm_up.clock import Clock
from antidetect.warm_up.constants import (
    BLOCKED_TEXT,
    CHALLENGE_JS,
    CHALLENGE_TEXT,
    LINK_AT_JS,
    LINK_FACTS_JS,
    LINKS_JS,
    REFUSED_TEXT,
    SIGHT_JS,
    SILENT_TEXT,
    WHEEL_POINT_JS,
)
from antidetect.warm_up.links import LinkFilter
from antidetect.warm_up.page_scripts import PageScripts
from antidetect.warm_up.page_structures import PageLink, PageSight
from antidetect.warm_up.site_windows import SiteWindows
from antidetect.warm_up.tabs import Tabs
from antidetect.warm_up.word_filter import WordFilter


class VisitError(RuntimeError):
    """
    Reason of a page that shows nothing to a guest: 'does not answer'.
    """


class ChallengeError(VisitError):
    """
    Page that takes its guest for a robot.
    """


class SiteReader:
    """
    Eyes and the wheel of a person who reads the pages of a warm-up.
    """

    def __init__(
        self,
        clock: Clock,
        tabs: Tabs,
        windows: SiteWindows,
        word_filter: WordFilter,
    ):
        self.clock: Clock = clock
        self.tabs: Tabs = tabs
        self.windows: SiteWindows = windows
        self.word_filter: WordFilter = word_filter
        self.open_timeout_ms: float = 30000.0
        self.step_timeout_s: float = 60.0
        self.wheel_timeout_s: float = 15.0
        self.words_per_s: float = 4.2
        self.least_rest_s: float = 1.6
        self.max_rest_s: float = 12.0

    async def look(self, page: Page) -> PageSight:
        """
        Return what a person has in front of them.
        """
        return PageSight(*await PageScripts.read(owner=page, script=SIGHT_JS))

    async def _raise_if_failed(self, page: Page):
        """
        Raise when Chrome shows its own page: 'This site can't be reached'.
        """
        if not page.url.startswith(ERROR_PAGE_URL):
            return

        text: str = await page.locator('body').inner_text(
            timeout=self.open_timeout_ms,
        )
        raise VisitError(PageReader.describe_failure(text) or SILENT_TEXT)

    async def _raise_if_challenged(self, page: Page):
        """
        Raise when a page asks for a captcha or says 'Access Denied'.
        """
        if not await PageScripts.read(owner=page, script=CHALLENGE_JS):
            return

        # 'Just a moment…' of Cloudflare lets a browser in by itself after some seconds.
        await self.clock.pause(6.0, 10.0)
        challenge: str = await PageScripts.read(
            owner=page,
            script=CHALLENGE_JS,
        )
        if challenge:
            raise ChallengeError(
                CHALLENGE_TEXT
                if challenge == 'captcha'
                else BLOCKED_TEXT,
            )

    async def arrive(self, page: Page):
        """
        Wait for a page that opens and answer its question about cookies.
        """
        try:
            await page.wait_for_load_state(
                'domcontentloaded',
                timeout=self.open_timeout_ms,
            )

        except PlaywrightTimeoutError as error:
            raise VisitError(SILENT_TEXT) from error

        await self._raise_if_failed(page)
        await self.clock.pause(0.8, 2.4)
        await self._raise_if_challenged(page)
        await self.windows.accept_cookies(page)

    async def _go(self, page: Page, url: str) -> int:
        """
        Send a tab to an address and return the HTTP status of its page.
        """
        try:
            response: Response | None = await page.goto(
                url,
                wait_until='domcontentloaded',
                timeout=self.open_timeout_ms,
            )

        except PlaywrightTimeoutError as error:
            raise VisitError(SILENT_TEXT) from error

        except PlaywrightError as error:
            reason: str = PageReader.describe_failure(error.message)
            if not reason:
                raise

            raise VisitError(reason) from error

        return response.status if response else 200

    async def open_address(self, page: Page, url: str):
        """
        Open an address in a tab like a person who types it.
        """
        status: int = await self._go(page=page, url=url)
        await self.arrive(page)
        if status < 400:
            return

        # A site behind 'Just a moment…' answers with a 403 and shows itself after it.
        sight: PageSight = await self.look(page)
        if sight.word_count < 60:
            raise VisitError(REFUSED_TEXT.format(status=status))

    async def _rest_over(
        self,
        page: Page,
        sight: PageSight,
        attention: float,
        limit_s: float,
    ):
        """
        Look at the text in the window, the mouse sometimes moves a little meanwhile.
        """
        rest_s: float = min(
            max(
                sight.word_count * attention / self.words_per_s,
                self.least_rest_s,
            ),
            self.max_rest_s,
        )
        if random.random() < 0.3:
            await page.mouse.move(
                sight.width_px * random.uniform(0.25, 0.75),
                sight.height_px * random.uniform(0.25, 0.75),
            )
        await self.clock.pause(
            min(rest_s * 0.7, limit_s),
            min(rest_s * 1.5, limit_s),
        )

    @staticmethod
    async def _place_mouse(page: Page):
        """
        Put the mouse where its wheel moves the page and not a list on it.
        """
        point: list[float] | None = await PageScripts.read(
            owner=page,
            script=WHEEL_POINT_JS,
        )
        if point:
            await page.mouse.move(
                point[0] + random.uniform(-40.0, 40.0),
                point[1] + random.uniform(-60.0, 60.0),
            )

    @staticmethod
    def _choose_step(sight: PageSight) -> float:
        """
        Return how far the wheel goes next, sometimes back to what was above.
        """
        if sight.top_px > sight.height_px / 2 and random.random() < 0.12:
            return -sight.height_px * random.uniform(0.2, 0.6)

        return sight.height_px * random.uniform(0.3, 0.85)

    async def _roll(self, page: Page, sight: PageSight) -> PageSight:
        """
        Turn the wheel once and return what is in front of the person then.
        """
        # patchright waits for a page that hangs in its 'wheel' without an end.
        async with asyncio.timeout(self.wheel_timeout_s):
            await page.mouse.wheel(0.0, self._choose_step(sight))

        return await self.look(page)

    async def read(self, page: Page, limit_s: float):
        """
        Read a page from where it stands to its end or until the time for it is over.
        """
        ends_at: float = monotonic() + min(limit_s, self.clock.left_s)
        attention: float = random.triangular(0.05, 0.6, 0.15)
        still_count: int = 0
        screen_count: int = 0
        has_accepted: bool = False
        sight: PageSight = await self.look(page)
        while monotonic() < ends_at:
            async with asyncio.timeout(self.step_timeout_s):
                await self._rest_over(
                    page=page,
                    sight=sight,
                    attention=attention,
                    limit_s=ends_at - monotonic(),
                )
                # The windows of many sites come some seconds after the page.
                if not has_accepted:
                    has_accepted = await self.windows.accept_cookies(page)
                await self.windows.close_window(page=page, holds_page=False)
                if sight.is_at_end or still_count == 3:
                    return

                if screen_count % 4 == 0 or still_count:
                    await self._place_mouse(page)
                old_top_px: float = sight.top_px
                sight = await self._roll(page=page, sight=sight)
                screen_count += 1
                if abs(sight.top_px - old_top_px) > 2.0:
                    still_count = 0
                    continue

                still_count += 1
                if not await self.windows.close_window(
                    page=page,
                    holds_page=True,
                ):
                    await page.keyboard.press('Escape')

    @staticmethod
    async def _read_links(links: JSHandle) -> list[PageLink]:
        """
        Return where the links of a page lead and what they say.
        """
        facts: list[list[str | bool]] = await PageScripts.read(
            owner=links,
            script=LINK_FACTS_JS,
        )

        return [PageLink(*fact) for fact in facts]

    async def _click_article(
        self,
        page: Page,
        links: JSHandle,
        index: int,
    ) -> Page | None:
        """
        Click a link of a page, return its tab or None when it is no article any more.
        """
        link_filter: LinkFilter = LinkFilter(page.url)
        element: ElementHandle = await PageScripts.find_element(
            owner=links,
            script=LINK_AT_JS,
            argument=index,
        )
        await element.hover(timeout=self.tabs.click_timeout_ms)
        await self.clock.pause(0.2, 1.1)
        # A site can change the address of a link once the mouse is over it.
        if not link_filter.is_article((await self._read_links(links))[index]):
            return None

        return await self.tabs.follow(
            page=page,
            link=element,
            in_new_tab=random.random() < 0.15,
            is_there=link_filter.is_other_page,
        )

    async def follow_article(self, page: Page) -> Page | None:
        """
        Open another article of the same site, return its tab or None without one.
        """
        links: JSHandle = await PageScripts.find(owner=page, script=LINKS_JS)
        link_filter: LinkFilter = LinkFilter(page.url)
        indexes: list[int] = [
            index
            for index, link in enumerate(await self._read_links(links))
            if link_filter.is_article(link)
            and self.word_filter.is_wanted(link.text)
        ]
        random.shuffle(indexes)
        for index in indexes[:3]:
            try:
                opened: Page | None = await self._click_article(
                    page=page,
                    links=links,
                    index=index,
                )

            except PlaywrightError as error:
                # '<div class="backdrop"> intercepts pointer events'.
                logger.debug('A link could not be clicked', error=error.message)
                await self.windows.close_window(page=page, holds_page=True)
                continue

            if opened:
                await self.arrive(opened)
                return opened

        return None

    async def browse(self, page: Page, limit_s: float):
        """
        Read a page and up to three more articles of its site.
        """
        ends_at: float = monotonic() + min(limit_s, self.clock.left_s)
        link_count: int = random.choices(
            (0, 1, 2, 3),
            (0.25, 0.35, 0.25, 0.15),
        )[0]
        for left_count in range(link_count, -1, -1):
            free_s: float = ends_at - monotonic()
            share: float = random.uniform(0.4, 0.8) if left_count else 1.0
            await self.read(page=page, limit_s=free_s * share)
            if not left_count or ends_at - monotonic() < 8.0:
                return

            opened: Page | None = await self.follow_article(page)
            if not opened:
                return

            page = opened
