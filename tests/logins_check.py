"""
Общие доступы в настоящем браузере: сайт на этом компьютере проверяет пасскей, пароль и код сам. Пасскей создан в
одном профиле и входит в другом, потом в другой папке данных, а «Sign in» проходит форму по шагам.

python tests/logins_check.py window-report/logins chrome
python tests/logins_check.py window-report/logins abs /path/to/abs

С путём к ABS переключатель пасскеев никто не трогает: он включён сам, и сайт не замечает ничего.
"""
import asyncio
import shutil
import sys
from pathlib import Path

from aiohttp import web
from patchright.async_api import BrowserContext, Page

from antidetect.launcher import BrowserSession
from antidetect.manager import ProfileManager
from antidetect.profile_export import ProfileExport
from antidetect.profile_import import ProfileImport
from antidetect.profile_parts import TransferProgress
from antidetect.sign_in import SignIn
from antidetect.structures import BrowserKind, Profile, SiteLogin, TypedPart
from antidetect.two_factor import TwoFactorMaker
from antidetect.vault_keys import ComputerKeys, KeyFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.passkey_site import SiteAccount, SiteServer

PORT = 8286
ACCOUNT = SiteAccount(user='ann@mail.example', password='Kq7-violet', secret='JBSWY3DPEHPK3PXP')
FILE_PASSWORD = 'correct horse'
ABILITIES_JS = """async () => ({
  platform: await PublicKeyCredential.isUserVerifyingPlatformAuthenticatorAvailable(),
  conditional: await PublicKeyCredential.isConditionalMediationAvailable(),
  conditionalGet: (await PublicKeyCredential.getClientCapabilities()).conditionalGet,
})"""


class LoginsCheck:
    """Человек с двумя профилями и одним сайтом."""

    def __init__(self, folder: Path, browser: BrowserKind, abs_path: str = ''):
        self.folder: Path = folder
        self.abs_path: str = abs_path
        self.browser: BrowserKind = browser
        self.server: SiteServer = SiteServer(port=PORT, account=ACCOUNT)
        self.manager: ProfileManager = self.make_manager('one')

    def make_manager(self, name: str) -> ProfileManager:
        """Приложение со своей папкой данных."""
        manager = ProfileManager(self.folder / name)
        manager.store.update_settings({'abs_path': self.abs_path} if self.abs_path else {'has_passkeys': True})

        return manager

    @staticmethod
    async def start(manager: ProfileManager, name: str) -> tuple[BrowserSession, Page]:
        """Профиль без окна с открытым сайтом, вопросы о пасскеях он показывает, как в окне."""
        profile = manager.store.get_profile(name)
        session = await manager.start(profile.profile_id, headless=True)
        session.plan = session.plan._replace(headless=False)
        assert manager.passkeys.is_attached(session), 'расширение не встало'
        page = await session.context.new_page()
        await page.goto(f'http://localhost:{PORT}/')

        return session, page

    @staticmethod
    async def find_question(context: BrowserContext) -> Page:
        """Окно приложения с вопросом о пасскее."""
        async with asyncio.timeout(60):
            while True:
                for page in context.pages:
                    if page.url.startswith('chrome-extension://') and await page.title():
                        return page

                await asyncio.sleep(0.1)

    async def press(self, page: Page, action: str, button: str, picture: str = '') -> str:
        """Нажимает кнопку сайта, отвечает на вопрос приложения и ждёт слово сервера."""
        await page.locator('#answer').evaluate('element => { element.textContent = ""; }', isolated_context=False)
        await page.locator('#create' if action == 'create' else '#enter').click()
        question = await self.find_question(page.context)
        if picture:
            await question.screenshot(path=self.folder / f'{picture}.png')
        await question.locator(button).click()
        while not question.is_closed():
            await asyncio.sleep(0.05)
        await page.locator('#answer', has_text='{').wait_for()

        return await page.locator('#answer').text_content()

    async def check_passkeys(self):
        """Пасскей профиля One входит в профиле Two, отказ сайту ничего не даёт."""
        for name in ('One', 'Two'):
            self.manager.store.save_profile(Profile(name=name, browser=self.browser))
        _, first_page = await self.start(self.manager, 'One')
        _, second_page = await self.start(self.manager, 'Two')
        abilities = await first_page.evaluate(ABILITIES_JS, isolated_context=False)
        print('Сайт видит:', abilities)
        assert abilities['conditional'] is bool(self.abs_path), 'сайт видит не то, чего ждали'
        await first_page.locator('#email').fill(ACCOUNT.user)
        created = await self.press(first_page, action='create', button='#confirm', picture='create')
        assert f'"created":"{ACCOUNT.user}"' in created, created
        known = await self.press(first_page, action='create', button='#confirm')
        assert 'InvalidStateError' in known, known
        refused = await self.press(second_page, action='get', button='#cancel')
        assert 'NotAllowedError' in refused, refused
        signed = await self.press(second_page, action='get', button='#accounts button', picture='pick')
        assert f'"signed_in":"{ACCOUNT.user}"' in signed, signed
        [login] = self.manager.logins.list_logins()
        assert len(login.used_at_by_profile) == 2
        print('Пасскей профиля One вошёл в профиле Two')

    async def check_sign_in(self):
        """«Sign in» сам проходит логин, пароль и код, сервер принимает всё с первого раза."""
        [login] = self.manager.logins.list_logins()
        self.manager.logins.save_login(login.model_copy(update={
            'address': f'http://localhost:{PORT}/login',
            'password': ACCOUNT.password,
            'two_factor': TwoFactorMaker().parse_key(ACCOUNT.secret),
        }))
        profile = self.manager.store.get_profile('Two')
        session = self.manager.get_session(profile.profile_id)
        login = self.manager.logins.get_login(login.login_id)
        end = await SignIn(session=session, book=self.manager.logins, login=login).run()
        page = session.context.pages[-1]
        await page.screenshot(path=self.folder / 'signed-in.png')
        assert end == ([TypedPart.LOGIN, TypedPart.PASSWORD, TypedPart.CODE], None), end
        assert await page.locator('h1').text_content() == f'Welcome, {ACCOUNT.user}'
        assert not self.server.refused, self.server.refused
        print('Кнопка Sign in ввела логин, пароль и код')

    async def check_moved_profile(self):
        """Профиль уехал файлом на другой компьютер: пасскей и пароль с ним."""
        path = self.folder / 'moved.absprofiles'
        profile = self.manager.store.get_profile('One')
        await ProfileExport(self.manager).export(
            profile_ids=[profile.profile_id], path=path, password=FILE_PASSWORD, progress=TransferProgress(),
        )
        manager = self.make_manager('moved')
        await ProfileImport(manager).take(path=path, password=FILE_PASSWORD, progress=TransferProgress())
        await self.check_other_folder(manager, login=manager.logins.list_logins()[0])
        print('Пасскей вошёл из файла с профилем')

    async def check_moved_folder(self):
        """Скопирована вся папка доступов: без ключа этого компьютера её открывает запасной пароль."""
        self.manager.logins.vault.set_password(FILE_PASSWORD)
        manager = self.make_manager('copied')
        vault, copied_vault = self.manager.logins.vault, manager.logins.vault
        copied_vault.folder.mkdir()
        shutil.copyfile(vault.path, copied_vault.path)
        assert copied_vault.determine_state().has_password
        assert copied_vault.determine_state().problem
        copied_vault.unlock(FILE_PASSWORD)
        manager.store.save_profile(Profile(name='One', browser=self.browser))
        await self.check_other_folder(manager, login=manager.logins.list_logins()[0])
        print('Пасскей вошёл из скопированной папки')

    async def check_other_folder(self, manager: ProfileManager, login: SiteLogin):
        """Тот же сайт пускает тем же пасскеем из другой папки данных."""
        assert login.password == ACCOUNT.password
        try:
            _, page = await self.start(manager, 'One')
            signed = await self.press(page, action='get', button='#accounts button')
            assert f'"signed_in":"{ACCOUNT.user}"' in signed, signed

        finally:
            await manager.stop_all()

    async def run(self):
        """Все шаги по порядку."""
        runner = web.AppRunner(self.server.app)
        await runner.setup()
        await web.TCPSite(runner, '127.0.0.1', PORT).start()
        try:
            await self.check_passkeys()
            await self.check_sign_in()
            await self.manager.stop_all()
            await self.check_moved_profile()
            await self.check_moved_folder()

        finally:
            await self.manager.stop_all()
            await runner.cleanup()


if __name__ == '__main__':
    # Проверка кладёт ключ в файл рядом с доступами и не трогает связку ключей этого компьютера.
    ComputerKeys._list_holders = lambda keys: [KeyFile(keys.folder)]
    folder = Path(sys.argv[1]).resolve()
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    check = LoginsCheck(folder=folder, browser=BrowserKind(sys.argv[2]), abs_path=''.join(sys.argv[3:]))
    asyncio.run(check.run())
