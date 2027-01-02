"""Файлы переноса для тестов: ключ считается быстро, содержимое можно подделать, не зная приложения."""
import hashlib
from collections.abc import Callable
from pathlib import Path

import pytest

import antidetect
from antidetect.constants import SEALED_CONFIG_FORMAT
from antidetect.profile_parts import PartWriter
from antidetect.sealed_file import SealedReader, SealedWriter
from antidetect.structures import PartKind

PASSWORD = 'correct horse'


def quicken_keys(monkeypatch: pytest.MonkeyPatch):
    """Ключ из пароля за миллисекунду: настоящие числа занимают 128 МБ и четверть секунды на каждый файл."""
    derive = hashlib.scrypt
    monkeypatch.setattr(hashlib, 'scrypt', lambda text, **options: derive(text, **(options | {'n': 2})))


def write_parts(path: Path, parts: list[tuple[str, bytes, str]], password: str = PASSWORD) -> Path:
    """Файл под паролем с этими записями: вид, содержимое, имя."""
    sealed = SealedWriter(path=path, password=password, version=antidetect.__version__)
    writer = PartWriter(sealed)
    for kind, content, name in parts:
        writer.write_content(kind=PartKind(kind), content=content, name=name)
    sealed.finish()

    return path


def write_config(path: Path, text: str, password: str = PASSWORD) -> Path:
    """Файл настроек 6.2: один текст под паролем, без профилей."""
    sealed = SealedWriter(path=path, password=password, version=antidetect.__version__, format_number=SEALED_CONFIG_FORMAT)
    sealed.write(text.encode())
    sealed.finish()

    return path


def read_all(path: Path, password: str = PASSWORD) -> bytes:
    """Всё содержимое файла под паролем."""
    sealed = SealedReader(path)
    try:
        sealed.unlock(password)
        content = b''
        while not sealed.is_at_end():
            content += sealed.read(1 << 20)

        return content

    finally:
        sealed.close()


def list_files(folder: Path) -> dict[str, bytes]:
    """Все файлы папки с содержимым, чтобы заметить любой след."""
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in folder.rglob('*') if path.is_file()}


Damage = Callable[[bytes], bytes]
