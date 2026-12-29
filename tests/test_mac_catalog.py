import hashlib
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

import pytest

from antidetect.constants import DEVICE_PRESETS_BY_PLATFORM, MAC_BASES
from antidetect.device import DeviceCatalog, HostDevice
from antidetect.library import LibraryLaunch
from antidetect.manager import ProfileManager
from antidetect.profile_list import ProfileImporter
from antidetect.structures import (
    BrowserKind,
    DevicePreset,
    FingerprintPlatform,
    Profile,
    ProfileFields,
    generate_short_id,
)


class MacFact(NamedTuple):
    """Мак, как его продавала Apple: первая macOS и память в ГБ для каждого числа ядер."""

    first_macos: tuple[int, ...]
    memory_by_cores: dict[int, set[int]]


# Память и ядра со страниц Tech Specs на support.apple.com, macOS это первый образ, который Apple
# выпустила для модели (api.ipsw.me).
FACT_BY_MAC: dict[tuple[str, str], MacFact] = {
    ('A18 Pro', 'MacBook Neo'): MacFact((26, 3, 1), {6: {8}}),
    ('M1', 'MacBook Air 13'): MacFact((11, 0, 1), {8: {8, 16}}),
    ('M1', 'MacBook Pro 13'): MacFact((11, 0, 1), {8: {8, 16}}),
    ('M1', 'iMac 24'): MacFact((11, 3), {8: {8, 16}}),
    ('M1', 'Mac mini'): MacFact((11, 0, 1), {8: {8, 16}}),
    ('M1 Pro', 'MacBook Pro 14'): MacFact((12, 0, 1), {8: {16, 32}, 10: {16, 32}}),
    ('M1 Pro', 'MacBook Pro 16'): MacFact((12, 0, 1), {10: {16, 32}}),
    ('M1 Max', 'MacBook Pro 14'): MacFact((12, 0, 1), {10: {32, 64}}),
    ('M1 Max', 'MacBook Pro 16'): MacFact((12, 0, 1), {10: {32, 64}}),
    ('M1 Max', 'Mac Studio'): MacFact((12, 3), {10: {32, 64}}),
    ('M2', 'MacBook Air 13'): MacFact((12, 4), {8: {8, 16, 24}}),
    ('M2', 'MacBook Air 15'): MacFact((13, 4), {8: {8, 16, 24}}),
    ('M2', 'MacBook Pro 13'): MacFact((12, 4), {8: {8, 16, 24}}),
    ('M2', 'Mac mini'): MacFact((13, 2), {8: {8, 16, 24}}),
    ('M2 Pro', 'MacBook Pro 14'): MacFact((13, 2), {10: {16, 32}, 12: {16, 32}}),
    ('M2 Pro', 'MacBook Pro 16'): MacFact((13, 2), {12: {16, 32}}),
    ('M2 Pro', 'Mac mini'): MacFact((13, 2), {10: {16, 32}, 12: {16, 32}}),
    ('M2 Max', 'MacBook Pro 14'): MacFact((13, 2), {12: {32, 64, 96}}),
    ('M2 Max', 'MacBook Pro 16'): MacFact((13, 2), {12: {32, 64, 96}}),
    ('M2 Max', 'Mac Studio'): MacFact((13, 4), {12: {32, 64, 96}}),
    ('M3', 'MacBook Air 13'): MacFact((14, 4), {8: {8, 16, 24}}),
    ('M3', 'MacBook Air 15'): MacFact((14, 4), {8: {8, 16, 24}}),
    ('M3', 'MacBook Pro 14'): MacFact((14, 1), {8: {8, 16, 24}}),
    ('M3', 'iMac 24'): MacFact((14, 1), {8: {8, 16, 24}}),
    ('M3 Pro', 'MacBook Pro 14'): MacFact((14, 1), {11: {18, 36}, 12: {18, 36}}),
    ('M3 Pro', 'MacBook Pro 16'): MacFact((14, 1), {12: {18, 36}}),
    ('M3 Max', 'MacBook Pro 14'): MacFact((14, 1), {14: {36, 96}, 16: {48, 64, 128}}),
    ('M3 Max', 'MacBook Pro 16'): MacFact((14, 1), {14: {36, 96}, 16: {48, 64, 128}}),
    ('M4', 'MacBook Air 13'): MacFact((15, 3, 2), {10: {16, 24, 32}}),
    ('M4', 'MacBook Air 15'): MacFact((15, 3, 2), {10: {16, 24, 32}}),
    ('M4', 'MacBook Pro 14'): MacFact((15, 1), {10: {16, 24, 32}}),
    ('M4', 'iMac 24'): MacFact((15, 1), {8: {16, 24}, 10: {16, 24, 32}}),
    ('M4', 'Mac mini'): MacFact((15, 1), {10: {16, 24, 32}}),
    ('M4 Pro', 'MacBook Pro 14'): MacFact((15, 1), {12: {24, 48}, 14: {24, 48}}),
    ('M4 Pro', 'MacBook Pro 16'): MacFact((15, 1), {14: {24, 48}}),
    ('M4 Pro', 'Mac mini'): MacFact((15, 1), {12: {24, 48, 64}, 14: {24, 48, 64}}),
    ('M4 Max', 'MacBook Pro 14'): MacFact((15, 1), {14: {36}, 16: {48, 64, 128}}),
    ('M4 Max', 'MacBook Pro 16'): MacFact((15, 1), {14: {36}, 16: {48, 64, 128}}),
    ('M4 Max', 'Mac Studio'): MacFact((15, 3, 2), {14: {36}, 16: {48, 64, 128}}),
    ('M5', 'MacBook Air 13'): MacFact((26, 3, 1), {10: {16, 24, 32}}),
    ('M5', 'MacBook Air 15'): MacFact((26, 3, 1), {10: {16, 24, 32}}),
    ('M5', 'MacBook Pro 14'): MacFact((26, 0, 1), {10: {16, 24, 32}}),
    ('M5 Pro', 'MacBook Pro 14'): MacFact((26, 3, 1), {15: {24, 48, 64}, 18: {24, 48, 64}}),
    ('M5 Pro', 'MacBook Pro 16'): MacFact((26, 3, 1), {18: {24, 48, 64}}),
    ('M5 Max', 'MacBook Pro 14'): MacFact((26, 3, 1), {18: {36, 48, 64, 128}}),
    ('M5 Max', 'MacBook Pro 16'): MacFact((26, 3, 1), {18: {36, 48, 64, 128}}),
    ('M6', 'MacBook Pro 14'): MacFact((27, 2), {12: {16, 24, 32}}),
}
# Ядра и память выбираются порознь, таких пар Apple не продавала. В каталоге они остаются ради
# прежних профилей, новые их не получают.
UNSOLD_MACS: set[tuple[str, str, int, int]] = {
    ('M3 Max', 'MacBook Pro 14', 14, 64),
    ('M3 Max', 'MacBook Pro 14', 16, 36),
    ('M3 Max', 'MacBook Pro 16', 14, 64),
    ('M3 Max', 'MacBook Pro 16', 16, 36),
    ('M4', 'iMac 24', 8, 32),
    ('M4 Max', 'MacBook Pro 14', 14, 64),
    ('M4 Max', 'MacBook Pro 14', 16, 36),
    ('M4 Max', 'MacBook Pro 16', 14, 48),
    ('M4 Max', 'MacBook Pro 16', 14, 64),
    ('M4 Max', 'MacBook Pro 16', 16, 36),
    ('M4 Max', 'Mac Studio', 14, 64),
    ('M4 Max', 'Mac Studio', 16, 36),
}

# Чип, модель, ядра, память в ГБ и macOS этого компьютера.
HOSTS: tuple[tuple[str, str, int, int, tuple[int, int, int]], ...] = (
    ('M1', 'MacBook Air 13', 8, 8, (12, 7, 6)),
    ('M1 Max', 'MacBook Pro 16', 10, 32, (26, 7, 5)),
    ('M2', 'Mac mini', 8, 16, (14, 8, 3)),
    ('M3', 'MacBook Air 13', 8, 16, (14, 8, 3)),
    ('M3', 'iMac 24', 8, 16, (14, 8, 3)),
    ('M3 Pro', 'MacBook Pro 14', 11, 18, (14, 8, 3)),
    ('M3 Max', 'MacBook Pro 16', 16, 48, (14, 8, 3)),
    ('M3 Max', 'MacBook Pro 14', 14, 36, (15, 2, 0)),
    ('M4', 'iMac 24', 8, 16, (15, 7, 9)),
    ('M4', 'Mac mini', 10, 16, (15, 1, 0)),
    ('M4 Pro', 'MacBook Pro 16', 14, 48, (27, 3, 0)),
    ('M4 Max', 'Mac Studio', 16, 64, (27, 3, 0)),
    ('M5', 'MacBook Pro 14', 10, 16, (26, 2, 0)),
    ('M5 Max', 'MacBook Pro 16', 18, 48, (27, 3, 0)),
    ('M6', 'MacBook Pro 14', 12, 16, (27, 3, 1)),
)
# Что показывали первые 1000 seed до того, как каталог узнал первую macOS и непроданную память.
OLD_DIGESTS: tuple[str, ...] = (
    'c921009709322af3',
    '2f98eb6f2c0b4579',
    'ff4ef381bd9561ab',
    '04ca4e6c3f305fc4',
    '89c42aac0cce61b2',
    '62de246f127c6c07',
    'db78fc251fe6406f',
    'fefbb3a555644af2',
    'ad4831ed4103fc43',
    '67a119c1e9dfee1a',
    '3316974c7610d817',
    '22494654b9af6d8b',
    '85f993ceb86a20cf',
    'f35a43a3157855ba',
    'ed63ea4a8e6385b8',
)


def find_chip(renderer: str) -> str:
    """Чип из строки WebGL: 'Apple M4 Pro' -> 'M4 Pro'."""
    return DeviceCatalog.generate_gpu_label(renderer).removeprefix('Apple ')


def test_macs_of_catalog_were_sold():
    """Каждый Мак каталога продавался с таким числом ядер и такой памятью."""
    unsold = {
        (find_chip(base.gpu_renderer), base.model, cores, memory_gb)
        for base in MAC_BASES
        for cores in base.core_weights
        for memory_gb in base.memory_weights
        if memory_gb not in FACT_BY_MAC[find_chip(base.gpu_renderer), base.model].memory_by_cores[cores]
    }
    assert unsold == UNSOLD_MACS


def test_catalog_and_facts_have_same_macs():
    """Новый Мак в каталоге требует строки с фактами Apple."""
    assert {(find_chip(base.gpu_renderer), base.model) for base in MAC_BASES} == set(FACT_BY_MAC)


@pytest.mark.parametrize('preset', DEVICE_PRESETS_BY_PLATFORM[FingerprintPlatform.MACOS], ids=lambda preset: preset.name)
def test_first_macs_were_sold(preset):
    """Маки первых версий: чип, модель, ядра и память, как их округляет Chrome, существуют вместе."""
    chip = find_chip(preset.gpu_renderer)
    assert any(
        preset.device_memory in {HostDevice.round_device_memory(memory_gb * 1024) for memory_gb in memory}
        for (fact_chip, model), fact in FACT_BY_MAC.items()
        if fact_chip == chip and preset.label.startswith(model)
        for cores, memory in fact.memory_by_cores.items()
        if cores == preset.hardware_concurrency
    )


def describe_mac(catalog: DeviceCatalog, profile: Profile) -> tuple[MacFact, DevicePreset, tuple[int, ...]]:
    """Факты о Маке профиля, сам Мак и версия macOS, которую видит сайт."""
    mac = catalog.determine_device(profile=profile, platform=FingerprintPlatform.MACOS)
    fact = FACT_BY_MAC[find_chip(mac.gpu_renderer), mac.label.split(' · ')[0]]
    version = catalog.generate_system_keys(profile=profile, platform=FingerprintPlatform.MACOS, headless=False)['platform_version']

    return fact, mac, tuple(map(int, version.split('.')))


def test_catalog_knows_facts():
    """Первая macOS и непроданная память каталога совпадают с фактами."""
    for base in MAC_BASES:
        assert base.first_macos == FACT_BY_MAC[find_chip(base.gpu_renderer), base.model].first_macos
    assert {
        (find_chip(base.gpu_renderer), base.model, cores, memory_gb)
        for base in MAC_BASES
        for cores, sizes in base.unsold_memory.items()
        for memory_gb in sizes
    } == UNSOLD_MACS


@pytest.mark.parametrize('host', HOSTS, ids=str)
def test_new_profiles_show_sold_macs(host_mac: Callable, host: tuple):
    """Новый профиль показывает Мак, который продавался с такой памятью и не новее видимой macOS."""
    chip, model, cores, memory_gb, macos = host
    host_mac(chip=f'Apple {chip}', model=model, cores=cores, memory_mb=memory_gb * 1024, macos=macos)
    catalog = DeviceCatalog()
    profiles = []
    for number in range(25):
        draft = Profile(name=str(number), browser=BrowserKind.ABS)
        seed = catalog.draw_seed(profile=draft, others=profiles)
        profiles.append(draft.model_copy(update={'seed': seed}))
        fact, mac, version = describe_mac(catalog, profiles[-1])
        assert version >= fact.first_macos
        assert int(mac.label.split(' · ')[2].split(' ')[0]) in fact.memory_by_cores[mac.hardware_concurrency]
    shown = {catalog.determine_traits(profile).hardware for profile in profiles}
    assert shown == catalog.list_hardware(FingerprintPlatform.MACOS)


def make_by_writer(manager: ProfileManager) -> Profile:
    """API, командная строка, `Profiles` и импорт по одному профилю."""
    return manager.writer.create_profile(name=None, fields=ProfileFields())


def make_by_table(manager: ProfileManager) -> Profile:
    """Импорт таблицы: устройство выбирают до сохранения."""
    importer = ProfileImporter(manager)
    listed_profiles = importer.parser.parse_text('ann').profiles

    return importer._generate_drafts(listed_profiles, template=None)[0]


def make_by_script(manager: ProfileManager) -> Profile:
    """Библиотека с именем профиля, которого ещё нет."""
    return LibraryLaunch(profile=generate_short_id(), data_path=manager.store.data_path).resolve_target().profile


def make_throwaway(manager: ProfileManager) -> Profile:
    """Библиотека без имени профиля."""
    launch = LibraryLaunch(data_path=manager.store.data_path)
    profile = launch.resolve_target().profile
    launch.cleanup()

    return profile


def make_by_clone(manager: ProfileManager) -> Profile:
    """Копия профиля."""
    return manager.store.clone_profile(manager.store.save_profile(Profile(name=generate_short_id())).profile_id)


def make_by_renewal(manager: ProfileManager) -> Profile:
    """Новый отпечаток профиля, чей seed дал M4."""
    old = manager.store.save_profile(Profile(name=generate_short_id(), browser=BrowserKind.ABS, seed=1))

    return manager.store.renew_fingerprint(profile_id=old.profile_id, seed=manager.store.draw_seed(old))


@pytest.mark.parametrize('make', [
    make_by_writer,
    make_by_table,
    make_by_script,
    make_throwaway,
    make_by_clone,
    make_by_renewal,
])
def test_every_new_profile_shows_sold_mac(host_mac: Callable, tmp_path: Path, make: Callable):
    """Откуда бы ни взялся новый профиль, на M3 с macOS 14 он не показывает M4."""
    host_mac(chip='Apple M3', model='MacBook Air 13', cores=8, memory_mb=16 * 1024, macos=(14, 8, 3))
    manager = ProfileManager(tmp_path)
    for _ in range(12):
        fact, _, version = describe_mac(manager.store.catalog, make(manager))
        assert version >= fact.first_macos


def test_given_seed_stays(host_mac: Callable, tmp_path: Path):
    """Seed, который задал человек или скрипт, не меняется, даже если он даёт M4 на macOS 14."""
    host_mac(chip='Apple M3', model='MacBook Air 13', cores=8, memory_mb=16 * 1024, macos=(14, 8, 3))
    manager = ProfileManager(tmp_path)
    fields = ProfileFields(seed=1)
    launch = LibraryLaunch(seed=1, data_path=tmp_path)
    profiles = [manager.writer.create_profile(name='Shop', fields=fields), launch.resolve_target().profile]
    launch.cleanup()
    assert [profile.seed for profile in profiles] == [1, 1]
    assert {describe_mac(manager.store.catalog, profile)[1].label for profile in profiles} == {'MacBook Air 13 · M4 · 16 GB'}


@pytest.mark.parametrize(('host', 'digest'), list(zip(HOSTS, OLD_DIGESTS, strict=True)), ids=str)
def test_old_seeds_keep_their_mac(host_mac: Callable, host: tuple, digest: str):
    """Прежний профиль показывает тот же Мак, ту же память, экран и macOS, что и до правки каталога."""
    chip, model, cores, memory_gb, macos = host
    host_mac(chip=f'Apple {chip}', model=model, cores=cores, memory_mb=memory_gb * 1024, macos=macos)
    catalog = DeviceCatalog()
    shown = []
    for seed in range(1, 1001):
        profile = Profile(name='Old', browser=BrowserKind.ABS, seed=seed)
        _, mac, version = describe_mac(catalog, profile)
        shown.append(f'{mac.label} {mac.hardware_concurrency} {mac.screen_width}x{mac.screen_height} {mac.screen_scale} {version}')
    assert hashlib.sha256('\n'.join(shown).encode()).hexdigest()[:16] == digest


@pytest.mark.parametrize('macos', [(14, 8, 3), (15, 7, 9), (27, 3, 0)])
def test_macos_update_keeps_mac(host_mac: Callable, macos: tuple[int, int, int]):
    """Профиль сделан на macOS 14, потом систему обновили: Мак тот же, меняется только версия macOS."""
    host_mac(chip='Apple M3', model='MacBook Air 13', cores=8, memory_mb=16 * 1024, macos=(14, 8, 3))
    draft = Profile(name='Shop', browser=BrowserKind.ABS)
    profile = draft.model_copy(update={'seed': DeviceCatalog().draw_seed(profile=draft, others=[])})
    _, mac, _ = describe_mac(DeviceCatalog(), profile)
    host_mac(chip='Apple M3', model='MacBook Air 13', cores=8, memory_mb=16 * 1024, macos=macos)
    _, later_mac, version = describe_mac(DeviceCatalog(), profile)
    assert (later_mac, version[0]) == (mac, macos[0])
