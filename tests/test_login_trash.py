"""Корзина логинов и пасскеев: возврат, срок и удаление навсегда вместе с копиями."""
import shutil
from datetime import timedelta
from pathlib import Path

import pytest

from antidetect.login_trash import LoginTrash
from antidetect.logins import LoginBook, LoginNotFoundError
from antidetect.manager import ProfileManager
from antidetect.store import Store
from antidetect.structures import DeletedLogin, Passkey, Profile, SiteLogin

PASSWORD = 'Kq7-violet'


@pytest.fixture
def trash(store: Store) -> LoginTrash:
    """Корзина над доступами с одним профилем."""
    store.save_profile(Profile(profile_id='shop', name='Shop'))

    return LoginTrash(LoginBook(store))


def add_login(trash: LoginTrash, *passkey_ids: str, **changes) -> SiteLogin:
    """Сохраняет аккаунт shop.example с пасскеями."""
    passkeys = [
        Passkey(passkey_id=passkey_id, rp_id='shop.example', user_id=passkey_id, private_key='a2V5')
        for passkey_id in passkey_ids
    ]
    login = SiteLogin(**({'site': 'shop.example', 'login': 'ann', 'password': PASSWORD, 'passkeys': passkeys} | changes))
    trash.book.save_login(login)

    return login


def read_passkeys(trash: LoginTrash) -> list[tuple[str, list[str]]]:
    """Логины и пасскеи каждой живой записи."""
    return [
        (login.login, [passkey.passkey_id for passkey in login.passkeys])
        for login in trash.book.list_logins()
    ]


def put_copy(trash: LoginTrash, name: str = '2026-11-01 10-15-03') -> Path:
    """Кладёт нынешний файл в копии под прошлым временем."""
    vault = trash.book.vault
    vault.copies_path.mkdir(exist_ok=True)
    copy_path = vault.copies_path / f'{name}.json'
    shutil.copyfile(vault.path, copy_path)

    return copy_path


def set_age(trash: LoginTrash, deleted_id: str, age: timedelta):
    """Делает удалённое старше."""
    with trash.book.vault.change() as records:
        for deleted in records.deleted:
            if deleted.deleted_id == deleted_id:
                deleted.deleted_at -= age


def test_login_added_and_deleted_today_comes_back(trash: LoginTrash):
    """Ни одной копии ещё нет, а удалённый логин с пасскеем и паролем возвращается целым."""
    login = add_login(trash, 'key')
    deleted_id = trash.delete_login(login.login_id)
    profile = trash.book.store.get_profile('shop')
    assert (trash.book.list_logins(), trash.book.list_passkeys('shop.example', profile=profile)) == ([], [])
    with pytest.raises(LoginNotFoundError):
        trash.book.get_login(login.login_id)
    trash.restore(deleted_id)
    [restored] = trash.book.list_logins()
    assert restored.model_dump(exclude={'changed_at'}) == login.model_dump(exclude={'changed_at'})
    assert trash.list_deleted() == []
    with pytest.raises(LoginNotFoundError):
        trash.restore(deleted_id)


def test_deleted_is_encrypted_and_stays_here(trash: LoginTrash):
    """Удалённое лежит в том же зашифрованном файле и не уходит ни в файл переноса, ни в текст записи."""
    deleted_id = trash.delete_login(add_login(trash, 'key').login_id)
    assert not trash.book.list_for_profile(trash.book.store.get_profile('shop'))
    # В зашифрованном тексте три буквы подряд попадаются случайно, а кавычек в нём не бывает.
    words = (b'"ann"', PASSWORD.encode(), b'shop.example')
    for path in trash.book.vault.path.parent.rglob('*.json'):
        assert not any(word in path.read_bytes() for word in words)
    [deleted] = trash.list_deleted()
    assert (deleted.deleted_id, PASSWORD in repr(deleted)) == (deleted_id, False)


@pytest.mark.parametrize('is_account_gone', [False, True])
def test_passkey_comes_back_to_its_account(trash: LoginTrash, is_account_gone: bool):
    """Пасскей возвращается в свой аккаунт, а если и того уже нет, то с именем аккаунта и без чужого пароля."""
    login = add_login(trash, 'one', 'two')
    deleted_id = trash.delete_passkey(login_id=login.login_id, passkey_id='one')
    assert read_passkeys(trash) == [('ann', ['two'])]
    if is_account_gone:
        trash.delete_login(login.login_id)
    trash.restore(deleted_id)
    [(name, passkeys)] = read_passkeys(trash)
    assert (name, sorted(passkeys)) == ('ann', ['one'] if is_account_gone else ['one', 'two'])
    assert trash.book.list_logins()[0].password == ('' if is_account_gone else PASSWORD)


@pytest.mark.parametrize(('password', 'passkeys'), [
    ('', [('ann', ['key'])]),
    ('new', [('ann', []), ('ann', ['key'])]),
])
def test_account_made_anew_loses_nothing(trash: LoginTrash, password: str, passkeys: list[tuple[str, list[str]]]):
    """Удалил, завёл такой же и вернул старый: они сходятся в один, а с другим паролем остаются оба."""
    deleted_id = trash.delete_login(add_login(trash, 'key').login_id)
    add_login(trash, password=password)
    trash.restore(deleted_id)
    assert read_passkeys(trash) == passkeys


def test_passkey_brings_no_old_limit(trash: LoginTrash):
    """Аккаунт за это время открыли всем профилям: вернувшийся пасскей его снова не ограничивает."""
    login = add_login(trash, 'key', profile_ids=['shop'])
    deleted_id = trash.delete_passkey(login_id=login.login_id, passkey_id='key')
    trash.book.save_login(trash.book.get_login(login.login_id).model_copy(update={'profile_ids': []}))
    trash.restore(deleted_id)
    [restored] = trash.book.list_logins()
    assert (restored.profile_ids, len(restored.passkeys)) == ([], 1)


def test_replaced_passkey_goes_to_trash(trash: LoginTrash):
    """Сайт сделал новый пасскей тому же человеку: прежний ещё месяц можно вернуть."""
    login = add_login(trash, 'one')
    passkey = login.passkeys[0].model_copy(update={'passkey_id': 'fresh'})
    trash.book.add_passkey(passkey=passkey, profile=trash.book.store.get_profile('shop'))
    assert read_passkeys(trash) == [('ann', ['fresh'])]
    assert [deleted.login.passkeys[0].passkey_id for deleted in trash.list_deleted()] == ['one']


def test_erase_clears_copies(trash: LoginTrash):
    """«Удалить навсегда» стирает и из копий: возврат копии ни логин, ни пасскей не приносит, соседние целы."""
    keep = add_login(trash, 'keep', login='bob')
    login = add_login(trash, 'key')
    copy_path = put_copy(trash)
    ids = [
        trash.delete_login(login.login_id),
        trash.delete_passkey(login_id=keep.login_id, passkey_id='keep'),
    ]
    put_copy(trash, name='2026-11-02 10-15-03')
    assert trash.erase(ids) == 0
    assert (trash.list_deleted(), read_passkeys(trash)) == ([], [('bob', [])])
    for copy in trash.book.vault.list_copies():
        trash.book.vault.restore(copy.name)
        assert (trash.list_deleted(), read_passkeys(trash)) == ([], [('bob', [])])
    assert copy_path.exists()


def test_erase_counts_closed_copies(trash: LoginTrash):
    """Копию с чужим ключом здесь не открыть: их число возвращается, чтобы окно не обещало лишнего."""
    deleted_id = trash.delete_login(add_login(trash).login_id)
    put_copy(trash).write_text('{"kind": "abs-logins"', encoding='utf-8')
    assert trash.erase([deleted_id]) == 1


def test_erase_spares_what_is_back(trash: LoginTrash):
    """Аккаунт вернулся из копии, пока лежал в корзине: стирание корзины его живую запись не трогает."""
    login = add_login(trash, 'key')
    put_copy(trash)
    deleted_id = trash.delete_login(login.login_id)
    trash.book.vault.restore('2026-11-01 10-15-03')
    trash.erase([deleted_id])
    assert (trash.list_deleted(), read_passkeys(trash)) == ([], [('ann', ['key'])])


@pytest.mark.parametrize(('age', 'count'), [(timedelta(days=29), 0), (timedelta(days=31), 1)])
async def test_trash_of_month(tmp_path: Path, age: timedelta, count: int):
    """Срок тот же, что у профилей: тридцать дней, дальше логин стирается сам."""
    trash = ProfileManager(tmp_path).login_trash
    deleted_id = trash.delete_login(add_login(trash).login_id)
    set_age(trash, deleted_id=deleted_id, age=age)
    assert trash.clean() == count
    assert len(trash.list_deleted()) == 1 - count


def test_older_file_has_no_trash():
    """Файл прошлой сборки без корзины читается."""
    assert DeletedLogin(login=SiteLogin(site='shop.example')).is_passkey is False
