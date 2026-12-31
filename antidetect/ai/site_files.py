import asyncio
import os
import stat
from collections.abc import Iterator
from pathlib import Path

from loguru import logger

from antidetect.ai.actions import ActionError
from antidetect.ai.api_structures import StepRefusal
from antidetect.ai.constants import CLOSED_FILE_TEXT
from antidetect.ai.run_files import RunFiles
from antidetect.constants import AGENT_FILES_DIR
from antidetect.downloads import DownloadError, SiteDownload
from antidetect.store import Store
from antidetect.structures import Profile


class StepError(ActionError):
    """
    Step that the app refuses, with a code for the program.
    """

    def __init__(self, code: StepRefusal, text: str):
        super().__init__(text)
        self.code: StepRefusal = code


class SiteFiles:
    """
    Files that a program outside gives to sites, and the ones that sites give it.
    """

    def __init__(self, store: Store, profile: Profile):
        self.store: Store = store
        self.download_path: Path = (
            store.determine_profile_path(profile) / AGENT_FILES_DIR
        )
        self.client_path: Path | None = None
        self.new_paths: list[Path] = []
        self.savings: set[asyncio.Task[None]] = set()
        self.save_wait_s: float = 5.0

    @staticmethod
    def _is_hidden(path: Path) -> bool:
        """
        Check if a system hides a file or a folder: '.ssh', '~/Library' of macOS, 'AppData'.
        """
        if path.name.startswith('.'):
            return True

        state: os.stat_result = path.stat()
        # Windows has 'st_file_attributes' and macOS 'st_flags', other systems have none of them.
        attributes: int = getattr(state, 'st_file_attributes', 0)
        flags: int = getattr(state, 'st_flags', 0)

        return bool(
            attributes & stat.FILE_ATTRIBUTE_HIDDEN
            or flags & stat.UF_HIDDEN,
        )

    def _is_whole_home(self, folder: Path) -> bool:
        """
        Check if a folder has the home folder in it: Claude Desktop starts its servers in '/'.
        """
        home_path: Path = Path.home().resolve()

        return any(
            folder.samefile(place)
            for place in (home_path, *home_path.parents)
        )

    def _list_folders(self) -> Iterator[Path]:
        """
        Return the folders whose files a site may get.
        """
        yield self.store.agent_files_path
        if self.download_path.is_dir():
            yield self.download_path

        if (
            self.client_path
            and self.client_path.is_dir()
            and not self._is_whole_home(self.client_path)
        ):
            yield self.client_path

        for text in self.store.settings.agent_folders:
            path: Path = Path(text)
            if path.is_dir():
                yield path

    def _is_open(self, path: Path) -> bool:
        """
        Check if a site may get a file, its path has no link and no '..' any more.
        """
        own_folders: list[Path] = [
            folder
            for folder in (self.store.agent_files_path, self.download_path)
            if folder.is_dir()
        ]
        folders: list[Path] = list(self._list_folders())
        is_open: bool = False
        is_visible: bool = not self._is_hidden(path)
        for place in path.parents:
            # The names of a path can differ in case: '/users/Ann/SHOP' is '/Users/ann/shop'.
            if any(place.samefile(folder) for folder in own_folders):
                return is_visible

            if place.samefile(self.store.data_path) or place.name.startswith('.'):
                return False

            is_visible = is_visible and (is_open or not self._is_hidden(place))
            is_open = is_open or (
                is_visible and any(place.samefile(folder) for folder in folders)
            )

        return is_open

    def find_file(self, text: str) -> Path:
        """
        Return a file for a site, or refuse one that the person has not opened to agents.
        """
        own_path: Path = self.store.agent_files_path
        own_path.mkdir(mode=0o700, parents=True, exist_ok=True)
        path: Path = Path(text.strip())
        # Trap: Windows logs in with the password of the person at '\\evil.example\a'.
        is_share: bool = path.drive.startswith('\\\\')
        try:
            if not is_share:
                path = (self.client_path or own_path) / path.expanduser()
                path = path.resolve(strict=True)
                if path.is_file() and self._is_open(path):
                    return path

        except (OSError, RuntimeError, ValueError):
            # Trap: another answer for a missing file tells a page which files exist.
            pass

        folders: str = ', '.join(map(str, self._list_folders()))
        raise StepError(
            code=StepRefusal.FILE_CLOSED,
            text=CLOSED_FILE_TEXT.format(file=text, folders=folders),
        )

    async def _save(self, download: SiteDownload, path: Path):
        """
        Copy a file of a site once the browser has all of it.
        """
        try:
            await download.save_as(path)

        except DownloadError as error:
            if path in self.new_paths:
                self.new_paths.remove(path)
            logger.warning('A file of a site is not saved', error=str(error))

    def receive(self, download: SiteDownload):
        """
        Keep a file that a step has got from a site.
        """
        name: Path = Path(RunFiles.clean_name(download.name))
        path: Path = self.download_path / name
        number: int = 1
        while path.exists() or path in self.new_paths:
            number += 1
            path = self.download_path / f'{name.stem} ({number}){name.suffix}'
        self.new_paths.append(path)
        saving: asyncio.Task[None] = asyncio.create_task(
            self._save(download=download, path=path),
        )
        self.savings.add(saving)
        saving.add_done_callback(self.savings.discard)

    async def take_new(self) -> list[str]:
        """
        Return the files that the last steps have got, a large one can still be on its way.
        """
        if self.savings:
            await asyncio.wait(self.savings, timeout=self.save_wait_s)
        paths: list[str] = list(map(str, self.new_paths))
        self.new_paths = []

        return paths
