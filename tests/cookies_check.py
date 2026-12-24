"""
Cookies закрытого профиля: команда берёт их из файла, страница их видит, команда отдаёт обратно.
Пока профиль открыт, второй раз он не запускается и ничего не теряет.

python tests/cookies_check.py chrome
"""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from antidetect import AsyncAntidetect

PROFILE = 'Cookies'
# Chrome сам ведёт *.localhost на этот компьютер и посылает туда Secure cookies без https.
SHOP = 'shop.localhost'
WIDGET = 'widget.localhost'
MONTH_S = 60 * 60 * 24 * 30  # 30 дней
# Срок браузер хранит точнее секунды, его сверяет expect_exported.
COMPARED_FIELDS = (
    'value', 'domain', 'path', 'httpOnly', 'secure', 'sameSite', 'partitionKey',
)


class Site(BaseHTTPRequestHandler):
    """Магазин с чужим виджетом в рамке: помнит, какие cookies прислал браузер."""

    cookies_by_address: dict[str, str] = {}

    def do_GET(self):
        host = self.headers['Host'].partition(':')[0]
        self.cookies_by_address[f'{host}{self.path}'] = self.headers.get('Cookie', '')
        self.send_response(200)
        self.send_header('Content-Type', 'text/html')
        if self.path == '/login':
            self.send_header('Set-Cookie', 'by_site=1; Path=/; Max-Age=86400; HttpOnly')
            self.send_header('Set-Cookie', 'by_site_session=1; Path=/')
        self.end_headers()
        page = '<!doctype html><title>shop</title>'
        if host == SHOP:
            port = self.server.server_port
            page += f'<iframe src="http://{WIDGET}:{port}/frame"></iframe>'
        self.wfile.write(page.encode())

    def log_message(self, *_):
        """Молчит: запросы видны и так."""


class CookiesCheck:
    """Профиль, который ни разу не запускали, потом он же после запуска."""

    def __init__(self, browser: str, work_path: Path):
        self.browser = browser
        self.cookies_path = work_path / 'cookies.json'
        self.expires = int(time.time()) + MONTH_S
        site = ThreadingHTTPServer(('127.0.0.1', 0), Site)
        threading.Thread(target=site.serve_forever, daemon=True).start()
        self.port = site.server_port

    def make_cookies(self, plain: str) -> list[dict]:
        """Делает cookies такими, какими их пишет storage_state Playwright."""
        common = {
            'domain': SHOP,
            'path': '/',
            'expires': self.expires,
            'httpOnly': False,
            'secure': False,
            'sameSite': 'Lax',
        }
        part = {
            'name': 'part',
            'value': 'p1',
            'domain': WIDGET,
            'httpOnly': True,
            'secure': True,
            'sameSite': 'None',
            'partitionKey': f'http://{SHOP}',
            '_crHasCrossSiteAncestor': True,
        }

        return [
            common | {'name': 'plain', 'value': plain},
            common | {'name': 'hidden', 'value': 'h1', 'httpOnly': True},
            common | {'name': 'until_close', 'value': 's1', 'expires': -1},
            common | part,
        ]

    @staticmethod
    def run_command(*values: str) -> subprocess.CompletedProcess:
        """Запускает antidetect из PATH."""
        return subprocess.run(
            ['antidetect', *values],
            capture_output=True,
            encoding='utf-8',
            errors='replace',
            timeout=120.0,
            check=False,
        )

    def save_cookies(self, content: str) -> int:
        """Кладёт файл в профиль и возвращает код выхода команды."""
        self.cookies_path.write_text(content, encoding='utf-8')
        completed = self.run_command('cookies', 'import', PROFILE, str(self.cookies_path))
        print(f'  import: exit code {completed.returncode}, {completed.stderr.strip()[-300:]}')

        return completed.returncode

    def save_state(self, cookies: list[dict]):
        """Кладёт cookies в профиль файлом storage_state."""
        assert self.save_cookies(json.dumps({'cookies': cookies, 'origins': []})) == 0

    def expect_exported(self, cookies: list[dict], names: set[str]):
        """Сверяет выгрузку: все поля своих cookies и имена остальных."""
        completed = self.run_command('cookies', 'export', PROFILE, '-', '--format', 'playwright')
        assert completed.returncode == 0, completed.stderr
        exported = json.loads(completed.stdout)['cookies']
        exported_by_name = {cookie['name']: cookie for cookie in exported}
        assert len(exported) == len(exported_by_name), exported
        assert exported_by_name.keys() == {cookie['name'] for cookie in cookies} | names, exported
        for cookie in cookies:
            seen = exported_by_name[cookie['name']]
            different = [key for key in COMPARED_FIELDS if seen.get(key) != cookie.get(key)]
            assert not different, f'{different}: {seen} is not {cookie}'
            assert int(seen['expires']) == cookie['expires'], f'{seen} is not {cookie}'

    def expect_second_start_refused(self):
        """Профиль открыт в этой программе: второй его не запустит. Что сессия цела, видно по cookies потом."""
        completed = self.run_command('start', PROFILE, '--headless')
        answer = completed.stdout + completed.stderr
        print(f'  second start: exit code {completed.returncode}, {answer.strip()[-300:]}')
        assert completed.returncode != 0
        assert 'runs in another program' in answer, answer

    @staticmethod
    def parse_header(header: str) -> dict[str, str]:
        """Разбирает заголовок Cookie на имена и значения."""
        return dict(pair.split('=', 1) for pair in header.split('; ') if pair)

    async def open_profile(self, plain: str, by_site: dict[str, str]):
        """Открывает магазин и сверяет, что получили он, скрипт его страницы и виджет в рамке."""
        Site.cookies_by_address.clear()
        options = {'browser': self.browser, 'headless': True}
        async with AsyncAntidetect(profile=PROFILE, **options) as context:
            page = context.pages[0]
            await page.goto(f'http://{SHOP}:{self.port}/account')
            by_script = self.parse_header(await page.evaluate('document.cookie'))
            # Раздельная cookie видна виджету только внутри магазина.
            await page.goto(f'http://{WIDGET}:{self.port}/alone')
            await page.goto(f'http://{SHOP}:{self.port}/login')
            await asyncio.to_thread(self.expect_second_start_refused)
        by_address = {
            address: self.parse_header(header)
            for address, header in Site.cookies_by_address.items()
        }
        shop = {'plain': plain, 'hidden': 'h1', 'until_close': 's1', **by_site}
        assert by_address[f'{SHOP}/account'] == shop, by_address
        seen_by_script = {name: shop[name] for name in shop if name not in ('hidden', 'by_site')}
        assert by_script == seen_by_script, by_script
        assert by_address[f'{WIDGET}/frame'] == {'part': 'p1'}, by_address
        assert by_address[f'{WIDGET}/alone'] == {}, by_address

    async def check(self):
        """Проходит оба запуска."""
        completed = self.run_command('create', PROFILE, '--browser', self.browser)
        assert completed.returncode == 0, completed.stderr
        cookies = self.make_cookies(plain='v1')
        gone = cookies[0] | {'name': 'gone', 'expires': self.expires - 2 * MONTH_S}
        self.save_state([*cookies, gone])
        self.expect_exported(cookies=cookies, names=set())
        await self.open_profile(plain='v1', by_site={})
        by_site = {'by_site': '1', 'by_site_session': '1'}
        self.expect_exported(cookies=cookies, names={*by_site})
        print(f'{self.browser}: a profile without a start has the cookies of the file')

        self.save_state(self.make_cookies(plain='v2')[:1])
        assert self.save_cookies('Cookie: plain=v3') != 0, 'a file without sites is taken'
        await self.open_profile(plain='v2', by_site=by_site)
        print(f'{self.browser}: a used profile has the new cookie beside those of the site')


async def main():
    """Проверяет один браузер в папке данных, которой потом не будет."""
    prefix = 'antidetect-cookies-'
    with tempfile.TemporaryDirectory(prefix=prefix, ignore_cleanup_errors=True) as folder:
        os.environ['ANTIDETECT_HOME'] = str(Path(folder) / 'data')
        await CookiesCheck(browser=sys.argv[1], work_path=Path(folder)).check()


if __name__ == '__main__':
    asyncio.run(main())
