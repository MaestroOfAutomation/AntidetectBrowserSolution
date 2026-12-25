import csv
import json
import re
from io import BytesIO, StringIO
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile

from antidetect.ai.constants import (
    EXCEL_PART_BY_NAME,
    EXCEL_SHEET,
    FOUND_COLUMN_PREFIX,
    VALUE_COLUMN_PREFIX,
)
from antidetect.ai.structures import AiRun, ResultChoice, ResultFormat
from antidetect.ai.value_book import ValueBook

Cell = str | int | float

# A page can put '=HYPERLINK(...)' into a result: a spreadsheet would run it. '+44 7911' is fine.
FORMULA_PATTERN: re.Pattern = re.compile(r'[=@\t\r]|[+-](?![\d\s().-]*$)')
# Excel: "We found a problem with some content in 'results.xlsx'" for a cell with '\x0b'.
CONTROL_PATTERN: re.Pattern = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]')
LINE_BREAK_PATTERN: re.Pattern = re.compile(r'\s*[\r\n]\s*')


class ExcelWriter:
    """
    Writer of an .xlsx with one sheet where a text stays a text: '=1+1', '00447911123456'.
    """

    def __init__(self):
        self.max_cell_length: int = 32_767
        self.max_width: int = 60

    def _generate_cell(self, cell: Cell) -> str:
        """
        Generate a cell with a text or a number.
        """
        if not isinstance(cell, str):
            return f'<c><v>{cell}</v></c>'

        text: str = CONTROL_PATTERN.sub('', cell)[:self.max_cell_length]

        return f'<c t="inlineStr"><is><t xml:space="preserve">{escape(text)}</t></is></c>'

    def _generate_width(self, number: int, cells: tuple[Cell, ...]) -> str:
        """
        Generate the width of a column by its longest cell.
        """
        length: int = max(len(str(cell)) for cell in cells)
        width: int = min(length, self.max_width) + 2

        return f'<col min="{number}" max="{number}" width="{width}" customWidth="1"/>'

    def write(self, rows: list[list[Cell]]) -> bytes:
        """
        Write rows of cells, the first one has the titles.
        """
        widths: str = ''.join(
            self._generate_width(number=number, cells=cells)
            for number, cells in enumerate(zip(*rows, strict=True), 1)
        )
        lines: str = ''.join(
            f'<row>{"".join(map(self._generate_cell, row))}</row>'
            for row in rows
        )
        content: BytesIO = BytesIO()
        with ZipFile(content, mode='w', compression=ZIP_DEFLATED) as archive:
            for name, part in EXCEL_PART_BY_NAME.items():
                archive.writestr(name, part)
            archive.writestr(
                'xl/worksheets/sheet1.xml',
                EXCEL_SHEET.format(widths=widths, lines=lines),
            )

        return content.getvalue()


class ResultTable:
    """
    Results of runs, a line for each run and a column for each value and each thing found.
    """

    def __init__(self, runs: list[AiRun], secret_text: str = ''):
        self.secret_text: str = secret_text
        self.title_by_value_column: dict[str, str] = {}
        self.title_by_found_column: dict[str, str] = {}
        self.title_by_run_column: dict[str, str] = {}
        self.secret_columns: set[str] = set()
        self.lines: list[dict[str, Cell]] = [
            self._generate_line(run)
            for run in runs
        ]

    @property
    def columns(self) -> list[str]:
        """
        Return the columns of all runs in their order.
        """
        columns: list[str] = [column for line in self.lines for column in line]

        return list(dict.fromkeys(columns))

    @staticmethod
    def _escape(cell: Cell) -> Cell:
        """
        Keep a text from being a formula: '=1+1' -> "'=1+1".
        """
        if isinstance(cell, str) and FORMULA_PATTERN.match(cell):
            return f"'{cell}"

        return cell

    def _generate_values(self, run: AiRun) -> dict[str, Cell]:
        """
        Generate the cells of the values that a run has used.
        """
        book: ValueBook = ValueBook(
            run.text_by_name,
            secret_names=run.secret_names,
        )
        cell_by_column: dict[str, Cell] = {}
        for name, text in run.text_by_name.items():
            # Trap: a value of a task can have the name of a column, '{cost}'.
            is_taken: bool = name in self.title_by_run_column
            column: str = f'{VALUE_COLUMN_PREFIX}{name}' if is_taken else name
            self.title_by_value_column[column] = name
            if book.is_secret(name):
                self.secret_columns.add(column)
            cell_by_column[column] = text

        return cell_by_column

    def _generate_found(self, run: AiRun) -> dict[str, Cell]:
        """
        Generate the cells of what a run has found.
        """
        cell_by_column: dict[str, Cell] = {}
        for name, text in run.result_by_name.items():
            column: str = f'{FOUND_COLUMN_PREFIX}{name}'
            self.title_by_found_column[column] = name
            if ValueBook.is_secret_name(name):
                self.secret_columns.add(column)
            cell_by_column[column] = text

        return cell_by_column

    def _generate_own_answers(self, run: AiRun) -> str:
        """
        Generate the cell of what the AI has made up, with a password only when they are wanted.
        """
        answers: list[str] = []
        for value in run.own_answers:
            text: str = value.text
            if self.secret_text and ValueBook.is_secret_name(value.field_name):
                text = self.secret_text
            answers.append(f'{value.field_name}: {text}')

        return ', '.join(answers)

    def _generate_line(self, run: AiRun) -> dict[str, Cell]:
        """
        Generate the cells of a run by their columns.
        """
        outcome: dict[str, Cell] = {
            'started': f'{run.created_at.astimezone():%Y-%m-%d %H:%M:%S}',
            'outcome': run.verdict or run.status,
            'reason': run.verdict_reason,
            'task': run.entries[0].text,
            'profile': run.profile_name,
        }
        about: dict[str, Cell] = {
            'phone numbers': ', '.join(number.phone for number in run.numbers),
            'ip': run.exit_ip,
            'place': run.exit_place,
            'browser': run.browser,
            'ai': f'{run.source_name} {run.model}',
            'cost': round(run.cost_usd, 4),
            'seconds': round(run.duration_s),
            'last page': run.last_url,
            'files': ', '.join(run.files),
            'filled in by the ai itself': self._generate_own_answers(run),
        }
        self.title_by_run_column = {name: name for name in outcome | about}
        line: dict[str, Cell] = (
            outcome
            | self._generate_values(run)
            | self._generate_found(run)
            | about
        )
        if self.secret_text:
            line |= {
                column: self.secret_text
                for column in self.secret_columns & line.keys()
            }

        return line

    def _list_rows(self, columns: list[str]) -> list[list[Cell]]:
        """
        Return the cells of all runs in some columns, an empty one where a run has none.
        """
        return [
            [line.get(column, '') for column in columns]
            for line in self.lines
        ]

    def _generate_csv(self, columns: list[str], delimiter: str) -> str:
        """
        Generate a table with titles, the values that a run got stay as they are: '-4i2mA.#2IM6o#'.
        """
        output: StringIO = StringIO(newline='')
        writer = csv.writer(output, delimiter=delimiter)
        writer.writerow(columns)
        writer.writerows(
            [
                cell
                if column in self.title_by_value_column
                else self._escape(cell)
                for column, cell in zip(columns, row, strict=True)
            ]
            for row in self._list_rows(columns)
        )

        return output.getvalue()

    def _generate_lines(self, columns: list[str], separator: str) -> str:
        """
        Generate a line for each run: 'ann@mail.example:Kq7', one without any of the cells has none.
        """
        rows: list[list[str]] = [
            [LINE_BREAK_PATTERN.sub(' ', str(cell)) for cell in row]
            for row in self._list_rows(columns)
        ]

        return ''.join(f'{separator.join(row)}\n' for row in rows if any(row))

    def generate_text(self, choice: ResultChoice) -> str:
        """
        Generate the results as a text, those for Excel with tabs that its cells take on paste.
        """
        columns: list[str] = choice.columns
        if choice.file_format is ResultFormat.LINES:
            return self._generate_lines(
                columns=columns,
                separator=choice.separator,
            )

        if choice.file_format is ResultFormat.JSON:
            records: list[dict[str, Cell]] = [
                dict(zip(columns, row, strict=True))
                for row in self._list_rows(columns)
            ]
            return json.dumps(records, ensure_ascii=False, indent=2)

        delimiter: str = ',' if choice.file_format is ResultFormat.CSV else '\t'

        return self._generate_csv(columns=columns, delimiter=delimiter)

    def generate_file(self, choice: ResultChoice) -> bytes:
        """
        Generate the file that a person saves.
        """
        if choice.file_format is ResultFormat.EXCEL:
            rows: list[list[Cell]] = [
                choice.columns,
                *self._list_rows(choice.columns),
            ]

            return ExcelWriter().write(rows)

        # Trap: without '\ufeff' Excel shows 'Köln' of a CSV as 'KÃ¶ln'.
        encoding: str = 'utf-8-sig' if choice.file_format is ResultFormat.CSV else 'utf-8'

        return self.generate_text(choice).encode(encoding)
