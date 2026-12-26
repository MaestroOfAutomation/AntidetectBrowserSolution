import random

from patchright.async_api import (
    Error as PlaywrightError,
    Locator,
    Page,
)

from antidetect.warm_up.clock import Clock
from antidetect.warm_up.constants import (
    LATIN_LETTERS,
    LETTERS_BY_LANGUAGE,
)
from antidetect.warm_up.word_filter import WordFilter


class SearchField:
    """
    Search field of a site with the suggestions under it.
    """

    def __init__(
        self,
        clock: Clock,
        language: str,
        word_filter: WordFilter,
        own_searches: list[str],
    ):
        self.clock: Clock = clock
        self.word_filter: WordFilter = word_filter
        self.own_searches: list[str] = own_searches
        self.longer_share: float = 0.3
        self.letters: str = LETTERS_BY_LANGUAGE.get(
            language.partition('-')[0],
            LATIN_LETTERS,
        )
        self.input_timeout_ms: float = 10000.0
        self.click_timeout_ms: float = 8000.0

    async def _list_suggestions(self, suggestions: Locator) -> list[str]:
        """
        Return the suggestions under a field, none when the site gives none in time.
        """
        try:
            await suggestions.first.wait_for(timeout=2500.0)

        except PlaywrightError:
            return []

        await self.clock.pause(0.4, 1.3)

        return [
            ' '.join(text.split())
            for text in await suggestions.all_inner_texts()
        ]

    def _choose_suggestion(self, texts: list[str], typed: str) -> int | None:
        """
        Return the index of a suggestion that says more than what was typed, often a first one.
        """
        indexes: list[int] = [
            index
            for index, text in enumerate(texts[:8])
            if len(text) > len(typed.strip()) + 1
            and self.word_filter.is_wanted(text)
        ]

        if not indexes:
            return None

        return random.choices(
            indexes,
            [1 / (index + 2) for index in indexes],
        )[0]

    async def _pick(
        self,
        page: Page,
        suggestions: Locator,
        index: int,
    ):
        """
        Pick a suggestion with the mouse or with the arrow keys.
        """
        if random.random() < 0.55:
            await suggestions.nth(index).click(timeout=self.click_timeout_ms)
            return

        for _ in range(index + 1):
            await page.keyboard.press('ArrowDown')
            await self.clock.pause(0.08, 0.4)
        await self.clock.pause(0.2, 0.7)
        await page.keyboard.press('Enter')

    async def ask(
        self,
        page: Page,
        entry: Locator,
        suggestions: Locator,
        search: str,
    ):
        """
        Type a search and send it, a beginning like 'how to cook ' ends with a suggestion.
        """
        is_beginning: bool = search.endswith(' ')
        letter: str = ''
        if is_beginning and self.letters:
            letter = random.choice(self.letters)
        await entry.wait_for(timeout=self.input_timeout_ms)
        await entry.fill(search + letter, timeout=self.input_timeout_ms)
        index: int | None = None
        # A person who has typed 'weather tomorrow' takes 'weather tomorrow hourly' now and then.
        takes_longer: bool = (
            search not in self.own_searches
            and random.random() < self.longer_share
        )
        if is_beginning or takes_longer:
            index = self._choose_suggestion(
                texts=await self._list_suggestions(suggestions),
                typed=search + letter,
            )
        if index is not None:
            await self._pick(page=page, suggestions=suggestions, index=index)
            return

        if letter:
            await self.clock.pause(0.3, 1.0)
            await page.keyboard.press('Backspace')
        await self.clock.pause(0.2, 0.9)
        await page.keyboard.press('Enter')
