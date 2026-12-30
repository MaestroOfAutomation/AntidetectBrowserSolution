import asyncio
from collections.abc import Callable
from functools import partial
from pathlib import Path

import pytest
from nicegui import ui
from nicegui.testing.user_simulation import user_simulation

from antidetect.browser import BrowserUnavailableError
from antidetect.gui.check import CheckDialog
from antidetect.gui.constants import (
    CHECK_GOOD_TEXT,
    CHECK_RESTART_TEXT,
    CHECK_USED_PROXY_TEXT,
    FIX_TITLE_BY_NAME,
)
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import ConfirmDialog, Toast
from antidetect.manager import ProfileManager
from antidetect.structures import (
    BrowserKind,
    FindingCode,
    FindingFix,
    GeoInfo,
    Profile,
    ProfileCheck,
    ProfileFinding,
    ProxyEntry,
    SeenDevice,
    WebRtcPolicy,
    utc_now,
)
from tests.conftest import needs_posix

BERLIN = GeoInfo(
    ip='198.51.100.7',
    country_code='DE',
    city='Berlin',
    timezone='Europe/Berlin',
    asn=64500,
    network='Example Hosting GmbH',
)
SEEN = SeenDevice(
    gpu_renderer='ANGLE (Apple, ANGLE Metal Renderer: Apple M4, Unspecified Version)',
    hardware_concurrency=10,
    device_memory=16,
    screen_width=None,
    screen_height=None,
    timezone='Europe/Berlin',
    languages=['de-DE', 'de'],
    webrtc_ips=[],
)


@pytest.fixture
def manager(tmp_path: Path, host_mac: Callable) -> ProfileManager:
    """Менеджер на Маке с новой abs и одним прокси."""
    profile_manager = ProfileManager(tmp_path)
    profile_manager.store.proxy_by_id = {'proxy': ProxyEntry(proxy_id='proxy', url='http://203.0.113.7:8080')}

    return profile_manager


@pytest.fixture
def undos(monkeypatch: pytest.MonkeyPatch) -> dict[str, Callable]:
    """Кнопки Undo по тексту сообщения."""
    undo_by_text: dict[str, Callable] = {}
    monkeypatch.setattr(Toast, 'show_undo', lambda text, on_undo: undo_by_text.update({text: on_undo}))

    return undo_by_text


def make_finding(fix: FindingFix | None) -> ProfileFinding:
    """Находка с заданным лечением."""
    return ProfileFinding(code=FindingCode.PAGE_DIFFERS, title='Something is wrong', text='A page sees it.', fix=fix, advice='Update the browser.')


def set_answers(manager: ProfileManager, monkeypatch: pytest.MonkeyPatch, *answers: list[ProfileFinding]) -> list[str]:
    """Проверка отвечает находками по очереди, список запоминает, кого проверили."""
    checked_ids: list[str] = []

    async def check_profile(profile_id: str) -> ProfileCheck:
        findings = answers[min(len(checked_ids), len(answers) - 1)]
        checked_ids.append(profile_id)

        return ProfileCheck(profile_id=profile_id, findings=findings, seen=SEEN, geo=BERLIN, is_exit_checked=False, checked_at=utc_now())

    monkeypatch.setattr(manager, 'check_profile', check_profile)

    return checked_ids


def make_dialog(manager: ProfileManager, opened: list | None = None) -> CheckDialog:
    """Диалог проверки, список запоминает, с чем открыли редактор."""
    return CheckDialog(GuiState(manager), open_editor=lambda profile_id, names: (opened or []).append(names))


@needs_posix
async def test_good_profile_has_one_line(manager: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """Всё в порядке: одна фраза и закрытый список того, что видела страница, без находок."""
    set_answers(manager, monkeypatch, [])
    profile = manager.store.save_profile(Profile(name='Shop', browser=BrowserKind.ABS))
    dialog = make_dialog(manager)
    async with user_simulation(lambda: dialog.show(profile.profile_id)) as user:
        await user.open('/')
        await user.should_see('Shop: no problems found')
        await user.should_see(CHECK_GOOD_TEXT)
        await user.should_not_see('198.51.100.7, DE  Berlin')
        await user.should_not_see(CHECK_USED_PROXY_TEXT)
        user.find('What the page saw').click()
        await user.should_see('Apple M4')
        await user.should_see('Example Hosting GmbH (AS64500)')
        await user.should_see('The screen of this computer')
        await user.should_see('Shows no IP')


@needs_posix
@pytest.mark.parametrize('fix', [*FindingFix, None])
async def test_finding_says_what_to_do(manager: ProfileManager, monkeypatch: pytest.MonkeyPatch, fix: FindingFix | None):
    """У находки есть ссылка, которая её чинит, а без настройки совет написан текстом."""
    set_answers(manager, monkeypatch, [make_finding(fix)])
    profile = manager.store.save_profile(Profile(name='Shop'))
    dialog = make_dialog(manager)
    async with user_simulation(lambda: dialog.show(profile.profile_id)) as user:
        await user.open('/')
        await user.should_see('Shop: 1 thing to fix')
        await user.should_see(FIX_TITLE_BY_NAME[fix] if fix else 'A page sees it. Update the browser.')


@pytest.mark.parametrize(
    ('codes', 'count'),
    [
        ([], 'no problems found'),
        ([FindingCode.REAL_DEVICE], '1 thing to know'),
        ([FindingCode.SAME_DEVICE, FindingCode.COUNTRY_CHANGED], '2 things to know'),
        ([FindingCode.WEBRTC_LEAK, FindingCode.REAL_DEVICE], '1 thing to fix, 1 to know'),
        ([FindingCode.WEBRTC_LEAK, FindingCode.KEY_REFUSED], '2 things to fix'),
    ],
)
def test_title_counts_problems(codes: list[FindingCode], count: str):
    """Чинить заголовок зовёт только то, что сломано: настоящий Мак у рабочего аккаунта — к сведению."""
    findings = [ProfileFinding(code=code, title='', text='', fix=None, advice='') for code in codes]
    assert CheckDialog._generate_count(findings) == count


@needs_posix
@pytest.mark.parametrize(
    ('fix', 'name', 'old_value', 'new_value'),
    [
        (FindingFix.WEBRTC, 'webrtc', WebRtcPolicy.REAL, WebRtcPolicy.PROXY_ONLY),
        (FindingFix.EXTENSIONS, 'extensions', True, False),
        (FindingFix.TIMEZONE, 'timezone', 'Europe/Moscow', None),
    ],
)
async def test_link_repairs_and_checks_again(
    manager: ProfileManager,
    monkeypatch: pytest.MonkeyPatch,
    undos: dict[str, Callable],
    fix: FindingFix,
    name: str,
    old_value: object,
    new_value: object,
):
    """Нажатие, даже двойное, меняет одну настройку и проверяет снова, Undo возвращает прежнюю."""
    checked_ids = set_answers(manager, monkeypatch, [make_finding(fix)], [])
    profile = manager.store.save_profile(Profile.model_validate({'name': 'Shop', name: old_value}))
    dialog = make_dialog(manager)
    async with user_simulation(lambda: dialog.show(profile.profile_id)) as user:
        await user.open('/')
        user.find(FIX_TITLE_BY_NAME[fix]).click().click()
        await user.should_see('Shop: no problems found')
    assert checked_ids == [profile.profile_id] * 2
    assert getattr(manager.store.get_profile(profile.profile_id), name) == new_value
    next(iter(undos.values()))()
    assert getattr(manager.store.get_profile(profile.profile_id), name) == old_value


@needs_posix
async def test_switch_to_abs_asks_and_takes_free_device(
    manager: ProfileManager,
    monkeypatch: pytest.MonkeyPatch,
    undos: dict[str, Callable],
):
    """Переход на abs спрашивает, даёт профилю свободное устройство, а Undo возвращает Chrome и старый seed."""
    questions: list[dict] = []
    monkeypatch.setattr(ConfirmDialog, 'show', lambda **fields: questions.append(fields))
    set_answers(manager, monkeypatch, [make_finding(FindingFix.BROWSER)], [])
    profile = manager.store.save_profile(Profile(name='Mail', browser=BrowserKind.CHROME, device_table=1))
    neighbour = manager.store.save_profile(Profile(name='Shop', browser=BrowserKind.ABS))
    dialog = make_dialog(manager)
    async with user_simulation(lambda: dialog.show(profile.profile_id)) as user:
        await user.open('/')
        user.find('Switch to ABS…').click()
        await asyncio.sleep(0.1)
        assert manager.store.get_profile(profile.profile_id).browser is BrowserKind.CHROME
        assert 'another computer' in questions[0]['text']
        with user:
            await questions[0]['on_confirm']()
        await user.should_see('Mail: no problems found')
    changed = manager.store.get_profile(profile.profile_id)
    assert changed.browser is BrowserKind.ABS
    assert manager.store.catalog.determine_traits(changed) != manager.store.catalog.determine_traits(neighbour)
    assert manager.checker.alike.find_all() == {}
    undos['Mail runs in ABS.']()
    assert manager.store.get_profile(profile.profile_id).model_dump() == profile.model_dump()


@needs_posix
async def test_link_opens_keys_in_editor(manager: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """Ключ отпечатка правят в редакторе: диалог закрывается, редактор открывает нужный раздел."""
    set_answers(manager, monkeypatch, [make_finding(FindingFix.KEYS)])
    opened: list[set[str]] = [set()]
    profile = manager.store.save_profile(Profile(name='Shop'))
    dialog = make_dialog(manager, opened=opened)
    async with user_simulation(lambda: dialog.show(profile.profile_id)) as user:
        await user.open('/')
        user.find('Edit keys').click()
        await asyncio.sleep(0.1)
        assert opened[-1] == {'fingerprint_config'}
        assert not dialog.dialog.value


@needs_posix
@pytest.mark.parametrize('title', ['Check again', FIX_TITLE_BY_NAME[FindingFix.TIMEZONE]])
async def test_deleted_profile_closes_dialog(manager: ProfileManager, monkeypatch: pytest.MonkeyPatch, title: str):
    """Профиль удалили во второй вкладке: окно закрывается и говорит об этом, а не молчит."""
    toasts: list[str] = []
    monkeypatch.setattr(Toast, 'show', toasts.append)
    checked_ids = set_answers(manager, monkeypatch, [make_finding(FindingFix.TIMEZONE)])
    profile = manager.store.save_profile(Profile(name='Shop'))
    dialog = make_dialog(manager)
    async with user_simulation(lambda: dialog.show(profile.profile_id)) as user:
        await user.open('/')
        manager.store.delete_profile(profile.profile_id)
        user.find(title).click()
        await asyncio.sleep(0.05)
        assert not dialog.dialog.value
    assert (toasts, checked_ids) == (['Shop was deleted.'], [profile.profile_id])


@needs_posix
@pytest.mark.parametrize(('error', 'text'), [
    (BrowserUnavailableError('Google Chrome is not installed: install it'), 'Google Chrome is not installed'),
    (KeyError('gpu'), "An error that the app does not know: 'gpu'. Logs under Help has its details."),
    (AssertionError(), 'An error that the app does not know: AssertionError.'),
])
async def test_failed_check_says_why(
    manager: ProfileManager,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    text: str,
):
    """Браузера нет или ошибка незнакомая: диалог называет причину и даёт попробовать снова."""

    async def check_profile(_):
        raise error

    monkeypatch.setattr(manager, 'check_profile', check_profile)
    profile = manager.store.save_profile(Profile(name='Shop'))
    dialog = make_dialog(manager)
    async with user_simulation(lambda: dialog.show(profile.profile_id)) as user:
        await user.open('/')
        await user.should_see('The check did not run')
        await user.should_see(text)
        await user.should_see('Check again')


@needs_posix
async def test_closed_dialog_stops_check(manager: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """Закрытый диалог отменяет проверку: браузер копии не остаётся работать."""
    ended: list[bool] = []

    async def check_profile(_):
        try:
            await asyncio.sleep(60)

        finally:
            ended.append(True)

    monkeypatch.setattr(manager, 'check_profile', check_profile)
    profile = manager.store.save_profile(Profile(name='Shop'))
    dialog = make_dialog(manager)

    async def show():
        await ui.context.client.connected()
        await dialog.show(profile.profile_id)

    async with user_simulation(show) as user:
        await user.open('/')
        await user.should_see('Checking Shop…')
        user.find(ui.dialog).trigger('hide')
        await asyncio.sleep(0.05)
    assert ended == [True]


@needs_posix
async def test_next_check_keeps_its_window(manager: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """Проверку закрыли и открыли другую, пока браузер первой ещё закрывается: в окне остаётся вторая."""
    set_answers(manager, monkeypatch, [])
    answer = manager.check_profile
    is_browser_closed = asyncio.Event()
    first, second = [manager.store.save_profile(Profile(name=name)) for name in ('First', 'Second')]

    async def check_profile(profile_id: str) -> ProfileCheck:
        if profile_id == second.profile_id:
            return await answer(profile_id)

        try:
            await asyncio.sleep(60)

        finally:
            await is_browser_closed.wait()

    monkeypatch.setattr(manager, 'check_profile', check_profile)
    dialog = make_dialog(manager)

    def add_buttons():
        for profile in (first, second):
            ui.button(profile.name, on_click=partial(dialog.show, profile.profile_id))

    async with user_simulation(add_buttons) as user:
        await user.open('/')
        user.find('First').click()
        await user.should_see('Checking First…')
        user.find(ui.dialog).trigger('hide')
        user.find('Second').click()
        await user.should_see('Second: no problems found')
        is_browser_closed.set()
        await asyncio.sleep(0.05)
        await user.should_see('Second: no problems found')


@needs_posix
async def test_open_browser_is_named(manager: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """Прокси занят открытым браузером: диалог говорит, что место последнее известное, и что нужен перезапуск."""
    set_answers(manager, monkeypatch, [])
    monkeypatch.setattr(manager, 'is_exit_used', lambda profile: True)
    monkeypatch.setattr(manager, 'is_restart_needed', lambda profile: True)
    profile = manager.store.save_profile(Profile(name='Shop', proxy_id='proxy'))
    dialog = make_dialog(manager)
    async with user_simulation(lambda: dialog.show(profile.profile_id)) as user:
        await user.open('/')
        await user.should_see(CHECK_USED_PROXY_TEXT)
        await user.should_see(CHECK_RESTART_TEXT)
