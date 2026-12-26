import re
from datetime import UTC, date, datetime, timedelta
from math import inf
from pathlib import Path
from time import monotonic

import aiohttp
from loguru import logger

from antidetect.abs_install import AbsInstallation
from antidetect.constants import PACKAGE_NAME
from antidetect.gui.constants import (
    CHANGELOG_BULLET_PATTERN,
    CHANGELOG_DATE_PATTERN,
    CHANGELOG_FENCE_PATTERN,
    CHANGELOG_FILE,
    CHANGELOG_HEADING_PATTERN,
    CHANGELOG_LINK_PATTERN,
    CHANGELOG_URL,
    CHANGELOG_VERSION_PATTERN,
)
from antidetect.gui.structures import (
    ChangelogNote,
    ChangelogRelease,
    ChangelogSection,
)
from antidetect.store import Store
from antidetect.structures import utc_now


class ChangelogParser:
    """
    Released versions of a CHANGELOG.md, the newest first as in the file.
    """

    def __init__(self):
        self.releases: list[ChangelogRelease] = []
        self.is_released: bool = False
        self.is_code: bool = False
        self.is_note_open: bool = False

    @staticmethod
    def _cut_comments(text: str) -> str:
        """
        Cut the HTML comments: 'a <!-- b --> c' -> 'a  c'.
        """
        head, *parts = text.split('<!--')

        return head + ''.join(part.partition('-->')[2] for part in parts)

    @staticmethod
    def _parse_day(title: str) -> date | None:
        """
        Parse the day of a version: '[5.3.0] - 2026-12-25' -> date(2026, 12, 25).
        """
        day_match: re.Match[str] | None = re.search(
            CHANGELOG_DATE_PATTERN,
            title,
        )
        try:
            return date.fromisoformat(day_match[0]) if day_match else None

        except ValueError:
            return None

    def _open_version(self, title: str):
        """
        Start the version of a title, the text below '[Unreleased]' belongs to none.
        """
        version_match: re.Match[str] | None = re.match(
            CHANGELOG_VERSION_PATTERN,
            title,
        )
        is_out: bool = 'unreleased' not in title.casefold()
        self.is_released = version_match is not None and is_out
        if self.is_released:
            self.releases.append(ChangelogRelease(
                version=version_match[1],
                released_on=self._parse_day(title),
                sections=[],
            ))

    def _open_section(self, title: str):
        """
        Start the section of a title such as 'Added'.
        """
        section: ChangelogSection = ChangelogSection(title=title, notes=[])
        self.releases[-1].sections.append(section)

    def _add_note(self, text: str, is_change: bool = False):
        """
        Add a note below the last title of the last version.
        """
        if not self.releases[-1].sections:
            self._open_section('')
        notes: list[ChangelogNote] = self.releases[-1].sections[-1].notes
        notes.append(ChangelogNote(text=text, is_change=is_change))

    def _go_on(self, text: str):
        """
        Add the next line of the last note.
        """
        notes: list[ChangelogNote] = self.releases[-1].sections[-1].notes
        notes[-1] = notes[-1]._replace(text=f'{notes[-1].text} {text}')

    def _parse_title(self, level: int, title: str):
        """
        Parse a title: '## [5.3.0] - 2026-12-25', '### Added' or a smaller one.
        """
        self.is_note_open = False
        if level < 3:
            self._open_version(title)
        elif not self.is_released:
            return
        elif level == 3:
            self._open_section(title)
        else:
            self._add_note(f'**{title}**')

    def _parse_text(self, text: str):
        """
        Parse a line below the title of a version.
        """
        # '', '---' and '[5.3.0]: https://...' show nothing on GitHub.
        is_empty: bool = not any(map(str.isalnum, text))
        if is_empty or re.match(CHANGELOG_LINK_PATTERN, text):
            self.is_note_open = False
            return

        bullet_match: re.Match[str] | None = re.match(
            CHANGELOG_BULLET_PATTERN,
            text,
        )
        if bullet_match:
            self._add_note(text=bullet_match[1], is_change=True)
        elif self.is_note_open:
            self._go_on(text)
        else:
            self._add_note(text)
        self.is_note_open = True

    def _parse_line(self, line: str):
        """
        Parse a line of the file, a line of code is a note of its own.
        """
        text: str = line.strip()
        if re.match(CHANGELOG_FENCE_PATTERN, text):
            self.is_code = not self.is_code
            self.is_note_open = False
            return

        heading_match: re.Match[str] | None = re.match(
            CHANGELOG_HEADING_PATTERN,
            line,
        )
        if self.is_code:
            if self.is_released and text:
                self._add_note(f'`` {text} ``')
        elif heading_match:
            self._parse_title(
                level=len(heading_match[1]),
                title=heading_match[2],
            )
        elif self.is_released:
            self._parse_text(text)

    def parse(self, text: str) -> list[ChangelogRelease]:
        """
        Parse the text of a file.
        """
        for line in self._cut_comments(text).splitlines():
            self._parse_line(line)

        return self.releases


class Changelog:
    """
    Changes of every version, from GitHub or the last text of them on this computer.
    """

    def __init__(self, data_path: Path):
        self.saved_path: Path = data_path / CHANGELOG_FILE
        self.package_path: Path = Path(__file__).with_name(CHANGELOG_FILE)
        self.timeout_s: float = 10.0
        self.pause_s: float = 60.0
        self.max_age: timedelta = timedelta(hours=4)
        self.releases: list[ChangelogRelease] = []
        self.fetched_at: datetime | None = None
        self.asked_at: float = -inf
        self.error: str = ''
        self._load()

    @staticmethod
    def _find_newest(releases: list[ChangelogRelease]) -> tuple[int, ...]:
        """
        Return the numbers of the newest version, () without any.
        """
        return max(
            (Store.parse_version(release.version) for release in releases),
            default=(),
        )

    @staticmethod
    def _read(path: Path) -> list[ChangelogRelease]:
        """
        Read the versions of a file, none of a missing one.
        """
        try:
            text: str = path.read_text(encoding='utf-8-sig', errors='replace')

        except OSError:
            return []

        return ChangelogParser().parse(text)

    def names(self, version: str) -> bool:
        """
        Check if the text is new enough to say something about a version.
        """
        newest: tuple[int, ...] = self._find_newest(self.releases)

        return newest >= Store.parse_version(version)

    def _take(
        self,
        releases: list[ChangelogRelease],
        fetched_at: datetime,
    ) -> bool:
        """
        Take the versions of another text unless it is older than the one here.
        """
        newest: tuple[int, ...] = self._find_newest(self.releases)
        if not releases or self._find_newest(releases) < newest:
            return False

        self.releases = releases
        self.fetched_at = fetched_at

        return True

    def _load(self):
        """
        Load the text that came with the app or the last one of GitHub.
        """
        self.releases = self._read(self.package_path)
        saved: list[ChangelogRelease] = self._read(self.saved_path)
        if saved:
            written_at_s: float = self.saved_path.stat().st_mtime
            self._take(
                releases=saved,
                fetched_at=datetime.fromtimestamp(written_at_s, UTC),
            )

    def _save(self, text: str):
        """
        Keep a text of GitHub for the days without internet.
        """
        try:
            Store.write_atomic(path=self.saved_path, text=text)

        except OSError as error:
            logger.warning('Changelog not saved', error=str(error))

    async def _request(self) -> str:
        """
        Request the file of the main branch.
        """
        async with (
            aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=self.timeout_s),
                headers={'User-Agent': PACKAGE_NAME},
            ) as session,
            session.get(CHANGELOG_URL) as response,
        ):
            response.raise_for_status()

            return await response.text(encoding='utf-8-sig', errors='replace')

    async def fetch(self):
        """
        Fetch the text from GitHub, or keep the reason why it did not come.
        """
        self.asked_at = monotonic()
        try:
            text: str = await self._request()

        except (aiohttp.ClientError, TimeoutError) as error:
            self.error = AbsInstallation.describe_failure(error)
            return

        releases: list[ChangelogRelease] = ChangelogParser().parse(text)
        self.error = '' if releases else 'GitHub answered with a page without versions'
        # GitHub answers 'cache-control: max-age=300', a text of the package can be newer.
        if self._take(releases=releases, fetched_at=utc_now()):
            self._save(text)

    def list_releases(
        self,
        after: str = '',
        newest: str = '',
    ) -> list[ChangelogRelease]:
        """
        Return the versions that came after one version, up to another one.
        """
        first: tuple[int, ...] = Store.parse_version(after)
        last: tuple[int, ...] = self._find_newest(self.releases)
        if newest:
            last = Store.parse_version(newest)

        return [
            release
            for release in self.releases
            if first < Store.parse_version(release.version) <= last
        ]

    def is_outdated(self, version: str) -> bool:
        """
        Check if GitHub can have a newer text or one that names a version.
        """
        if not self.fetched_at or not self.names(version):
            return True

        return utc_now() - self.fetched_at > self.max_age

    def is_due(self, version: str) -> bool:
        """
        Check if the app asks GitHub by itself now, once a minute at most.
        """
        has_paused: bool = monotonic() - self.asked_at >= self.pause_s

        return has_paused and self.is_outdated(version)
