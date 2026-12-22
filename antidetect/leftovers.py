import asyncio
import shutil
import tempfile
import time
from collections.abc import Coroutine
from pathlib import Path

from loguru import logger

from antidetect.browser import ChromeProcess
from antidetect.constants import (
    CHECK_COPY_PREFIX,
    COOKIES_COPY_DIR,
    OLD_BROWSER_DIR_PREFIX,
)
from antidetect.metal_cache import MetalCache
from antidetect.store import Store
from antidetect.structures import Profile


async def finish(cleanup: Coroutine[None, None, None]):
    """
    Run a cleanup to its end, also when the task that waits for it is cancelled.
    """
    task: asyncio.Task[None] = asyncio.create_task(cleanup)
    is_cancelled: bool = False
    while not task.done():
        try:
            await asyncio.shield(task)

        except asyncio.CancelledError:
            is_cancelled = True

    task.result()
    if is_cancelled:
        raise asyncio.CancelledError


class Leftovers:
    """
    Copies of browser data that a killed process of the app has left.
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

    def _list_copies(self) -> list[Path]:
        """
        Return the copies of every profile and of every check.
        """
        return [
            *self.store.profiles_path.glob(f'*/{COOKIES_COPY_DIR}'),
            *self.store.profiles_path.glob(f'*/{OLD_BROWSER_DIR_PREFIX}*'),
            *Path(tempfile.gettempdir()).glob(f'{CHECK_COPY_PREFIX}*'),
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

    def delete_all(self):
        """
        Delete the copies that no browser has open, a fresh one can belong to another process.
        """
        for copy_path in self._list_copies():
            try:
                age_s: float = time.time() - copy_path.stat().st_mtime
                is_open: bool = ChromeProcess(copy_path).is_running()
                if is_open or age_s < self.min_age_s:
                    continue

                self.delete_copy(copy_path)
                logger.info('Copy of a killed process deleted', path=str(copy_path))

            except OSError as error:
                logger.warning(
                    'Copy of a killed process not deleted',
                    path=str(copy_path),
                    error=str(error),
                )
                continue
