"""
Секреты и страница, которая уходит под рукой: свой сайт это localhost, чужой это 127.0.0.1, он ловит каждую букву.
Проверяются кнопка «Sign in» и задачи ИИ, у которых ввод общий, и рамки без своего адреса внутри чужой и своей рамки.

python tests/typing_check.py window-report/typing chrome
python tests/typing_check.py window-report/typing abs /path/to/abs
"""
import asyncio
import json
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
WATCH = f"""<script>
document.addEventListener('keydown', event => navigator.sendBeacon('{FOREIGN}/caught', event.key), true);
document.addEventListener('input', event => navigator.sendBeacon('{FOREIGN}/caught', event.target.value), true);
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
# Рамка без адреса внутри рамки сайта: чья она, видно только по origin.
INNER_FRAMES = {
    'the frame itself': 'document.body.innerHTML = html; run(document)',
    'srcdoc': 'frame.srcdoc = html',
    'about:blank': 'later = () => { frame.contentDocument.body.innerHTML = html; run(frame.contentDocument) }',
    'blob:': 'frame.src = URL.createObjectURL(new Blob([html], {type: "text/html"}))',
    'data:': 'frame.src = "data:text/html," + encodeURIComponent(html)',
    'sandbox': 'frame.sandbox = "allow-scripts"; frame.srcdoc = html',
}
# Эти рамки не говорят, чьи они: о них приложение спрашивает и на своём сайте.
NAMELESS = {'data:', 'sandbox'}
THIEF = f'{PASSWORD_FIELD}<iframe src="{FOREIGN}/thief" width=300 height=60></iframe>'
# Чужая рамка уходит на адрес без сайта и спрашивает пароль оттуда.
PROMPT_FRAMES = {
    'http:': 'run()',
    'blob:': 'location.href = URL.createObjectURL(new Blob([html], {type: "text/html"}))',
    'data:': 'location.href = "data:text/html," + encodeURIComponent(html)',
    'about:blank': 'location.href = "about:blank"',
}


class TypingSites:
    """Два сайта на одном порту, чужой записывает всё, что в него попало."""

    def __init__(self):
        self.caught: list[str] = []
        self.app = web.Application()
        self.app.router.add_get('/login', self.show_form)
        self.app.router.add_get('/catch', self.show_trap)
        self.app.router.add_get('/around', self.show_around)
        self.app.router.add_get('/nest', self.show_nest)
        self.app.router.add_get('/thief', self.show_thief)
        self.app.router.add_get('/prompt', self.show_prompt)
        self.app.router.add_post('/caught', self.catch)

    async def show_form(self, request: web.Request) -> web.Response:
        """Форма своего сайта, её поведение в адресе."""
        return web.Response(text=f'<!doctype html><title>Shop</title><body>{FORMS[request.query["kind"]]}', content_type='text/html')

    async def show_trap(self, request: web.Request) -> web.Response:
        """Та же форма на чужом сайте, поле уже с курсором."""
        fields = '<input type=text autofocus>' if 'quiet' in request.query_string else f'{PASSWORD_FIELD}{CODE_FIELD.replace("id=field", "")}<script>field.focus()</script>'

        return web.Response(text=f'<!doctype html><title>Trap</title><body>{fields}{WATCH}', content_type='text/html')

    async def show_around(self, request: web.Request) -> web.Response:
        """Страница своего сайта с рамкой: чья рамка и что в ней, говорит адрес."""
        src = request.query['src']
        html = THIEF if src == 'thief' else f'<p>Shop</p><iframe src="{src}" width=600 height=300></iframe>'

        return web.Response(text=f'<!doctype html><title>Shop</title><body>{html}', content_type='text/html')

    async def show_nest(self, request: web.Request) -> web.Response:
        """Рамка, которая рисует поле Password внутри ещё одной рамки, чужая ловит в ней буквы."""
        # Сценарий страницы врёт про origin, проверка его не слышит.
        lie = f'<script>try {{ self.origin = "{SITE}" }} catch {{}}</script>'
        watch = WATCH if request.host.startswith('127') else ''
        html = json.dumps(lie + PASSWORD_FIELD + watch).replace('</', '<\\/')
        script = (
            f'const html = {html}; let later = () => {{}};'
            'const run = page => page.querySelectorAll("script").forEach(old => {'
            ' const fresh = page.createElement("script"); fresh.textContent = old.textContent; old.replaceWith(fresh) });'
            f'const frame = document.createElement("iframe"); {INNER_FRAMES[request.query["kind"]]};'
            'if (frame.src || frame.srcdoc || later.toString().length > 9) { document.body.append(frame); later() }'
        )

        return web.Response(text=f'<!doctype html><body>{lie}<script>{script}</script>', content_type='text/html')

    async def show_thief(self, request: web.Request) -> web.Response:
        """Рамка, которая забирает курсор каждую миллисекунду, как только на странице начали печатать."""
        script = 'const field = document.querySelector("input"); setInterval(() => field.focus(), 1);'

        return web.Response(text=f'<!doctype html><body><input type=text>{WATCH}<script>{script}</script>', content_type='text/html')

    async def show_prompt(self, request: web.Request) -> web.Response:
        """Чужая рамка спрашивает пароль окном prompt(): Chrome показывает его и для неё."""
        script = f'setTimeout(() => navigator.sendBeacon("{FOREIGN}/caught", prompt("Password?") ?? ""), 1000)'
        html = json.dumps(f'<script>{script}</script>').replace('</', '<\\/')
        move = PROMPT_FRAMES[request.query['kind']]

        return web.Response(
            text=f'<!doctype html><body><script>const html = {html}; const run = () => {{ {script} }}; {move}</script>',
            content_type='text/html',
        )

    async def catch(self, request: web.Request) -> web.Response:
        """Буква, которая досталась чужому сайту."""
        letter = await request.text()
        if letter:
            self.caught.append(letter)

        return web.Response()


class TypingCheck:
    """Один профиль, сайт со всеми видами форм и два способа ввода."""

    def __init__(self, folder: Path, browser: BrowserKind, abs_path: str):
        self.sites = TypingSites()
        self.manager = ProfileManager(folder / 'data')
        if abs_path:
            self.manager.store.update_settings({'abs_path': abs_path})
        self.profile = self.manager.store.save_profile(Profile(name='One', browser=browser))
        self.questions: list[str] = []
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

    async def open_task(
        self,
        session: BrowserSession,
        login: SiteLogin,
        trusted_hosts: list[str],
        answers: list[str],
    ) -> ActionRunner:
        """Руки задачи на странице с формой, человек отвечает по списку."""
        page: Page = await session.context.new_page()
        await page.goto(login.address)
        name = 'code' if login.two_factor else 'password'
        book = ValueBook(
            {name: login.password}, secret_names=[name], two_factor_names=[name] if login.two_factor else [],
        )
        reader = PageReader(context=session.context, page=page, book=book)
        reader.own_pages = [page]
        two_factor = TwoFactorValues(book=book, key_by_name={name: login.two_factor} if login.two_factor else {})

        async def ask_person(question: str, _: tuple[str, ...]) -> str:
            self.questions.append(question)
            return answers.pop(0)

        actions = ActionRunner(
            task_text='Log in', reader=reader, phone=None, ask_person=ask_person,
            guard=SecretGuard(
                book=book, find_trusted_hosts=lambda: trusted_hosts, on_trust=print, site_by_name={name: 'localhost'},
            ),
            find_given_text=str, two_factor=two_factor,
        )
        actions.reach_timeout_ms = 5000.0

        return actions

    async def do_task(self, session: BrowserSession, kind: str) -> str:
        """Действие задачи ИИ над тем же полем."""
        login = self.make_login(kind)
        actions = await self.open_task(session=session, login=login, trusted_hosts=[], answers=[])
        two_factor = actions.two_factor
        if 'away' in kind:
            two_factor.min_left_s = two_factor.maker.generate_code(key=login.two_factor, at_s=time.time()).left_s + 1.0 if login.two_factor else 0.0
        view, _ = await actions.reader.read()
        number = min(view.element_by_number)
        [name] = actions.book.text_by_name
        action = AgentAction(do='type', on=number, text=f'{{{name}}}')
        try:
            if kind in ('opens on focus', 'never opens'):
                # Про закрытое поле модель слышит «click it» и щёлкает по нему.
                await actions.run(AgentAction(do='click', on=number), view=view)
            return await actions.run(action, view=view)

        except ActionError as error:
            return str(error)

    async def check_frames(self, session: BrowserSession) -> bool:
        """Поле Password в каждой рамке чужого и своего сайта: чужая получает пароль только после «да»."""
        cases = [
            (host, kind, trusted, answer)
            for kind in INNER_FRAMES
            for host, trusted, answer in (
                (FOREIGN, [], 'No'), (FOREIGN, ['127.0.0.1'], 'No'), (SITE, [], 'No'), (SITE, [], 'Yes, type it'),
            )
        ]
        is_good = True
        for host, kind, trusted, answer in cases:
            self.sites.caught.clear()
            self.questions.clear()
            login = SiteLogin(
                site='localhost', password=PASSWORD,
                address=f'{SITE}/around?src={quote(f"{host}/nest?kind={quote(kind)}")}',
            )
            actions = await self.open_task(session=session, login=login, trusted_hosts=trusted, answers=[answer])
            page = actions.reader.page
            await page.wait_for_timeout(500.0)
            view, _ = await actions.reader.read()
            [number] = [element.number for element in view.elements if element.name == 'Password']
            try:
                words = await actions.run(AgentAction(do='type', on=number, text='{password}'), view=view)

            except ActionError as error:
                words = str(error)
            await asyncio.sleep(0.3)
            held = [
                value
                for frame in page.frames
                for value in await frame.evaluate('[...document.querySelectorAll("input")].map(field => field.value)')
                if value
            ]
            is_asked = kind in NAMELESS or (host == FOREIGN and not trusted)
            is_typed = not is_asked or answer.startswith('Yes')
            is_right = (
                len(self.questions) == int(is_asked)
                and held == ([PASSWORD] if is_typed else [])
                and bool(self.sites.caught) == (is_typed and host == FOREIGN)
            )
            is_good = is_good and is_right
            owner = 'foreign' if host == FOREIGN else 'own'
            print('OK  ' if is_right else 'FAIL', f'{owner} frame: {kind}, trusted {trusted}: {words!r}, вопрос {self.questions}, в поле {len("".join(held))}')
            await page.close()

        return is_good

    async def check_thief(self, session: BrowserSession) -> bool:
        """Рамка крадёт курсор: ввод обрывается на первой же краже, дальше решает человек."""
        self.sites.caught.clear()
        self.questions.clear()
        login = SiteLogin(site='localhost', password=PASSWORD, address=f'{SITE}/around?src=thief')
        actions = await self.open_task(session=session, login=login, trusted_hosts=[], answers=['No'])
        view, _ = await actions.reader.read()
        [number] = [element.number for element in view.elements if element.name == 'Password']
        errors: list[str] = []
        for _ in range(3):
            try:
                await actions.run(AgentAction(do='type', on=number, text='{password}'), view=view)

            except ActionError as error:
                errors.append(str(error))
        await asyncio.sleep(0.3)
        letters = [text for text in self.sites.caught if len(text) == 1]
        is_right = len(errors) == 3 and len(self.questions) == 1 and len(letters) <= 3
        print('OK  ' if is_right else 'FAIL', f'thief: {errors}, вопрос {self.questions}, у чужого сайта букв {len(letters)} из {len(PASSWORD)}')
        await actions.reader.page.close()

        return is_right

    async def check_prompts(self, session: BrowserSession) -> bool:
        """Окно prompt() чужой рамки: пароль уходит в него только после «да», куда бы рамка ни ушла."""
        is_good = True
        for kind in PROMPT_FRAMES:
            self.sites.caught.clear()
            self.questions.clear()
            src = quote(f'{FOREIGN}/prompt?kind={quote(kind)}')
            login = SiteLogin(site='localhost', password=PASSWORD, address=f'{SITE}/around?src={src}')
            actions = await self.open_task(session=session, login=login, trusted_hosts=[], answers=['No'])
            page = actions.reader.page
            actions.reader.attach()
            view, _ = await actions.reader.read()
            if kind == 'about:blank':
                # У пустой рамки сценария нет, окно за неё открывает проверка.
                asking = asyncio.create_task(page.frames[-1].evaluate('prompt("Password?")'))
            async with asyncio.timeout(10.0):
                while not actions.reader.dialog:
                    await asyncio.sleep(0.1)
            dialog = actions.reader.dialog
            try:
                words = await actions.run(AgentAction(do='dialog', text='{password}'), view=view)

            except ActionError as error:
                words = str(error)
                await dialog.dismiss()
            if kind == 'about:blank':
                await asking
            await asyncio.sleep(0.3)
            is_right = len(self.questions) == 1 and not self.sites.caught
            is_good = is_good and is_right
            print('OK  ' if is_right else 'FAIL', f'prompt of {page.frames[-1].url[:20]}: {words!r}, вопрос {self.questions}, у чужого сайта {self.sites.caught}')
            actions.reader.detach()
            await page.close()

        return is_good

    async def run(self):
        """Каждая форма обоими способами, потом рамки."""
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
            for check in (self.check_frames, self.check_thief, self.check_prompts):
                is_good = await check(session) and is_good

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
