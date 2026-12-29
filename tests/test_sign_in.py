"""Кнопка «Sign in»: логин, пароль и код печатаются только на своём сайте и только туда, где их ждут."""
from types import SimpleNamespace

import pytest

from antidetect.constants import SIGN_IN_FIELDS, SIGN_IN_NAMED_FIELD
from antidetect.logins import LoginBook
from antidetect.sign_in import SignIn, SignInError
from antidetect.store import Store
from antidetect.structures import Profile, SiteLogin, TypedPart
from antidetect.two_factor import TwoFactorMaker

KEY = 'JBSWY3DPEHPK3PXP'
SITE = 'https://shop.example/login'
LOGIN, PASSWORD, CODE = TypedPart


class StubField:
    """Поле формы на странице, у которой несколько шагов."""

    def __init__(self, page: 'StubPage', part: TypedPart | None):
        self.page = page
        self.part = part

    @property
    def first(self) -> 'StubField':
        """Первое из найденных."""
        return self

    def filter(self, visible: bool) -> 'StubField':
        """Только видимые поля."""
        assert visible

        return self

    async def count(self) -> int:
        """Есть ли такое поле на этом шаге."""
        return int(self.part in self.page.steps[0])

    async def is_visible(self) -> bool:
        """Форма ещё на месте."""
        return self.part in self.page.steps[0]

    async def fill(self, text: str, timeout: float):
        """Рука печатает в поле."""
        self.page.typed.append((self.part, text))

    async def click(self, timeout: float):
        """Рука ставит курсор в поле."""
        self.page.focus = self.part


class StubPage:
    """Вкладка сайта: Enter ведёт к следующему шагу, шаг это поля, которые видны."""

    def __init__(self, url: str, steps: list[set[TypedPart]], frame_url: str = ''):
        self.url = url
        self.steps = [*steps, set()]
        self.frames = [SimpleNamespace(url=frame_url or url, locator=self.locate)]
        self.keyboard = SimpleNamespace(type=self.type_keys, press=self.press)
        self.typed: list[tuple[TypedPart, str]] = []
        self.focus: TypedPart | None = None
        self.moves_to: str = ''
        self.is_named = False

    def locator(self, selector: str) -> StubField:
        """Поле, которое сайт сам назвал логином."""
        assert selector == SIGN_IN_NAMED_FIELD

        return StubField(self, LOGIN if self.is_named else None)

    def locate(self, selector: str) -> StubField:
        """Поле по селектору части аккаунта."""
        return StubField(self, next((part for part, known in SIGN_IN_FIELDS.items() if known == selector), None))

    async def type_keys(self, text: str):
        """Код печатается клавишами."""
        self.typed.append((self.focus, text))

    async def press(self, key: str):
        """Сайт переходит дальше."""
        assert key == 'Enter'
        self.steps.pop(0)
        if self.moves_to:
            self.url = self.frames[0].url = self.moves_to

    async def goto(self, url: str, **_: object):
        """Сайт открывается там, где решил сам."""
        self.opened_url = url

    async def bring_to_front(self):
        """Вкладка видна человеку."""


@pytest.fixture
def book(store: Store) -> LoginBook:
    """Доступы с профилем shop."""
    store.save_profile(Profile(profile_id='shop', name='Shop'))

    return LoginBook(store)


@pytest.fixture(autouse=True)
def no_hand(monkeypatch: pytest.MonkeyPatch):
    """Рука профиля проверяется в своих тестах."""
    monkeypatch.setattr(SignIn, '_attach_hand', lambda _: None)


def make_sign_in(book: LoginBook, page: StubPage, *open_pages: StubPage, **changes) -> SignIn:
    """Вход аккаунтом shop.example, page это новая вкладка."""
    login = SiteLogin(**({
        'site': 'shop.example', 'login': 'ann', 'password': 'Kq7-violet', 'two_factor': TwoFactorMaker().parse_key(KEY),
    } | changes))
    book.save_login(login)

    async def open_tab() -> StubPage:
        return page

    session = SimpleNamespace(
        profile=book.store.get_profile('shop'),
        context=SimpleNamespace(pages=list(open_pages), new_page=open_tab),
    )
    sign_in = SignIn(session=session, book=book, login=login)
    sign_in.look_interval_s = 0.0
    sign_in.field_wait_s = 0.02
    sign_in.code_left_s = 0.0
    sign_in.answer_wait_s = 0.02

    return sign_in


@pytest.mark.parametrize(('steps', 'typed'), [
    ([{LOGIN, PASSWORD}, {CODE}], [LOGIN, PASSWORD, CODE]),
    ([{LOGIN}, {PASSWORD}, {CODE}], [LOGIN, PASSWORD, CODE]),
    ([{LOGIN, PASSWORD}], [LOGIN, PASSWORD]),
    ([{CODE}], [CODE]),
    ([set()], []),
])
async def test_fields_of_each_step(book: LoginBook, steps: list[set[TypedPart]], typed: list[TypedPart]):
    """Форма целиком или по шагам: печатается то, что сайт просит сейчас, каждое один раз."""
    page = StubPage(SITE, steps)
    sign_in = make_sign_in(book, page)
    assert (await sign_in.run()).typed == typed
    text_by_part = dict(page.typed)
    assert [part for part, _ in page.typed] == typed
    if CODE in typed:
        assert len(text_by_part[CODE]) == 6
    [login] = book.list_logins()
    assert bool(login.used_at_by_profile) is bool(typed)


async def test_refused_password_is_not_typed_again(book: LoginBook):
    """Сайт показал ту же форму снова: пароль второй раз не печатается, чтобы не заблокировать аккаунт."""
    page = StubPage(SITE, [{LOGIN, PASSWORD}, {LOGIN, PASSWORD}, {LOGIN, PASSWORD}])
    sign_in = make_sign_in(book, page)
    assert await sign_in.run() == ([LOGIN, PASSWORD], PASSWORD)
    assert len(page.typed) == 2


@pytest.mark.parametrize(('steps', 'url', 'refused'), [
    ([{LOGIN, PASSWORD}, set()], SITE, None),
    ([{LOGIN, PASSWORD}, {PASSWORD}], SITE, PASSWORD),
    ([{LOGIN, PASSWORD}, {CODE}, {CODE}], SITE, CODE),
    ([{LOGIN}, {LOGIN}], SITE, LOGIN),
    ([{LOGIN, PASSWORD}, {LOGIN}], 'https://shop.example/', None),
])
async def test_refusal_of_site_is_seen(book: LoginBook, steps: list[set[TypedPart]], url: str, refused: TypedPart | None):
    """После Enter сайт снова ждёт пароль, код или логин, а поле «Подпишись на новости» после входа не отказ."""
    page = StubPage(SITE, steps)
    page.moves_to = url
    assert (await make_sign_in(book, page).run()).refused == refused


async def test_form_that_blinks_is_refusal(book: LoginBook):
    """Страница с «неверный пароль» грузится заново: миг без полей ещё не вход."""
    page = StubPage(SITE, [{PASSWORD}])
    sign_in = make_sign_in(book, page)
    sign_in.typed = [PASSWORD]
    answers = [set(), set(), {PASSWORD}]

    async def find_refused(_: StubPage) -> TypedPart | None:
        return PASSWORD if PASSWORD in (answers.pop(0) if len(answers) > 1 else answers[0]) else None

    sign_in._find_refused = find_refused
    assert await sign_in._wait_answer(page) == PASSWORD


@pytest.mark.parametrize('url', [
    'https://evil.example/login',
    'https://myshop.example/login',
    'https://shop.example.evil.example/',
    'http://shop.example/login',
])
async def test_other_address_gets_nothing(book: LoginBook, url: str):
    """Сайт увёл на другой адрес или без https: не напечатано ничего, и сказано, что сделать."""
    page = StubPage(url, [{LOGIN, PASSWORD}])
    with pytest.raises(SignInError, match='nothing is typed'):
        await make_sign_in(book, page).run()
    assert not page.typed


async def test_foreign_frame_gets_nothing(book: LoginBook):
    """Форма чужого сайта в рамке: пароль от shop.example в неё не идёт."""
    page = StubPage(SITE, [{LOGIN, PASSWORD}], frame_url='https://evil.example/form')
    assert await make_sign_in(book, page).run() == ([], None)
    assert not page.typed


async def test_site_moves_between_steps(book: LoginBook):
    """После логина страница ушла на чужой адрес: пароль там не печатается."""
    page = StubPage(SITE, [{LOGIN}, {PASSWORD}])
    page.moves_to = 'https://evil.example/password'
    sign_in = make_sign_in(book, page)
    assert await sign_in.run() == ([LOGIN], None)
    assert page.typed == [(LOGIN, 'ann')]


async def test_open_form_is_taken(book: LoginBook):
    """Человек уже открыл форму: новая вкладка не нужна, чужие вкладки не трогаются."""
    foreign, own = StubPage('https://evil.example/', [{LOGIN, PASSWORD}]), StubPage(SITE, [{LOGIN, PASSWORD}])
    new_tab = StubPage(SITE, [{LOGIN, PASSWORD}])
    sign_in = make_sign_in(book, new_tab, own, foreign)
    await sign_in.run()
    assert (len(own.typed), len(foreign.typed), len(new_tab.typed)) == (2, 0, 0)


async def test_page_left_under_hand(book: LoginBook):
    """Поле нашлось, а вкладка уже на чужом сайте: ввод останавливается с причиной."""
    page = StubPage(SITE, [{LOGIN}, {PASSWORD}])
    sign_in = make_sign_in(book, page)
    page.url = 'https://evil.example/'
    with pytest.raises(SignInError, match=r'not shop\.example any more'):
        await sign_in._type(page=page, part=PASSWORD, text_field=page.locate(SIGN_IN_FIELDS[PASSWORD]))
    assert not page.typed


@pytest.mark.parametrize(('url', 'is_named', 'changes', 'is_typed'), [
    ('https://shop.example/', False, {}, False),
    ('https://shop.example/', True, {}, True),
    ('https://shop.example/login', False, {}, True),
    ('https://accounts.shop.example/', False, {}, True),
    ('https://shop.example/hello', False, {'address': 'https://shop.example/hello'}, True),
])
async def test_field_of_news_gets_no_login(book: LoginBook, url: str, is_named: bool, changes: dict[str, str], is_typed: bool):
    """Одинокое поле почты на первой странице это подписка на новости: логин идёт только в форму входа."""
    page = StubPage(url, [{LOGIN}])
    page.is_named = is_named
    assert (await make_sign_in(book, page, **changes).run()).typed == ([LOGIN] if is_typed else [])


async def test_address_of_form_wins(book: LoginBook):
    """У записи есть адрес формы: чужое поле почты в открытой вкладке того же сайта её не заменяет."""
    news = StubPage('https://shop.example/', [{LOGIN}])
    new_tab = StubPage(SITE, [{LOGIN, PASSWORD}])
    await make_sign_in(book, new_tab, news, address=SITE).run()
    assert (len(news.typed), len(new_tab.typed)) == (0, 2)


@pytest.mark.parametrize(('changes', 'url'), [
    ({}, 'https://shop.example'),
    ({'address': 'https://shop.example/account/login'}, 'https://shop.example/account/login'),
])
async def test_page_with_form_opens(book: LoginBook, changes: dict[str, str], url: str):
    """Открывается адрес формы, а без него первая страница сайта."""
    page = StubPage(SITE, [{PASSWORD}])
    await make_sign_in(book, page, **changes).run()
    assert page.opened_url.rstrip('/') == url


async def test_only_what_account_has(book: LoginBook):
    """Записи без ключа и логина: печатается один пароль, остальные поля остаются человеку."""
    page = StubPage(SITE, [{LOGIN, PASSWORD}, {CODE}])
    sign_in = make_sign_in(book, page, login='', two_factor=None)
    assert await sign_in.run() == ([PASSWORD], None)
    assert page.typed == [(PASSWORD, 'Kq7-violet')]
