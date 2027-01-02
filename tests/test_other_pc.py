import re
import sys
from collections.abc import Callable
from functools import partial
from pathlib import Path

import pytest
from nicegui.testing.user_simulation import user_simulation

from antidetect.browser import ChromeSetup
from antidetect.constants import DEVICE_PRESETS_BY_PLATFORM, HOST_DEVICE
from antidetect.device import DeviceCatalog
from antidetect.gui.constants import (
    ABS_OWN_PC_HINT,
    BROWSER_HINT_BY_KIND,
    HOST_MAC_HINT,
    NO_FIT_PC_HINT,
    NO_OTHER_PC_HINT,
    OTHER_PC_HINT,
    OTHER_PC_NOTE,
    RENEW_NOISE_TEXT,
    RENEW_PC_TEXT,
)
from antidetect.gui.device import DeviceFields
from antidetect.gui.editor import ProfileEditor
from antidetect.gui.fingerprint import FingerprintActions, FingerprintSummarizer
from antidetect.gui.launch import ProfileStarter
from antidetect.gui.state import GuiState
from antidetect.gui.structures import ProfileForm
from antidetect.manager import ProfileManager
from antidetect.structures import (
    BrowserKind,
    DevicePreset,
    FingerprintPlatform,
    Profile,
    Settings,
)
from tests.conftest import needs_posix, needs_windows, show_editor
from tests.test_gui_editor import FakeLabel, FakeSelect

PC_LIST = DEVICE_PRESETS_BY_PLATFORM[FingerprintPlatform.WINDOWS]


@pytest.fixture
def manager(tmp_path: Path, host_pc: Callable) -> ProfileManager:
    """Менеджер с пустым хранилищем на ПК с RTX 4060 и новой сборкой abs."""
    return ProfileManager(tmp_path)


def read_card(preset: DevicePreset) -> tuple[str, str]:
    """Производитель и номер PCI карты из WebGL."""
    return re.match(r'ANGLE \((\w+), .+ \(0x0000(\w{4})\)', preset.gpu_renderer).groups()


def make_pc_fields(**values: object) -> DeviceFields:
    """Поля устройства с подписями без страницы."""
    fields = DeviceFields(ProfileForm(seed=7, **values))
    fields.device_select = FakeSelect()
    fields.mac_label = FakeLabel()
    fields.pc_label = FakeLabel()

    return fields


def make_profile(device: str | None = 'windows-rtx-3060', **values: object) -> Profile:
    """Профиль abs с выбранным ПК."""
    return Profile(name='Shop', browser=BrowserKind.ABS, device=device, **values)


@pytest.mark.parametrize('preset', PC_LIST, ids=lambda preset: preset.name)
def test_every_card_has_generation(preset: DevicePreset):
    """У каждой карты таблицы есть поколение: без него новая карта прошла бы за старую."""
    assert DeviceCatalog.determine_generation(*read_card(preset)) is not None


@pytest.mark.parametrize(
    ('vendor', 'cards'),
    [
        ('NVIDIA', ['1050', '1B80', '1F82', '2504', '2882', '2F04']),
        # Vega Ryzen 5000, RX 5700, RX 6600, RX 7600, RX 9070.
        ('AMD', ['1638', '731F', '73FF', '7480', '7550']),
        # Ryzen 6000 с RDNA 2 рядом с Vega того же ряда номеров.
        ('AMD', ['164C', '1681', '15BF']),
        # UHD 620, Iris Xe, Arc A770, Core Ultra 100, Arc B580.
        ('Intel', ['5917', '9A49', '56A0', '7D55', 'E20B']),
    ],
)
def test_generations_go_up(vendor: str, cards: list[str]):
    """Поколения идут от старых к новым, регистр номера не важен."""
    places = [DeviceCatalog.determine_generation(vendor, card.lower()) for card in cards]
    assert None not in places
    assert places == sorted(set(places))


@pytest.mark.parametrize(('vendor', 'card_id'), [('NVIDIA', '9999'), ('Matrox', '2882'), ('AMD', '')])
def test_unknown_card_has_no_generation(vendor: str, card_id: str):
    """Карту, которой нет в таблице, не угадываем."""
    assert DeviceCatalog.determine_generation(vendor, card_id) is None


@pytest.mark.parametrize(
    ('vendor', 'card_id', 'is_laptop'),
    [('NVIDIA', '2882', False), ('NVIDIA', '2520', True), ('AMD', '73FF', False), ('Intel', 'A7A0', True)],
)
def test_offered_pcs_are_close(host_pc: Callable, vendor: str, card_id: str, is_laptop: bool):
    """В списке только карты того же производителя, не новее настоящей, и компьютеры того же вида."""
    host_pc(vendor=vendor, card_id=card_id, is_laptop=is_laptop)
    offered = DeviceCatalog().list_other_pcs()
    own_generation = DeviceCatalog.determine_generation(vendor, card_id)
    expected = [
        preset
        for preset in PC_LIST
        if preset.weight
        and preset.is_laptop is is_laptop
        and read_card(preset)[0] == vendor
        and DeviceCatalog.determine_generation(*read_card(preset)) <= own_generation
    ]
    assert offered == expected
    assert offered


@pytest.mark.parametrize(
    ('host', 'reason'),
    [
        ({'card_id': '9999'}, NO_OTHER_PC_HINT),
        ({'vendor': 'Matrox'}, NO_OTHER_PC_HINT),
        ({'card_id': ''}, NO_OTHER_PC_HINT),
        # GTX 1060 известна, но в таблице все карты NVIDIA новее.
        ({'card_id': '1C03'}, NO_FIT_PC_HINT),
        # RX 6500 XT не кодирует видео, а Ryzen 5 5600G старше неё и кодирует.
        ({'vendor': 'AMD', 'card_id': '743F'}, NO_FIT_PC_HINT),
    ],
)
def test_host_without_doubles_says_why(host_pc: Callable, host: dict, reason: str):
    """Показать вместо себя некого: в списке только этот ПК, и под ним написано почему."""
    host_pc(**host)
    fields = make_pc_fields()
    fields._update_pcs()
    assert list(fields.device_select.options) == ['']
    assert fields.pc_label.text == f'{HOST_MAC_HINT} {reason}'
    assert DeviceFields.generate_browser_hint(BrowserKind.ABS) == ABS_OWN_PC_HINT


@pytest.mark.parametrize(('device', 'first'), [('', ''), (HOST_DEVICE, HOST_DEVICE)])
def test_picker_starts_with_this_pc(host_pc: Callable, device: str, first: str):
    """Первым стоит этот ПК с его картой, и у профиля с 'host' это та же строка."""
    fields = make_pc_fields(device=device)
    options = fields._generate_pc_options()
    assert list(options.items())[0] == (first, 'This PC · NVIDIA GeForce RTX 4060')
    assert options['windows-rtx-3060'] == 'Desktop · NVIDIA GeForce RTX 3060'
    assert 'windows-rtx-5070-i5-14600k' not in options
    assert 'windows-gtx-1650' not in options


def test_picker_names_no_foreign_screen(host_pc: Callable):
    """Экран остаётся настоящим, поэтому чужого экрана в названиях нет, а сами названия не повторяются."""
    titles = list(make_pc_fields()._generate_pc_options().values())
    assert not [title for title in titles if '×' in title]
    assert 'Desktop · NVIDIA GeForce RTX 3060 · 16 cores, 32 GB' in titles
    assert len(titles) == len(set(titles))


@pytest.mark.parametrize(
    ('device', 'text', 'is_warning'),
    [
        ('', HOST_MAC_HINT, False),
        ('windows-rtx-3060', OTHER_PC_HINT, False),
        ('windows-rtx-5070-i5-14600k', 'can have a video codec', True),
        ('windows-uhd-620', 'another vendor', True),
        ('windows-rtx-4060-laptop-i7-13650hx', 'not both laptops', True),
    ],
)
def test_unfit_pc_stays_with_warning(tmp_path: Path, host_pc: Callable, device: str, text: str, is_warning: bool):
    """Неподходящий ПК из профиля остаётся в списке, а окно и запуск о нём предупреждают."""
    fields = make_pc_fields(device=device)
    fields._update_pcs()
    assert device in fields.device_select.options
    assert text in fields.pc_label.text
    assert ('warn' in fields.pc_label.look) is is_warning
    setup = ChromeSetup(Settings())
    profile = make_profile(device or None)
    plan = setup.generate_plan(
        profile=profile,
        user_data_dir=tmp_path,
        proxy=None,
        browser_proxy=None,
        geo=None,
        headless=False,
        cdp=False,
        extension_paths=[],
    )
    assert any(text in warning for warning in setup.list_warnings(plan)) is is_warning


def test_unknown_device_stays(host_pc: Callable):
    """Имя, которого нет в таблице, не пропадает из профиля, когда список обновился."""
    fields = make_pc_fields(device='windows-gone')
    fields._update_pcs()
    assert fields.device_select.options['windows-gone'] == 'windows-gone'
    assert fields.form.device == 'windows-gone'


def test_other_pc_keeps_real_screen(host_pc: Callable):
    """Экран один с окном и без окна, поэтому вопроса о нём перед запуском нет, а свои ключи экрана остаются."""
    setup = ChromeSetup(Settings())
    profile = make_profile()
    assert setup.determine_screen(profile=profile, headless=True) is None
    assert setup.determine_headless_screen(profile) is None
    profile.fingerprint_config = {'screen_width': 1600, 'screen_height': 900}
    assert setup.determine_screen(profile=profile, headless=True) == (1600, 900)


@pytest.mark.parametrize(
    ('abs_version', 'device', 'title', 'graphics', 'has_note'),
    [
        ('159.0.8154.113-1', 'windows-rtx-3060-qhd', 'Windows · Desktop · 16 cores, 32 GB', 'NVIDIA GeForce RTX 3060', False),
        ('159.0.8154.113-1', None, 'This computer', 'The graphics card of this computer', True),
        # Старая сборка другой ПК не умеет: выбирать нечего.
        ('159.0.8154.59-7', None, 'This computer', 'The graphics card of this computer', False),
    ],
)
def test_summary_says_what_abs_shows(
    manager: ProfileManager,
    host_pc: Callable,
    abs_version: str,
    device: str | None,
    title: str,
    graphics: str,
    has_note: bool,
):
    """Карточка называет выбранный ПК с настоящим экраном, а под своим ПК ведёт к выбору другого."""
    host_pc(abs_version=abs_version)
    summary = FingerprintSummarizer(manager).summarize(make_profile(device))
    values = {line.title: line.value for line in summary.lines}
    assert (values['Device'], values['Graphics']) == (title, graphics)
    assert values['Screen'] == 'The screen of this computer'
    assert any(OTHER_PC_NOTE in note.text for note in summary.notes) is has_note


@pytest.mark.parametrize('device', ['windows-rtx-3060', None])
@pytest.mark.parametrize(('card_id', 'text'), [('2882', RENEW_PC_TEXT), ('9999', RENEW_NOISE_TEXT)])
def test_renew_says_what_changes(
    manager: ProfileManager,
    host_pc: Callable,
    device: str | None,
    card_id: str,
    text: str,
):
    """Диалог обещает другой ПК, а с незнакомой картой только новый шум."""
    host_pc(card_id=card_id)
    actions = FingerprintActions(GuiState(manager))
    assert actions._generate_renew_text(profiles=[make_profile(device)], other_count=0) == text


@pytest.mark.parametrize('system', ['darwin', 'linux'])
def test_other_systems_have_no_pc_list(
    monkeypatch: pytest.MonkeyPatch,
    host_mac: Callable,
    host_linux: Callable,
    system: str,
):
    """На Маке и Linux нового списка, подсказок и предупреждений нет, прежние тексты те же."""
    if system == 'linux':
        host_linux()
    assert sys.platform == system
    fields = DeviceFields(ProfileForm(seed=7))
    assert not fields.is_own_pc()
    assert DeviceCatalog().list_other_pcs() == []
    setup = ChromeSetup(Settings())
    profile = make_profile(fingerprint_platform=FingerprintPlatform.WINDOWS)
    assert not setup.is_pc_replaceable(profile)
    assert setup.find_other_pc(profile) is None
    assert setup.determine_screen(profile=profile, headless=False) == (1920, 1080)
    assert {kind: DeviceFields.generate_browser_hint(kind) for kind in BrowserKind} == BROWSER_HINT_BY_KIND


@needs_posix
async def test_mac_page_has_no_pc_hint(host_mac: Callable):
    """На странице Мака подпись под списком одна, как раньше."""
    fields = DeviceFields(ProfileForm(seed=7))
    async with user_simulation(fields.add) as user:
        await user.open('/')
        assert fields.pc_label is None
        assert fields.device_select.options == fields._generate_mac_options()


@needs_windows
async def test_editor_offers_other_pcs(manager: ProfileManager):
    """В редакторе есть Change device, а выбранный ПК попадает в профиль и в карточку."""
    state = GuiState(manager)
    profile = manager.store.save_profile(make_profile(None))
    editor = ProfileEditor(state=state, starter=ProfileStarter(state), on_created=lambda profile_id: None)
    async with user_simulation(partial(show_editor, editor, profile.profile_id)) as user:
        await user.open('/')
        await user.should_see(OTHER_PC_NOTE)
        user.find('Change device').click()
        await user.should_see(HOST_MAC_HINT)
        fields = editor.mapper.device_fields
        assert not fields.details_box.visible
        fields.device_select.set_value('windows-rtx-3060')
        editor._refresh()
        await user.should_see(OTHER_PC_HINT)
        await user.should_see('Windows · Desktop')
        await user.should_not_see(OTHER_PC_NOTE)
    assert manager.store.get_profile(profile.profile_id).device == 'windows-rtx-3060'
