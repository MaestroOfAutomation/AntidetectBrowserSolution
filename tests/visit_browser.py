"""Подставная история: файлы, какими их оставляют Chrome и Firefox, и браузер без процесса, который заводит пустой."""
import asyncio
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from antidetect.constants import CHROME_EPOCH_OFFSET_US, LINK_VISIT, VISITS_FILE
from antidetect.launcher import Launcher
from antidetect.structures import SiteVisit

DAY_US = 24 * 60 * 60 * 1_000_000  # 1 day
CHROME_TABLES = """
CREATE TABLE urls(id INTEGER PRIMARY KEY AUTOINCREMENT, url LONGVARCHAR, title LONGVARCHAR, visit_count INTEGER DEFAULT 0 NOT NULL, typed_count INTEGER DEFAULT 0 NOT NULL, last_visit_time INTEGER NOT NULL, hidden INTEGER DEFAULT 0 NOT NULL);
CREATE TABLE visits(id INTEGER PRIMARY KEY AUTOINCREMENT, url INTEGER NOT NULL, visit_time INTEGER NOT NULL, from_visit INTEGER, external_referrer_url TEXT, transition INTEGER DEFAULT 0 NOT NULL, segment_id INTEGER, visit_duration INTEGER DEFAULT 0 NOT NULL, incremented_omnibox_typed_score BOOLEAN DEFAULT FALSE NOT NULL, opener_visit INTEGER, originator_cache_guid TEXT, originator_visit_id INTEGER, originator_from_visit INTEGER, originator_opener_visit INTEGER, is_known_to_sync BOOLEAN DEFAULT FALSE NOT NULL, consider_for_ntp_most_visited BOOLEAN DEFAULT FALSE NOT NULL, visited_link_id INTEGER DEFAULT 0 NOT NULL, app_id TEXT);
"""
# Chrome 2015 года: столбцов вдвое меньше.
OLD_CHROME_TABLES = """
CREATE TABLE urls(id INTEGER PRIMARY KEY, url LONGVARCHAR, title LONGVARCHAR, visit_count INTEGER DEFAULT 0 NOT NULL, typed_count INTEGER DEFAULT 0 NOT NULL, last_visit_time INTEGER NOT NULL, hidden INTEGER DEFAULT 0 NOT NULL, favicon_id INTEGER DEFAULT 0 NOT NULL);
CREATE TABLE visits(id INTEGER PRIMARY KEY, url INTEGER NOT NULL, visit_time INTEGER NOT NULL, from_visit INTEGER, transition INTEGER DEFAULT 0 NOT NULL, segment_id INTEGER, is_indexed BOOLEAN);
"""
FIREFOX_TABLES = """
CREATE TABLE moz_places(id INTEGER PRIMARY KEY, url LONGVARCHAR, title LONGVARCHAR, hidden INTEGER DEFAULT 0 NOT NULL);
CREATE TABLE moz_historyvisits(id INTEGER PRIMARY KEY, from_visit INTEGER, place_id INTEGER, visit_date INTEGER, visit_type INTEGER);
"""


def ago_us(days: float) -> int:
    """Время столько дней назад, в микросекундах с 1970 года."""
    return int(time.time() * 1_000_000 - days * DAY_US)


def make_visit(url: str, title: str = '', days: float = 1.0, transition: int = LINK_VISIT) -> SiteVisit:
    """Посещение страницы столько дней назад."""
    return SiteVisit(url=url, title=title, time_us=ago_us(days), transition=transition)


def write_chrome(path: Path, visits: list[SiteVisit], tables: str = CHROME_TABLES):
    """Пишет файл History, какой оставляет Chrome: время в микросекундах с 1601 года."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.executescript(tables)
        for visit in visits:
            time_us = visit.time_us + CHROME_EPOCH_OFFSET_US
            row = connection.execute('SELECT id FROM urls WHERE url = ?', (visit.url,)).fetchone()
            if not row:
                row = (connection.execute(
                    'INSERT INTO urls (url, title, last_visit_time) VALUES (?, ?, ?)',
                    (visit.url, visit.title, time_us),
                ).lastrowid,)
            connection.execute('UPDATE urls SET visit_count = visit_count + 1 WHERE id = ?', row)
            connection.execute('INSERT INTO visits (url, visit_time, transition) VALUES (?, ?, ?)', (*row, time_us, visit.transition))


def write_firefox(connection: sqlite3.Connection, visits: list[tuple[str, str, int, int]]):
    """Пишет в places.sqlite страницы: адрес, заголовок, тип посещения Firefox и скрыта ли страница."""
    connection.executescript(FIREFOX_TABLES)
    for page_id, (url, title, visit_type, hidden) in enumerate(visits, start=1):
        connection.execute('INSERT INTO moz_places VALUES (?, ?, ?, ?)', (page_id, url, title, hidden))
        connection.execute(
            'INSERT INTO moz_historyvisits (place_id, visit_date, visit_type) VALUES (?, ?, ?)',
            (page_id, ago_us(1.0), visit_type),
        )
    connection.commit()


def read_pages(path: Path) -> dict[str, tuple[str, int, int]]:
    """Страницы файла History: заголовок, число посещений и число набранных вручную по адресам."""
    with closing(sqlite3.connect(path)) as connection:
        rows = connection.execute('SELECT url, title, visit_count, typed_count FROM urls').fetchall()

    return {url: tuple(counts) for url, *counts in rows}


def count_visits(path: Path) -> int:
    """Число строк о посещениях."""
    with closing(sqlite3.connect(path)) as connection:
        return connection.execute('SELECT count(*) FROM visits').fetchone()[0]


class FakeHistoryBrowser:
    """Браузер без процесса: при запуске заводит в своей папке пустой файл истории."""

    def __init__(self):
        self.launches: list[dict] = []
        self.failure: Exception | None = None
        self.gate: asyncio.Event = asyncio.Event()
        self.gate.set()
        self.makes_file: bool = True
        self.on_close: Callable[[], None] = lambda: None

    async def launch(self, _launcher: Launcher, **options) -> SimpleNamespace:
        """Запуск в папке, которую дали."""
        self.launches.append(options)
        await self.gate.wait()
        if self.failure:
            raise self.failure

        if self.makes_file:
            write_chrome(options['user_data_dir'] / VISITS_FILE, [])

        return SimpleNamespace()

    async def close(self, _launcher: Launcher, _session: SimpleNamespace):
        """Закрытие."""
        self.on_close()


def fake_history_launches(monkeypatch: pytest.MonkeyPatch) -> FakeHistoryBrowser:
    """Ставит подставной браузер на место каждого запуска."""
    browser = FakeHistoryBrowser()
    monkeypatch.setattr(Launcher, 'launch', lambda launcher, **options: browser.launch(launcher, **options))
    monkeypatch.setattr(Launcher, 'close', lambda launcher, session: browser.close(launcher, session))

    return browser
