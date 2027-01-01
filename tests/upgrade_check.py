"""
Путь пользователя uv: прошлая версия с PyPI, её кнопка обновления, этот коммит, его кнопка, назад.

python tests/upgrade_check.py dist/antidetect-3.0.2-py3-none-any.whl 3.0.1 2.10.0
"""
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from patchright.sync_api import Browser, Page, sync_playwright

PORT = 8199
IS_WINDOWS = sys.platform == 'win32'
IS_MAC = sys.platform == 'darwin'
# Окно pywebview, которое ставят install.sh и install.ps1. В Linux приложение живёт во вкладке.
HAS_OWN_WINDOW = IS_WINDOWS or IS_MAC
PACKAGE = 'antidetect[native]' if HAS_OWN_WINDOW else 'antidetect'
PROXY_URL = 'socks5://user:pass@203.0.113.7:1080'

MAKE_DATA = """
import sys
from antidetect import Store

store = Store(Store.determine_data_path())
store.load()
store.save_settings(store.settings.model_copy(update={'gui_port': int(sys.argv[1])}))
proxy_id = store.add_proxies(proxies=[store.parser.parse(sys.argv[2])], tags=['pool'])[0].proxy_id
fields = {'proxy_id': proxy_id, 'tabs': ['https://example.com/'], 'notes': 'my note'}
store.update_profile(store.find_profile('Proxied').profile_id, fields)
"""
OPEN_PROFILE = """
import asyncio, sys
from antidetect import AsyncAntidetect

async def main():
    async with AsyncAntidetect(profile='Shop', browser='chrome', headless=True) as context:
        page = await context.new_page()
        await page.goto(sys.argv[1])
        print(await page.inner_text('body'))

asyncio.run(main())
"""
# Python приложения читает sitecustomize.py из PYTHONPATH: о новой версии оно спросит сайт проверки.
SITE_CUSTOMIZE = """
import os
from antidetect import install

# До 3.1.1 версию называл JSON пакета, потом индекс, из которого ставят uv и pip.
install.PYPI_JSON_URL = install.PYPI_INDEX_URL = os.environ['UPGRADE_CHECK_URL']
"""
LIST_WINDOWS_PROCESSES = (
    'Get-CimInstance Win32_Process | '
    'ForEach-Object { "$($_.ProcessId) $($_.ExecutablePath) $($_.CommandLine)" }'
)


class Site(BaseHTTPRequestHandler):
    """Сайт с входом и вместо PyPI: каждый ответ показывает присланные куки и новую версию."""

    latest_version = ''

    def do_GET(self):
        body = json.dumps({
            'info': {'version': self.latest_version},
            'files': [
                {
                    'filename': f'antidetect-{self.latest_version}-py3-none-any.whl',
                    'yanked': False,
                },
            ],
            'cookies': self.headers.get('Cookie', ''),
        })
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        if self.path == '/login':
            self.send_header('Set-Cookie', 'login=kept; Max-Age=86400')
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, *_):
        """Молчит: запросы видны и так."""


class UpgradeCheck:
    """Одна установка uv tool и одна папка данных, которые проходят через версии."""

    def __init__(self, wheel_path: Path, old_version: str, browser: Browser):
        self.wheel_path = wheel_path
        self.old_version = old_version
        self.browser = browser
        self.version = wheel_path.name.split('-')[1]
        self.new_version = f'{self.version}.1'
        self.next_version = f'{self.version}.2'
        self.is_reopening = not old_version.startswith('2.')
        self.work_path = Path(tempfile.mkdtemp(prefix='antidetect-upgrade-')).resolve()
        (self.work_path / 'sitecustomize.py').write_text(SITE_CUSTOMIZE, encoding='utf-8')
        self.data_path = self.work_path / 'data'
        os.environ['ANTIDETECT_HOME'] = str(self.data_path)
        self.bundle_path: Path | None = None
        if IS_MAC and self.is_reopening and os.environ.get('CI') == 'true':
            # После обновления `open -n` не передаёт программе из Applications ANTIDETECT_HOME.
            os.environ.pop('ANTIDETECT_HOME')
            self.data_path = Path.home() / '.antidetect-browser-solution'
            self.bundle_path = Path.home() / 'Applications' / 'AntidetectBrowserSolution.app'
        self.log_path = self.data_path / 'logs' / 'update.log'
        self.output_path = self.work_path / 'app.log'
        self.tool_path = Path(self.run('uv', 'tool', 'dir').strip()) / 'antidetect'
        site = ThreadingHTTPServer(('127.0.0.1', 0), Site)
        threading.Thread(target=site.serve_forever, daemon=True).start()
        self.site_url = f'http://127.0.0.1:{site.server_port}'

    @staticmethod
    def run_unchecked(*command: str | Path) -> subprocess.CompletedProcess:
        """Запускает команду и собирает её вывод."""
        return subprocess.run(
            command,
            capture_output=True,
            encoding='utf-8',
            errors='replace',
            check=False,
        )

    def run(self, *command: str | Path) -> str:
        """Запускает команду и падает вместе с ней."""
        completed = self.run_unchecked(*command)
        assert completed.returncode == 0, f'{command[:3]}: {completed.stdout}{completed.stderr}'

        return completed.stdout

    def determine_program(self, name: str) -> Path:
        """Возвращает путь программы установленной версии."""
        if IS_WINDOWS:
            return self.tool_path / 'Scripts' / f'{name}.exe'

        return self.tool_path / 'bin' / name

    def run_python(self, script: str, *values: str | Path) -> str:
        """Запускает код Python внутри установленной версии."""
        # Без -I Python берёт antidetect из папки репозитория, а не из установки.
        command = (self.determine_program('python'), '-I', '-W', 'ignore', '-c')

        return self.run(*command, script, *values)

    def make_wheel(self, version: str) -> Path:
        """Делает из колеса этого коммита такое же с новым номером: своё может быть уже на PyPI."""
        wheel_path = self.work_path / version / f'antidetect-{version}-py3-none-any.whl'
        wheel_path.parent.mkdir()
        with zipfile.ZipFile(self.wheel_path) as wheel, zipfile.ZipFile(wheel_path, 'w') as copy:
            for name in wheel.namelist():
                content = wheel.read(name)
                if '.dist-info/' in name or name == 'antidetect/__init__.py':
                    # Requires-Dist: nicegui==4.1.0 — чужой номер, хоть он и бывает таким же.
                    content = b''.join(
                        line
                        if line.startswith(b'Requires-Dist:')
                        else line.replace(self.version.encode(), version.encode())
                        for line in content.splitlines(keepends=True)
                    )
                copy.writestr(name.replace(self.version, version), content)

        return wheel_path

    def install(self, requirement: str, version: str):
        """Ставит версию поверх той, что есть."""
        self.run('uv', 'tool', 'install', '--force', '--python', '3.13', requirement)
        assert version in self.run(self.determine_program('antidetect'), '--version')

    def check_profiles(self):
        """Проверяет, что профили, прокси и вход на сайте на месте."""
        listed = self.run(self.determine_program('antidetect'), 'list')
        assert 'Shop' in listed, listed
        assert 'socks5://user:***@203.0.113.7:1080' in listed, listed
        assert 'login=kept' in self.run_python(OPEN_PROFILE, self.site_url)

    def make_old_data(self):
        """Ставит прошлую версию и делает в ней профили, прокси и вход на сайте."""
        self.install(requirement=f'{PACKAGE}=={self.old_version}', version=self.old_version)
        receipt_path = self.tool_path / 'uv-receipt.toml'
        receipt = receipt_path.read_text(encoding='utf-8')
        # Установка без версии, как в install.sh: закреплённую uv tool upgrade не трогает.
        receipt = receipt.replace(f', specifier = "=={self.old_version}"', '')
        receipt_path.write_text(receipt, encoding='utf-8')
        self.run(self.determine_program('antidetect'), 'create', 'Proxied')
        self.run_python(MAKE_DATA, str(PORT), PROXY_URL)
        self.run_python(OPEN_PROFILE, f'{self.site_url}/login')
        self.check_profiles()
        if self.bundle_path:
            self.run(self.determine_program('antidetect'), 'shortcut')

    def read_logs(self) -> str:
        """Возвращает журналы приложения и обновления, вывод приложения и его процессы."""
        texts = [
            f'== {path.name}\n{path.read_text(encoding="utf-8", errors="replace")[-3000:]}'
            for path in [*sorted(self.log_path.parent.glob('*.log')), self.output_path]
            if path.exists()
        ]

        return '\n'.join([*texts, '== processes', *self.find_processes()])

    def wait_until(self, what: str, is_done: Callable[[], bool], timeout_s: float = 60.0):
        """Ждёт события, а не дождался, показывает журналы приложения."""
        deadline = time.monotonic() + timeout_s
        while not is_done():
            assert time.monotonic() < deadline, f'{what}: not in {timeout_s} s\n{self.read_logs()}'
            time.sleep(0.5)

    @staticmethod
    def fetch(path: str, method: str = 'GET', timeout_s: float = 60.0) -> object:
        """Спрашивает API приложения."""
        request = urllib.request.Request(f'http://127.0.0.1:{PORT}{path}', method=method)
        with urllib.request.urlopen(request, timeout=timeout_s) as response:
            return json.load(response)

    def start_shop(self, attempts: int = 1):
        """Открывает профиль, а не вышло, показывает журналы приложения."""
        for attempt in range(1, attempts + 1):
            try:
                self.fetch('/api/profiles/Shop/start', method='POST', timeout_s=240.0)
                return

            except OSError as error:
                if attempt == attempts:
                    logs = self.read_logs()
                    raise AssertionError(f'Shop does not start: {error}\n{logs}') from error

                print(f'Shop does not start: {error}, once more')

    def find_status_by_name(self) -> dict[str, str]:
        """Возвращает состояния профилей, пустые, пока приложение не отвечает."""
        try:
            return {profile['name']: profile['status'] for profile in self.fetch('/api/profiles')}

        except OSError:
            return {}

    def find_processes(self) -> list[str]:
        """Находит процессы приложения и его браузеров."""
        command = ('ps', '-A', '-ww', '-o', 'pid=,args=')
        if IS_WINDOWS:
            command = ('powershell', '-NoProfile', '-Command', LIST_WINDOWS_PROCESSES)
        lines = self.run(*command).splitlines()
        profiles_path = self.data_path / 'profiles'

        return [line for line in lines if str(self.tool_path) in line or str(profiles_path) in line]

    def start_app(self, latest_version: str):
        """Открывает приложение его ярлыком: программой antidetect-gui или из Applications."""
        Site.latest_version = latest_version
        env = {
            'PYTHONPATH': str(self.work_path),
            'UPGRADE_CHECK_URL': self.site_url,
            'UV_FIND_LINKS': str(self.work_path / latest_version),
            # Вкладка в браузере системы здесь не нужна.
            'BROWSER': 'true',
        }
        command = [str(self.determine_program('antidetect-gui'))]
        if self.bundle_path:
            env_options = [option for pair in env.items() for option in ('--env', '='.join(pair))]
            output_options = ['--stdout', str(self.output_path), '--stderr', str(self.output_path)]
            command = ['open', '-n', *output_options, *env_options, str(self.bundle_path)]
        with self.output_path.open('ab') as output:
            subprocess.Popen(
                command,
                env=os.environ | env,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=output,
            )
        self.wait_until('the app answers', lambda: bool(self.find_status_by_name()))

    def open_page(self) -> Page:
        """Открывает страницу приложения в браузере без окна."""
        page = self.browser.new_page(viewport={'width': 1400, 'height': 900})
        page.goto(f'http://127.0.0.1:{PORT}/')

        return page

    @staticmethod
    def send_signal(pids: list[int], signal_number: int):
        """Шлёт сигнал процессам."""
        for pid in pids:
            os.kill(pid, signal_number)

    def hold_browser(self, seconds: float):
        """Замораживает открытый браузер: столько он закрывается на занятом компьютере."""
        mark = f'--user-data-dir={self.data_path / "profiles"}'
        lines = [line for line in self.find_processes() if mark in line and '--type=' not in line]
        pids = [int(line.split()[0]) for line in lines]
        assert pids, 'no browser of the profile'
        self.send_signal(pids, signal.SIGSTOP)
        threading.Timer(seconds, self.send_signal, [pids, signal.SIGCONT]).start()

    def press_update(self, version: str, is_page_closed: bool) -> Page:
        """Нажимает кнопку обновления при открытом профиле и возвращает страницу новой версии."""
        self.log_path.unlink(missing_ok=True)
        self.start_app(version)
        # 3.0.1 из Applications ведёт Google Chrome в macOS 15 через Rosetta. Первый перевод бывает
        # дольше 180 с, которые ждёт драйвер, второй старт берёт готовый.
        is_on_rosetta = IS_MAC and version == self.new_version
        self.start_shop(attempts=2 if is_on_rosetta else 1)
        page = self.open_page()
        page.get_by_text(f'Update to {version}').locator('visible=true').first.click()
        page.get_by_role('button', name='Update and restart').click()
        # 'Updating: the app opens again by itself' в 2.10.0, с 3.0.0 после слова точка.
        page.get_by_text('Updating').first.wait_for()
        if is_page_closed:
            if not IS_WINDOWS:
                self.hold_browser(8.0)
            page.wait_for_timeout(1_500)
            page.close()
        self.wait_until('the app quits for its update', self.log_path.exists)
        self.wait_until('the update', lambda: 'Exit code' in self.read_logs(), timeout_s=300.0)
        assert 'Exit code: 0' in self.read_logs(), self.read_logs()
        names = {'Shop', 'Proxied'}
        self.wait_until('the app opens again', lambda: set(self.find_status_by_name()) == names)
        assert version in self.run(self.determine_program('antidetect'), '--version')

        return self.open_page() if is_page_closed else page

    def check_updated(self, version: str, page: Page, is_page_closed: bool):
        """Проверяет, что новая версия открыла профиль с окном и сказала об обновлении один раз."""
        if HAS_OWN_WINDOW:
            # Новость забирает тот, кто открылся первым: окно приложения или эта страница.
            page.close()
            page = self.open_page()
            page.wait_for_timeout(3_000)
        else:
            page.get_by_text(f'Updated to {version}.').wait_for()
        if is_page_closed:
            page.close()
        if self.is_reopening:
            statuses = {'Shop': 'running', 'Proxied': 'stopped'}
            self.wait_until('Shop runs', lambda: self.find_status_by_name() == statuses)
            if IS_MAC:
                self.check_native()
        page.close()
        page = self.open_page()
        page.wait_for_timeout(3_000)
        assert not page.get_by_text('Updated to').count(), 'the news is there twice'
        page.close()

    def check_native(self):
        """Проверяет, что браузер профиля в macOS идёт без Rosetta."""
        rows = self.run('ps', '-A', '-ww', '-o', 'flags=,args=').splitlines()
        mark = f'--user-data-dir={self.data_path / "profiles"}'
        rows = [row for row in rows if mark in row]
        # P_TRANSLATED из sys/proc.h.
        translated = [row for row in rows if int(row.split()[0], 16) & 0x20000]
        assert rows, 'no browser of the profile'
        assert not translated, translated

    def check_backup(self):
        """Проверяет копию данных: её делает каждая новая версия, но 3.0.1.1 это всё ещё 3.0.1."""
        backup_path = self.data_path / 'backups' / f'before-{self.new_version}'
        is_needed = self.old_version.split('.')[:3] != self.new_version.split('.')[:3]
        assert len(list(backup_path.glob('profiles/*/profile.json'))) == (2 if is_needed else 0)

    def check_installer_refuses(self):
        """Проверяет, что install.ps1 просит закрыть открытое приложение, а не ломает установку."""
        script = 'Get-Content -Raw install.ps1 | Invoke-Expression'
        policy = ('-NoProfile', '-ExecutionPolicy', 'Bypass')
        completed = self.run_unchecked('powershell', *policy, '-Command', script)
        # PowerShell переносит строку ошибки по ширине окна.
        assert 'is open: quit it' in ' '.join(completed.stderr.split()), completed

    def quit_app(self):
        """Закрывает приложение его кнопкой: не остаётся ни его процессов, ни браузеров."""
        page = self.open_page()
        # До 7.0 «Quit» стоит в меню слева, с 7.0 он под именем приложения.
        if page.locator('.side-brand').count():
            page.locator('.side-brand').click()
        page.get_by_text('Quit', exact=True).locator('visible=true').first.click()
        page.get_by_role('dialog').get_by_role('button', name='Quit').click()
        self.wait_until('the app quits', lambda: not self.find_processes())
        page.close()

    def check_all(self):
        """Проходит путь от прошлой версии к этому коммиту, к следующей, назад и снова к нему."""
        new_wheel_path, _ = self.make_wheel(self.new_version), self.make_wheel(self.next_version)
        self.make_old_data()
        print(f'{self.old_version} is installed, its profile is logged in')
        page = self.press_update(version=self.new_version, is_page_closed=False)
        self.check_updated(version=self.new_version, page=page, is_page_closed=False)
        self.check_backup()
        print(f'Update and restart of {self.old_version}: {self.new_version} opened by itself')
        if IS_WINDOWS:
            self.check_installer_refuses()
            print('install.ps1 asks to quit the open app')
        self.quit_app()
        self.check_profiles()
        print(f'{self.new_version} has the profiles and the login, its Quit leaves no process')
        if self.is_reopening:
            page = self.press_update(version=self.next_version, is_page_closed=True)
            self.check_updated(version=self.next_version, page=page, is_page_closed=True)
            self.quit_app()
            print(f'Update and restart of {self.new_version} goes on without its page')
        self.install(requirement=f'{PACKAGE}=={self.old_version}', version=self.old_version)
        self.check_profiles()
        print(f'Back to {self.old_version}: the profiles and the login are there')
        self.install(requirement=f'{PACKAGE} @ {new_wheel_path.as_uri()}', version=self.new_version)
        self.check_profiles()
        print(f'{self.new_version} again: the profiles and the login are there')


def main():
    """Проверяет путь от каждой прошлой версии."""
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel='chrome')
        for old_version in sys.argv[2:]:
            UpgradeCheck(
                wheel_path=Path(sys.argv[1]).resolve(),
                old_version=old_version,
                browser=browser,
            ).check_all()


if __name__ == '__main__':
    main()
