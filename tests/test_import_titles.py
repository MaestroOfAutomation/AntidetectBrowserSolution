import json
import unicodedata

import pytest

from antidetect.constants import IMPORT_TITLES_PATH
from antidetect.gui.constants import LANGUAGE_TITLE_BY_CODE
from antidetect.import_titles import ImportTitles
from antidetect.profile_list import ProfileListParser
from antidetect.store import Store

WORDS = json.loads(IMPORT_TITLES_PATH.read_text(encoding='utf-8'))
LANGUAGES = sorted(WORDS['titles'])
TITLES = ImportTitles()


@pytest.fixture
def parser(tmp_path) -> ProfileListParser:
    """Разборщик таблиц с пустым хранилищем."""
    return ProfileListParser(Store(tmp_path))


def test_window_languages_have_titles():
    """Заголовки есть на каждом языке окна."""
    assert LANGUAGE_TITLE_BY_CODE.keys() == WORDS['titles'].keys() == WORDS['titles_beside_port'].keys()


def test_title_has_one_field():
    """Одно слово не значит в двух языках разные поля, и рядом с портом тоже."""
    fields_by_title: dict[str, set[str]] = {}
    for group in WORDS.values():
        for titles_by_field in group.values():
            for field_name, titles in titles_by_field.items():
                for title in titles:
                    fields_by_title.setdefault(TITLES.fold(title), set()).add(field_name)
    assert '' not in fields_by_title
    assert {title: names for title, names in fields_by_title.items() if len(names) > 1} == {}


@pytest.mark.parametrize('language', LANGUAGES)
def test_titles_of_language(language):
    """Заголовок узнаётся с большой буквы, без диакритики, с подчёркиванием и из файла с Мака."""
    for field_name, titles in WORDS['titles'][language].items():
        for title in titles:
            plain = ''.join(sign for sign in unicodedata.normalize('NFD', title) if not unicodedata.combining(sign))
            for spelling in (title, title.title(), title.upper(), title.replace(' ', '_'), plain, unicodedata.normalize('NFD', title)):
                assert TITLES.find_field(spelling) == field_name, spelling


@pytest.mark.parametrize('language', LANGUAGES)
def test_parse_table_of_language(parser, language):
    """Таблица с заголовками на языке человека даёт имя, заметку и прокси из столбцов."""
    titles = WORDS['titles'][language]
    parts = WORDS['titles_beside_port'][language]
    for host in (titles['proxy_host'][0], parts['proxy_host'][0]):
        header = [
            titles['name'][0],
            titles['notes'][0],
            parts['proxy_type'][0],
            host,
            titles['proxy_port'][-1],
            parts['proxy_username'][0],
            parts['proxy_password'][0],
        ]
        text = f'{",".join(header).title()}\nShop,paid,socks5,203.0.113.5,1080,bob,pw\n'
        profile_list = parser.parse_text(text)

        listed = profile_list.profiles[0]
        assert (listed.name, listed.fields.notes) == ('Shop', 'paid')
        assert listed.fields.proxy == 'socks5://bob:pw@203.0.113.5:1080'
        assert profile_list.unknown_columns == []


@pytest.mark.parametrize(('text', 'names'), [
    ('Ad\nTen\n', ['Ad', 'Ten']),
    ('Pasta,203.0.113.5:80\nPizza,203.0.113.6:80\n', ['Pasta', 'Pizza']),
    ('Grupo,203.0.113.5:80\nMail,203.0.113.6:80\n', ['Grupo', 'Mail']),
    ('Ad,Proxy\nShop,203.0.113.5:80\n', ['Shop']),
    ('Tên\nShop\n', ['Shop']),
])
def test_parse_word_that_is_title(parser, text, names):
    """Первый профиль списка без заголовков не пропадает, хотя его имя значит «имя» или «папка»."""
    assert [listed.name for listed in parser.parse_text(text).profiles] == names
