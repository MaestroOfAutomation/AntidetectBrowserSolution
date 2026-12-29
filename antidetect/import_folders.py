import os
import shutil
import socket
import time
from pathlib import Path
from typing import BinaryIO

from loguru import logger

from antidetect.browser import ChromeProcess
from antidetect.constants import (
    COOKIES_COPY_DIR,
    CUT_IMPORT_PREFIX,
    IMPORT_MARK_FILE,
    PROFILE_FILE,
    TRANSFERS_DIR,
)
from antidetect.metal_cache import MetalCache
from antidetect.store import Store
from antidetect.structures import generate_short_id

if os.name == 'nt':
    import msvcrt
else:
    import fcntl


class ImportFolders:
    """
    Folders of the profiles that imports write now and that killed ones have left.
    """

    def __init__(self, store: Store):
        self.store: Store = store
        self.foreign_age_s: float = 86_400.0  # 1 day

    @staticmethod
    def _lock(mark_file: BinaryIO):
        """
        Lock a mark until it is closed, raise when an import holds it.
        """
        mark_file.seek(0)
        if os.name == 'nt':
            msvcrt.locking(mark_file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(mark_file, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _is_cut(self, mark_path: Path) -> bool:
        """
        Check if no import holds a mark, the system frees the lock of a killed process.
        """
        host: str = ''
        try:
            with open(mark_path, 'r+b') as mark_file:
                self._lock(mark_file)
                host = mark_file.read().decode(errors='replace')

        except (BlockingIOError, PermissionError):
            return False

        except OSError as error:
            # A network folder can have no locks: `flock()` fails with ENOTSUP there.
            logger.debug('No file locks in the data folder', error=str(error))

        # Trap: an NFS drive mounted with 'local_lock=flock' hides the locks of other computers.
        age_s: float = time.time() - mark_path.stat().st_mtime

        return host == socket.gethostname() or age_s > self.foreign_age_s

    def _put_aside(self, folder: Path) -> Path:
        """
        Move a folder away from the profiles, a half deleted one has no mark there.
        """
        MetalCache(folder / COOKIES_COPY_DIR).delete()
        aside_path: Path = (
            self.store.data_path
            / TRANSFERS_DIR
            / f'{CUT_IMPORT_PREFIX}{generate_short_id()}'
        )
        try:
            aside_path.parent.mkdir(exist_ok=True)
            folder.rename(aside_path)

        except OSError as error:
            # Windows does not move a folder with an open file: 'WinError 5'.
            logger.debug('Folder of an import not moved', error=str(error))
            return folder

        return aside_path

    @staticmethod
    def _delete(folder: Path):
        """
        Delete a folder with the logins of an import that has not ended.
        """
        shutil.rmtree(folder, ignore_errors=True)
        if folder.exists():
            logger.warning('Folder of a cut import not deleted', path=str(folder))

    def _clean_mark(self, mark_path: Path):
        """
        Move the folder of a killed import aside, a whole profile only loses its mark.
        """
        folder: Path = mark_path.parent
        is_used: bool = ChromeProcess(folder / COOKIES_COPY_DIR).is_running()
        if is_used or not self._is_cut(mark_path):
            return

        if (folder / PROFILE_FILE).exists():
            mark_path.unlink()
            return

        self._put_aside(folder)

    def delete_cut(self):
        """
        Delete what killed imports have left, never the folder of one that works.
        """
        with self.store.lock_profiles():
            for mark_path in self.store.profiles_path.glob(f'*/{IMPORT_MARK_FILE}'):
                try:
                    self._clean_mark(mark_path)

                except OSError as error:
                    logger.warning(
                        'Folder of a cut import not deleted',
                        path=str(mark_path.parent),
                        error=str(error),
                    )
                    continue

        transfers_path: Path = self.store.data_path / TRANSFERS_DIR
        for folder in transfers_path.glob(f'{CUT_IMPORT_PREFIX}*'):
            self._delete(folder)

    def create(self, folder: Path) -> BinaryIO:
        """
        Create the folder of a new profile and return its mark, locked until it is closed.
        """
        with self.store.lock_profiles():
            folder.mkdir(mode=0o700, parents=True)
            mark_file: BinaryIO = open(folder / IMPORT_MARK_FILE, 'x+b')  # noqa: SIM115
            mark_file.write(socket.gethostname().encode())
            mark_file.flush()
            try:
                self._lock(mark_file)

            except OSError as error:
                # A network folder can have no locks: `flock()` fails with ENOTSUP there.
                logger.debug('No file locks in the data folder', error=str(error))

        return mark_file

    def release(self, folder: Path, mark_file: BinaryIO):
        """
        Take the mark off the folder of a saved profile.
        """
        with self.store.lock_profiles():
            mark_file.close()
            (folder / IMPORT_MARK_FILE).unlink(missing_ok=True)

    def drop(self, folder: Path, mark_file: BinaryIO):
        """
        Delete the folder of an import that has failed.
        """
        with self.store.lock_profiles():
            mark_file.close()
            aside_path: Path = self._put_aside(folder)
        self._delete(aside_path)
