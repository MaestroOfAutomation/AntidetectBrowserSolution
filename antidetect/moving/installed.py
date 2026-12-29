import os
import sys
from pathlib import Path

from antidetect.moving.constants import (
    PROGRAM_PATTERN_BY_KIND,
    PROGRAM_PLACES_BY_PLATFORM,
)
from antidetect.moving.structures import SourceKind


class ProgramFinder:
    """
    Antidetect browsers of this computer, found by the names of programs and never by their data.
    """

    @staticmethod
    def _list_programs() -> set[str]:
        """
        List the programs that a person can start: 'Octo Browser.app' -> 'Octo Browser'.
        """
        names: set[str] = set()
        for folder, pattern in PROGRAM_PLACES_BY_PLATFORM.get(sys.platform, ()):
            path: Path = Path(os.path.expandvars(folder)).expanduser()
            names |= {program_path.stem for program_path in path.glob(pattern)}

        return names

    def find(self) -> set[SourceKind]:
        """
        Find the antidetect browsers among the programs.
        """
        names: set[str] = self._list_programs()

        return {
            kind
            for kind, pattern in PROGRAM_PATTERN_BY_KIND.items()
            if any(map(pattern.search, names))
        }
