import re
from urllib.parse import SplitResult, unquote, urlsplit

from antidetect.warm_up.constants import (
    FILE_PATH_PATTERN,
    SPACELESS_PATTERN,
    UNSAFE_HOST_PATTERN,
    UNSAFE_LINK_PATTERN,
)
from antidetect.warm_up.page_structures import PageLink


class LinkFilter:
    """
    Choice of the links of a page that a guest can follow without any effect on the site.
    """

    def __init__(self, page_url: str):
        self.page_url: str = page_url.partition('#')[0]
        self.host: str = self.get_host(page_url)

    @staticmethod
    def get_host(url: str) -> str:
        """
        Return the host of an address: 'https://www.shop.example/a' -> 'shop.example'.
        """
        return (urlsplit(url).hostname or '').removeprefix('www.')

    def is_same_site(self, host: str) -> bool:
        """
        Check if a host is of the site: 'm.shop.example' and 'shop.example'.
        """
        return (
            host == self.host
            or host.endswith(f'.{self.host}')
            or self.host.endswith(f'.{host}')
        )

    def is_other_page(self, url: str) -> bool:
        """
        Check if an address is another page of the site: '/a#top' is not one for '/a'.
        """
        return (
            url.startswith('http')
            and url.partition('#')[0] != self.page_url
            and self.is_same_site(self.get_host(url))
        )

    @staticmethod
    def _list_words(link: PageLink, address: SplitResult) -> list[str]:
        """
        Return what names the purpose of a link: '/cart/add', 'action=delete', 'Sign in'.
        """
        # '/how-to-buy-a-used-car' is an article of a site, '/buy' is none.
        parts: list[str] = [
            part
            for part in unquote(address.path).split('/')
            if len(re.split(r'[-_+ ]', part)) < 4
        ]
        words: list[str] = [*parts, unquote(address.query), link.marks]
        if len(link.text.split()) < 4:
            words.append(link.text)

        return words

    def is_safe(self, link: PageLink) -> bool:
        """
        Check if a link leads to another page of the site that only shows something.
        """
        try:
            address: SplitResult = urlsplit(link.url)
            host: str = self.get_host(link.url)

        except ValueError:
            # 'https://[shop.example/': 'Invalid IPv6 URL'.
            return False

        if address.scheme not in ('http', 'https') or link.is_download or link.is_ad:
            return False

        if not self.is_other_page(link.url):
            return False

        # 'abo.spiegel.de' and 'shop.geo.de' of a site sell something.
        is_shop: bool = bool(re.match(UNSAFE_HOST_PATTERN, host))
        if is_shop and host != self.host:
            return False

        if re.search(FILE_PATH_PATTERN, address.path, re.IGNORECASE):
            return False

        return not any(
            re.search(UNSAFE_LINK_PATTERN, words, re.IGNORECASE)
            for words in self._list_words(link=link, address=address)
        )

    def is_article(self, link: PageLink) -> bool:
        """
        Check if a safe link has the title of an article: 'Ten easy dinners for a rainy day'.
        """
        # A Japanese title has no spaces: '簡単な夕食のレシピ'.
        sign_count: int = len(re.findall(SPACELESS_PATTERN, link.text))
        is_title: bool = len(link.text.split()) >= 4 or sign_count >= 8

        return is_title and not link.is_in_menu and self.is_safe(link)
