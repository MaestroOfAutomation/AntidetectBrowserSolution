"""
Задача AI automation в приложении: модель и магазин поддельные, оба на этом компьютере. Два новых
профиля с окнами входят в магазин каждый своей строкой списка и отправляют файл.

python tests/tasks_check.py window-report/tasks chrome
"""
import asyncio
import csv
import json
import re
import shutil
import sys
import tempfile
import threading
import time
import urllib.request
from collections.abc import Callable
from email import message_from_bytes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from patchright.async_api import Page, async_playwright
from PIL import Image
from window_check import App, Desktop, Journal

# По этому адресу приложение находит Ollama на компьютере.
MODEL_PORT = 11434
SHOP_URL = f'http://127.0.0.1:{MODEL_PORT}/shop'
PROMPT = (
    f'Open {SHOP_URL}, log in with {{email}} and {{mail password}}, send {{photo}} and tell the '
    'order number'
)
PASSWORD_BY_EMAIL = {'ann@mail.example': 'first-1', 'bob@mail.example': 'second-2'}
ORDER_BY_EMAIL = {'ann@mail.example': 'A-101', 'bob@mail.example': 'A-102'}
SHOP_COLOR = (255, 204, 0)
SHOP_HEAD = f'<!doctype html><title>Shop</title><body style="background: rgb{SHOP_COLOR}">'
LOGIN_PAGE = f"""{SHOP_HEAD}
<h1>Log in</h1>
<form method="post" enctype="multipart/form-data">
    <input name="email" aria-label="Email">
    <input name="password" type="password" aria-label="Password">
    <input name="photo" type="file" aria-label="Photo">
    <button>Log in</button>
</form>
"""
BROWSER_TITLES = {'chrome': 'Google Chrome', 'chromium': 'Chromium'}


class Computer(ThreadingHTTPServer):
    """Модель, какой её отдаёт Ollama, и магазин, куда она входит."""

    def __init__(self):
        super().__init__(('127.0.0.1', MODEL_PORT), ComputerHandler)
        self.logins: list[dict[str, bytes]] = []
        self.can_finish: threading.Event = threading.Event()
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def handle_error(self, request, client_address):
        """Молчит о соединениях, которые браузер бросил на полпути."""
        if not isinstance(sys.exception(), ConnectionError):
            super().handle_error(request, client_address)

    def answer(self, prompt: str, question: str) -> dict:
        """Отвечает как модель: по строкам страницы видно, что делать дальше."""
        if '"verdict"' in prompt:
            return {'verdict': 'success', 'reason': 'The page shows the order number'}

        if '"names"' in prompt:
            return {'names': ['order number']}

        if '"sites"' in prompt:
            return {'task': 'Log in on the first page', 'sites': {}}

        page_text = question.rpartition('THE PAGE NOW:')[2]
        controls = re.findall(r'\[(\d+)] \w+ "([^"]*)"', page_text)
        number_by_name = {name: int(number) for number, name in controls}
        if 'OK' in number_by_name:
            # Проверка в окне Connect: на картинке число, на странице две кнопки.
            return {'seen': '4827', 'actions': [{'do': 'click', 'on': number_by_name['OK']}]}

        if 'Log in' in number_by_name:
            return {
                'seen': 'A login form',
                'actions': [
                    {'do': 'type', 'on': number_by_name['Email'], 'text': '{email}'},
                    {'do': 'type', 'on': number_by_name['Password'], 'text': '{mail password}'},
                    {'do': 'upload', 'on': number_by_name['Photo'], 'text': '{photo}'},
                    {'do': 'click', 'on': number_by_name['Log in']},
                ],
            }

        order = re.search(r'A-\d+', page_text)
        if not order:
            return {'seen': 'An empty tab', 'actions': [{'do': 'open', 'text': SHOP_URL}]}

        # Второй профиль может печатать на 10 секунд дольше, а шесть одинаковых пауз кончают прогон.
        self.can_finish.wait(timeout=60.0)
        action = {'do': 'done', 'text': 'Logged in', 'values': {'order number': order[0]}}

        return {'seen': f'The order {order[0]}', 'actions': [action]}


class ComputerHandler(BaseHTTPRequestHandler):
    """Адреса модели и магазина."""

    def reply(self, text: str, content_type: str):
        """Отдаёт ответ."""
        self.send_response(200)
        self.send_header('Content-Type', f'{content_type}; charset=utf-8')
        self.end_headers()
        self.wfile.write(text.encode())

    def do_GET(self):
        if self.path == '/v1/models':
            self.reply(json.dumps({'data': [{'id': 'demo'}]}), content_type='application/json')
        else:
            self.reply(LOGIN_PAGE, content_type='text/html')

    def do_POST(self):
        body = self.rfile.read(int(self.headers['Content-Length']))
        if self.path == '/shop':
            head = f'Content-Type: {self.headers["Content-Type"]}\r\n\r\n'
            parts = message_from_bytes(head.encode() + body).get_payload()
            login = {
                part.get_param('name', header='Content-Disposition'): part.get_payload(decode=True)
                for part in parts
            }
            self.server.logins.append(login)
            order = ORDER_BY_EMAIL.get(login['email'].decode(), 'none')
            page = f'{SHOP_HEAD}<h1>Welcome</h1><p>Your order is {order}</p>'
            self.reply(page, content_type='text/html')
            return

        prompt, question = [message['content'] for message in json.loads(body)['messages']]
        # Вопрос со снимком приходит частями: сначала текст, потом картинка.
        if isinstance(question, list):
            question = question[0]['text']
        turn = self.server.answer(prompt=prompt, question=question)
        reply = {
            'choices': [{'message': {'content': json.dumps(turn)}}],
            'usage': {'prompt_tokens': 1000, 'completion_tokens': 50},
        }
        self.reply(json.dumps(reply), content_type='application/json')

    def log_message(self, *_):
        """Молчит: запросы видны и так."""


class TasksCheck:
    """Путь человека: подключить AI, завести список, запустить задачу, забрать итог."""

    def __init__(self, browser: str, out_path: Path, work_path: Path, journal: Journal):
        self.browser = browser
        self.out_path = out_path
        self.journal = journal
        self.computer = Computer()
        self.desktop = Desktop()
        self.data_path = work_path / 'data'
        self.data_path.mkdir()
        self.photo_path = work_path / 'my photo.png'
        Image.new('RGB', (300, 200), 'orange').save(self.photo_path)
        self.app = App(
            data_path=self.data_path,
            log_path=out_path / 'app.log',
            command=['-m', 'antidetect', 'gui', '--no-show'],
        )

    def expect(self, check: str, is_right: bool, details: object):
        """Записывает проверку."""
        self.journal.expect(self.browser, check, is_right, details)

    async def wait_until(self, what: str, is_done: Callable[[], bool], timeout_s: float = 60.0):
        """Ждёт, пока условие выполнится."""
        deadline = time.monotonic() + timeout_s
        while not is_done():
            assert time.monotonic() < deadline, f'not in {timeout_s} s: {what}'
            await asyncio.sleep(0.2)

    def find_browsers(self) -> list[str]:
        """Находит главные процессы браузеров задачи."""
        lines = self.desktop.find_processes(self.data_path / 'profiles')

        return [line for line in lines if '--type=' not in line and '--user-data-dir=' in line]

    def list_profiles(self, field_name: str) -> list[str]:
        """Спрашивает у приложения одно поле всех профилей."""
        with urllib.request.urlopen(f'{self.app.url}/api/profiles', timeout=5.0) as response:
            return [profile[field_name] for profile in json.load(response)]

    def is_closed(self) -> bool:
        """Говорит, что оба профиля закрыты: и по словам приложения, и по процессам."""
        return self.list_profiles('status') == ['stopped'] * 2 and not self.find_browsers()

    @staticmethod
    async def pick(page: Page, title: str, option: str):
        """Выбирает строку в списке формы."""
        await page.get_by_label(title, exact=True).click()
        await page.get_by_role('option', name=option, exact=True).click()

    async def connect_model(self, page: Page):
        """Подключает модель, которую приложение само находит на компьютере."""
        await page.get_by_role('button', name='Connect an AI…').click()
        dialog = page.get_by_role('dialog')
        await dialog.get_by_text('This computer', exact=True).click()
        await dialog.get_by_text('Found at').wait_for()
        await dialog.get_by_role('button', name='Check').click()
        await dialog.get_by_text('Works').wait_for()
        await dialog.get_by_role('button', name='Save').click()
        await dialog.wait_for(state='hidden')

    @staticmethod
    async def add_list(page: Page):
        """Заводит список почт с паролями."""
        await page.get_by_role('button', name='Lists', exact=True).click()
        await page.get_by_role('button', name='New list…').click()
        await page.get_by_label('Name of the list').fill('emails')
        await page.get_by_role('button', name='Create').click()
        lines = [f'{email}:{password}' for email, password in PASSWORD_BY_EMAIL.items()]
        await page.get_by_label('Lines to add').fill('\n'.join(lines))
        await page.get_by_role('button', name='Add', exact=True).click()
        await page.get_by_text('2 left').wait_for()
        await page.get_by_role('button', name='Tasks', exact=True).click()

    async def fill_form(self, page: Page):
        """Пишет задачу на первой странице и заполняет форму для двух новых профилей."""
        start_button = page.get_by_role('button', name='Start 2 runs')
        await page.get_by_label('What to do').fill(PROMPT)
        await page.get_by_role('button', name='Next', exact=True).click()
        await page.get_by_label('How many profiles').fill('2')
        await start_button.wait_for()
        for name in ('email', 'mail password'):
            await self.pick(page, title=f'Where {name} comes from', option='From a list')
            await page.get_by_label(f'List for {name}').wait_for()
            # Форма ещё полсекунды рисует поля заново, щелчок по прежним пропал бы.
            await page.wait_for_timeout(1_000)
        await page.get_by_label('Name of the profiles').fill('Shop')
        await page.get_by_role('button', name='{email}', exact=True).click()
        await page.get_by_label('photo, New 1', exact=True).fill(str(self.photo_path))
        await page.get_by_role('button', name='Put the first photo into all rows').click()
        await self.pick(page, title='Browser', option=BROWSER_TITLES[self.browser])
        await page.screenshot(path=self.out_path / 'form.png', full_page=True)

    def check_logins(self):
        """Сверяет, что прислали магазину: каждый профиль свою строку списка и весь файл."""
        logins = sorted(self.computer.logins, key=lambda login: login['email'])
        password_by_email = {
            login['email'].decode(): login['password'].decode()
            for login in logins
        }
        self.expect('each line of the list once', len(logins) == 2, len(logins))
        self.expect('own values', password_by_email == PASSWORD_BY_EMAIL, password_by_email)
        photo = self.photo_path.read_bytes()
        sizes = [len(login['photo']) for login in logins]
        self.expect('the file', all(login['photo'] == photo for login in logins), sizes)

    @staticmethod
    def measure_shop(picture_path: Path) -> float:
        """Возвращает долю снимка, которую занимает цвет магазина."""
        picture = Image.open(picture_path).convert('RGB')
        shop_size = sum(
            count
            for count, color in picture.getcolors(picture.width * picture.height)
            if all(abs(seen - right) < 10 for seen, right in zip(color, SHOP_COLOR))
        )

        return shop_size / (picture.width * picture.height)

    def check_pictures(self):
        """Проверяет, что на каждом снимке прогона магазин, а не белое или чёрное окно."""
        run_paths = sorted(path.parent for path in self.data_path.glob('ai/*/*/run.json'))
        self.expect('two runs', len(run_paths) == 2, len(run_paths))
        for run_path in run_paths:
            shares = [self.measure_shop(path) for path in sorted(run_path.glob('*.jpg'))]
            is_shop = len(shares) >= 2 and min(shares) > 0.5
            self.expect('pictures of the shop', is_shop, shares)

    async def check_results(self, page: Page):
        """Сверяет таблицу приложения, CSV, который из неё сохраняет человек, и снимки прогона."""
        order_cell = page.get_by_role('cell', name='A-102', exact=True)
        await page.get_by_role('button', name='Results', exact=True).click()
        # В таблице задачи тот же номер заказа: «Export 2…» есть только у результатов.
        export_button = page.get_by_role('button', name='Export 2…')
        await export_button.wait_for()
        await order_cell.wait_for()
        await page.screenshot(path=self.out_path / 'results.png')
        await export_button.click()
        await page.get_by_role('button', name='All fields', exact=True).click()
        async with page.expect_download() as download_info:
            await page.get_by_role('button', name='Download', exact=True).click()
        download = await download_info.value
        csv_path = self.out_path / 'ai-automation.csv'
        await download.save_as(csv_path)
        await page.get_by_role('dialog').get_by_role('button', name='Close', exact=True).click()
        with csv_path.open(encoding='utf-8-sig', newline='') as csv_file:
            rows = list(csv.DictReader(csv_file))
        order_by_email = {row['email']: row['found: order number'] for row in rows}
        self.expect('orders in the CSV', order_by_email == ORDER_BY_EMAIL, rows)
        self.expect('outcomes', [row['outcome'] for row in rows] == ['success'] * 2, rows)
        self.expect('photo', {row['photo'] for row in rows} == {str(self.photo_path)}, rows)
        browsers = [row['browser'].split()[0] for row in rows]
        self.expect('browser', browsers == [self.browser] * 2, browsers)
        await order_cell.click()
        await page.get_by_role('button', name='More actions', exact=True).click()
        await page.get_by_text('Files and pictures…').click()
        # Картинка, которую приложение не отдало, здесь бросает EncodingError.
        await page.locator('.picture-tile img').first.evaluate('(image) => image.decode()')
        await page.screenshot(path=self.out_path / 'pictures.png')

    async def check_task(self, page: Page):
        """Проходит путь человека от подключения модели до таблицы."""
        await page.get_by_text('AI automation').first.click()
        await self.connect_model(page)
        await self.add_list(page)
        await self.fill_form(page)
        await page.get_by_role('button', name='Start 2 runs').click()
        await self.wait_until('both have logged in', lambda: len(self.computer.logins) == 2)
        browsers = self.find_browsers()
        self.expect('two browsers', len(browsers) == 2, browsers)
        screen_path = self.out_path / 'windows.png'
        self.desktop.take_screenshot(screen_path)
        share = self.measure_shop(screen_path)
        self.expect('the shop on the screen', share > 0.2, share)
        self.computer.can_finish.set()
        # Приложение закрывает браузер после успеха само.
        await self.wait_until('both browsers are closed', self.is_closed)
        self.check_logins()
        names = sorted(self.list_profiles('name'))
        self.expect('emails in the names', names == [f'Shop {email}' for email in PASSWORD_BY_EMAIL], names)
        self.check_pictures()
        await self.check_results(page)

    async def run(self):
        """Проверяет задачу и то, что после выхода из приложения от неё ничего не осталось."""
        try:
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(channel=self.browser)
                page = await browser.new_page(viewport={'width': 1400, 'height': 1000})
                await self.wait_until('the app answers', self.app.is_up)
                await page.goto(self.app.url)
                try:
                    await self.check_task(page)

                except Exception:
                    await page.screenshot(path=self.out_path / 'failed-app.png', full_page=True)
                    self.desktop.take_screenshot(self.out_path / 'failed-desktop.png')
                    raise

        except Exception as error:
            self.journal.fail(self.browser, 'runs to its end', repr(error))

        finally:
            self.expect('the app quits', self.app.stop(), 'it runs 30 s after the signal')
            shutil.copytree(self.data_path / 'ai', self.out_path / 'ai', dirs_exist_ok=True)
        left = self.desktop.find_processes(self.data_path)
        self.expect('no processes left', not left, left)
        log = (self.out_path / 'app.log').read_text(encoding='utf-8')
        self.expect('no errors in the log', 'ERROR' not in log, log[-700:])


async def main():
    """Проверяет задачу и складывает снимки, журнал и таблицу в папку."""
    # Python в Windows пишет в трубу не в UTF-8.
    sys.stdout.reconfigure(encoding='utf-8')
    out_path = Path(sys.argv[1]).resolve()
    out_path.mkdir(parents=True, exist_ok=True)
    work_path = Path(tempfile.mkdtemp(prefix='antidetect-tasks-')).resolve()
    journal = Journal()
    await TasksCheck(
        browser=sys.argv[2],
        out_path=out_path,
        work_path=work_path,
        journal=journal,
    ).run()
    shutil.rmtree(work_path, ignore_errors=True)
    print(f'{journal.passed} checks passed, {len(journal.failures)} failed')
    sys.exit(bool(journal.failures))


if __name__ == '__main__':
    asyncio.run(main())
