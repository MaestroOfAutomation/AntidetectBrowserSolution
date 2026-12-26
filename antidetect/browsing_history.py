import asyncio
import os
import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from antidetect.constants import (
    CHECK_COPY_PREFIX,
    CHROME_EPOCH_OFFSET_US,
    DAMAGED_OWN_VISITS_TEXT,
    NO_VISITS_MADE_TEXT,
    OPEN_ELSEWHERE_TEXT,
    TYPED_VISIT,
    VISITS_FILE,
)
from antidetect.copy_browser import CopyBrowser
from antidetect.leftovers import Leftovers, finish
from antidetect.store import Store
from antidetect.structures import Profile, SiteVisit


class VisitsLockedError(RuntimeError):
    """
    Another program works with the history file of a profile.
    """


class BrowsingHistory:
    """
    Pages that the browser of a closed profile remembers, in its file 'Default/History'.
    """

    def __init__(self, store: Store):
        self.store: Store = store
        self.copy_browser: CopyBrowser = CopyBrowser(store)
        self.copy_slots: asyncio.Semaphore = asyncio.Semaphore(3)
        self.lock_wait_s: float = 1.0

    @staticmethod
    def _find_page(
        connection: sqlite3.Connection,
        url: str,
    ) -> tuple[int, set[int]]:
        """
        Find the id of a page and the times of its visits, a new page gets a row.
        """
        row: tuple[int] | None = connection.execute(
            'SELECT id FROM urls WHERE url = ?',
            (url,),
        ).fetchone()
        if not row:
            cursor: sqlite3.Cursor = connection.execute(
                "INSERT INTO urls (url, title, last_visit_time) VALUES (?, '', 0)",
                (url,),
            )
            return cursor.lastrowid, set()

        times: set[int] = {
            time_us
            for (time_us,) in connection.execute(
                'SELECT visit_time FROM visits WHERE url = ?',
                row,
            )
        }

        return row[0], times

    @staticmethod
    def _add_visits(
        connection: sqlite3.Connection,
        page_id: int,
        visits: list[SiteVisit],
    ):
        """
        Add visits of a page as Chrome writes those of a page that nothing has led to.
        """
        connection.executemany(
            'INSERT INTO visits (url, visit_time, from_visit, transition, segment_id) '
            'VALUES (?, ?, 0, ?, 0)',
            [
                (
                    page_id,
                    visit.time_us + CHROME_EPOCH_OFFSET_US,
                    visit.transition,
                )
                for visit in visits
            ],
        )
        last_visit: SiteVisit = max(visits, key=lambda visit: visit.time_us)
        connection.execute(
            "UPDATE urls SET title = CASE title WHEN '' THEN ? ELSE title END, "
            'visit_count = visit_count + ?, typed_count = typed_count + ?, '
            'last_visit_time = MAX(last_visit_time, ?) WHERE id = ?',
            (
                last_visit.title,
                len(visits),
                sum(visit.transition == TYPED_VISIT for visit in visits),
                last_visit.time_us + CHROME_EPOCH_OFFSET_US,
                page_id,
            ),
        )

    @staticmethod
    def _explain(
        profile: Profile,
        path: Path,
        error: sqlite3.DatabaseError,
    ) -> VisitsLockedError | OSError:
        """
        Return the reason of SQLite in the words of a person.
        """
        # 'SQLITE_IOERR_WRITE' is 778, its low byte is the plain 'SQLITE_IOERR', 10.
        code: int = error.sqlite_errorcode & 0xFF
        # An open Chrome holds the file, on Windows so that nobody else can open it.
        if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_CANTOPEN):
            return VisitsLockedError(
                OPEN_ELSEWHERE_TEXT.format(profile=profile.name),
            )

        if code in (
            sqlite3.SQLITE_CORRUPT,
            sqlite3.SQLITE_ERROR,
            sqlite3.SQLITE_NOTADB,
        ):
            return OSError(
                DAMAGED_OWN_VISITS_TEXT.format(profile=profile.name, path=path),
            )

        return OSError(f'The history was not saved: {error}')

    def _write(
        self,
        profile: Profile,
        path: Path,
        visits: list[SiteVisit],
    ) -> int:
        """
        Write visits into a history file and return how many of them are new.
        """
        visits_by_url: dict[str, list[SiteVisit]] = {}
        shift_us: int = CHROME_EPOCH_OFFSET_US
        visit_by_key: dict[tuple[str, int], SiteVisit] = {
            (visit.url, visit.time_us): visit
            for visit in visits
        }
        for visit in visit_by_key.values():
            visits_by_url.setdefault(visit.url, []).append(visit)
        saved_count: int = 0
        try:
            with (
                closing(
                    sqlite3.connect(path, timeout=self.lock_wait_s),
                ) as connection,
                connection,
            ):
                connection.execute('BEGIN IMMEDIATE')
                for url, page_visits in visits_by_url.items():
                    page_id, known_times = self._find_page(connection, url)
                    new_visits: list[SiteVisit] = [
                        visit
                        for visit in page_visits
                        if visit.time_us + shift_us not in known_times
                    ]
                    if new_visits:
                        self._add_visits(
                            connection=connection,
                            page_id=page_id,
                            visits=new_visits,
                        )
                    saved_count += len(new_visits)

        except sqlite3.DatabaseError as error:
            raise self._explain(
                profile=profile,
                path=path,
                error=error,
            ) from error

        return saved_count

    @staticmethod
    def _put(profile: Profile, copied_path: Path, path: Path):
        """
        Put the first history file of a profile into its folder.
        """
        new_path: Path = path.with_name(f'{path.name}.new')
        new_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(copied_path, new_path)
        new_path.chmod(0o600)
        if path.exists():
            new_path.unlink()
            raise VisitsLockedError(
                OPEN_ELSEWHERE_TEXT.format(profile=profile.name),
            )

        # SQLite writes the pages of a left 'History-journal' into the new file.
        path.with_name(f'{path.name}-journal').unlink(missing_ok=True)
        os.replace(new_path, path)

    async def _save_first(
        self,
        profile: Profile,
        path: Path,
        visits: list[SiteVisit],
    ) -> int:
        """
        Save visits in a file that the browser of a profile makes in another folder.
        """
        copy_path: Path = Path(tempfile.mkdtemp(prefix=CHECK_COPY_PREFIX))
        try:
            # Chrome makes 'Default/History' at its start, each version with other columns.
            async with (
                self.copy_slots,
                self.copy_browser.open_copy(
                    profile=profile,
                    copy_path=copy_path,
                ),
            ):
                pass
            copied_path: Path = copy_path / VISITS_FILE
            if not copied_path.exists():
                raise OSError(NO_VISITS_MADE_TEXT.format(profile=profile.name))

            saved_count: int = await finish(
                asyncio.to_thread(
                    self._write,
                    profile=profile,
                    path=copied_path,
                    visits=visits,
                ),
            )
            await finish(
                asyncio.to_thread(
                    self._put,
                    profile=profile,
                    copied_path=copied_path,
                    path=path,
                ),
            )

            return saved_count

        finally:
            await finish(
                asyncio.to_thread(Leftovers.delete_copy, copy_path),
            )

    async def save(self, profile: Profile, visits: list[SiteVisit]) -> int:
        """
        Add visits to the history of a closed profile and return how many of them are new.
        """
        path: Path = self.store.determine_browser_path(profile) / VISITS_FILE
        if not path.exists():
            return await self._save_first(
                profile=profile,
                path=path,
                visits=visits,
            )

        return await finish(
            asyncio.to_thread(
                self._write,
                profile=profile,
                path=path,
                visits=visits,
            ),
        )
