import csv
import io
import re
from collections.abc import Callable

from antidetect.ai.constants import (
    CELL_DELIMITERS,
    CELL_LENGTH_LIMIT,
    DAMAGED_CSV_TEXT,
    NEW_PROFILE_LIMIT,
    PASTED_CELL_PATTERN,
    PROFILE_COLUMN,
)
from antidetect.ai.structures import AiTask, CellReport
from antidetect.ai.text_decoder import TextDecoder
from antidetect.spreadsheet import CellFileError, SpreadsheetReader
from antidetect.store import Store


class CellReader:
    """
    Cells that a spreadsheet copies or saves as a CSV file.
    """

    @staticmethod
    def _drop_empty_end(lines: list[list[str]]) -> list[list[str]]:
        """
        Return the lines without the empty ones at the end.
        """
        count: int = len(lines)
        while count and not any(lines[count - 1]):
            count -= 1

        return lines[:count]

    @classmethod
    def parse_pasted(cls, text: str) -> list[list[str]]:
        """
        Parse copied cells: 'ann@mail.example\\tBerlin\\r\\n' -> [['ann@mail.example', 'Berlin']].
        """
        lines: list[list[str]] = [[]]
        for cell in PASTED_CELL_PATTERN.finditer(text):
            quoted_text: str | None = cell['quoted']
            cell_text: str = cell['plain'] or ''
            # A cell with a line break or a tab: '"Main street 1\n""Rose"" house"'.
            if quoted_text is not None:
                cell_text = quoted_text.replace('""', '"')
            lines[-1].append(cell_text.strip())
            if not cell['end']:
                break

            if cell['end'] != '\t':
                lines.append([])

        return cls._drop_empty_end(lines)

    @staticmethod
    def decode(content: bytes) -> str:
        """
        Decode the text of a file.
        """
        text: str | None = TextDecoder.decode(content)
        if text is None:
            raise CellFileError(
                'The letters of this file cannot be read: save it as “CSV UTF-8”, or copy its '
                'cells and paste them here',
            )

        return text

    @classmethod
    def parse_csv(cls, text: str) -> list[list[str]]:
        """
        Parse a CSV text, Excel puts semicolons between the cells in many countries.
        """
        first_line: str = text.partition('\n')[0]
        delimiter: str = max(CELL_DELIMITERS, key=first_line.count)
        # Trap: csv.Error 'field larger than field limit (131072)', cookies of a profile are longer.
        csv.field_size_limit(CELL_LENGTH_LIMIT)
        try:
            lines: list[list[str]] = [
                [cell.strip() for cell in line]
                for line in csv.reader(io.StringIO(text, newline=''), delimiter=delimiter)
            ]

        except csv.Error as error:
            raise CellFileError(DAMAGED_CSV_TEXT) from error

        return cls._drop_empty_end(lines)

    @classmethod
    def parse_file(cls, content: bytes) -> list[list[str]]:
        """
        Parse an Excel or a CSV file.
        """
        if SpreadsheetReader.is_spreadsheet(content):
            lines: list[list[str]] = SpreadsheetReader.parse(content)
        else:
            lines = cls.parse_csv(cls.decode(content))
        if not lines:
            raise CellFileError('This file has no cells')

        return lines


class CellFiller:
    """
    Cells of a spreadsheet that become the typed values of a task.
    """

    def __init__(
        self,
        store: Store,
        task: AiTask,
        names: list[str],
        list_row_ids: Callable[[], list[str]],
    ):
        self.store: Store = store
        self.task: AiTask = task
        self.names: list[str] = names
        self.list_row_ids: Callable[[], list[str]] = list_row_ids

    @staticmethod
    def _fold(name: str) -> str:
        """
        Return a name without its case and signs: 'E-mail' -> 'email'.
        """
        return re.sub(r'[\W_]+', '', name.casefold())

    def _parse_titles(self, cells: list[str]) -> dict[str, int]:
        """
        Parse a line of titles into the column of each value, none when it is no such line.
        """
        name_by_title: dict[str, str] = {
            self._fold(name): name
            for name in (PROFILE_COLUMN, *self.names)
        }

        return {
            name_by_title[self._fold(cell)]: column
            for column, cell in enumerate(cells)
            if self._fold(cell) in name_by_title
        }

    def _choose_profiles(
        self,
        profile_names: list[str],
        is_file: bool,
    ) -> list[str | None]:
        """
        Choose the profiles with these names and return them, None for an unknown name.
        """
        id_by_name: dict[str, str] = {
            profile.name.casefold(): profile.profile_id
            for profile in self.store.profile_by_id.values()
        }
        profile_ids: list[str | None] = [
            id_by_name.get(name.casefold())
            for name in profile_names
        ]
        found_ids: list[str] = list(filter(None, profile_ids))
        # A file of another computer names no profile of this one.
        chosen_ids: list[str] = [] if is_file and found_ids else self.task.profile_ids
        self.task.profile_ids = list(dict.fromkeys(chosen_ids + found_ids))

        return profile_ids

    def _choose_rows(
        self,
        row_index: int,
        count: int,
        is_file: bool,
    ) -> list[str | None]:
        """
        Return the rows from one on, a task in new profiles gets as many as it needs.
        """
        missing_count: int = row_index + count - len(self.list_row_ids())
        shows_all_rows: bool = self.list_row_ids() == self.task.row_ids
        fits_count: bool = missing_count > 0 or (is_file and shows_all_rows)
        if self.task.uses_new_profiles and fits_count:
            total: int = self.task.new_profiles.count + missing_count
            self.task.new_profiles = self.task.new_profiles.model_copy(
                update={'count': min(total, NEW_PROFILE_LIMIT)},
            )
        shown_ids: list[str] = self.list_row_ids()
        row_ids: list[str | None] = [*shown_ids[row_index:row_index + count]]

        return row_ids + [None] * (count - len(row_ids))

    def fill(
        self,
        lines: list[list[str]],
        name: str,
        row_index: int = 0,
        is_file: bool = False,
    ) -> CellReport:
        """
        Put cells into the rows by their titles, or down and to the right of a value.
        """
        width: int = max(map(len, lines))
        lines = [[*line, *[''] * (width - len(line))] for line in lines]
        titles: list[str] = [f'column {column + 1}' for column in range(width)]
        column_by_name: dict[str, int] = {}
        if len(lines) > 1:
            column_by_name = self._parse_titles(lines[0])
        if column_by_name:
            titles, *lines = lines
        else:
            names: list[str] = self.names[self.names.index(name):]
            column_by_name = {
                name: column
                for column, name in enumerate(names[:width])
            }
        unknown_profiles: list[str] = []
        if PROFILE_COLUMN in column_by_name and not self.task.uses_new_profiles:
            profile_column: int = column_by_name[PROFILE_COLUMN]
            profile_names: list[str] = [line[profile_column] for line in lines]
            row_ids: list[str | None] = self._choose_profiles(
                profile_names=profile_names,
                is_file=is_file,
            )
            unknown_profiles = [
                line[profile_column]
                for line, row_id in zip(lines, row_ids, strict=True)
                if line[profile_column] and not row_id
            ]
        else:
            row_ids = self._choose_rows(
                row_index=row_index,
                count=len(lines),
                is_file=is_file,
            )
        for line, row_id in zip(lines, row_ids, strict=True):
            for value_name in column_by_name.keys() & set(self.names):
                if row_id:
                    self.task.set_typed_text(
                        row_id=row_id,
                        name=value_name,
                        text=line[column_by_name[value_name]],
                    )

        return CellReport(
            row_ids=list(filter(None, row_ids)),
            left_line_count=row_ids.count(None) - len(unknown_profiles),
            left_columns=[
                title
                for column, title in enumerate(titles)
                if title and column not in column_by_name.values()
            ],
            unknown_profiles=unknown_profiles,
        )
