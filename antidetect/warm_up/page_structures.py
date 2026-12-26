from typing import NamedTuple

from patchright.async_api import ElementHandle


class SearchEngine(NamedTuple):
    """
    Search engine with the places of its page.
    """
    name: str
    url: str
    host_pattern: str
    entry: str
    suggestions: str
    results: str
    questions: str
    related: str


class SearchResult(NamedTuple):
    """
    Link of a search engine with the site that it names.
    """
    link: ElementHandle
    host: str


class PageLink(NamedTuple):
    """
    Link of a page with what says where it leads.
    """
    url: str
    text: str
    marks: str
    is_download: bool
    is_in_menu: bool
    is_ad: bool


class PageSight(NamedTuple):
    """
    Words of a page in the window and the place of the window on it.
    """
    word_count: int
    top_px: float
    height_px: float
    page_height_px: float
    width_px: float

    @property
    def is_at_end(self) -> bool:
        """
        Check if the last line of a page is in the window.
        """
        return self.top_px + self.height_px > self.page_height_px - 40.0


class VideoCard(NamedTuple):
    """
    Video of a list on YouTube.
    """
    title: str
    length_s: float


class PlayerState(NamedTuple):
    """
    State of the player of YouTube.
    """
    position_s: float
    duration_s: float
    is_paused: bool
    has_ended: bool
    is_ad: bool
    has_error: bool
