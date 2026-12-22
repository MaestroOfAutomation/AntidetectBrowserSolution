import os
import re
import shutil
import sys
from pathlib import Path

from antidetect.constants import (
    DARWIN_USER_CACHE_DIR,
    DARWIN_USER_DIR,
    DARWIN_USER_TEMP_DIR,
    METAL_CACHE_NAME_FILE,
    METAL_CACHE_NAME_PATTERN,
    METAL_CACHE_OWNER_FILE,
)


class MetalCache:
    """
    Compiled shaders of one browser folder that abs keeps outside it on macOS.
    """

    def __init__(self, browser_path: Path):
        self.name_path: Path = browser_path.resolve() / METAL_CACHE_NAME_FILE

    @staticmethod
    def _read_text(path: Path) -> str:
        """
        Read a small file of abs, empty without it.
        """
        try:
            return path.read_text(encoding='utf-8')

        except (OSError, UnicodeDecodeError):
            return ''

    def delete(self):
        """
        Delete the cache when its owner file names this browser folder.
        """
        # A data folder copied from a Mac has the file, `os.confstr()` knows its names only there.
        if sys.platform != 'darwin':
            return

        name: str = self._read_text(self.name_path)
        if not re.fullmatch(METAL_CACHE_NAME_PATTERN, name):
            return

        cache_path: Path = Path(os.confstr(DARWIN_USER_CACHE_DIR)) / name
        owner: str = self._read_text(cache_path / METAL_CACHE_OWNER_FILE)
        if owner != str(self.name_path):
            return

        for directory in (DARWIN_USER_DIR, DARWIN_USER_TEMP_DIR):
            link_path: Path = Path(os.confstr(directory)) / name
            if link_path.is_symlink():
                link_path.unlink(missing_ok=True)
        # Workaround: a delete that stops halfway has to leave the owner file, without it abs keeps
        # 'C/abs.<…>' of a deleted profile forever.
        for child_path in cache_path.iterdir():
            if child_path.name != METAL_CACHE_OWNER_FILE:
                shutil.rmtree(child_path, ignore_errors=True)
        shutil.rmtree(cache_path, ignore_errors=True)
