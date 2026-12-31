"""
Файлы сайтов в настоящем браузере: у человека, у задачи ИИ, после чужого скрипта, при закрытии посреди загрузки.
Сайт свой, на этом компьютере.

python tests/downloads_check.py window-report/downloads chrome window
python tests/downloads_check.py window-report/downloads abs window --abs /path/to/abs
python tests/downloads_check.py window-report/downloads chrome window --real
python tests/downloads_check.py window-report/logins chrome --logins

Без --real файлы ложатся в папку отчёта, с ним в «Загрузки» компьютера, и проверка убирает их за собой.
--logins только на Windows, из командной строки администратора: три новых профиля не добавляют в журнал
«Безопасность» событий 4625 «Вход не выполнен».
"""
import asyncio
import contextlib
import json
import re
import shutil
import subprocess
import sys
import time
from argparse import ArgumentParser, Namespace
from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import patch

import uvicorn
from aiohttp import web
from patchright.async_api import (
    Error as PlaywrightError,
    Page,
    async_playwright,
)
from window_check import Journal

from antidetect.ai.page_reader import PageReader
from antidetect.ai.run_files import RunFiles
from antidetect.ai.structures import AiRun, RunStatus
from antidetect.ai.value_book import ValueBook
from antidetect.launcher import BrowserSession
from antidetect.manager import ProfileManager
from antidetect.server.app import BrowserServer
from antidetect.structures import BrowserKind, Profile
from antidetect.vault_keys import ComputerKeys, KeyFile

PREFIX = 'abs-check-'
CSV = b'a,b\n1,2\n'
# В Windows Chrome держит .dll до ответа человека всегда, а .exe, если не уверен в нём. Программу для Мака и Linux он
# держит, когда сайт отдал её без щелчка, а «Безопасный просмотр» выключен: так сделано в профиле без --real.
PROGRAM = 'setup.exe'
HELD = {'win32': 'setup.dll', 'darwin': 'setup.dmg'}.get(sys.platform, 'setup.deb')
PAGE = f"""<!doctype html><title>Files</title>
<a id=file href="/give/invoice.csv">File</a>
<a id=blank href="/give/blank.csv" target=_blank>New tab</a>
<a id=slow href="/slow/film.bin">Slow</a>
<button id=program onclick="setTimeout(() => location.href = '/give/{PROGRAM}', 6000)">Program</button>
<button id=held onclick="setTimeout(() => location.href = '/give/{HELD}', 6000)">Held</button>
<button id=several onclick="for (let number = 1; number < 6; number++) {{
  const link = document.createElement('a');
  link.href = `/give/part-${{number}}.csv`;
  link.download = '';
  document.body.append(link);
  link.click();
}}">Several</button>
<iframe src="http://127.0.0.1:%d/frame"></iframe>
<script>
  seen = [];
  for (const name of ['blur', 'focus', 'resize', 'pagehide', 'beforeunload'])
    addEventListener(name, () => seen.push(name));
  document.addEventListener('visibilitychange', () => seen.push(document.visibilityState));
</script>"""
FAILED_LOGIN_QUERY = '*[System[(EventID=4625)]]'


class Shop:
    """Сайт, который отдаёт файлы."""

    def __init__(self, port: int):
        self.port = port
        self.app = web.Application()
        self.app.router.add_get('/', self.show_page)
        self.app.router.add_get('/frame', self.show_frame)
        self.app.router.add_get('/give/{name}', self.give)
        self.app.router.add_get('/slow/{name}', self.give_slowly)
        self.runner = web.AppRunner(self.app)

    async def show_page(self, _: web.Request) -> web.Response:
        """Страница со всеми видами ссылок."""
        return web.Response(text=PAGE % self.port, content_type='text/html')

    async def show_frame(self, _: web.Request) -> web.Response:
        """Рамка другого сайта со своей ссылкой."""
        return web.Response(text='<a id=framed href="/give/framed.csv">In a frame</a>', content_type='text/html')

    @staticmethod
    def describe(request: web.Request) -> dict[str, str]:
        """Заголовок, с которым браузер скачивает, а не показывает."""
        return {'Content-Disposition': f'attachment; filename="{PREFIX}{request.match_info["name"]}"'}

    async def give(self, request: web.Request) -> web.Response:
        """Файл в 8 байт, а программа такая, какой её начинает компилятор."""
        body = CSV if request.match_info['name'].endswith('.csv') else b'MZ' + bytes(5000)

        return web.Response(body=body, headers=self.describe(request))

    async def give_slowly(self, request: web.Request) -> web.StreamResponse:
        """Файл, которого ждать полминуты."""
        response = web.StreamResponse(headers=self.describe(request) | {'Content-Length': '300000'})
        await response.prepare(request)
        with contextlib.suppress(ConnectionError):
            for _ in range(300):
                await response.write(bytes(1000))
                await asyncio.sleep(0.1)

        return response


async def run_client(address: str, folder: Path):
    """Чужой скрипт: Playwright со своим драйвером, который сам сохраняет скачанное, как написано в его учебнике."""
    async with async_playwright() as playwright:
        browser = await playwright.chromium.connect_over_cdp(address)
        page = await browser.contexts[0].new_page()
        await page.goto(f'http://localhost:{sys.argv[4]}/')
        async with page.expect_download() as waiting:
            await page.click('#file')
        download = await waiting.value
        await download.save_as(folder / download.suggested_filename)
        await page.close()
        await browser.close()


class DownloadsCheck:
    """Один профиль и всё, что в нём скачивают."""

    def __init__(self, options: Namespace, journal: Journal):
        self.options = options
        self.journal = journal
        self.folder: Path = options.folder.resolve()
        self.shop = Shop(options.port)
        self.manager = ProfileManager(self.folder / 'data')
        if options.abs:
            self.manager.store.update_settings({'abs_path': options.abs})
        self.downloads = Path.home() / 'Downloads' if options.real else self.folder / 'downloads'

    def expect(self, check: str, is_right: bool, details: object):
        """Записывает проверку."""
        self.journal.expect(self.options.browser, check, is_right, details)

    def list_files(self) -> dict[str, int]:
        """Пробные файлы в «Загрузках» и сколько в них байт."""
        if not self.downloads.is_dir():
            return {}

        return {
            path.name.removeprefix(PREFIX): path.stat().st_size
            for path in self.downloads.iterdir()
            if path.name.startswith(PREFIX)
        }

    async def wait_file(self, name: str, size: int = len(CSV)):
        """Ждёт файл в «Загрузках» целиком и под его именем."""
        for _ in range(100):
            if self.list_files().get(name) == size:
                break

            await asyncio.sleep(0.1)
        self.expect(f'{name} is in Downloads', self.list_files().get(name) == size, self.list_files())

    async def open_page(self, session: BrowserSession) -> Page:
        """Открывает сайт в новой вкладке."""
        page = await session.context.new_page()
        await page.goto(f'http://localhost:{self.shop.port}/')
        await page.frame_locator('iframe').locator('#framed').wait_for()

        return page

    @contextlib.asynccontextmanager
    async def open_run(self, session: BrowserSession, page: Page, name: str) -> AsyncIterator[RunFiles]:
        """Файлы задачи ИИ в её вкладке, в конце задача ждёт недокачанное."""
        files = RunFiles(
            run=AiRun(task_id='t', profile_id='p', profile_name='ann', model='m', status=RunStatus.RUNNING),
            reader=PageReader(context=session.context, page=page, book=ValueBook({})),
            downloads=session.downloads,
            folder=self.folder / name,
            on_change=lambda: None,
        )
        await files.attach()
        yield files
        started_at = time.monotonic()
        await files.wait()
        spent_s = time.monotonic() - started_at
        files.detach()
        print(f'  {name}: waited {spent_s:.1f} s,', [entry.text for entry in files.run.entries], flush=True)
        self.expect(f'{name}: no long wait', spent_s < 25.0, spent_s)
        sizes = {path.name: path.stat().st_size for path in files.folder.glob('*')}
        self.expect(f'{name}: no empty file', all(sizes.values()), sizes)

    async def check_person(self, session: BrowserSession):
        """Человек скачивает сам, и страница не видит ничего, кроме его щелчка."""
        page = await self.open_page(session)
        await page.click('#file')
        await self.wait_file('invoice.csv')
        await page.click('#file')
        await self.wait_file('invoice (1).csv')
        await asyncio.sleep(1.0)
        seen = await page.evaluate('seen', isolated_context=False)
        self.expect('the page sees nothing new', set(seen) <= {'focus', 'beforeunload'}, seen)
        await page.close()

    async def check_task(self, session: BrowserSession, name: str):
        """Задача берёт файлы своей вкладки, рамки и ссылки в новую вкладку, а файл человека нет."""
        page, person_page = await self.open_page(session), await self.open_page(session)
        async with self.open_run(session=session, page=page, name=name) as files:
            await person_page.click('#file')
            await page.click('#file')
            await page.click('#blank')
            await page.frame_locator('iframe').locator('#framed').click()
            await asyncio.sleep(1.0)
        taken = sorted(name.removeprefix(PREFIX) for name in files.run.files)
        names = [entry.text for entry in files.run.entries]
        self.expect(f'{name}: files of its tab', len(taken) == 3 and {'blank.csv', 'framed.csv'} <= set(taken), names)
        for opened in (page, person_page):
            await opened.close()

    async def check_program(self, session: BrowserSession, name: str) -> bool:
        """Сайт сам отдаёт программу: где Chrome спрашивает человека, задача не ждёт его десять минут."""
        page = await self.open_page(session)
        async with self.open_run(session=session, page=page, name=name) as files:
            await page.click(f'#{name}')
            await asyncio.sleep(8.0)
        [entry] = files.run.entries
        is_held = 'asks a person' in entry.text
        self.expect(f'{name}: the task tells about it', is_held or 'is downloaded' in entry.text, entry.text)
        await page.close()

        return is_held

    async def check_several(self, session: BrowserSession, count: int):
        """Одна кнопка отдаёт пять файлов."""
        page = await self.open_page(session)
        async with self.open_run(session=session, page=page, name='several') as files:
            await page.click('#several')
            await asyncio.sleep(3.0)
        self.expect(f'{count} files of one button', len(files.run.files) == count, files.run.files)
        await page.close()

    async def check_script(self, session: BrowserSession):
        """Чужой скрипт приходит через порт приложения, сохраняет файл в свою папку и уходит."""
        server = BrowserServer(manager=self.manager, token=None, limit=3, idle_timeout_s=60.0, time_limit_s=None)
        config = uvicorn.Config(server.generate_app(), host='127.0.0.1', port=self.shop.port + 1, log_level='critical', lifespan='off')
        relay = uvicorn.Server(config)
        serving = asyncio.create_task(relay.serve())
        while not relay.started:
            await asyncio.sleep(0.05)
        address = f'ws://127.0.0.1:{self.shop.port + 1}/cdp?profile={session.profile.name}'
        client = await asyncio.create_subprocess_exec(
            sys.executable, __file__, 'client', address, self.folder / 'script', str(self.shop.port),
        )
        code = await asyncio.wait_for(client.wait(), 60.0)
        path = self.folder / 'script' / f'{PREFIX}invoice.csv'
        is_saved = code == 0 and path.exists() and path.read_bytes() == CSV
        self.expect('the script has its file', is_saved, code)
        relay.should_exit = True
        await serving

    async def run(self, kind: BrowserKind):
        """Проходит всё по порядку в одном профиле."""
        await self.shop.runner.setup()
        await web.TCPSite(self.shop.runner, 'localhost', self.shop.port).start()
        profile = self.manager.store.save_profile(Profile(name='One', browser=kind))
        if not self.options.real:
            preferences_path = self.manager.store.determine_browser_path(profile) / 'Default' / 'Preferences'
            preferences_path.parent.mkdir(parents=True)
            preferences = {'download': {'default_directory': str(self.downloads)}, 'safebrowsing': {'enabled': False}}
            preferences_path.write_text(json.dumps(preferences))
        headless = not self.options.window
        try:
            session = await self.manager.start(profile.profile_id, headless=headless, cdp=True)
            print('browser', session.browser_version, flush=True)
            await self.check_person(session)
            await self.check_program(session, name='program')
            is_held = await self.check_program(session, name='held')
            if sys.platform == 'win32' or not self.options.real:
                self.expect('Chrome has asked a person', is_held, HELD)
            # В окне человека Chrome скачивает первый файл, а об остальных спрашивает его. После первого
            # скрипта с expect_download() он до закрытия не спрашивает ни о чём.
            await self.check_several(session, count=5 if headless else 1)
            await self.check_task(session, name='task')
            await self.check_script(session)
            await self.check_task(session, name='after-script')
            page = await self.open_page(session)
            await page.click('#slow')
            await asyncio.sleep(1.5)
            started_at = time.monotonic()
            await self.manager.stop(profile.profile_id)
            spent_s = time.monotonic() - started_at
            self.expect('a browser with a slow file closes', spent_s < 15.0, spent_s)

        finally:
            await self.manager.stop_all()
            await self.shop.runner.cleanup()
        files = self.list_files()
        self.expect('files stay after the browser', files.get('invoice.csv') == len(CSV), files)
        self.expect('no halves of files', not any('film' in name for name in files), files)
        print('Downloads:', files, flush=True)
        if self.options.real:
            for name in files:
                (self.downloads / f'{PREFIX}{name}').unlink()


def list_failed_logins() -> list[str]:
    """Неудачные входы из журнала Windows: когда, какая программа, вид входа и код ошибки."""
    events = subprocess.run(
        ['wevtutil', 'qe', 'Security', f'/q:{FAILED_LOGIN_QUERY}', '/f:xml'],
        capture_output=True, text=True, encoding='utf-8', errors='replace',
    )
    assert events.returncode == 0, f'нужна командная строка администратора: {events.stderr}'

    return [
        ' '.join(re.findall(r"(?<=SystemTime=')[^']+|(?<='SubStatus'>)[^<]+|(?<='LogonType'>)[^<]+|(?<='ProcessName'>)[^<]+", event))
        for event in events.stdout.split('</Event>')
        if '<EventID>4625' in event
    ]


async def open_new_profiles(options: Namespace, manager: ProfileManager, name: str) -> list[str]:
    """Открывает три новых профиля и отдаёт неудачные входы, которых до них не было."""
    known = set(list_failed_logins())
    for number in range(3):
        profile = manager.store.save_profile(Profile(name=f'{name} {number}', browser=BrowserKind(options.browser)))
        session = await manager.start(profile.profile_id, headless=not options.window)
        page = await session.context.new_page()
        with contextlib.suppress(PlaywrightError):
            await page.goto('data:text/html,<form><input name=email autocomplete=email><input name=password type=password></form>')
            await page.click('[name=email]')
        await asyncio.sleep(8.0)
        await manager.stop(profile.profile_id)
    logins = [login for login in list_failed_logins() if login not in known]
    print(f'{name}:', len(logins), *logins, sep='\n  ', flush=True)

    return logins


async def check_logins(options: Namespace, journal: Journal):
    """Сравнивает новые профили с такими же, где браузер пробует пустой пароль: без них проверка ничего не значит."""
    manager = ProfileManager(options.folder.resolve() / 'data')
    if options.abs:
        manager.store.update_settings({'abs_path': options.abs})
    logins = await open_new_profiles(options=options, manager=manager, name='As the app starts it')
    with patch('antidetect.browser.BLANK_PASSWORD_FEATURES', ()):
        await open_new_profiles(options=options, manager=manager, name='With the features of Google Wallet')
    journal.expect(options.browser, 'no failed logins in Windows', not logins, len(logins))


async def main():
    """Читает команду и складывает всё в папку отчёта."""
    parser = ArgumentParser()
    parser.add_argument('folder', type=Path)
    parser.add_argument('browser', choices=[kind.value for kind in BrowserKind])
    parser.add_argument('window', nargs='?')
    parser.add_argument('--abs')
    parser.add_argument('--real', action='store_true')
    parser.add_argument('--logins', action='store_true')
    parser.add_argument('--port', type=int, default=8300)
    options = parser.parse_args()
    sys.stdout.reconfigure(encoding='utf-8')
    ComputerKeys._list_holders = lambda self: [KeyFile(self.folder)]
    shutil.rmtree(options.folder, ignore_errors=True)
    options.folder.mkdir(parents=True)
    journal = Journal()
    if options.logins:
        await check_logins(options=options, journal=journal)
    else:
        await DownloadsCheck(options=options, journal=journal).run(BrowserKind(options.browser))
    print(f'{journal.passed} checks passed, {len(journal.failures)} failed')
    sys.exit(bool(journal.failures))


if __name__ == '__main__':
    if sys.argv[1] == 'client':
        asyncio.run(run_client(address=sys.argv[2], folder=Path(sys.argv[3])))
    else:
        asyncio.run(main())
