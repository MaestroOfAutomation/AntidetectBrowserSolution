"""
Путь пользователя uv: прошлая версия с PyPI, её кнопка обновления, wheel этого коммита, назад и снова вперёд.

UV_FIND_LINKS=dist python tests/upgrade_check.py dist/antidetect-3.0.0-py3-none-any.whl 2.10.0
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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PORT = 8199
IS_WINDOWS = sys.platform == 'win32'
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
# Кнопка Update and restart: приложение, открытое ярлыком, запускает помощника и закрывается.
PRESS_UPDATE = """
import sys
from pathlib import Path
from antidetect.install import Installation

installation = Installation()
sys.orig_argv[1:] = [str(installation.determine_gui_script())]
installation.start_update(
    update_argv=installation.determine_update_argv(),
    version=sys.argv[1],
    log_path=Path(sys.argv[2]),
)
"""
# Вместе с запускающим .exe Windows закрывает и его python.exe: второго процесса уже может не быть.
STOP_WINDOWS_GUI = (
    'Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and '
    "$_.CommandLine -like '*antidetect-gui*' } | "
    'ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }; exit 0'
)


class Site(BaseHTTPRequestHandler):
    """Сайт с входом: /login ставит куку на день, каждая страница показывает присланные куки."""

    def do_GET(self):
        self.send_response(200)
        self.send_header('Content-Type', 'text/plain')
        if self.path == '/login':
            self.send_header('Set-Cookie', 'login=kept; Max-Age=86400')
        self.end_headers()
        self.wfile.write(f'cookies: {self.headers.get("Cookie", "")}'.encode())

    def log_message(self, *_):
        """Молчит: запросы видны и так."""


class UpgradeCheck:
    """Одна установка uv tool и одна папка данных, которые проходят через версии."""

    def __init__(self, wheel_path: Path, old_version: str):
        self.wheel_path = wheel_path
        self.old_version = old_version
        self.new_version = wheel_path.name.split('-')[1]
        self.data_path = Path(tempfile.mkdtemp(prefix='antidetect-upgrade-'))
        os.environ['ANTIDETECT_HOME'] = str(self.data_path)
        # Открытое заново приложение показывает себя во вкладке браузера системы: здесь она не нужна.
        os.environ['BROWSER'] = 'true'
        self.tool_path = Path(self.run('uv', 'tool', 'dir').strip()) / 'antidetect'
        self.scripts_path = self.tool_path / ('Scripts' if IS_WINDOWS else 'bin')
        site = ThreadingHTTPServer(('127.0.0.1', 0), Site)
        threading.Thread(target=site.serve_forever, daemon=True).start()
        self.site_url = f'http://127.0.0.1:{site.server_port}'

    @staticmethod
    def run_unchecked(*command: str | Path) -> subprocess.CompletedProcess:
        """Запускает команду и собирает её вывод."""
        return subprocess.run(command, capture_output=True, encoding='utf-8', errors='replace', check=False)

    def run(self, *command: str | Path) -> str:
        """Запускает команду и падает вместе с ней."""
        completed = self.run_unchecked(*command)
        assert completed.returncode == 0, f'{command[:3]} failed: {completed.stdout}{completed.stderr}'

        return completed.stdout

    def determine_program(self, name: str) -> Path:
        """Возвращает путь программы установленной версии."""
        return self.scripts_path / (f'{name}.exe' if IS_WINDOWS else name)

    def run_python(self, script: str, *values: str | Path) -> str:
        """Запускает код Python внутри установленной версии."""
        # Без -I Python берёт antidetect из папки репозитория, а не из установки.
        return self.run(self.determine_program('python'), '-I', '-W', 'ignore', '-c', script, *values)

    def install(self, requirement: str | Path, version: str):
        """Ставит версию поверх той, что есть."""
        self.run('uv', 'tool', 'install', '--force', '--python', '3.13', str(requirement))
        assert version in self.run(self.determine_program('antidetect'), '--version')

    def check_profiles(self):
        """Проверяет, что профили, прокси и вход на сайте на месте."""
        listed = self.run(self.determine_program('antidetect'), 'list')
        assert 'Shop' in listed, listed
        assert 'socks5://user:***@203.0.113.7:1080' in listed, listed
        assert 'login=kept' in self.run_python(OPEN_PROFILE, self.site_url)

    def fetch(self, path: str) -> str:
        """Скачивает страницу приложения."""
        with urllib.request.urlopen(f'http://127.0.0.1:{PORT}{path}', timeout=5.0) as response:
            return response.read().decode()

    def wait_for_gui(self) -> str:
        """Ждёт, пока приложение откроется после обновления, и возвращает его профили."""
        deadline = time.monotonic() + 180.0
        while True:
            try:
                return self.fetch('/api/profiles')

            except OSError:
                assert time.monotonic() < deadline, self.read_update_log()
                time.sleep(1.0)

    def read_update_log(self) -> str:
        """Возвращает журнал обновления."""
        return (self.data_path / 'logs' / 'update.log').read_text(encoding='utf-8', errors='replace')

    def stop_gui(self):
        """Закрывает приложение, которое открыл помощник."""
        if IS_WINDOWS:
            self.run('powershell', '-NoProfile', '-Command', STOP_WINDOWS_GUI)
        else:
            for line in self.run('ps', '-A', '-o', 'pid=,args=').splitlines():
                if str(self.determine_program('antidetect-gui')) in line:
                    os.kill(int(line.split()[0]), signal.SIGTERM)
        time.sleep(3.0)

    def check_installer_refuses(self):
        """Проверяет, что install.ps1 просит закрыть открытое приложение, а не ломает установку."""
        script = 'Get-Content -Raw install.ps1 | Invoke-Expression'
        completed = self.run_unchecked('powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', script)
        # PowerShell переносит строку ошибки по ширине окна.
        assert 'is open: quit it' in ' '.join(completed.stderr.split()), completed

    def make_old_data(self):
        """Ставит прошлую версию и делает в ней профили, прокси и вход на сайте."""
        self.install(requirement=f'antidetect=={self.old_version}', version=self.old_version)
        receipt_path = self.tool_path / 'uv-receipt.toml'
        receipt = receipt_path.read_text(encoding='utf-8')
        # Установка без версии, как в install.sh: закреплённую uv tool upgrade не трогает.
        receipt_path.write_text(receipt.replace(f', specifier = "=={self.old_version}"', ''), encoding='utf-8')
        self.run(self.determine_program('antidetect'), 'create', 'Proxied')
        self.run_python(MAKE_DATA, str(PORT), PROXY_URL)
        self.run_python(OPEN_PROFILE, f'{self.site_url}/login')
        self.check_profiles()

    def press_update(self):
        """Обновляет прошлую версию её же кнопкой и ждёт, пока приложение откроется снова."""
        log_path = self.data_path / 'logs' / 'update.log'
        self.run_python(PRESS_UPDATE, self.new_version, log_path)
        names = {profile['name'] for profile in json.loads(self.wait_for_gui())}
        assert names == {'Shop', 'Proxied'}
        assert 'Exit code: 0' in self.read_update_log(), self.read_update_log()
        assert self.new_version in self.run(self.determine_program('antidetect'), '--version')
        assert self.new_version in self.fetch('/')
        backup_path = self.data_path / 'backups' / f'before-{self.new_version}'
        assert len(list(backup_path.glob('profiles/*/profile.json'))) == 2


def main():
    """Проходит путь от прошлой версии к новой, назад и снова к новой."""
    check = UpgradeCheck(wheel_path=Path(sys.argv[1]).resolve(), old_version=sys.argv[2])
    check.make_old_data()
    print(f'{check.old_version} is installed, its profile is logged in')
    check.press_update()
    if IS_WINDOWS:
        check.check_installer_refuses()
        print('install.ps1 asks to quit the open app')
    check.stop_gui()
    check.check_profiles()
    print(f'Update and restart: {check.new_version} opened by itself with the profiles and the login')
    check.install(requirement=f'antidetect=={check.old_version}', version=check.old_version)
    check.check_profiles()
    print(f'Back to {check.old_version}: the profiles and the login are there')
    check.install(requirement=check.wheel_path, version=check.new_version)
    check.check_profiles()
    print(f'{check.new_version} again: the profiles and the login are there')


if __name__ == '__main__':
    main()
