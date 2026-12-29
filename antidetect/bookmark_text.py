import re
from html.parser import HTMLParser

from yarl import URL

from antidetect.constants import (
    BOOKMARK_FOLDER_SEPARATOR,
    BOOKMARK_HOST_PATTERN,
    BOOKMARK_LIMIT,
    BOOKMARK_LINE_PATTERN,
)
from antidetect.structures import SharedLink


class BookmarkPageReader(HTMLParser):
    """
    Reader of the page that 'Export bookmarks' of a browser saves.
    """

    def __init__(self):
        super().__init__()
        self.links: list[tuple[str, str, str]] = []
        self.folders: list[str] = []
        self.next_folder: str = ''
        self.is_bar: bool = False
        self.url: str = ''
        self.words: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]):
        """
        Open a folder or a link: '<DT><H3>Shops</H3><DL><p><DT><A HREF="https://a.example">A</A>'.
        """
        value_by_name: dict[str, str] = {
            name: value or ''
            for name, value in attrs
        }
        if tag == 'dl':
            self.folders.append(self.next_folder)
            self.next_folder = ''
        elif tag == 'h3':
            self.is_bar = 'personal_toolbar_folder' in value_by_name
            self.words = []
        elif tag == 'a':
            self.url = value_by_name.get('href', '')
            self.words = []

    def handle_data(self, data: str):
        """
        Collect the title of a folder or of a link.
        """
        self.words.append(data)

    def handle_endtag(self, tag: str):
        """
        Close a folder or a link.
        """
        title: str = ' '.join(''.join(self.words).split())
        if tag == 'dl' and self.folders:
            self.folders.pop()
        elif tag == 'h3':
            self.next_folder = '' if self.is_bar else title
        elif tag == 'a':
            folder: str = BOOKMARK_FOLDER_SEPARATOR.join(
                filter(None, self.folders),
            )
            self.links.append((title, self.url, folder))


class BookmarkText:
    """
    Bookmarks as lines of a text, a line without a link is a folder.
    """

    @staticmethod
    def _parse_url(address: str) -> str | None:
        """
        Return a link the way Chrome writes it: 'shop.example' -> 'https://shop.example/'.
        """
        if '://' not in address:
            address = f'https://{address}'
        try:
            # 'https://shop.example?id=7' has no slash that Chrome would add.
            url: URL = URL(re.sub(r'(://[^/?#]+)(?=[?#]|$)', r'\1/', address))

        except ValueError:
            return None

        if url.scheme not in ('http', 'https', 'chrome') or not url.host:
            return None

        return str(url)

    @classmethod
    def _generate_link(
        cls,
        title: str,
        address: str,
        folder: str,
    ) -> SharedLink | None:
        """
        Generate a bookmark, one without a title is called by its site.
        """
        url: str | None = cls._parse_url(address)
        if not url:
            return None

        host: str = URL(url).host.removeprefix('www.')

        return SharedLink(title=title.strip() or host, url=url, folder=folder)

    @staticmethod
    def _parse_folder(line: str) -> str:
        """
        Parse the name of a folder: 'Shops / Germany:' -> 'Shops / Germany'.
        """
        names: list[str] = re.split(r'\s+/\s+', line.strip(' :/'))

        return BOOKMARK_FOLDER_SEPARATOR.join(filter(None, names))

    @classmethod
    def _parse_link(cls, line: str, folder: str) -> SharedLink | None:
        """
        Parse a line with a link, a folder can look like a site: 'Node.js:'.
        """
        found: re.Match[str] | None = (
            re.fullmatch(BOOKMARK_LINE_PATTERN, line, re.IGNORECASE)
            or re.fullmatch(BOOKMARK_HOST_PATTERN, line, re.IGNORECASE)
        )
        if not found or line.endswith(':'):
            return None

        return cls._generate_link(
            title=(found['title'] or '').rstrip(' :'),
            address=found['url'],
            folder=folder,
        )

    @staticmethod
    def split_folder(folder: str) -> tuple[str, ...]:
        """
        Return the names on the way to a folder: 'Shops / Germany' -> ('Shops', 'Germany').
        """
        return tuple(filter(None, folder.split(BOOKMARK_FOLDER_SEPARATOR)))

    @classmethod
    def is_too_long(cls, links: list[SharedLink]) -> bool:
        """
        Check if a list has more bookmarks and folders than profiles take.
        """
        ways: set[tuple[str, ...]] = set()
        for link in links:
            way: tuple[str, ...] = cls.split_folder(link.folder)
            ways.update(way[:length] for length in range(1, len(way) + 1))

        return len(links) + len(ways) > BOOKMARK_LIMIT

    @classmethod
    def parse(cls, text: str) -> list[SharedLink]:
        """
        Parse the lines of a person into bookmarks, a link belongs to the folder above it.
        """
        links: list[SharedLink] = []
        folder: str = ''
        for line in map(str.strip, text.splitlines()):
            link: SharedLink | None = cls._parse_link(line=line, folder=folder)
            if link:
                links.append(link)
            elif line and '://' not in line:
                folder = cls._parse_folder(line)

        return links

    @classmethod
    def find_unknown_lines(cls, text: str) -> dict[int, str]:
        """
        Find the lines whose link is not understood: {3: 'Shop https://shop.example hello'}.
        """
        lines: map[str] = map(str.strip, text.splitlines())

        return {
            number: line
            for number, line in enumerate(lines, start=1)
            if '://' in line and not cls._parse_link(line=line, folder='')
        }

    @classmethod
    def parse_page(cls, content: bytes) -> list[SharedLink]:
        """
        Parse the page that a browser exports, without bookmarks that run a script.
        """
        reader: BookmarkPageReader = BookmarkPageReader()
        reader.feed(content.decode('utf-8-sig', errors='replace'))
        links: list[SharedLink | None] = [
            cls._generate_link(title=title, address=address, folder=folder)
            for title, address, folder in reader.links
            if '://' in address
        ]

        return list(filter(None, links))

    @staticmethod
    def _generate_line(link: SharedLink) -> str:
        """
        Generate the line of a bookmark, without a title that is only its site.
        """
        if link.title == URL(link.url).host.removeprefix('www.'):
            return link.url

        return f'{link.title} {link.url}'

    @classmethod
    def generate(cls, links: list[SharedLink]) -> str:
        """
        Generate the text of bookmarks, those without a folder come first.
        """
        lines_by_folder: dict[str, list[str]] = {'': []}
        for link in links:
            lines: list[str] = lines_by_folder.setdefault(link.folder, [])
            lines.append(cls._generate_line(link))
        parts: list[str] = [
            '\n'.join([f'{folder}:', *lines] if folder else lines)
            for folder, lines in lines_by_folder.items()
            if lines
        ]

        return '\n\n'.join(parts)
