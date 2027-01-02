"""
Настоящие окна против того же браузера, запущенного руками на этом компьютере: библиотека, /cdp
и кнопка Start с настоящей клавиатурой.

python tests/window_check.py window-report chrome chromium
python tests/window_check.py window-report app: своё окно приложения, только Windows
"""
import asyncio
import ctypes
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from collections import defaultdict
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from patchright.async_api import (
    BrowserContext,
    Error as PatchrightError,
    Page,
    Playwright,
    async_playwright,
)

from antidetect import AsyncAntidetect
from antidetect.browser import ChromeSetup
from antidetect.constants import FIELD_TRIALS
from antidetect.profiles import Profiles
from antidetect.structures import Settings

WWW_PATH = Path(__file__).parent / 'www'
COLLECT_PATH = Path(__file__).parents[1] / 'bench' / 'www' / 'collect.js'
IS_WINDOWS = sys.platform == 'win32'
TYPED_TEXT = 'Ab1-z'
ACCEPT_CH = 'Sec-CH-UA-Full-Version-List, Sec-CH-UA-Platform-Version, Sec-CH-UA-Arch'
# Свои у каждого окна, всё остальное обязано совпасть с браузером, запущенным руками.
OWN_KEYS = ('geometry.outer', 'geometry.inner', 'geometry.place', 'tableMs', 'cookies', 'storage')
LIST_WINDOWS_PROCESSES = (
    'Get-CimInstance Win32_Process | ForEach-Object { "$($_.ProcessId) $($_.CommandLine)" }'
)
TAKE_WINDOWS_SCREENSHOT = """
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
$screen = [System.Windows.Forms.SystemInformation]::VirtualScreen
$picture = New-Object System.Drawing.Bitmap $screen.Width, $screen.Height
$graphics = [System.Drawing.Graphics]::FromImage($picture)
$graphics.CopyFromScreen($screen.Location, [System.Drawing.Point]::Empty, $screen.Size)
$picture.Save('PATH')
"""
# Надписи окон Chrome для программ чтения с экрана, в поле ввода ещё и набранное.
READ_WINDOWS_TEXTS = """
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$element = [System.Windows.Automation.AutomationElement]
$any = [System.Windows.Automation.Condition]::TrueCondition
$names = $element::ClassNameProperty
$chrome = New-Object System.Windows.Automation.PropertyCondition $names, 'Chrome_WidgetWin_1'
foreach ($window in $element::RootElement.FindAll('Children', $chrome)) {
    foreach ($part in $window.FindAll('Descendants', $any)) {
        $part.Current.Name
        $value = $null
        $pattern = [System.Windows.Automation.ValuePattern]::Pattern
        if ($part.TryGetCurrentPattern($pattern, [ref]$value)) { $value.Current.Value }
    }
}
"""
LOAD_FROM_SITE = """
async (url) => {
    const script = document.createElement('script');
    script.src = url;
    const loaded = new Promise((resolve) => {
        script.onload = () => resolve('loaded');
        script.onerror = () => resolve('refused');
    });
    document.head.append(script);
    const fetched = fetch(url, {mode: 'no-cors'}).then(() => 'loaded', String);

    return [await loaded, await fetched];
}
"""
KEY_UP = 2  # KEYEVENTF_KEYUP из winuser.h
SHIFT_KEY = 0x10  # VK_SHIFT
ENTER_KEY = 0x0D  # VK_RETURN
# Порт отладки окна задаёт только настройка pywebview, не переменная среды WebView2.
OPEN_WINDOW_FOR_DEBUGGER = """
from nicegui import app

from antidetect.__main__ import main

app.native.settings['REMOTE_DEBUGGING_PORT'] = PORT
main()
"""


def find_free_port() -> int:
    """Находит свободный порт."""
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))

        return probe.getsockname()[1]


class Site(ThreadingHTTPServer):
    """Сайт с пробой: отдаёт страницы и собирает, что они прислали о каждом посетителе."""

    def __init__(self):
        super().__init__(('127.0.0.1', 0), SiteHandler)
        self.url = f'http://127.0.0.1:{self.server_port}'
        self.reports: dict[str, dict[str, dict]] = defaultdict(dict)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def handle_error(self, request, client_address):
        """Молчит о соединениях, которые браузер бросил на полпути."""
        if not isinstance(sys.exception(), ConnectionError):
            super().handle_error(request, client_address)

    async def wait_report(self, who: str, part: str, timeout_s: float = 45.0):
        """Ждёт отчёт страницы."""
        deadline = time.monotonic() + timeout_s
        while part not in self.reports[who]:
            assert time.monotonic() < deadline, f'{who}: no "{part}" from the page in {timeout_s} s'
            await asyncio.sleep(0.05)
        assert 'error' not in self.reports[who][part], self.reports[who][part]


class SiteHandler(SimpleHTTPRequestHandler):
    """Страницы проверки и collect.js бенча, POST приносит отчёт."""

    def __init__(self, *values, **options):
        super().__init__(*values, directory=str(WWW_PATH), **options)

    def translate_path(self, path):
        return str(COLLECT_PATH) if path == '/collect.js' else super().translate_path(path)

    def end_headers(self):
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Accept-CH', ACCEPT_CH)
        super().end_headers()

    def do_GET(self):
        address = urlsplit(self.path)
        if address.path == '/window.html':
            headers = {name.lower(): value for name, value in self.headers.items()}
            self.server.reports[parse_qs(address.query)['who'][0]]['headers'] = headers
        super().do_GET()

    def do_POST(self):
        query = parse_qs(urlsplit(self.path).query)
        report = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.reports[query['who'][0]][query['part'][0]] = report
        self.send_response(204)
        self.end_headers()

    def log_message(self, *_):
        """Молчит: запросы видны и так."""


class Desktop:
    """Процессы и экран этого компьютера."""

    @staticmethod
    def run(*command: str) -> subprocess.CompletedProcess:
        """Запускает команду и собирает её вывод."""
        return subprocess.run(
            command,
            capture_output=True,
            encoding='utf-8',
            errors='replace',
            timeout=60.0,
            check=False,
        )

    def find_processes(self, folder: Path) -> list[str]:
        """Находит процессы, в командной строке которых есть папка."""
        command = ('ps', '-A', '-ww', '-o', 'pid=,args=')
        if IS_WINDOWS:
            command = ('powershell', '-NoProfile', '-Command', LIST_WINDOWS_PROCESSES)
        lines = self.run(*command).stdout.splitlines()

        return [line for line in lines if str(folder) in line or folder.as_posix() in line]

    def take_screenshot(self, path: Path):
        """Снимает весь экран."""
        command = ('import', '-window', 'root', str(path))
        if IS_WINDOWS:
            script = TAKE_WINDOWS_SCREENSHOT.replace('PATH', str(path))
            command = ('powershell', '-NoProfile', '-Command', script)
        completed = self.run(*command)
        if completed.returncode or not path.exists():
            print(f'  no screenshot {path.name}: {completed.stderr.strip()[:300]}')

    def read_front_title(self) -> str:
        """Возвращает заголовок окна, в которое попадает набранное."""
        if not IS_WINDOWS:
            return self.run('xdotool', 'getactivewindow', 'getwindowname').stdout.strip()

        title = ctypes.create_unicode_buffer(256)
        front_window = ctypes.windll.user32.GetForegroundWindow()
        ctypes.windll.user32.GetWindowTextW(front_window, title, 256)

        return title.value

    def type_line(self, line: str):
        """Набирает строку и Enter на клавиатуре компьютера, мимо драйвера."""
        if not IS_WINDOWS:
            self.run('xdotool', 'type', '--delay', '30', line)
            self.run('xdotool', 'key', 'Return')
            return

        press = ctypes.windll.user32.keybd_event
        # Старший байт ответа говорит о Shift: '?' это '/' с Shift.
        codes = [ctypes.windll.user32.VkKeyScanW(ord(letter)) for letter in line]
        for code in [*codes, ENTER_KEY]:
            keys = [SHIFT_KEY, code & 0xFF] if code >> 8 else [code]
            for key in keys:
                press(key, 0, 0, 0)
            for key in reversed(keys):
                press(key, 0, KEY_UP, 0)
            time.sleep(0.03)


class App:
    """Приложение в своём процессе: Python с командой, которая его открывает."""

    def __init__(self, data_path: Path, log_path: Path, command: list[str]):
        self.port: int = find_free_port()
        self.url: str = f'http://127.0.0.1:{self.port}'
        settings_path = data_path / 'settings.json'
        if not settings_path.exists():
            # Без этого окно говорит на языке компьютера, а проверки ищут английские надписи.
            settings_path.write_text('{"language": "en"}', encoding='utf-8')
        with log_path.open('w', encoding='utf-8') as log:
            self.process = subprocess.Popen(
                [sys.executable, *command, '--port', str(self.port)],
                cwd=data_path,
                env=os.environ | {'ANTIDETECT_HOME': str(data_path)},
                stdout=log,
                stderr=subprocess.STDOUT,
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if IS_WINDOWS else 0,
            )

    def is_up(self) -> bool:
        """Говорит, открывается ли страница приложения."""
        try:
            urllib.request.urlopen(self.url, timeout=5.0).close()

        except OSError:
            return False

        return True

    def stop(self) -> bool:
        """Просит выйти, как Ctrl+C в терминале, и говорит, вышло ли приложение за 30 с."""
        self.process.send_signal(signal.CTRL_BREAK_EVENT if IS_WINDOWS else signal.SIGTERM)
        try:
            self.process.wait(timeout=30.0)

        except subprocess.TimeoutExpired:
            self.process.kill()

            return False

        return True


class HandBrowser:
    """Браузер, запущенный как руками: без драйвера и без ключей приложения."""

    def __init__(self, browser: str, data_path: Path):
        self.browser = browser
        self.data_path = data_path
        self.process: subprocess.Popen | None = None

    async def start(self, url: str, log_path: Path):
        """Открывает окно со страницей."""
        binary_path = ChromeSetup(Settings()).find_chrome_path()
        switches = ['--no-first-run', '--no-default-browser-check', '--disable-popup-blocking']
        if self.browser == 'chromium':
            async with async_playwright() as playwright:
                binary_path = playwright.chromium.executable_path
            # Полоса «Chrome for Testing» стоит над страницей.
            switches.append('--disable-infobars')
            if IS_WINDOWS:
                # Сетевой процесс в песочнице не может прочесть папку, куда Playwright распаковал
                # Chromium, и падает через 0,2 с после запуска: первая страница остаётся пустой.
                switches.append('--disable-features=NetworkServiceSandbox')
        if os.environ.get('ANTIDETECT_NO_SANDBOX') == '1':
            # Ещё одна полоса, о неподдерживаемом ключе --no-sandbox.
            switches += ['--no-sandbox', '--test-type']
        with log_path.open('w', encoding='utf-8') as log:
            self.process = subprocess.Popen(
                [
                    binary_path,
                    f'--user-data-dir={self.data_path}',
                    '--enable-logging=stderr',
                    *switches,
                    url,
                ],
                stdout=log,
                stderr=subprocess.STDOUT,
            )

    async def wait_field_trials(self):
        """Ждёт исследования Google: с ними Chrome со второго запуска такой же, как у людей."""
        deadline = time.monotonic() + 120.0
        state_text = ''
        while 'variations_last_fetch_time' not in state_text:
            assert time.monotonic() < deadline, 'no field trials from Google in 120 s'
            await asyncio.sleep(0.5)
            try:
                state_text = (self.data_path / 'Local State').read_text(encoding='utf-8')

            except OSError:
                continue

    def stop(self):
        """Закрывает окно так, чтобы браузер дописал свои файлы."""
        if IS_WINDOWS:
            Desktop.run('taskkill', '/PID', str(self.process.pid))
        else:
            self.process.terminate()
        try:
            self.process.wait(timeout=20.0)

        except subprocess.TimeoutExpired:
            self.process.kill()


class Journal:
    """Итоги проверок."""

    def __init__(self):
        self.passed: int = 0
        self.failures: list[str] = []
        self.notes: list[str] = []

    def note(self, who: str, text: str):
        """Записывает то, на что надо посмотреть, но что не ошибка."""
        self.notes.append(f'{who}: {text}')
        print(f'  note {who}: {text}', flush=True)

    def fail(self, who: str, check: str, details: object):
        """Записывает провал."""
        failure = f'{who}: {check}: {json.dumps(details, ensure_ascii=False)[:700]}'
        self.failures.append(failure)
        print(f'  FAIL {failure}', flush=True)

    def expect(self, who: str, check: str, is_right: bool, details: object):
        """Записывает проверку."""
        if is_right:
            self.passed += 1
        else:
            self.fail(who, check, details)


class Visit:
    """Заход профиля на сайт. Проверки те же, какими сайт отличил бы его от запущенного руками."""

    def __init__(self, who: str, site: Site, journal: Journal):
        self.who = who
        self.journal = journal
        self.report = site.reports[who]
        self.window = self.report['window']
        self.page = self.window['contexts']['page']
        brands = self.page['hints']['fullVersionList']
        self.version_by_brand = {brand['brand']: brand['version'] for brand in brands}
        browser = who.partition('-')[0]
        self.by_hand = site.reports[f'{browser}-by-hand']
        self.first_by_hand = site.reports[f'{browser}-by-hand-first']

    def expect(self, check: str, is_right: bool, details: object):
        """Записывает проверку этого профиля."""
        self.journal.expect(self.who, check, is_right, details)

    def flatten(self, value: object, prefix: str = '') -> dict[str, object]:
        """Раскладывает отчёт: {'geometry': {'outer': [1, 2]}} -> {'geometry.outer': [1, 2]}."""
        if not isinstance(value, dict):
            return {prefix[1:]: value}

        flat: dict[str, object] = {}
        for key, item in value.items():
            flat |= self.flatten(value=item, prefix=f'{prefix}.{key}')

        return flat

    def check_names(self):
        """Сверяет имена window, navigator и document с Chrome до исследований Google и после."""
        names_by_key = self.window['names']
        live_names_by_key = self.by_hand['window']['names']
        first_names_by_key = self.first_by_hand['window']['names']
        for key, seen in names_by_key.items():
            names, live, first = {*seen}, {*live_names_by_key[key]}, {*first_names_by_key[key]}
            strange = names - live - first | (live & first) - names
            self.expect(f'names of {key} as by hand', not strange, sorted(strange))
            if not strange and names != live:
                # Исследование не для всех: в одном Chrome 158 оно убрало document.browsingTopics.
                self.journal.note(self.who, f'other trials, names of {key}: {sorted(names ^ live)}')
        version = tuple(map(int, self.version_by_brand['Chromium'].split('.')))
        # Исследования из таблицы приложения идут у всех.
        is_known = any(trial.first_version <= version < trial.end_version for trial in FIELD_TRIALS)
        is_fresh = names_by_key == first_names_by_key != live_names_by_key
        self.expect('names with field trials', not (is_known and is_fresh), 'as without them')

    def check_same_as_by_hand(self, own_keys: tuple[str, ...]):
        """Сравнивает всё, что прочитала страница."""
        seen, expected = self.flatten(self.window), self.flatten(self.by_hand['window'])
        for key in sorted(seen.keys() | expected.keys()):
            if key.startswith((*OWN_KEYS, *own_keys, 'names.')):
                continue

            left, right = seen.get(key), expected.get(key)
            details = [left, right]
            if key in ('fonts', 'voices'):
                details = [sorted({*left} - {*right}), sorted({*right} - {*left})]
            self.expect(f'{key} as by hand', left == right, details)
        settled, by_hand = (report['popup']['settled'] for report in (self.report, self.by_hand))
        self.expect('popup as by hand', settled == by_hand, [settled, by_hand])

    def check_popup(self):
        """Проверяет popup, для которого страница просила 500 на 400."""
        popup = self.report['popup']
        first, settled = popup['first'], popup['settled']
        size = [settled['innerWidth'], settled['innerHeight']]
        # Chrome с рамкой Linux и Windows отдаёт странице 399 точек высоты.
        self.expect('popup of 500x400', size in ([500, 400], [500, 399]), popup)
        # Первые 1-3 мс новая страница видит окно 0 на 0 и в Chrome, запущенном руками.
        is_sized = all(first[key] in (0, settled[key]) for key in ('outerWidth', 'outerHeight'))
        self.expect('popup, size in its first script', is_sized, popup)
        self.expect('popup, webdriver in its first script', first['webdriver'] is False, first)
        is_zoned = first['timezone'] == popup['context']['timezone']
        self.expect('popup, time zone in its first script', is_zoned, popup)

    def check_contexts(self):
        """Проверяет, что страница, рамка, popup и три вида воркеров говорят одно и то же."""
        contexts = self.window['contexts'] | {'popup': self.report['popup']['context']}
        for name, context in contexts.items():
            different = [key for key in self.page if context.get(key) != self.page[key]]
            if name in ('worker', 'shared', 'service'):
                # navigator.webdriver есть только у страниц.
                different.remove('webdriver')
            self.expect(f'{name} says the same as the page', not different, [different, context])

    def check_identity(self):
        """Проверяет, что User-Agent, подсказки, заголовки и языки не спорят друг с другом."""
        page, headers = self.page, self.report['headers']
        version = re.search(r' Chrome/(\d+)\.0\.0\.0 Safari/537\.36$', page['userAgent'])
        self.expect('User-Agent of a window', bool(version), page['userAgent'])
        is_same = bool(version) and self.version_by_brand['Chromium'].startswith(f'{version[1]}.')
        self.expect('one version everywhere', is_same, [page['userAgent'], self.version_by_brand])
        self.expect('User-Agent header', headers['user-agent'] == page['userAgent'], headers)
        is_same = headers['sec-ch-ua-platform'] == f'"{page["hints"]["platform"]}"'
        self.expect('platform header', is_same, [headers, page['hints']])
        is_same = headers['accept-language'].startswith(page['languages'][0])
        self.expect('language header', is_same, [headers, page['languages']])
        self.expect('webdriver is false', page['webdriver'] is False, page['webdriver'])
        # Клиенту с Runtime.enable Chrome шлёт всё, что страница пишет в консоль: таблица ждёт.
        table_ms = self.window['tableMs']
        self.expect('nobody reads the console', table_ms < 2.0, table_ms)

    def check_geometry(self):
        """Проверяет, что окно помещается на экран и больше своей страницы."""
        geometry = self.window['geometry']
        screen, (width, height), (x, y) = geometry['screen'], geometry['outer'], geometry['place']
        # Развёрнутое окно Windows выходит за экран на 8 точек рамки с каждой стороны.
        left, top = screen['availLeft'] - 8, screen['availTop'] - 8
        right, bottom = left + screen['availWidth'] + 16, top + screen['availHeight'] + 16
        is_inside = left <= x and top <= y and x + width <= right and y + height <= bottom
        self.expect('window inside the screen', is_inside, geometry)
        page_width, page_height = geometry['inner']
        is_bigger = page_width <= width and page_height < height
        self.expect('window bigger than its page', is_bigger, geometry)

    def check_input(self):
        """Проверяет, что клик и клавиши такие же, как от мыши и клавиатуры."""
        text, events = self.report['input']['text'], self.report['input']['events']
        self.expect('typed text', text == TYPED_TEXT, text)
        self.expect('trusted events', all(event['trusted'] for event in events), events)
        click = [event for event in events if event['name'] in ('mousedown', 'mouseup', 'click')]
        order = [event['name'] for event in events[:3]]
        self.expect('order of a click', order == ['mousedown', 'mouseup', 'click'], order)
        codes = [event['code'] for event in events if event['name'] == 'keydown']
        self.expect('codes of the keys', all(codes) and len(codes) > len(TYPED_TEXT), codes)
        geometry = self.report['input']['geometry']
        (x, y), (bars_width, bars_height) = geometry['place'], geometry['bars']
        # Точка клика на экране минус точка на странице: угол страницы внутри окна.
        is_inside = all(
            event['shift'][0] == x + bars_width / 2 and y < event['shift'][1] <= y + bars_height
            for event in click
        )
        self.expect('the mouse knows where the window is', is_inside, [click, geometry])

    def check_logins(self, logins: list[str]):
        """Проверяет, какие входы на сайте видит страница."""
        cookies = sorted(filter(None, self.window['cookies'].split('; ')))
        self.expect(f'logins {logins}', cookies == logins, cookies)

    def check(self, logins: list[str], own_keys: tuple[str, ...] = ()):
        """Проверяет всё, что прислали страницы, без браузера руками сверяет их между собой."""
        if 'popup' in self.by_hand:
            self.check_names()
            self.check_same_as_by_hand(own_keys)
        self.check_popup()
        self.check_contexts()
        self.check_identity()
        self.check_geometry()
        self.check_input()
        self.check_logins(logins)


class WindowCheck:
    """Один браузер: запуск руками, два профиля рядом, второй запуск, клиент /cdp приложения."""

    def __init__(self, browser: str, site: Site, journal: Journal, out_path: Path, work_path: Path):
        self.browser = browser
        self.site = site
        self.journal = journal
        self.out_path = out_path
        self.work_path = work_path / browser
        self.data_path = self.work_path / 'data'
        self.data_path.mkdir(parents=True)
        self.desktop = Desktop()

    def take_screenshot(self, name: str):
        """Кладёт снимок экрана рядом с отчётом."""
        self.desktop.take_screenshot(self.out_path / f'{self.browser}-{name}.png')

    async def expect_no_processes(self, who: str):
        """Ждёт, пока после закрытия не останется процессов браузера."""
        deadline = time.monotonic() + 12.0
        while processes := self.desktop.find_processes(self.work_path):
            if time.monotonic() > deadline:
                break

            await asyncio.sleep(0.3)
        self.journal.expect(who, 'no process stays', not processes, processes)

    async def check_by_hand(self):
        """Снимает эталон: тот же браузер без драйвера, Google Chrome с исследованиями Google."""
        hand = HandBrowser(browser=self.browser, data_path=self.work_path / 'by-hand')
        for who in (f'{self.browser}-by-hand-first', f'{self.browser}-by-hand'):
            url = f'{self.site.url}/window.html?who={who}&auto=1'
            log_path = self.out_path / f'{who}.log'
            started = time.monotonic()
            await hand.start(url=url, log_path=log_path)
            try:
                await self.site.wait_report(who=who, part='popup', timeout_s=150.0)
                print(f'  {who}: its pages in {time.monotonic() - started:.1f} s', flush=True)
                self.take_screenshot(who.partition('-')[2])
                if self.browser == 'chrome':
                    await hand.wait_field_trials()

            except AssertionError as error:
                self.take_screenshot(f'{who.partition("-")[2]}-failed')
                processes = self.desktop.find_processes(self.work_path)
                log_text = log_path.read_text(encoding='utf-8', errors='replace')[-400:]
                raise AssertionError(
                    f'{error}; exit code {hand.process.poll()}, {len(processes)} processes; '
                    f'{log_path.name}: {log_text}',
                ) from error

            finally:
                hand.stop()

    def open_profile(self, name: str, **options: object) -> AsyncAntidetect:
        """Открывает профиль библиотекой."""
        options = {'browser': self.browser, 'data_path': self.data_path, **options}

        return AsyncAntidetect(profile=name, **options)

    async def visit(self, context: BrowserContext, who: str, is_new_tab: bool = False) -> Page:
        """Открывает пробу, нажимает кнопку popup и печатает текст."""
        # Полосы Chrome показывает только в первой вкладке.
        page = await context.new_page() if is_new_tab else context.pages[0]
        await page.goto(f'{self.site.url}/window.html?who={who}')
        await self.site.wait_report(who=who, part='window')
        async with page.expect_popup() as popup_info:
            await page.click('#open')
        await self.site.wait_report(who=who, part='popup')
        popup = await popup_info.value
        await popup.close()
        await page.click('#text')
        await page.keyboard.type(TYPED_TEXT, delay=30)
        await page.keyboard.press('Enter')
        await self.site.wait_report(who=who, part='input')

        return page

    async def check_own_page(self, page: Page, who: str):
        """Страница, которую скрипт написал в первой вкладке, берёт файлы с этого компьютера."""
        await page.set_content('<title>own page</title>')
        answers = await page.evaluate(
            LOAD_FROM_SITE,
            f'{self.site.url}/collect.js',
            isolated_context=False,
        )
        is_right = answers == ['loaded', 'loaded']
        self.journal.expect(who, 'its own page reaches this computer', is_right, answers)

    async def check_library(self):
        """Два профиля рядом: у каждого свой вход, закрытие одного не трогает другой."""
        first, second = f'{self.browser}-first', f'{self.browser}-second'
        german = {'language': 'de-DE', 'timezone': 'Asia/Tokyo'}
        login_urls = [f'{self.site.url}/login.html?who=First']
        async with self.open_profile('Second', **german) as second_context:
            await self.check_own_page(page=second_context.pages[0], who=second)
            async with self.open_profile('First', start_urls=login_urls) as first_context:
                await first_context.pages[0].wait_for_load_state()
                title = await first_context.pages[0].title()
                self.journal.expect(first, 'opens its start page', title == 'login', title)
                _, second_page = await asyncio.gather(
                    self.visit(context=first_context, who=first),
                    self.visit(context=second_context, who=second, is_new_tab=True),
                )
                self.take_screenshot('two-profiles')
                processes = self.desktop.find_processes(self.work_path)
                self.journal.expect(first, 'its processes are seen', bool(processes), processes)
                # Человек закрывает окно, и Chrome в Windows и Linux выходит вместе с ним.
                for page in first_context.pages:
                    await page.close()
            await second_page.reload()
            title = await second_page.title()
            self.journal.expect(second, 'lives after its neighbour', title == 'window', title)
        await self.expect_no_processes(second)
        logins = ['kept=First', 'session=First']
        Visit(who=first, site=self.site, journal=self.journal).check(logins)
        # За языком профиля идут даты, порядок голосов и раскладка клавиатуры.
        visit = Visit(who=second, site=self.site, journal=self.journal)
        visit.check(logins=[], own_keys=('contexts', 'voices', 'keyboard', 'clockGapMinutes'))
        languages = [visit.page['languages'][0], visit.page['locale'][:2]]
        visit.expect('language of the profile', languages == ['de-DE', 'de'], languages)
        zone = [visit.page['timezone'], visit.page['offset']]
        visit.expect('time zone of the profile', zone == ['Asia/Tokyo', -540], zone)
        clock_gap = visit.window['clockGapMinutes']
        if IS_WINDOWS:
            # Google Chrome берёт пояс document.lastModified у компьютера, а не у профиля.
            self.journal.note(second, f'document.lastModified and Date: {clock_gap} min apart')
        else:
            visit.expect('document.lastModified in the zone of Date', clock_gap == 0, clock_gap)

    async def check_second_start(self):
        """Второй запуск профиля: одна пустая вкладка, оба входа, окно прежнего размера."""
        who = f'{self.browser}-again'
        async with self.open_profile('First', start_urls=[]) as context:
            urls = [page.url for page in context.pages]
            await self.visit(context=context, who=who)
        await self.expect_no_processes(who)
        visit = Visit(who=who, site=self.site, journal=self.journal)
        visit.check(['kept=First', 'session=First'])
        visit.expect('one blank tab', urls == ['about:blank'], urls)
        size = visit.window['geometry']['outer']
        last_size = self.site.reports[f'{self.browser}-first']['window']['geometry']['outer']
        # Без оконного менеджера Chrome отдаёт на точку меньше, чем сохранил.
        is_same = all(abs(now - before) <= 4 for now, before in zip(size, last_size))
        visit.expect('size of the last window', is_same, [size, last_size])

    @staticmethod
    def fetch(url: str) -> dict:
        """Скачивает ответ приложения."""
        with urllib.request.urlopen(url, timeout=5.0) as response:
            return json.load(response)

    async def wait_stopped(self, url: str):
        """Ждёт, пока приложение ответит, что профиль закрыт."""
        deadline = time.monotonic() + 60.0
        status = 'unknown'
        while status != 'stopped':
            assert time.monotonic() < deadline, f'the profile is {status} for 60 s'
            await asyncio.sleep(0.2)
            try:
                profile = await asyncio.to_thread(self.fetch, f'{url}/api/profiles/First')
                status = profile['status']

            except OSError:
                continue

    async def check_app(self):
        """Приложение без своего окна открывает профиль для клиента /cdp и закрывает после него."""
        who = f'{self.browser}-cdp'
        app = App(
            data_path=self.data_path,
            log_path=self.out_path / f'{self.browser}-app.log',
            command=['-m', 'antidetect', 'gui', '--no-show'],
        )
        address = f'ws://127.0.0.1:{app.port}/cdp/First?start=true&stop=true'
        try:
            await self.wait_stopped(app.url)
            async with async_playwright() as playwright:
                browser = await playwright.chromium.connect_over_cdp(address)
                await self.visit(context=browser.contexts[0], who=who)
                self.take_screenshot('app')
                await browser.close()
            await self.wait_stopped(app.url)

        finally:
            self.journal.expect(who, 'the app quits', app.stop(), 'it runs 30 s after the signal')
        await self.expect_no_processes(who)
        visit = Visit(who=who, site=self.site, journal=self.journal)
        visit.check(['kept=First', 'session=First'])

    async def wait_front(self):
        """Ждёт, пока окно браузера встанет впереди остальных."""
        deadline = time.monotonic() + 60.0
        title = ''
        while 'Chrom' not in title:
            assert time.monotonic() < deadline, f'the window in front is still {title!r}'
            await asyncio.sleep(0.05)
            title = self.desktop.read_front_title()

    async def wait_texts(self, expected: set[str]) -> set[str]:
        """Ждёт надписи в окнах браузера 30 с и возвращает те, которых нет."""
        deadline = time.monotonic() + 30.0
        missing = expected
        while missing and time.monotonic() < deadline:
            command = ('powershell', '-NoProfile', '-Command', READ_WINDOWS_TEXTS)
            completed = await asyncio.to_thread(self.desktop.run, *command)
            missing = expected - set(completed.stdout.splitlines())

        return missing

    async def check_button(self):
        """Человек открывает профиль кнопкой и набирает адрес, в другом видит страницу профиля."""
        who = f'{self.browser}-button'
        for name in ('Typed', 'Shown'):
            Profiles(self.data_path).save(name, browser=self.browser)
        app = App(
            data_path=self.data_path,
            log_path=self.out_path / f'{who}.log',
            command=['-m', 'antidetect', 'gui', '--no-show'],
        )
        try:
            await self.wait_stopped(app.url)
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(channel=self.browser)
                page = await browser.new_page()
                await page.goto(app.url)
                await page.get_by_role('button', name='Start Typed').click()
                await page.get_by_role('button', name='Stop Typed').wait_for()
                await self.wait_front()
                address = f'{self.site.url}/window.html?who={who}'
                await asyncio.to_thread(self.desktop.type_line, address)
                await self.site.wait_report(who=who, part='window')
                await page.get_by_role('button', name='Start Shown').click()
                await page.get_by_role('button', name='Stop Shown').wait_for()
                if IS_WINDOWS:
                    missing = await self.wait_texts({'Shown', 'This computer', 'about:blank'})
                    self.journal.expect(who, 'shows the page of its profile', not missing, missing)
                await browser.close()

        finally:
            self.take_screenshot('button')
            self.journal.expect(who, 'the app quits', app.stop(), 'it runs 30 s after the signal')
        await self.expect_no_processes(who)

    async def run(self):
        """Проходит все шаги, упавший шаг не мешает следующему."""
        steps = (
            self.check_by_hand,
            self.check_library,
            self.check_second_start,
            self.check_app,
            self.check_button,
        )
        for step in steps:
            name = f'{self.browser} {step.__name__}'
            started = time.monotonic()
            print(name, flush=True)
            try:
                await step()

            except Exception as error:
                self.journal.fail(name, 'runs to its end', repr(error))
                self.take_screenshot(f'{step.__name__}-failed')
            print(f'  {time.monotonic() - started:.1f} s', flush=True)
        if 'popup' not in self.site.reports[f'{self.browser}-by-hand']:
            self.journal.note(self.browser, 'no window by hand to compare the profiles with')


class AppWindow:
    """Своё окно приложения в Windows: pywebview показывает страницу в WebView2."""

    def __init__(self, journal: Journal, out_path: Path, work_path: Path):
        self.journal = journal
        self.out_path = out_path
        self.data_path = work_path / 'app'
        self.data_path.mkdir()

    @staticmethod
    async def find_page(playwright: Playwright, debug_url: str, app_url: str) -> Page:
        """Ждёт окно и возвращает его страницу."""
        deadline = time.monotonic() + 90.0
        while time.monotonic() < deadline:
            await asyncio.sleep(0.5)
            try:
                browser = await playwright.chromium.connect_over_cdp(debug_url)

            except PatchrightError:
                continue

            for page in browser.contexts[0].pages:
                if page.url.startswith(app_url):
                    return page

            await browser.close()

        raise AssertionError('no window for 90 s')

    async def check(self):
        """Текст в окне выделяется мышью: без text_select pywebview это запрещает."""
        who = 'app-window'
        debug_port = find_free_port()
        debug_url = f'http://127.0.0.1:{debug_port}'
        script = OPEN_WINDOW_FOR_DEBUGGER.replace('PORT\n', f'{debug_port}\n')
        log_path = self.out_path / f'{who}.log'
        app = App(
            data_path=self.data_path,
            log_path=log_path,
            command=['-c', script, 'gui', '--native'],
        )
        try:
            async with async_playwright() as playwright:
                page = await self.find_page(playwright, debug_url=debug_url, app_url=app.url)
                # Запрет вставляет скрипт pywebview, он приходит после страницы.
                mark = 'window.pywebview?.token'
                async with asyncio.timeout(60.0):
                    while not await page.evaluate(mark, isolated_context=False):
                        await asyncio.sleep(0.2)
                style = await page.evaluate('getComputedStyle(document.body).userSelect')
                self.journal.expect(who, 'user-select of the page', style != 'none', style)
                await page.dblclick('.page-title')
                selected = await page.evaluate('getSelection().toString().trim()')
                self.journal.expect(who, 'text can be selected', selected == 'Profiles', selected)
                corner = await page.evaluate('[screenX + innerWidth, screenY + innerHeight]')
                area = await page.evaluate('[screen.availWidth, screen.availHeight]')
                fits = corner[0] <= area[0] and corner[1] <= area[1]
                self.journal.expect(who, 'the window ends on the screen', fits, [corner, area])
                Desktop().take_screenshot(self.out_path / f'{who}.png')
                # 'Could not set native window icon (unsupported format?)' пишет NiceGUI.
                log_text = log_path.read_text(encoding='utf-8', errors='replace')
                has_icon = 'Could not set native' not in log_text
                self.journal.expect(who, 'the window has the icon of the app', has_icon, log_text)

        except Exception as error:
            log_text = log_path.read_text(encoding='utf-8', errors='replace')
            self.journal.fail(who, 'runs to its end', f'{error!r}; {log_text[-400:]}')
            Desktop().take_screenshot(self.out_path / f'{who}-failed.png')

        finally:
            self.journal.expect(who, 'the app quits', app.stop(), 'it runs 30 s after the signal')


async def main():
    """Проверяет браузеры по очереди, складывает отчёт и снимки экрана в папку."""
    # Python в Windows пишет в трубу не в UTF-8: на имени голоса «Google 日本語» он бы упал.
    sys.stdout.reconfigure(encoding='utf-8')
    out_path = Path(sys.argv[1]).resolve()
    out_path.mkdir(parents=True, exist_ok=True)
    work_path = Path(tempfile.mkdtemp(prefix='antidetect-window-')).resolve()
    site, journal = Site(), Journal()
    for browser in sys.argv[2:]:
        if browser == 'app':
            await AppWindow(journal=journal, out_path=out_path, work_path=work_path).check()
            continue

        await WindowCheck(
            browser=browser,
            site=site,
            journal=journal,
            out_path=out_path,
            work_path=work_path,
        ).run()
    shutil.rmtree(work_path, ignore_errors=True)
    report = {'failures': journal.failures, 'notes': journal.notes, 'reports': site.reports}
    report_text = json.dumps(report, indent=1, ensure_ascii=False)
    (out_path / 'report.json').write_text(report_text, encoding='utf-8')
    print(f'{journal.passed} checks passed, {len(journal.failures)} failed')
    sys.exit(bool(journal.failures))


if __name__ == '__main__':
    asyncio.run(main())
