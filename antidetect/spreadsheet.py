import io
import posixpath
import re
import zlib
from decimal import Decimal, InvalidOperation
from xml.etree.ElementTree import ParseError, XMLParser
from zipfile import BadZipFile, ZipFile

from antidetect.constants import (
    DAMAGED_SPREADSHEET_TEXT,
    EXCEL_ESCAPE_PATTERN,
    LARGE_SPREADSHEET_TEXT,
    OLD_SPREADSHEET_SIGN,
    OLD_SPREADSHEET_TEXT,
    SPREADSHEET_SIGN,
    UNKNOWN_SPREADSHEET_TEXT,
)


class CellFileError(ValueError):
    """
    File whose letters or cells cannot be read.
    """


class XmlPart:
    """
    Reader of one XML file of a workbook, a program that writes workbooks declares no DOCTYPE.
    """

    @staticmethod
    def _cut_namespace(name: str) -> str:
        """
        Return a name without its namespace: '{http://a.example/main}row' -> 'row'.
        """
        return name.rpartition('}')[2]

    def doctype(self, name: str, public_id: str | None, system: str | None):
        """
        Refuse a file with a DOCTYPE, ten lines of its entities grow into gigabytes.
        """
        raise CellFileError(DAMAGED_SPREADSHEET_TEXT)

    def handle_start(self, tag: str, attributes: dict[str, str]):
        """
        Take the start of an element.
        """

    def handle_end(self, tag: str):
        """
        Take the end of an element.
        """

    def data(self, text: str):
        """
        Take a piece of a text.
        """

    def start(self, tag: str, attributes: dict[str, str]):
        """
        Take the start of an element with the names as the parser gives them.
        """
        self.handle_start(
            tag=self._cut_namespace(tag),
            attributes={
                self._cut_namespace(name): text
                for name, text in attributes.items()
            },
        )

    def end(self, tag: str):
        """
        Take the end of an element with the name as the parser gives it.
        """
        self.handle_end(self._cut_namespace(tag))

    def close(self):
        """
        Take the end of the file.
        """

    def read(self, content: bytes):
        """
        Read the whole file.
        """
        parser: XMLParser = XMLParser(target=self)
        parser.feed(content)
        parser.close()


class ElementList(XmlPart):
    """
    Attributes of all elements with one name.
    """

    def __init__(self, tag: str):
        self.tag: str = tag
        self.elements: list[dict[str, str]] = []

    def handle_start(self, tag: str, attributes: dict[str, str]):
        """
        Keep the attributes of an element.
        """
        if tag == self.tag:
            self.elements.append(attributes)


class TextPart(XmlPart):
    """
    Reader of the texts of cells, the reading aid of Japanese names is no part of them.
    """

    def __init__(self):
        self.pieces: list[str] = []
        self.is_text: bool = False
        self.is_reading_aid: bool = False

    def _take_text(self) -> str:
        """
        Return the collected text: 'a_x000D_b' is 'a\\rb' in Excel.
        """
        text: str = ''.join(self.pieces)
        self.pieces = []

        return EXCEL_ESCAPE_PATTERN.sub(
            lambda found: chr(int(found[1], base=16)),
            text,
        )

    def handle_start(self, tag: str, attributes: dict[str, str]):
        """
        Take the start of a text.
        """
        if tag == 'rPh':
            self.is_reading_aid = True
        self.is_text = tag in ('t', 'v') and not self.is_reading_aid

    def handle_end(self, tag: str):
        """
        Take the end of a text.
        """
        self.is_text = False
        if tag == 'rPh':
            self.is_reading_aid = False

    def data(self, text: str):
        """
        Collect a piece of a text.
        """
        if self.is_text:
            self.pieces.append(text)


class SharedTexts(TextPart):
    """
    Texts that the cells of a workbook name by their number.
    """

    def __init__(self):
        super().__init__()
        self.texts: list[str] = []

    def handle_end(self, tag: str):
        """
        Keep a finished text.
        """
        super().handle_end(tag)
        if tag == 'si':
            self.texts.append(self._take_text())


class SheetCells(TextPart):
    """
    Lines of cells of one sheet.
    """

    def __init__(self, texts: list[str]):
        super().__init__()
        self.max_line_count: int = 20_000
        self.max_column_count: int = 500
        self.max_letter_count: int = 200_000_000
        self.letter_count: int = 0
        self.texts: list[str] = texts
        self.lines: list[list[str]] = []
        self.row: int = 0
        self.column: int = 0
        self.cell_type: str = ''

    @staticmethod
    def _parse_column(reference: str) -> int:
        """
        Parse the column of a cell: 'AB12' -> 28.
        """
        column: int = 0
        for letter in re.match(r'[A-Z]*', reference)[0]:
            column = column * 26 + ord(letter) - ord('A') + 1

        return column

    @staticmethod
    def _parse_number(text: str) -> str:
        """
        Return a number without a power: '1080.0' -> '1080', '4.4791112E+11' -> '447911120000'.
        """
        try:
            number: Decimal = Decimal(text)

        except InvalidOperation:
            return text

        is_whole: bool = (
            number.is_finite()
            and abs(number) < 10 ** 20
            and number == int(number)
        )

        return str(int(number)) if is_whole else text

    def _parse_cell(self, text: str) -> str:
        """
        Parse the text of a cell by its type.
        """
        if self.cell_type == 's':
            return self.texts[int(text)] if text else ''

        if self.cell_type == 'b':
            return 'TRUE' if text == '1' else 'FALSE'

        return self._parse_number(text) if self.cell_type == 'n' else text

    def _save_cell(self, text: str):
        """
        Put a cell with a text into its line, the file has no empty cells and lines.
        """
        if not text or self.column > self.max_column_count:
            return

        # Any number of cells can name one text: 5 KB of a file hold 1900 cells of 4 MB each.
        self.letter_count += len(text)
        if (
            self.row > self.max_line_count
            or self.letter_count > self.max_letter_count
        ):
            raise CellFileError(LARGE_SPREADSHEET_TEXT)

        while len(self.lines) < self.row:
            self.lines.append([])
        line: list[str] = self.lines[self.row - 1]
        line.extend([''] * (self.column - len(line)))
        line[self.column - 1] = text

    def handle_start(self, tag: str, attributes: dict[str, str]):
        """
        Take the place of a line or of a cell, some programs do not write it.
        """
        super().handle_start(tag=tag, attributes=attributes)
        if tag == 'row':
            self.row = int(attributes.get('r', self.row + 1))
            self.column = 0
        elif tag == 'c':
            reference: str = attributes.get('r', '')
            self.column = self._parse_column(reference) or self.column + 1
            self.cell_type = attributes.get('t', 'n')
            self.pieces = []

    def handle_end(self, tag: str):
        """
        Keep a finished cell.
        """
        super().handle_end(tag)
        if tag == 'c':
            self._save_cell(self._parse_cell(self._take_text()).strip())


class Workbook:
    """
    Workbook .xlsx of Excel, LibreOffice, Google Sheets or Numbers.
    """

    def __init__(self, archive: ZipFile):
        self.archive: ZipFile = archive
        self.max_part_size: int = 200_000_000
        self.names: set[str] = set(archive.namelist())

    def _read_part(self, name: str, part: XmlPart):
        """
        Read a file of the workbook, a small archive can hold a huge one.
        """
        with self.archive.open(name) as part_file:
            content: bytes = part_file.read(self.max_part_size + 1)
        if len(content) > self.max_part_size:
            raise CellFileError(LARGE_SPREADSHEET_TEXT)

        part.read(content)

    def _find_sheet(self) -> str:
        """
        Return the path of the first sheet that is not hidden.
        """
        sheets: ElementList = ElementList('sheet')
        self._read_part(name='xl/workbook.xml', part=sheets)
        links: ElementList = ElementList('Relationship')
        self._read_part(name='xl/_rels/workbook.xml.rels', part=links)
        target_by_id: dict[str, str] = {
            link['Id']: link['Target']
            for link in links.elements
        }
        shown_sheets: list[dict[str, str]] = [
            sheet
            for sheet in sheets.elements
            if sheet.get('state', 'visible') == 'visible'
        ]
        sheet: dict[str, str] = (shown_sheets or sheets.elements)[0]

        # Excel writes 'worksheets/sheet1.xml', other programs '/xl/worksheets/sheet1.xml'.
        target: str = target_by_id[sheet['id']]

        return posixpath.join('/xl', target).lstrip('/')

    def read(self) -> list[list[str]]:
        """
        Read the lines of the first sheet.
        """
        if 'xl/workbook.xml' not in self.names:
            raise CellFileError(UNKNOWN_SPREADSHEET_TEXT)

        shared: SharedTexts = SharedTexts()
        if 'xl/sharedStrings.xml' in self.names:
            self._read_part(name='xl/sharedStrings.xml', part=shared)
        cells: SheetCells = SheetCells(shared.texts)
        self._read_part(name=self._find_sheet(), part=cells)

        return cells.lines


class SpreadsheetReader:
    """
    Reader of a file of Excel, which is a ZIP archive with XML files.
    """

    @staticmethod
    def is_spreadsheet(content: bytes) -> bool:
        """
        Check if a file is one of Excel and not a text.
        """
        return content.startswith((SPREADSHEET_SIGN, OLD_SPREADSHEET_SIGN))

    @staticmethod
    def parse(content: bytes) -> list[list[str]]:
        """
        Parse the first sheet of a file into lines of cells.
        """
        # Excel saves an .xlsx with a password as b'\xd0\xcf\x11\xe0…', the format of .xls.
        if content.startswith(OLD_SPREADSHEET_SIGN):
            raise CellFileError(OLD_SPREADSHEET_TEXT)

        try:
            with ZipFile(io.BytesIO(content)) as archive:
                return Workbook(archive).read()

        except CellFileError:
            raise

        except (
            BadZipFile,
            EOFError,
            LookupError,
            ParseError,
            RuntimeError,
            ValueError,
            zlib.error,
        ) as error:
            raise CellFileError(DAMAGED_SPREADSHEET_TEXT) from error
