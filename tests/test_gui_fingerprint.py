import json
import sys
from pathlib import Path

import pytest
from nicegui.testing.user_simulation import user_simulation

from antidetect.constants import DEVICE_TABLE
from antidetect.device import HostDevice
from antidetect.gui.constants import HOST_GPU_TEXT, NO_GPU_NOTE, SEED_OFF_NOTE
from antidetect.gui.device import DeviceFields
from antidetect.gui.editor import ProfileEditor
from antidetect.gui.fingerprint import FingerprintSummarizer
from antidetect.gui.state import GuiState
from antidetect.gui.structures import FingerprintSummary, ProfileForm
from antidetect.manager import ProfileManager
from antidetect.store import Store
from antidetect.structures import BrowserKind, FingerprintPlatform, Profile


class FakeSelect:
    """Выпадающий список без страницы."""

    def set_options(self, options: dict | list, value: str | None = None):
        self.options = options
        self.value = value


@pytest.fixture(autouse=True)
def mac_host(monkeypatch: pytest.MonkeyPatch):
    """Железо как у Мака на M2 Pro: 12 ядер, 24 ГБ."""
    monkeypatch.setattr(sys, 'platform', 'darwin')
    monkeypatch.setattr(HostDevice, 'determine_cores', staticmethod(lambda: 12))
    monkeypatch.setattr(HostDevice, 'determine_memory_mb', staticmethod(lambda: 24576))
    monkeypatch.setattr(HostDevice, 'find_apple_chip', staticmethod(lambda: 'Apple M2 Pro'))


@pytest.fixture
def store(tmp_path: Path) -> Store:
    """Пустое хранилище во временной папке."""
    data_store = Store(tmp_path)
    data_store.load()

    return data_store


def summarize(store: Store, profile: Profile) -> FingerprintSummary:
    """Карточка профиля, который ещё ни разу не запускали."""
    return FingerprintSummarizer(store).summarize(profile=profile, browser_path=store.determine_browser_path(profile))


def find_value(summary: FingerprintSummary, title: str) -> tuple[str, str]:
    """Значение и источник строки карточки."""
    line = next(line for line in summary.device_lines if line.title == title)

    return line.value, line.source


def test_summary_takes_device_with_own_changes(store: Store):
    """Карточка берёт устройство с правками профиля, а шапка с правкой видеокарты не врёт."""
    profile = Profile(
        name='Shop',
        browser=BrowserKind.ABS,
        fingerprint_platform=FingerprintPlatform.WINDOWS,
        device='windows-rtx-3060',
        fingerprint_config={'device_memory': 16},
    )
    summary = summarize(store, profile)
    assert summary.device_title.startswith('Desktop · NVIDIA GeForce RTX 3060')
    assert find_value(summary, 'Memory') == ('16 GB', 'changed')
    assert find_value(summary, 'Graphics card') == ('NVIDIA GeForce RTX 3060', '')
    assert summary.system_title.startswith('Windows · Google Chrome')
    profile.fingerprint_config['gpu_renderer'] = 'ANGLE (AMD, AMD Radeon RX 6600 (0x000073FF) Direct3D11 vs_5_0 ps_5_0, D3D11)'
    changed = summarize(store, profile)
    assert changed.device_title == 'Changed device · AMD Radeon RX 6600'
    assert find_value(changed, 'Graphics card') == ('AMD Radeon RX 6600', 'changed')


@pytest.mark.parametrize(
    ('system', 'chip', 'gpu', 'has_no_gpu_note'),
    [
        ('darwin', 'Apple M2 Pro', 'Apple M2 Pro', False),
        ('darwin', None, HOST_GPU_TEXT, False),
        ('linux', None, HOST_GPU_TEXT, True),
    ],
)
def test_summary_host_names_no_gpu(
    store: Store,
    monkeypatch: pytest.MonkeyPatch,
    system: str,
    chip: str | None,
    gpu: str,
    has_no_gpu_note: bool,
):
    """Своя ОС: память округлена, как у Chrome, а видеокарту карточка не выдумывает."""
    monkeypatch.setattr(sys, 'platform', system)
    monkeypatch.setattr(HostDevice, 'find_apple_chip', staticmethod(lambda: chip))
    summary = summarize(store, Profile(name='Shop', browser=BrowserKind.ABS))
    assert find_value(summary, 'Graphics card') == (gpu, 'real')
    assert find_value(summary, 'CPU') == ('12 cores', 'real')
    assert find_value(summary, 'Memory') == ('16 GB', 'real')
    assert summary.system_title.endswith('real hardware')
    assert (NO_GPU_NOTE in [note.text for note in summary.device_notes]) is has_no_gpu_note


def test_summary_seed_off_shows_real_device(store: Store):
    """С seed off abs не берёт отпечаток: карточка показывает настоящее железо и говорит почему."""
    profile = Profile(
        name='Shop',
        browser=BrowserKind.ABS,
        fingerprint_platform=FingerprintPlatform.WINDOWS,
        fingerprint_config={'seed': 'off'},
    )
    summary = summarize(store, profile)
    assert summary.device_title == 'This Mac · Apple M2 Pro'
    assert SEED_OFF_NOTE in [note.text for note in summary.device_notes]
    assert summary.is_renewable


def test_summary_chrome_has_no_new_fingerprint(store: Store):
    """У Google Chrome нечего менять: настоящее устройство и один шум на все профили."""
    summary = summarize(store, Profile(name='Mail', browser=BrowserKind.CHROME))
    assert not summary.is_renewable
    assert summary.device_title == 'This computer, as it is'
    assert find_value(summary, 'Canvas, audio, WebGL')[0].startswith('Real: the same in every Google Chrome')


def test_form_new_fingerprint_drops_chosen(tmp_path: Path):
    """Кнопка нового отпечатка в форме сбрасывает выбранное устройство, его правки и ключи видеокарты."""
    editor = ProfileEditor(state=GuiState(ProfileManager(tmp_path)), on_saved=lambda: None, on_start=None)
    editor.form = ProfileForm(
        seed=7,
        device_table=1,
        fingerprint_platform='windows',
        device='windows-rtx-3060',
        device_memory=16,
        fingerprint_config='{"gpu_vendor": "NVIDIA", "fonts": "all"}',
    )
    editor.device_fields = DeviceFields(editor.form)
    editor.device_fields.device_select = editor.device_fields.gpu_select = editor.device_fields.screen_select = FakeSelect()
    editor._renew_fingerprint()
    assert (editor.form.device, editor.form.device_table) == ('', DEVICE_TABLE)
    assert editor.form.seed != 7
    assert json.loads(editor.form.fingerprint_config) == {'fonts': 'all'}
    auto = editor.device_fields.determine_preset(FingerprintPlatform.WINDOWS)
    assert editor.form.device_memory == auto.device_memory


# NiceGUI на старте заводит пул процессов, и multiprocessing под подменённой darwin ищет _posixsubprocess, которого на Windows нет.
@pytest.mark.skipif(sys.platform == 'win32', reason='the faked macOS host breaks the process pool of NiceGUI on Windows')
async def test_editor_keeps_own_values(tmp_path: Path):
    """Свой язык и часовой пояс не из списков и свёрнутые поля устройства переживают открытие и сохранение редактора."""
    manager = ProfileManager(tmp_path)
    profile = manager.store.save_profile(Profile(
        name='Shop',
        browser=BrowserKind.ABS,
        language='fr-CA',
        timezone='Etc/GMT-3',
        fingerprint_platform=FingerprintPlatform.WINDOWS,
        device='windows-rtx-3060',
        fingerprint_config={'device_memory': 32, 'fonts': 'all'},
    ))
    editor = ProfileEditor(state=GuiState(manager), on_saved=lambda: None, on_start=None)
    async with user_simulation(lambda: editor.show(profile.profile_id)) as user:
        await user.open('/')
        assert await editor._save() == profile.profile_id
    saved = manager.store.get_profile(profile.profile_id)
    assert (saved.language, saved.timezone) == ('fr-CA', 'Etc/GMT-3')
    assert saved.fingerprint_config == {'device_memory': 32, 'fonts': 'all'}
    assert saved.device == 'windows-rtx-3060'
