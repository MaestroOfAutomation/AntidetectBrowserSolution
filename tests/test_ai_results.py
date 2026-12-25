"""Файл с результатами прогонов: поля по выбору, четыре формата, формулы и пароли."""

import csv
import io
import json
import re
from datetime import UTC, datetime
from xml.etree import ElementTree
from zipfile import ZipFile

import pytest

from antidetect.ai.result_files import ResultTable
from antidetect.ai.structures import (
    AiRun,
    EntryKind,
    MadeUpValue,
    ResultChoice,
    ResultFormat,
    RunEntry,
    RunStatus,
    Verdict,
)

FORMULA = '=HYPERLINK("http://bad.example")'
CELL_PATH = './/{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'


def make_run(**changes) -> AiRun:
    """Удачный прогон, который вошёл с почтой и паролем и нашёл номер заказа."""
    fields = {
        'task_id': 't1',
        'profile_id': 'p1',
        'profile_name': 'Shop 1',
        'model': 'small',
        'status': RunStatus.DONE,
        'verdict': Verdict.SUCCESS,
        'text_by_name': {'email': 'ann@mail.example', 'password': 'Kq7'},
        'result_by_name': {'order': 'A-1'},
        'entries': [RunEntry(kind=EntryKind.PERSON, text='Order a sofa')],
    }

    return AiRun(**(fields | changes))


def read_excel(content: bytes) -> list[list[str]]:
    """Ячейки листа: у текста перед ним буква t, у числа n."""
    with ZipFile(io.BytesIO(content)) as archive:
        assert archive.testzip() is None
        parts = {name: ElementTree.fromstring(archive.read(name)) for name in archive.namelist()}

    return [
        [('t' if cell.get('t') else 'n') + ''.join(cell.itertext()) for cell in row]
        for row in parts['xl/worksheets/sheet1.xml'].iterfind(f'{CELL_PATH}row')
    ]


@pytest.mark.parametrize(('file_format', 'text'), [
    (ResultFormat.CSV, 'found: order,email\r\nA-1,ann@mail.example\r\n,bob@mail.example\r\n'),
    (ResultFormat.EXCEL, 'found: order\temail\r\nA-1\tann@mail.example\r\n\tbob@mail.example\r\n'),
    (ResultFormat.LINES, 'A-1:ann@mail.example\n:bob@mail.example\n'),
])
def test_fields_go_in_chosen_order(file_format: ResultFormat, text: str):
    """В файле только выбранные поля и в том порядке, в котором их нажали. Чего прогон не нашёл, то пусто."""
    runs = [make_run(), make_run(text_by_name={'email': 'bob@mail.example'}, result_by_name={})]
    choice = ResultChoice(columns=['found: order', 'email'], file_format=file_format)
    assert ResultTable(runs).generate_text(choice) == text


def test_json_keeps_numbers_and_letters():
    """В JSON цена и секунды остаются числами, а кириллица читается глазами."""
    run = make_run(result_by_name={'город': 'Берлин'}, cost_usd=0.00415, duration_s=38.4)
    choice = ResultChoice(columns=['found: город', 'cost', 'seconds'], file_format=ResultFormat.JSON)
    text = ResultTable([run]).generate_text(choice)
    assert 'Берлин' in text
    assert json.loads(text) == [{'found: город': 'Берлин', 'cost': 0.0042, 'seconds': 38}]


def test_lines_have_no_empty_and_no_broken_ones():
    """Прогон без выбранных полей не оставляет пустой строки, перенос строки внутри ответа не рвёт её."""
    runs = [make_run(result_by_name={'address': 'Main st. 1\n Berlin'}), make_run(result_by_name={})]
    choice = ResultChoice(columns=['found: address'], file_format=ResultFormat.LINES, separator='|')
    assert ResultTable(runs).generate_text(choice) == 'Main st. 1 Berlin\n'


def test_time_is_of_this_computer():
    """Время в таблице местное и в виде, который Excel понимает как дату."""
    evening = datetime(2026, 12, 22, 23, 30, 5).astimezone()
    table = ResultTable([make_run(created_at=evening.astimezone(UTC))])
    text = table.generate_text(ResultChoice(columns=['started']))
    assert text.splitlines()[1] == '2026-12-22 23:30:05'


@pytest.mark.parametrize(('file_format', 'has_quote'), [
    (ResultFormat.CSV, True),
    (ResultFormat.EXCEL, True),
    (ResultFormat.JSON, False),
    (ResultFormat.LINES, False),
])
def test_formula_of_page_is_quoted(file_format: ResultFormat, has_quote: bool):
    """Сайт подсунул формулу в ответ: в тексте для таблицы она остаётся текстом, телефон не портится."""
    run = make_run(result_by_name={'order': FORMULA, 'phone': '+44 7911 123456'})
    table = ResultTable([run])
    choice = ResultChoice(columns=['found: order', 'found: phone'], file_format=file_format)
    text = table.generate_text(choice)
    assert ("'=HYPERLINK(" in text) is has_quote
    assert "'+44" not in text


@pytest.mark.parametrize('file_format', [ResultFormat.CSV, ResultFormat.EXCEL])
def test_password_stays_as_site_got_it(file_format: ResultFormat):
    """С '-' начинается каждый 47-й пароль приложения. Апостроф от формул перед ним, и вход по файлу не удаётся."""
    run = make_run(text_by_name={'user': '@ann', 'password': '-4i2mA.#2IM6o#'})
    text = ResultTable([run]).generate_text(ResultChoice(columns=['user', 'password'], file_format=file_format))
    assert re.split(r'[,\t]', text.splitlines()[1]) == ['@ann', '-4i2mA.#2IM6o#']


def test_excel_keeps_texts_as_texts():
    """В .xlsx формула и длинный номер лежат текстом без лишнего апострофа, цена числом, знаки управления убраны."""
    found = {'order': FORMULA, 'card': '00447911123456', 'note': 'a\x00 <b>&\ufffe'}
    table = ResultTable([make_run(result_by_name=found, cost_usd=0.0041)])
    columns = ['found: order', 'found: card', 'found: note', 'cost']
    content = table.generate_file(ResultChoice(columns=columns, file_format=ResultFormat.EXCEL))
    [titles, cells] = read_excel(content)
    assert titles == [f't{column}' for column in columns]
    assert cells == [f't{FORMULA}', 't00447911123456', 'ta <b>&', 'n0.0041']


@pytest.mark.parametrize(('file_format', 'has_mark'), [
    (ResultFormat.CSV, True),
    (ResultFormat.JSON, False),
    (ResultFormat.LINES, False),
])
def test_mark_of_utf8_is_only_for_excel(file_format: ResultFormat, has_mark: bool):
    """Метка UTF-8 нужна Excel для CSV, скрипту в JSON и в строках она мешает."""
    content = ResultTable([make_run()]).generate_file(ResultChoice(columns=['email'], file_format=file_format))
    assert content.startswith(b'\xef\xbb\xbf') is has_mark


def test_table_keeps_value_named_as_column():
    """Значения задачи зовут {place} и {outcome}: в таблице есть и они, и такие же колонки приложения."""
    text_by_name = {'place': 'Table 7', 'outcome': 'win', 'email': 'ann@mail.example'}
    table = ResultTable([make_run(exit_place='DE Berlin', text_by_name=text_by_name)])
    assert table.title_by_value_column == {'value: place': 'place', 'value: outcome': 'outcome', 'email': 'email'}
    [line] = csv.DictReader(io.StringIO(table.generate_text(ResultChoice(columns=table.columns))))
    shown = [line[name] for name in ('value: place', 'place', 'value: outcome', 'outcome', 'email')]
    assert shown == ['Table 7', 'DE Berlin', 'win', 'success', 'ann@mail.example']


def test_passwords_are_known_and_hidden():
    """Пароль найден и среди значений, и среди ответов, с точками вместо него в тексте не остаётся ни одного."""
    run = make_run(text_by_name={'door': 'Kq7'}, secret_names=['door'], result_by_name={'new password': 'Vx9', 'order': 'A-1'})
    table = ResultTable([run], secret_text='•••')
    assert table.secret_columns == {'door', 'found: new password'}
    text = table.generate_text(ResultChoice(columns=table.columns))
    assert 'Kq7' not in text
    assert 'Vx9' not in text
    assert 'A-1' in text


@pytest.mark.parametrize(('secret_text', 'cell'), [
    ('', 'Flavour: Strawberry, Password: Vx9'),
    ('•••', 'Flavour: Strawberry, Password: •••'),
])
def test_answers_of_ai_are_in_file(secret_text: str, cell: str):
    """В файле видно, что ИИ заполнил сам. Без паролей нет и придуманного, а сомнительное туда не идёт."""
    values = [
        MadeUpValue(field_name='Flavour', text='Strawberry'),
        MadeUpValue(field_name='Password', text='Vx9'),
        MadeUpValue(field_name='Guests', text='2', is_maybe_given=True),
    ]
    table = ResultTable([make_run(made_up_values=values)], secret_text=secret_text)
    assert table.lines[0]['filled in by the ai itself'] == cell
