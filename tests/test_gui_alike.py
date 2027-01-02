import asyncio
from collections.abc import Callable
from pathlib import Path

import pytest
from nicegui import ui
from nicegui.testing.user_simulation import user_simulation

from antidetect.gui.alike import AlikeDialog
from antidetect.gui.constants import ALIKE_CHROME_TEXT, KEEPS_DEVICE_TEXT, USED_DEVICES_TEXT
from antidetect.gui.fingerprint import FingerprintActions
from antidetect.gui.profiles import ProfilesPage
from antidetect.gui.rows import RowGenerator
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Toast
from antidetect.manager import ProfileManager
from antidetect.structures import AlikeProfiles, BrowserKind, FingerprintPlatform, Profile
from tests.conftest import add_browser_data, needs_posix

PC = {'browser': BrowserKind.ABS, 'fingerprint_platform': FingerprintPlatform.WINDOWS, 'device': 'windows-rtx-3060'}
OLD_MAC = {'browser': BrowserKind.ABS, 'device_table': 1}
CHROME = {'browser': BrowserKind.CHROME}


@pytest.fixture
def state(tmp_path: Path, host_mac: Callable) -> GuiState:
    """Состояние GUI на Маке с новой abs."""
    return GuiState(ProfileManager(tmp_path))


@pytest.fixture
def undos(monkeypatch: pytest.MonkeyPatch) -> dict[str, Callable]:
    """Кнопки Undo по тексту сообщения."""
    undo_by_text: dict[str, Callable] = {}
    monkeypatch.setattr(Toast, 'show_undo', lambda text, on_undo: undo_by_text.update({text: on_undo}))

    return undo_by_text


def add_profiles(state: GuiState, fields_by_name: dict[str, dict]) -> dict[str, Profile]:
    """Сохраняет профили по порядку, первый самый старый."""
    store = state.manager.store

    return {
        name: store.save_profile(Profile.model_validate({'name': name} | fields))
        for name, fields in fields_by_name.items()
    }


@needs_posix
@pytest.mark.parametrize(
    ('chip', 'fields', 'count'),
    [
        ('Apple M4 Pro', PC, 2),
        ('Apple M4 Pro', OLD_MAC, 2),
        ('Apple M4 Pro', CHROME, 2),
        ('Apple M1', {'browser': BrowserKind.ABS}, 0),
    ],
)
async def test_filter_is_shown_with_a_way_out(
    state: GuiState,
    host_mac: Callable,
    chip: str,
    fields: dict,
    count: int,
):
    """Фильтр есть, пока у похожих профилей есть свободное устройство: на M1 тревоги без лечения нет."""
    if chip == 'Apple M1':
        host_mac(chip=chip, model='MacBook Air 13', cores=8, memory_mb=16 * 1024)
    add_profiles(state, {'A': fields, 'B': fields, 'C': PC | {'device': 'windows-gtx-1650'}})
    page = ProfilesPage(state=state, open_proxies=lambda: None, connect_script=lambda profile_id: None, open_run=print, open_logins=print)
    async with user_simulation(page.render) as user:
        await user.open('/')
        assert page.filters.button_by_value['alike'].visible is bool(count)
        assert page.filters.count_label_by_value['alike'].text == str(count)
        assert len(page.table.rows) == 3


@needs_posix
async def test_filter_closes_when_devices_differ(state: GuiState, undos: dict[str, Callable]):
    """Последняя пара разошлась: таблица снова показывает всех, а Undo возвращает прежние устройства и фильтр."""
    profiles = add_profiles(state, {'A': PC, 'B': PC, 'C': {'browser': BrowserKind.ABS}})
    page = ProfilesPage(state=state, open_proxies=lambda: None, connect_script=lambda profile_id: None, open_run=print, open_logins=print)
    async with user_simulation(page.render) as user:
        await user.open('/')
        # Поддельные устройства совпали: строка говорит об этом и без отбора.
        assert [row.get('device_note_class') for row in page.table.rows].count('warn') == 2
        user.find('Same device').click()
        await user.should_see('New devices…')
        cells = {row['name']: (row['device_note'], row['device_title'], row['device_note_class']) for row in page.table.rows}
        assert cells == {
            'A': ('Same as B', 'Same device and IP as B', 'warn'),
            'B': ('Same as A', 'Same device and IP as A', 'warn'),
        }
        user.find('New devices…').click()
        await user.should_see('Which profiles get a new device?')
        user.find('Change 1 device').click()
        await asyncio.sleep(0.1)
        page.refresh()
        assert (page.shown_filter, len(page.table.rows)) == ('all', 3)
        undos['New device for B.']()
        page.refresh()
        assert page.filters.button_by_value['alike'].visible
    saved = [state.manager.store.get_profile(profile.profile_id).model_dump() for profile in profiles.values()]
    assert saved == [profile.model_dump() for profile in profiles.values()]


@needs_posix
async def test_oldest_keeps_its_device(state: GuiState, undos: dict[str, Callable]):
    """Диалог отмечает всех, кроме самого старого, и меняет ровно отмеченных."""
    profiles = add_profiles(state, {'A': PC, 'B': PC, 'C': PC})
    dialog = AlikeDialog(state=state, actions=FingerprintActions(state))
    alike_by_id = state.manager.checker.alike.find_all()
    async with user_simulation(lambda: dialog.show(alike_by_id)) as user:
        await user.open('/')
        await user.should_see(KEEPS_DEVICE_TEXT)
        await user.should_see('login from a new computer')
        await user.should_see('Change 2 devices')
        user.find(kind=ui.checkbox, content='B').click()
        await user.should_see('Change 1 device')
        user.find('Change 1 device').click()
        await asyncio.sleep(0.1)
    store = state.manager.store
    changed = [name for name, profile in profiles.items() if store.get_profile(profile.profile_id).seed != profile.seed]
    assert changed == ['C']
    assert list(undos) == ['New device for C.']


@needs_posix
async def test_used_profiles_are_not_picked(state: GuiState, undos: dict[str, Callable]):
    """Рабочие аккаунты сами не отмечены: устройство меняет только тот, кого выбрал человек."""
    profiles = add_profiles(state, {'A': PC, 'B': PC, 'C': PC, 'New': PC})
    for name in ('A', 'B', 'C'):
        add_browser_data(store=state.manager.store, profile=profiles[name])
    dialog = AlikeDialog(state=state, actions=FingerprintActions(state))
    alike_by_id = state.manager.checker.alike.find_all()
    async with user_simulation(lambda: dialog.show(alike_by_id)) as user:
        await user.open('/')
        assert dialog.picked_ids == [profiles['New'].profile_id]
        await user.should_see(USED_DEVICES_TEXT)
        await user.should_see('Same device and IP as 3 other profiles. Has browser data')
        user.find(kind=ui.checkbox, content='New').click()
        assert (dialog.change_button.text, dialog.change_button.enabled) == ('Change devices', False)
        user.find(kind=ui.checkbox, content='B').click()
        user.find('Change 1 device').click()
        await asyncio.sleep(0.1)
    assert list(undos) == ['New device for B.']


@needs_posix
async def test_double_click_changes_once(state: GuiState, undos: dict[str, Callable]):
    """Двойной щелчок меняет устройства один раз, и Undo возвращает именно прежние."""
    profiles = add_profiles(state, {'A': PC, 'B': PC})
    dialog = AlikeDialog(state=state, actions=FingerprintActions(state))
    alike_by_id = state.manager.checker.alike.find_all()
    async with user_simulation(lambda: dialog.show(alike_by_id)) as user:
        await user.open('/')
        user.find('Change 1 device').click().click()
        await asyncio.sleep(0.1)
    store = state.manager.store
    assert store.get_profile(profiles['B'].profile_id).seed != profiles['B'].seed
    undos['New device for B.']()
    assert store.get_profile(profiles['B'].profile_id).seed == profiles['B'].seed


@needs_posix
async def test_dialog_picks_no_more_than_free(state: GuiState, undos: dict[str, Callable]):
    """Похожих больше, чем свободных Маков: отмечено столько, сколько есть, остальные узнают об этом."""
    names = [f'Shop {index}' for index in range(12)]
    add_profiles(state, {name: OLD_MAC for name in names} | {'Mail': CHROME})
    dialog = AlikeDialog(state=state, actions=FingerprintActions(state))
    alike_by_id = state.manager.checker.alike.find_all()
    free_count = next(iter(alike_by_id.values())).free_count
    async with user_simulation(lambda: dialog.show(alike_by_id)) as user:
        await user.open('/')
        assert len(dialog.picked_ids) == free_count
        await user.should_see(f'new devices for {free_count} of these profiles')
        await user.should_see('Not in the list: 1 on Chrome')
        user.find(kind=ui.checkbox, content=names[-1]).click()
        user.find(f'Change {free_count + 1} devices').click()
        await asyncio.sleep(0.1)
    assert list(undos) == [f'New device for {free_count} profiles. No free device is left for {names[-1]}.']


@needs_posix
async def test_chrome_profiles_have_no_button(state: GuiState):
    """Все похожие на Chrome: кнопки новых устройств нет, а что делать, сказано."""
    add_profiles(state, {'A': CHROME, 'B': CHROME})
    page = ProfilesPage(state=state, open_proxies=lambda: None, connect_script=lambda profile_id: None, open_run=print, open_logins=print)
    async with user_simulation(page.render) as user:
        await user.open('/')
        user.find('Same device').click()
        await user.should_see(ALIKE_CHROME_TEXT)
        assert not page.devices_button.visible


@pytest.mark.parametrize(
    ('count', 'is_real', 'is_exit_shared', 'text'),
    [
        (1, False, True, 'Same device and IP as Shop DE'),
        (1, False, False, 'Same device as Shop DE, another IP'),
        (1, False, None, 'Same device as Shop DE'),
        (3, False, True, 'Same device and IP as 3 other profiles'),
        (1, True, False, 'Shows this computer, as Shop DE'),
        (4, True, True, 'Shows this computer, as 4 other profiles'),
    ],
)
def test_reason_names_neighbours(count: int, is_real: bool, is_exit_shared: bool | None, text: str):
    """Строка называет соседа по имени, нескольких — числом, а про другой IP говорит, когда он известен."""
    alike = AlikeProfiles(
        oldest=Profile(name='Shop DE'),
        count=count,
        free_count=1,
        is_real=is_real,
        is_exit_shared=is_exit_shared,
        is_kept=False,
    )
    assert RowGenerator.generate_alike_text(alike) == text
