import json
import os
import subprocess
import sys
import time
from datetime import timedelta
from pathlib import Path

import pytest

from antidetect.constants import (
    BROWSER_DIR,
    IMPORT_MARK_FILE,
    PROFILE_FILE,
    TRASH_DIR,
    TRASH_FILE,
    TRASHED_FOLDER_BUSY_TEXT,
)
from antidetect.gui.formatter import Formatter
from antidetect.manager import ProfileManager, ProfileOpenElsewhereError
from antidetect.metal_cache import MetalCache
from antidetect.profiles import Profiles
from antidetect.store import ProfileNotFoundError, Store
from antidetect.structures import BrowserKind, Profile, ProfileFields, utc_now
from antidetect.trash import (
    DamagedProfileError,
    NotInTrashError,
    Trash,
    TrashBusyError,
)
from tests.conftest import add_browser_data, rewrite_as_2_10, run_program
from tests.test_store import add_proxy, open_store


def add_profile(manager: ProfileManager, name: str = 'Shop', **fields) -> Profile:
    """Профиль с cookies, данными сайта и кэшами, каким он остаётся после работы браузера."""
    profile = manager.store.save_profile(Profile(name=name, **fields))
    browser_path = add_browser_data(manager.store, profile)
    for file_name in (
        'Default/Cookies',
        'Default/IndexedDB/site/1.log',
        'Default/Service Worker/CacheStorage/1',
        'Default/Cache/Cache_Data/f_000001',
        'Default/Code Cache/js/1',
        'GraphiteDawnCache/data_0',
    ):
        path = browser_path / file_name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('x' * 1000, encoding='utf-8')

    return profile


def set_deleted_at(manager: ProfileManager, trash_id: str, age: timedelta):
    """Сдвигает время удаления в прошлое."""
    path = manager.trash.path / trash_id / TRASH_FILE
    path.write_text(json.dumps({'deleted_at': (utc_now() - age).isoformat()}), encoding='utf-8')


async def test_deleted_profile_comes_back_whole(tmp_path: Path):
    """Удалённый профиль исчезает из списка без кэшей и возвращается с cookies, настройками и тем же id."""
    manager = ProfileManager(tmp_path)
    profile = add_profile(manager, tags=['shop'], notes='до марта', start_urls=['https://a.example/'])
    trash_id = await manager.delete_profile(profile.profile_id)
    assert trash_id == profile.profile_id
    assert manager.store.list_profiles() == open_store(tmp_path).list_profiles() == []
    [trashed] = manager.trash.list_profiles()
    browser_path = manager.trash.path / trash_id / 'browser'
    assert trashed.name == 'Shop'
    assert trashed.expires_at - trashed.deleted_at == timedelta(days=30)
    assert trashed.size_bytes > 3000
    assert not list(browser_path.rglob('*Cache'))
    restored = await manager.restore_profile('shop')
    assert restored.changes == []
    assert restored.profile == profile
    assert open_store(tmp_path).list_profiles() == [profile]
    browser_path = manager.store.determine_browser_path(profile)
    assert (browser_path / 'Default/Cookies').exists()
    assert (browser_path / 'Default/IndexedDB/site/1.log').exists()
    assert (browser_path / 'Default/Service Worker/CacheStorage/1').exists()
    assert not (browser_path.parent / TRASH_FILE).exists()
    assert manager.trash.list_profiles() == []


async def test_restore_twice_in_one_program(tmp_path: Path):
    """Удалить и вернуть можно сколько угодно раз, время файла при этом не меняется."""
    manager = ProfileManager(tmp_path)
    profile = add_profile(manager)
    for _ in range(3):
        await manager.delete_profile(profile.profile_id)
        with pytest.raises(ProfileNotFoundError):
            manager.store.get_profile(profile.profile_id)
        await manager.restore_profile(profile.profile_id)
        assert manager.store.get_profile('Shop') == profile


@pytest.mark.parametrize('is_from_2_10', [False, True])
async def test_restore_with_taken_name_and_port(tmp_path: Path, is_from_2_10: bool):
    """Имя и порт прокси заняли новые профили: старый получает другие, и причина названа словами."""
    manager = ProfileManager(tmp_path)
    store = manager.store
    proxy_id = add_proxy(store, 'socks5://user:pass@203.0.113.5:1080-1081')
    profile = add_profile(manager, proxy_id=proxy_id, proxy_port=1080, sticky_session=True)
    if is_from_2_10:
        rewrite_as_2_10(store.determine_profile_path(profile) / PROFILE_FILE)
    await manager.delete_profile(profile.profile_id)
    with store.lock_ports(proxy_id) as free_ports:
        assert free_ports.is_free(port=1080, profile_id='new')
    store.save_profile(Profile(name='shop', proxy_id=proxy_id, proxy_port=1080))
    restored = await manager.restore_profile(profile.profile_id)
    assert restored.profile.name == 'Shop 2'
    assert restored.profile.proxy_port is None
    assert restored.changes == [
        'Another profile is called Shop now, so this one is Shop 2.',
        'Another profile has taken its port of the proxy, so its IP changes at the next start.',
    ]
    assert open_store(tmp_path).get_profile(profile.profile_id).proxy_port is None


async def test_restore_without_proxy_and_extension(tmp_path: Path):
    """Прокси удалён: профиль возвращается с тем же proxy_id и не откроется с настоящим IP. Расширения нет — сказано."""
    manager = ProfileManager(tmp_path)
    proxy_id = add_proxy(manager.store, 'socks5://203.0.113.5:1080')
    kept_path = manager.store.picked_extensions_path / 'kept'
    kept_path.mkdir(parents=True)
    (kept_path / 'manifest.json').write_text('{}', encoding='utf-8')
    profile = add_profile(manager, proxy_id=proxy_id, extension_names=['gone', 'kept'])
    await manager.delete_profile(profile.profile_id)
    manager.store.delete_proxies([proxy_id])
    restored = await manager.restore_profile(profile.profile_id)
    assert restored.profile.proxy_id == proxy_id
    assert restored.profile.extension_names == ['kept']
    assert restored.changes == [
        'Its proxy is deleted: choose another one before you open the profile.',
        'It opens without extensions that are deleted: gone.',
    ]


async def test_proxy_of_named_throwaway_survives_trash(tmp_path: Path):
    """Одноразовый профиль назвали и удалили: его прокси остаётся в списке и ждёт возвращения."""
    manager = ProfileManager(tmp_path)
    profile = manager.writer.create_profile(
        name='tmp',
        fields=ProfileFields(proxy='203.0.113.10:1080'),
        is_throwaway=True,
    )
    manager.store.update_profile(profile_id=profile.profile_id, changes={'name': 'Kept'})
    await manager.delete_profile(profile.profile_id)
    manager.store.delete_throwaway_proxies()
    restored = await manager.restore_profile('Kept')
    assert restored.changes == []
    assert restored.profile.proxy_id in manager.store.proxy_by_id


@pytest.mark.parametrize(
    ('is_throwaway', 'is_forever'),
    [(True, False), (False, True)],
)
async def test_delete_past_trash(tmp_path: Path, is_throwaway: bool, is_forever: bool):
    """Одноразовые профили и удаление навсегда корзину минуют."""
    manager = ProfileManager(tmp_path)
    profile = add_profile(manager, throwaway=is_throwaway)
    trash_id = await manager.delete_profile(profile.profile_id, is_forever=is_forever)
    assert trash_id is None
    assert manager.trash.list_profiles() == []
    assert not manager.store.determine_profile_path(profile).exists()


async def test_folder_of_1_x_stays(tmp_path: Path):
    """Профиль с папкой 1.x: в корзину идёт только его запись, папка и её кэши целы и после удаления навсегда."""
    manager = ProfileManager(tmp_path / 'data')
    old_path = tmp_path / 'old' / 'work'
    (old_path / 'Default' / 'Cache').mkdir(parents=True)
    profile = manager.store.save_profile(Profile(name='work', data_dir=str(old_path)))
    trash_id = await manager.delete_profile(profile.profile_id)
    restored = await manager.restore_profile(trash_id)
    assert restored.profile.data_dir == str(old_path)
    await manager.delete_profile(profile.profile_id)
    manager.trash.delete(trash_id)
    assert (old_path / 'Default' / 'Cache').is_dir()


async def test_days_in_trash_are_over(tmp_path: Path):
    """Через 30 дней профиль исчезает, более свежие остаются, недоделанное удаление доводится до конца."""
    manager = ProfileManager(tmp_path)
    for name, age in (('old', timedelta(days=31)), ('new', timedelta(days=29))):
        profile = add_profile(manager, name=name)
        trash_id = await manager.delete_profile(profile.profile_id)
        set_deleted_at(manager, trash_id=trash_id, age=age)
    (manager.trash.path / 'deleted-0a1b2c3d' / 'browser').mkdir(parents=True)
    assert manager.trash.clean() == 1
    [left] = manager.trash.list_profiles()
    assert left.name == 'new'
    assert left.size_bytes > 0
    assert [path.name for path in manager.trash.path.iterdir()] == [left.trash_id]


def test_trash_is_cleaned_without_window(tmp_path: Path):
    """Скрипт без окна: просроченный профиль стирается следующим удалением и чтением списка."""
    profiles = Profiles(tmp_path)
    for name in ('old', 'older', 'new'):
        profiles.save(name=name)
    profiles.delete('old')
    [old] = profiles.list_deleted()
    set_deleted_at(profiles.manager, trash_id=old.trash_id, age=timedelta(days=31))
    killed_path = profiles.manager.trash.path / 'deleted-0a1b2c3d'
    killed_path.mkdir()
    profiles.delete('older')
    [older] = profiles.manager.trash.path.iterdir()
    assert older.name != old.trash_id
    set_deleted_at(profiles.manager, trash_id=older.name, age=timedelta(days=31))
    assert profiles.list_deleted() == []
    assert not older.exists()


async def test_busy_folder_does_not_stop_cleaning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Один просроченный профиль занят другой программой, второй всё равно стирается."""
    manager = ProfileManager(tmp_path)
    trash_ids = []
    for name in ('first', 'second'):
        trash_ids.append(await manager.delete_profile(add_profile(manager, name=name).profile_id))
        set_deleted_at(manager, trash_id=trash_ids[-1], age=timedelta(days=31))
    trash_delete = manager.trash.delete

    def delete(trash_id: str):
        if trash_id == busy.trash_id:
            raise PermissionError('Access is denied')

        trash_delete(trash_id)

    [busy, _] = manager.trash.list_profiles()
    monkeypatch.setattr(manager.trash, 'delete', delete)
    assert manager.trash.clean() == 1
    assert [trashed.trash_id for trashed in manager.trash.list_profiles()] == [busy.trash_id]


async def test_delete_profile_of_another_process(tmp_path: Path):
    """Профиль уже унёс другой процесс: понятный ответ, а в памяти его больше нет."""
    manager = ProfileManager(tmp_path)
    profile = add_profile(manager)
    trash_id = await ProfileManager(tmp_path).delete_profile(profile.profile_id)
    with pytest.raises(ProfileNotFoundError, match='No profile Shop'):
        await manager.delete_profile(profile.profile_id)
    assert manager.store.list_profiles() == []
    assert [trashed.trash_id for trashed in manager.trash.list_profiles()] == [trash_id]


async def test_restore_beside_left_folder(tmp_path: Path):
    """На месте профиля снова папка: её дописал недобитый браузер. Профиль возвращается с новым id."""
    manager = ProfileManager(tmp_path)
    profile = add_profile(manager)
    trash_id = await manager.delete_profile(profile.profile_id)
    left_path = manager.store.determine_browser_path(profile)
    left_path.mkdir(parents=True)
    restored = await manager.restore_profile(trash_id)
    assert restored.profile.profile_id != profile.profile_id
    assert restored.profile.name == 'Shop'
    assert (manager.store.determine_browser_path(restored.profile) / 'Default/Cookies').exists()
    assert manager.trash.list_profiles() == []


async def test_restore_with_busy_mark(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Антивирус держит trash.json: профиль уже на месте, значит возврат удался."""
    manager = ProfileManager(tmp_path)
    trash_id = await manager.delete_profile(add_profile(manager).profile_id)
    unlink = Path.unlink

    def refuse(path: Path, missing_ok: bool = False):
        if path.name == TRASH_FILE:
            raise PermissionError('Access is denied')

        unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, 'unlink', refuse)
    restored = await manager.restore_profile(trash_id)
    assert manager.store.list_profiles() == [restored.profile]


async def test_unknown_deletion_time_starts_now(tmp_path: Path):
    """Пометка о времени не читается: профиль ждёт 30 дней с этой минуты, а не стирается сразу."""
    manager = ProfileManager(tmp_path)
    trash_id = await manager.delete_profile(add_profile(manager).profile_id)
    (manager.trash.path / trash_id / TRASH_FILE).write_text('\0', encoding='utf-8')
    assert manager.trash.clean() == 0
    [trashed] = manager.trash.list_profiles()
    assert utc_now() - trashed.deleted_at < timedelta(minutes=1)


async def test_same_names_in_trash(tmp_path: Path):
    """Два удалённых «Shop»: имя означает последний, id — любой из них."""
    manager = ProfileManager(tmp_path)
    first_id = await manager.delete_profile(add_profile(manager).profile_id)
    set_deleted_at(manager, trash_id=first_id, age=timedelta(days=1))
    second_id = await manager.delete_profile(add_profile(manager).profile_id)
    assert manager.trash.get_profile('SHOP').trash_id == second_id
    assert manager.trash.get_profile(first_id).trash_id == first_id
    assert manager.trash.delete_all() == 2
    with pytest.raises(NotInTrashError, match='No deleted profile Shop'):
        manager.trash.get_profile('Shop')


async def test_copy_of_trashed_folder_gets_own_place(tmp_path: Path):
    """Папку вернули из корзины руками и удалили снова: обе копии в корзине, вторая возвращается с новым id."""
    manager = ProfileManager(tmp_path)
    profile = add_profile(manager)
    first_id = await manager.delete_profile(profile.profile_id)
    (manager.trash.path / first_id / TRASH_FILE).unlink()
    manager.store.write_atomic(
        path=manager.store.determine_profile_path(profile) / PROFILE_FILE,
        text=profile.model_dump_json(),
    )
    second_id = await manager.delete_profile('Shop')
    assert second_id.startswith(f'{first_id}-')
    await manager.restore_profile(first_id)
    restored = await manager.restore_profile(second_id)
    assert restored.profile.profile_id != profile.profile_id
    assert {saved.name for saved in open_store(tmp_path).list_profiles()} == {'Shop', 'Shop 2'}


async def test_damaged_profile_in_trash(tmp_path: Path):
    """profile.json в корзине испорчен: профиль виден и стирается, а возвращение говорит причину."""
    manager = ProfileManager(tmp_path)
    trash_id = await manager.delete_profile(add_profile(manager).profile_id)
    (manager.trash.path / trash_id / PROFILE_FILE).write_text('{"name": 5', encoding='utf-8')
    with pytest.raises(DamagedProfileError, match='damaged'):
        await manager.restore_profile(trash_id)
    assert manager.trash.list_profiles()[0].name == trash_id
    manager.trash.delete(trash_id)
    assert manager.trash.list_profiles() == []


KILLED_DELETION = """
import asyncio, os, sys
from pathlib import Path

import antidetect.trash
from antidetect.manager import ProfileManager

manager = ProfileManager(Path(sys.argv[1]))
step = sys.argv[2]
if step == 'before the move':
    Path.rename = lambda *_: os._exit(9)
elif step == 'after the move':
    manager.trash.shrink = lambda *_: os._exit(9)
else:
    antidetect.trash.shutil.rmtree = lambda *_, **__: os._exit(9)
asyncio.run(manager.delete_profile('Shop'))
"""


@pytest.mark.parametrize(
    ('step', 'is_moved'),
    [('before the move', False), ('after the move', True), ('in the caches', True)],
)
async def test_killed_deletion_loses_nothing(tmp_path: Path, step: str, is_moved: bool):
    """Процесс убит посреди удаления: профиль целиком либо в списке, либо в корзине и возвращается."""
    manager = ProfileManager(tmp_path)
    profile = add_profile(manager)
    killed = subprocess.run([sys.executable, '-c', KILLED_DELETION, str(tmp_path), step], check=False)
    assert killed.returncode == 9
    manager = ProfileManager(tmp_path)
    assert bool(manager.trash.list_profiles()) is is_moved
    assert bool(manager.store.list_profiles()) is not is_moved
    manager.trash.clean()
    if is_moved:
        assert manager.trash.list_profiles()[0].size_bytes
        await manager.restore_profile('Shop')
    assert manager.store.list_profiles() == [profile]
    assert (manager.store.determine_browser_path(profile) / 'Default/Cookies').exists()


@pytest.mark.parametrize('step', ['before the move', 'in the caches'])
async def test_killed_throwaway_leaves_no_logins(tmp_path: Path, step: str):
    """Процесс убит, пока стирал одноразовый профиль: следующий запуск приложения стирает и остаток."""
    manager = ProfileManager(tmp_path)
    profile = add_profile(manager, throwaway=True)
    killed = subprocess.run([sys.executable, '-c', KILLED_DELETION, str(tmp_path), step], check=False)
    assert killed.returncode == 9
    assert list(tmp_path.rglob('Cookies'))
    manager = ProfileManager(tmp_path)
    manager.trash.clean()
    manager.determine_state(profile.profile_id).changed_at = utc_now() - timedelta(minutes=10)
    await manager._delete_idle_throwaways()
    assert manager.store.list_profiles() == manager.trash.list_profiles() == []
    assert not list(tmp_path.rglob('Cookies'))


async def test_undeleted_files_are_logged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, logs: list[str]):
    """Файл не удаляется: журнал называет папку, а следующая очистка пробует снова."""
    manager = ProfileManager(tmp_path)
    profile = add_profile(manager, throwaway=True)
    with monkeypatch.context() as patch:
        patch.setattr('antidetect.trash.shutil.rmtree', lambda *_, **__: None)
        await manager.delete_profile(profile.profile_id)
    [left_path] = manager.trash.path.iterdir()
    assert manager.store.list_profiles() == manager.trash.list_profiles() == []
    assert any('Deleted profile is still on the disk' in line and left_path.name in line for line in logs)
    manager.trash.clean()
    assert not left_path.exists()


def make_left(manager: ProfileManager, age_s: float = 7200.0, name: str = '1a2b3c4d') -> Path:
    """Папка с входами без profile.json: такую оставляло оборванное удаление до 6.0."""
    path = manager.store.profiles_path / name
    (path / BROWSER_DIR / 'Default').mkdir(parents=True)
    (path / BROWSER_DIR / 'Default/Cookies').write_text('login', encoding='utf-8')
    set_age(path, age_s)

    return path


def set_age(path: Path, age_s: float):
    """Папка профиля и папка браузера не менялись столько секунд."""
    for folder in (path, path / BROWSER_DIR):
        os.utime(folder, (time.time() - age_s, time.time() - age_s))


def test_rest_of_old_deletion_goes(tmp_path: Path):
    """Входы профиля, которого уже нет в списке, не остаются на диске навсегда."""
    manager = ProfileManager(tmp_path)
    kept = add_profile(manager)
    left_path = make_left(manager)
    assert manager.trash.clean() == 0
    assert not left_path.exists()
    assert len(list(tmp_path.rglob('Cookies'))) == 1
    assert manager.store.list_profiles() == [kept]
    assert manager.trash.list_profiles() == []


@pytest.mark.parametrize(
    'file_name',
    [
        # Не читается, потерян или выгружен в iCloud: это профиль человека, а не остаток.
        'profile.json',
        'profile-extra.json',
        '.profile.json.icloud',
        # Его пишет импорт, у импорта своя уборка.
        IMPORT_MARK_FILE,
    ],
)
def test_folder_of_profile_stays(tmp_path: Path, file_name: str):
    """Папка живого профиля и папка импорта остаются, сколько бы их ни трогали."""
    manager = ProfileManager(tmp_path)
    path = make_left(manager)
    (path / file_name).write_text('{"name": "Sh', encoding='utf-8')
    set_age(path, 7200.0)
    manager.trash.clean()
    assert (path / BROWSER_DIR / 'Default/Cookies').exists()


def test_fresh_and_foreign_folders_stay(tmp_path: Path):
    """Не трогаем то, что появилось только что, и папки, которые человек положил сам."""
    manager = ProfileManager(tmp_path)
    fresh_path = make_left(manager, age_s=60.0)
    foreign_path = make_left(manager, name='old profiles')
    manager.trash.clean()
    assert fresh_path.exists()
    assert foreign_path.exists()


@pytest.mark.skipif(os.name == 'nt', reason='Chrome on Windows has no lock link')
def test_rest_with_open_browser_stays(tmp_path: Path):
    """Убитое приложение оставило браузер открытым: его папку не выдернуть, пока он работает."""
    manager = ProfileManager(tmp_path)
    path = make_left(manager)
    with run_program(f'--user-data-dir={(path / BROWSER_DIR).resolve()}') as pid:
        (path / BROWSER_DIR / 'SingletonLock').symlink_to(f'{os.uname().nodename}-{pid}')
        set_age(path, 7200.0)
        manager.trash.clean()
    assert path.exists()


def test_busy_rest_is_logged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, logs: list[str]):
    """Windows не отдаёт папку: журнал её называет, следующая уборка пробует снова."""
    manager = ProfileManager(tmp_path)
    path = make_left(manager)

    def refuse(*_: object):
        raise PermissionError('[WinError 5] Access is denied')

    with monkeypatch.context() as patch:
        patch.setattr(Path, 'rename', refuse)
        manager.trash.clean()
    assert any('Rest of a deleted profile is still on the disk' in line and path.name in line for line in logs)
    manager.trash.clean()
    assert not path.exists()


async def test_busy_throwaway_goes_later(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Windows не отдала папку одноразового профиля после закрытия: уборка пробует снова сама."""
    manager = ProfileManager(tmp_path)
    manager.folder_wait_s = 0.0
    profile = add_profile(manager, throwaway=True)
    state = manager.determine_state(profile.profile_id)
    state.is_opened_by_person = True

    def refuse(*_: object):
        raise PermissionError('[WinError 5] Access is denied')

    monkeypatch.setattr(MetalCache, 'delete', lambda _: None)
    monkeypatch.setattr('antidetect.manager.sys.platform', 'win32')
    with monkeypatch.context() as patch:
        patch.setattr(Path, 'rename', refuse)
        await manager._delete_throwaway(profile)
    assert manager.store.list_profiles() == [profile]
    state.changed_at = utc_now() - timedelta(minutes=10)
    await manager._delete_idle_throwaways()
    assert manager.store.list_profiles() == []


async def test_deletion_waits_for_busy_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Windows не отдаёт папку корзины, пока её файл кто-то читает: стирание пробует ещё, а не молчит."""
    manager = ProfileManager(tmp_path)
    trash_id = await manager.delete_profile(add_profile(manager).profile_id)
    answers = iter([PermissionError('[WinError 5] Access is denied')] * 3)
    rename = Path.rename

    def refuse(path: Path, new_path: Path) -> Path:
        for error in answers:
            raise error

        return rename(path, new_path)

    monkeypatch.setattr(sys, 'platform', 'win32')
    monkeypatch.setattr(Path, 'rename', refuse)
    manager.trash.delete(trash_id)
    assert manager.trash.list_profiles() == []


async def test_busy_trash_says_what_to_do(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Файл одного профиля занят: остальные стёрты, а про этот сказано словами, без пути и WinError."""
    manager = ProfileManager(tmp_path)
    busy_id = await manager.delete_profile(add_profile(manager, name='Busy').profile_id)
    await manager.delete_profile(add_profile(manager, name='Free').profile_id)
    rename = Path.rename

    def refuse(path: Path, new_path: Path) -> Path:
        if path.name == busy_id:
            raise PermissionError(13, 'Access is denied', str(path), 5, str(new_path))

        return rename(path, new_path)

    monkeypatch.setattr(time, 'sleep', lambda _: None)
    monkeypatch.setattr(sys, 'platform', 'win32')
    monkeypatch.setattr(Path, 'rename', refuse)
    with pytest.raises(TrashBusyError) as caught:
        manager.trash.delete_all()
    assert str(caught.value) == TRASHED_FOLDER_BUSY_TEXT.format(profile='Busy')
    assert Formatter.save_error(caught.value) == str(caught.value)
    assert [trashed.name for trashed in manager.trash.list_profiles()] == ['Busy']


@pytest.mark.parametrize('busy_count', [3, 1000])
async def test_busy_folder_on_windows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    busy_count: int,
):
    """Windows не отдаёт папку, пока файлы заняты: ждём, а не дождались — профиль на месте и сказано, что делать."""
    manager = ProfileManager(tmp_path)
    manager.folder_wait_s = 0.0
    profile = add_profile(manager)
    tries = []
    rename = Path.rename

    def refuse(path: Path, new_path: Path) -> Path:
        tries.append(path)
        if len(tries) <= busy_count:
            raise PermissionError('[WinError 5] Access is denied')

        return rename(path, new_path)

    monkeypatch.setattr(MetalCache, 'delete', lambda _: None)
    monkeypatch.setattr(Path, 'rename', refuse)
    monkeypatch.setattr('antidetect.manager.sys.platform', 'win32')
    if busy_count > 100:
        with pytest.raises(ProfileOpenElsewhereError, match='Another program holds files of Shop'):
            await manager.delete_profile(profile.profile_id)
        assert manager.store.list_profiles() == open_store(tmp_path).list_profiles() == [profile]
        assert manager.trash.list_profiles() == []
        return

    await manager.delete_profile(profile.profile_id)
    assert manager.store.list_profiles() == []


async def test_trashed_profile_is_nowhere(tmp_path: Path):
    """Профиль из корзины не виден ни другой программе, ни подбору устройства, ни выдаче портов."""
    manager = ProfileManager(tmp_path)
    proxy_id = add_proxy(manager.store, 'socks5://203.0.113.5:1080-1081')
    profile = add_profile(manager, proxy_id=proxy_id, proxy_port=1080, browser=BrowserKind.ABS)
    other = Store(tmp_path)
    other.load()
    await manager.delete_profile(profile.profile_id)
    other.take_outside_changes(stamp_by_path=other.read_stamps(), open_ids=set())
    assert other.list_profiles() == []
    assert not other.find_profile('Shop')
    assert other.group_profiles_by_proxy() == {}
    await manager.restore_profile(profile.profile_id)
    assert other.get_profile('Shop').proxy_port == 1080


def test_empty_data_folder_has_no_trash(store: Store):
    """Без удалений папки корзины нет: список пуст, очистка ничего не делает."""
    trash = Trash(store)
    assert trash.list_profiles() == []
    assert trash.clean() == trash.delete_all() == 0
    assert not (store.profiles_path / TRASH_DIR).exists()
