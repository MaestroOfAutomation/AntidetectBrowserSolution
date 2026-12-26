import re

from patchright.async_api import (
    ElementHandle,
    Error as PlaywrightError,
    Frame,
    Page,
)

from antidetect.warm_up.clock import Clock
from antidetect.warm_up.constants import (
    CLOSE_PATTERNS_JS,
    CLOSE_WINDOW_JS,
    CONSENT_FRAME_PATTERN,
    CONSENT_JS,
    CONSENT_PAGE_PATTERN,
    CONSENT_PATTERNS_JS,
    CONSENT_SELECTORS,
    FULL_PAGE_AD_BUTTON,
)
from antidetect.warm_up.page_scripts import PageScripts


class SiteWindows:
    """
    Windows that a site puts over its page, 'We use cookies' and 'Get our newsletter'.
    """

    def __init__(self, clock: Clock):
        self.clock: Clock = clock
        self.click_timeout_ms: float = 6000.0
        self.leave_timeout_ms: float = 15000.0

    @staticmethod
    def _asks_only(url: str) -> bool:
        """
        Check if a page only asks for cookies: 'https://consent.youtube.com/m?continue=…'.
        """
        return re.match(CONSENT_PAGE_PATTERN, url) is not None

    @staticmethod
    def _list_consent_frames(page: Page) -> list[Frame]:
        """
        Return the page itself and its frames that can ask for cookies.
        """
        return [
            page.main_frame,
            *(
                frame
                for frame in page.frames
                if frame is not page.main_frame
                and re.search(CONSENT_FRAME_PATTERN, frame.url)
            ),
        ]

    @staticmethod
    async def _find_consent(
        frame: Frame,
        is_whole_page: bool,
    ) -> ElementHandle | None:
        """
        Return the button of a consent window that accepts everything.
        """
        return await PageScripts.find_element(
            owner=frame,
            script=CONSENT_JS,
            argument=[
                list(CONSENT_SELECTORS),
                list(CONSENT_PATTERNS_JS),
                is_whole_page,
            ],
        )

    async def _leave_consent_page(self, page: Page):
        """
        Wait until 'consent.youtube.com' has sent the browser on to the site itself.
        """
        await page.wait_for_url(
            lambda url: not self._asks_only(url),
            wait_until='domcontentloaded',
            timeout=self.leave_timeout_ms,
        )

    async def accept_cookies(self, page: Page) -> bool:
        """
        Accept the cookies of a site like most of its visitors, return if it has asked.
        """
        is_consent_page: bool = self._asks_only(page.url)
        for frame in self._list_consent_frames(page):
            try:
                button: ElementHandle | None = await self._find_consent(
                    frame=frame,
                    is_whole_page=(
                        is_consent_page
                        or frame is not page.main_frame
                    ),
                )
                if not button:
                    continue

                await self.clock.pause(0.7, 2.6)
                await button.click(timeout=self.click_timeout_ms)
                if is_consent_page:
                    await self._leave_consent_page(page)

            except (PlaywrightError, TimeoutError):
                # 'Frame was detached': the site has closed its window by itself.
                continue

            return True

        return False

    async def close_ad(self, page: Page) -> bool:
        """
        Close an ad over the whole page, return if there was one.
        """
        for frame in page.frames:
            try:
                button: ElementHandle | None = await frame.query_selector(
                    FULL_PAGE_AD_BUTTON,
                )
                if not button or not await button.is_visible():
                    continue

                await self.clock.pause(1.0, 3.0)
                await button.click(timeout=self.click_timeout_ms)

            except PlaywrightError:
                # 'Frame was detached': Google has drawn the ad again.
                continue

            return True

        return False

    @staticmethod
    async def _find_cross(
        owner: Page | Frame,
        holds_page: bool,
        is_frame: bool,
    ) -> ElementHandle | None:
        """
        Return what closes a window: 'No thanks', a cross or the frame that has them.
        """
        return await PageScripts.find_element(
            owner=owner,
            script=CLOSE_WINDOW_JS,
            argument=[*CLOSE_PATTERNS_JS, holds_page, is_frame],
        )

    async def close_window(self, page: Page, holds_page: bool) -> bool:
        """
        Close a window in the middle of a page, return if there was one.
        """
        try:
            button: ElementHandle | None = await self._find_cross(
                owner=page,
                holds_page=holds_page,
                is_frame=False,
            )
            frame: Frame | None = None
            if button:
                frame = await button.content_frame()
            if frame:
                button = await self._find_cross(
                    owner=frame,
                    holds_page=True,
                    is_frame=True,
                )
            if not button:
                return False

            await self.clock.pause(0.6, 2.2)
            await button.click(timeout=self.click_timeout_ms)

        except (PlaywrightError, TimeoutError):
            return False

        return True
