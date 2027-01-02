import re
import statistics
import unicodedata
from pathlib import Path

from antidetect.ai.constants import DEVICE_NAMES, LINE_SEPARATORS, LIST_NAME_PATTERN
from antidetect.ai.structures import LineFormat
from antidetect.ai.text_decoder import TextDecoder
from antidetect.store import Store


class ValueListError(RuntimeError):
    """
    A list has no lines left, letters that cannot be read or a name that is no file name.
    """


class ValueLists:
    """
    Text files with one value per line, a run takes a line out of its file.
    """

    def __init__(self, folder: Path):
        self.folder: Path = folder

    def list_names(self) -> list[str]:
        """
        Return the names of the lists.
        """
        return sorted(path.stem for path in self.folder.glob('*.txt'))

    @staticmethod
    def _fold(list_name: str) -> str:
        """
        Return a name as the disks of macOS and Windows compare it: 'Emails' -> 'emails'.
        """
        return unicodedata.normalize('NFC', list_name).casefold()

    def find_name(self, list_name: str) -> str | None:
        """
        Find the list that a name leads to, in the letters of its file: 'emails' -> 'Emails'.
        """
        list_names: list[str] = self.list_names()
        if list_name in list_names:
            return list_name

        for other_name in list_names:
            if self._fold(other_name) == self._fold(list_name):
                return other_name

        return None

    def find_free_name(self, name: str) -> str:
        """
        Return a name that no list has yet: 'e-mail (new)' -> 'e-mail new', 'e-mail new 2'.
        """
        words: str = ' '.join(re.sub(r'[^\w\-]', ' ', name).split())[:50]
        free_name: str = words or 'list'
        number: int = 1
        while self.find_name(free_name):
            number += 1
            free_name = f'{words or "list"} {number}'

        return free_name

    def _get_path(self, list_name: str) -> Path:
        """
        Return the file of a list.
        """
        found_name: str | None = self.find_name(list_name)
        if found_name:
            return self.folder / f'{found_name}.txt'

        if not LIST_NAME_PATTERN.fullmatch(list_name):
            raise ValueListError(f'{list_name!r}: use letters, digits, spaces, - and _')

        if list_name.casefold() in DEVICE_NAMES:
            raise ValueListError(f'{list_name!r}: Windows keeps this name for itself, use another')

        return self.folder / f'{list_name}.txt'

    def _read_text(self, list_name: str) -> str | None:
        """
        Return the text of a list, None for one in the letters of another computer.
        """
        path: Path = self._get_path(list_name)
        if not path.is_file():
            return ''

        return TextDecoder.decode(path.read_bytes())

    def find_problem(self, list_name: str) -> str | None:
        """
        Find why the file of a list cannot be used.
        """
        if self._read_text(list_name) is not None:
            return None

        return f'The letters of the list {list_name} cannot be read: save its file as UTF-8'

    def read(self, list_name: str) -> list[str]:
        """
        Return the lines of a list without the empty ones, the file is read again each time.
        """
        lines: list[str] = (self._read_text(list_name) or '').splitlines()

        return [line.strip() for line in lines if line.strip()]

    def save(self, list_name: str, lines: list[str]):
        """
        Save the lines of a list, a file that cannot be read stays as it is.
        """
        problem: str | None = self.find_problem(list_name)
        if problem:
            raise ValueListError(problem)

        Store.write_atomic(path=self._get_path(list_name), text='\n'.join([*lines, '']))

    def add(self, list_name: str, text: str) -> int:
        """
        Add the lines of a text that a list does not have yet, return how many they are.
        """
        lines: list[str] = self.read(list_name)
        pasted_lines: list[str] = [
            line.strip()
            for line in text.splitlines()
            if line.strip()
        ]
        known_lines: set[str] = set(lines)
        # Trap: a set mixes up the order, {'b', 'a'} -> ['a', 'b'].
        new_lines: list[str] = [
            line
            for line in dict.fromkeys(pasted_lines)
            if line not in known_lines
        ]
        self.save(list_name=list_name, lines=[*lines, *new_lines])

        return len(new_lines)

    def delete(self, list_name: str):
        """
        Delete a list.
        """
        self._get_path(list_name).unlink(missing_ok=True)

    @staticmethod
    def determine_format(lines: list[str]) -> LineFormat:
        """
        Return how most lines are cut: ['ann@mail.example:pass'] -> (':', 2).
        """
        best_format: LineFormat = LineFormat(separator='', part_count=1)
        best_count: int = 0
        for separator in LINE_SEPARATORS:
            counts: list[int] = [
                line.count(separator)
                for line in lines
                if separator in line and '://' not in line
            ]
            if len(counts) > best_count:
                best_count = len(counts)
                # A password can hold the separator too: most lines show how many parts there are.
                best_format = LineFormat(
                    separator=separator,
                    part_count=statistics.multimode(sorted(counts))[0] + 1,
                )

        return best_format

    @staticmethod
    def split(line: str, line_format: LineFormat) -> list[str]:
        """
        Return the parts of a line: 'ann@mail.example:pa:ss' -> ['ann@mail.example', 'pa:ss'].
        """
        if not line_format.separator or '://' in line:
            return [line]

        parts: list[str] = line.split(line_format.separator, line_format.part_count - 1)

        return [part.strip() for part in parts]

    @classmethod
    def get_part(cls, line: str, part: int, line_format: LineFormat) -> str:
        """
        Return a part of a line, 0 is all of it and a part that is not there is empty.
        """
        parts: list[str] = [line, *cls.split(line=line, line_format=line_format)]

        return parts[part] if part < len(parts) else ''

    def list_usable(self, list_name: str, parts: list[int], line_format: LineFormat) -> list[str]:
        """
        Return the lines of a list that have all the parts that a task needs.
        """
        return [
            line
            for line in self.read(list_name)
            if all(
                self.get_part(line=line, part=part, line_format=line_format)
                for part in parts
            )
        ]

    def take(self, list_name: str, parts: list[int], line_format: LineFormat) -> str:
        """
        Take the first line that has the needed parts out of a list.
        """
        usable: list[str] = self.list_usable(
            list_name=list_name,
            parts=parts,
            line_format=line_format,
        )
        if not usable:
            raise ValueListError(f'the list {list_name} has no fitting line left')

        lines: list[str] = self.read(list_name)
        lines.remove(usable[0])
        self.save(list_name=list_name, lines=lines)

        return usable[0]

    def put_back(self, list_name: str, line: str):
        """
        Return a line that a run has not needed to the start of its list.
        """
        lines: list[str] = self.read(list_name)
        if line not in lines:
            self.save(list_name=list_name, lines=[line, *lines])
