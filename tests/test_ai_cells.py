from pathlib import Path

import pytest

from antidetect.ai.cells import CellFileError, CellFiller, CellReader
from antidetect.ai.structures import AiTask, CellReport, NewProfiles
from antidetect.manager import ProfileManager
from antidetect.structures import Profile


@pytest.mark.parametrize(('text', 'lines'), [
    ('ann@mail.example\tBerlin\r\nbob@mail.example\tOslo\r\n', [['ann@mail.example', 'Berlin'], ['bob@mail.example', 'Oslo']]),
    ('Berlin\r\n', [['Berlin']]),
    ('Berlin', [['Berlin']]),
    ('ann\t\n\tOslo\n\n', [['ann', ''], ['', 'Oslo']]),
    ('Berlin\n\nOslo\n', [['Berlin'], [''], ['Oslo']]),
    ('"Main street 1\n""Rose"" house"\tBerlin\n', [['Main street 1\n"Rose" house', 'Berlin']]),
    ('"x9k\tBerlin\n"y7\tOslo\n', [['"x9k', 'Berlin'], ['"y7', 'Oslo']]),
    (' ann \xa0\tBerlin', [['ann', 'Berlin']]),
    ('\r\n\r\n', []),
])
def test_copied_cells(text: str, lines: list[list[str]]):
    """Ячейки из Excel и Google Таблиц: пустые остаются на местах, кавычка в начале пароля строк не съедает."""
    assert CellReader.parse_pasted(text) == lines


@pytest.mark.parametrize('content', [
    'email,city\nann@mail.example,"Köln, West"\n'.encode(),
    'email;city\r\nann@mail.example;"Köln, West"\r\n'.encode('utf-8-sig'),
    'email;city\r\nann@mail.example;Köln, West\r\n;\r\n'.encode('cp1252'),
    'email\tcity\r\nann@mail.example\tKöln, West\r\n'.encode('utf-16'),
])
def test_file_of_spreadsheet(content: bytes, monkeypatch: pytest.MonkeyPatch):
    """CSV из Google Таблиц и три вида из Excel: запятые, точки с запятой, табуляция и кодировка Windows."""
    monkeypatch.setattr('locale.getencoding', lambda: 'cp1252')
    assert CellReader.parse_file(content) == [['email', 'city'], ['ann@mail.example', 'Köln, West']]


@pytest.mark.parametrize(('content', 'reason'), [
    ('city\nKöln\n'.encode('cp1252'), 'save it as “CSV UTF-8”'),
    (b'\n,,\n', 'has no cells'),
])
def test_file_that_is_not_read(content: bytes, reason: str, monkeypatch: pytest.MonkeyPatch):
    """Файл Windows на Маке: сказано, как сохранить, а не введено «K?ln» на сайте."""
    monkeypatch.setattr('locale.getencoding', lambda: 'utf-8')
    with pytest.raises(CellFileError, match=reason):
        CellReader.parse_file(content)


PEOPLE = [['ann@mail.example', 'Berlin'], ['bob@mail.example', 'Oslo'], ['eve@mail.example', 'Rome']]
TITLED = [
    ['E-mail', 'Phone', 'Profile', 'CITY'],
    ['bob@mail.example', '1', 'shop 2', 'Oslo'],
    ['eve@mail.example', '2', 'Gone', 'Rome'],
    ['ann@mail.example', '3', 'Shop 1'],
]


@pytest.mark.parametrize(('changes', 'lines', 'options', 'texts', 'report'), [
    (
        {'profile_ids': ['p1', 'p2']},
        PEOPLE,
        {'name': 'email'},
        [('ann@mail.example', 'Berlin'), ('bob@mail.example', 'Oslo')],
        CellReport(row_ids=['p1', 'p2'], left_line_count=1, left_columns=[], unknown_profiles=[]),
    ),
    (
        {'profile_ids': ['p1', 'p2']},
        PEOPLE[:1],
        {'name': 'city', 'row_index': 1},
        [('', ''), ('', 'ann@mail.example')],
        CellReport(row_ids=['p2'], left_line_count=0, left_columns=['column 2'], unknown_profiles=[]),
    ),
    (
        {'profile_ids': ['p3']},
        TITLED,
        {'name': 'email'},
        [('', ''), ('bob@mail.example', 'Oslo'), ('ann@mail.example', '')],
        CellReport(row_ids=['p2', 'p1'], left_line_count=0, left_columns=['Phone'], unknown_profiles=['Gone']),
    ),
    (
        {'profile_ids': ['p3']},
        TITLED,
        {'name': 'email', 'is_file': True},
        [('bob@mail.example', 'Oslo'), ('ann@mail.example', '')],
        CellReport(row_ids=['p2', 'p1'], left_line_count=0, left_columns=['Phone'], unknown_profiles=['Gone']),
    ),
    (
        {'profile_ids': ['p3']},
        [['profile', 'email'], ['Gone', 'ann@mail.example']],
        {'name': 'email', 'is_file': True},
        [('', '')],
        CellReport(row_ids=[], left_line_count=0, left_columns=[], unknown_profiles=['Gone']),
    ),
    (
        {'uses_new_profiles': True, 'new_profiles': NewProfiles(count=2)},
        PEOPLE,
        {'name': 'email', 'row_index': 1},
        [('', ''), ('ann@mail.example', 'Berlin'), ('bob@mail.example', 'Oslo'), ('eve@mail.example', 'Rome')],
        CellReport(row_ids=['new-2', 'new-3', 'new-4'], left_line_count=0, left_columns=[], unknown_profiles=[]),
    ),
    (
        {'uses_new_profiles': True, 'new_profiles': NewProfiles(count=9)},
        PEOPLE[:2],
        {'name': 'email', 'is_file': True},
        [('ann@mail.example', 'Berlin'), ('bob@mail.example', 'Oslo')],
        CellReport(row_ids=['new-1', 'new-2'], left_line_count=0, left_columns=[], unknown_profiles=[]),
    ),
    (
        {'uses_new_profiles': True, 'new_profiles': NewProfiles(count=1)},
        [['ann@mail.example']] * 501,
        {'name': 'email'},
        [('ann@mail.example', '')] * 500,
        CellReport(row_ids=[f'new-{index}' for index in range(1, 501)], left_line_count=1, left_columns=[], unknown_profiles=[]),
    ),
])
def test_cells_become_values(
    tmp_path: Path,
    changes: dict,
    lines: list[list[str]],
    options: dict,
    texts: list[tuple[str, str]],
    report: CellReport,
):
    """Ячейки ложатся вниз и вправо или по заголовкам, новых профилей столько, сколько строк, лишнее названо."""
    store = ProfileManager(tmp_path).store
    for index in (1, 2, 3):
        store.save_profile(Profile(profile_id=f'p{index}', name=f'Shop {index}'))
    task = AiTask(prompt='Deliver to {email} in {city}', **changes)
    filler = CellFiller(store=store, task=task, names=['email', 'city'], list_row_ids=lambda: task.row_ids)
    assert filler.fill(lines=lines, **options) == report
    assert [
        tuple(task.get_typed_text(row_id=row_id, name=name) for name in ('email', 'city'))
        for row_id in task.row_ids
    ] == texts


def test_rows_of_repeat_grow(tmp_path: Path):
    """Открыт повтор двух прогонов из девяти: файл заполняет их строки, остальные семь не пропадают."""
    task = AiTask(prompt='Go to {city}', uses_new_profiles=True, new_profiles=NewProfiles(count=9))
    filler = CellFiller(
        store=ProfileManager(tmp_path).store,
        task=task,
        names=['city'],
        list_row_ids=lambda: [row_id for row_id in task.row_ids if row_id not in [f'new-{index}' for index in range(1, 8)]],
    )
    assert filler.fill(lines=[['Oslo'], ['Rome']], name='city', is_file=True).row_ids == ['new-8', 'new-9']
    assert task.new_profiles.count == 9
