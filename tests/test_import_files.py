from pathlib import Path

import pytest

from antidetect.constants import SEALED_FILE_KIND
from antidetect.import_files import ImportFileReader
from antidetect.profile_list import ProfileListParser
from antidetect.spreadsheet import CellFileError
from antidetect.store import Store
from antidetect.structures import ImportFile, ProfileList

SEALED = b'{"kind":"%b","format_number":1}\n' % SEALED_FILE_KIND.encode()
SEALED_SETTINGS = b'{"kind":"%b","format_number":2,"version":"6.2.0"}\n' % SEALED_FILE_KIND.encode()
COOKIES = b'[{"name": "sid", "value": "1", "domain": "shop.example"}]'
STATE = b'{"cookies": [{"name": "sid", "value": "1", "domain": "shop.example", "path": "/"}], "origins": []}'
NETSCAPE = b'# Netscape HTTP Cookie File\n.shop.example\tTRUE\t/\tFALSE\t0\tsid\t1\n'
TABLE = b'name,proxy\nShop 7,203.0.113.5:80\nNews,\n'
ADSPOWER = b'name=Shop 7\nproxytype=http\nproxy=203.0.113.5:80\ncookie=\n'


@pytest.fixture
def reader(tmp_path: Path) -> ImportFileReader:
    """Чтение файлов для пустой папки данных."""
    return ImportFileReader(ProfileListParser(Store(tmp_path)))


def read(reader: ImportFileReader, content_by_name: dict[str, bytes]) -> ProfileList:
    """Читает файлы по их именам."""
    return reader.read([
        ImportFile(name=name, content=content)
        for name, content in content_by_name.items()
    ])


@pytest.mark.parametrize(('content', 'expected'), [
    pytest.param(COOKIES, [('Shop 7', '', 1)], id='json'),
    pytest.param(STATE, [('Shop 7', '', 1)], id='playwright state'),
    pytest.param(NETSCAPE, [('Shop 7', '', 1)], id='cookies.txt'),
    pytest.param(
        TABLE,
        [('Shop 7', 'http://203.0.113.5:80', 0), ('News', '', 0)],
        id='table',
    ),
    pytest.param(ADSPOWER, [('Shop 7', 'http://203.0.113.5:80', 0)], id='adspower'),
])
def test_file_is_known_by_content(
    content: bytes,
    expected: list[tuple[str, str, int]],
    reader: ImportFileReader,
):
    """Расширение ни о чём не говорит: вид файла виден по содержимому."""
    found = read(reader, {'Shop 7.bin': content})
    assert [
        (listed.name, listed.proxy, len(listed.cookies.cookies) if listed.cookies else 0)
        for listed in found.profiles
    ] == expected


@pytest.mark.parametrize(('content', 'reason'), [
    pytest.param(b'{"a": 1}', 'does not know this file', id='other json'),
    pytest.param(b'', 'no profiles here', id='empty'),
    pytest.param(b'\x89PNG\r\n\x1a\n' + bytes(range(256)), 'cannot be read', id='picture'),
    pytest.param(SEALED, 'its own password', id='sealed'),
    pytest.param(b'{"kind": "abs-config"}', 'settings of a computer', id='settings'),
    pytest.param(SEALED_SETTINGS, 'settings of a computer', id='sealed settings'),
    pytest.param(
        b'[{"name": "a", "value": "b", "domain": "x.example", "expirationDate": 1}]',
        'No cookie of this file is good',
        id='expired',
    ),
])
def test_unknown_file_says_why(content: bytes, reason: str, reader: ImportFileReader):
    """Чужой файл отвечает понятной причиной, а не профилями из обрывков текста."""
    with pytest.raises(CellFileError, match=reason):
        read(reader, {'file.txt': content})


def test_folder_joins_files(reader: ImportFileReader):
    """Cookies находят свой профиль по имени, лишние файлы папки названы с причиной."""
    found = read(reader, {
        'all.csv': TABLE,
        'Shop 7.json': COOKIES,
        'Old.txt': NETSCAPE,
        'readme.txt': b'My shops\nand their logins',
        'package.json': b'{"name": "x"}',
        'logins.absprofiles': SEALED,
    })
    assert [(listed.line, listed.name, bool(listed.cookies)) for listed in found.profiles] == [
        (1, 'Shop 7', True),
        (2, 'News', False),
    ]
    assert [(left_out.line, left_out.name) for left_out in found.left_out] == [
        (3, 'readme.txt'),
        (4, 'package.json'),
        (5, 'logins.absprofiles'),
        (6, 'Old'),
    ]
    assert 'sites see your own IP' in found.left_out[-1].reason


def test_folder_names_unclear_line(reader: ImportFileReader):
    """Непонятная строка таблицы из папки названа файлом и строкой, пароля из неё не видно."""
    found = read(reader, {
        'all.csv': b'ann,203.0.113.5:80\nkim secret,203.0.113.7:80',
        'Old.txt': NETSCAPE,
    })
    assert [left_out.name for left_out in found.left_out] == ['all.csv:2', 'Old']


def test_folder_keeps_same_names(reader: ImportFileReader):
    """Два файла cookies с одним именем: первый у профиля таблицы, второй назван с причиной."""
    files = [
        ImportFile(name='all.csv', content=TABLE),
        ImportFile(name='News.json', content=COOKIES),
        ImportFile(name='News.txt', content=NETSCAPE),
    ]
    found = reader.read(files)
    assert [(listed.name, bool(listed.cookies)) for listed in found.profiles] == [
        ('Shop 7', False),
        ('News', True),
    ]
    assert [left_out.name for left_out in found.left_out] == ['News']


@pytest.mark.parametrize('file_name', [
    'shop 7.json', 'SHOP 7.json', ' Shop 7 .json', 'Shop_7.json', 'shop-7 cookies.json', 'cookies_Shop 7.json',
])
def test_folder_joins_similar_names(file_name: str, reader: ImportFileReader):
    """Регистр и пробелы в имени файла не делают из него второй профиль со своим IP."""
    found = read(reader, {'all.csv': TABLE, file_name: COOKIES})
    assert [(listed.name, bool(listed.proxy), bool(listed.cookies)) for listed in found.profiles] == [
        ('Shop 7', True, True),
        ('News', False, False),
    ]
    assert found.left_out == []


def test_folder_gives_login_to_its_own_name(reader: ImportFileReader):
    """Имена разнятся одним регистром: вход достаётся точному имени, а при споре никому."""
    table = b'name,proxy\nShop 7,203.0.113.5:1080\nshop 7,203.0.113.6:1080'
    exact = read(reader, {'all.csv': table, 'shop 7.json': COOKIES})
    assert [(listed.name, bool(listed.cookies)) for listed in exact.profiles] == [
        ('Shop 7', False),
        ('shop 7', True),
    ]
    unclear = read(reader, {'all.csv': table, 'SHOP 7.json': COOKIES})
    assert not any(listed.cookies for listed in unclear.profiles)
    assert [left_out.name for left_out in unclear.left_out] == ['SHOP 7']


def test_folder_keeps_unlike_name_out(reader: ImportFileReader):
    """«Shop 77» не «Shop 7», а «cookies» не имя вовсе: чужой вход не попадает под чужой прокси."""
    found = read(reader, {'all.csv': TABLE, 'Shop 77.json': COOKIES, 'cookies.json': COOKIES})
    assert not any(listed.cookies for listed in found.profiles)
    assert [left_out.name for left_out in found.left_out] == ['Shop 77', 'cookies']


def test_folder_joins_two_tables(reader: ImportFileReader):
    """В одной таблице cookies, в другой прокси: это один профиль, лишняя строка cookies остаётся за бортом."""
    table = b'name\tcookies\nshop 7\t' + COOKIES + b'\nOld\t' + COOKIES
    found = read(reader, {'logins.csv': table, 'all.csv': TABLE})
    assert [(listed.name, bool(listed.proxy), bool(listed.cookies)) for listed in found.profiles] == [
        ('Shop 7', True, True),
        ('News', False, False),
    ]
    assert [left_out.name for left_out in found.left_out] == ['Old']


def test_folder_without_proxies_keeps_cookies(reader: ImportFileReader):
    """В таблице нет ни одного прокси: файл cookies без строки остаётся своим профилем."""
    found = read(reader, {'all.csv': b'name\tcookies\nShop 7\t' + COOKIES, 'Old.txt': NETSCAPE})
    assert [listed.name for listed in found.profiles] == ['Shop 7', 'Old']
