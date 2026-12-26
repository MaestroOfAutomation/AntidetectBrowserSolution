import json
import os
import sys
from pathlib import Path

from pydantic import JsonValue

from antidetect.constants import (
    CHROMIUM_FOLDERS_BY_PLATFORM,
    FIREFOX_FOLDERS_BY_PLATFORM,
    PROFILES_OF_NOBODY,
)
from antidetect.structures import FoundHistory


class HistoryFinder:
    """
    History files of the browsers that are installed on this computer.
    """

    @staticmethod
    def _expand(folder: str) -> Path:
        """
        Return a folder of the user: '~/.config/chromium' -> '/home/ann/.config/chromium'.
        """
        return Path(os.path.expandvars(folder)).expanduser()

    @staticmethod
    def _read_names(browser_path: Path) -> dict[str, str]:
        """
        Read how the browser calls its people: {'Profile 1': 'Work'}.
        """
        # {"profile": {"info_cache": {"Profile 1": {"name": "Work", ...}, ...}, ...}, ...}
        try:
            state: JsonValue = json.loads(
                (browser_path / 'Local State').read_text(encoding='utf-8'),
            )
            people: dict[str, JsonValue] = state['profile']['info_cache']

            return {
                folder: person['name']
                for folder, person in people.items()
            }

        except (AttributeError, KeyError, OSError, TypeError, ValueError):
            return {}

    def _find_chromium(
        self,
        browser: str,
        browser_path: Path,
    ) -> list[FoundHistory]:
        """
        Find the histories of all people of a browser, Opera has one without a folder of its own.
        """
        names: dict[str, str] = self._read_names(browser_path)

        return [
            FoundHistory(
                browser=browser,
                person=names.get(path.parent.name, path.parent.name),
                path=path,
            )
            for pattern in ('History', '*/History')
            for path in browser_path.glob(pattern)
            # Chrome has 'Guest Profile' and 'System Profile' for its own windows.
            if path.is_file() and path.parent.name not in PROFILES_OF_NOBODY
        ]

    def _find_firefox(self) -> list[FoundHistory]:
        """
        Find the histories of Firefox: 'Profiles/x1y2z3a4.default-release/places.sqlite'.
        """
        return [
            FoundHistory(
                browser='Firefox',
                person=path.parent.name.partition('.')[2],
                path=path,
            )
            for folder in FIREFOX_FOLDERS_BY_PLATFORM[sys.platform]
            for path in self._expand(folder).glob('*/places.sqlite')
        ]

    def find_all(self) -> list[FoundHistory]:
        """
        Find the histories of this computer, the browser that was used last goes first.
        """
        if sys.platform not in CHROMIUM_FOLDERS_BY_PLATFORM:
            return []

        found: list[FoundHistory] = self._find_firefox()
        folders: dict[str, str] = CHROMIUM_FOLDERS_BY_PLATFORM[sys.platform]
        for browser, folder in folders.items():
            found += self._find_chromium(
                browser=browser,
                browser_path=self._expand(folder),
            )

        return sorted(
            found,
            key=lambda history: history.path.stat().st_mtime,
            reverse=True,
        )
