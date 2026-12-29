import json
import subprocess
import sys
from collections.abc import Callable

import pytest
from nicegui.testing.user_simulation import user_simulation
from patchright._impl._driver import compute_driver_executable

from antidetect.constants import DEVICE_TABLE
from antidetect.device import DeviceCatalog
from antidetect.gui.constants import NEW_SYSTEM_TITLE_BY_NAME
from antidetect.gui.device import DeviceFields
from antidetect.gui.language import say_template
from antidetect.gui.slots import DEVICE_OPTION_LABEL
from antidetect.gui.structures import ProfileForm
from antidetect.structures import BrowserKind, FingerprintPlatform, Profile
from tests.conftest import needs_posix


@pytest.fixture(autouse=True)
def mac_host(host_mac: Callable):
    """Тесты идут как на Маке: Windows и Linux — чужие ОС, macOS — своя."""


class FakeSelect:
    """Выпадающий список без страницы: тесту хватает того, что ему передали варианты."""

    def set_options(self, options: dict | list, value: str | None = None):
        self.options = options
        self.value = value


def make_fields(profile: Profile) -> tuple[DeviceFields, dict]:
    form = ProfileForm(seed=profile.seed, device_table=profile.device_table, fingerprint_platform=profile.fingerprint_platform or '')
    fields = DeviceFields(form)
    return fields, fields.load(profile)


def test_device_fields_show_preset_and_own_change():
    """Редактор показывает выбранное устройство и свою правку профиля, а в JSON остаются только прочие ключи."""
    profile = Profile(
        name='Shop',
        browser=BrowserKind.ABS,
        fingerprint_platform=FingerprintPlatform.WINDOWS,
        device='windows-rtx-3060',
        fingerprint_config={'device_memory': 32, 'fonts': 'all'},
    )
    fields, other_keys = make_fields(profile)
    assert 'RTX 3060' in fields.form.gpu_renderer
    assert (fields.form.hardware_concurrency, fields.form.device_memory, fields.form.screen) == (12, 32, '1920 × 1080')
    assert other_keys == {'fonts': 'all'}


def test_device_fields_keep_only_changes():
    """Сохраняется только то, что отличается от устройства: нетронутые поля в профиль не пишутся."""
    profile = Profile(name='Shop', browser=BrowserKind.ABS, fingerprint_platform=FingerprintPlatform.WINDOWS, device='windows-uhd-620')
    fields, other_keys = make_fields(profile)
    assert fields.generate_config(other_keys) == {}
    fields.form.device_memory = 16
    fields.form.screen = '1920x1080'
    assert fields.generate_config({'fonts': 'all'}) == {'fonts': 'all', 'device_memory': 16, 'screen_width': 1920, 'screen_height': 1080}
    assert fields.generate_device_name() == 'windows-uhd-620'


def test_device_fields_auto_follows_seed():
    """Auto — устройство по зерну: в профиле не хранится, поля показывают то, что вытянет зерно."""
    profile = Profile(name='Shop', browser=BrowserKind.ABS, seed=4242, fingerprint_platform=FingerprintPlatform.LINUX)
    fields, _ = make_fields(profile)
    auto = DeviceCatalog().determine_auto_device(platform=FingerprintPlatform.LINUX, seed=4242, table=DEVICE_TABLE)
    assert fields.form.gpu_renderer == auto.gpu_renderer
    assert fields.generate_device_name() is None


def test_device_fields_host_os_keeps_keys_in_json():
    """На ОС компьютера полей устройства нет: ключи профиля остаются в JSON как есть."""
    profile = Profile(name='Shop', browser=BrowserKind.ABS, fingerprint_platform=FingerprintPlatform.MACOS, fingerprint_config={'gpu_renderer': 'X'})
    fields, other_keys = make_fields(profile)
    assert other_keys == {'gpu_renderer': 'X'}
    assert fields.generate_config(other_keys) == {'gpu_renderer': 'X'}
    assert fields.generate_device_name() is None


@pytest.mark.parametrize(
    ('renderer', 'label'),
    [
        ('ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 (0x00002504) Direct3D11 vs_5_0 ps_5_0, D3D11)', 'NVIDIA GeForce RTX 3060'),
        ('ANGLE (Apple, ANGLE Metal Renderer: Apple M2, Unspecified Version)', 'Apple M2'),
        ('ANGLE (Intel, Mesa Intel(R) UHD Graphics 620 (KBL GT2), OpenGL 4.6)', 'Mesa Intel(R) UHD Graphics 620 (KBL GT2)'),
        ('ANGLE (NVIDIA Corporation, NVIDIA GeForce GTX 1660 SUPER/PCIe/SSE2, OpenGL 4.5.0)', 'NVIDIA GeForce GTX 1660 SUPER'),
        ('Custom GPU', 'Custom GPU'),
    ],
)
def test_gpu_label_short(renderer: str, label: str):
    """В списке видеокарт — короткое имя из строки WebGL-рендерера."""
    assert DeviceCatalog.generate_gpu_label(renderer) == label


def test_device_fields_seed_keeps_chosen_edits():
    """Новое зерно перерисовывает только Auto: правки выбранного устройства остаются, у Auto поля меняются."""
    profile = Profile(name='Shop', browser=BrowserKind.ABS, seed=11, fingerprint_platform=FingerprintPlatform.WINDOWS, device='windows-uhd-620')
    fields, _ = make_fields(profile)
    fields.device_select = fields.gpu_select = fields.screen_select = FakeSelect()
    fields.form.device_memory = 16
    fields.form.seed = 4242
    fields.refresh()
    assert fields.form.device_memory == 16
    fields.form.device = ''
    fields.refresh()
    auto = DeviceCatalog().determine_auto_device(platform=FingerprintPlatform.WINDOWS, seed=4242, table=DEVICE_TABLE)
    assert fields.form.gpu_renderer == auto.gpu_renderer


@needs_posix
async def test_device_fields_page_keeps_chosen_device():
    """На странице поля показывают выбранное устройство чужой ОС, а смена ОС заполняет их устройством новой."""
    profile = Profile(name='Shop', browser=BrowserKind.ABS, seed=7, fingerprint_platform=FingerprintPlatform.WINDOWS, device='windows-rtx-3060')
    fields, _ = make_fields(profile)
    async with user_simulation(fields.add) as user:
        await user.open('/')
        assert (fields.device_select.value, fields.form.device) == ('windows-rtx-3060', 'windows-rtx-3060')
        assert 'RTX 3060' in fields.gpu_select.value
        assert fields.screen_select.value == '1920 × 1080'
        fields.form.fingerprint_platform = 'linux'
        fields.refresh()
        auto = DeviceCatalog().determine_auto_device(platform=FingerprintPlatform.LINUX, seed=7, table=DEVICE_TABLE)
        assert (fields.form.device, fields.gpu_select.value, fields.form.gpu_renderer) == ('', auto.gpu_renderer, auto.gpu_renderer)


@pytest.mark.parametrize(('label', 'expected'), [
    ('Auto: Desktop · NVIDIA GeForce RTX 3060 · Ryzen 5 5600', 'Auto: Desktop · Ryzen 5 5600'),
    ('Laptop · Intel Iris Xe Graphics (TGL GT2) · Core i5-1135G7', 'Laptop · Core i5-1135G7'),
    ('Desktop · NVIDIA GeForce RTX 3060', 'Desktop · NVIDIA GeForce RTX 3060'),
    ('Auto: MacBook Pro 14″ · M3 Pro · 18 GB', 'Auto: MacBook Pro 14″ · M3 Pro · 18 GB'),
])
def test_closed_device_field_shows_processor(label: str, expected: str):
    """Полное имя шире поля, и поле резало его конец: «Ryzen 5 5600» становился «Ryzen 5». Видеокарта стоит в соседнем поле."""
    node, _ = compute_driver_executable()
    label_script = say_template(DEVICE_OPTION_LABEL)
    script = f'console.log(JSON.stringify(({label_script})({json.dumps({"label": label})})))'
    completed = subprocess.run([node, '--eval', script], capture_output=True, check=True, timeout=30)
    assert json.loads(completed.stdout) == expected


def test_device_picker_hides_retired_devices():
    """Устройства старше семи лет из старой таблицы в списке не предлагаются, но у профиля, где такое выбрано, оно остаётся."""
    profile = Profile(name='Shop', browser=BrowserKind.ABS, fingerprint_platform=FingerprintPlatform.WINDOWS)
    fields, _ = make_fields(profile)
    options = fields._generate_device_options(FingerprintPlatform.WINDOWS)
    assert 'windows-uhd-620' not in options
    assert 'windows-rtx-3060' in options
    fields.form.device = 'windows-uhd-620'
    assert 'windows-uhd-620' in fields._generate_device_options(FingerprintPlatform.WINDOWS)


@pytest.mark.parametrize(
    ('system', 'current', 'names'),
    [
        ('win32', '', ['', 'windows']),
        ('win32', 'macos', ['', 'windows', 'macos']),
        ('linux', '', ['', 'windows', 'linux']),
        ('linux', 'macos', ['', 'windows', 'macos', 'linux']),
        ('darwin', '', ['', 'windows', 'macos', 'linux', 'mix']),
    ],
)
def test_visible_systems_not_offered(monkeypatch: pytest.MonkeyPatch, system: str, current: str, names: list[str]):
    """На Windows сайты сразу видят чужую macOS и Linux, на Linux чужую macOS: их не предлагаем, но выбранную раньше показываем."""
    monkeypatch.setattr(sys, 'platform', system)
    assert list(DeviceFields.list_system_titles(titles=NEW_SYSTEM_TITLE_BY_NAME, current=current)) == names
