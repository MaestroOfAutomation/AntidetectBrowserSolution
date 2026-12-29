import json
import random
import re
import subprocess
import sys
from collections.abc import Callable
from fnmatch import fnmatch
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from antidetect import device as device_module
from antidetect.constants import (
    AXES_TABLE,
    DEVICE_BASES_BY_PLATFORM,
    DEVICE_MEMORY_CHOICES,
    DEVICE_PRESETS_BY_PLATFORM,
    DEVICE_TABLE,
    DISCRETE_GPU_PATTERN,
    HARDWARE_CONCURRENCY_CHOICES,
)
from antidetect.device import DeviceCatalog, HostDevice
from antidetect.store import Store
from antidetect.structures import BrowserKind, FingerprintPlatform, Profile

# Экраны Windows в DIP: 100 % и масштабы по умолчанию, которые abs знает (WindowsScaleOfScreen).
WINDOWS_SCREENS = {
    (1366, 768), (1920, 1080), (2560, 1440),
    (1536, 864), (1536, 960), (1280, 720), (1280, 800), (1707, 1067),
}


def test_old_profile_keeps_auto_device(tmp_path: Path):
    """Профиль версии 2.6 без device_table тянет Auto из старой таблицы: после обновления устройство то же."""
    profile_path = tmp_path / 'profiles' / 'old' / 'profile.json'
    profile_path.parent.mkdir(parents=True)
    raw_profile = Profile(name='Old', browser=BrowserKind.ABS, seed=4242, fingerprint_platform=FingerprintPlatform.WINDOWS).model_dump(mode='json')
    del raw_profile['device_table']
    profile_path.write_text(json.dumps(raw_profile), encoding='utf-8')
    store = Store(tmp_path)
    store.load()
    profile = store.get_profile('old')
    assert profile.device_table == 1
    assert DeviceCatalog().determine_device(profile=profile, platform=FingerprintPlatform.WINDOWS).name == 'windows-uhd-620'


def test_new_profile_draws_from_latest_table():
    """Новый профиль тянет Auto из последней таблицы, и зерно всегда даёт одно и то же устройство."""
    profile = Profile(name='New', seed=4242)
    assert profile.device_table == DEVICE_TABLE
    catalog = DeviceCatalog()
    first = catalog.determine_device(profile=profile, platform=FingerprintPlatform.WINDOWS)
    assert first.table == AXES_TABLE
    assert catalog.determine_device(profile=profile, platform=FingerprintPlatform.WINDOWS) == first


@pytest.mark.parametrize(
    ('platform', 'seed', 'name'),
    [
        (FingerprintPlatform.WINDOWS, 4242, 'windows-iris-xe-i5-1135g7-16'),
        (FingerprintPlatform.WINDOWS, 11, 'windows-uhd-i3-n305'),
        (FingerprintPlatform.LINUX, 7, 'linux-uhd-770-i7-12700'),
        (FingerprintPlatform.MACOS, 7, 'macbook-pro-14-m1-pro-16'),
    ],
)
def test_profile_of_table_three_keeps_auto_device(platform: FingerprintPlatform, seed: int, name: str):
    """Профиль версий 2.8–2.10 (таблица 3) тянет то же устройство: сборка компьютера по частям его не трогает."""
    profile = Profile(name='Old', seed=seed, device_table=3)
    assert DeviceCatalog().determine_device(profile=profile, platform=platform).name == name


@pytest.mark.parametrize(
    ('platform', 'seed', 'name'),
    [
        (FingerprintPlatform.WINDOWS, 4242, 'windows-iris-xe-i7-1355u'),
        (FingerprintPlatform.WINDOWS, 11, 'windows-rtx-5070-ti-ryzen-7-9800x3d'),
        (FingerprintPlatform.LINUX, 7, 'linux-radeon-rx-6650-xt-ryzen-7-5700x'),
    ],
)
def test_profile_of_table_two_keeps_auto_device(platform: FingerprintPlatform, seed: int, name: str):
    """Профиль версии 2.7 (таблица 2) тянет то же устройство, что и в 2.7: устройства таблицы 3 ему не выпадают."""
    catalog = DeviceCatalog()
    profile = Profile(name='Old', seed=seed, device_table=2)
    assert catalog.determine_device(profile=profile, platform=platform).name == name
    tables = {catalog.determine_auto_device(platform=platform, seed=seed, table=2).table for seed in range(1, 1000)}
    assert 3 not in tables


@pytest.mark.parametrize('platform', list(FingerprintPlatform))
def test_table_one_draws_only_old_devices(platform: FingerprintPlatform):
    """Таблица 1 вытягивает только устройства старой таблицы, сколько зёрен ни бери."""
    catalog = DeviceCatalog()
    tables = {catalog.determine_auto_device(platform=platform, seed=seed, table=1).table for seed in range(1, 300)}
    assert tables == {1}


def test_retired_devices_not_drawn():
    """Старые устройства с нулевым весом новые профили не вытягивают, а профили версии 2.6 тянут их, как раньше."""
    catalog = DeviceCatalog()
    retired = {preset.name for presets in DEVICE_PRESETS_BY_PLATFORM.values() for preset in presets if not preset.weight}
    assert retired
    assert all(preset.table == 1 for presets in DEVICE_PRESETS_BY_PLATFORM.values() for preset in presets if preset.name in retired)
    for platform in (FingerprintPlatform.WINDOWS, FingerprintPlatform.LINUX):
        drawn = {catalog.determine_auto_device(platform=platform, seed=seed, table=3).name for seed in range(1, 3001)}
        assert not drawn & retired
        old = {catalog.determine_auto_device(platform=platform, seed=seed, table=1).name for seed in range(1, 300)}
        assert old & retired


def test_weighted_draw_follows_share():
    """Частые видеокарты выпадают чаще редких: Iris Xe ноутбуков встречается чаще RTX 4090."""
    catalog = DeviceCatalog()
    drawn = [catalog.determine_auto_device(platform=FingerprintPlatform.WINDOWS, seed=seed, table=DEVICE_TABLE) for seed in range(1, 5001)]
    iris = sum('Iris(R) Xe' in preset.gpu_renderer for preset in drawn)
    rtx_4090 = sum('RTX 4090' in preset.gpu_renderer for preset in drawn)
    assert iris > 10 * max(rtx_4090, 1)


def test_device_names_unique():
    """Имя устройства хранится в профиле: имена не повторяются ни внутри ОС, ни между ОС."""
    names = [preset.name for presets in DEVICE_PRESETS_BY_PLATFORM.values() for preset in presets]
    assert len(names) == len(set(names))


@pytest.mark.parametrize('preset', DEVICE_PRESETS_BY_PLATFORM[FingerprintPlatform.WINDOWS], ids=lambda preset: preset.name)
def test_windows_device_like_chrome(preset):
    """Устройство Windows: строка ANGLE D3D11 с PCI ID, как у Chrome, ядра и память из списков редактора, экран из известных abs."""
    assert re.fullmatch(r'ANGLE \((NVIDIA|Intel|AMD), .+ \(0x[0-9A-F]{8}\) Direct3D11 vs_5_0 ps_5_0, D3D11\)', preset.gpu_renderer)
    assert preset.hardware_concurrency in HARDWARE_CONCURRENCY_CHOICES
    assert preset.device_memory in DEVICE_MEMORY_CHOICES
    assert (preset.screen_width, preset.screen_height) in WINDOWS_SCREENS
    assert preset.weight > 0 or preset.table == 1


@pytest.mark.parametrize('preset', DEVICE_PRESETS_BY_PLATFORM[FingerprintPlatform.LINUX], ids=lambda preset: preset.name)
def test_linux_device_like_chrome(preset):
    """Устройство Linux: строка ANGLE поверх OpenGL или OpenGL ES, как у Chrome на Linux."""
    assert re.fullmatch(r'ANGLE \(.+, OpenGL (ES 3\.2|4\.\d(\.0)?)\)', preset.gpu_renderer)
    assert preset.hardware_concurrency in HARDWARE_CONCURRENCY_CHOICES
    assert preset.device_memory in DEVICE_MEMORY_CHOICES


@pytest.mark.parametrize(
    'preset',
    [preset for preset in DEVICE_PRESETS_BY_PLATFORM[FingerprintPlatform.LINUX] if preset.table == 2],
    ids=lambda preset: preset.name,
)
def test_linux_device_of_table_two_without_webgpu(preset):
    """Устройство Linux таблицы 2 — видеокарта AMD, которой Chrome 159 на Linux не даёт WebGPU: в 2.7 abs не давал Linux адаптер."""
    assert 'radeonsi' in preset.gpu_renderer


@pytest.mark.parametrize(
    'preset',
    [preset for preset in DEVICE_PRESETS_BY_PLATFORM[FingerprintPlatform.LINUX] if preset.table == 3],
    ids=lambda preset: preset.name,
)
def test_linux_device_of_table_three_with_webgpu(preset):
    """Устройство Linux таблицы 3 — Intel Gen12 и новее на Mesa или NVIDIA RTX: им Chrome 159 даёт WebGPU, и abs 159.0.8154.59-6 тоже."""
    intel = re.fullmatch(r'ANGLE \(Intel, Mesa Intel\(R\) .+ \((TGL|ADL|RPL|MTL|ARL)\b[^)]*\), OpenGL ES 3\.2\)', preset.gpu_renderer)
    nvidia = re.fullmatch(r'ANGLE \(NVIDIA Corporation, NVIDIA GeForce RTX [345]0\d0.*/PCIe/SSE2, OpenGL ES 3\.2\)', preset.gpu_renderer)
    assert intel or nvidia


@pytest.mark.parametrize(
    ('memory_mb', 'memory_gb'),
    [
        (1024, 2),
        (3072, 2),
        (8192, 8),
        (16179, 16),
        (24576, 16),
        (49152, 32),
        (131072, 32),
    ],
)
def test_device_memory_rounded_like_chrome(memory_mb: int, memory_gb: int):
    """Память компьютера — как navigator.deviceMemory у Chrome: ближайшая степень двойки в 2..32 ГБ."""
    assert HostDevice.round_device_memory(memory_mb) == memory_gb


@pytest.mark.parametrize(
    ('system', 'arch', 'brand', 'chip'),
    [
        ('darwin', 'arm64', 'Apple M2 Pro\n', 'Apple M2 Pro'),
        # Python для Intel работает на Apple silicon через Rosetta: без имени чипа все профили показывали бы один Мак.
        ('darwin', 'x86_64', 'Apple M2 Pro\n', 'Apple M2 Pro'),
        ('darwin', 'x86_64', 'Intel(R) Core(TM) i7-9750H CPU @ 2.60GHz\n', None),
        ('linux', 'arm64', 'Apple M2 Pro\n', None),
    ],
)
def test_apple_chip_only_on_apple_silicon(
    monkeypatch: pytest.MonkeyPatch,
    system: str,
    arch: str,
    brand: str,
    chip: str | None,
):
    """Имя чипа есть только у Mac на Apple silicon: у Intel Mac это процессор, не видеокарта."""
    HostDevice.find_apple_chip.cache_clear()
    monkeypatch.setattr(device_module.sys, 'platform', system)
    monkeypatch.setattr('platform.uname', lambda: SimpleNamespace(machine=arch))
    monkeypatch.setattr(
        device_module.subprocess,
        'run',
        lambda *_, **__: subprocess.CompletedProcess(args=[], returncode=0, stdout=brand),
    )
    assert HostDevice.find_apple_chip() == chip
    HostDevice.find_apple_chip.cache_clear()


@pytest.mark.parametrize(('platform', 'count'), [(FingerprintPlatform.WINDOWS, 2000), (FingerprintPlatform.LINUX, 500)])
def test_new_profiles_rarely_share_device(platform: FingerprintPlatform, count: int):
    """Части компьютера вытягиваются по отдельности: 5000 зёрен дают тысячи разных устройств, а не десятки из списка."""
    catalog = DeviceCatalog()
    devices = {catalog.determine_auto_device(platform=platform, seed=seed, table=DEVICE_TABLE)[2:] for seed in range(1, 5001)}
    assert len(devices) > count


@pytest.mark.parametrize('platform', list(DEVICE_BASES_BY_PLATFORM))
def test_every_part_fits_its_device(platform: FingerprintPlatform):
    """Любая часть компьютера есть в списках редактора: ядра, память, экран с местом для окна, видеокарта из строк Chrome."""
    for base in DEVICE_BASES_BY_PLATFORM[platform]:
        assert base.weight > 0
        assert base.form in ('laptop', 'desktop')
        assert not ('Laptop GPU' in base.gpu_renderer and base.form == 'desktop')
        assert {cpu.threads for cpu in base.cpus} <= set(HARDWARE_CONCURRENCY_CHOICES)
        assert {HostDevice.round_device_memory(memory_gb * 1024) for memory_gb in base.memory_weights} <= set(DEVICE_MEMORY_CHOICES)
        assert all(display.width >= 1280 and display.height >= 720 for display in base.displays)
        assert set(base.version_weights) <= {'10.0.0', '15.0.0', '19.0.0'}


def test_windows_version_of_old_table_like_abs():
    """Версию Windows старого профиля вытягивает сам abs: приложение считает её так же, и она не меняется."""
    catalog = DeviceCatalog()
    versions = [catalog.find_version(profile=Profile(name='Old', seed=seed, device_table=3), platform=FingerprintPlatform.WINDOWS) for seed in (1, 2, 3, 4, 5, 6)]
    assert versions == ['15.0.0', '19.0.0', '19.0.0', '19.0.0', '10.0.0', '15.0.0']


def test_own_version_wins():
    """Версия Windows из ключей профиля важнее вытянутой."""
    profile = Profile(name='Own', seed=5, fingerprint_config={'platform_version': '15.0.0'})
    assert DeviceCatalog().find_version(profile=profile, platform=FingerprintPlatform.WINDOWS) == '15.0.0'


@pytest.mark.parametrize('device', [None, 'windows-rtx-3060', 'windows-iris-xe-i5-1335u'])
def test_media_names_follow_platform(device: str | None):
    """У компьютера с Windows микрофон и камера называются, как в Windows, а не «MacBook Pro Microphone»."""
    profile = Profile(name='Shop', seed=77, device=device)
    keys = DeviceCatalog().generate_system_keys(profile=profile, platform=FingerprintPlatform.WINDOWS, headless=False)
    names = keys['media_devices']
    assert names['audioinput'][0].startswith('Microphone')
    assert names['audiooutput'][0].startswith('Speakers')
    assert re.search(r'\([0-9a-f]{4}:[0-9a-f]{4}\)$', names['videoinput'][0])
    assert all(name.isascii() for kind in names.values() for name in kind)


def test_scale_only_without_window(monkeypatch: pytest.MonkeyPatch):
    """Масштаб экрана уходит в abs на Маке только без окна: в окне он размыл бы текст. Свой экран профиля масштаба не получает."""
    monkeypatch.setattr(sys, 'platform', 'darwin')
    catalog = DeviceCatalog()
    platform = FingerprintPlatform.WINDOWS
    profile = Profile(name='Shop', seed=4001)
    assert catalog.generate_system_keys(profile=profile, platform=platform, headless=True)['force_device_scale_factor'] == 1.75
    assert 'force_device_scale_factor' not in catalog.generate_system_keys(profile=profile, platform=platform, headless=False)
    own = Profile(name='Own', seed=4001, fingerprint_config={'screen_width': 1920, 'screen_height': 1080})
    assert 'force_device_scale_factor' not in catalog.generate_system_keys(profile=own, platform=platform, headless=True)


def draw_macs(count: int = 300) -> list[tuple[str, int, int]]:
    """Модель с чипом, ядра и deviceMemory, которые новые профили macOS получают на этом Маке."""
    catalog = DeviceCatalog()
    presets = [
        catalog.determine_device(profile=Profile(name='Shop', seed=seed), platform=FingerprintPlatform.MACOS)
        for seed in range(1, count + 1)
    ]

    return [(preset.label.rsplit(' · ', 1)[0], preset.hardware_concurrency, preset.device_memory) for preset in presets]


@pytest.mark.parametrize(
    ('chip', 'model', 'cores', 'names'),
    [
        ('Apple M4 Pro', 'MacBook Pro 16', 14, {'MacBook Pro 16 · M4 Pro', 'MacBook Pro 16 · M3 Pro', 'MacBook Pro 16 · M3 Max', 'MacBook Pro 16 · M4 Max'}),
        ('Apple M1', 'MacBook Air 13', 8, {'MacBook Air 13 · M1'}),
        ('Apple M3', 'iMac 24', 8, {'iMac 24 · M3', 'iMac 24 · M4'}),
    ],
)
def test_mac_drawn_from_same_gpu_family(host_mac: Callable, chip: str, model: str, cores: int, names: set[str]):
    """Чужой Мак — той же модели и того же поколения GPU, а ядер у него примерно столько же: картинку рисует настоящий чип."""
    host_mac(chip=chip, model=model, cores=cores)
    macs = draw_macs()
    assert {name for name, _, _ in macs} == names
    assert all(0.7 * cores <= count <= 1.25 * cores for _, count, _ in macs)
    assert draw_macs() == macs


def test_host_device_is_of_own_os(host_mac: Callable):
    """Устройство host — это сам компьютер, поэтому ОС у него своя."""
    assert DeviceCatalog.find_platform('host') is FingerprintPlatform.MACOS


def test_mac_mini_claims_external_display(host_mac: Callable):
    """У Mac mini экрана нет: и он, и ноутбук вместо него показывают внешний монитор, а iMac не показывают."""
    host_mac(chip='Apple M4', model='Mac mini', cores=10)
    catalog = DeviceCatalog()
    presets = [
        catalog.determine_device(profile=Profile(name='Shop', seed=seed), platform=FingerprintPlatform.MACOS)
        for seed in range(1, 300)
    ]
    assert not any(preset.has_panel for preset in presets)
    assert {preset.screen_scale for preset in presets} == {2.0}
    models = {preset.label.split(' · ')[0] for preset in presets}
    assert {'Mac mini', 'MacBook Air 13'} <= models
    assert 'iMac 24' not in models


@pytest.mark.parametrize('memory_gb', [24, 48])
def test_double_is_not_this_mac(host_mac: Callable, memory_gb: int):
    """Двойник никогда не совпадает с этим Маком сразу по чипу, ядрам и памяти."""
    host_mac(memory_mb=memory_gb * 1024)
    host_memory = HostDevice.round_device_memory(memory_gb * 1024)
    host = ('ANGLE (Apple, ANGLE Metal Renderer: Apple M4 Pro, Unspecified Version)', 14, host_memory)
    catalog = DeviceCatalog()

    macs = [catalog._draw_mac(seed) for seed in range(500)]
    seen = {(mac.gpu_renderer, mac.hardware_concurrency, mac.device_memory) for mac in macs}

    assert host not in seen
    assert (host[0], 14, 16 if host_memory == 32 else 32) in seen


def test_max_chip_is_not_this_mac(host_mac: Callable):
    """Память M4 Max сайт всегда видит как 32 ГБ: с теми же ядрами это был бы сам этот Мак."""
    host_mac(chip='Apple M4 Max', model='MacBook Pro 16', cores=16, memory_mb=64 * 1024)
    assert ('MacBook Pro 16 · M4 Max', 16, 32) not in draw_macs(1000)


def test_neo_has_no_double(host_mac: Callable):
    """MacBook Neo бывает только один: вместо двойника он показывает себя."""
    host_mac(chip='Apple A18 Pro', model='MacBook Neo', cores=6, memory_mb=8 * 1024)
    assert DeviceCatalog().list_host_macs() == ()


@pytest.fixture
def steady_seeds(monkeypatch: pytest.MonkeyPatch):
    """Одни и те же случайные seed в каждом запуске."""
    monkeypatch.setattr(device_module, 'generate_seed', partial(random.Random(4).randint, 1, 2 ** 31 - 1))


def draw_profiles(catalog: DeviceCatalog, count: int, others: tuple[Profile, ...] = (), **fields) -> list[Profile]:
    """Новые профили abs по одному: каждый видит устройства всех прежних."""
    profiles: list[Profile] = []
    for index in range(count):
        draft = Profile(name=f'Shop {index}', browser=BrowserKind.ABS, **fields)
        seed = catalog.draw_seed(profile=draft, others=[*others, *profiles])
        profiles.append(draft.model_copy(update={'seed': seed}))

    return profiles


@pytest.mark.parametrize(
    ('system', 'paths', 'has_gpu'),
    [
        ('linux', [], False),
        ('linux', ['/dev/dri/renderD128'], True),
        ('linux', ['/dev/nvidia0'], True),
        ('linux', ['/dev/dri/card0', '/dev/nvidiactl'], False),
        ('darwin', [], True),
    ],
)
def test_gpu_of_linux(monkeypatch: pytest.MonkeyPatch, system: str, paths: list[str], has_gpu: bool):
    """У виртуальной машины есть card0 без ускорения, рисует только renderD, а в контейнере NVIDIA только nvidia0."""
    monkeypatch.setattr(sys, 'platform', system)
    monkeypatch.setattr(Path, 'glob', lambda folder, pattern: (path for path in paths if fnmatch(path, f'{folder}/{pattern}')))
    assert HostDevice.has_gpu.__wrapped__() is has_gpu


@pytest.mark.parametrize('platform', [FingerprintPlatform.WINDOWS, FingerprintPlatform.LINUX])
@pytest.mark.parametrize(('has_gpu', 'names'), [(False, set()), (True, {'GeForce'})])
def test_server_claims_built_in_graphics(
    linux_server: None,
    monkeypatch: pytest.MonkeyPatch,
    steady_seeds: None,
    platform: FingerprintPlatform,
    has_gpu: bool,
    names: set[str],
):
    """Без видеокарты кадр рисуется в сотни раз дольше, чем на GeForce: новые профили берут встроенную графику."""
    monkeypatch.setattr(HostDevice, 'has_gpu', lambda: has_gpu)
    catalog = DeviceCatalog()
    profiles = draw_profiles(catalog, 40, fingerprint_platform=platform)
    renderers = [catalog.determine_device(profile=profile, platform=platform).gpu_renderer for profile in profiles]
    assert {'GeForce' for renderer in renderers if 'GeForce' in renderer} == names
    assert len({catalog.determine_traits(profile).hardware for profile in profiles}) == 40


@pytest.mark.parametrize(
    ('name', 'is_discrete'),
    [
        ('NVIDIA GeForce RTX 3050 Laptop GPU', True),
        ('AMD Radeon RX 7600', True),
        ('Intel(R) Arc(TM) B580 Graphics', True),
        ('Intel(R) Arc(TM) 140V GPU (16GB)', False),
        ('AMD Radeon(TM) 890M Graphics', False),
        ('Mesa Intel(R) Arc(tm) Graphics (MTL)', False),
    ],
)
def test_discrete_card_by_name(name: str, is_discrete: bool):
    """Своя видеокарта и графика внутри процессора различаются только именем."""
    assert bool(DISCRETE_GPU_PATTERN.search(name)) is is_discrete


@pytest.mark.parametrize('others', [(), (Profile(name='Mail', browser=BrowserKind.CHROME),)])
@pytest.mark.parametrize(
    ('host', 'count'),
    [
        ({}, 7),
        ({'chip': 'Apple M4', 'model': 'Mac mini', 'cores': 10, 'memory_mb': 16 * 1024}, 9),
        ({'chip': 'Apple M3', 'model': 'MacBook Air 13', 'cores': 8, 'memory_mb': 16 * 1024}, 3),
    ],
)
def test_every_mac_before_repeat(host_mac: Callable, steady_seeds: None, host: dict, count: int, others: tuple[Profile, ...]):
    """Новым профилям достаются разные Маки, пока они есть, и профиль на Chrome ни одного из них не занимает."""
    host_mac(**host)
    catalog = DeviceCatalog()
    profiles = draw_profiles(catalog=catalog, count=count + 1, others=others)
    shown = [catalog.determine_traits(profile).hardware for profile in profiles]
    assert set(shown[:count]) == catalog.list_hardware(FingerprintPlatform.MACOS)
    assert len(set(shown)) == count


@pytest.mark.parametrize(
    ('platform', 'count'),
    [(FingerprintPlatform.MACOS, 3), (FingerprintPlatform.WINDOWS, 6), (FingerprintPlatform.LINUX, 6)],
)
def test_first_profiles_differ_in_cores(host_mac: Callable, steady_seeds: None, platform: FingerprintPlatform, count: int):
    """Профили на одном IP сайт с Fingerprint Pro разводит по числу ядер: у первых оно разное."""
    catalog = DeviceCatalog()
    profiles = draw_profiles(catalog=catalog, count=count, fingerprint_platform=platform)
    cores = [catalog.determine_device(profile=profile, platform=platform).hardware_concurrency for profile in profiles]
    assert len(set(cores)) == count


@pytest.mark.parametrize(
    ('fields', 'is_same'),
    [
        ({}, True),
        ({'fingerprint_config': {'hardware_concurrency': '11'}}, True),
        ({'fingerprint_config': {'hardware_concurrency': 14}}, False),
        ({'proxy_id': 'paris'}, False),
        ({'proxy_port': 10002}, False),
        ({'sticky_session': True}, False),
        ({'fingerprint_platform': FingerprintPlatform.WINDOWS, 'fingerprint_config': {'hardware_concurrency': 12}}, False),
    ],
)
def test_visitor_has_exit_and_cores(host_mac: Callable, fields: dict, is_same: bool):
    """Другое число ядер нужно только соседям по выходу: у своего прокси, порта и сессии выход свой."""
    catalog = DeviceCatalog()
    shop = {'name': 'Shop', 'browser': BrowserKind.ABS, 'proxy_id': 'berlin', 'fingerprint_config': {'hardware_concurrency': 12}}
    first, second = (catalog.determine_traits(Profile.model_validate(shop | changes)).visitor for changes in ({}, fields))
    assert (first == second) is is_same


def test_repeated_mac_has_another_system(host_mac: Callable, steady_seeds: None):
    """Разные Маки кончились: у повторов другая версия macOS или другой Dock, в окне экран у всех один."""
    catalog = DeviceCatalog()
    shown = set()
    for profile in draw_profiles(catalog=catalog, count=20):
        mac = catalog.determine_device(profile=profile, platform=FingerprintPlatform.MACOS)
        keys = catalog.generate_system_keys(profile=profile, platform=FingerprintPlatform.MACOS, headless=False)
        shown.add((mac.gpu_renderer, mac.hardware_concurrency, mac.device_memory, keys['platform_version'], keys['dock_height']))
    assert len(shown) == 20


@pytest.mark.parametrize(
    ('chip', 'model', 'cores'),
    [
        (None, 'MacBook Pro 16', 12),
        ('Apple M9', 'MacBook Pro 16', 14),
        ('Apple M4', None, 10),
        ('Apple M3 Ultra', 'Mac Studio', 32),
    ],
)
def test_unknown_mac_has_no_double(host_mac: Callable, chip: str | None, model: str | None, cores: int):
    """Intel, новый чип, неизвестная модель и 32 ядра остаются собой: похожего Мака в таблице нет."""
    host_mac(chip=chip, model=model, cores=cores)
    assert DeviceCatalog().list_host_macs() == ()


@pytest.mark.parametrize('macos', [(27, 3, 0), (26, 2, 0), (15, 6, 1), (13, 7, 8), (28, 1, 0)])
def test_macos_version_never_newer(host_mac: Callable, macos: tuple[int, int, int]):
    """Версия macOS — та же большая и не новее настоящей: новее шрифты и эмодзи не подтвердят."""
    host_mac(macos=macos)
    catalog = DeviceCatalog()
    for seed in range(1, 100):
        keys = catalog.generate_system_keys(
            profile=Profile(name='Shop', seed=seed),
            platform=FingerprintPlatform.MACOS,
            headless=True,
        )
        version = tuple(int(number) for number in keys['platform_version'].split('.'))
        assert version[0] == macos[0]
        assert version <= macos


def test_macos_version_grows_with_host(host_mac: Callable):
    """После обновления macOS версия профиля не идёт назад."""
    catalog = DeviceCatalog()
    seen = {seed: (0, 0, 0) for seed in range(1, 60)}
    for macos in [(26, 0, 0), (26, 4, 1), (26, 6, 2), (27, 0, 0), (27, 3, 0)]:
        host_mac(macos=macos)
        for seed, last in seen.items():
            text = catalog._draw_macos_version(seed)
            version = tuple(int(number) for number in text.split('.'))
            assert version >= last
            seen[seed] = version


@pytest.mark.parametrize(
    ('device', 'microphone', 'camera'),
    [
        ('macbook-pro-14-m1-pro-16', 'MacBook Pro Microphone (Built-in)', 'FaceTime HD Camera'),
        ('mac-mini-m4-16', 'HD Pro Webcam C920 (046d:082d)', 'HD Pro Webcam C920 (046d:082d)'),
    ],
)
def test_mac_media_names_by_model(host_mac: Callable, device: str, microphone: str, camera: str):
    """Имена камеры и микрофона — от модели: у Mac mini своих нет, у него веб-камера."""
    keys = DeviceCatalog().generate_system_keys(
        profile=Profile(name='Shop', device=device),
        platform=FingerprintPlatform.MACOS,
        headless=False,
    )
    media_devices = keys['media_devices']
    assert (media_devices['audioinput'], media_devices['videoinput']) == ([microphone], [camera])


@pytest.mark.parametrize(('system', 'device_table', 'is_named'), [
    ('linux', 6, True),
    ('win32', 6, True),
    ('linux', 5, False),
])
def test_mac_media_names_off_mac(monkeypatch: pytest.MonkeyPatch, system: str, device_table: int, is_named: bool):
    """Профиль macOS на сервере называет камеру и динамики: у MacBook список не бывает пустым. Старый отвечает как раньше."""
    monkeypatch.setattr(sys, 'platform', system)
    keys = DeviceCatalog().generate_system_keys(
        profile=Profile(name='Shop', device='macbook-pro-14-m1-pro-16', device_table=device_table),
        platform=FingerprintPlatform.MACOS,
        headless=True,
    )
    assert ('media_devices' in keys) is is_named


@pytest.mark.parametrize('system', ['win32', 'linux'])
def test_no_mac_display_elsewhere(monkeypatch: pytest.MonkeyPatch, system: str):
    """Вне macOS нет CoreGraphics: монитор неизвестен, а загрузка библиотеки упала бы."""
    monkeypatch.setattr(sys, 'platform', system)
    monkeypatch.setattr('antidetect.device.ctypes.CDLL', Mock(side_effect=FileNotFoundError('CoreGraphics')))
    assert HostDevice.find_host_display() is None


@pytest.mark.skipif(sys.platform != 'darwin', reason='CoreGraphics есть только на macOS')
def test_display_of_this_mac_is_read():
    """Размер главного монитора один в обоих чтениях, масштаб и частота такие, какие бывают."""
    display = HostDevice.find_host_display()
    assert f'{display.width}x{display.height}' == HostDevice.determine_main_display()
    assert 1 <= display.scale <= 3
    assert 24 <= display.refresh_rate <= 360


@pytest.mark.skipif(sys.platform != 'darwin', reason='sysctl, ioreg и sw_vers есть только на macOS')
@pytest.mark.parametrize('name', ['find_apple_chip', 'find_mac_model', 'determine_macos_version'])
def test_mac_read_from_cron_script(monkeypatch: pytest.MonkeyPatch, name: str):
    """cron запускает скрипты с PATH=/usr/bin:/bin, а sysctl и ioreg лежат в /usr/sbin."""
    monkeypatch.setenv('PATH', '/usr/bin:/bin')
    method = getattr(HostDevice, name)
    method.cache_clear()
    method()


@pytest.mark.parametrize(
    ('product', 'model'),
    [
        ('MacBook Pro (16-inch, Nov 2024)', 'MacBook Pro 16'),
        ('MacBook Air (M1, 2020)', 'MacBook Air 13'),
        ('MacBook Air (15-inch, M3, 2024)', 'MacBook Air 15'),
        ('iMac (24-inch, 2024, Four ports)', 'iMac 24'),
        ('Mac mini (2024)', 'Mac mini'),
        ('Mac Pro (2023)', None),
    ],
)
def test_mac_model_read_from_ioreg(monkeypatch: pytest.MonkeyPatch, product: str, model: str | None):
    """Модель Мака берётся из ответа ioreg, неизвестная — None."""
    monkeypatch.setattr(device_module.sys, 'platform', 'darwin')
    HostDevice.find_mac_model.cache_clear()
    text = f'  "product-description" = <"{product}">\n'
    monkeypatch.setattr(
        device_module.subprocess,
        'run',
        lambda *_, **__: subprocess.CompletedProcess(args=[], returncode=0, stdout=text),
    )
    assert HostDevice.find_mac_model() == model
    HostDevice.find_mac_model.cache_clear()


def test_linux_server_draws_devices(linux_server: None):
    """На Linux seed нового профиля выбирает ПК, которого другие профили не показывают, host показывает сам сервер."""
    catalog = DeviceCatalog()
    profiles: list[Profile] = []
    for number in range(8):
        draft = Profile(name=f'Shop {number}', browser=BrowserKind.ABS)
        profiles.append(draft.model_copy(update={'seed': catalog.draw_seed(profile=draft, others=profiles)}))
    shown = [catalog.determine_traits(profile).hardware for profile in profiles]
    assert len(set(shown)) == len(profiles)
    own = catalog.determine_traits(Profile(name='Own', browser=BrowserKind.ABS, device='host'))
    assert own.hardware == catalog.determine_host_hardware()
