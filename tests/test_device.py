import json
import re
from pathlib import Path

import pytest

from antidetect.constants import (
    DEVICE_MEMORY_CHOICES,
    DEVICE_PRESETS_BY_PLATFORM,
    DEVICE_TABLE,
    HARDWARE_CONCURRENCY_CHOICES,
)
from antidetect.device import DeviceCatalog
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
    assert profile.device_table == DEVICE_TABLE == max(preset.table for presets in DEVICE_PRESETS_BY_PLATFORM.values() for preset in presets)
    catalog = DeviceCatalog()
    first = catalog.determine_device(profile=profile, platform=FingerprintPlatform.WINDOWS)
    assert first.table == 2
    assert catalog.determine_device(profile=profile, platform=FingerprintPlatform.WINDOWS) == first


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
        drawn = {catalog.determine_auto_device(platform=platform, seed=seed, table=DEVICE_TABLE).name for seed in range(1, 3001)}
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
    [preset for preset in DEVICE_PRESETS_BY_PLATFORM[FingerprintPlatform.LINUX] if preset.table > 1],
    ids=lambda preset: preset.name,
)
def test_linux_device_without_webgpu(preset):
    """Новое устройство Linux — видеокарта, которой Chrome 159 не даёт WebGPU (AMD, Intel до Gen12): у личности Linux в abs WebGPU нет."""
    assert 'NVIDIA' not in preset.gpu_renderer
    assert 'radeonsi' in preset.gpu_renderer or re.search(r'\((SKL|KBL|CFL|WHL|CML|ICL) GT\d\)', preset.gpu_renderer)
