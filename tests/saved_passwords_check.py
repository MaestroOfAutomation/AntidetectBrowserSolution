"""
Пароль, который человек сохраняет в ABS, сам появляется на странице Logins: настоящий браузер и сайт на этом компьютере.

python tests/saved_passwords_check.py window-report/passwords /path/to/abs
python tests/saved_passwords_check.py window-report/passwords /path/to/abs window

Со словом window профиль открывается с окном, и после входа на сайт проверяется, что ABS предложила сохранить пароль.
"""
import asyncio
import re
import shutil
import sys
from pathlib import Path

from aiohttp import web
from patchright.async_api import Page

from antidetect.manager import ProfileManager
from antidetect.structures import BrowserKind, Profile
from antidetect.vault_keys import ComputerKeys, KeyFile

PORT = 8287
SITE = f'http://localhost:{PORT}'
FORM = """<!doctype html><title>Shop</title><form action="/welcome" method="post">
<input name="email" type="email" autocomplete="username"><input name="password" type="password"
autocomplete="current-password"><button>Sign in</button></form>"""
SAVE_JS = """([call, ...values]) => new Promise(done => chrome.passwordsPrivate[call](...values, answer => done(
  chrome.runtime.lastError ? chrome.runtime.lastError.message : answer ?? null)))"""

DELETE_JS = '([number, place]) => { chrome.passwordsPrivate.removeCredential(number, place) }'


async def show_form(request: web.Request) -> web.Response:
    """Страница входа."""
    return web.Response(text=FORM, content_type='text/html')


async def show_welcome(request: web.Request) -> web.Response:
    """Страница после входа, без формы: так браузер понимает, что пароль подошёл."""
    return web.Response(text='<!doctype html><title>Shop</title><h1>Welcome</h1>', content_type='text/html')


async def save_password(page: Page, name: str, password: str):
    """Сохраняет пароль на странице паролей самого браузера."""
    entry = {'url': f'{SITE}/login', 'username': name, 'password': password, 'note': '', 'useAccountStore': False}
    told = await page.evaluate(SAVE_JS, ['addPassword', entry], isolated_context=False)
    assert told is None, told


async def change_password(page: Page, name: str, password: str):
    """Меняет сохранённый пароль на странице паролей самого браузера."""
    entries = await page.evaluate(SAVE_JS, ['getSavedPasswordList'], isolated_context=False)
    [entry] = [entry for entry in entries if entry['username'] == name]
    told = await page.evaluate(
        SAVE_JS,
        ['changeCredential', {**entry, 'password': password}],
        isolated_context=False,
    )
    assert told is None, told


async def delete_password(page: Page, name: str):
    """Удаляет сохранённый пароль на странице паролей самого браузера."""
    entries = await page.evaluate(SAVE_JS, ['getSavedPasswordList'], isolated_context=False)
    [entry] = [entry for entry in entries if entry['username'] == name]
    await page.evaluate(DELETE_JS, [entry['id'], entry['storedIn']], isolated_context=False)


async def wait_logins(manager: ProfileManager, accounts: list[tuple[str, str]]):
    """Ждёт, пока на странице Logins будут эти логины и пароли."""
    known: list[tuple[str, str]] = []
    for _ in range(100):
        known = [(login.login, login.password) for login in manager.logins.list_logins()]
        if known == accounts:
            return

        await asyncio.sleep(0.05)
    raise AssertionError(f'ждали {accounts}, есть {known}')


async def check_offer(page: Page):
    """Входит на сайт руками страницы и ждёт вопроса браузера о пароле."""
    await page.goto(f'{SITE}/login')
    await page.locator('[name=email]').press_sequentially('eve@mail.example', delay=20)
    await page.locator('[name=password]').press_sequentially('Kq7-violet', delay=20)
    await page.locator('button').click()
    await page.locator('h1').wait_for()
    await asyncio.sleep(2.0)
    await page.goto('chrome://histograms/PasswordBubble.DisplayDisposition')
    text = await page.locator('body').inner_text()
    found = re.search(r'PasswordBubble\.DisplayDisposition recorded (\d+) samples', text)
    assert found, f'вопроса о пароле не было: {text[:300]}'
    print('ABS предложила сохранить пароль, раз:', found[1])


async def main(folder: Path, abs_path: str, has_window: bool):
    """Проходит путь пароля от браузера до страницы Logins."""
    ComputerKeys._list_holders = lambda self: [KeyFile(self.folder)]
    application = web.Application()
    application.add_routes([web.get('/login', show_form), web.post('/welcome', show_welcome)])
    runner = web.AppRunner(application)
    await runner.setup()
    await web.TCPSite(runner, 'localhost', PORT).start()
    manager = ProfileManager(folder / 'data')
    manager.store.update_settings({'abs_path': abs_path})
    profile = manager.store.save_profile(Profile(name='One', browser=BrowserKind.ABS))
    manager.store.save_profile(Profile(name='Two', browser=BrowserKind.ABS))
    try:
        session = await manager.start(profile.profile_id, headless=not has_window)
        assert session in manager.saved_passwords.devtools_by_session, 'эта ABS не сообщает о паролях'
        page = await session.context.new_page()
        await page.goto('chrome://password-manager/passwords')
        await save_password(page, name='ann', password='Пароль-1!')
        await wait_logins(manager, [('ann', 'Пароль-1!')])
        [login] = manager.logins.list_logins()
        assert (login.site, login.address, login.profile_ids) == ('localhost', f'{SITE}/login', [profile.profile_id])
        print('Пароль из браузера на странице Logins, только для своего профиля')
        await manager.turn_saved_passwords(takes_passwords=False)
        await save_password(page, name='bob', password='two')
        await asyncio.sleep(1.0)
        await wait_logins(manager, [('ann', 'Пароль-1!')])
        await manager.turn_saved_passwords(takes_passwords=True)
        await save_password(page, name='zoe', password='three')
        await wait_logins(manager, [('ann', 'Пароль-1!'), ('zoe', 'three')])
        print('Переключатель действует в открытом профиле')
        await change_password(page, name='zoe', password='four')
        await wait_logins(manager, [('ann', 'Пароль-1!'), ('zoe', 'four')])
        print('Новый пароль из браузера заменил прежний')
        await delete_password(page, name='zoe')
        await asyncio.sleep(1.0)
        await wait_logins(manager, [('ann', 'Пароль-1!'), ('zoe', 'four')])
        print('Удалённый в браузере пароль остался на странице Logins')
        if has_window:
            await check_offer(page)

    finally:
        await manager.stop_all()
        await runner.cleanup()


if __name__ == '__main__':
    report_path = Path(sys.argv[1]).resolve()
    shutil.rmtree(report_path, ignore_errors=True)
    report_path.mkdir(parents=True)
    asyncio.run(main(report_path, sys.argv[2], has_window='window' in sys.argv[3:]))
