import os
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from antidetect.library import LibraryLaunch
from antidetect.manager import ProfileManager
from antidetect.metal_cache import MetalCache
from antidetect.store import Store
from antidetect.structures import Profile

pytestmark = pytest.mark.skipif(sys.platform == 'win32', reason='Кеш Metal есть только на macOS')
NAME = 'abs.0123456789ABCDEF0123456789ABCDEF'


@pytest.fixture
def darwin_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host_mac: Callable) -> Path:
    """Временная замена /var/folders/xx/yyy с папками 0, T и C."""
    path_by_name = {65536: '0', 65537: 'T', 65538: 'C'}
    path = tmp_path / 'folders'
    for name in path_by_name.values():
        (path / name).mkdir(parents=True)
    monkeypatch.setattr(os, 'confstr', lambda name: f'{path / path_by_name[name]}/')

    return path


def make_cache(darwin_path: Path, browser_path: Path, name: str = NAME, owner: str | None = None) -> Path:
    """Папка кеша, как её оставляет abs: шейдеры, владелец и две ссылки на соседние папки."""
    browser_path.mkdir(parents=True, exist_ok=True)
    name_path = browser_path.resolve() / 'MetalCacheName'
    name_path.write_text(name)
    cache_path = darwin_path / 'C' / name
    shader_path = cache_path / 'io.github.maestroofautomation.abs.helper' / 'com.apple.metal'
    shader_path.mkdir(parents=True)
    (shader_path / 'functions.data').write_bytes(b'shader')
    (cache_path / 'owner').write_text(owner or str(name_path))
    for directory in ('0', 'T'):
        (darwin_path / directory / name).symlink_to('.')

    return cache_path


def list_names(darwin_path: Path) -> dict[str, list[str]]:
    """Что осталось в папках 0, T и C."""
    return {
        name: sorted(path.name for path in (darwin_path / name).iterdir())
        for name in ('0', 'T', 'C')
    }


@pytest.mark.parametrize('action', ['reset', 'delete', 'delete in store'])
async def test_cache_goes_with_browser_data(tmp_path: Path, darwin_path: Path, action: str):
    """Сброс и удаление профиля уносят его кеш шейдеров, кеш соседа и чужие папки остаются."""
    manager = ProfileManager(tmp_path / 'data')
    profile, other = (manager.store.save_profile(Profile(name=name)) for name in ('Shop', 'Other'))
    make_cache(darwin_path, manager.store.determine_browser_path(profile))
    make_cache(darwin_path, manager.store.determine_browser_path(other), name='abs.FF')
    (darwin_path / 'C' / 'com.google.Chrome.helper').mkdir()
    (darwin_path / 'T' / 'other.txt').touch()
    if action == 'reset':
        await manager.reset_browser_data(profile.profile_id)
    elif action == 'delete':
        await manager.delete_profile(profile.profile_id)
    else:
        manager.store.delete_profile(profile.profile_id)
    assert list_names(darwin_path) == {
        '0': ['abs.FF'],
        'T': ['abs.FF', 'other.txt'],
        'C': ['abs.FF', 'com.google.Chrome.helper'],
    }


@pytest.mark.parametrize('name', ['abs.', 'abs.xyz', '../C', 'com.google.Chrome.helper', 'abs.' + '0' * 61, ''])
def test_foreign_name_deletes_nothing(tmp_path: Path, darwin_path: Path, name: str):
    """Имя не по образцу abs: удалять нечего, даже если владелец совпал."""
    browser_path = tmp_path / 'browser'
    make_cache(darwin_path, browser_path)
    (browser_path / 'MetalCacheName').write_text(name)
    MetalCache(browser_path).delete()
    assert list_names(darwin_path) == {'0': [NAME], 'T': [NAME], 'C': [NAME]}


def test_cache_of_copied_profile_stays(tmp_path: Path, darwin_path: Path):
    """Копия папки профиля несёт то же имя, а кеш принадлежит тому, кто запускался последним."""
    cache_path = make_cache(darwin_path, tmp_path / 'copy', owner='/data/profiles/shop/browser/MetalCacheName')
    MetalCache(tmp_path / 'copy').delete()
    assert (cache_path / 'owner').exists()


def test_data_folder_of_mac_deleted_on_linux(tmp_path: Path, darwin_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Папку данных принесли с Мака: на Linux таких имён у confstr нет, удаление профиля от этого не падает."""
    make_cache(darwin_path, tmp_path / 'browser')

    def refuse(_):
        raise OSError(22, 'Invalid argument')

    monkeypatch.setattr(os, 'confstr', refuse)
    monkeypatch.setattr(sys, 'platform', 'linux')
    MetalCache(tmp_path / 'browser').delete()


def test_links_only_deleted(tmp_path: Path, darwin_path: Path):
    """Папка на месте ссылки в T не от abs: она остаётся."""
    make_cache(darwin_path, tmp_path / 'browser')
    (darwin_path / 'T' / NAME).unlink()
    (darwin_path / 'T' / NAME).mkdir()
    MetalCache(tmp_path / 'browser').delete()
    assert list_names(darwin_path) == {'0': [], 'T': [NAME], 'C': []}


def test_cache_of_1x_folder_stays_with_it(tmp_path: Path, darwin_path: Path):
    """Папка браузера 1.x остаётся после удаления профиля, и её кеш тоже."""
    store = Store(tmp_path / 'data')
    store.load()
    old_path = tmp_path / 'old'
    make_cache(darwin_path, old_path)
    profile = store.save_profile(Profile(name='Shop', data_dir=str(old_path)))
    store.delete_profile(profile.profile_id)
    assert list_names(darwin_path)['C'] == [NAME]


def test_throwaway_profile_leaves_no_cache(darwin_path: Path):
    """Временный профиль библиотеки уходит вместе со своим кешем."""
    launch = LibraryLaunch(browser='abs')
    target = launch.resolve_target()
    make_cache(darwin_path, target.user_data_dir)
    launch.cleanup()
    assert not target.user_data_dir.exists()
    assert list_names(darwin_path) == {'0': [], 'T': [], 'C': []}
