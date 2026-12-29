from collections.abc import Callable
from typing import NamedTuple

import pytest

from antidetect.constants import DEVICE_PRESETS_BY_PLATFORM, MAC_BASES
from antidetect.device import DeviceCatalog, HostDevice
from antidetect.structures import FingerprintPlatform


class MacFact(NamedTuple):
    """Мак, как его продавала Apple: первая macOS и память в ГБ для каждого числа ядер."""

    first_macos: int
    memory_by_cores: dict[int, set[int]]


# Страницы Tech Specs на support.apple.com, macOS по дате выхода модели.
FACT_BY_MAC: dict[tuple[str, str], MacFact] = {
    ('A18 Pro', 'MacBook Neo'): MacFact(26, {6: {8}}),
    ('M1', 'MacBook Air 13'): MacFact(11, {8: {8, 16}}),
    ('M1', 'MacBook Pro 13'): MacFact(11, {8: {8, 16}}),
    ('M1', 'iMac 24'): MacFact(11, {8: {8, 16}}),
    ('M1', 'Mac mini'): MacFact(11, {8: {8, 16}}),
    ('M1 Pro', 'MacBook Pro 14'): MacFact(12, {8: {16, 32}, 10: {16, 32}}),
    ('M1 Pro', 'MacBook Pro 16'): MacFact(12, {10: {16, 32}}),
    ('M1 Max', 'MacBook Pro 14'): MacFact(12, {10: {32, 64}}),
    ('M1 Max', 'MacBook Pro 16'): MacFact(12, {10: {32, 64}}),
    ('M1 Max', 'Mac Studio'): MacFact(12, {10: {32, 64}}),
    ('M2', 'MacBook Air 13'): MacFact(12, {8: {8, 16, 24}}),
    ('M2', 'MacBook Air 15'): MacFact(13, {8: {8, 16, 24}}),
    ('M2', 'MacBook Pro 13'): MacFact(12, {8: {8, 16, 24}}),
    ('M2', 'Mac mini'): MacFact(13, {8: {8, 16, 24}}),
    ('M2 Pro', 'MacBook Pro 14'): MacFact(13, {10: {16, 32}, 12: {16, 32}}),
    ('M2 Pro', 'MacBook Pro 16'): MacFact(13, {12: {16, 32}}),
    ('M2 Pro', 'Mac mini'): MacFact(13, {10: {16, 32}, 12: {16, 32}}),
    ('M2 Max', 'MacBook Pro 14'): MacFact(13, {12: {32, 64, 96}}),
    ('M2 Max', 'MacBook Pro 16'): MacFact(13, {12: {32, 64, 96}}),
    ('M2 Max', 'Mac Studio'): MacFact(13, {12: {32, 64, 96}}),
    ('M3', 'MacBook Air 13'): MacFact(14, {8: {8, 16, 24}}),
    ('M3', 'MacBook Air 15'): MacFact(14, {8: {8, 16, 24}}),
    ('M3', 'MacBook Pro 14'): MacFact(14, {8: {8, 16, 24}}),
    ('M3', 'iMac 24'): MacFact(14, {8: {8, 16, 24}}),
    ('M3 Pro', 'MacBook Pro 14'): MacFact(14, {11: {18, 36}, 12: {18, 36}}),
    ('M3 Pro', 'MacBook Pro 16'): MacFact(14, {12: {18, 36}}),
    ('M3 Max', 'MacBook Pro 14'): MacFact(14, {14: {36, 96}, 16: {48, 64, 128}}),
    ('M3 Max', 'MacBook Pro 16'): MacFact(14, {14: {36, 96}, 16: {48, 64, 128}}),
    ('M4', 'MacBook Air 13'): MacFact(15, {10: {16, 24, 32}}),
    ('M4', 'MacBook Air 15'): MacFact(15, {10: {16, 24, 32}}),
    ('M4', 'MacBook Pro 14'): MacFact(15, {10: {16, 24, 32}}),
    ('M4', 'iMac 24'): MacFact(15, {8: {16, 24}, 10: {16, 24, 32}}),
    ('M4', 'Mac mini'): MacFact(15, {10: {16, 24, 32}}),
    ('M4 Pro', 'MacBook Pro 14'): MacFact(15, {12: {24, 48}, 14: {24, 48}}),
    ('M4 Pro', 'MacBook Pro 16'): MacFact(15, {14: {24, 48}}),
    ('M4 Pro', 'Mac mini'): MacFact(15, {12: {24, 48, 64}, 14: {24, 48, 64}}),
    ('M4 Max', 'MacBook Pro 14'): MacFact(15, {14: {36}, 16: {48, 64, 128}}),
    ('M4 Max', 'MacBook Pro 16'): MacFact(15, {14: {36}, 16: {48, 64, 128}}),
    ('M4 Max', 'Mac Studio'): MacFact(15, {14: {36}, 16: {48, 64, 128}}),
    ('M5', 'MacBook Air 13'): MacFact(26, {10: {16, 24, 32}}),
    ('M5', 'MacBook Air 15'): MacFact(26, {10: {16, 24, 32}}),
    ('M5', 'MacBook Pro 14'): MacFact(26, {10: {16, 24, 32}}),
    ('M5 Pro', 'MacBook Pro 14'): MacFact(26, {15: {24, 48, 64}, 18: {24, 48, 64}}),
    ('M5 Pro', 'MacBook Pro 16'): MacFact(26, {18: {24, 48, 64}}),
    ('M5 Max', 'MacBook Pro 14'): MacFact(26, {18: {36, 48, 64, 128}}),
    ('M5 Max', 'MacBook Pro 16'): MacFact(26, {18: {36, 48, 64, 128}}),
    ('M6', 'MacBook Pro 14'): MacFact(27, {12: {16, 24, 32}}),
}
# Ядра и память выбираются порознь, таких пар Apple не продавала. Они остаются: у прежних
# профилей устройство не меняется. Список не должен расти.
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

# Семейство GPU у M3 и M4 одно, первая macOS разная. Правка сменит устройство прежним профилям.
M4_BEFORE_ITS_MACOS = pytest.mark.xfail(strict=True, reason='M3 на macOS 14 показывает M4')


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


@pytest.mark.parametrize(('chip', 'model', 'cores', 'macos'), [
    ('M1', 'MacBook Air 13', 8, (12, 7, 6)),
    ('M2', 'MacBook Air 13', 8, (12, 7, 6)),
    ('M4', 'Mac mini', 10, (15, 7, 9)),
    ('M4 Pro', 'MacBook Pro 16', 14, (15, 7, 9)),
    ('M5', 'MacBook Pro 14', 10, (26, 7, 5)),
    pytest.param('M3', 'MacBook Air 13', 8, (14, 8, 3), marks=M4_BEFORE_ITS_MACOS),
    pytest.param('M3', 'MacBook Pro 14', 8, (14, 8, 3), marks=M4_BEFORE_ITS_MACOS),
    pytest.param('M3 Max', 'MacBook Pro 16', 16, (14, 8, 3), marks=M4_BEFORE_ITS_MACOS),
])
def test_macs_run_macos_of_host(host_mac: Callable, chip: str, model: str, cores: int, macos: tuple[int, int, int]):
    """Профиль показывает macOS этого Мака: Мак, который вышел с более новой, выдаёт подмену."""
    host_mac(chip=f'Apple {chip}', model=model, cores=cores, macos=macos)
    too_new = {
        (find_chip(base.gpu_renderer), base.model)
        for base in DeviceCatalog().list_host_macs()
        if FACT_BY_MAC[find_chip(base.gpu_renderer), base.model].first_macos > macos[0]
    }
    assert too_new == set()
