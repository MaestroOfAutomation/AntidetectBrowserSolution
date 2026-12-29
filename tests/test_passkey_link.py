"""Просьбы сайтов о пасскеях в браузере: что показать человеку и что ответить сайту."""
import asyncio
import json
from types import SimpleNamespace

import pytest
from patchright.async_api import Error as PlaywrightError

from antidetect.abs_features import AbsFeatures
from antidetect.constants import (
    PASSKEY_KEY_TEXT,
    PASSKEY_KNOWN_TEXT,
    PASSKEY_LINK_NOTE,
    PASSKEY_NONE_TEXT,
    PASSKEY_OTHER_TEXT,
    PASSKEY_PICK_TEXT,
)
from antidetect.logins import LoginBook
from antidetect.passkey_link import PasskeyDesk, PasskeyLink
from antidetect.store import Store
from antidetect.structures import BrowserKind, Profile, SiteLogin
from tests.passkey_site import PasskeySite

ORIGIN = 'https://shop.example'


class StubWorker:
    """Расширение в браузере: помнит окна для человека и ответы сайту."""

    def __init__(self):
        self.asked: list[dict] = []
        self.answers: list[dict] = []
        self.calls: list[str] = []
        self.error: str = ''

    async def evaluate(self, script: str, argument: dict | None = None) -> None:
        """Выполняет то, о чём просит приложение."""
        self.calls.append(script)
        if self.error:
            raise PlaywrightError(self.error)

        if 'ask(' in script:
            self.asked.append(argument)
        elif 'answer(' in script:
            self.answers.append(argument)


class Browser:
    """Браузер одного профиля с хранилищем и сайтом."""

    def __init__(self, book: LoginBook, profile_id: str, site: PasskeySite, headless: bool = False):
        self.site = site
        self.session = SimpleNamespace(
            profile=book.store.get_profile(profile_id),
            plan=SimpleNamespace(headless=headless),
            login_ids_by_run_id={},
            pages_by_run_id={},
            closed=asyncio.Event(),
        )
        self.link = PasskeyLink(session=self.session, book=book, translate=PasskeyDesk._fill)
        self.link.worker = self.worker = StubWorker()
        self.request_count = 0

    async def ask(self, options: dict, origin: str = ORIGIN) -> int:
        """Сайт просит пасскей, номер просьбы."""
        self.request_count += 1
        caller = {'origin': origin, 'sameOriginWithAncestors': True}
        details = options | {'extensions': options.get('extensions', {}) | {'remoteDesktopClientOverride': caller}}
        await self.tell('create' if 'user' in options else 'get', json.dumps(details))

        return self.request_count

    async def tell(self, kind: str, text: str = ''):
        """Событие расширения о последней просьбе."""
        await self.link._take_event(SimpleNamespace(kind=kind, request_id=self.request_count, text=text))

    @property
    def view(self) -> dict:
        """Последнее окно."""
        return self.worker.asked[-1]['view']

    @property
    def credential(self) -> dict:
        """Последний ответ сайту."""
        return json.loads(self.worker.answers[-1]['responseJson'])

    async def create(self, user: str = 'ann'):
        """Человек создаёт пасскей и сайт его принимает."""
        await self.ask(self.site.start(user))
        await self.tell('choice', 'confirm')
        self.site.register(user, self.credential)


class StubSession:
    """Запущенный браузер профиля, о котором больше ничего не нужно."""

    def __init__(self, profile: Profile):
        self.profile = profile


@pytest.fixture
def book(store: Store) -> LoginBook:
    """Доступы двух профилей."""
    for name in ('shop', 'ads'):
        store.save_profile(Profile(profile_id=name, name=name))

    return LoginBook(store)


@pytest.fixture
def site() -> PasskeySite:
    """Сайт с пасскеями."""
    return PasskeySite(origin=ORIGIN, rp_id='shop.example')


async def test_passkey_of_one_profile_signs_in_another(book: LoginBook, site: PasskeySite):
    """Создан в shop, вход в ads: сайту ответ только после выбора, а про связь профилей сказано один раз."""
    await Browser(book, 'shop', site).create()
    ads = Browser(book, 'ads', site)
    for note in (PASSKEY_LINK_NOTE, ''):
        await ads.ask(site.start())
        assert not ads.worker.answers or ads.request_count == 2
        [account] = ads.view['accounts']
        assert (ads.view['text'], account['title'], ads.view['note']) == (PASSKEY_PICK_TEXT, 'ann', note)
        await ads.tell('choice', account['key'])
        assert site.login(ads.credential) == 'ann'
    [login] = book.list_logins()
    assert (login.site, login.login, set(login.used_at_by_profile)) == ('shop.example', 'ann', {'shop', 'ads'})


async def test_new_passkey_waits_for_person(book: LoginBook, site: PasskeySite):
    """До нажатия нет ни ключа, ни ответа, отказ говорит словами самого Chrome и ничего не создаёт."""
    browser = Browser(book, 'shop', site)
    await browser.ask(site.start('ann'))
    assert 'ann' in browser.view['text']
    assert not browser.worker.answers
    assert not book.list_logins()
    await browser.tell('choice', 'cancel')
    [answer] = browser.worker.answers
    assert answer['error']['name'] == 'NotAllowedError'
    assert not book.list_logins()


async def test_known_passkey_is_not_made_again(book: LoginBook, site: PasskeySite):
    """Сайт знает пасскей из хранилища: о нём он узнаёт только после нажатия человека."""
    browser = Browser(book, 'shop', site)
    await browser.create()
    await browser.ask(site.start('ann'))
    assert browser.view['text'] == PASSKEY_KNOWN_TEXT
    assert len(browser.worker.answers) == 1
    await browser.tell('choice', 'confirm')
    assert browser.worker.answers[-1]['error']['name'] == 'InvalidStateError'
    assert len(book.list_logins()[0].passkeys) == 1


async def test_site_sees_no_difference_before_choice(book: LoginBook, site: PasskeySite):
    """С пасскеем и без него до нажатия происходит одно и то же: окно есть, ответа сайту нет."""
    empty = Browser(book, 'ads', site)
    await empty.ask(site.start())
    await Browser(book, 'shop', site).create()
    filled = Browser(book, 'ads', site)
    await filled.ask(site.start())
    assert empty.worker.calls == filled.worker.calls
    assert (empty.view['text'], empty.view['accounts']) == (PASSKEY_NONE_TEXT, [])
    assert not empty.worker.answers
    assert not filled.worker.answers


async def test_only_listed_passkeys_are_offered(book: LoginBook, site: PasskeySite):
    """Сайт уже знает логин и назвал его пасскеи: остальные аккаунты в окне не показаны."""
    browser = Browser(book, 'shop', site)
    for user in ('ann', 'bob'):
        await browser.create(user)
    [bob_id] = [key_id for key_id, key in site.key_by_id.items() if key.user == 'bob']
    await browser.ask(site.start(allowCredentials=[{'type': 'public-key', 'id': bob_id}]))
    assert [account['title'] for account in browser.view['accounts']] == ['bob']


async def test_choice_of_foreign_passkey_signs_nothing(book: LoginBook, site: PasskeySite):
    """Выбор, которого в окне не было, не подписывает: ответ это отказ."""
    browser = Browser(book, 'shop', site)
    await browser.create()
    await browser.ask({'challenge': 'AAAA', 'rpId': 'other.example'}, origin='https://other.example')
    await browser.tell('choice', book.list_logins()[0].passkeys[0].passkey_id)
    assert browser.worker.answers[-1]['error']['name'] == 'NotAllowedError'


@pytest.mark.parametrize(('is_mac', 'text'), [(True, PASSKEY_KEY_TEXT), (False, PASSKEY_OTHER_TEXT)])
async def test_security_key_goes_to_browser(book: LoginBook, site: PasskeySite, is_mac: bool, text: str):
    """Сайт просит отдельный ключ или человек сам уходит к окну Chrome: расширение отпускает пасскеи."""
    browser = Browser(book, 'shop', site)
    browser.link.is_mac = is_mac
    browser.link.pause_s = 0.0
    await browser.ask(site.start('ann', authenticatorSelection={'authenticatorAttachment': 'cross-platform'}))
    assert (browser.view['text'], browser.view['confirm']) == (text, '')
    await browser.tell('choice', 'other')
    await browser.link.pause
    assert browser.worker.answers[-1]['error']['name'] == 'NotAllowedError'
    assert [call for call in browser.worker.calls if 'tach()' in call] == [
        '() => chrome.webAuthenticationProxy.detach()', '() => chrome.webAuthenticationProxy.attach()',
    ]


async def test_request_without_window_waits(book: LoginBook, site: PasskeySite):
    """В профиле без окна спросить некого: ничего не подписывается, просьба ждёт своего конца."""
    browser = Browser(book, 'shop', site, headless=True)
    await browser.ask(site.start())
    assert not browser.worker.asked
    assert not browser.worker.answers


async def test_canceled_request_is_not_answered(book: LoginBook, site: PasskeySite):
    """Сайт передумал: запоздавшее нажатие ничего не создаёт."""
    browser = Browser(book, 'shop', site)
    await browser.ask(site.start('ann'))
    await browser.tell('end')
    await browser.tell('choice', 'confirm')
    assert not browser.worker.answers
    assert not book.list_logins()


async def test_page_gone_before_answer(book: LoginBook, site: PasskeySite):
    """Страница закрылась раньше ответа: пасскей остался в хранилище, ошибки нет."""
    browser = Browser(book, 'shop', site)
    await browser.ask(site.start('ann'))
    browser.worker.error = 'Invalid requestId'
    await browser.tell('choice', 'confirm')
    assert len(book.list_logins()[0].passkeys) == 1


async def test_closed_vault_refuses(book: LoginBook, site: PasskeySite, keychain):
    """Доступы закрыты: в окне причина, а нажатие кончается отказом, а не зависшим сайтом."""
    await Browser(book, 'shop', site).create()
    keychain.key_by_id.clear()
    closed = Browser(LoginBook(book.store), 'shop', site)
    await closed.ask(site.start())
    assert 'not on this computer' in closed.view['text']
    await closed.tell('choice', 'anything')
    assert closed.worker.answers[-1]['error']['name'] == 'NotAllowedError'


@pytest.mark.parametrize('is_parsed', [False, True])
async def test_broken_request_frees_site(book: LoginBook, site: PasskeySite, monkeypatch: pytest.MonkeyPatch, is_parsed: bool):
    """Приложение споткнулось на просьбе сайта: сайт сразу получает обычный отказ, а не ждёт несколько минут."""
    browser = Browser(book, 'shop', site)
    details = '{"rp": 1'
    if is_parsed:
        caller = {'remoteDesktopClientOverride': {'origin': ORIGIN, 'sameOriginWithAncestors': True}}
        details = json.dumps(site.start() | {'extensions': caller})
        monkeypatch.setattr(browser.link, '_generate_view', lambda request: request.no_such_field)
    events = iter([{'kind': 'get', 'requestId': 7, 'text': details}])
    evaluate = browser.worker.evaluate

    async def read_event(script: str, argument: dict | None = None) -> dict | None:
        if 'next()' not in script:
            return await evaluate(script, argument)
        event = next(events, None)
        if not event:
            raise PlaywrightError('Target closed')

        return event

    monkeypatch.setattr(browser.worker, 'evaluate', read_event)
    await browser.link._listen_worker()
    [answer] = browser.worker.answers
    assert (answer['requestId'], answer['error']['name']) == (7, 'NotAllowedError')
    assert not browser.link.request_by_id


@pytest.mark.parametrize('broken', [
    {},
    {'kind': 'choice', 'requestId': 7, 'text': 'confirm'},
    {'kind': 'news', 'requestId': 7, 'text': ''},
])
async def test_one_bad_event_does_not_stop_passkeys(
    book: LoginBook,
    site: PasskeySite,
    monkeypatch: pytest.MonkeyPatch,
    broken: dict,
):
    """Странное событие, даже такое, на котором падает и сам отказ: следующий сайт всё равно получает ответ."""
    browser = Browser(book, 'shop', site)
    monkeypatch.setattr(
        browser.link,
        '_take_choice',
        lambda request, choice: request.no_such_field,
    )
    if broken.get('kind') == 'choice':
        browser.link.request_by_id[7] = SimpleNamespace()
    events = iter([broken, {'kind': 'get', 'requestId': 8, 'text': '{'}])
    evaluate = browser.worker.evaluate

    async def read_event(script: str, argument: dict | None = None) -> dict | None:
        if 'next()' not in script:
            return await evaluate(script, argument)
        event = next(events, None)
        if event is None:
            raise PlaywrightError('Target closed')

        return event

    monkeypatch.setattr(browser.worker, 'evaluate', read_event)
    await browser.link._listen_worker()
    assert [answer['requestId'] for answer in browser.worker.answers] == [8]


async def test_algorithm_without_support(book: LoginBook, site: PasskeySite):
    """Сайт берёт только RS256: ответ сразу, как у Chrome, и человека никто не тревожит."""
    browser = Browser(book, 'shop', site)
    await browser.ask(site.start('ann') | {'pubKeyCredParams': [{'type': 'public-key', 'alg': -257}]})
    assert browser.worker.answers[-1]['error']['name'] == 'NotSupportedError'
    assert not browser.worker.asked


@pytest.mark.parametrize(('granted', 'url', 'is_signed'), [
    (True, f'{ORIGIN}/login', True),
    (True, 'https://other.example/', False),
    (False, f'{ORIGIN}/login', False),
])
async def test_task_signs_only_with_given_account(book: LoginBook, site: PasskeySite, granted: bool, url: str, is_signed: bool):
    """Задача входит сама только аккаунтом, который ей дали, и только на своей странице."""
    browser = Browser(book, 'shop', site)
    await browser.create('ann')
    await browser.create('bob')
    bob = next(login for login in book.list_logins() if login.login == 'bob')
    browser.session.login_ids_by_run_id = {'run': [bob.login_id] if granted else []}
    browser.session.pages_by_run_id = {'run': [SimpleNamespace(url=url)]}
    window_count = len(browser.worker.asked)
    await browser.ask(site.start())
    assert (len(browser.worker.asked) == window_count) is is_signed
    if is_signed:
        assert site.login(browser.credential) == 'bob'


async def test_task_keeps_new_passkey_in_its_account(book: LoginBook, site: PasskeySite):
    """Пасскей, созданный задачей, встаёт к данному ей аккаунту, даже когда сайт назвал его иначе."""
    login = SiteLogin(site='shop.example', login='ann@mail.example', password='Kq7')
    book.save_login(login)
    browser = Browser(book, 'shop', site)
    browser.session.login_ids_by_run_id = {'run': [login.login_id]}
    browser.session.pages_by_run_id = {'run': [SimpleNamespace(url=ORIGIN)]}
    await browser.ask(site.start('user-1842'))
    site.register('user-1842', browser.credential)
    [known] = book.list_logins()
    assert (known.password, known.passkeys[0].user_name) == ('Kq7', 'user-1842')


async def test_other_extension_keeps_passkeys(book: LoginBook, monkeypatch: pytest.MonkeyPatch):
    """Пасскеи браузера уже у чужого расширения: наше из браузера уходит, и никто не считает, что хранилище работает."""
    stopped: list[PasskeyLink] = []

    async def start(link: PasskeyLink):
        raise PlaywrightError('Worker.evaluate: Error: Another extension is already attached')

    async def stop(link: PasskeyLink):
        stopped.append(link)

    monkeypatch.setattr(PasskeyLink, 'start', start)
    monkeypatch.setattr(PasskeyLink, 'stop', stop)
    book.store.update_settings({'has_passkeys': True})
    desk = PasskeyDesk(book)
    session = StubSession(book.store.get_profile('shop'))
    await desk.attach(session)
    assert not desk.is_attached(session)
    assert len(stopped) == 1


@pytest.mark.parametrize(('setting', 'browser', 'features', 'is_on'), [
    (None, BrowserKind.ABS, {'passkey_store'}, True),
    (None, BrowserKind.ABS, set(), False),
    (None, BrowserKind.CHROME, {'passkey_store'}, False),
    (True, BrowserKind.CHROME, set(), True),
    (False, BrowserKind.ABS, {'passkey_store'}, False),
])
def test_when_vault_answers_sites(
    book: LoginBook,
    monkeypatch: pytest.MonkeyPatch,
    setting: bool | None,
    browser: BrowserKind,
    features: set[str],
    is_on: bool,
):
    """Сам включается только там, где сайт этого не заметит, а слово человека главнее."""
    monkeypatch.setattr(AbsFeatures, 'list_names', lambda self: frozenset(features))
    book.store.update_settings({'has_passkeys': setting})
    assert PasskeyDesk(book).is_on(browser) is is_on
