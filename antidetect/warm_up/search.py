import random
import re
from collections import Counter
from collections.abc import Callable
from time import monotonic

from loguru import logger
from patchright.async_api import (
    Error as PlaywrightError,
    JSHandle,
    Locator,
    Page,
)

from antidetect.warm_up.clock import Clock
from antidetect.warm_up.constants import (
    BLOCKED_SEARCH_PATTERN,
    CHALLENGE_TEXT,
    LEFT_OUT_RESULT_PATTERN,
    LINK_AT_JS,
    NO_ENGINE_TEXT,
    NO_FIELD_TEXT,
    NO_RESULTS_TEXT,
    RESULT_PLACES_JS,
    RESULTS_JS,
    SEARCH_ENGINES,
)
from antidetect.warm_up.links import LinkFilter
from antidetect.warm_up.page_scripts import PageScripts
from antidetect.warm_up.page_structures import SearchEngine, SearchResult
from antidetect.warm_up.reading import ChallengeError, SiteReader, VisitError
from antidetect.warm_up.search_field import SearchField
from antidetect.warm_up.search_gate import SearchGate
from antidetect.warm_up.structures import Deed, DeedKind
from antidetect.warm_up.tabs import Tabs


class Searcher:
    """
    Person who looks for something and opens what was found.
    """

    def __init__(
        self,
        clock: Clock,
        tabs: Tabs,
        reader: SiteReader,
        gate: SearchGate,
        search_field: SearchField,
        on_deed: Callable[[Deed], None],
    ):
        self.clock: Clock = clock
        self.tabs: Tabs = tabs
        self.reader: SiteReader = reader
        self.gate: SearchGate = gate
        self.search_field: SearchField = search_field
        self.on_deed: Callable[[Deed], None] = on_deed
        self.failures_by_name: Counter[str] = Counter()
        self.max_failures: int = 2
        self.seen_places: set[str] = set()
        self.results_timeout_ms: float = 15000.0

    def list_engines(self) -> list[SearchEngine]:
        """
        Return the search engines that still answer, none when this IP has searched enough.
        """
        if not self.gate.has_place():
            return []

        return [
            engine
            for engine in SEARCH_ENGINES
            if self.failures_by_name[engine.name] < self.max_failures
            and not self.gate.is_closed(engine.name)
        ]

    def _write_search(
        self,
        engine: SearchEngine,
        words: str,
        problem: str = '',
    ):
        """
        Write a search into the deeds of the warm-up.
        """
        self.on_deed(
            Deed(
                kind=DeedKind.SEARCH,
                text=words.strip(),
                host=LinkFilter.get_host(engine.url),
                problem=problem,
            ),
        )

    @staticmethod
    def _raise_if_blocked(page: Page):
        """
        Raise when Google asks for a captcha in place of the results.
        """
        if re.search(BLOCKED_SEARCH_PATTERN, page.url):
            raise ChallengeError(CHALLENGE_TEXT)

    @staticmethod
    def _is_there(engine: SearchEngine, url: str) -> bool:
        """
        Check if a tab has left a search engine, 'google.com/goto?url=…' is still a part of it.
        """
        return url.startswith('http') and not re.search(
            engine.host_pattern,
            LinkFilter.get_host(url),
        )

    async def _find_results(self, page: Page, engine: SearchEngine) -> JSHandle:
        """
        Wait for the results of a search and return their links.
        """
        try:
            await page.locator(engine.results).first.wait_for(
                timeout=self.results_timeout_ms,
            )

        except PlaywrightError as error:
            self._raise_if_blocked(page)
            raise VisitError(NO_RESULTS_TEXT) from error

        return await PageScripts.find(
            owner=page,
            script=RESULTS_JS,
            argument=engine.results,
        )

    @staticmethod
    def _parse_host(place: str) -> str:
        """
        Parse the site of a result: 'https://www.chefkoch.de › rezepte' -> 'chefkoch.de'.
        """
        host: re.Match[str] | None = re.match(
            r'(?:https?://)?(?:www\.)?((?:[\w-]+\.)+[^\W\d_]{2,})',
            place,
        )

        return host[1] if host else ''

    async def _choose_result(
        self,
        page: Page,
        engine: SearchEngine,
    ) -> SearchResult | None:
        """
        Return one of the results, the first ones more often than the last ones.
        """
        links: JSHandle = await self._find_results(page=page, engine=engine)
        places: list[str] = await PageScripts.read(
            owner=links,
            script=RESULT_PLACES_JS,
        )
        indexes: list[int] = [
            index
            for index, place in enumerate(places)
            if place not in self.seen_places
            and self._parse_host(place)
            and not re.search(LEFT_OUT_RESULT_PATTERN, place, re.IGNORECASE)
        ]
        if not indexes:
            return None

        index: int = random.choices(
            indexes,
            [1 / (index + 1.5) for index in indexes],
        )[0]
        self.seen_places.add(places[index])

        return SearchResult(
            link=await PageScripts.find_element(
                owner=links,
                script=LINK_AT_JS,
                argument=index,
            ),
            host=self._parse_host(places[index]),
        )

    async def _return_to_results(
        self,
        page: Page,
        opened: Page,
        engine: SearchEngine,
        closes_tab: bool,
    ) -> bool:
        """
        Go back from a site to the results, return if they are there again.
        """
        if opened is not page:
            if closes_tab:
                await self.tabs.close(opened)
            await self.tabs.show(page)
            return True

        for _ in range(5):
            await self.clock.pause(0.3, 1.2)
            await page.go_back(wait_until='domcontentloaded')
            if re.search(engine.host_pattern, LinkFilter.get_host(page.url)):
                return True

        return False

    def _write_site(self, host: str, problem: str = ''):
        """
        Write the site of a result into the deeds of the warm-up.
        """
        self.on_deed(
            Deed(
                kind=DeedKind.SITE,
                text=host,
                host=host,
                problem=problem,
            ),
        )

    async def _open_result(
        self,
        page: Page,
        engine: SearchEngine,
        limit_s: float,
    ) -> Page | None:
        """
        Read the site of one of the results, return its tab or None when nothing opens.
        """
        result: SearchResult | None = await self._choose_result(
            page=page,
            engine=engine,
        )
        if not result:
            return None

        opened: Page | None = await self.tabs.follow(
            page=page,
            link=result.link,
            in_new_tab=random.random() < 0.3,
            is_there=lambda url: self._is_there(engine=engine, url=url),
        )
        if not opened:
            return None

        try:
            await self.reader.arrive(opened)

        except VisitError as error:
            self._write_site(host=result.host, problem=str(error))
            await self._return_to_results(
                page=page,
                opened=opened,
                engine=engine,
                closes_tab=True,
            )
            return None

        self._write_site(LinkFilter.get_host(opened.url))
        await self.reader.browse(
            page=opened,
            limit_s=max(limit_s, random.uniform(5.0, 14.0)),
        )

        return opened

    async def _open_question(self, page: Page, engine: SearchEngine) -> bool:
        """
        Open an answer under 'People also ask', return if there was one.
        """
        questions: Locator = page.locator(engine.questions)
        count: int = await questions.count()
        if not count:
            return False

        await questions.nth(random.randrange(min(count, 4))).click(
            timeout=self.search_field.click_timeout_ms,
        )

        return True

    async def _wait_for_answer(self, page: Page, old_url: str):
        """
        Wait until a search engine answers, the old results stay in the tab until then.
        """
        try:
            await page.wait_for_url(
                lambda url: url != old_url,
                wait_until='commit',
                timeout=self.results_timeout_ms,
            )

        except PlaywrightError as error:
            raise VisitError(NO_RESULTS_TEXT) from error

    async def _open_related(self, page: Page, engine: SearchEngine) -> bool:
        """
        Go on with a search that the engine offers under the results, return if there was one.
        """
        related: Locator = page.locator(engine.related)
        words_by_index: dict[int, str] = {
            index: ' '.join(text.split())
            for index, text in enumerate(await related.all_inner_texts())
            if text.strip() and self.search_field.word_filter.is_wanted(text)
        }
        if not words_by_index:
            return False

        index: int = random.choice(list(words_by_index))
        old_url: str = page.url
        self.gate.add_search()
        await related.nth(index).click(
            timeout=self.search_field.click_timeout_ms,
        )
        await self._wait_for_answer(page=page, old_url=old_url)
        await self._find_results(page=page, engine=engine)
        self._write_search(engine=engine, words=words_by_index[index])

        return True

    async def _ask_further(self, page: Page, engine: SearchEngine):
        """
        Ask a little more about the same thing and look at the answer.
        """
        is_asked: bool = False
        if engine.questions and random.random() < 0.6:
            is_asked = await self._open_question(page=page, engine=engine)
        elif engine.related and self.gate.has_place():
            is_asked = await self._open_related(page=page, engine=engine)
        if is_asked:
            await self.reader.read(
                page=page,
                limit_s=random.uniform(4.0, 15.0),
            )

    async def _read_words(self, page: Page, engine: SearchEngine) -> str:
        """
        Return what the search field says over the results: 'how to cook salmon'.
        """
        return await page.locator(engine.entry).first.input_value(
            timeout=self.search_field.input_timeout_ms,
        )

    async def _search_with(
        self,
        page: Page,
        engine: SearchEngine,
        search: str,
    ):
        """
        Send a search to an engine and wait for its results.
        """
        if not re.search(engine.host_pattern, LinkFilter.get_host(page.url)):
            await self.reader.open_address(page=page, url=engine.url)
        self._raise_if_blocked(page)
        old_url: str = page.url
        try:
            await self.search_field.ask(
                page=page,
                entry=page.locator(engine.entry).first,
                suggestions=page.locator(engine.suggestions),
                search=search,
            )

        except PlaywrightError as error:
            self._raise_if_blocked(page)
            raise VisitError(NO_FIELD_TEXT) from error

        self.gate.add_search()
        await self._wait_for_answer(page=page, old_url=old_url)
        await self._find_results(page=page, engine=engine)
        self._write_search(
            engine=engine,
            words=await self._read_words(page=page, engine=engine) or search,
        )

    async def _find_place(
        self,
        page: Page,
        search: str,
    ) -> tuple[Page, SearchEngine]:
        """
        Search with the first engine that answers, return it with its tab.
        """
        for engine in self.list_engines():
            try:
                await self._search_with(
                    page=page,
                    engine=engine,
                    search=search,
                )
                return page, engine

            except VisitError as error:
                if page.is_closed():
                    raise

                logger.debug(
                    'Search engine failed',
                    engine=engine.name,
                    error=str(error.__cause__ or error),
                )
                self.failures_by_name[engine.name] += 1
                self._write_search(
                    engine=engine,
                    words=search,
                    problem=str(error),
                )
                if isinstance(error, ChallengeError):
                    self.gate.close(engine.name)
                self.tabs.give_up(page)
                page = await self.tabs.open_new()

        raise VisitError(NO_ENGINE_TEXT)

    async def search(self, page: Page, search: str, limit_s: float):
        """
        Look for something, read one to three of the sites and ask a little more now and then.
        """
        ends_at: float = monotonic() + min(limit_s, self.clock.left_s)
        page, engine = await self._find_place(page=page, search=search)
        await self.reader.read(page=page, limit_s=random.uniform(3.0, 12.0))
        more_count: int = random.choices((0, 1, 2), (0.55, 0.35, 0.1))[0]
        for left_count in range(more_count, -1, -1):
            opened: Page | None = await self._open_result(
                page=page,
                engine=engine,
                limit_s=(ends_at - monotonic()) / (left_count + 1),
            )
            is_over: bool = ends_at - monotonic() < 20.0
            if is_over or (not left_count and random.random() < 0.65):
                return

            if opened and not await self._return_to_results(
                page=page,
                opened=opened,
                engine=engine,
                closes_tab=random.random() < 0.6,
            ):
                return

            await self.clock.pause(0.8, 3.5)
        await self._ask_further(page=page, engine=engine)
