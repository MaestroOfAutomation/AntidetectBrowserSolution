"""Файл доступов: на диске всё зашифровано, а человек не теряет к нему дорогу."""
import json
import os
import shutil
import stat
import sys
from datetime import datetime
from pathlib import Path

import pytest

from antidetect.constants import BACKUP_PATTERNS, LOGINS_PASSWORD_ENV
from antidetect.login_vault import DamagedVaultError, LockedVaultError, LoginVault, LoginVaultError
from antidetect.logins import LoginBook
from antidetect.store import Store
from antidetect.structures import KeyPlace, LoginRecords, Passkey, SiteLogin, TwoFactorKey

SECRETS = ('Kq7-violet', 'JBSWY3DPEHPK3PXP', '1f4a-88b2', 'cHJpdmF0ZQ', 'ann@mail.example', 'shop.example')
PASSWORD = 'a long recovery password'


def make_login(**changes) -> SiteLogin:
    """Аккаунт со всеми видами секретов."""
    return SiteLogin(**({
        'site': 'shop.example',
        'login': 'ann@mail.example',
        'password': 'Kq7-violet',
        'two_factor': TwoFactorKey(secret='JBSWY3DPEHPK3PXP'),
        'backup_codes': ['1f4a-88b2'],
        'passkeys': [Passkey(passkey_id='key', rp_id='shop.example', user_id='dXNlcg', private_key='cHJpdmF0ZQ')],
    } | changes))


@pytest.fixture
def vault(store: Store) -> LoginVault:
    """Хранилище с одним аккаунтом."""
    vault = LoginVault(store)
    with vault.change() as records:
        records.logins.append(make_login())

    return vault


def open_again(vault: LoginVault) -> LoginVault:
    """То же хранилище глазами нового запуска приложения."""
    return LoginVault(vault.store)


def list_sites(vault: LoginVault) -> list[str]:
    """Сайты записей по порядку."""
    return [login.site for login in vault.read().logins]


def test_nothing_is_readable_on_disk(vault: LoginVault):
    """Ни в файле, ни в копии, ни в тексте объекта нет ни сайта, ни логина, ни секретов, и читает файл только хозяин."""
    vault.set_password(PASSWORD)
    with vault.change() as records:
        records.logins[0].note = 'x'
    paths = [path for path in vault.folder.rglob('*') if path.is_file()]
    assert len(paths) == 2
    for path in paths:
        text = path.read_text(encoding='utf-8')
        assert not [secret for secret in (*SECRETS, PASSWORD) if secret in text]
        if sys.platform != 'win32':
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
    shown = f'{vault.read()!r} {vault.vault!r} {vault.read().logins[0]}'
    assert not [secret for secret in SECRETS[:4] if secret in shown]


def test_new_start_opens_by_itself(vault: LoginVault, keychain):
    """Ключ лежит в хранилище системы: новый запуск ничего не спрашивает, рядом с файлом ключа нет."""
    state = open_again(vault).determine_state()
    assert (state.problem, state.has_password, state.place) == ('', False, KeyPlace.KEYCHAIN)
    assert [path.name for path in vault.folder.iterdir()] == ['vault.json']
    assert list(keychain.key_by_id) == [vault.vault.vault_id]


def test_computer_without_keychain_uses_a_file(store: Store, keychain):
    """Сервер без рабочего стола: ключ в файле рядом, и состояние об этом говорит."""
    keychain.is_broken = True
    vault = LoginVault(store)
    with vault.change() as records:
        records.logins.append(make_login())
    assert open_again(vault).determine_state().place is KeyPlace.FILE
    assert list_sites(open_again(vault)) == ['shop.example']


def test_docker_opens_with_password_of_env(store: Store, keychain, monkeypatch: pytest.MonkeyPatch):
    """Пароль в переменной: ключа в папке данных нет вовсе, а с чужим паролем доступы закрыты."""
    keychain.is_broken = True
    monkeypatch.setenv(LOGINS_PASSWORD_ENV, PASSWORD)
    vault = LoginVault(store)
    with vault.change() as records:
        records.logins.append(make_login())
    assert [path.name for path in vault.folder.iterdir()] == ['vault.json']
    assert list_sites(open_again(vault)) == ['shop.example']
    monkeypatch.setenv(LOGINS_PASSWORD_ENV, 'another password')
    assert 'recovery password' in open_again(vault).determine_state().problem


def test_moved_folder_opens_with_password(vault: LoginVault, keychain):
    """Папка на другом компьютере: пароль нужен один раз, дальше ключ есть и там."""
    vault.set_password(PASSWORD)
    keychain.key_by_id.clear()
    moved = open_again(vault)
    state = moved.determine_state()
    assert (state.is_damaged, state.has_password) == (False, True)
    with pytest.raises(LockedVaultError):
        moved.read()
    with pytest.raises(LoginVaultError):
        moved.unlock('wrong password')
    moved.unlock(PASSWORD)
    assert list_sites(moved) == ['shop.example']
    assert open_again(moved).determine_state().problem == ''


def test_closed_file_asks_keychain_once(vault: LoginVault, keychain):
    """Связка ключей закрыта: приложение спрашивает её один раз, а не каждую секунду, и снова по кнопке."""
    keychain.is_broken = True
    closed = open_again(vault)
    keychain.load_count = 0
    problems = {closed.determine_state().problem for _ in range(5)}
    assert (len(problems), keychain.load_count) == (1, 1)
    assert 'not on this computer' in problems.pop()
    keychain.is_broken = False
    assert closed.determine_state().problem
    closed.try_again()
    assert list_sites(closed) == ['shop.example']


def test_closed_file_is_not_overwritten(vault: LoginVault, keychain):
    """Закрытые доступы не меняются: ни новая запись, ни пароль не затирают файл, который человек ещё откроет."""
    content = vault.path.read_bytes()
    keychain.key_by_id.clear()
    closed = open_again(vault)
    with pytest.raises(LockedVaultError), closed.change() as records:
        records.logins.append(make_login())
    with pytest.raises(LockedVaultError):
        closed.set_password(PASSWORD)
    assert vault.path.read_bytes() == content


@pytest.mark.parametrize('content', ['', '{"kind": "abs-logins"', '[]', '{"kind": "other"}'])
def test_damaged_file_comes_back_from_copy(vault: LoginVault, content: str):
    """Испорченный файл назван, запись за прошлый день возвращается, испорченный остаётся среди копий."""
    with vault.change() as records:
        records.logins[0].password = 'newer'
    [name] = vault.list_copies()
    vault.path.write_text(content, encoding='utf-8')
    damaged = open_again(vault)
    assert damaged.determine_state().is_damaged
    damaged.restore(name)
    assert [login.password for login in open_again(vault).read().logins] == ['Kq7-violet']
    assert content in [path.read_text(encoding='utf-8') for path in vault.copies_path.iterdir()]


def test_sealed_text_is_checked(vault: LoginVault):
    """Подменённый байт не проходит незаметно: файл назван повреждённым или чужим, а не прочитан кое-как."""
    raw = json.loads(vault.path.read_text(encoding='utf-8'))
    raw['sealed'] = ('B' if raw['sealed'][0] == 'A' else 'A') + raw['sealed'][1:]
    vault.path.write_text(json.dumps(raw), encoding='utf-8')
    assert open_again(vault).determine_state().problem


def test_newer_file_waits_for_newer_app(vault: LoginVault):
    """Файл из будущей версии не трогаем."""
    raw = json.loads(vault.path.read_text(encoding='utf-8'))
    vault.path.write_text(json.dumps(raw | {'format_number': 9}), encoding='utf-8')
    assert 'newer version' in open_again(vault).determine_state().problem


def test_copies_of_two_weeks_stay(vault: LoginVault):
    """Первая правка дня бережёт вчерашний файл, старше двух недель копий нет."""
    vault.copies_path.mkdir(exist_ok=True)
    for day in range(1, 21):
        shutil.copyfile(vault.path, vault.copies_path / f'2026-11-{day:02}.json')
    for note in ('one', 'two'):
        with vault.change() as records:
            records.logins[0].note = note
    names = vault.list_copies()
    assert (len(names), names[0], names[-1]) == (14, f'{datetime.now():%Y-%m-%d}', '2026-11-08')


def test_copy_keeps_later_logins(vault: LoginVault):
    """Возврат к копии: старые записи прежние, добавленные позже остаются, а то, что было, лежит в новой копии."""
    vault.copies_path.mkdir(exist_ok=True)
    shutil.copyfile(vault.path, vault.copies_path / '2026-11-01.json')
    with vault.change() as records:
        records.logins[0].password = 'broken'
        records.logins.append(make_login(site='later.example'))
    vault.restore('2026-11-01')
    assert [(login.site, login.password) for login in vault.read().logins] == [
        ('shop.example', 'Kq7-violet'), ('later.example', 'Kq7-violet'),
    ]
    assert len(vault.list_copies()) == 3


def test_start_anew_keeps_closed_file(vault: LoginVault, keychain):
    """Доступов больше не открыть: страница пуста, а закрытый файл ждёт среди копий, если ключ вернётся."""
    keys = dict(keychain.key_by_id)
    keychain.key_by_id.clear()
    closed = open_again(vault)
    closed.start_anew()
    assert (closed.determine_state().problem, list_sites(closed)) == ('', [])
    with closed.change() as records:
        records.logins.append(make_login(site='new.example'))
    keychain.key_by_id.update(keys)
    closed.restore(closed.list_copies()[-1])
    assert sorted(list_sites(closed)) == ['new.example', 'shop.example']


def test_change_with_error_saves_nothing(vault: LoginVault):
    """Ошибка посреди правки не оставляет половину."""
    content = vault.path.read_bytes()
    with pytest.raises(ZeroDivisionError), vault.change() as records:
        records.logins.clear()
        raise ZeroDivisionError
    assert (vault.path.read_bytes(), list_sites(vault)) == (content, ['shop.example'])


def test_two_programs_see_each_other(vault: LoginVault):
    """Командная строка добавила запись, пока открыто окно: окно видит её и своей правкой не стирает."""
    other = open_again(vault)
    with other.change() as records:
        records.logins.append(make_login(site='cli.example'))
    assert list_sites(vault) == ['shop.example', 'cli.example']
    with vault.change() as records:
        records.logins.append(make_login(site='window.example'))
    assert list_sites(other) == ['shop.example', 'cli.example', 'window.example']


def test_exported_file_opens_anywhere(vault: LoginVault, tmp_path: Path, keychain):
    """Файл открывается только своим паролем и без ключа этого компьютера, коротким паролем не пишется."""
    path = tmp_path / 'logins.json'
    with pytest.raises(LoginVaultError, match='8 characters'):
        vault.export(path, 'short', vault.read())
    vault.export(path, PASSWORD, vault.read())
    keychain.key_by_id.clear()
    assert not [secret for secret in SECRETS if secret in path.read_text(encoding='utf-8')]
    elsewhere = LoginVault(Store(tmp_path / 'other'))
    assert elsewhere.open_file(path, PASSWORD).logins == [login.model_copy() for login in vault.read().logins]
    with pytest.raises(LoginVaultError):
        elsewhere.open_file(path, 'wrong password')
    with pytest.raises(LoginVaultError, match='has no password'):
        elsewhere.open_file(vault.path, PASSWORD)


def test_damaged_file_does_not_quote_itself(vault: LoginVault):
    """Ошибка разбора называет файл, а не его содержимое."""
    vault.path.write_text('{"sealed": ["Kq7-violet"]}', encoding='utf-8')
    with pytest.raises(DamagedVaultError) as error:
        open_again(vault).read()
    assert 'Kq7-violet' not in str(error.value)
    assert error.value.__cause__ is None


def test_backups_of_versions_leave_logins_out(vault: LoginVault):
    """Копия перед обновлением приложения доступов не берёт: у них свои копии."""
    copied = [path for pattern in BACKUP_PATTERNS for path in vault.store.data_path.glob(pattern)]
    assert not [path for path in copied if vault.folder in path.parents]


def test_empty_vault_leaves_no_file(store: Store):
    """Человек без доступов: чтение ничего не создаёт."""
    vault = LoginVault(store)
    assert (vault.read(), vault.determine_state().problem) == (LoginRecords(), '')
    assert not vault.folder.exists() or not os.listdir(vault.folder)
