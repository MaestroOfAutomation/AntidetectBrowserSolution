"""Подставной браузер для cookies: файл в папке профиля настоящий, процесса и сети нет."""
import asyncio
import json
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
from patchright.async_api import Error as PlaywrightError

from antidetect.constants import CHROME_EPOCH_OFFSET_US, NETWORK_FOLDER_MARK
from antidetect.launcher import Launcher

SECRET = 'invented-login'
OLD_FILE = 'Default/Cookies'
NEW_FILE = 'Default/Network/Cookies'
TABLES = """
CREATE TABLE meta(key LONGVARCHAR NOT NULL UNIQUE PRIMARY KEY, value LONGVARCHAR);
CREATE TABLE cookies(host_key TEXT, name TEXT, value TEXT, has_expires INTEGER, expires_utc INTEGER, last_update_utc INTEGER, creation_utc INTEGER, last_access_utc INTEGER, fields TEXT);
"""


def write_cookies(path: Path, cookies: list[dict], version: int = 24, changed_names: set[str] = frozenset()):
    """
    Пишет файл cookies так, как его оставляет Chrome: сроки в микросекундах с 1601 года. Остальные поля
    лежат одним столбцом, приложение их из файла не читает.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    now_us = int(time.time() * 1_000_000) + CHROME_EPOCH_OFFSET_US
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.executescript(TABLES)
        connection.execute("INSERT INTO meta VALUES ('version', ?)", (version,))
        connection.executemany(
            'INSERT INTO cookies VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
            [
                (
                    cookie['domain'],
                    cookie['name'],
                    cookie['value'],
                    cookie['expires'] > 0,
                    int(cookie['expires'] * 1_000_000) + CHROME_EPOCH_OFFSET_US if cookie['expires'] > 0 else 0,
                    now_us if cookie['name'] in changed_names else 1,
                    now_us if cookie['name'] in changed_names else 1,
                    0 if cookie['name'] in changed_names else 2,
                    json.dumps(cookie),
                )
                for cookie in cookies
            ],
        )


def read_file(path: Path) -> dict[str, str]:
    """Значения cookies файла по именам."""
    with closing(sqlite3.connect(path)) as connection:
        return dict(connection.execute('SELECT name, value FROM cookies'))


def make_cookie(name: str, domain: str = 'shop.example', **fields) -> dict:
    """Одна cookie, какой её отдаёт Storage.getCookies."""
    return {'name': name, 'value': SECRET, 'domain': domain, 'path': '/', 'expires': -1, 'httpOnly': True, 'secure': True, **fields}


class FakeBrowser:
    """
    Браузер без процесса: читает cookies из файла копии, отвечает на Storage.* и при закрытии пишет файл.
    """

    def __init__(self):
        self.cookies: list[dict] = []
        self.launches: list[dict] = []
        self.changed_names: set[str] = set()
        self.foreign_domains: set[str] = set()
        self.dropped_names: set[str] = set()
        self.refused_names: set[str] = set()
        self.lost_names: set[str] = set()
        self.bound_answer: list[dict] | None = None
        self.is_windows: bool = False
        self.state: dict = {}
        self.failure: BaseException | None = None
        self.gate: asyncio.Event = asyncio.Event()
        self.gate.set()
        self.is_killed: bool = False
        self.on_close: Callable[[], None] = lambda: None

    def find_file(self, browser_path: Path) -> Path:
        """Место файла, как у Chromium: Windows переносит его в Network и ставит отметку, а её слушает любая система."""
        mark = browser_path / NETWORK_FOLDER_MARK
        if self.is_windows and not mark.exists():
            mark.parent.mkdir(parents=True, exist_ok=True)
            if (browser_path / OLD_FILE).exists():
                (browser_path / OLD_FILE).replace(browser_path / NEW_FILE)
            mark.touch()

        return browser_path / (NEW_FILE if mark.exists() else OLD_FILE)

    @staticmethod
    def has_table(path: Path) -> bool:
        """Файл бывает и пустым."""
        with closing(sqlite3.connect(path)) as connection:
            return bool(connection.execute("SELECT 1 FROM sqlite_master WHERE name = 'cookies'").fetchone())

    def set_cookies(self, given: list[dict]):
        """Как Chrome: одна негодная cookie, и из всей пачки не принята ни одна."""
        if self.refused_names & {cookie['name'] for cookie in given}:
            raise PlaywrightError('CDPSession.send: Protocol error (Storage.setCookies): Invalid cookie fields')

        for raw_cookie in given:
            cookie = {**raw_cookie, 'path': raw_cookie['path'].replace(' ', '%20')}
            key = (cookie['name'], cookie['domain'], cookie['path'])
            self.cookies = [old for old in self.cookies if (old['name'], old['domain'], old['path']) != key]
            if cookie.get('expires') != 1.0 and cookie['name'] not in self.lost_names:
                self.cookies.append(make_cookie(**cookie))
                self.changed_names.add(cookie['name'])

    async def open_devtools(self, _page: str | None = None) -> SimpleNamespace:
        """Сессия DevTools браузера или вкладки."""
        handlers = {}

        async def send(method: str, parameters: dict | None = None) -> dict:
            if method == 'Storage.getCookies':
                return {'cookies': self.cookies}

            if method == 'Storage.setCookies':
                self.set_cookies(parameters['cookies'])
            elif self.bound_answer is not None:
                handlers['Network.deviceBoundSessionsAdded']({'sessions': self.bound_answer})

            return {}

        async def detach():
            handlers.clear()

        return SimpleNamespace(send=send, detach=detach, on=handlers.__setitem__)

    def open_session(self) -> SimpleNamespace:
        """Сессия, у которой есть вкладка и DevTools."""
        return SimpleNamespace(
            closed=asyncio.Event(),
            context=SimpleNamespace(
                pages=['page'],
                new_cdp_session=self.open_devtools,
                browser=SimpleNamespace(new_browser_cdp_session=self.open_devtools),
            ),
        )

    async def launch(self, _launcher: Launcher, **options) -> SimpleNamespace:
        """Запуск в копии: файл прочитан, того, что браузер не может прочитать, в памяти нет."""
        self.launches.append(options)
        await self.gate.wait()
        if self.failure:
            raise self.failure

        path = self.find_file(options['user_data_dir'])
        if path.exists() and self.has_table(path):
            with closing(sqlite3.connect(path)) as connection:
                saved = [json.loads(fields) for (fields,) in connection.execute('SELECT fields FROM cookies')]
            self.cookies = [
                cookie
                for cookie in saved
                if cookie['domain'] not in self.foreign_domains and cookie['name'] not in self.dropped_names
            ]

        return self.open_session()

    async def close(self, _launcher: Launcher, _session: SimpleNamespace):
        """Закрытие: cookies из памяти уходят в файл."""
        copy_path = self.launches[-1]['user_data_dir']
        (copy_path / 'Local State').write_text(json.dumps(self.state), encoding='utf-8')
        path = self.find_file(copy_path)
        if not self.is_killed:
            write_cookies(path, self.cookies, changed_names=self.changed_names)
        elif not path.exists():
            write_cookies(path, [])
        self.on_close()


def fake_launches(monkeypatch: pytest.MonkeyPatch) -> FakeBrowser:
    """Ставит подставной браузер на место каждого запуска."""
    browser = FakeBrowser()
    monkeypatch.setattr(Launcher, 'launch', lambda launcher, **options: browser.launch(launcher, **options))
    monkeypatch.setattr(Launcher, 'close', lambda launcher, session: browser.close(launcher, session))

    return browser
