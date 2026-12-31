"""Страница Logins: код и пароль под рукой, запись, импорт, вход по кнопке и закрытые доступы."""
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from nicegui import ui
from nicegui.testing import User
from nicegui.testing.user_simulation import user_simulation

from antidetect.abs_features import AbsFeatures
from antidetect.gui.constants import SECRET_DOTS
from antidetect.gui.formatter import Formatter
from antidetect.gui.login_card import LoginCard
from antidetect.gui.login_codes import CodeDesk
from antidetect.gui.login_form import LoginForm
from antidetect.gui.login_import import LoginImport
from antidetect.gui.login_sign_in import SignInDialog
from antidetect.gui.login_texts import (
    LINK_WARNING_TEXT,
    LOGINS_FILE_KEY_TEXT,
    LOGINS_NO_PASSWORD_TEXT,
    PASSKEYS_CHROME_OFF_TEXT,
    PASSKEYS_CHROME_ON_TEXT,
    PASSKEYS_OFF_TEXT,
    PASSKEYS_TRACE_TEXT,
    SIGN_IN_NOTHING_TEXT,
)
from antidetect.gui.logins import LoginsPage
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Toast
from antidetect.manager import ProfileManager
from antidetect.structures import BrowserKind, Passkey, Profile, SignInEnd, SiteLogin, TypedPart
from antidetect.two_factor import TwoFactorMaker
from antidetect.vault_keys import ComputerKeys, KeyFile
from tests.test_gui_cookies import make_patient, press_button, wait_for
from tests.test_two_factor import make_export

KEY = 'JBSWY3DPEHPK3PXP'
PASSWORD = 'Kq7-violet'
START_S = 1_800_000_000.0
MAKER = TwoFactorMaker()


@pytest.fixture
def state(tmp_path: Path) -> GuiState:
    """Приложение с профилями Shop и Ads."""
    state = GuiState(ProfileManager(tmp_path / 'data'))
    for name in ('Shop', 'Ads'):
        state.manager.store.save_profile(Profile(profile_id=name.lower(), name=name))

    return state


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Часы компьютера, начало периода."""
    clock = SimpleNamespace(now_s=START_S)
    for module in ('login_lines', 'login_codes'):
        monkeypatch.setattr(f'antidetect.gui.{module}.time', SimpleNamespace(time=lambda: clock.now_s))

    return clock


@pytest.fixture
def toasts(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Сообщения, которые увидел человек."""
    texts: list[str] = []
    monkeypatch.setattr(Toast, 'show', texts.append)
    monkeypatch.setattr(Toast, 'error', texts.append)

    return texts


@pytest.fixture
def undos(monkeypatch: pytest.MonkeyPatch) -> list[Callable[[], object]]:
    """Кнопки Undo из сообщений."""
    undos: list[Callable[[], object]] = []
    monkeypatch.setattr(Toast, 'show_undo', lambda text, on_undo: undos.append(on_undo))

    return undos


def save(state: GuiState, **changes) -> SiteLogin:
    """Аккаунт с паролем и ключом."""
    login = SiteLogin(**({
        'site': 'shop.example', 'login': 'ann', 'password': PASSWORD, 'two_factor': MAKER.parse_key(KEY),
    } | changes))
    state.manager.logins.save_login(login)

    return login


def list_logins(state: GuiState) -> list[SiteLogin]:
    """Записи хранилища."""
    return state.manager.logins.list_logins()


@asynccontextmanager
async def open_page(render: Callable[[], object]) -> AsyncIterator[User]:
    """Одна вкладка с тем, что рисует render."""
    async with user_simulation(render) as user:
        await user.open('/')
        yield make_patient(user)


@asynccontextmanager
async def open_dialog(show: Callable[[], object]) -> AsyncIterator[User]:
    """Окно, открытое нажатием."""
    async with open_page(lambda: ui.button('Open', on_click=show)) as user:
        press_button(user, 'Open')
        yield user


def generate_code(at_s: float) -> str:
    """Код ключа в этот момент."""
    return MAKER.generate_code(MAKER.parse_key(KEY), at_s).text


async def test_empty_page_has_one_pair_of_buttons(state: GuiState, clock: SimpleNamespace):
    """Без логинов «Add login» и «Import…» стоят один раз, под словами страницы, с логинами один раз, в шапке."""
    page = LoginsPage(state)
    async with open_page(page.render) as user:
        for title in ('Add login', 'Import…'):
            assert len([button for button in user.find(ui.button).elements if button.text == title]) == 1
        assert not any(tool.visible for tool in page.header_tools)
        assert page.more_button.visible
        save(state)
        with user:
            page.refresh()
        assert all(tool.visible for tool in page.header_tools)
        assert not page.empty_box.visible


async def test_new_login_shows_its_code(state: GuiState, clock: SimpleNamespace):
    """Пустая страница зовёт добавить, после записи виден код, через период он другой, и копируется уже новый."""
    page = LoginsPage(state)
    async with open_page(page.render) as user:
        await user.should_see('No logins yet')
        form = LoginForm(state=state, on_saved=page._show_saved)
        with user:
            with page.dialog_place:
                form.show()
            form.site_input.set_value('https://shop.example/login?next=1')
            form.login_input.set_value('ann')
            form.password_input.set_value(PASSWORD)
            form.key_input.set_value('jbsw y3dp ehpk 3pxp')
            form._save()
        await user.should_see('Every profile can use it.')
        await user.should_see('30 s')
        for passed_s, seconds in ((0.0, '30 s'), (27.0, '3 s'), (30.0, '30 s')):
            clock.now_s = START_S + passed_s
            with user:
                page.lines.codes.refresh()
            code = generate_code(clock.now_s)
            [line] = page.lines.codes.buttons
            assert (line.left_label.text, line.button.text, line.button.props['data-copy']) == (
                seconds, f'{code[:3]} {code[3:]}', code,
            )
    [login] = list_logins(state)
    assert (login.site, login.address, login.two_factor.secret) == ('shop.example', 'https://shop.example/login?next=1', KEY)


@pytest.mark.parametrize(('values', 'problem'), [
    ({'site': ''}, 'Type the address of the site'),
    ({'site': 'My shop'}, 'Type the address of the site'),
    ({'key': '482193'}, 'This is a code, not a key'),
    ({'key': 'otpauth://[/x'}, 'The link of the QR code is damaged'),
    ({'key': make_export((b'1' * 10, 'a', 'A', 2), (b'2' * 10, 'b', 'B', 2))}, 'import it on the page Logins'),
    ({'address': 'login page'}, 'Type the address of the site'),
])
async def test_wrong_field_says_what_to_change(state: GuiState, values: dict[str, str], problem: str):
    """Причина стоит у своего поля, запись не создана."""
    form = LoginForm(state=state, on_saved=print)
    async with open_dialog(form.show) as user:
        with user:
            for name, value in ({'site': 'shop.example'} | values).items():
                getattr(form, f'{name}_input').set_value(value)
            form._save()
        fields = (form.site_input, form.key_input, form.address_input)
        assert [field.error for field in fields if field.error] != []
        assert problem in ''.join(field.error or '' for field in fields)
    assert not list_logins(state)


async def test_qr_code_fills_form(state: GuiState):
    """Ссылка из QR-кода даёт сайт и логин, но не затирает то, что человек уже написал."""
    form = LoginForm(state=state, on_saved=print)
    async with open_dialog(form.show) as user:
        with user:
            form.login_input.set_value('mine')
            form._take_key(f'otpauth://totp/GitHub:ann?secret={KEY}&issuer=GitHub')
    assert (form.site_input.value, form.login_input.value) == ('github.com', 'mine')


async def test_form_keeps_new_passkey(state: GuiState):
    """Пока форма открыта, сайт создал пасскей: сохранение формы его не теряет."""
    login = save(state)
    form = LoginForm(state=state, on_saved=print, login=login)
    async with open_dialog(form.show) as user:
        passkey = Passkey(passkey_id='key', rp_id='shop.example', user_id='dQ', user_name='ann', private_key='a2V5')
        state.manager.logins.add_passkey(passkey=passkey, profile=state.manager.store.get_profile('shop'))
        with user:
            form.password_input.set_value('new')
            form._save()
    [known] = list_logins(state)
    assert (known.password, len(known.passkeys), list(known.used_at_by_profile)) == ('new', 1, ['shop'])


async def test_login_of_deleted_profile(state: GuiState, clock: SimpleNamespace):
    """Профиль, которому принадлежал доступ, в корзине: вместо пустого места сказано об этом, метка видна как раньше."""
    lost = save(state, login='bob', profile_ids=['gone'])
    tagged = save(state, login='ann', profile_ids=['gone'], tags=['ads'])
    page = LoginsPage(state)
    async with open_page(page.render):
        assert page.lines._generate_details(lost) == 'bob · only a deleted profile'
        assert page.lines._generate_details(tagged) == 'ann · only ads'
        cards = [
            LoginCard(state=state, login=login, on_edit=print, on_sign_in=print, on_change=print)
            for login in (lost, tagged)
        ]
        assert [card._generate_use() for card in cards] == ['Only for a deleted profile.', 'Only for ads.']


async def test_login_of_profile_page_belongs_to_profile(state: GuiState, clock: SimpleNamespace):
    """Добавлен со страницы профиля: значок ключа есть сразу у этого профиля и только у него."""
    page = LoginsPage(state)
    save(state, login='bob', profile_ids=['ads'])
    async with open_page(page.render) as user:
        with user:
            page.open_for('shop')
        await user.should_see('This profile has no logins yet.')
        form = LoginForm(state=state, on_saved=page._show_saved, profile=page._find_profile())
        with user:
            with page.dialog_place:
                form.show()
            form.site_input.set_value('shop.example')
            form.key_input.set_value(KEY)
            form._save()
        assert [login.login for login in page.lines.logins] == ['']
        with user:
            page._show_all()
        assert len(page.lines.logins) == 2
    assert state.manager.logins.list_code_owners() == {'shop', 'ads'}


async def test_card_hides_password(state: GuiState, clock: SimpleNamespace, undos: list[Callable[[], object]]):
    """Пароль виден только по глазу, использованный запасной код помечен, удалённое сразу возвращает Undo."""
    passkey = Passkey(passkey_id='key', rp_id='shop.example', user_id='dQ', user_name='ann', private_key='a2V5')
    login = save(state, backup_codes=['1f4a-88b2', '77c0-19de'], passkeys=[passkey])
    card = LoginCard(state=state, login=login, on_edit=print, on_sign_in=print, on_change=list)
    async with open_dialog(card.show) as user:
        await user.should_see('Backup codes: 2 left')
        assert card.password_label.text == SECRET_DOTS
        with user:
            card._turn_password()
            assert card.password_label.text == PASSWORD
            card._turn_password()
            assert card.password_label.text == SECRET_DOTS
            card._mark_code('1f4a-88b2', SimpleNamespace(value=True))
        assert list_logins(state)[0].used_codes == ['1f4a-88b2']
        with user:
            card._delete_passkey(passkey)
        await user.should_not_see('Passkeys: 1')
        with user:
            card._delete()
        assert not list_logins(state)
        with user:
            for undo in reversed(undos):
                undo()
    [login] = list_logins(state)
    assert (login.password, len(login.passkeys), state.manager.login_trash.list_deleted()) == (PASSWORD, 1, [])


async def test_import_shows_changes_first(state: GuiState, toasts: list[str]):
    """Сначала видно, что изменится и какая строка не подошла, а после записи повтор ничего не меняет."""
    save(state, password='old')
    lines = f'shop.example, ann, {PASSWORD}\nforum.example, bob, x, {KEY}\nbob'
    window = LoginImport(state=state, on_change=list)
    async with open_dialog(window.show) as user:
        with user:
            window._read_text(lines)
        for text in ('Import 2 logins', 'changes the one here', 'new', 'Line 3: the line needs a login and a password'):
            await user.should_see(text)
        assert list_logins(state)[0].password == 'old'
        press_button(user, 'Import')
    assert {(login.login, login.password) for login in list_logins(state)} == {('ann', PASSWORD), ('bob', 'x')}
    window = LoginImport(state=state, on_change=list)
    async with open_dialog(window.show) as user:
        with user:
            window._read_text(lines)
        press_button(user, 'Import')
    assert toasts == ['Added 1, changed 1.', 'Added 0, changed 0.']


async def test_site_is_asked_once(state: GuiState):
    """Строки «логин:пароль» от продавца: один вопрос о сайте на все строки, и дальше обычный список."""
    window = LoginImport(state=state, on_change=list)
    async with open_dialog(window.show) as user:
        with user:
            window._read_text('ann.smith:Kq7-violet\nbob:Mv2')
        await user.should_see('Which site are these logins for?')
        await user.should_see('2 logins come without a site.')
        user.find(kind=ui.input).type('nowhere')
        press_button(user, 'Continue')
        await user.should_see('Which site are these logins for?')
        user.find(kind=ui.input).clear().type('shop.example')
        press_button(user, 'Continue')
        await user.should_see('Import 2 logins')
        press_button(user, 'Import')
    assert {(login.site, login.login, login.password) for login in list_logins(state)} == {
        ('shop.example', 'ann.smith', 'Kq7-violet'), ('shop.example', 'bob', 'Mv2'),
    }


async def test_unusual_columns_are_named_by_person(state: GuiState):
    """Сайт, логин, пароль, почта, пароль почты и ключ: догадка стоит в столбцах, человек поправил, почта не взята."""
    window = LoginImport(state=state, on_change=list)
    async with open_dialog(window.show) as user:
        with user:
            window._read_text(f'shop.example;ann;x;ann@mail.example;Mv2;{KEY}')
        await user.should_see('What is in these columns?')
        selects = list(user.find(kind=ui.select).elements)
        selects.sort(key=lambda select: select.id)
        assert [select.value for select in selects] == ['site', 'login', 'password', '', '', 'two_factor']
        with user:
            selects[2].set_value('note')
            selects[4].set_value('password')
        press_button(user, 'Continue')
        await user.should_see('Import 1 login')
        press_button(user, 'Import')
    [login] = list_logins(state)
    assert (login.site, login.login, login.password, login.note, login.two_factor.secret) == ('shop.example', 'ann', 'Mv2', 'x', KEY)


async def test_copies_tell_what_comes_back(state: GuiState, toasts: list[str]):
    """У копии время и число записей, сообщение говорит, что вышло, и не хвалится, когда не изменилось ничего."""
    vault = state.manager.logins.vault
    save(state)
    save(state, login='bob')
    [copy] = vault.list_copies()
    page = LoginsPage(state)
    async with open_page(page.render) as user:
        with user:
            await page.closed.copies.show()
        await user.should_see(Formatter.full_date(copy.made_at))
        await user.should_see('1 login')
        state.manager.login_trash.delete_login(list_logins(state)[0].login_id)
        for _ in range(2):
            with user:
                await page.closed.copies._restore(copy)
    assert toasts == ['1 login is back.', 'Nothing has changed: this copy has the same logins as here.']


async def test_keys_of_google_authenticator(state: GuiState, toasts: list[str]):
    """Несколько ключей одним кодом: у незнакомого имени спрашивается сайт, без него ключ не берётся."""
    link = make_export((b'1' * 10, 'GitHub:ann', 'GitHub', 2), (b'2' * 10, 'bob', 'My shop', 2), (b'3' * 10, 'old', 'Old', 2))
    window = LoginImport(state=state, on_change=list)
    async with open_dialog(window.show) as user:
        with user:
            window._read_text(link)
        await user.should_see('Import 3 logins')
        site_inputs = {field.props['placeholder']: field for field in window.site_input_by_index.values()}
        assert set(site_inputs) == {'Site of My shop', 'Site of Old'}
        with user:
            site_inputs['Site of My shop'].set_value('my shop')
        press_button(user, 'Import')
        assert 'Type the address' in site_inputs['Site of My shop'].error
        with user:
            site_inputs['Site of My shop'].set_value('shop.example')
        press_button(user, 'Import')
    assert {(login.site, login.login) for login in list_logins(state)} == {('github.com', 'ann'), ('shop.example', 'bob')}


@pytest.mark.parametrize(('has_keychain', 'text', 'untruth'), [
    (True, LOGINS_NO_PASSWORD_TEXT, LOGINS_FILE_KEY_TEXT),
    (False, LOGINS_FILE_KEY_TEXT, LOGINS_NO_PASSWORD_TEXT),
])
async def test_page_says_where_key_lies(
    state: GuiState,
    monkeypatch: pytest.MonkeyPatch,
    has_keychain: bool,
    text: str,
    untruth: str,
):
    """Связки ключей нет, как в Docker: страница не обещает, что логины открываются только здесь."""
    if not has_keychain:
        monkeypatch.setattr(ComputerKeys, '_list_holders', lambda keys: [KeyFile(keys.folder)])
    save(state)
    async with open_page(LoginsPage(state).render) as user:
        await user.should_see(text)
        await user.should_not_see(untruth)


async def test_closed_logins_open_with_password(state: GuiState, keychain):
    """Папка с другого компьютера: вместо списка причина и пароль, неверный пароль говорит об этом, верный открывает."""
    save(state)
    state.manager.logins.vault.set_password('a long password')
    keychain.key_by_id.clear()
    page = LoginsPage(GuiState(ProfileManager(state.manager.store.data_path)))
    async with open_page(page.render) as user:
        await user.should_see('The logins are closed')
        await user.should_not_see('Add login')
        # Из строки команд: пароль уже спрашивает сама страница, менять его здесь нельзя.
        with user:
            page.open_recovery()
        await user.should_not_see('Change the recovery password')
        with user:
            page.closed.password_input.set_value('wrong password')
            await page.closed._unlock()
        assert 'does not fit' in page.closed.password_input.error
        with user:
            page.closed.password_input.set_value('a long password')
            await page.closed._unlock()
        await user.should_see('shop.example')
        await user.should_not_see('The logins are closed')


async def test_recovery_password_is_offered(state: GuiState):
    """Без запасного пароля страница о нём напоминает, с ним молчит."""
    save(state)
    page = LoginsPage(state)
    async with open_page(page.render) as user:
        await user.should_see(LOGINS_NO_PASSWORD_TEXT)
        state.manager.logins.vault.set_password('a long password')
        with user:
            page.refresh()
        await user.should_not_see(LOGINS_NO_PASSWORD_TEXT)


@pytest.mark.parametrize(('has_feature', 'browser', 'setting', 'is_on', 'text'), [
    (False, BrowserKind.ABS, None, False, PASSKEYS_OFF_TEXT),
    (False, BrowserKind.ABS, True, True, PASSKEYS_TRACE_TEXT),
    (True, BrowserKind.ABS, None, True, ''),
    (True, BrowserKind.ABS, False, False, ''),
    (True, BrowserKind.CHROME, None, True, PASSKEYS_CHROME_OFF_TEXT),
    (True, BrowserKind.CHROME, True, True, PASSKEYS_CHROME_ON_TEXT),
])
async def test_switch_of_passkeys_tells_its_trace(
    state: GuiState,
    monkeypatch: pytest.MonkeyPatch,
    has_feature: bool,
    browser: BrowserKind,
    setting: bool | None,
    is_on: bool,
    text: str,
):
    """Где сайт замечает хранилище, оно выключено и об этом сказано, где нет, включено без лишних слов."""
    names = frozenset({'passkey_store'} if has_feature else ())
    monkeypatch.setattr(AbsFeatures, 'list_names', lambda self: names)
    for profile in state.manager.store.list_profiles():
        state.manager.store.save_profile(profile.model_copy(update={'browser': browser}))
    state.manager.store.update_settings({'has_passkeys': setting})
    page = LoginsPage(state)
    async with open_page(page.render) as user:
        with user:
            await page.passkeys.refresh()
        assert page.passkeys.switch.value is is_on
        assert (page.passkeys.trace_label.text, page.passkeys.trace_label.visible) == (text, bool(text))
        assert state.manager.store.settings.has_passkeys is setting


async def test_switch_of_passkeys_asks_about_chrome_apart(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """С ABS, которая прячет хранилище, переключатель решает только за неё, а за Chrome своя кнопка."""
    monkeypatch.setattr(AbsFeatures, 'list_names', lambda self: frozenset({'passkey_store'}))
    [profile, *_] = state.manager.store.list_profiles()
    state.manager.store.save_profile(profile.model_copy(update={'browser': BrowserKind.CHROME}))
    page = LoginsPage(state)
    async with open_page(page.render) as user:
        with user:
            await page.passkeys.refresh()
        user.find('Turn on there too').click()
        await user.should_see(PASSKEYS_CHROME_ON_TEXT)
        assert state.manager.store.settings.has_passkeys is True
        with user:
            page.passkeys.switch.set_value(False)
        await user.should_not_see(PASSKEYS_CHROME_ON_TEXT)
        assert state.manager.store.settings.has_passkeys is False
        with user:
            page.passkeys.switch.set_value(True)
        await user.should_see(PASSKEYS_CHROME_OFF_TEXT)
    assert state.manager.store.settings.has_passkeys is None


@pytest.mark.parametrize('has_feature', [True, False])
async def test_switch_of_saved_passwords(state: GuiState, monkeypatch: pytest.MonkeyPatch, has_feature: bool):
    """Переключатель паролей виден только с ABS, которая их отдаёт, и сначала включён."""
    names = frozenset({'saved_passwords'} if has_feature else ())
    monkeypatch.setattr(AbsFeatures, 'list_names', lambda self: names)
    page = LoginsPage(state)
    async with open_page(page.render) as user:
        with user:
            await page.passwords.refresh()
        assert (page.passwords.box.visible, page.passwords.switch.value) == (has_feature, True)
        with user:
            page.passwords.switch.set_value(False)
        await wait_for(lambda: not state.manager.store.settings.takes_saved_passwords)
        with user:
            await page.passwords.refresh()
        assert page.passwords.switch.value is False


@pytest.mark.parametrize(('login_count', 'can_copy', 'is_copied'), [(1, True, True), (1, False, False), (2, True, False)])
async def test_key_of_row(
    state: GuiState,
    clock: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    login_count: int,
    can_copy: bool,
    is_copied: bool,
):
    """Нажатие на ключ в строке профиля: единственный код сразу в буфере, несколько кодов списком."""
    scripts: list[str] = []
    monkeypatch.setattr(ui, 'run_javascript', scripts.append)
    for number in range(login_count):
        save(state, login=f'ann{number}', profile_ids=['shop'])
    desk = CodeDesk(state.manager.logins)
    event = SimpleNamespace(args={'profile_id': 'shop', 'can_copy': can_copy})
    async with open_dialog(lambda: desk.copy(event)) as user:
        if not is_copied:
            await user.should_see('2FA codes of Shop')
            assert not scripts
            return

        code, note = json.loads(scripts[0].removeprefix('codeAnswer.resolve(').removesuffix(')'))
        assert (code, note) == (generate_code(START_S), 'Copied the code of shop.example')


async def test_link_is_told_once(state: GuiState, monkeypatch: pytest.MonkeyPatch, toasts: list[str]):
    """Второй профиль с тем же аккаунтом: одна строка о связи при первом входе и ни одной потом."""
    login = save(state)
    state.manager.logins.mark_used(login_id=login.login_id, profile_id='shop')
    started: list[str] = []

    def make_dialog() -> SignInDialog:
        dialog = SignInDialog(state=state, starter=None, login=state.manager.logins.get_login(login.login_id))
        monkeypatch.setattr(dialog, '_type', lambda profile_id: record(profile_id))

        return dialog

    async def record(profile_id: str):
        started.append(profile_id)

    for is_told in (False, True):
        dialog = make_dialog()
        async with open_dialog(dialog.show) as user:
            assert (dialog.profile_select.value, dialog.link_label.text) == ('shop', '')
            with user:
                dialog.profile_select.set_value('ads')
            assert dialog.link_label.text == ('' if is_told else LINK_WARNING_TEXT)
            press_button(user, 'Sign in')
            await wait_for(lambda count=len(started): len(started) > count)
    assert started == ['ads', 'ads']


def test_typed_parts_are_named(state: GuiState, toasts: list[str]):
    """После входа сказано, что напечатано и где, без полей на странице, что сделать, а при отказе, что проверить."""
    dialog = SignInDialog(state=state, starter=None, login=save(state))
    dialog._show_end(SignInEnd([TypedPart.LOGIN, TypedPart.CODE]))
    dialog._show_end(SignInEnd([]))
    dialog._show_end(SignInEnd([TypedPart.LOGIN, TypedPart.PASSWORD], refused=TypedPart.PASSWORD))
    assert toasts == [
        'Typed at shop.example: login, 2FA code.',
        SIGN_IN_NOTHING_TEXT.format(site='shop.example'),
        'The site still asks for the password. Check it.',
    ]
