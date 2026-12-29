import io
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from antidetect.ai.cells import CellReader
from antidetect.ai.result_files import ExcelWriter
from antidetect.spreadsheet import (
    CellFileError,
    SheetCells,
    SpreadsheetReader,
    Workbook,
)

MAIN = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
LINKS = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
SHEET = f'<worksheet xmlns="{MAIN}"><sheetData>{{}}</sheetData></worksheet>'


def make_workbook(cells: str = '', sheets: str = '', **parts: str) -> bytes:
    """Книга, как её пишет Excel: тексты отдельно, листы по ссылкам, ячейки с адресами."""
    sheets = sheets or '<sheet name="One" sheetId="1" r:id="rId1"/>'
    part_by_name = {
        'xl/workbook.xml': (
            f'<workbook xmlns="{MAIN}" xmlns:r="{LINKS}"><sheets>{sheets}</sheets></workbook>'
        ),
        'xl/_rels/workbook.xml.rels': (
            '<Relationships>'
            '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" Target="/xl/worksheets/sheet2.xml"/>'
            '</Relationships>'
        ),
        'xl/worksheets/sheet1.xml': SHEET.format(cells),
        'xl/worksheets/sheet2.xml': SHEET.format('<row><c t="str"><v>second</v></c></row>'),
        'xl/sharedStrings.xml': f'<sst xmlns="{MAIN}">{parts.pop("texts", "")}</sst>',
        **{name.replace('__', '/') + '.xml': part for name, part in parts.items()},
    }
    content = io.BytesIO()
    with ZipFile(content, mode='w', compression=ZIP_DEFLATED) as archive:
        for name, part in part_by_name.items():
            archive.writestr(name, part)

    return content.getvalue()


def test_parse_shared_texts():
    """Текст с разметкой собирается из кусков, подсказка чтения японского имени в него не входит."""
    texts = (
        '<si><t>name</t></si>'
        '<si><r><t>Shop </t></r><r><rPr><b/></rPr><t>DE</t></r></si>'
        '<si><t>東京</t><rPh sb="0" eb="2"><t>トウキョウ</t></rPh></si>'
        '<si><t xml:space="preserve">a_x000D_\nb_x005F_x000D_</t></si>'
    )
    cells = (
        '<row r="1"><c r="A1" t="s"><v>0</v></c></row>'
        '<row r="2"><c r="A2" t="s"><v>1</v></c><c r="B2" t="s"><v>2</v></c>'
        '<c r="C2" t="s"><v>3</v></c></row>'
    )

    assert SpreadsheetReader.parse(make_workbook(cells, texts=texts)) == [
        ['name'],
        ['Shop DE', '東京', 'a\r\nb_x000D_'],
    ]


@pytest.mark.parametrize(('cell', 'text'), [
    ('<c r="A1"><v>1080</v></c>', '1080'),
    ('<c r="A1"><v>1080.0</v></c>', '1080'),
    ('<c r="A1"><v>4.47911123456E+11</v></c>', '447911123456'),
    ('<c r="A1"><v>0.5</v></c>', '0.5'),
    ('<c r="A1" t="b"><v>1</v></c>', 'TRUE'),
    ('<c r="A1" t="str"><f>A2&amp;"x"</f><v>007</v></c>', '007'),
    ('<c r="A1" t="inlineStr"><is><t>00447911</t></is></c>', '00447911'),
])
def test_parse_cell_types(cell, text):
    """Число приходит без хвоста «.0» и без степени, текст из цифр остаётся как есть."""
    assert SpreadsheetReader.parse(make_workbook(f'<row r="1">{cell}</row>')) == [[text]]


def test_parse_gaps():
    """Пропущенные строки и столбцы остаются на своих местах, пустая ячейка с рамкой не в счёт."""
    cells = (
        '<row r="2"><c r="A2" s="4"/><c r="C2"><v>3</v></c><c r="AB2" s="4"/></row>'
        '<row r="1048576"><c r="A1048576" s="4"/></row>'
    )

    assert SpreadsheetReader.parse(make_workbook(cells)) == [[], ['', '', '3']]


def test_parse_hidden_sheet():
    """Скрытый первый лист пропускается."""
    sheets = (
        '<sheet name="One" sheetId="1" state="hidden" r:id="rId1"/>'
        '<sheet name="Two" sheetId="2" r:id="rId2"/>'
    )

    assert SpreadsheetReader.parse(make_workbook(sheets=sheets)) == [['second']]


def test_parse_own_file():
    """Свой файл результатов, где у ячеек нет адресов, читается обратно."""
    rows = [['name', 'proxy'], ['Shop & Co', '=1+1']]

    assert CellReader.parse_file(ExcelWriter().write(rows)) == rows


@pytest.mark.parametrize(('content', 'message'), [
    (b'PK\x03\x04 broken', 'damaged'),
    (b'\xd0\xcf\x11\xe0' + b'\0' * 100, 'password or the old format'),
    (make_workbook('<row><c t="s"><v>7</v></c></row>'), 'damaged'),
    (make_workbook('<row>'), 'damaged'),
    (
        make_workbook(
            xl__worksheets__sheet1=(
                '<!DOCTYPE x [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;">]>'
                f'<worksheet xmlns="{MAIN}"><sheetData><row><c t="str"><v>&b;</v></c></row>'
                '</sheetData></worksheet>'
            ),
        ),
        'damaged',
    ),
    (
        make_workbook('<row r="90000"><c r="A90000"><v>1</v></c></row>'),
        'too large',
    ),
], ids=['no archive', 'xls', 'lost text', 'cut', 'entities', 'far row'])
def test_parse_bad_file(content, message):
    """Плохой файл отвечает понятным текстом и не раскрывает сущности XML."""
    with pytest.raises(CellFileError, match=message):
        SpreadsheetReader.parse(content)


def test_read_zip_bomb():
    """Маленький архив с огромным листом не распаковывается целиком."""
    with ZipFile(io.BytesIO(make_workbook(' ' * 1_000_000))) as archive:
        workbook = Workbook(archive)
        workbook.max_part_size = 1000

        with pytest.raises(CellFileError, match='too large'):
            workbook.read()


def test_shared_text_bomb():
    """Много ячеек с одним большим текстом: файл в несколько килобайт не занимает всю память."""
    cells = SheetCells(['x' * 1000])
    cells.max_letter_count = 2500

    with pytest.raises(CellFileError, match='too large'):
        cells.read(SHEET.format('<row><c t="s"><v>0</v></c></row>' * 3).encode())


def test_parse_other_archive():
    """Таблица LibreOffice .ods и любой другой архив просят сохранить таблицу иначе."""
    content = io.BytesIO()
    with ZipFile(content, mode='w') as archive:
        archive.writestr('content.xml', '<x/>')

    with pytest.raises(CellFileError, match=r'save it as \.xlsx or CSV'):
        CellReader.parse_file(content.getvalue())
