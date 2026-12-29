import asyncio
import shutil
import tempfile
import time
from collections.abc import Coroutine
from pathlib import Path
from threading import Thread
from typing import TypeVar

from loguru import logger

from antidetect.browser import ChromeProcess
from antidetect.constants import (
    CHECK_COPY_PREFIX,
    COOKIES_COPY_DIR,
    IMPORT_MARK_FILE,
    OLD_BROWSER_DIR_PREFIX,
    SCRIPT_BROWSER_PREFIX,
    TRANSFERS_DIR,
)
from antidetect.metal_cache import MetalCache
from antidetect.store import Store
from antidetect.structures import Profile

Outcome = TypeVar('Outcome')


async def finish(cleanup: Coroutine[None, None, Outcome]) -> Outcome:
    """
    Run a cleanup to its end, also when the task that waits for it is cancelled.
    """
    task: asyncio.Task[Outcome] = asyncio.create_task(cleanup)
    is_cancelled: bool = False
    while not task.done():
        try:
            await asyncio.shield(task)

        except asyncio.CancelledError:
            is_cancelled = True

    outcome: Outcome = task.result()
    if is_cancelled:
        raise asyncio.CancelledError

    return outcome


class Leftovers:
    """
    Copies of browser data that a killed process of the app or a killed script has left.
    """

    def __init__(self, store: Store):
        self.store: Store = store
        self.min_age_s: float = 3600.0

    @staticmethod
    def delete_copy(copy_path: Path):
        """
        Delete the folder of a copy with the shaders that abs keeps outside it.
        """
        MetalCache(copy_path).delete()
        shutil.rmtree(copy_path, ignore_errors=True)

    @staticmethod
    def _list_script_folders() -> list[Path]:
        """
        Return the folders of the throwaway profiles of every script.
        """
        return list(Path(tempfile.gettempdir()).glob(f'{SCRIPT_BROWSER_PREFIX}*'))

    def _list_copies(self) -> list[Path]:
        """
        Return the copies of every profile, of every check and of every script.
        """
        return [
            *self.store.profiles_path.glob(f'*/{COOKIES_COPY_DIR}'),
            *self.store.profiles_path.glob(f'*/{OLD_BROWSER_DIR_PREFIX}*'),
            *self.store.data_path.glob(f'{TRANSFERS_DIR}/*'),
            # An import that is cut off leaves a folder without a 'profile.json'.
            *(
                path.parent
                for path in self.store.profiles_path.glob(f'*/{IMPORT_MARK_FILE}')
            ),
            *Path(tempfile.gettempdir()).glob(f'{CHECK_COPY_PREFIX}*'),
            *self._list_script_folders(),
        ]

    def delete_cookies_copy(self, profile: Profile, min_age_s: float = 0.0):
        """
        Delete the copy of the cookies of a profile that no browser has open.
        """
        profile_path: Path = self.store.determine_profile_path(profile)
        copy_path: Path = profile_path / COOKIES_COPY_DIR
        try:
            age_s: float = abs(time.time() - copy_path.stat().st_mtime)

        except FileNotFoundError:
            return

        if age_s >= min_age_s and not ChromeProcess(copy_path).is_running():
            self.delete_copy(copy_path)

    def _delete_stale(self, copy_paths: list[Path]):
        """
        Delete the copies that no browser has open, a fresh one can belong to another process.
        """
        for copy_path in copy_paths:
            try:
                age_s: float = time.time() - copy_path.stat().st_mtime
                if age_s < self.min_age_s:
                    continue

                if ChromeProcess(copy_path).is_running():
                    continue

                self.delete_copy(copy_path)
                logger.info('Copy of a killed process deleted', path=str(copy_path))

            except FileNotFoundError:
                continue

            except OSError as error:
                logger.warning(
                    'Copy of a killed process not deleted',
                    path=str(copy_path),
                    error=str(error),
                )
                continue

    def start_script_cleanup(self):
        """
        Delete the folders that killed scripts have left, in a thread of its own.
        """
        cleanup: Thread = Thread(
            target=self._delete_stale,
            args=(self._list_script_folders(),),
            daemon=True,
        )
        cleanup.start()

    def delete_all(self):
        """
        Delete the copies of killed processes.
        """
        self._delete_stale(self._list_copies())
