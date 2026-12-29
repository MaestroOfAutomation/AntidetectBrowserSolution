"""Папки импорта: идущий импорт другой копии приложения цел, а от убитого не остаётся чужих входов."""
import errno
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from antidetect.import_folders import ImportFolders
from antidetect.manager import ProfileManager
from antidetect.structures import Profile

DAY_S = 86_400
# Другая копия приложения посреди импорта: папка создана, часть файлов записана.
OTHER_IMPORT = """
import sys
from pathlib import Path
from antidetect.import_folders import ImportFolders
from antidetect.store import Store

folder = Path(sys.argv[1]) / 'profiles' / 'ab12cd34'
mark_file = ImportFolders(Store(Path(sys.argv[1]))).create(folder)
(folder / 'two-factor.json').write_text('key')
print(flush=True)
input()
"""


@pytest.fixture
def manager(tmp_path: Path) -> ProfileManager:
    """Менеджер с пустой папкой данных."""
    return ProfileManager(tmp_path / 'data')


@pytest.fixture
def folder(manager: ProfileManager) -> Path:
    """Место для папки импорта."""
    return manager.store.profiles_path / 'ab12cd34'


def list_left(manager: ProfileManager) -> list[str]:
    """Что осталось в папках профилей и переноса."""
    data_path = manager.store.data_path

    return sorted(str(path.relative_to(data_path)) for name in ('profiles', 'transfers') for path in (data_path / name).glob('*'))


def test_import_of_other_app_goes_on(manager: ProfileManager, folder: Path):
    """Пока другой процесс импортирует, его папка цела, сколько бы ей ни было, а после kill -9 её сразу нет."""
    command = [sys.executable, '-c', OTHER_IMPORT, str(manager.store.data_path)]
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as program:
        program.stdout.readline()
        os.utime(folder / 'importing', (time.time() - 9 * DAY_S,) * 2)
        manager.leftovers.delete_all()
        assert (folder / 'two-factor.json').exists()
        program.kill()
    # python.exe из venv на Windows только запускает настоящий Python, и тот умирает чуть позже.
    for _ in range(50):
        manager.leftovers.delete_all()
        if not list_left(manager):
            break
        time.sleep(0.1)
    assert list_left(manager) == []


def test_import_of_this_app_goes_on(manager: ProfileManager, folder: Path):
    """Второй импорт в том же окне не трогает папку первого."""
    folders = ImportFolders(manager.store)
    mark_file = folders.create(folder)
    ImportFolders(manager.store).delete_cut()
    assert folder.exists()
    folders.drop(folder=folder, mark_file=mark_file)
    assert list_left(manager) == []


def test_saved_profile_only_loses_mark(manager: ProfileManager):
    """Процесс убит сразу после записи профиля: профиль целый, уходит одна отметка."""
    profile = Profile(name='Whole')
    folder = manager.store.determine_profile_path(profile)
    ImportFolders(manager.store).create(folder).close()
    manager.store.save_profile(profile)
    manager.leftovers.delete_all()
    assert [path.name for path in folder.iterdir()] == ['profile.json']


@pytest.mark.parametrize('place', ['another computer', 'garbage in the mark', 'no locks'])
def test_unknown_import_waits_day(manager: ProfileManager, folder: Path, monkeypatch: pytest.MonkeyPatch, place: str):
    """Чей импорт, не узнать: другой компьютер, битая отметка или диск без блокировок. Папку стирают через сутки."""
    ImportFolders(manager.store).create(folder).close()
    if place == 'another computer':
        monkeypatch.setattr('antidetect.import_folders.socket.gethostname', lambda: 'other')
    elif place == 'garbage in the mark':
        (folder / 'importing').write_bytes(b'\xff\xfe\x00\x81')
    else:
        def fail(*_: object):
            raise OSError(errno.ENOTSUP, 'Operation not supported')

        monkeypatch.setattr(ImportFolders, '_lock', fail)
    manager.leftovers.delete_all()
    assert folder.exists()
    os.utime(folder / 'importing', (time.time() - DAY_S - 9,) * 2)
    manager.leftovers.delete_all()
    assert list_left(manager) == []


def test_killed_cleanup_is_finished(manager: ProfileManager):
    """Уборку саму убили на полпути: следующая дотирает остаток, хотя отметки в нём уже нет."""
    left_path = manager.store.data_path / 'transfers' / 'cut-1a2b3c4d'
    (left_path / 'browser').mkdir(parents=True)
    ImportFolders(manager.store).delete_cut()
    assert list_left(manager) == []
