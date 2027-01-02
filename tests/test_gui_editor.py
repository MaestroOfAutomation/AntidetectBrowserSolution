import asyncio
import json
from collections.abc import Callable
from functools import partial
from pathlib import Path

import pytest
from nicegui.testing import UserInteraction
from nicegui.testing.user_simulation import user_simulation

from antidetect.constants import DEVICE_TABLE
from antidetect.gui.constants import (
    GPU_FORMAT_ERROR,
    IDENTITY_CHANGED_TEXT,
    LANGUAGE_FORMAT_ERROR,
    OTHER_CHIPS_TITLE,
    RENEW_USED_TEXT,
    SCREEN_FORMAT_ERROR,
    SEVERAL_MATCH_ERROR,
    TIMEZONE_FORMAT_ERROR,
)
from antidetect.gui.device import DeviceFields
from antidetect.gui.editor import ProfileEditor
from antidetect.gui.launch import ProfileStarter
from antidetect.gui.profile_form import ProfileFormMapper
from antidetect.gui.state import GuiState
from antidetect.gui.structures import ProfileForm
from antidetect.gui.widgets import Toast, TypedPicker
from antidetect.manager import ProfileManager
from antidetect.proxy import ProxyParser
from antidetect.store import Store
from antidetect.structures import BrowserKind, FingerprintPlatform, Profile
from tests.conftest import add_browser_data, needs_posix, show_editor


@pytest.fixture
def manager(tmp_path: Path, host_mac: Callable) -> ProfileManager:
    """Менеджер с пустым хранилищем на Маке с новой сборкой abs."""
    return ProfileManager(tmp_path)


@pytest.fixture
def editor(manager: ProfileManager) -> ProfileEditor:
    """Панель профиля без страницы."""
    state = GuiState(manager)

    return ProfileEditor(state=state, starter=ProfileStarter(state), on_created=lambda profile_id: None)


def find_picker(editor: ProfileEditor, field_name: str) -> TypedPicker:
    """Список панели, в который можно набрать текст."""
    pickers = editor.mapper.device_fields.typed_pickers + editor.typed_pickers

    return next(picker for picker in pickers if picker.field_name == field_name)


def make_mapper(store: Store, profile: Profile) -> ProfileFormMapper:
    """Форма, открытая на профиле."""
    mapper = ProfileFormMapper(store=store, form=ProfileForm())
    mapper.profile_id = profile.profile_id
    mapper.load(profile)

    return mapper


@pytest.mark.parametrize(
    'fields',
    [
        {'device': 'host'},
        {'device': 'macbook-air-13-m1-8'},
        {'language': 'fr-CA', 'timezone': 'Etc/GMT-3'},
        {'fingerprint_platform': 'windows', 'device': 'windows-rtx-3060', 'fingerprint_config': {'device_memory': 32, 'fonts': 'all'}},
        {'window_width': 1300, 'window_height': 800, 'sticky_session': True, 'start_urls': ['https://example.com']},
        {'lean': True},
    ],
)
def test_form_returns_what_it_got(manager: ProfileManager, fields: dict):
    """Открыть и закрыть редактор — профиль тот же: форма читает назад ровно то, что в неё положили."""
    profile = Profile(name='Shop', browser=BrowserKind.ABS, **fields)
    values = make_mapper(manager.store, profile).read().values
    assert {name: getattr(profile, name) for name in values} == values


@pytest.mark.parametrize(
    ('changes', 'problem', 'kept'),
    [
        ({'name': 'Mail'}, 'name', 'name'),
        ({'name': ' '}, 'name', 'name'),
        ({'seed': None}, 'seed', 'seed'),
        ({'fingerprint_config': '{"fonts"'}, 'fingerprint_config', 'fingerprint_config'),
        ({'custom_window': True, 'window_width': 5}, 'window', 'window_width'),
        # Ширину из тридцати цифр окно сохраняло, и GET /api/profiles отвечал 500 на весь список.
        ({'custom_window': True, 'window_width': 10001}, 'window', 'window_width'),
        ({'custom_window': True, 'window_height': 10 ** 30}, 'window', 'window_height'),
    ],
)
def test_wrong_field_keeps_saved_value(manager: ProfileManager, changes: dict, problem: str, kept: str):
    """Неверное поле названо в причинах и не попадает в значения для записи, остальные попадают."""
    manager.store.save_profile(Profile(name='Mail'))
    mapper = make_mapper(manager.store, manager.store.save_profile(Profile(name='Shop', browser=BrowserKind.ABS)))
    for name, value in changes.items():
        setattr(mapper.form, name, value)
    values, problems = mapper.read()
    assert list(problems) == [problem]
    assert kept not in values
    assert values['browser'] is BrowserKind.ABS


@needs_posix
async def test_hidden_buttons_leave_keyboard(
    manager: ProfileManager, editor: ProfileEditor, monkeypatch: pytest.MonkeyPatch,
):
    """Спрятанная кнопка шапки выключена: Quasar возвращал фокус на первую из них, и Tab уходил на страницу за панелью."""
    profile = manager.store.save_profile(Profile(name='Shop'))
    async with user_simulation(partial(show_editor, editor, profile.profile_id)) as user:
        await user.open('/')
        buttons = [editor.save_status.undo_button, editor.restart_button, editor.start_button]
        assert [button.visible for button in buttons] == [button.enabled for button in buttons] == [False, False, True]
        monkeypatch.setattr(manager, 'is_running', lambda profile_id: True)
        monkeypatch.setattr(manager, 'is_restart_needed', lambda profile: True)
        editor._refresh()
        assert [button.visible for button in buttons] == [button.enabled for button in buttons] == [False, True, False]


@needs_posix
async def test_equal_facts_are_not_drawn_again(manager: ProfileManager, editor: ProfileEditor):
    """Рядом запустили профиль или меняют имя: «What sites see» не мигает, а от другого языка строится заново."""
    async with user_simulation(partial(show_editor, editor, None)) as user:
        await user.open('/')
        facts = list(editor.summary_box)
        editor.state.mark_changed()
        editor.form.name = 'Shop 2'
        editor._refresh()
        assert list(editor.summary_box) == facts
        editor.form.language = 'de-DE'
        editor._refresh()
        assert not set(editor.summary_box) & set(facts)


@needs_posix
async def test_older_mac_profile_gets_own_mac(manager: ProfileManager, editor: ProfileEditor):
    """Профиль старой версии показан как «этот Мак», его выбор Мака поднимает таблицу, а Undo возвращает всё назад."""
    profile = manager.store.save_profile(Profile(name='Shop', browser=BrowserKind.ABS, device_table=3))
    async with user_simulation(partial(show_editor, editor, profile.profile_id)) as user:
        await user.open('/')
        assert editor.form.device == 'host'
        editor._refresh()
        assert manager.store.get_profile(profile.profile_id).device is None
        editor.mapper.device_fields.device_select.set_value('')
        editor._refresh()
        saved = manager.store.get_profile(profile.profile_id)
        assert (saved.device, saved.device_table) == (None, DEVICE_TABLE)
        editor.autosave.undo()
    saved = manager.store.get_profile(profile.profile_id)
    assert (saved.device, saved.device_table) == (None, 3)


@needs_posix
async def test_undo_keeps_this_computer(manager: ProfileManager, editor: ProfileEditor, linux_server: None):
    """На Linux профиль показывал этот компьютер: Undo после смены системы возвращает его, а не другой ПК."""
    profile = manager.store.save_profile(Profile(name='Shop', browser=BrowserKind.ABS, device='host'))
    async with user_simulation(partial(show_editor, editor, profile.profile_id)) as user:
        await user.open('/')
        editor.mapper.device_fields.form.fingerprint_platform = FingerprintPlatform.WINDOWS
        editor.mapper.device_fields.refresh()
        editor._refresh()
        assert manager.store.get_profile(profile.profile_id).fingerprint_platform is FingerprintPlatform.WINDOWS
        editor.autosave.undo()
        # Пустое значение список пишет в форму позже, при обновлении привязок.
        await asyncio.sleep(0.3)
        editor._refresh()
        assert editor.mapper.device_fields.device_select.value == 'host'
    assert manager.store.get_profile(profile.profile_id).device == 'host'


@needs_posix
async def test_start_on_old_abs_keeps_its_table(manager: ProfileManager, editor: ProfileEditor):
    """Старая сборка при запуске пишет в профиль таблицу 3: открытая панель принимает её и не пишет свою назад."""
    profile = manager.store.save_profile(Profile(name='Shop', browser=BrowserKind.ABS))
    async with user_simulation(partial(show_editor, editor, profile.profile_id)) as user:
        await user.open('/')
        manager.store.mark_started(profile_id=profile.profile_id, device_table=3, headless=False, has_proxy=False)
        editor._refresh()
        editor.form.notes = 'typed'
        editor._save()
    saved = manager.store.get_profile(profile.profile_id)
    assert (saved.notes, saved.device_table, saved.device) == ('typed', 3, None)


@needs_posix
async def test_outside_change_joins_open_panel(manager: ProfileManager, editor: ProfileEditor):
    """Скрипт меняет теги, пока в панели правят заметку: сохраняются обе правки."""
    profile = manager.store.save_profile(Profile(name='Shop', notes='old'))
    async with user_simulation(partial(show_editor, editor, profile.profile_id)) as user:
        await user.open('/')
        editor.form.notes = 'typed'
        manager.store.update_profile(profile_id=profile.profile_id, changes={'tags': ['script'], 'notes': 'from script'})
        editor._refresh()
        editor._save()
    saved = manager.store.get_profile(profile.profile_id)
    assert (saved.tags, saved.notes) == (['script'], 'typed')


@needs_posix
async def test_new_fingerprint_and_its_undo(
    manager: ProfileManager,
    editor: ProfileEditor,
    monkeypatch: pytest.MonkeyPatch,
):
    """У рабочего профиля панель сначала спрашивает, новый отпечаток сбрасывает устройство и его ключи, а Undo возвращает каждое поле."""
    undos: list[Callable] = []
    monkeypatch.setattr(Toast, 'show_undo', lambda text, on_undo: undos.append(on_undo))
    profile = manager.store.save_profile(Profile(
        name='Shop',
        browser=BrowserKind.ABS,
        seed=7,
        device_table=1,
        fingerprint_platform=FingerprintPlatform.WINDOWS,
        device='windows-rtx-3060',
        fingerprint_config={'gpu_vendor': 'NVIDIA', 'fonts': 'all'},
    ))
    add_browser_data(store=manager.store, profile=profile)
    async with user_simulation(partial(show_editor, editor, profile.profile_id)) as user:
        await user.open('/')
        [title] = user.find('New fingerprint…').elements
        UserInteraction(user=user, elements={title.parent_slot.parent}, target=None).click()
        await user.should_see(RENEW_USED_TEXT)
        assert manager.store.get_profile(profile.profile_id).seed == 7
        user.find('Change fingerprint').click()
        await asyncio.sleep(0.05)
        editor._refresh()
        renewed = manager.store.get_profile(profile.profile_id)
        assert renewed.seed != 7
        assert (renewed.device, renewed.device_table, renewed.fingerprint_config) == (None, DEVICE_TABLE, {'fonts': 'all'})
        assert json.loads(editor.form.fingerprint_config) == {'fonts': 'all'}
        undos[0]()
        editor._refresh()
        assert editor.form.seed == 7
    saved = manager.store.get_profile(profile.profile_id)
    for name in ('seed', 'device', 'device_table', 'fingerprint_config'):
        assert getattr(saved, name) == getattr(profile, name)


@needs_posix
async def test_other_seed_can_be_undone(manager: ProfileManager, editor: ProfileEditor):
    """Номер отпечатка поправили руками: полоса говорит, что увидят сайты, и её Undo возвращает прежний номер."""
    profile = manager.store.save_profile(Profile(name='Shop', browser=BrowserKind.ABS, seed=7))
    add_browser_data(store=manager.store, profile=profile)
    async with user_simulation(partial(show_editor, editor, profile.profile_id)) as user:
        await user.open('/')
        assert not editor.identity_bar.visible
        editor.form.seed = 8
        editor._save()
        editor._refresh()
        await user.should_see(IDENTITY_CHANGED_TEXT)
        editor._undo_identity()
    assert manager.store.get_profile(profile.profile_id).seed == 7


@needs_posix
async def test_new_device_is_free_on_its_exit(manager: ProfileManager, editor: ProfileEditor):
    """Новому профилю берут устройство для выбранных ОС и прокси: на занятом IP у него своё число ядер. Вернули прежний выбор: вернулось и устройство."""
    store = manager.store
    [entry] = store.add_proxies([ProxyParser().parse('203.0.113.10:1080')], tags=[])
    for index in range(5):
        store.save_profile(Profile(
            name=f'Shop {index}',
            browser=BrowserKind.ABS,
            fingerprint_platform=FingerprintPlatform.WINDOWS,
            proxy_id=entry.proxy_id,
        ))
    taken = {store.catalog.determine_traits(profile).visitor for profile in store.list_profiles()}
    async with user_simulation(partial(show_editor, editor, None)) as user:
        await user.open('/')
        first_seed = editor.form.seed
        editor.form.browser = BrowserKind.ABS
        editor.form.fingerprint_platform = 'windows'
        editor.form.proxy_id = entry.proxy_id
        editor._refresh()
        assert store.catalog.determine_traits(editor._generate_form_profile()).visitor not in taken
        assert editor.form.seed != first_seed
        editor.form.fingerprint_platform = ''
        editor.form.proxy_id = None
        editor._refresh()
        assert editor.form.seed == first_seed


@needs_posix
@pytest.mark.parametrize(
    'fields',
    [{'seed': 7}, {'device': 'windows-rtx-3060'}, {'hardware_concurrency': 64}, {'fingerprint_config': '{"fonts": "all"}'}],
)
async def test_chosen_device_stays_on_new_exit(manager: ProfileManager, editor: ProfileEditor, fields: dict):
    """Номер, устройство или его ключ, которые человек указал сам, не меняются с выбором прокси."""
    [entry] = manager.store.add_proxies([ProxyParser().parse('203.0.113.10:1080')], tags=[])
    async with user_simulation(partial(show_editor, editor, None)) as user:
        await user.open('/')
        editor.form.browser = BrowserKind.ABS
        editor.form.fingerprint_platform = 'windows'
        editor._refresh()
        for name, value in fields.items():
            setattr(editor.form, name, value)
        editor._refresh()
        chosen = editor._generate_form_profile()
        editor.form.proxy_id = entry.proxy_id
        editor._refresh()
        placed = editor._generate_form_profile()
    assert (placed.seed, placed.device, placed.fingerprint_config) == (chosen.seed, chosen.device, chosen.fingerprint_config)
    assert placed.proxy_id == entry.proxy_id


@needs_posix
async def test_seed_shown_before_can_be_typed(manager: ProfileManager, editor: ProfileEditor):
    """Человек вписал номер, который окно показывало до выбора прокси: номер его, приложение свой на это место не ставит."""
    [entry] = manager.store.add_proxies([ProxyParser().parse('203.0.113.10:1080')], tags=[])
    async with user_simulation(partial(show_editor, editor, None)) as user:
        await user.open('/')
        editor.form.browser = BrowserKind.ABS
        editor.form.fingerprint_platform = 'windows'
        editor._refresh()
        seen_seed = editor.form.seed
        editor.form.proxy_id = entry.proxy_id
        editor._refresh()
        assert editor.form.seed != seen_seed
        editor.seed_input.set_value(seen_seed)
        editor._refresh()
        assert editor.form.seed == seen_seed


@needs_posix
async def test_new_fingerprint_of_draft_moves_on(manager: ProfileManager, editor: ProfileEditor):
    """«New fingerprint» в новом профиле не считается своим выбором: другая ОС по-прежнему берёт свободное устройство."""
    async with user_simulation(partial(show_editor, editor, None)) as user:
        await user.open('/')
        editor.form.browser = BrowserKind.ABS
        editor._renew_fingerprint()
        renewed_seed = editor.form.seed
        editor.form.fingerprint_platform = 'windows'
        editor._refresh()
        assert editor.form.seed != renewed_seed
        editor.form.fingerprint_platform = ''
        editor._refresh()
        assert editor.form.seed == renewed_seed


RENDERER = 'ANGLE (NVIDIA, NVIDIA GeForce RTX 4090 (0x00002684) Direct3D11 vs_5_0 ps_5_0, D3D11)'


@needs_posix
@pytest.mark.parametrize(
    ('field_name', 'text', 'value'),
    [
        ('gpu_renderer', f'  {RENDERER}\n', RENDERER),
        ('gpu_renderer', 'rtx 3080', 'ANGLE (NVIDIA, NVIDIA GeForce RTX 3080 (0x00002206) Direct3D11 vs_5_0 ps_5_0, D3D11)'),
        ('screen', '1680x1050', '1680 × 1050'),
        ('screen', '1680 \u0445 1050', '1680 × 1050'),
        ('screen', '1366', '1366 × 768'),
        ('language', 'fr_ca', 'fr-CA'),
        ('language', 'zh-hant-tw', 'zh-Hant-TW'),
        ('timezone', 'america/new york', 'America/New_York'),
        ('timezone', 'Berlin', 'Europe/Berlin'),
    ],
)
async def test_typed_choice_is_taken(manager: ProfileManager, editor: ProfileEditor, field_name: str, text: str, value: str):
    """Текст, набранный в списке и оставленный без Enter, сохраняется: новый — в обычном виде, часть названия — как единственный вариант с ней."""
    profile = manager.store.save_profile(Profile(name='Shop', seed=7, browser=BrowserKind.ABS, fingerprint_platform=FingerprintPlatform.WINDOWS))
    async with user_simulation(partial(show_editor, editor, profile.profile_id)) as user:
        await user.open('/')
        find_picker(editor, field_name).typed_text = text
        assert editor._save_all()
        assert getattr(editor.form, field_name) == value
        assert find_picker(editor, field_name).select.value == value
        assert editor.autosave.problem == ''
    saved = manager.store.get_profile(profile.profile_id)
    assert getattr(make_mapper(manager.store, saved).form, field_name) == value


@needs_posix
@pytest.mark.parametrize(
    ('field_name', 'text', 'problem'),
    [
        ('gpu_renderer', 'my card', GPU_FORMAT_ERROR),
        ('gpu_renderer', 'RTX 4060', SEVERAL_MATCH_ERROR.format(text='RTX 4060')),
        ('screen', 'wide', SCREEN_FORMAT_ERROR),
        ('screen', '19200x108000', SCREEN_FORMAT_ERROR),
        ('language', 'French', LANGUAGE_FORMAT_ERROR),
        ('timezone', 'Mars/Base', TIMEZONE_FORMAT_ERROR),
    ],
)
async def test_wrong_typed_choice_says_why(manager: ProfileManager, editor: ProfileEditor, field_name: str, text: str, problem: str):
    """Непонятный текст не меняет профиль: причина стоит у поля и в шапке, пока человек не выберет значение."""
    profile = manager.store.save_profile(Profile(name='Shop', seed=7, browser=BrowserKind.ABS, fingerprint_platform=FingerprintPlatform.WINDOWS))
    async with user_simulation(partial(show_editor, editor, profile.profile_id)) as user:
        await user.open('/')
        picker = find_picker(editor, field_name)
        kept = getattr(editor.form, field_name)
        picker.typed_text = text
        editor._save_all()
        assert (picker.select.error, editor.autosave.problem) == (problem, problem)
        assert getattr(editor.form, field_name) == kept
        assert manager.store.get_profile(profile.profile_id) == profile
        options = [value for value in picker.select.options if value != kept]
        picker.select.set_value(options[0])
        editor._save_all()
        assert (picker.select.error, editor.autosave.problem) == (None, '')


@needs_posix
async def test_hidden_choice_does_not_block(manager: ProfileManager, editor: ProfileEditor):
    """Ошибка в экране другой системы не мешает сохранению, когда профиль вернули к системе этого компьютера."""
    profile = manager.store.save_profile(Profile(name='Shop', browser=BrowserKind.ABS, fingerprint_platform=FingerprintPlatform.WINDOWS))
    async with user_simulation(partial(show_editor, editor, profile.profile_id)) as user:
        await user.open('/')
        find_picker(editor, 'screen').typed_text = 'wide'
        editor._save_all()
        assert editor.autosave.problem == SCREEN_FORMAT_ERROR
        editor.form.fingerprint_platform = ''
        editor._save_all()
        assert editor.autosave.problem == ''


@needs_posix
async def test_draft_opens_section_with_mistake(manager: ProfileManager, editor: ProfileEditor):
    """Новый профиль с непонятным языком не создаётся, и свёрнутая секция с этим полем раскрывается."""
    async with user_simulation(partial(show_editor, editor, None)) as user:
        await user.open('/')
        find_picker(editor, 'language').typed_text = 'French'
        await editor._create(is_started=False)
        assert editor.location_sheet.visible
        assert not editor.device_sheet.visible
    assert not manager.store.profile_by_id


@needs_posix
async def test_refused_keys_open_their_section(manager: ProfileManager, editor: ProfileEditor):
    """abs не принял ключи отпечатка при запуске: страница открывается сразу на поле, где их чинят."""
    profile = manager.store.save_profile(Profile(name='Shop', browser=BrowserKind.ABS))
    editor.state.problem_by_profile[profile.profile_id] = 'ABS did not take the identity of this profile: no. Fix it'
    async with user_simulation(partial(show_editor, editor, profile.profile_id)) as user:
        await user.open('/')
        assert editor.settings.opened_name == 'developers'


@needs_posix
async def test_new_profile_stays_draft(manager: ProfileManager, editor: ProfileEditor):
    """Открытая и закрытая форма нового профиля ничего не оставляет на диске, а создание сохраняет введённое."""
    async with user_simulation(partial(show_editor, editor, None)) as user:
        await user.open('/')
        editor._refresh()
        assert not manager.store.list_profiles()
        editor.form.name = 'Shop'
        with user:
            await editor._create(is_started=False)
    profile = manager.store.find_profile('Shop')
    assert (profile.browser, profile.device) == (BrowserKind.ABS, None)


@pytest.mark.parametrize(
    ('system', 'device', 'kept_device'),
    [
        ('', 'windows-rtx-3060', None),
        ('windows', 'macbook-air-13-m1-8', None),
        ('macos', 'host', 'host'),
    ],
)
def test_other_system_drops_its_device(manager: ProfileManager, system: str, device: str, kept_device: str | None):
    """После смены системы устройство прежней не остаётся в профиле, а macOS — это та же система этого Мака."""
    old_system = 'windows' if device.startswith('windows') else None
    fields = make_mapper(manager.store, Profile(name='Shop', browser=BrowserKind.ABS, fingerprint_platform=old_system, device=device)).device_fields
    fields.device_select = fields.gpu_select = fields.screen_select = FakeSelect()
    fields.details_box = fields.mac_label = FakeLabel()
    fields.form.fingerprint_platform = system
    fields.refresh()
    assert fields.generate_device_name() == kept_device


def test_mac_picker_has_three_choices(host_mac: Callable):
    """На Маке выбор один: свой нарисованный Мак, этот Мак как есть или модель, без похожих чипов Auto — это этот Мак."""
    options = DeviceFields(ProfileForm(seed=7))._generate_mac_options()
    assert options['host'] == 'This Mac · Apple M4 Pro'
    assert options[''].startswith('Auto: MacBook Pro 16')
    assert options['macbook-air-13-m1-8'] == 'MacBook Air 13″ · M1 · 8 GB'
    names = list(options)
    assert names.index('macbook-pro-14-m3-pro-16') < names.index(OTHER_CHIPS_TITLE) < names.index('macbook-air-13-m1-8')
    host_mac(chip=None, model=None)
    assert DeviceFields(ProfileForm(seed=7))._generate_mac_options()[''] == 'Auto: this Mac'


@pytest.mark.parametrize(
    ('device', 'text', 'is_warning'),
    [
        ('', 'Picked for this profile', False),
        ('host', 'Every profile with this choice', False),
        ('macbook-pro-14-m3-pro-16', '', False),
        ('macbook-air-13-m1-8', 'The real chip, Apple M4 Pro', True),
    ],
)
def test_mac_hint_warns_about_other_chip(host_mac: Callable, device: str, text: str, is_warning: bool):
    """Под моделью с чипом другого поколения есть предупреждение: canvas и WebGL рисует настоящий чип."""
    fields = DeviceFields(ProfileForm(device=device))
    fields.mac_label = FakeLabel()
    fields._show_mac_hint()
    assert fields.mac_label.text.startswith(text)
    assert ('warn' in fields.mac_label.look) is is_warning


class FakeSelect:
    """Выпадающий список без страницы."""

    def set_options(self, options: dict | list, value: str | None = None):
        self.options = options
        self.value = value


class FakeLabel:
    """Подпись без страницы."""

    text: str = ''
    look: str = ''

    def set_text(self, text: str):
        self.text = text

    def classes(self, replace: str):
        self.look = replace

    def set_visibility(self, is_visible: bool):
        self.is_visible = is_visible


@pytest.mark.parametrize(('device', 'platform'), [('', 'linux'), ('linux-uhd-620', 'linux'), ('host', None)])
def test_linux_form_has_devices(tmp_path: Path, linux_server: None, device: str, platform: str | None):
    """На Linux форма даёт выбрать ПК и его части, а у «This computer» их нет."""
    profile = Profile(name='Shop', browser=BrowserKind.ABS, seed=7, device=device or None)
    mapper = make_mapper(ProfileManager(tmp_path).store, profile)
    fields = mapper.device_fields
    assert fields.determine_platform() == platform
    options = fields._generate_device_options(FingerprintPlatform.LINUX)
    assert list(options)[:2] == ['', 'host']
    assert mapper.generate_profile(profile).device == (device or None)
    assert mapper.generate_profile(profile).fingerprint_config == {}


@needs_posix
async def test_color_is_chosen_and_undone(manager: ProfileManager, editor: ProfileEditor):
    """Кружок меняет цвет профиля, у профиля прежней версии отмечен тот, что виден в списке."""
    profile = manager.store.save_profile(Profile(name='Shop', color='teal'))
    async with user_simulation(partial(show_editor, editor, profile.profile_id)) as user:
        await user.open('/')
        buttons = editor.color_field.button_by_name
        assert [name for name, button in buttons.items() if 'chosen' in button.classes] == ['teal']
        editor.color_field._choose('red')
        assert editor._save_all()
        assert manager.store.get_profile(profile.profile_id).color == 'red'
        assert [name for name, button in buttons.items() if 'chosen' in button.classes] == ['red']
