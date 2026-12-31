import asyncio
import random
from collections import Counter
from collections.abc import Callable

from loguru import logger
from patchright.async_api import (
    BrowserContext,
    Error as PlaywrightError,
    Page,
)

from antidetect.ai.page_reader import PageReader
from antidetect.downloads import SiteDownloads
from antidetect.humanize import PAGE_ATTRIBUTE
from antidetect.warm_up.clock import Clock
from antidetect.warm_up.constants import (
    CLOSED_BROWSER_TEXT,
    CLOSED_TAB_TEXT,
    ENOUGH_SEARCHES_TEXT,
    NO_ENGINE_TEXT,
    NO_INPUT_TEXT,
    NO_TIME_TEXT,
    NOTHING_OPENS_TEXT,
    SILENT_TEXT,
    SITE_URL,
    YOUTUBE_HOST,
)
from antidetect.warm_up.reading import SiteReader, VisitError
from antidetect.warm_up.search import Searcher
from antidetect.warm_up.search_field import SearchField
from antidetect.warm_up.search_gate import SearchGate
from antidetect.warm_up.site_windows import SiteWindows
from antidetect.warm_up.structures import Deed, DeedKind, Persona, WarmUpRun
from antidetect.warm_up.tabs import Tabs
from antidetect.warm_up.videos import VideoWatcher
from antidetect.warm_up.wishes import Wishes
from antidetect.warm_up.word_filter import WordFilter


class WarmUpError(RuntimeError):
    """
    Reason of a warm-up that cannot go on: 'Nothing opens. shop.example: does not answer'.
    """


class Visitor:
    """
    Person of one warm-up, who searches, reads and watches in tabs of their own.
    """

    def __init__(
        self,
        context: BrowserContext,
        downloads: SiteDownloads,
        run: WarmUpRun,
        persona: Persona,
        gate: SearchGate,
        on_change: Callable[[], None],
    ):
        self.context: BrowserContext = context
        self.run: WarmUpRun = run
        self.on_change: Callable[[], None] = on_change
        self.clock: Clock = Clock()
        windows: SiteWindows = SiteWindows(self.clock)
        self.tabs: Tabs = Tabs(
            context=context,
            downloads=downloads,
            windows=windows,
        )
        self.pages: list[Page] = self.tabs.pages
        word_filter: WordFilter = WordFilter(persona.language)
        self.reader: SiteReader = SiteReader(
            clock=self.clock,
            tabs=self.tabs,
            windows=windows,
            word_filter=word_filter,
        )
        search_field: SearchField = SearchField(
            clock=self.clock,
            language=persona.language,
            word_filter=word_filter,
            own_searches=run.plan.searches,
        )
        self.searcher: Searcher = Searcher(
            clock=self.clock,
            tabs=self.tabs,
            reader=self.reader,
            gate=gate,
            search_field=search_field,
            on_deed=self._add_deed,
        )
        self.watcher: VideoWatcher = VideoWatcher(
            clock=self.clock,
            reader=self.reader,
            gate=gate,
            search_field=search_field,
            on_deed=self._add_deed,
        )
        self.wishes_by_kind: dict[DeedKind, Wishes] = {
            DeedKind.SEARCH: Wishes(
                own=run.plan.searches,
                habits=persona.searches,
            ),
            DeedKind.SITE: Wishes(own=run.plan.sites, habits=persona.sites),
            DeedKind.VIDEO: Wishes(own=[], habits=persona.videos),
        }
        self.weight_by_kind: dict[DeedKind, float] = {
            DeedKind.SEARCH: random.uniform(4.0, 6.5),
            DeedKind.SITE: random.uniform(1.4, 2.6),
            DeedKind.VIDEO: random.uniform(1.8, 4.0),
        }
        self.own_wish_factor: float = 3.0
        self.own_wish_s: float = 150.0
        self.new_kind_factor: float = 2.0
        self.pace: float = random.uniform(0.8, 1.2) * min(
            max(run.plan.minutes / 10.0, 0.5),
            1.3,
        )
        self.is_closed: bool = False
        self.last_kind: DeedKind | None = None
        self.tried_kinds: set[DeedKind] = set()
        self.failures_in_row: int = 0
        self.failures_by_kind: Counter[DeedKind] = Counter()
        self.max_failures_in_row: int = 4
        self.max_failures_of_kind: int = 2
        self.end_reserve_s: float = 4.0
        self.least_deed_s: float = 12.0
        self.least_video_s: float = 60.0

    def _add_deed(self, deed: Deed):
        """
        Write down what has just opened, or why it has not.
        """
        self.run.deeds.append(deed)
        self.on_change()

    def _receive_close(self, _: BrowserContext):
        """
        Remember that the browser is gone.
        """
        self.is_closed = True

    def _raise_if_left(self):
        """
        Raise when a person has closed the browser or all tabs of the warm-up.
        """
        if self.is_closed or all(page.is_closed() for page in self.pages):
            raise WarmUpError(CLOSED_BROWSER_TEXT)

    def _is_possible(self, kind: DeedKind) -> bool:
        """
        Check if a person can do this now.
        """
        if kind is DeedKind.SITE:
            return True

        if self.failures_by_kind[kind] >= self.max_failures_of_kind:
            return False

        if kind is DeedKind.SEARCH:
            return bool(self.searcher.list_engines())

        return (
            self.run.plan.videos
            and self.clock.left_s > self.least_video_s
            and self.watcher.can_watch()
        )

    def _determine_weight(self, kind: DeedKind) -> float:
        """
        Return how much a person wants this now, twice the same in a row is rare.
        """
        weight: float = self.weight_by_kind[kind]
        if self.wishes_by_kind[kind].own:
            return weight * self.own_wish_factor

        if kind not in self.tried_kinds:
            return weight * self.new_kind_factor

        is_repeated: bool = (
            kind is self.last_kind
            and kind is not DeedKind.SEARCH
        )

        return weight / 4 if is_repeated else weight

    def _choose_deed(self) -> tuple[DeedKind, str]:
        """
        Choose what to do next: (DeedKind.SEARCH, 'how to cook ').
        """
        # A dead proxy fails everywhere: two well-known sites tell it apart from a closed Google
        # and from the dead sites of a person.
        if self.failures_in_row >= self.max_failures_in_row - 2:
            sites: Wishes = self.wishes_by_kind[DeedKind.SITE]
            return DeedKind.SITE, sites.draw_habit()

        kinds: list[DeedKind] = [
            kind
            for kind in self.weight_by_kind
            if self._is_possible(kind)
        ]
        own_kinds: list[DeedKind] = [
            kind
            for kind in kinds
            if self.wishes_by_kind[kind].own
        ]
        own_count: int = sum(
            len(self.wishes_by_kind[kind].own)
            for kind in own_kinds
        )
        own_s: float = own_count * self.own_wish_s * self.pace
        is_late: bool = own_s > self.clock.left_s
        if is_late:
            kinds = own_kinds
        kind: DeedKind = random.choices(
            kinds,
            [self._determine_weight(kind) for kind in kinds],
        )[0]

        return kind, self.wishes_by_kind[kind].draw(is_own=is_late)

    async def _choose_tab(self) -> Page:
        """
        Go on in the tab in front, or open one more.
        """
        pages: list[Page] = self.tabs.list_open()
        if pages and random.random() < 0.5:
            return pages[-1]

        return await self.tabs.open_new()

    async def _visit_site(self, page: Page, host: str):
        """
        Open one of the favourite sites and read it.
        """
        await self.reader.open_address(
            page=page,
            url=SITE_URL.format(host=host),
        )
        site: str = host.removeprefix('www.')
        self._add_deed(Deed(kind=DeedKind.SITE, text=site, host=site))
        await self.reader.browse(
            page=page,
            limit_s=random.uniform(15.0, 75.0) * self.pace,
        )

    async def _do(self, kind: DeedKind, wish: str):
        """
        Search, visit a site or watch a video.
        """
        page: Page = await self._choose_tab()
        if kind is DeedKind.SEARCH:
            await self.searcher.search(
                page=page,
                search=wish,
                limit_s=random.uniform(30.0, 110.0) * self.pace,
            )
        elif kind is DeedKind.VIDEO:
            await self.watcher.watch(
                page=page,
                search=wish,
                limit_s=random.uniform(50.0, 170.0) * self.pace,
            )
        else:
            await self._visit_site(page=page, host=wish)

    async def _look_back(self):
        """
        Return to a tab that was left open and read on there.
        """
        pages: list[Page] = self.tabs.list_open()[:-1]
        if not pages or random.random() > 0.25:
            return

        page: Page = random.choice(pages)
        await self.tabs.show(page)
        await self.reader.read(page=page, limit_s=random.uniform(4.0, 20.0))

    @staticmethod
    def _get_host(kind: DeedKind, wish: str) -> str:
        """
        Return the site of a wish, a search names its engines itself.
        """
        if kind is DeedKind.VIDEO:
            return YOUTUBE_HOST

        return wish.removeprefix('www.') if kind is DeedKind.SITE else ''

    @staticmethod
    def _describe_error(error: Exception) -> str:
        """
        Return the reason of an error in words.
        """
        if 'has been closed' in f'{error} {error.__cause__}':
            return CLOSED_TAB_TEXT

        if isinstance(error, VisitError):
            return str(error)

        return PageReader.describe_failure(str(error)) or SILENT_TEXT

    def _describe_left(self, kind: DeedKind) -> str:
        """
        Return why nobody got to a wish: 'no time left'.
        """
        if self._is_possible(kind):
            return NO_TIME_TEXT

        if self.searcher.gate.has_place():
            return NO_ENGINE_TEXT

        return ENOUGH_SEARCHES_TEXT

    def _write_problem(self, kind: DeedKind, wish: str, reason: str):
        """
        Write down a wish that did not work out.
        """
        host: str = self._get_host(kind=kind, wish=wish)
        self._add_deed(
            Deed(
                kind=kind,
                text=host if kind is DeedKind.SITE else wish.strip(),
                host=host,
                problem=reason,
            ),
        )

    def _write_left_wishes(self):
        """
        Write down what a person has asked for and nobody got to.
        """
        for kind, wishes in self.wishes_by_kind.items():
            for wish in wishes.own:
                self._write_problem(
                    kind=kind,
                    wish=wish,
                    reason=self._describe_left(kind),
                )

    def _receive_failure(
        self,
        kind: DeedKind,
        wish: str,
        error: Exception,
        deed_count: int,
    ):
        """
        Write down what did not work out, raise when nothing works any more.
        """
        self._raise_if_left()
        reason: str = self._describe_error(error)
        logger.debug(
            'Warm-up step failed',
            profile=self.run.profile_name,
            kind=kind.value,
            wish=wish,
            reason=reason,
            error=str(error),
        )
        for page in self.tabs.list_open()[-1:]:
            self.tabs.give_up(page)
        new_deeds: list[Deed] = self.run.deeds[deed_count:]
        if any(not deed.problem for deed in new_deeds):
            self.failures_in_row = 0
            return

        if not new_deeds:
            self._write_problem(kind=kind, wish=wish, reason=reason)
        self.failures_in_row += 1
        self.failures_by_kind[kind] += 1
        if self.failures_in_row >= self.max_failures_in_row:
            raise WarmUpError(
                NOTHING_OPENS_TEXT.format(place=wish.strip(), reason=reason),
            ) from error

    async def _live(self):
        """
        Do one thing after another, in another order in every warm-up.
        """
        while self.clock.left_s > self.least_deed_s:
            self._raise_if_left()
            kind, wish = self._choose_deed()
            deed_count: int = len(self.run.deeds)
            try:
                await self._do(kind=kind, wish=wish)
                self.failures_in_row = 0
                await self._look_back()

            except (VisitError, PlaywrightError, TimeoutError) as error:
                self._receive_failure(
                    kind=kind,
                    wish=wish,
                    error=error,
                    deed_count=deed_count,
                )
            self.last_kind = kind
            self.tried_kinds.add(kind)
            await self.clock.pause(1.5, 8.0)

    async def work(self):
        """
        Visit places until the minutes of the plan are over.
        """
        self.clock.start(self.run.plan.minutes * 60.0 - self.end_reserve_s)
        self.context.on('close', self._receive_close)
        try:
            await self.tabs.attach()
            async with asyncio.timeout(self.clock.left_s):
                page: Page = await self.tabs.open_new()
                if not hasattr(page, PAGE_ATTRIBUTE):
                    raise RuntimeError(NO_INPUT_TEXT)

                await self._live()

        except TimeoutError:
            logger.debug('Warm-up is over', profile=self.run.profile_name)

        except PlaywrightError as error:
            self._raise_if_left()
            raise WarmUpError(self._describe_error(error)) from error

        finally:
            self.tabs.detach()
            self.context.remove_listener('close', self._receive_close)
        self._write_left_wishes()
