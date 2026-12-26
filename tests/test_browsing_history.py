"""Импорт истории в закрытый профиль: что меняется в его файле, откуда берётся первый и что говорит отказ."""
import asyncio
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from antidetect.constants import (
    CHECK_PROXY,
    CHROME_EPOCH_OFFSET_US,
    DAMAGED_OWN_VISITS_TEXT,
    TYPED_VISIT,
    VISITS_FILE,
)
from antidetect.manager import (
    ProfileManager,
    ProfileOpenElsewhereError,
    ProfileOpenError,
)
from antidetect.structures import (
    HistoryEventKind,
    ParsedVisits,
    Profile,
    ProfileStatus,
    SavedVisits,
    SiteVisit,
)
from tests.visit_browser import (
    CHROME_TABLES,
    OLD_CHROME_TABLES,
    FakeHistoryBrowser,
    count_visits,
    fake_history_launches,
    make_visit,
    read_pages,
    write_chrome,
)

SHOP_VISITS = [
    make_visit('https://shop.example/', 'Shop', days=3.0, transition=TYPED_VISIT),
    make_visit('https://shop.example/', 'Shop: sale', days=2.0),
    make_visit('https://news.example/', 'News', days=1.0),
]


@pytest.fixture
def browser(monkeypatch: pytest.MonkeyPatch) -> FakeHistoryBrowser:
    """Подставной браузер вместо настоящего при каждом запуске."""
    return fake_history_launches(monkeypatch)


@pytest.fixture
def manager(tmp_path: Path, browser: FakeHistoryBrowser) -> ProfileManager:
    """Менеджер с профилем Shop, который ещё не запускали."""
    profile_manager = ProfileManager(tmp_path)
    profile_manager.store.save_profile(Profile(profile_id='shop', name='Shop'))
    profile_manager.browsing_history.lock_wait_s = 0.05

    return profile_manager


@pytest.fixture
def path(manager: ProfileManager) -> Path:
    """Место файла истории профиля, самого файла ещё нет."""
    return manager.store.determine_browser_path(manager.store.get_profile('shop')) / VISITS_FILE


async def import_visits(manager: ProfileManager, visits: list[SiteVisit]) -> SavedVisits:
    """Импорт этих посещений в профиль Shop."""
    return await manager.save_visits(profile_id='shop', parsed=ParsedVisits(visits=visits))


@pytest.mark.parametrize('tables', [CHROME_TABLES, OLD_CHROME_TABLES])
async def test_pages_join_own_history(manager: ProfileManager, browser: FakeHistoryBrowser, path: Path, tables: str):
    """Свои страницы профиля на месте, у общей страницы посещения сложены, браузер для этого не запускается."""
    write_chrome(path, [make_visit('https://shop.example/', 'My shop', days=0.5), make_visit('https://own.example/', 'Own')], tables=tables)
    assert await import_visits(manager, SHOP_VISITS) == SavedVisits(saved=3)
    assert read_pages(path) == {
        'https://shop.example/': ('My shop', 3, 1),
        'https://own.example/': ('Own', 1, 0),
        'https://news.example/': ('News', 1, 0),
    }
    assert count_visits(path) == 5
    assert not browser.launches


async def test_visit_as_chrome_writes_it(manager: ProfileManager, path: Path):
    """Время с 1601 года, последнее посещение страницы самое позднее, а заголовок от него же."""
    write_chrome(path, [])
    await import_visits(manager, SHOP_VISITS)
    with closing(sqlite3.connect(path)) as connection:
        page_id, title, last_visit_time = connection.execute(
            "SELECT id, title, last_visit_time FROM urls WHERE url = 'https://shop.example/'",
        ).fetchone()
        visits = connection.execute(
            'SELECT visit_time, from_visit, transition, segment_id, visit_duration FROM visits WHERE url = ? ORDER BY visit_time',
            (page_id,),
        ).fetchall()
    times = [visit.time_us + CHROME_EPOCH_OFFSET_US for visit in SHOP_VISITS[:2]]
    assert (title, last_visit_time) == ('Shop: sale', times[1])
    assert visits == [(times[0], 0, 0x30000001, 0, 0), (times[1], 0, 0x30000000, 0, 0)]


async def test_older_visits_of_own_page(manager: ProfileManager, path: Path):
    """Старые посещения не отодвигают назад последнее посещение своей страницы."""
    own_visit = make_visit('https://shop.example/', 'My shop', days=0.5)
    write_chrome(path, [own_visit])
    await import_visits(manager, SHOP_VISITS[:2])
    with closing(sqlite3.connect(path)) as connection:
        [last_visit_time] = connection.execute('SELECT last_visit_time FROM urls').fetchone()
    assert last_visit_time == own_visit.time_us + CHROME_EPOCH_OFFSET_US


async def test_same_file_twice(manager: ProfileManager, path: Path):
    """Повторный импорт ничего не удваивает, и повторы внутри самого файла тоже."""
    write_chrome(path, [])
    assert await import_visits(manager, SHOP_VISITS + SHOP_VISITS[:1]) == SavedVisits(saved=3, known=1)
    pages = read_pages(path)
    more = [*SHOP_VISITS, make_visit('https://new.example/', 'New')]
    assert await import_visits(manager, more) == SavedVisits(saved=1, known=3)
    assert read_pages(path) == {**pages, 'https://new.example/': ('New', 1, 0)}


async def test_never_started_profile(manager: ProfileManager, browser: FakeHistoryBrowser, path: Path):
    """Первый файл заводит браузер профиля в другой папке без окна, сети и расширений, в профиле появляется только он."""
    assert await import_visits(manager, SHOP_VISITS) == SavedVisits(saved=3)
    [options] = browser.launches
    assert (options['proxy'], options['headless'], options['cdp'], options['extension_paths']) == (CHECK_PROXY, True, False, [])
    assert not options['user_data_dir'].exists()
    browser_path = manager.store.determine_browser_path(manager.store.get_profile('shop'))
    assert [item.relative_to(browser_path).as_posix() for item in browser_path.rglob('*') if item.is_file()] == [VISITS_FILE]
    assert list(read_pages(path)) == ['https://shop.example/', 'https://news.example/']
    if sys.platform != 'win32':
        assert path.stat().st_mode & 0o777 == 0o600


async def test_many_new_profiles_at_once(manager: ProfileManager, browser: FakeHistoryBrowser):
    """Скрипт раздаёт историю двадцати новым профилям: одновременно открыты не больше трёх браузеров."""
    browser.gate.clear()
    profiles = [manager.store.save_profile(Profile(name=f'New {number}')) for number in range(20)]
    imports = [
        asyncio.create_task(manager.save_visits(profile_id=profile.profile_id, parsed=ParsedVisits(visits=SHOP_VISITS)))
        for profile in profiles
    ]
    await asyncio.sleep(0.2)
    assert len(browser.launches) == 3
    browser.gate.set()
    assert await asyncio.gather(*imports) == [SavedVisits(saved=3)] * 20


async def test_journal_of_deleted_history(manager: ProfileManager, path: Path):
    """History удалили, а History-journal прерванной записи остался: SQLite вписал бы его страницы в новый файл."""
    path.parent.mkdir(parents=True)
    journal_path = path.with_name('History-journal')
    journal_path.write_bytes(b'\xd9\xd5\x05\xf9\x20\xa1\x63\xd7old pages')
    await import_visits(manager, SHOP_VISITS)
    assert not journal_path.exists()


async def test_browser_that_makes_no_history(manager: ProfileManager, browser: FakeHistoryBrowser, path: Path):
    """Браузер закрылся без файла истории: отказ говорит, что делать, в профиле ничего не появилось."""
    browser.makes_file = False
    with pytest.raises(OSError, match='The browser of Shop has made no history file. Start the profile, stop it and try again.'):
        await import_visits(manager, SHOP_VISITS)
    assert not path.parent.exists()
    assert not browser.launches[0]['user_data_dir'].exists()


async def test_other_program_starts_profile_meanwhile(manager: ProfileManager, browser: FakeHistoryBrowser, path: Path):
    """Пока делался первый файл, профиль открыла другая программа: её файл цел."""
    browser.on_close = lambda: write_chrome(path, [make_visit('https://own.example/', 'Own')])
    with pytest.raises(ProfileOpenElsewhereError, match='Shop runs in another program'):
        await import_visits(manager, SHOP_VISITS)
    assert list(read_pages(path)) == ['https://own.example/']
    assert [item.name for item in path.parent.iterdir()] == ['History']


async def test_file_that_other_program_holds(manager: ProfileManager, path: Path):
    """Профиль открыт в другой программе: импорт не ждёт её и не меняет файл."""
    write_chrome(path, [])
    with closing(sqlite3.connect(path, isolation_level=None)) as other_program:
        other_program.execute('BEGIN EXCLUSIVE')
        with pytest.raises(ProfileOpenElsewhereError, match='Shop runs in another program: close it there first'):
            await import_visits(manager, SHOP_VISITS)
    assert count_visits(path) == 0


@pytest.mark.parametrize('content', [b'', b'no database at all' * 100], ids=['empty', 'text'])
async def test_damaged_own_history(manager: ProfileManager, path: Path, content: bytes):
    """Битый файл браузер сам не чинит: отказ называет его место, и без него импорт проходит."""
    path.parent.mkdir(parents=True)
    path.write_bytes(content)
    with pytest.raises(OSError) as refusal:
        await import_visits(manager, SHOP_VISITS)
    assert str(refusal.value) == DAMAGED_OWN_VISITS_TEXT.format(profile='Shop', path=path)
    assert path.read_bytes() == content
    path.unlink()
    assert (await import_visits(manager, SHOP_VISITS)).saved == 3


async def test_failure_halfway(manager: ProfileManager, path: Path):
    """Запись сорвалась на последней странице, как на полном диске: в файле всё как было."""
    write_chrome(path, [make_visit('https://own.example/', 'Own')])
    with closing(sqlite3.connect(path)) as connection:
        connection.execute(
            'CREATE TRIGGER full_disk BEFORE INSERT ON visits WHEN (SELECT count(*) FROM visits) = 3 '
            "BEGIN SELECT RAISE(ABORT, 'database or disk is full'); END",
        )
    with pytest.raises(OSError, match='The history was not saved: database or disk is full'):
        await import_visits(manager, SHOP_VISITS)
    assert read_pages(path) == {'https://own.example/': ('Own', 1, 0)}
    assert count_visits(path) == 1
    assert not manager.history.list_events('shop')


async def test_open_profile_is_refused(manager: ProfileManager, browser: FakeHistoryBrowser, path: Path):
    """Открытый браузер держит файл у себя: импорт просит его закрыть."""
    write_chrome(path, [])
    state = manager.determine_state('shop')
    state.session = SimpleNamespace(closed=asyncio.Event())
    state.status = ProfileStatus.RUNNING
    with pytest.raises(ProfileOpenError, match='Shop is open, and an open browser keeps its history file to itself: close it first'):
        await import_visits(manager, SHOP_VISITS)
    assert count_visits(path) == 0
    assert not manager.importing_ids


async def test_import_in_journal_of_profile(manager: ProfileManager, path: Path):
    """В журнале профиля одна строка: импорт без новых посещений туда не попадает."""
    write_chrome(path, [])
    await import_visits(manager, SHOP_VISITS)
    await import_visits(manager, SHOP_VISITS)
    await import_visits(manager, [])
    [event] = manager.history.list_events('shop')
    assert (event.event, event.visit_count) == (HistoryEventKind.VISITS_IMPORTED, 3)
