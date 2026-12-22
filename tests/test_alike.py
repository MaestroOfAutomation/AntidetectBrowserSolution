from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

import pytest

from antidetect.abs_install import AbsInstallation
from antidetect.manager import ProfileManager
from antidetect.structures import (
    AlikeProfiles,
    BrowserKind,
    FingerprintPlatform,
    GeoInfo,
    Profile,
    ProxyCheck,
    ProxyEntry,
    utc_now,
)

BERLIN = GeoInfo(ip='198.51.100.7', country_code='DE', city='Berlin', timezone='Europe/Berlin')
PARIS = GeoInfo(ip='198.51.100.160', country_code='FR', city='Paris', timezone='Europe/Paris')
WINDOWS = FingerprintPlatform.WINDOWS
PC = {'browser': BrowserKind.ABS, 'fingerprint_platform': WINDOWS, 'device': 'windows-rtx-3060'}
OTHER_PC = PC | {'device': 'windows-gtx-1650'}
AIR = {'browser': BrowserKind.ABS, 'device': 'macbook-air-136-m4-16'}
THIS_MAC = {'browser': BrowserKind.ABS, 'device': 'macbook-pro-16-m4-pro-32'}
OLD_MAC = {'browser': BrowserKind.ABS, 'device_table': 1}


@pytest.fixture
def manager(tmp_path: Path, host_mac: Callable) -> ProfileManager:
    """Менеджер на Маке с новой abs и двумя прокси, в Берлине и в Париже."""
    profile_manager = ProfileManager(tmp_path)
    profile_manager.store.proxy_by_id = {
        proxy_id: ProxyEntry(proxy_id=proxy_id, url=f'http://{geo.ip}:8080', check=ProxyCheck(is_ok=True, geo=geo))
        for proxy_id, geo in (('berlin', BERLIN), ('paris', PARIS))
    }

    return profile_manager


def find_alike(manager: ProfileManager, fields_by_name: dict[str, dict]) -> dict[str, AlikeProfiles]:
    """Сохраняет профили по порядку, первый самый старый, и ищет похожих по именам."""
    for index, (name, fields) in enumerate(fields_by_name.items()):
        manager.store.save_profile(Profile.model_validate(
            {'name': name, 'created_at': utc_now() - timedelta(days=30 - index)} | fields,
        ))

    return {
        manager.store.get_profile(profile_id).name: alike
        for profile_id, alike in manager.checker.alike.find_all().items()
    }


def test_different_devices_are_not_alike(manager: ProfileManager):
    """У каждого профиля своё устройство: похожих нет."""
    assert find_alike(manager, {'A': PC, 'B': OTHER_PC, 'C': AIR, 'D': OLD_MAC}) == {}


def test_same_device_names_oldest_neighbour(manager: ProfileManager):
    """Одно устройство у трёх профилей: каждый узнаёт самого старого соседа, на своём IP — раньше чужого."""
    alike = find_alike(manager, {
        'A': PC | {'proxy_id': 'paris'},
        'B': PC | {'proxy_id': 'berlin'},
        'C': PC | {'proxy_id': 'berlin'},
        'D': OTHER_PC,
    })
    neighbours = {name: (found.oldest.name, found.count, found.is_exit_shared) for name, found in alike.items()}
    assert neighbours == {'A': ('B', 2, False), 'B': ('C', 1, True), 'C': ('B', 1, True)}
    assert [name for name, found in alike.items() if found.is_kept] == ['A']


def test_real_device_is_one_group(manager: ProfileManager):
    """Профили 2.x, Chrome, выключенный отпечаток и выбранная руками модель этого Мака показывают один компьютер."""
    alike = find_alike(manager, {
        'Old': OLD_MAC,
        'Chrome': {'browser': BrowserKind.CHROME, 'proxy_id': 'berlin'},
        'Off': PC | {'fingerprint_config': {'seed': 'off'}},
        'Own': AIR | {'device': 'host'},
        'Same': THIS_MAC,
    })
    assert {name: (found.count, found.is_real) for name, found in alike.items()} == {
        name: (4, True)
        for name in ('Old', 'Chrome', 'Off', 'Own', 'Same')
    }


def test_own_keys_change_device(manager: ProfileManager):
    """Свои ключи отпечатка важнее выбранного устройства: число из правки и строка из файла равны."""
    memory = {'fingerprint_config': {'device_memory': 8}}
    alike = find_alike(manager, {
        'A': PC,
        'B': PC | memory,
        'C': PC | {'fingerprint_config': {'device_memory': '8'}},
    })
    assert set(alike) == {'B', 'C'}


@pytest.mark.parametrize(
    ('abs_version', 'names'),
    [('159.0.8154.113-1', set()), ('159.0.8154.59-7', {'A', 'B'})],
)
def test_old_abs_shows_this_mac(manager: ProfileManager, host_mac: Callable, abs_version: str, names: set[str]):
    """Старая abs не умеет показать другой Мак: оба профиля показывают настоящий."""
    host_mac(abs_version=abs_version)
    assert set(find_alike(manager, {'A': AIR, 'B': AIR | {'device': 'macbook-air-13-m1-8'}})) == names


def test_real_device_without_abs_is_quiet(manager: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """Без сборки abs для этого компьютера все профили Chrome одинаковы, и сделать с этим нечего."""
    monkeypatch.setattr(AbsInstallation, 'determine_target', lambda _: None)
    chrome = {'browser': BrowserKind.CHROME}
    assert find_alike(manager, {'A': chrome, 'B': chrome}) == {}


def test_screen_does_not_part_devices(manager: ProfileManager):
    """Мак или ПК с другим экраном остаётся тем же устройством: сайт разводит их по видеокарте, ядрам и памяти."""
    alike = find_alike(manager, {
        'A': AIR,
        'B': AIR | {'device': 'macbook-pro-14-m4-16'},
        'C': PC | {'device': 'windows-iris-xe-i5-1335u'},
        'D': PC | {'device': 'windows-iris-xe-i7-1355u'},
        'E': PC,
    })
    assert {name: found.oldest.name for name, found in alike.items()} == {'A': 'B', 'B': 'A', 'C': 'D', 'D': 'C'}


def test_free_seed_shows_new_device(manager: ProfileManager):
    """Для профиля есть устройство, которого нет у других."""
    alike = find_alike(manager, {'A': OLD_MAC, 'B': OLD_MAC})
    assert alike['B'].free_count > 1
    profile = manager.store.find_profile('B')
    seed = manager.checker.alike.find_seed(profile)
    manager.store.renew_fingerprint(profile_id=profile.profile_id, seed=seed)
    assert manager.checker.alike.find_all() == {}


def test_every_free_device_is_found(manager: ProfileManager):
    """Профили получают свободные Маки до последнего, и профиль на Chrome ни одного не занимает."""
    names = [f'Shop {index}' for index in range(12)]
    alike = find_alike(manager, {name: OLD_MAC for name in names} | {'Mail': {'browser': BrowserKind.CHROME}})
    free_count = alike['Mail'].free_count
    changed = []
    for name in names:
        profile = manager.store.find_profile(name)
        seed = manager.checker.alike.find_seed(profile)
        if seed is not None:
            manager.store.renew_fingerprint(profile_id=profile.profile_id, seed=seed)
            changed.append(name)
    assert changed == names[:free_count]
    left = manager.checker.alike.find_all().values()
    assert {found.free_count for found in left} == {0}
    assert {found.count for found in left} == {12 - free_count}


def test_new_profiles_on_m1_have_no_way_out(manager: ProfileManager, host_mac: Callable):
    """MacBook Air на M1 показывает один другой Мак: три новых профиля похожи, а свободного устройства для них нет."""
    host_mac(chip='Apple M1', model='MacBook Air 13', cores=8, memory_mb=16 * 1024)
    alike = find_alike(manager, {name: {'browser': BrowserKind.ABS} for name in ('A', 'B', 'C')})
    assert {name: (found.count, found.free_count) for name, found in alike.items()} == {name: (2, 0) for name in ('A', 'B', 'C')}
    finder = manager.checker.alike
    assert finder.find_seed(manager.store.find_profile('B')) is None
    windows_profile = manager.store.save_profile(Profile(name='D', browser=BrowserKind.ABS, fingerprint_platform=WINDOWS))
    assert finder.find_seed(windows_profile) is not None
