import random
from collections.abc import Callable
from time import monotonic

from patchright.async_api import (
    ElementHandle,
    Error as PlaywrightError,
    JSHandle,
    Locator,
    Page,
)

from antidetect.warm_up.clock import Clock
from antidetect.warm_up.constants import (
    LINK_AT_JS,
    NO_FIELD_TEXT,
    NO_RESULTS_TEXT,
    NO_VIDEO_TEXT,
    PLAY_BUTTON,
    PLAYER_JS,
    RELATED_VIDEO,
    SKIP_AD_BUTTON,
    VIDEO_FACTS_JS,
    VIDEOS_JS,
    YOUTUBE_ENTRY,
    YOUTUBE_HOST,
    YOUTUBE_NAME,
    YOUTUBE_RESULT,
    YOUTUBE_SUGGESTIONS,
    YOUTUBE_URL,
    YOUTUBE_WINDOW_BUTTONS,
)
from antidetect.warm_up.links import LinkFilter
from antidetect.warm_up.page_scripts import PageScripts
from antidetect.warm_up.page_structures import PlayerState, VideoCard
from antidetect.warm_up.reading import SiteReader, VisitError
from antidetect.warm_up.search_field import SearchField
from antidetect.warm_up.search_gate import SearchGate
from antidetect.warm_up.structures import Deed, DeedKind


class VideoWatcher:
    """
    Person who looks for a video on YouTube and watches some of it.
    """

    def __init__(
        self,
        clock: Clock,
        reader: SiteReader,
        gate: SearchGate,
        search_field: SearchField,
        on_deed: Callable[[Deed], None],
    ):
        self.clock: Clock = clock
        self.reader: SiteReader = reader
        self.gate: SearchGate = gate
        self.search_field: SearchField = search_field
        self.on_deed: Callable[[Deed], None] = on_deed
        self.seen_titles: set[str] = set()
        self.refusal_count: int = 0
        self.max_refusals: int = 2
        self.list_timeout_ms: float = 20000.0
        self.click_timeout_ms: float = 8000.0
        self.max_silence_s: float = 25.0
        self.max_ad_s: float = 60.0

    def can_watch(self) -> bool:
        """
        Check if YouTube still plays videos for this IP.
        """
        return not self.gate.is_closed(YOUTUBE_NAME)

    async def _press_shown(self, page: Page, selector: str) -> bool:
        """
        Press a button of YouTube when it is there, return if it was.
        """
        button: Locator = page.locator(selector).first
        if not await button.is_visible():
            return False

        await self.clock.pause(0.4, 2.2)
        try:
            await button.click(timeout=self.click_timeout_ms)

        except PlaywrightError:
            # 'Skip' goes away together with the ad.
            return False

        return True

    async def _wait_for_address(self, page: Page, old_url: str):
        """
        Wait until YouTube shows another page, the old one stays in the tab until then.
        """
        try:
            await page.wait_for_url(
                lambda url: url != old_url,
                wait_until='commit',
                timeout=self.list_timeout_ms,
            )

        except PlaywrightError as error:
            raise VisitError(NO_RESULTS_TEXT) from error

    async def _search(self, page: Page, search: str):
        """
        Look for videos.
        """
        if LinkFilter.get_host(page.url) != YOUTUBE_HOST:
            await self.reader.open_address(page=page, url=YOUTUBE_URL)
        old_url: str = page.url
        try:
            await self.search_field.ask(
                page=page,
                entry=page.locator(YOUTUBE_ENTRY).first,
                suggestions=page.locator(YOUTUBE_SUGGESTIONS),
                search=search,
            )

        except PlaywrightError as error:
            raise VisitError(NO_FIELD_TEXT) from error

        await self._wait_for_address(page=page, old_url=old_url)

    async def _open_video(self, page: Page, selector: str) -> VideoCard:
        """
        Open one of the videos of a list and return what the list says about it.
        """
        try:
            await page.locator(selector).first.wait_for(
                timeout=self.list_timeout_ms,
            )

        except PlaywrightError as error:
            raise VisitError(NO_RESULTS_TEXT) from error

        await self.clock.pause(1.5, 6.0)
        links: JSHandle = await PageScripts.find(
            owner=page,
            script=VIDEOS_JS,
            argument=selector,
        )
        cards: list[VideoCard] = [
            VideoCard(*fact)
            for fact in await PageScripts.read(
                owner=links,
                script=VIDEO_FACTS_JS,
            )
        ]
        # The picture of a live video on YouTube says 'LIVE' and no length.
        indexes: list[int] = [
            index
            for index, card in enumerate(cards)
            if card.title
            and card.length_s
            and card.title not in self.seen_titles
            and self.search_field.word_filter.is_wanted(card.title)
        ]
        if not indexes:
            raise VisitError(NO_RESULTS_TEXT)

        index: int = random.choices(
            indexes,
            [1 / (index + 2) for index in indexes],
        )[0]
        self.seen_titles.add(cards[index].title)
        link: ElementHandle | None = await PageScripts.find_element(
            owner=links,
            script=LINK_AT_JS,
            argument=index,
        )
        old_url: str = page.url
        await link.click(timeout=self.click_timeout_ms)
        await self._wait_for_address(page=page, old_url=old_url)

        return cards[index]

    async def _move_a_little(self, page: Page):
        """
        Look at the comments or move the mouse, as people do while a video plays.
        """
        choice: float = random.random()
        if choice < 0.12:
            await page.mouse.wheel(0.0, random.uniform(250.0, 700.0))
            await self.clock.pause(2.0, 7.0)
            await page.mouse.wheel(0.0, -900.0)
        elif choice < 0.3:
            await page.mouse.move(
                random.uniform(150.0, 800.0),
                random.uniform(150.0, 500.0),
            )

    async def _read_player(self, page: Page) -> PlayerState | None:
        """
        Return the state of the player, None while the page has none.
        """
        raw_state: list[float | bool] | None = await PageScripts.read(
            owner=page,
            script=PLAYER_JS,
        )

        return PlayerState(*raw_state) if raw_state else None

    def _raise_refusal(self):
        """
        Raise the error of a player that says 'Sign in to confirm you’re not a bot'.
        """
        self.refusal_count += 1
        if self.refusal_count >= self.max_refusals:
            self.gate.close(YOUTUBE_NAME)

        raise VisitError(NO_VIDEO_TEXT)

    async def _watch(self, page: Page, title: str, wanted_s: float):
        """
        Watch a video for some time, with its ads and the windows that YouTube puts over it.
        """
        position_s: float = 0.0
        played_at: float = monotonic()
        leaves_at: float = played_at + wanted_s + self.max_ad_s
        while position_s < wanted_s and monotonic() < leaves_at:
            await self.clock.pause(1.5, 4.5)
            await self._press_shown(page=page, selector=YOUTUBE_WINDOW_BUTTONS)
            state: PlayerState | None = await self._read_player(page)
            is_silent: bool = monotonic() - played_at > self.max_silence_s
            if is_silent or (state and state.has_error):
                self._raise_refusal()

            if not state:
                continue

            if state.is_ad:
                played_at = monotonic()
                await self._press_shown(page=page, selector=SKIP_AD_BUTTON)
                continue

            if state.position_s > position_s:
                if not position_s:
                    self.on_deed(
                        Deed(
                            kind=DeedKind.VIDEO,
                            text=title,
                            host=YOUTUBE_HOST,
                        ),
                    )
                played_at = monotonic()
                position_s = state.position_s
                await self._move_a_little(page)
            if state.has_ended:
                return

            if state.is_paused:
                await self._press_shown(page=page, selector=PLAY_BUTTON)
        if not position_s:
            self._raise_refusal()

    async def watch(self, page: Page, search: str, limit_s: float):
        """
        Find a video and watch it, then sometimes one of those beside it.
        """
        ends_at: float = monotonic() + min(limit_s, self.clock.left_s)
        await self._search(page=page, search=search)
        selector: str = YOUTUBE_RESULT
        while True:
            video: VideoCard = await self._open_video(
                page=page,
                selector=selector,
            )
            left_s: float = max(
                ends_at - monotonic(),
                random.uniform(12.0, 25.0),
            )
            await self._watch(
                page=page,
                title=video.title,
                wanted_s=min(
                    random.triangular(30.0, 180.0, 75.0),
                    video.length_s,
                    left_s,
                ),
            )
            self.refusal_count = 0
            if ends_at - monotonic() < 45.0 or random.random() < 0.55:
                return

            selector = RELATED_VIDEO
