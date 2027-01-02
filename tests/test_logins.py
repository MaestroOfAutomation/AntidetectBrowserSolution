"""Общие доступы: чей сайт, какому профилю можно, что меняет перенос и таблица."""
from datetime import timedelta
from pathlib import Path

import pytest

from antidetect.login_vault import LoginVaultError
from antidetect.logins import LoginBook
from antidetect.passkeys import PasskeyMaker
from antidetect.store import Store
from antidetect.structures import LoginChange, Passkey, Profile, SiteLogin, TwoFactorKey, utc_now

KEY = TwoFactorKey(secret='JBSWY3DPEHPK3PXP')
PASSWORD = 'a long password'


@pytest.fixture
def book(store: Store) -> LoginBook:
    """Доступы приложения с профилями shop и ads."""
    for name, tags in (('shop', ['de']), ('ads', [])):
        store.save_profile(Profile(profile_id=name, name=name, tags=tags))

    return LoginBook(store)


def save(book: LoginBook, **changes) -> SiteLogin:
    """Записывает аккаунт."""
    login = SiteLogin(**({'site': 'shop.example', 'login': 'ann'} | changes))
    book.save_login(login)

    return login


def make_passkey(rp_id: str = 'shop.example', user_name: str = 'ann', user_id: str = 'dXNlcg', **changes) -> Passkey:
    """Пасскей аккаунта."""
    return Passkey(**({
        'passkey_id': PasskeyMaker.encode(f'{rp_id} {user_name} {changes}'.encode()),
        'rp_id': rp_id, 'user_name': user_name, 'user_id': user_id, 'private_key': 'a2V5',
    } | changes))


@pytest.mark.parametrize(('text', 'site'), [
    ('https://www.Shop.example/login?next=1', 'shop.example'),
    ('shop.example', 'shop.example'),
    ('accounts.shop.example:8443/login', 'accounts.shop.example'),
    ('localhost', 'localhost'),
    ('пример.рф', 'пример.рф'),
    ('https://xn--e1afmkfd.xn--p1ai/login', 'пример.рф'),
])
def test_site_of_address(book: LoginBook, text: str, site: str):
    """Человек вставляет адрес как есть, запись помнит сайт."""
    assert book.parse_site(text) == site


@pytest.mark.parametrize('text', ['', 'X', 'My shop', 'ann@mail.example', 'android://hash@com.shop/', 'com', 'https://['])
def test_unclear_site_is_asked_again(book: LoginBook, text: str):
    """Из названия без точки сайт не угадывается: просим адрес."""
    with pytest.raises(LoginVaultError):
        book.parse_site(text)


@pytest.mark.parametrize(('site', 'host', 'is_own'), [
    ('shop.example', 'shop.example', True),
    ('shop.example', 'accounts.shop.example', True),
    ('shop.example', 'myshop.example', False),
    ('shop.example', 'shop.example.evil.example', False),
    ('x.com', 'dropbox.com', False),
    ('x.com', 'x.com', True),
    ('accounts.shop.example', 'shop.example', False),
    ('пример.рф', 'login.xn--e1afmkfd.xn--p1ai', True),
    ('пример.рф', 'xn--80ak6aa92e.com', False),
])
def test_login_goes_only_to_its_site(book: LoginBook, site: str, host: str, is_own: bool):
    """Сайты сравниваются целыми частями домена: ключ X не подходит к dropbox.com."""
    assert book.is_for_host(site=site, host=host) is is_own


@pytest.mark.parametrize(('limits', 'allowed'), [
    ({}, ['ads', 'shop']),
    ({'profile_ids': ['ads']}, ['ads']),
    ({'tags': ['de']}, ['shop']),
    ({'profile_ids': ['ads'], 'tags': ['de']}, ['ads', 'shop']),
    ({'tags': ['gone']}, []),
])
def test_login_of_some_profiles(book: LoginBook, limits: dict, allowed: list[str]):
    """По умолчанию запись доступна всем, а с профилями и тегами только им."""
    save(book, **limits)
    assert sorted(name for name in ('shop', 'ads') if book.list_for_profile(book.store.get_profile(name))) == allowed


def test_new_password_keeps_rest(book: LoginBook):
    """Правка записи не создаёт вторую."""
    login = save(book, password='one', passkeys=[make_passkey()])
    book.save_login(login.model_copy(update={'password': 'two'}))
    [known] = book.list_logins()
    assert (known.password, len(known.passkeys)) == ('two', 1)


@pytest.mark.parametrize(('known', 'address', 'name', 'accounts'), [
    ([], 'https://www.shop.example/login', 'ann', [('shop.example', 'ann', 'new', ['shop'])]),
    ([{}], 'https://shop.example/', 'Ann', [('shop.example', 'ann', 'new', [])]),
    ([{'profile_ids': ['ads']}], 'https://shop.example/', 'ann', [('shop.example', 'ann', 'new', ['ads', 'shop'])]),
    ([{'tags': ['de']}], 'https://shop.example/', 'ann', [('shop.example', 'ann', 'new', [])]),
    ([{}], 'https://shop.example/', 'bob', [('shop.example', 'ann', 'old', []), ('shop.example', 'bob', 'new', ['shop'])]),
    ([{}, {'site': 'id.shop.example'}], 'https://id.shop.example/', 'ann', [
        ('id.shop.example', 'ann', 'new', []), ('shop.example', 'ann', 'old', []),
    ]),
    ([{'login': '', 'profile_ids': ['ads']}], 'https://shop.example/', '', [
        ('shop.example', '', 'old', ['ads']), ('shop.example', '', 'new', ['shop']),
    ]),
    ([{'login': '', 'profile_ids': ['shop']}], 'https://shop.example/', '', [('shop.example', '', 'new', ['shop'])]),
])
def test_password_saved_in_browser(book: LoginBook, known: list[dict], address: str, name: str, accounts: list[tuple]):
    """Пароль, сохранённый в браузере, обновляет свою запись или создаёт новую только для этого профиля."""
    for changes in known:
        save(book, **({'password': 'old'} | changes))
    book.take_saved(profile=book.store.get_profile('shop'), address=address, name=name, password='new')
    assert [(login.site, login.login, login.password, login.profile_ids) for login in book.list_logins()] == accounts
    assert [login.password for login in book.list_used(['shop'])] == ['new']


def test_saved_password_keeps_rest(book: LoginBook):
    """Новый пароль из браузера не трогает ключ 2FA, пасскеи и заметку."""
    login = save(book, password='old', two_factor=KEY, passkeys=[make_passkey()], note='x', address='https://shop.example/in')
    book.take_saved(profile=book.store.get_profile('shop'), address='https://shop.example/', name='ann', password='new')
    [known] = book.list_logins()
    assert known.model_dump(exclude={'password', 'changed_at', 'used_at_by_profile'}) == login.model_dump(
        exclude={'password', 'changed_at', 'used_at_by_profile'},
    )


def test_used_ones_come_first(book: LoginBook):
    """В профиле сверху его аккаунты, и значок ключа есть только у профиля, которому принадлежит запись с кодами."""
    save(book, login='ann', two_factor=KEY)
    bob = save(book, login='bob', two_factor=KEY)
    save(book, login='eve')
    book.mark_used(login_id=bob.login_id, profile_id='shop')
    assert [login.login for login in book.list_for_profile(book.store.get_profile('shop'))] == ['bob', 'ann', 'eve']
    assert (book.list_code_owners(), [login.login for login in book.list_with_codes('shop')]) == ({'shop'}, ['bob'])
    assert not book.list_with_codes('ads')


@pytest.mark.parametrize(('text', 'logins'), [
    ('', ['ann', 'bob']), ('SHOP bob', ['bob']), ('ads', ['bob']), ('ann bob', []), ('spring', ['ann']),
])
def test_search(book: LoginBook, text: str, logins: list[str]):
    """Поиск по сайту, логину, заметке и профилю, все слова сразу."""
    save(book, login='ann', note='Spring sale')
    save(book, login='bob', profile_ids=['ads'])
    assert [login.login for login in book.search(text)] == logins


@pytest.mark.parametrize(('site', 'rp_id', 'is_same'), [
    ('shop.example', 'shop.example', True),
    ('accounts.shop.example', 'shop.example', True),
    ('shop.example', 'login.shop.example', True),
    ('myshop.example', 'shop.example', False),
])
def test_passkey_joins_its_account(book: LoginBook, site: str, rp_id: str, is_same: bool):
    """Пасскей встаёт к записи с тем же логином этого сайта, а не создаёт вторую."""
    login = save(book, site=site, login='ANN', password='Kq7')
    owner = book.add_passkey(passkey=make_passkey(rp_id=rp_id), profile=book.store.get_profile('shop'))
    assert (owner.login_id == login.login_id) is is_same
    assert len(book.list_logins()) == (1 if is_same else 2)
    assert 'shop' in book.get_login(owner.login_id).used_at_by_profile


def test_passkey_of_same_user_is_replaced(book: LoginBook):
    """Сайт создал для того же человека новый пасскей: старый больше не работает и не предлагается."""
    shop = book.store.get_profile('shop')
    for passkey_id in ('one', 'two'):
        book.add_passkey(passkey=make_passkey(passkey_id=passkey_id), profile=shop)
    book.add_passkey(passkey=make_passkey(passkey_id='bob', user_name='bob', user_id='Ym9i'), profile=shop)
    assert {passkey.passkey_id for _, passkey in book.list_passkeys('shop.example', shop)} == {'two', 'bob'}


def test_passkey_of_closed_login_stays_hidden(book: LoginBook):
    """Запись только для ads: в shop её пасскей не предлагается, и новый к ней не пристаёт."""
    save(book, profile_ids=['ads'], passkeys=[make_passkey()])
    shop = book.store.get_profile('shop')
    assert not book.list_passkeys('shop.example', shop)
    book.add_passkey(passkey=make_passkey(passkey_id='new'), profile=shop)
    assert len(book.list_logins()) == 2


def test_transfer_unites_same_account(book: LoginBook):
    """Второй перенос не плодит записей, профили получают здешние номера, более поздняя правка главнее."""
    known = save(book, password='', note='mine')
    later = utc_now() + timedelta(hours=1)
    taken = SiteLogin(
        site='shop.example', login='Ann', password='Kq7', two_factor=KEY, passkeys=[make_passkey()],
        used_at_by_profile={'there': later, 'gone': later}, changed_at=later,
    )
    for _ in range(2):
        counts = book.take([taken], id_by_id={'there': 'ads'})
        assert (counts.added_count, counts.united_count) == (0, 1)
    [login] = book.list_logins()
    assert (login.login_id, login.password, login.note, len(login.passkeys)) == (known.login_id, 'Kq7', 'mine', 1)
    assert list(login.used_at_by_profile) == ['ads']


@pytest.mark.parametrize('changes', [
    {'password': 'other'}, {'two_factor': TwoFactorKey(secret='GEZDGNBVGY3TQOJQ')}, {'login': 'bob'},
    {'site': 'other.example'}, {'profile_ids': ['there']},
])
def test_other_account_comes_beside(book: LoginBook, changes: dict):
    """Другой пароль, ключ, логин, сайт или круг профилей: здешняя запись цела, вторая стоит рядом."""
    known = save(book, password='Kq7', two_factor=KEY)
    counts = book.take([SiteLogin(**({'site': 'shop.example', 'login': 'ann'} | changes))], id_by_id={})
    assert (counts.added_count, counts.united_count) == (1, 0)
    assert book.get_login(known.login_id).password == 'Kq7'


def test_limit_of_unknown_profile_stays(book: LoginBook):
    """Запись была только для профиля, которого здесь нет: она не становится доступной всем."""
    book.take([SiteLogin(site='shop.example', login='ann', profile_ids=['there'])], id_by_id={})
    [login] = book.list_logins()
    assert login.is_limited
    assert not book.list_for_profile(book.store.get_profile('shop'))


def test_table_twice_changes_nothing(book: LoginBook):
    """Таблица показывает до записи, что изменит, пустые клетки ничего не стирают, повтор ничего не меняет."""
    save(book, login='ann', password='old', note='mine')
    save(book, login='bob', password='same')
    rows = [
        SiteLogin(site='shop.example', login='ANN', password='new', two_factor=KEY),
        SiteLogin(site='shop.example', login='bob', password='same'),
        SiteLogin(site='shop.example', login='eve', password='Kq7'),
        SiteLogin(site='shop.example', login='eve', password='Kq7'),
        SiteLogin(site='forum.example', password='only'),
    ]
    assert book.compare(rows) == [LoginChange.CHANGED, LoginChange.SAME, LoginChange.NEW, LoginChange.SAME, LoginChange.NEW]
    book.take_table(rows)
    assert set(book.compare(rows)) == {LoginChange.SAME}
    assert [(login.login, login.password, login.note) for login in book.list_logins()] == [
        ('', 'only', ''), ('ann', 'new', 'mine'), ('bob', 'same', ''), ('eve', 'Kq7', ''),
    ]


def test_file_of_all_logins(book: LoginBook, tmp_path: Path):
    """Файл со всеми доступами на другом компьютере даёт то же самое, повтор ничего не добавляет."""
    save(book, login='ann', password='Kq7', two_factor=KEY, passkeys=[make_passkey()])
    save(book, login='bob', profile_ids=['shop'])
    path = tmp_path / 'file.json'
    assert book.export_file(path, PASSWORD) == 2
    other = LoginBook(Store(tmp_path / 'other'))
    assert [other.import_file(path, PASSWORD)[:2] for _ in range(2)] == [(2, 0), (0, 2)]
    assert [(login.login, login.password, len(login.passkeys)) for login in other.list_logins()] == [('ann', 'Kq7', 1), ('bob', '', 0)]


@pytest.mark.parametrize(('host', 'has_key'), [
    ('shop.example', True), ('accounts.shop.example', True), ('dropbox.com', False), ('two.example', False),
])
def test_key_of_host(book: LoginBook, host: str, has_key: bool):
    """Ключ берётся для своего сайта, а из двух аккаунтов одного сайта приложение не выбирает."""
    save(book, two_factor=KEY)
    save(book, site='x.com', two_factor=KEY)
    for name in ('ann', 'bob'):
        save(book, site='two.example', login=name, two_factor=KEY)
    assert bool(book.find_two_factor(host=host, logins=book.list_logins())) is has_key
