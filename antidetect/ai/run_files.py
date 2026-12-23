import asyncio
from collections.abc import Callable
from pathlib import Path

from patchright.async_api import (
    Download,
    Error as PlaywrightError,
)

from antidetect.ai.constants import RESERVED_NAME_PATTERN, UNSAFE_NAME_PATTERN
from antidetect.ai.page_reader import PageReader
from antidetect.ai.structures import AiRun, EntryKind, RunEntry, RunStatus


class RunFiles:
    """
    Files that the tabs of a run download, the driver alone drops them when the browser closes.
    """

    def __init__(
        self,
        run: AiRun,
        reader: PageReader,
        folder: Path,
        on_change: Callable[[], None],
    ):
        self.run: AiRun = run
        self.reader: PageReader = reader
        self.folder: Path = folder
        self.on_change: Callable[[], None] = on_change
        self.taken_names: set[str] = {name.casefold() for name in run.files}
        self.savings: set[asyncio.Task[None]] = set()
        self.max_stem_bytes: int = 120
        self.max_wait_s: float = 600.0

    def _clean_name(self, raw_name: str) -> str:
        """
        Return a name that every system takes: '../../a:b.pdf' -> 'a_b.pdf'.
        """
        name: str = raw_name.replace('\\', '/').rpartition('/')[2]
        name = UNSAFE_NAME_PATTERN.sub('_', name).strip(' .')
        # Windows keeps 'con', 'nul.txt' and 'com1' for its devices.
        if RESERVED_NAME_PATTERN.match(name):
            name = f'_{name}'
        path: Path = Path(name or 'download')
        stem: str = path.stem.encode()[:self.max_stem_bytes].decode(errors='ignore')

        return f'{stem}{path.suffix[:20]}'

    def _choose_name(self, raw_name: str) -> str:
        """
        Return a name that no other file of the run has: 'report.pdf' -> 'report (2).pdf'.
        """
        path: Path = Path(self._clean_name(raw_name))
        name: str = path.name
        number: int = 1
        while name.casefold() in self.taken_names:
            number += 1
            name = f'{path.stem} ({number}){path.suffix}'
        self.taken_names.add(name.casefold())

        return name

    async def _save(self, download: Download, name: str, entry: RunEntry):
        """
        Copy a file into the folder of the run once the browser has all of it.
        """
        outcome: str = 'is not downloaded, the run has ended'
        try:
            await download.save_as(self.folder / name)
            outcome = 'is downloaded'
            self.run.files.append(name)

        except PlaywrightError as error:
            outcome = f'is not downloaded: {error.message.splitlines()[0]}'

        finally:
            entry.text = self.reader.book.hide(f'The file {name} {outcome}')
            self.on_change()

    def _receive(self, download: Download):
        """
        Take a file of a tab of the run until its end, the ones of the person stay out.
        """
        is_over: bool = self.run.status in (RunStatus.DONE, RunStatus.FAILED)
        if is_over or download.page not in self.reader.own_pages:
            return

        name: str = self._choose_name(download.suggested_filename)
        entry: RunEntry = RunEntry(
            kind=EntryKind.NOTE,
            text=self.reader.book.hide(f'The file {name} is on its way'),
        )
        # Trap: a site can begin a download after a question, which has to stay the last line.
        is_asking: bool = self.run.status is RunStatus.ASKING
        self.run.entries.insert(len(self.run.entries) - is_asking, entry)
        self.on_change()
        saving: asyncio.Task[None] = asyncio.create_task(
            self._save(download=download, name=name, entry=entry),
        )
        self.savings.add(saving)
        saving.add_done_callback(self.savings.discard)

    def attach(self):
        """
        Listen to the downloads of the browser.
        """
        self.reader.context.on('download', self._receive)

    async def wait(self):
        """
        Wait for the files that are still on their way.
        """
        if self.savings:
            await asyncio.wait(self.savings, timeout=self.max_wait_s)

    def detach(self):
        """
        Leave the files that have not come by the end of the run.
        """
        self.reader.context.remove_listener('download', self._receive)
        for saving in self.savings:
            saving.cancel()
