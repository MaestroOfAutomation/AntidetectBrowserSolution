"""Файлы истории других браузеров: что из них берётся, что остаётся и что говорит отказ."""
import json
import shutil
import sqlite3
import zipfile
from collections.abc import AsyncIterator, Callable
from contextlib import closing
from pathlib import Path

import pytest

from antidetect.constants import (
    BOOKMARK_VISIT,
    DAMAGED_VISITS_TEXT,
    ENCRYPTED_VISITS_TEXT,
    LINK_VISIT,
    NO_VISITS_TEXT,
    TYPED_VISIT,
    VISIT_ARCHIVE_TEXT,
    VISIT_FOLDER_TEXT,
)
from antidetect.structures import ParsedVisits
from antidetect.visit_files import VisitFileParser, VisitFormatError
from tests.visit_browser import (
    OLD_CHROME_TABLES,
    ago_us,
    make_visit,
    write_chrome,
    write_firefox,
)

ENCRYPTED_TAKEOUT = {'Browser History': ['Your data is encrypted and cannot be exported']}


def make_page(url: str = 'https://shop.example/', **fields) -> dict:
    """Запись выгрузки Google Takeout: вчерашний переход по ссылке."""
    return {'url': url, 'title': 'Shop', 'time_usec': ago_us(1.0), 'page_transition': 'LINK', **fields}


def make_takeout(*pages: dict) -> str:
    """Выгрузка Google Takeout с этими страницами."""
    return json.dumps({'Browser History': list(pages), 'Typed Url': []}, ensure_ascii=False)


def write_zip(path: Path, content_by_name: dict[str, str]) -> Path:
    """Архив с этими файлами."""
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, content in content_by_name.items():
            archive.writestr(name, content)

    return path


def list_kinds(parsed: ParsedVisits) -> list[tuple[str, str, int]]:
    """Адрес, заголовок и вид каждого посещения."""
    return [(visit.url, visit.title, visit.transition) for visit in parsed.visits]


def refuse(path: Path) -> str:
    """Что говорит отказ на этот файл."""
    with pytest.raises(VisitFormatError) as refusal:
        VisitFileParser().parse_file(path)

    return str(refusal.value)


@pytest.mark.parametrize('tables', [None, OLD_CHROME_TABLES])
def test_chrome_file(tmp_path: Path, tables: str | None):
    """Из History берутся страницы, которые человек видел: не кадры, не слова поиска и не начало перенаправления."""
    write_chrome(
        tmp_path / 'History',
        [
            make_visit('https://typed.example/', 'Typed', transition=0x32000001),
            make_visit('https://link.example/', 'Link', transition=0x30000000),
            make_visit('https://form.example/', 'Form', transition=0x30000007),
            make_visit('https://after.example/', 'After redirect', transition=0x20000000),
            make_visit('https://before.example/', 'Before redirect', transition=0x10000000),
            make_visit('https://frame.example/', 'Frame', transition=0x30000003),
            make_visit('https://word.example/', 'Search word', transition=0x3000000A),
        ],
        **({'tables': tables} if tables else {}),
    )
    parsed = VisitFileParser().parse_file(tmp_path / 'History')
    assert (parsed.old_count, parsed.wrong_count) == (0, 0)
    assert list_kinds(parsed) == [
        ('https://typed.example/', 'Typed', TYPED_VISIT),
        ('https://link.example/', 'Link', LINK_VISIT),
        ('https://form.example/', 'Form', 0x30000007),
        ('https://after.example/', 'After redirect', LINK_VISIT),
    ]


def test_firefox_file(tmp_path: Path):
    """Из places.sqlite не берутся кадры, загрузки, обновления страницы и скрытые начала перенаправлений."""
    with closing(sqlite3.connect(tmp_path / 'places.sqlite')) as connection:
        write_firefox(connection, [
            ('https://link.example/', 'Link', 1, 0),
            ('https://typed.example/', 'Typed', 2, 0),
            ('https://bookmark.example/', 'Bookmark', 3, 0),
            ('https://after.example/', 'After redirect', 5, 0),
            ('https://before.example/', 'Before redirect', 1, 1),
            ('https://frame.example/', 'Frame', 4, 0),
            ('https://file.example/', 'Download', 7, 0),
            ('https://reload.example/', 'Reload', 9, 0),
        ])
    assert list_kinds(VisitFileParser().parse_file(tmp_path / 'places.sqlite')) == [
        ('https://link.example/', 'Link', LINK_VISIT),
        ('https://typed.example/', 'Typed', TYPED_VISIT),
        ('https://bookmark.example/', 'Bookmark', BOOKMARK_VISIT),
        ('https://after.example/', 'After redirect', LINK_VISIT),
    ]


def test_title_that_firefox_cuts(tmp_path: Path):
    """Firefox режет заголовок после 4096 байт, бывает и посреди буквы: из-за одного такого не пропадает весь файл."""
    cut_title = f'x{"Л" * 4096}'.encode()[:4096]
    with closing(sqlite3.connect(tmp_path / 'places.sqlite')) as connection:
        write_firefox(connection, [('https://long.example/', 'Long', 1, 0), ('https://shop.example/', 'Shop', 1, 0)])
        connection.execute('UPDATE moz_places SET title = CAST(? AS TEXT) WHERE id = 1', (cut_title,))
        connection.commit()
    visits = VisitFileParser().parse_file(tmp_path / 'places.sqlite').visits
    assert [visit.title for visit in visits] == [f'x{"Л" * 2047}\ufffd', 'Shop']


@pytest.mark.parametrize(
    ('content', 'visits'),
    [
        (
            {'Browser History': [make_page(page_transition='TYPED'), make_page('https://news.example/a', title='News')]},
            [('https://shop.example/', 'Shop', TYPED_VISIT), ('https://news.example/a', 'News', LINK_VISIT)],
        ),
        (
            {
                'metadata': {'browser_name': 'Safari', 'data_type': 'history'},
                'history': [
                    {'url': 'https://t.example/1', 'time_usec': ago_us(1.0), 'destination_url': 'https://shop.example/'},
                    {'url': 'https://shop.example/', 'time_usec': ago_us(1.0), 'title': 'Shop', 'source_url': 'https://t.example/1'},
                ],
            },
            [('https://shop.example/', 'Shop', LINK_VISIT)],
        ),
        (
            [
                {'id': '7', 'url': 'https://shop.example/', 'title': 'Shop', 'lastVisitTime': ago_us(1.0) / 1000, 'typedCount': 2},
                {'id': '8', 'url': 'https://news.example/', 'title': 'News', 'lastVisitTime': ago_us(1.0) / 1000, 'typedCount': 0},
            ],
            [('https://shop.example/', 'Shop', TYPED_VISIT), ('https://news.example/', 'News', LINK_VISIT)],
        ),
        (
            [{'Browser History': [make_page()]}, {'Browser History': [make_page('https://news.example/', title='News')]}],
            [('https://shop.example/', 'Shop', LINK_VISIT), ('https://news.example/', 'News', LINK_VISIT)],
        ),
    ],
    ids=['takeout', 'safari', 'extension', 'takeouts of two accounts'],
)
def test_json_exports(tmp_path: Path, content: dict | list, visits: list[tuple[str, str, int]]):
    """Выгрузки Google Takeout и Safari и список, который даёт расширениям chrome.history."""
    (tmp_path / 'History.json').write_text(json.dumps(content), encoding='utf-8')
    assert list_kinds(VisitFileParser().parse_file(tmp_path / 'History.json')) == visits


def test_visits_that_no_browser_keeps(tmp_path: Path):
    """Старше 90 дней браузер удаляет сам, а без веб-адреса и верного времени страницы нет: их только считают."""
    (tmp_path / 'History.json').write_text(make_takeout(
        make_page('https://young.example/', time_usec=ago_us(89.99)),
        make_page('https://old.example/', time_usec=ago_us(90.01)),
        make_page('https://older.example/', time_usec=ago_us(400.0)),
        make_page('https://future.example/', time_usec=ago_us(-1.0)),
        make_page('https://zero.example/', time_usec=0),
        make_page('https://words.example/', time_usec='yesterday'),
        make_page('chrome://settings/'),
        make_page('file:///home/ann/page.html'),
        make_page('https://'),
        make_page(None),
    ), encoding='utf-8')
    parsed = VisitFileParser().parse_file(tmp_path / 'History.json')
    assert [visit.url for visit in parsed.visits] == ['https://young.example/']
    assert (parsed.old_count, parsed.wrong_count) == (2, 7)


@pytest.mark.parametrize(
    ('url', 'saved_url'),
    [
        ('https://Shop.Example', 'https://shop.example/'),
        ('HTTPS://shop.example?Q=Lamp', 'https://shop.example/?Q=Lamp'),
        ('http://shop.example:8080#Top', 'http://shop.example:8080/#Top'),
        ('https://shop.example/Лампа', 'https://shop.example/Лампа'),
    ],
)
def test_address_as_chrome_writes_it(tmp_path: Path, url: str, saved_url: str):
    """Chrome ищет страницу по целому адресу, поэтому хост строчными буквами и с косой чертой после него."""
    (tmp_path / 'History.json').write_text(make_takeout(make_page(url)), encoding='utf-8')
    assert [visit.url for visit in VisitFileParser().parse_file(tmp_path / 'History.json').visits] == [saved_url]


def test_title_with_half_of_emoji(tmp_path: Path):
    """Сайт обрезал заголовок посреди эмодзи: такой текст не ложится в базу, половина заменена."""
    (tmp_path / 'History.json').write_text(json.dumps({'Browser History': [make_page(title='Shop \ud83d')]}), encoding='utf-8')
    [visit] = VisitFileParser().parse_file(tmp_path / 'History.json').visits
    assert visit.title == 'Shop ?'


@pytest.mark.parametrize('encoding', ['utf-8-sig', 'utf-16'])
def test_json_saved_again_by_editor(tmp_path: Path, encoding: str):
    """Блокнот Windows сохраняет JSON с отметкой BOM или в UTF-16."""
    (tmp_path / 'History.json').write_text(make_takeout(make_page(title='Лампа')), encoding=encoding)
    assert [visit.title for visit in VisitFileParser().parse_file(tmp_path / 'History.json').visits] == ['Лампа']


def test_archive_of_export(tmp_path: Path):
    """В архиве Takeout история лежит среди других выгрузок, а имена файлов переведены на язык аккаунта."""
    path = write_zip(tmp_path / 'takeout-20261226T101500Z-001.zip', {
        'Takeout/archive_browser.html': '<html></html>',
        'Takeout/Bookmarks/list.json': '[]',
        'Takeout/Chrome/Настройки.json': '{"Settings": []}',
        'Takeout/Chrome/История.json': make_takeout(make_page()),
        'Takeout/Мои действия/history.json': make_takeout(make_page('https://other.example/')),
    })
    assert [visit.url for visit in VisitFileParser().parse_file(path).visits] == ['https://shop.example/']


def test_archive_of_safari_with_profiles(tmp_path: Path):
    """Safari отдаёт все свои профили одним архивом, у каждого своя история: берутся все."""
    path = write_zip(tmp_path / 'Safari Export 2026-12-26.zip', {
        'Safari Export 2026-12-26/Extensions.json': '{"extensions": []}',
        'Safari Export 2026-12-26/History.json': json.dumps({'history': [make_page(), make_page(time_usec=ago_us(100.0))]}),
        'Safari Export 2026-12-26/History Work.json': json.dumps({'history': [make_page('https://work.example/'), make_page('about:blank')]}),
    })
    parsed = VisitFileParser().parse_file(path)
    assert [visit.url for visit in parsed.visits] == ['https://shop.example/', 'https://work.example/']
    assert (parsed.old_count, parsed.wrong_count) == (1, 1)


@pytest.mark.parametrize(
    'content',
    [
        b'',
        b'127.0.0.1\tFALSE\t/\tFALSE\t0\tsid\t1\n',
        b'{"history": "none"}',
        b'[{"name": "sid", "value": "1", "domain": "shop.example"}]',
        b'[' * 100_000,
    ],
    ids=['empty', 'text', 'other json', 'cookies', 'deep json'],
)
def test_file_without_history(tmp_path: Path, content: bytes):
    """Отказ называет файлы, которые подходят."""
    (tmp_path / 'file').write_bytes(content)
    assert refuse(tmp_path / 'file') == NO_VISITS_TEXT


def test_database_without_history(tmp_path: Path):
    """База SQLite другой программы."""
    with closing(sqlite3.connect(tmp_path / 'Cookies')) as connection:
        connection.execute('CREATE TABLE cookies(name TEXT)')
    assert refuse(tmp_path / 'Cookies') == NO_VISITS_TEXT


def test_cut_database(tmp_path: Path):
    """Файл скопировался не до конца."""
    write_chrome(tmp_path / 'History', [make_visit(f'https://shop.example/{number}' * 10) for number in range(300)])
    (tmp_path / 'cut').write_bytes((tmp_path / 'History').read_bytes()[:20_000])
    assert refuse(tmp_path / 'cut') == DAMAGED_VISITS_TEXT


def test_damaged_database(tmp_path: Path):
    """Чужой байт в имени таблицы, которое SQLite пишет в свою ошибку, и время не числом: тот же отказ, а не сбой."""
    write_chrome(tmp_path / 'History', [make_visit('https://shop.example/')])
    content = (tmp_path / 'History').read_bytes()
    (tmp_path / 'name').write_bytes(content.replace(b'tablevisits', b'tablev\xffsits'))
    assert refuse(tmp_path / 'name') == DAMAGED_VISITS_TEXT
    with closing(sqlite3.connect(tmp_path / 'History')) as connection, connection:
        connection.execute("UPDATE visits SET visit_time = 'never'")
    assert refuse(tmp_path / 'History') == DAMAGED_VISITS_TEXT


def test_folder_in_place_of_file(tmp_path: Path):
    """Выбрали папку профиля браузера вместо файла в ней."""
    assert refuse(tmp_path) == VISIT_FOLDER_TEXT


def test_encrypted_takeout(tmp_path: Path):
    """С паролем синхронизации Google вместо страниц пишет одну фразу: нужен файл самого браузера."""
    content = json.dumps(ENCRYPTED_TAKEOUT)
    (tmp_path / 'History.json').write_text(content, encoding='utf-8')
    assert refuse(tmp_path / 'History.json') == ENCRYPTED_VISITS_TEXT
    path = write_zip(tmp_path / 'takeout.zip', {'Takeout/Chrome/History.json': content})
    assert refuse(path) == ENCRYPTED_VISITS_TEXT


def test_takeout_without_visits(tmp_path: Path):
    """История в аккаунте пустая: это не ошибка файла, импортировать нечего."""
    (tmp_path / 'History.json').write_text(make_takeout(), encoding='utf-8')
    assert VisitFileParser().parse_file(tmp_path / 'History.json') == ParsedVisits(visits=[])


def test_archives_that_do_not_open(tmp_path: Path):
    """Обрезанный архив и архив с паролем: их надо распаковать самому."""
    path = write_zip(tmp_path / 'takeout.zip', {'Takeout/Chrome/History.json': make_takeout(make_page())})
    content = bytearray(path.read_bytes())
    (tmp_path / 'cut.zip').write_bytes(content[:-30])
    assert refuse(tmp_path / 'cut.zip') == VISIT_ARCHIVE_TEXT
    # Бит 0 флагов в обоих заголовках файла внутри: «зашифрован».
    content[6] |= 1
    content[content.index(b'PK\x01\x02') + 8] |= 1
    (tmp_path / 'secret.zip').write_bytes(content)
    assert refuse(tmp_path / 'secret.zip') == VISIT_ARCHIVE_TEXT


def test_damaged_archive(tmp_path: Path):
    """Испорчено имя файла внутри и место списка файлов: тот же отказ, а не сбой."""
    name = 'Takeout/Chrome/История.json'
    content = write_zip(tmp_path / 'takeout.zip', {name: make_takeout(make_page())}).read_bytes()
    (tmp_path / 'name.zip').write_bytes(content.replace(name.encode(), b'\xff' * len(name.encode())))
    assert refuse(tmp_path / 'name.zip') == VISIT_ARCHIVE_TEXT
    # Через 16 байт от начала последней записи архива стоит место списка файлов, 4 байта.
    place = content.index(b'PK\x05\x06') + 16
    wrong_place = len(content).to_bytes(4, 'little')
    (tmp_path / 'list.zip').write_bytes(content[:place] + wrong_place + content[place + 4:])
    assert refuse(tmp_path / 'list.zip') == VISIT_ARCHIVE_TEXT


def test_huge_file_of_archive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """В Takeout рядом с историей бывают гигабайты других выгрузок: такой файл не читается в память."""
    monkeypatch.setattr('antidetect.visit_files.VISIT_FILE_SIZE_LIMIT', 1000)
    path = write_zip(tmp_path / 'takeout.zip', {
        'Takeout/History.json': make_takeout(make_page()),
        'Takeout/Records.json': make_takeout(make_page(f'https://huge.example/{"x" * 1000}')),
    })
    assert [visit.url for visit in VisitFileParser().parse_file(path).visits] == ['https://shop.example/']


def test_archive_without_history(tmp_path: Path):
    """Вторая часть выгрузки Takeout: история осталась в первой."""
    assert refuse(write_zip(tmp_path / 'takeout-002.zip', {'Takeout/Drive/notes.json': '{}'})) == NO_VISITS_TEXT


def test_file_of_open_firefox(tmp_path: Path):
    """Открытый Firefox держит последние страницы в places.sqlite-wal: они тоже видны."""
    with closing(sqlite3.connect(tmp_path / 'places.sqlite')) as firefox:
        firefox.execute('PRAGMA journal_mode = WAL')
        firefox.execute('PRAGMA wal_autocheckpoint = 0')
        write_firefox(firefox, [('https://new.example/', 'New', 1, 0)])
        assert (tmp_path / 'places.sqlite-wal').stat().st_size
        parsed = VisitFileParser().parse_file(tmp_path / 'places.sqlite')
    assert [visit.url for visit in parsed.visits] == ['https://new.example/']


def test_file_of_open_chrome(tmp_path: Path):
    """Открытый Chrome никому не даёт читать свой файл через SQLite, а копия читается."""
    write_chrome(tmp_path / 'History', [make_visit('https://shop.example/')])
    with closing(sqlite3.connect(tmp_path / 'History', isolation_level=None)) as chrome:
        chrome.execute('BEGIN EXCLUSIVE')
        assert len(VisitFileParser().parse_file(tmp_path / 'History').visits) == 1


def test_file_in_middle_of_write(tmp_path: Path):
    """Браузер посреди записи: в файле уже новые страницы, прежние в History-journal. Берутся только прежние."""
    write_chrome(tmp_path / 'History', [make_visit(f'https://shop.example/{number}', 'Whole') for number in range(300)])
    with closing(sqlite3.connect(tmp_path / 'History', isolation_level=None)) as chrome:
        # С таким кешем SQLite кладёт страницы в файл, не дожидаясь конца записи.
        chrome.execute('PRAGMA cache_size = 5')
        chrome.execute('BEGIN IMMEDIATE')
        chrome.execute("UPDATE urls SET title = 'Half'")
        assert b'Half' in (tmp_path / 'History').read_bytes()
        visits = VisitFileParser().parse_file(tmp_path / 'History').visits
    assert [visit.title for visit in visits] == ['Whole'] * 300


def test_file_that_system_does_not_give(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Система не даёт прочитать файл: причина и что с этим делать."""
    write_chrome(tmp_path / 'History', [make_visit('https://shop.example/')])

    def refuse_copy(source: Path, target: Path):
        raise PermissionError(13, 'Permission denied', str(source))

    monkeypatch.setattr(shutil, 'copyfile', refuse_copy)
    assert refuse(tmp_path / 'History') == (
        'This file cannot be read: Permission denied. Close its browser and try again, or choose a copy of the file.'
    )


@pytest.fixture
def temp_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Временная папка системы, пустая: видно, что в ней осталось."""
    path = tmp_path / 'temp'
    path.mkdir()
    monkeypatch.setattr('tempfile.tempdir', str(path))

    return path


def cut_in_chunks(content: bytes, failure: Exception | None = None) -> Callable[[], AsyncIterator[bytes]]:
    """Файл, который приходит частями, а в конце может оборваться."""

    async def send() -> AsyncIterator[bytes]:
        for start in range(0, len(content), 1000):
            yield content[start:start + 1000]
        if failure:
            raise failure

    return send


async def test_file_that_comes_in_parts(tmp_path: Path, temp_path: Path):
    """Файл из окна и API приходит частями, после чтения во временной папке пусто."""
    write_chrome(tmp_path / 'History', [make_visit(f'https://shop.example/{number}') for number in range(50)])
    send = cut_in_chunks((tmp_path / 'History').read_bytes())
    assert len((await VisitFileParser().parse_chunks(send())).visits) == 50
    assert not list(temp_path.iterdir())


async def test_file_that_breaks_off(temp_path: Path):
    """Отправитель ушёл на середине: ошибка та же, временного файла нет."""
    with pytest.raises(ConnectionResetError):
        await VisitFileParser().parse_chunks(cut_in_chunks(b'x' * 5000, failure=ConnectionResetError('gone'))())
    assert not list(temp_path.iterdir())
