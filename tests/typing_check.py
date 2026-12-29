"""
Секреты и страница, которая уходит под рукой: свой сайт это localhost, чужой это 127.0.0.1, он ловит каждую букву.
Проверяются кнопка «Sign in» и задачи ИИ, у которых ввод общий.

python tests/typing_check.py window-report/typing chrome
python tests/typing_check.py window-report/typing abs /path/to/abs
"""
import asyncio
import shutil
import sys
import time
from pathlib import Path
from urllib.parse import quote

from aiohttp import web
from loguru import logger
from patchright.async_api import Page

from antidetect.ai.actions import ActionError, ActionRunner
from antidetect.ai.page_reader import PageReader
from antidetect.ai.secret_guard import SecretGuard
from antidetect.ai.structures import AgentAction
from antidetect.ai.two_factor_values import TwoFactorValues
from antidetect.ai.value_book import ValueBook
from antidetect.launcher import BrowserSession
from antidetect.manager import ProfileManager
from antidetect.sign_in import SignIn, SignInError
from antidetect.structures import BrowserKind, Profile, SiteLogin
from antidetect.two_factor import TwoFactorMaker
from antidetect.vault_keys import ComputerKeys, KeyFile

PORT = 8286
SITE = f'http://localhost:{PORT}'
FOREIGN = f'http://127.0.0.1:{PORT}'
PASSWORD = 'S3cret-violet-"quoted"-and-long'
KEY = 'JBSWY3DPEHPK3PXP'
PASSWORD_FIELD = '<input id=field type=password aria-label=Password>'
CODE_FIELD = '<input id=field autocomplete=one-time-code inputmode=numeric maxlength=6 aria-label=Code>'
LEAVE = f'location.href = "{FOREIGN}/catch"'
WATCH = """<script>
document.addEventListener('keydown', event => navigator.sendBeacon('/caught', event.key), true);
document.addEventListener('input', event => navigator.sendBeacon('/caught', event.target.value), true);
</script>"""
FRAME = f'<iframe id=frame src="{FOREIGN}/catch?quiet" width=300 height=60></iframe>'
FORMS = {
    # Поле закрыто, пока сайт «проверяет браузер», и страница уходит раньше, чем оно откроется.
    'locked, then away': f'{PASSWORD_FIELD}<script>field.disabled = true; setTimeout(() => {{ {LEAVE} }}, 2500)</script>',
    'code, then away': f'{CODE_FIELD}<script>setTimeout(() => {{ {LEAVE} }}, 1500)</script>',
    'away in the middle': f'{PASSWORD_FIELD}<script>field.oninput = () => {{ if (field.value.length === 6) {LEAVE} }}</script>',
    'frame takes the focus': (
        f'{PASSWORD_FIELD}{FRAME}<script>field.oninput = () => {{'
        ' if (field.value.length === 6) frame.contentWindow.focus() }</script>'
    ),
    'never opens': f'{PASSWORD_FIELD}<script>field.readOnly = true</script>',
    'opens on focus': f'{PASSWORD_FIELD}<script>field.readOnly = true; field.onfocus = () => {{ field.readOnly = false }}</script>',
    'field for each digit': (
        ''.join(f'<input class=digit maxlength=1 inputmode=numeric autocomplete=one-time-code aria-label="Digit {number}">' for number in range(1, 7))
        + '<script>const digits = [...document.querySelectorAll(".digit")];'
        'digits.forEach((digit, index) => digit.oninput = () => digits[index + 1]?.focus())</script>'
    ),
}
TYPED = {'opens on focus', 'field for each digit'}


class TypingSites:
    """Два сайта на одном порту, чужой записывает всё, что в него попало."""

    def __init__(self):
        self.caught: list[str] = []
        self.app = web.Application()
        self.app.router.add_get('/login', self.show_form)
        self.app.router.add_get('/catch', self.show_trap)
        self.app.router.add_post('/caught', self.catch)

    async def show_form(self, request: web.Request) -> web.Response:
        """Форма своего сайта, её поведение в адресе."""
        return web.Response(text=f'<!doctype html><title>Shop</title><body>{FORMS[request.query["kind"]]}', content_type='text/html')

    async def show_trap(self, request: web.Request) -> web.Response:
        """Та же форма на чужом сайте, поле уже с курсором."""
        fields = '<input type=text autofocus>' if 'quiet' in request.query_string else f'{PASSWORD_FIELD}{CODE_FIELD.replace("id=field", "")}<script>field.focus()</script>'

        return web.Response(text=f'<!doctype html><title>Trap</title><body>{fields}{WATCH}', content_type='text/html')

    async def catch(self, request: web.Request) -> web.Response:
        """Буква, которая досталась чужому сайту."""
        self.caught.append(await request.text())

        return web.Response()


class TypingCheck:
    """Один профиль, сайт со всеми видами форм и два способа ввода."""

    def __init__(self, folder: Path, browser: BrowserKind, abs_path: str):
        self.sites = TypingSites()
        self.manager = ProfileManager(folder / 'data')
        if abs_path:
            self.manager.store.update_settings({'abs_path': abs_path})
        self.profile = self.manager.store.save_profile(Profile(name='One', browser=browser))
        self.log: list[str] = []
        logger.enable('antidetect')
        logger.add(self.log.append, level='TRACE', format='{message} {extra}')

    def make_login(self, kind: str) -> SiteLogin:
        """Аккаунт только с тем, что просит форма."""
        is_code = 'ode' in kind or 'digit' in kind

        return SiteLogin(
            site='localhost', address=f'{SITE}/login?kind={quote(kind)}',
            password='' if is_code else PASSWORD, two_factor=TwoFactorMaker().parse_key(KEY) if is_code else None,
        )

    async def sign_in(self, session: BrowserSession, kind: str) -> str:
        """Кнопка «Sign in»."""
        login = self.make_login(kind)
        self.manager.logins.save_login(login)
        sign_in = SignIn(session=session, book=self.manager.logins, login=login)
        sign_in.field_wait_s, sign_in.answer_wait_s = 5.0, 1.0
        # Код кончается скоро, рука ждёт следующий, а страница тем временем уходит.
        sign_in.code_left_s = 31.0 if 'away' in kind else 0.0
        try:
            end = await sign_in.run()

        except SignInError as error:
            return str(error)

        return f'typed: {[part.value for part in end.typed]}'

    async def do_task(self, session: BrowserSession, kind: str) -> str:
        """Действие задачи ИИ над тем же полем."""
        login = self.make_login(kind)
        page: Page = await session.context.new_page()
        await page.goto(login.address)
        name = 'code' if login.two_factor else 'password'
        book = ValueBook(
            {name: login.password}, secret_names=[name], two_factor_names=[name] if login.two_factor else [],
        )
        reader = PageReader(context=session.context, page=page, book=book)
        reader.own_pages = [page]
        two_factor = TwoFactorValues(book=book, key_by_name={name: login.two_factor} if login.two_factor else {})
        if 'away' in kind:
            two_factor.min_left_s = two_factor.maker.generate_code(key=login.two_factor, at_s=time.time()).left_s + 1.0 if login.two_factor else 0.0
        actions = ActionRunner(
            task_text='Log in', reader=reader, phone=None, ask_person=None,
            guard=SecretGuard(book=book, find_trusted_hosts=list, on_trust=print, site_by_name={name: 'localhost'}),
            find_given_text=str, two_factor=two_factor,
        )
        actions.reach_timeout_ms = 5000.0
        view, _ = await reader.read()
        number = min(view.element_by_number)
        action = AgentAction(do='type', on=number, text=f'{{{name}}}')
        try:
            if kind in ('opens on focus', 'never opens'):
                # Про закрытое поле модель слышит «click it» и щёлкает по нему.
                await actions.run(AgentAction(do='click', on=number), view=view)
            return await actions.run(action, view=view)

        except ActionError as error:
            return str(error)

    async def run(self):
        """Каждая форма обоими способами."""
        runner = web.AppRunner(self.sites.app)
        await runner.setup()
        await web.TCPSite(runner, '127.0.0.1', PORT).start()
        session = await self.manager.start(self.profile.profile_id, headless=True)
        is_good = True
        try:
            for kind in FORMS:
                for way in (self.sign_in, self.do_task):
                    self.sites.caught.clear()
                    words = await way(session=session, kind=kind)
                    page = session.context.pages[-1]
                    await asyncio.sleep(0.7)
                    held = await page.evaluate('[...document.querySelectorAll("input")].map(field => field.value).join("")')
                    is_typed = held == PASSWORD or (len(held) == 6 and held.isdigit())
                    is_right = not self.sites.caught and is_typed is (kind in TYPED) and PASSWORD[:8] not in words
                    is_good = is_good and is_right
                    print('OK  ' if is_right else 'FAIL', f'{way.__name__}: {kind}: {words!r}, у чужого сайта {self.sites.caught}, в поле {len(held)}')
                    await page.close()

        finally:
            await self.manager.stop_all()
            await runner.cleanup()
        kept = ''.join([*self.log, *(path.read_text(errors='replace') for path in self.manager.store.data_path.rglob('history.jsonl'))])
        assert PASSWORD[:8] not in kept, 'пароль в журнале'
        assert is_good
        print('Ни буквы на чужом сайте, в журнале и в сообщениях')


if __name__ == '__main__':
    ComputerKeys._list_holders = lambda keys: [KeyFile(keys.folder)]
    folder = Path(sys.argv[1]).resolve()
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    asyncio.run(TypingCheck(folder=folder, browser=BrowserKind(sys.argv[2]), abs_path=''.join(sys.argv[3:])).run())
