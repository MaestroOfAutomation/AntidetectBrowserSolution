"""Файл доступов: на диске всё зашифровано, а человек не теряет к нему дорогу."""
import contextlib
import json
import os
import shutil
import stat
import sys
from datetime import datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from antidetect.constants import BACKUP_PATTERNS, LOGINS_PASSWORD_ENV
from antidetect.login_vault import DamagedVaultError, LockedVaultError, LoginVault, LoginVaultError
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


def test_computer_without_keychain_uses_file(store: Store, keychain):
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
    assert damaged.restore(name.name) == (1, 0)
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


def put_copy(vault: LoginVault, name: str):
    """Кладёт нынешний файл в копии под прошлым временем."""
    vault.copies_path.mkdir(exist_ok=True)
    shutil.copyfile(vault.path, vault.copies_path / f'{name}.json')


def test_copies_of_two_weeks_stay(vault: LoginVault):
    """Первая правка дня бережёт вчерашний файл, старше двух недель копий нет, у каждой время и число записей."""
    for day in range(1, 21):
        put_copy(vault, name=f'2026-11-{day:02} 10-15-03')
    for note in ('one', 'two'):
        with vault.change() as records:
            records.logins[0].note = note
    copies = vault.list_copies()
    assert (len(copies), copies[-1].made_at) == (14, datetime(2026, 11, 8, 10, 15, 3))
    assert copies[0].name.startswith(f'{datetime.now():%Y-%m-%d} ')
    assert {copy.login_count for copy in copies} == {1}


def test_copy_keeps_later_logins(vault: LoginVault):
    """Возврат к копии: старые записи прежние, новые и их пасскеи остаются, ответ говорит, что вышло на самом деле."""
    with vault.change() as records:
        records.logins.append(make_login(site='gone.example', passkeys=[]))
    put_copy(vault, name='2026-11-01 10-15-03')
    passkey = Passkey(passkey_id='later', rp_id='shop.example', user_id='dQ', private_key='a2V5')
    with vault.change() as records:
        records.logins = [
            records.logins[0].model_copy(update={'password': 'broken', 'passkeys': [*records.logins[0].passkeys, passkey]}),
            make_login(site='later.example', passkeys=[]),
        ]
    before = len(vault.list_copies())
    assert vault.restore('2026-11-01 10-15-03') == (1, 1)
    assert [(login.site, login.password, len(login.passkeys)) for login in vault.read().logins] == [
        ('shop.example', 'Kq7-violet', 2), ('gone.example', 'Kq7-violet', 0), ('later.example', 'Kq7-violet', 0),
    ]
    assert len(vault.list_copies()) == before + 1
    assert vault.restore('2026-11-01 10-15-03') == (0, 0)


def test_restore_can_be_undone(vault: LoginVault):
    """Нынешнее состояние перед возвратом тоже копия: второй возврат приводит туда, откуда начали."""
    put_copy(vault, name='2026-11-01 10-15-03')
    with vault.change() as records:
        records.logins[0].password = 'newer'
    vault.restore('2026-11-01 10-15-03')
    assert vault.read().logins[0].password == 'Kq7-violet'
    assert vault.restore(vault.list_copies()[0].name) == (0, 1)
    assert vault.read().logins[0].password == 'newer'


def test_start_anew_keeps_closed_file(vault: LoginVault, keychain):
    """Доступов больше не открыть: страница пуста, а закрытый файл ждёт среди копий, сколько бы их ни было."""
    keys = dict(keychain.key_by_id)
    keychain.key_by_id.clear()
    closed = open_again(vault)
    closed.start_anew()
    assert (closed.determine_state().problem, list_sites(closed)) == ('', [])
    with closed.change() as records:
        records.logins.append(make_login(site='new.example'))
    closed.copy_count = 1
    put_copy(closed, name='2026-11-01 10-15-03')
    closed._save_copy()
    [locked] = [copy for copy in closed.list_copies() if copy.login_count is None]
    keychain.key_by_id.update(keys)
    assert open_again(vault).restore(locked.name) == (1, 0)
    assert sorted(list_sites(open_again(vault))) == ['new.example', 'shop.example']


def test_copy_opens_after_new_start_without_keychain(store: Store, keychain):
    """Linux и Docker: файл испорчен, человек начал заново, а вчерашняя копия открывается своим прежним ключом."""
    keychain.is_broken = True
    vault = LoginVault(store)
    with vault.change() as records:
        records.logins.append(make_login())
    put_copy(vault, name='2026-11-01 10-15-03')
    vault.path.write_text('{"kind": "abs-lo')
    damaged = open_again(vault)
    damaged.start_anew()
    with damaged.change() as records:
        records.logins.append(make_login(site='new.example'))
    assert open_again(vault).restore('2026-11-01 10-15-03') == (1, 0)
    assert sorted(list_sites(open_again(vault))) == ['new.example', 'shop.example']


def test_killed_save_leaves_nothing(vault: LoginVault):
    """Процесс убит посреди записи: следующая запись убирает половины файлов, и в папке, и среди копий."""
    vault.copies_path.mkdir(exist_ok=True)
    halves = [vault.folder / '.tmp-x7k2', vault.copies_path / '.tmp-y8m3']
    for half in halves:
        half.write_text('sealed')
    with vault.change() as records:
        records.logins[0].password = 'newer'
    assert not [half for half in halves if half.exists()]
    assert open_again(vault).read().logins[0].password == 'newer'


@pytest.mark.parametrize('vault_id', ['', '../../evil', 'a" -s other', '0123456789ABCDEF', '0123456789abcdef\n'])
def test_foreign_id_is_refused(vault: LoginVault, vault_id: str):
    """Номер хранилища из чужого файла идёт в команду связки ключей и в имя файла: берётся только свой вид."""
    vault.path.write_text(vault.vault.model_copy(update={'vault_id': vault_id}).model_dump_json())
    assert open_again(vault).determine_state().is_damaged


def test_wrong_field_is_not_quoted():
    """Запись новой версии с другим видом поля: ошибка называет поле, а его содержимого в журнале нет."""
    content = make_login().model_dump_json().replace('"password":"Kq7-violet"', '"password":["Kq7-violet"]')
    with pytest.raises(ValidationError) as error:
        LoginRecords.model_validate_json(f'{{"logins": [{content}]}}')
    assert 'logins.0.password' in str(error.value)
    assert 'violet' not in str(error.value)


def test_change_with_error_saves_nothing(vault: LoginVault):
    """Ошибка посреди правки не оставляет половину."""
    content = vault.path.read_bytes()
    with contextlib.suppress(ZeroDivisionError), vault.change() as records:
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
