import asyncio
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from antidetect.launcher import Launcher
from antidetect.leftovers import finish
from antidetect.library import LibraryLaunch
from antidetect.manager import ProfileManager
from antidetect.structures import Profile
from tests.conftest import run_program

FRESH_S = 5
OLD_S = 7200


@pytest.fixture
def manager(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ProfileManager:
    """Менеджер с одним профилем и со своей временной папкой."""
    (tmp_path / 'temp').mkdir()
    monkeypatch.setattr(tempfile, 'tempdir', str(tmp_path / 'temp'))
    profile_manager = ProfileManager(tmp_path / 'data')
    profile_manager.store.save_profile(Profile(name='Shop'))

    return profile_manager


def make_copy(path: Path, age_s: int):
    """Папка браузера с файлом входов, которую оставил убитый процесс."""
    (path / 'Default').mkdir(parents=True)
    (path / 'Default' / 'Cookies').write_text('login')
    os.utime(path, (time.time() - age_s,) * 2)


def list_names(path: Path) -> list[str]:
    """Имена в папке по алфавиту."""
    return sorted(child.name for child in path.iterdir())


def test_dead_copies_go(manager: ProfileManager, tmp_path: Path):
    """Удаляются старые копии проверок, скриптов и cookies и стёртые данные профиля, свежие и чужие папки остаются."""
    temp_path = tmp_path / 'temp'
    profile_path = manager.store.determine_profile_path(manager.store.find_profile('Shop'))
    make_copy(temp_path / 'antidetect-check-dead', age_s=OLD_S)
    make_copy(temp_path / 'antidetect-check-fresh', age_s=FRESH_S)
    make_copy(temp_path / 'antidetect-notes', age_s=OLD_S)
    make_copy(temp_path / 'antidetect-script-dead', age_s=OLD_S)
    make_copy(temp_path / 'antidetect-script-fresh', age_s=FRESH_S)
    make_copy(profile_path / 'browser', age_s=OLD_S)
    make_copy(profile_path / 'browser.old-1a2b', age_s=OLD_S)
    make_copy(profile_path / 'cookies-copy', age_s=OLD_S)
    make_copy(profile_path.parent / 'other' / 'cookies-copy', age_s=FRESH_S)
    manager.leftovers.delete_all()
    assert list_names(temp_path) == ['antidetect-check-fresh', 'antidetect-notes', 'antidetect-script-fresh']
    assert list_names(profile_path) == ['browser', 'profile.json']
    assert list_names(profile_path.parent / 'other') == ['cookies-copy']


def test_script_deletes_folders_of_killed_ones(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Скрипт убили через kill: cookies его браузера удаляет первый запуск следующего скрипта, свою папку тот не трогает."""
    monkeypatch.setattr(tempfile, 'tempdir', str(tmp_path))
    make_copy(tmp_path / 'antidetect-script-dead', age_s=OLD_S)
    make_copy(tmp_path / 'antidetect-script-fresh', age_s=FRESH_S)
    threads = set(threading.enumerate())
    launch = LibraryLaunch()
    launch.resolve_target()
    for thread in set(threading.enumerate()) - threads:
        thread.join()
    assert list_names(tmp_path) == sorted(['antidetect-script-fresh', launch.temp_path.name])
    launch.cleanup()
    assert list_names(tmp_path) == ['antidetect-script-fresh']


def test_copy_deleted_by_another_app(manager: ProfileManager, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Соседнее приложение удалило копию между списком и проверкой возраста: остальные удаляются."""
    temp_path = tmp_path / 'temp'
    make_copy(temp_path / 'antidetect-check-dead', age_s=OLD_S)
    copies = [temp_path / 'antidetect-check-gone', temp_path / 'antidetect-check-dead']
    monkeypatch.setattr(manager.leftovers, '_list_copies', lambda: copies)
    manager.leftovers.delete_all()
    assert not list_names(temp_path)


@pytest.mark.skipif(os.name == 'nt', reason='Chrome on Windows has no lock link')
def test_copy_with_running_browser_stays(manager: ProfileManager, tmp_path: Path):
    """В копии ещё работает браузер: она остаётся, сколько бы ей ни было."""
    copy_path = tmp_path / 'temp' / 'antidetect-check-long'
    make_copy(copy_path, age_s=OLD_S)
    with run_program(f'--user-data-dir={copy_path.resolve()}') as pid:
        (copy_path / 'SingletonLock').symlink_to(f'{os.uname().nodename}-{pid}')
        os.utime(copy_path, (time.time() - OLD_S,) * 2)
        manager.leftovers.delete_all()
    assert copy_path.exists()


@pytest.mark.parametrize('action', ['start', 'reset'])
async def test_fresh_cookies_copy_of_profile_goes(manager: ProfileManager, monkeypatch: pytest.MonkeyPatch, action: str):
    """Копия cookies от убитого процесса уходит при запуске профиля и вместе с его данными, даже свежая."""
    profile = manager.store.find_profile('Shop')
    copy_path = manager.store.determine_profile_path(profile) / 'cookies-copy'
    make_copy(copy_path, age_s=FRESH_S)

    async def launch(_, **options):
        raise OSError('no browser')

    monkeypatch.setattr(Launcher, 'launch', launch)
    if action == 'start':
        with pytest.raises(OSError, match='no browser'):
            await manager.start(profile.profile_id)
    else:
        await manager.reset_browser_data(profile.profile_id)
    assert not copy_path.exists()


async def test_finish_gives_outcome():
    """Работа, которую нельзя бросить, отдаёт свой итог, а её ошибка доходит как есть."""
    async def count() -> int:
        return 5

    async def fail():
        raise OSError('No space left on device')

    assert await finish(count()) == 5
    with pytest.raises(OSError, match='No space left'):
        await finish(fail())


async def test_finish_outlives_cancel():
    """Отменили дважды: работа всё равно дошла до конца, и отмена видна тому, кто ждал."""
    is_begun = asyncio.Event()
    gate = asyncio.Event()
    steps: list[str] = []

    async def write():
        is_begun.set()
        await gate.wait()
        steps.append('written')

    waiting = asyncio.create_task(finish(write()))
    await is_begun.wait()
    for _ in range(2):
        waiting.cancel()
        await asyncio.sleep(0)
    assert not waiting.done()
    gate.set()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    assert steps == ['written']


@pytest.mark.parametrize(('pgrep_code', 'left'), [
    (1, ['code_sign_clone.fresh1']),
    (0, ['code_sign_clone.dead01', 'code_sign_clone.fresh1']),
])
def test_clones_of_abs_go(manager: ProfileManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pgrep_code: int, left: list[str]):
    """Копии abs.app от убитых браузеров удаляются, только пока не открыт ни один ABS: чья копия, узнать нельзя."""
    clones_path = tmp_path / 'X' / 'io.github.maestroofautomation.abs.code_sign_clone'
    make_copy(clones_path / 'code_sign_clone.dead01', age_s=OLD_S)
    make_copy(clones_path / 'code_sign_clone.fresh1', age_s=FRESH_S)
    monkeypatch.setattr(sys, 'platform', 'darwin')
    monkeypatch.setattr(os, 'confstr', lambda name: f'{tmp_path}/T/', raising=False)
    monkeypatch.setattr(subprocess, 'run', lambda command, **options: subprocess.CompletedProcess(command, pgrep_code))
    app_copies = manager.leftovers._list_app_copies()
    manager.leftovers._delete_stale(app_copies)
    assert list_names(clones_path) == left
