import asyncio
from collections.abc import Callable
from pathlib import Path
from time import monotonic

from antidetect.ai.constants import (
    ACTIVE_STATUSES,
    HELD_FILE_TEXT,
    MAX_STEM_BYTES,
    RESERVED_NAME_PATTERN,
    UNSAFE_NAME_PATTERN,
)
from antidetect.ai.page_reader import PageReader
from antidetect.ai.structures import AiRun, EntryKind, RunEntry, RunStatus
from antidetect.downloads import DownloadError, SiteDownload, SiteDownloads


class RunFiles:
    """
    Files that the tabs of a run download, a copy of each stays with its result.
    """

    def __init__(
        self,
        run: AiRun,
        reader: PageReader,
        downloads: SiteDownloads,
        folder: Path,
        on_change: Callable[[], None],
        is_page_taken: Callable[[], bool] = lambda: False,
    ):
        self.run: AiRun = run
        self.is_page_taken: Callable[[], bool] = is_page_taken
        self.reader: PageReader = reader
        self.downloads: SiteDownloads = downloads
        self.folder: Path = folder
        self.on_change: Callable[[], None] = on_change
        self.taken_names: set[str] = {name.casefold() for name in run.files}
        self.download_by_taking: dict[asyncio.Task[None], SiteDownload] = {}
        self.max_wait_s: float = 600.0
        self.check_interval_s: float = 0.5

    @staticmethod
    def clean_name(raw_name: str) -> str:
        """
        Return a name that every system takes: '../../a:b.pdf' -> 'a_b.pdf'.
        """
        name: str = raw_name.replace('\\', '/').rpartition('/')[2]
        name = UNSAFE_NAME_PATTERN.sub('_', name).strip(' .')
        # Windows keeps 'con', 'nul.txt' and 'com1' for its devices.
        if RESERVED_NAME_PATTERN.match(name):
            name = f'_{name}'
        path: Path = Path(name or 'download')
        stem: str = path.stem.encode()[:MAX_STEM_BYTES].decode(errors='ignore')

        return f'{stem}{path.suffix[:20]}'

    def _choose_name(self, raw_name: str) -> str:
        """
        Return a name that no other file of the run has: 'report.pdf' -> 'report (2).pdf'.
        """
        path: Path = Path(self.clean_name(raw_name))
        name: str = path.name
        number: int = 1
        while name.casefold() in self.taken_names:
            number += 1
            name = f'{path.stem} ({number}){path.suffix}'
        self.taken_names.add(name.casefold())

        return name

    def _write(self, entry: RunEntry, text: str):
        """
        Say in the log of the run what is with a file.
        """
        entry.text = self.reader.book.hide(text)
        self.on_change()

    async def _save(self, download: SiteDownload, name: str, entry: RunEntry):
        """
        Copy a file into the folder of the run once the browser has all of it.
        """
        outcome: str = 'is not downloaded, the run has ended'
        try:
            await download.settled.wait()
            if download.is_held:
                outcome = f'is not downloaded: {HELD_FILE_TEXT}'
                self._write(entry=entry, text=f'The file {name} {outcome}')
            await download.save_as(self.folder / name)
            outcome = 'is downloaded'
            self.run.files.append(name)

        except DownloadError as error:
            outcome = f'is not downloaded: {error}'

        finally:
            self._write(entry=entry, text=f'The file {name} {outcome}')

    async def _take(self, download: SiteDownload):
        """
        Take a file of a tab of the run until its end, the ones of the person stay out.
        """
        is_own: bool = await self.downloads.is_from(
            download=download,
            pages=self.reader.own_pages,
        )
        if not is_own:
            return

        name: str = self._choose_name(download.name)
        entry: RunEntry = RunEntry(
            kind=EntryKind.NOTE,
            text=self.reader.book.hide(f'The file {name} is on its way'),
        )
        # Trap: a site can begin a download after a question, which has to stay the last line, as
        # the result of a run that has ended meanwhile.
        has_last_line: bool = (
            self.run.status is RunStatus.ASKING
            or self.run.status not in ACTIVE_STATUSES
        )
        self.run.entries.insert(len(self.run.entries) - has_last_line, entry)
        self.on_change()
        await self._save(download=download, name=name, entry=entry)

    def _receive(self, download: SiteDownload):
        """
        Begin to work on a file that a site gives before the end of the run.
        """
        # What the person downloads while they drive the page is not for the AI.
        if self.run.status not in ACTIVE_STATUSES or self.is_page_taken():
            return

        taking: asyncio.Task[None] = asyncio.create_task(self._take(download))
        self.download_by_taking[taking] = download
        taking.add_done_callback(self.download_by_taking.pop)

    async def attach(self):
        """
        Listen to the downloads of the browser.
        """
        await self.downloads.listen(self._receive)

    async def wait(self):
        """
        Wait for the files that are still on their way, not for the ones that need a person.
        """
        deadline: float = monotonic() + self.max_wait_s
        while monotonic() < deadline and not all(
            download.is_held
            for download in self.download_by_taking.values()
        ):
            await asyncio.wait(
                self.download_by_taking,
                timeout=self.check_interval_s,
                return_when=asyncio.FIRST_COMPLETED,
            )

    def detach(self):
        """
        Leave the files that have not come by the end of the run.
        """
        self.downloads.leave(self._receive)
        for taking in self.download_by_taking:
            taking.cancel()
