import asyncio
import json
import re
import shutil
import sqlite3
import tempfile
import zipfile
import zlib
from collections.abc import AsyncIterable, Iterable, Iterator
from contextlib import closing
from functools import partial
from pathlib import Path
from time import time

from pydantic import JsonValue

from antidetect.constants import (
    ARCHIVE_MARK,
    CHECK_COPY_PREFIX,
    CHROME_EPOCH_OFFSET_US,
    CHROME_VISITS_QUERY,
    CLOSED_VISITS_TEXT,
    DAMAGED_VISITS_TEXT,
    DATABASE_MARK,
    ENCRYPTED_VISITS_TEXT,
    FIREFOX_VISITS_QUERY,
    LINK_VISIT,
    NO_VISITS_TEXT,
    TYPED_VISIT,
    VISIT_AGE_LIMIT_US,
    VISIT_ARCHIVE_TEXT,
    VISIT_BY_FIREFOX_TYPE,
    VISIT_FILE_SIZE_LIMIT,
    VISIT_FOLDER_TEXT,
    VISIT_KIND_MASK,
    WEB_ADDRESS_PATTERN,
)
from antidetect.leftovers import finish
from antidetect.structures import ParsedVisits, SiteVisit

# Chrome and an export give these of a visit: address, title, time in microseconds, transition.
RawVisit = tuple[JsonValue, JsonValue, JsonValue, int]


class VisitFormatError(ValueError):
    """
    File without browsing history in a known format.
    """


class VisitFileParser:
    """
    Parser of the browsing history that a browser keeps or exports.
    """

    def __init__(self):
        self.now_us: int = int(time() * 1_000_000)

    @staticmethod
    def describe_count(count: int) -> str:
        """
        Return a number of visits with its noun: '1 visit', '4,120 visits'.
        """
        return f'{count:,} {"visit" if count == 1 else "visits"}'

    @staticmethod
    def _parse_address(raw_url: JsonValue) -> str | None:
        """
        Parse the address of a page: 'https://Shop.example' -> 'https://shop.example/'.
        """
        if not isinstance(raw_url, str):
            return None

        address: re.Match[str] | None = re.fullmatch(
            WEB_ADDRESS_PATTERN,
            raw_url,
            re.IGNORECASE,
        )
        if not address:
            return None

        # Chrome finds a page by its whole address, and it writes the slash after a host.
        scheme, host, path = address.groups(default='')
        slash: str = '' if path.startswith('/') else '/'

        return f'{scheme.lower()}://{host.lower()}{slash}{path}'

    def _sort_out(self, raw_visits: Iterable[RawVisit]) -> ParsedVisits:
        """
        Sort out the visits that no browser keeps: those of old days and of 'chrome://settings'.
        """
        visits: list[SiteVisit] = []
        old_count: int = 0
        wrong_count: int = 0
        for raw_url, raw_title, time_us, transition in raw_visits:
            url: str | None = self._parse_address(raw_url)
            is_time: bool = (
                isinstance(time_us, (int, float))
                and 0 < time_us <= self.now_us
            )
            if not url or not is_time:
                wrong_count += 1
                continue

            if self.now_us - time_us > VISIT_AGE_LIMIT_US:
                old_count += 1
                continue

            title: str = raw_title if isinstance(raw_title, str) else ''
            visits.append(SiteVisit(
                url=url,
                # A site can cut its title in half of an emoji: '"Shop \ud83d"' in JSON.
                title=title.encode(errors='replace').decode(),
                time_us=int(time_us),
                transition=transition,
            ))

        return ParsedVisits(
            visits=visits,
            old_count=old_count,
            wrong_count=wrong_count,
        )

    def _parse_tables(self, connection: sqlite3.Connection) -> ParsedVisits:
        """
        Parse the tables 'urls' and 'visits' of Chrome, or those of Firefox.
        """
        names: set[str] = {
            name
            for (name,) in connection.execute('SELECT name FROM sqlite_master')
        }
        if {'urls', 'visits'} <= names:
            return self._sort_out(
                (
                    url,
                    title,
                    time_us - CHROME_EPOCH_OFFSET_US,
                    transition & VISIT_KIND_MASK | LINK_VISIT,
                )
                for url, title, time_us, transition in connection.execute(
                    CHROME_VISITS_QUERY,
                )
            )

        if {'moz_places', 'moz_historyvisits'} <= names:
            return self._sort_out(
                (
                    url,
                    title,
                    time_us,
                    VISIT_BY_FIREFOX_TYPE.get(visit_type, LINK_VISIT),
                )
                for url, title, time_us, visit_type in connection.execute(
                    FIREFOX_VISITS_QUERY,
                )
            )

        raise VisitFormatError(NO_VISITS_TEXT)

    def _parse_database(self, path: Path) -> ParsedVisits:
        """
        Parse the history file of a browser, also of one that is open.
        """
        with tempfile.TemporaryDirectory(
            prefix=CHECK_COPY_PREFIX,
            ignore_cleanup_errors=True,
        ) as folder:
            copy_path: Path = Path(folder) / 'history'
            # An open Chrome lets nobody read the file, 'database is locked', but it can be copied.
            # Firefox keeps the last pages in 'places.sqlite-wal'.
            for suffix in ('', '-journal', '-wal'):
                file_path: Path = path.with_name(f'{path.name}{suffix}')
                if file_path.exists():
                    shutil.copyfile(
                        file_path,
                        copy_path.with_name(f'{copy_path.name}{suffix}'),
                    )
            # A damaged file has a time that is no number, or a wrong byte in the name of a table,
            # which SQLite puts into its error: "'utf-8' codec can't decode byte 0xff".
            try:
                with closing(sqlite3.connect(copy_path)) as connection:
                    # Firefox cuts a title after 4096 bytes, also in half of a letter: b'\xd0'.
                    connection.text_factory = partial(
                        str,
                        encoding='utf-8',
                        errors='replace',
                    )

                    return self._parse_tables(connection)

            except (
                sqlite3.DatabaseError,
                TypeError,
                UnicodeDecodeError,
            ) as error:
                raise VisitFormatError(DAMAGED_VISITS_TEXT) from error

    @staticmethod
    def _list_takeout(items: list[JsonValue]) -> Iterator[RawVisit]:
        """
        List [{"title": ..., "url": ..., "time_usec": 1667503593885490, "page_transition": "LINK"}].
        """
        for item in items:
            if isinstance(item, dict):
                is_typed: bool = item.get('page_transition') == 'TYPED'
                yield (
                    item.get('url'),
                    item.get('title'),
                    item.get('time_usec'),
                    TYPED_VISIT if is_typed else LINK_VISIT,
                )

    @staticmethod
    def _list_safari(items: list[JsonValue]) -> Iterator[RawVisit]:
        """
        List [{"url": "https://www.apple.com/maps/", "time_usec": 1722367302951310, "title": ...}].
        """
        for item in items:
            # The first page of a redirect has the address of the next one in 'destination_url'.
            if isinstance(item, dict) and not item.get('destination_url'):
                yield (
                    item.get('url'),
                    item.get('title'),
                    item.get('time_usec'),
                    LINK_VISIT,
                )

    @staticmethod
    def _list_extension(items: list[JsonValue]) -> Iterator[RawVisit]:
        """
        List [{"url": ..., "title": ..., "lastVisitTime": 1798281631360.4, "typedCount": 0, ...}].
        """
        for item in items:
            if not isinstance(item, dict):
                continue

            time_ms: JsonValue = item.get('lastVisitTime')
            is_number: bool = isinstance(time_ms, (int, float))
            yield (
                item.get('url'),
                item.get('title'),
                time_ms * 1000 if is_number else None,
                TYPED_VISIT if item.get('typedCount') else LINK_VISIT,
            )

    @staticmethod
    def _join(histories: Iterable[ParsedVisits | None]) -> ParsedVisits | None:
        """
        Join the histories of several people, None without any.
        """
        parsed: list[ParsedVisits] = list(filter(None, histories))
        if not parsed:
            return None

        return ParsedVisits(
            visits=[visit for history in parsed for visit in history.visits],
            old_count=sum(history.old_count for history in parsed),
            wrong_count=sum(history.wrong_count for history in parsed),
        )

    def _parse_export(self, export: JsonValue) -> ParsedVisits | None:
        """
        Parse the export of Google Takeout or of Safari.
        """
        if not isinstance(export, dict):
            return None

        pages: JsonValue = export.get('Browser History')
        if isinstance(pages, list):
            # ["Your data is encrypted and cannot be exported"]
            if pages and not any(isinstance(page, dict) for page in pages):
                raise VisitFormatError(ENCRYPTED_VISITS_TEXT)

            return self._sort_out(self._list_takeout(pages))

        pages = export.get('history')
        if isinstance(pages, list):
            return self._sort_out(self._list_safari(pages))

        return None

    def _parse_json(self, content: bytes) -> ParsedVisits | None:
        """
        Parse an export, a list of them or the pages of an extension with 'chrome.history'.
        """
        try:
            history: JsonValue = json.loads(content)

        except (RecursionError, ValueError):
            return None

        items: list[JsonValue] = [history]
        if isinstance(history, list):
            items = history
        is_extension: bool = any(
            isinstance(item, dict) and 'lastVisitTime' in item
            for item in items
        )
        if is_extension:
            return self._sort_out(self._list_extension(items))

        return self._join(map(self._parse_export, items))

    def _parse_archive(self, path: Path) -> ParsedVisits | None:
        """
        Parse the archive of an export: 'Takeout/Chrome/History.json', the names are translated.
        """
        # An archive with a password: 'RuntimeError: File is encrypted, password required'.
        try:
            with zipfile.ZipFile(path) as archive:
                # Google Takeout can have gigabytes of JSON of other products beside Chrome, and
                # Safari has a history for each of its profiles.
                names: list[str] = [
                    item.filename
                    for item in archive.infolist()
                    if item.filename.lower().endswith('.json')
                    and item.file_size <= VISIT_FILE_SIZE_LIMIT
                ]
                chrome_names: list[str] = [
                    name
                    for name in names
                    if '/Chrome/' in name
                ]

                return self._join(
                    self._parse_json(archive.read(name))
                    for name in chrome_names or names
                )

        except VisitFormatError:
            raise

        except (
            EOFError,
            OSError,
            RuntimeError,
            ValueError,
            zipfile.BadZipFile,
            zlib.error,
        ) as error:
            raise VisitFormatError(VISIT_ARCHIVE_TEXT) from error

    def parse_file(self, path: Path) -> ParsedVisits:
        """
        Parse a history file, a database, JSON or an archive with it.
        """
        if path.is_dir():
            raise VisitFormatError(VISIT_FOLDER_TEXT)

        try:
            with path.open('rb') as file:
                mark: bytes = file.read(len(DATABASE_MARK))
            if mark == DATABASE_MARK:
                return self._parse_database(path)

            parsed: ParsedVisits | None
            if mark.startswith(ARCHIVE_MARK):
                parsed = self._parse_archive(path)
            else:
                parsed = self._parse_json(path.read_bytes())

        except PermissionError as error:
            raise VisitFormatError(
                CLOSED_VISITS_TEXT.format(reason=error.strerror),
            ) from error

        if not parsed:
            raise VisitFormatError(NO_VISITS_TEXT)

        return parsed

    async def parse_chunks(self, chunks: AsyncIterable[bytes]) -> ParsedVisits:
        """
        Parse a history file that comes in parts.
        """
        with tempfile.TemporaryDirectory(
            prefix=CHECK_COPY_PREFIX,
            ignore_cleanup_errors=True,
        ) as folder:
            path: Path = Path(folder) / 'uploaded'
            with path.open('wb') as file:
                async for chunk in chunks:
                    file.write(chunk)

            return await finish(asyncio.to_thread(self.parse_file, path))
