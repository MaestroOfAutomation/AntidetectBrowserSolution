"""Файл под паролем: открывается целиком или не открывается вовсе."""
import base64
import json
import sys
from pathlib import Path

import pytest

from antidetect.constants import SEALED_COMPUTER_FORMAT, SEALED_CONFIG_FORMAT, SEALED_FILE_FORMAT
from antidetect.sealed_file import (
    FileKeys,
    NewerFileError,
    SealedFileError,
    SealedReader,
    SealedWriter,
    WrongPasswordError,
)
from tests.transfer_files import PASSWORD, Damage, quicken_keys, read_all

CHUNK = 1 << 20
SEALED = CHUNK + 16


@pytest.fixture(autouse=True)
def quick_keys(monkeypatch: pytest.MonkeyPatch):
    """Ключ из пароля за миллисекунду."""
    quicken_keys(monkeypatch)


def seal(path: Path, content: bytes, password: str = PASSWORD) -> Path:
    """Файл под паролем с этими байтами."""
    sealed = SealedWriter(path=path, password=password, version='5.4.0')
    for start in range(0, len(content), 700_001):
        sealed.write(content[start:start + 700_001])
    sealed.finish()

    return path


def change_head(**changes) -> Damage:
    """Меняет поля открытой первой строки, остальное прежнее."""

    def change(content: bytes) -> bytes:
        head, _, rest = content.partition(b'\n')

        return json.dumps(json.loads(head) | changes, separators=(',', ':')).encode() + b'\n' + rest

    return change


def change_body(change: Damage) -> Damage:
    """Меняет зашифрованную часть."""

    def change_file(content: bytes) -> bytes:
        head, _, rest = content.partition(b'\n')

        return head + b'\n' + change(rest)

    return change_file


@pytest.mark.parametrize('size', [0, 1, CHUNK - 1, CHUNK, CHUNK + 1, 3 * CHUNK])
def test_content_comes_back(tmp_path: Path, size: int):
    """Любой размер, и ровно по границе куска: байты те же, в самом файле их не видно."""
    content = (b'login-of-ann ' * (size // 13 + 1))[:size]
    path = seal(tmp_path / 'file', content)
    assert read_all(path) == content
    assert b'login-of-ann' not in path.read_bytes()
    if sys.platform != 'win32':
        assert path.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize(('damage', 'error', 'reason'), [
    pytest.param(lambda _: b'', SealedFileError, 'not a file of Export with logins', id='empty'),
    pytest.param(lambda _: b'PK\x03\x04' + b'\x00' * 9000, SealedFileError, 'not a file of', id='zip'),
    pytest.param(lambda _: b'{"kind": "abs-config", "version": "5.4.0"}', SealedFileError, 'not a file of', id='config'),
    pytest.param(change_head(kind='other'), SealedFileError, 'not a file of', id='kind'),
    pytest.param(change_head(format_number=4, version='99.0.0'), NewerFileError, 'from version 99.0.0: update the app', id='format'),
    pytest.param(change_head(version='1.0.0'), SealedFileError, 'damaged or not whole', id='version'),
    pytest.param(change_head(salt='?'), SealedFileError, 'damaged or not whole', id='salt'),
    pytest.param(change_head(salt=base64.b64encode(b'0' * 32).decode()), WrongPasswordError, 'does not fit', id='other salt'),
    pytest.param(change_body(lambda body: b''), SealedFileError, 'damaged or not whole', id='only head'),
    pytest.param(change_body(lambda body: body[:SEALED]), SealedFileError, 'damaged or not whole', id='cut at chunk'),
    pytest.param(change_body(lambda body: body[:-1]), SealedFileError, 'damaged or not whole', id='cut'),
    pytest.param(change_body(lambda body: body + b'\x00'), SealedFileError, 'damaged or not whole', id='longer'),
    pytest.param(change_body(lambda body: body[:900] + bytes([body[900] ^ 1]) + body[901:]), SealedFileError, 'damaged or not whole', id='changed bit'),
    pytest.param(change_body(lambda body: body[SEALED:2 * SEALED] + body[:SEALED] + body[2 * SEALED:]), SealedFileError, 'damaged or not whole', id='swapped'),
    pytest.param(change_body(lambda body: body[SEALED:]), SealedFileError, 'damaged or not whole', id='first chunk lost'),
])
def test_bad_file_does_not_open(tmp_path: Path, damage: Damage, error: type[Exception], reason: str):
    """Чужой, обрезанный, переставленный или подменённый файл: понятная причина, а не часть содержимого."""
    path = seal(tmp_path / 'file', b'x' * (2 * CHUNK + 5))
    path.write_bytes(damage(path.read_bytes()))
    with pytest.raises(error, match=reason) as caught:
        read_all(path)
    assert type(caught.value) is error


@pytest.mark.parametrize(('format_number', 'has_settings'), [
    (SEALED_FILE_FORMAT, False),
    (SEALED_CONFIG_FORMAT, True),
    (SEALED_COMPUTER_FORMAT, True),
])
def test_first_bytes_tell_content(tmp_path: Path, format_number: int, has_settings: bool):
    """Настройки или профили: видно по началу файла, без пароля."""
    SealedWriter(path=tmp_path / 'file', password=PASSWORD, version='6.2.0', format_number=format_number).finish()
    start = (tmp_path / 'file').read_bytes()[:100]
    assert SealedReader.is_sealed(start)
    assert SealedReader.has_settings(start) is has_settings


@pytest.mark.parametrize('password', ['Correct horse', 'correct horse ', ''])
def test_wrong_password_is_named(tmp_path: Path, password: str):
    """Пароль не тот: так и сказано, а не «файл испорчен»."""
    path = seal(tmp_path / 'file', b'x')
    with pytest.raises(WrongPasswordError, match='The password does not fit this file'):
        read_all(path, password=password)


def test_password_of_other_keyboard_fits(tmp_path: Path):
    """Буква «й» одним знаком и двумя: пароль с Мака подходит на Windows."""
    path = seal(tmp_path / 'file', b'x', password='мой пароль')
    assert read_all(path, password='мои\u0306 пароль') == b'x'


def test_every_file_has_own_key(tmp_path: Path):
    """Один пароль и одно содержимое, а файлы разные: ключ каждого зависит от своей соли."""
    first, second = (seal(tmp_path / name, b'x' * 100).read_bytes() for name in ('one', 'two'))
    assert first.partition(b'\n')[2] != second.partition(b'\n')[2]


def test_dropped_file_is_deleted(tmp_path: Path):
    """Выгрузка сорвалась: недописанного файла нет."""
    sealed = SealedWriter(path=tmp_path / 'file', password=PASSWORD, version='5.4.0')
    sealed.write(b'x' * CHUNK * 2)
    sealed.drop()
    assert not list(tmp_path.iterdir())


def test_memory_holds_one_chunk(tmp_path: Path):
    """Большой файл читается и пишется кусками: в памяти не больше двух."""
    sealed = SealedWriter(path=tmp_path / 'file', password=PASSWORD, version='5.4.0')
    for _ in range(20):
        sealed.write(b'x' * CHUNK)
        assert len(sealed.waiting) <= CHUNK
    sealed.finish()
    reader = SealedReader(tmp_path / 'file')
    reader.unlock(PASSWORD)
    while reader.read(CHUNK):
        assert len(reader.opened) + len(reader.next_sealed) <= 2 * SEALED
    reader.close()


def test_password_is_slow_to_guess():
    """Настоящие числа scrypt не слабее 128 МБ на попытку, иначе украденный файл подберут."""
    numbers = {}

    def derive(_text: bytes, **options) -> bytes:
        numbers.update(options)

        return b'0' * 64

    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr('hashlib.scrypt', derive)
        FileKeys(password=PASSWORD, salt=b'0' * 32)
    assert (numbers['n'], numbers['r'], numbers['p']) == (2 ** 17, 8, 1)
