"""Дела с выбранными профилями: браузер, прокси и задача ИИ, починка мёртвого прокси в строке."""
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from nicegui import ui
from nicegui.testing import user_simulation

from antidetect.ai.structures import AiTask, NewProfiles
from antidetect.gui.browser_dialog import BrowserDialog
from antidetect.gui.profiles import ProfilesPage
from antidetect.gui.proxies import ProxiesPage
from antidetect.gui.proxy_field import ProxyEditDialog
from antidetect.gui.rows import RowGenerator
from antidetect.gui.state import GuiState
from antidetect.gui.tasks import TasksPage
from antidetect.gui.widgets import Toast
from antidetect.manager import ProfileManager
from antidetect.structures import BrowserKind, Profile, ProxyCheck, ProxyChild, ProxyEntry
from tests.conftest import wait_until

REFUSED = 'wrong login or password: 407 Proxy Authentication Required'


@pytest.fixture
def state(tmp_path: Path) -> GuiState:
    """Окно без профилей."""
    return GuiState(ProfileManager(tmp_path))


def add_proxy(state: GuiState, address: str, error: str = '') -> ProxyEntry:
    """Прокси, последняя проверка которого не удалась."""
    store = state.manager.store
    [entry] = store.add_proxies(proxies=[store.parser.parse(address)], tags=[])
    if error:
        store.save_proxy_check(proxy_id=entry.proxy_id, check=ProxyCheck(is_ok=False, error=error))

    return entry


def add_profile(state: GuiState, name: str, **fields: object) -> Profile:
    """Профиль на Chrome."""
    return state.manager.store.save_profile(Profile(name=name, **fields))


def make_page(state: GuiState) -> ProfilesPage:
    """Страница профилей."""
    return ProfilesPage(
        state=state,
        open_proxies=Mock(),
        connect_script=Mock(),
        open_run=Mock(),
        open_logins=Mock(),
        check_quietly=AsyncMock(),
        open_new_task=Mock(),
    )


async def test_picked_profiles_change_browser(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """
    Браузер меняется у тех, у кого он другой, и об отпечатке сказано до щелчка. Undo возвращает каждому его прежний, а
    удалённый за это время профиль не мешает.
    """
    undos = []
    monkeypatch.setattr(Toast, 'show_undo', lambda text, on_undo: undos.append((text, on_undo)))
    store = state.manager.store
    profiles = [
        add_profile(state, name='Shop 1'),
        add_profile(state, name='Shop 2', browser=BrowserKind.ABS),
        add_profile(state, name='Shop 3', browser=BrowserKind.CHROMIUM),
    ]
    dialog = BrowserDialog(state=state, profiles=profiles)
    async with user_simulation(dialog.show) as user:
        await user.open('/')
        user.find('Chromium').click()
        await user.should_see('sites see another browser')
        user.find('Use for 2 profiles').click()
        await wait_until(lambda: undos, 'Браузер не сменился')
        assert {profile.browser for profile in store.list_profiles()} == {BrowserKind.CHROMIUM}
        [(text, undo)] = undos
        assert text == 'The browser is changed in 2 profiles.'
        store.profile_by_id.pop(profiles[0].profile_id)
        undo()
    assert store.get_profile(profiles[1].profile_id).browser is BrowserKind.ABS


async def test_same_browser_changes_nothing(state: GuiState):
    """Пока выбран прежний браузер, предупреждения нет и нажать нечего."""
    dialog = BrowserDialog(state=state, profiles=[add_profile(state, name=f'Shop {index}') for index in range(2)])
    async with user_simulation(dialog.show) as user:
        await user.open('/')
        assert (dialog.warning_label.visible, dialog.use_button.enabled) == (False, False)
        assert dialog.use_button.text == 'Use for 2 profiles'


async def test_picked_proxies_are_checked_once(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Общий прокси двух профилей проверяется один раз, свой выход у каждого отдельно, а ожившим снимается ошибка."""
    monkeypatch.setattr(Toast, 'show', Mock())
    page = make_page(state)
    shared = add_proxy(state, '203.0.113.7:8080', error='timeout')
    store = state.manager.store
    profiles = [add_profile(state, name=f'Shop {index}', proxy_id=shared.proxy_id) for index in range(3)]
    profiles.append(add_profile(state, name='No proxy'))
    own_id = profiles[2].profile_id
    monkeypatch.setattr(page.rows, 'has_own_exit', lambda profile: profile.profile_id == own_id)
    check_child = AsyncMock()
    monkeypatch.setattr(page.child_actions, 'check', check_child)
    page.check_quietly.side_effect = lambda proxy_ids: store.save_proxy_check(
        proxy_id=proxy_ids[0], check=ProxyCheck(is_ok=True),
    )
    forgotten = Mock()
    monkeypatch.setattr(state, 'forget_problem', forgotten)
    await page._check_proxies([profile.profile_id for profile in profiles])
    page.check_quietly.assert_awaited_once_with([shared.proxy_id])
    check_child.assert_awaited_once_with(own_id)
    assert [call.args[0] for call in forgotten.call_args_list][:2] == [profile.profile_id for profile in profiles[:2]]


async def test_picked_proxies_have_one_answer(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Пять профилей на трёх прокси: итог виден на странице, он один и считает профили, а не прокси."""
    manager = state.manager
    proxies = [add_proxy(state, f'203.0.113.{index}:8080') for index in range(1, 4)]

    async def check_proxy(proxy_id: str) -> ProxyEntry:
        is_ok = proxy_id != proxies[2].proxy_id

        return manager.store.save_proxy_check(proxy_id, ProxyCheck(is_ok=is_ok, error='' if is_ok else 'timeout'))

    monkeypatch.setattr(manager, 'check_proxy', check_proxy)
    page = make_page(state)
    page.check_quietly = ProxiesPage(state=state, open_profiles=Mock(), run_action=Mock(), open_run=Mock()).check_quietly
    profile_ids = [
        add_profile(state, name=f'Shop {index}', proxy_id=proxies[index % 3].proxy_id).profile_id
        for index in range(5)
    ]
    async with user_simulation(lambda: ui.button('Check', on_click=lambda: page._check_proxies(profile_ids))) as user:
        await user.open('/')
        user.find('Check').click()
        await wait_until(lambda: user.notify.messages, 'Итога нет')
        assert user.notify.messages == ['Checked 5 profiles: 4 working, 1 failed.']


def test_checked_profiles_are_counted_as_rows(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Свой выход профиля считается по нему самому, а общий по прокси: итог говорит то же, что строки таблицы."""
    rows = RowGenerator(state)
    dead = add_proxy(state, '203.0.113.7:8080', error='timeout')
    own = [add_profile(state, name=f'Own {index}', proxy_id=dead.proxy_id) for index in range(2)]
    others = [add_profile(state, name='Other', proxy_id=dead.proxy_id)]
    others.append(add_profile(state, name='New', proxy_id=add_proxy(state, '203.0.113.8:8080').proxy_id))
    monkeypatch.setattr(rows, 'has_own_exit', lambda profile: profile in own)
    monkeypatch.setattr(rows.families, 'list_children', lambda proxy_id: [
        ProxyChild(profile_id=own[0].profile_id, profile_name='Own 0', is_alive=True),
        ProxyChild(profile_id=own[1].profile_id, profile_name='Own 1', is_alive=True, error='same IP as Own 0'),
        ProxyChild(profile_id=others[0].profile_id, profile_name='Other'),
    ])
    assert rows.count_checked(own + others) == (1, 1, 1, 1)


async def test_second_check_waits_for_first(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Пока прокси ещё проверяют, вторая кнопка не выдаёт прежний итог за новый."""
    toasts = []
    monkeypatch.setattr(Toast, 'show', toasts.append)
    page = make_page(state)
    entry = add_proxy(state, '203.0.113.7:8080', error='timeout')
    state.checking_proxy_ids.add(entry.proxy_id)
    await page._check_proxies([add_profile(state, name='Shop', proxy_id=entry.proxy_id).profile_id])
    assert toasts == []


async def test_profiles_without_proxy_are_told(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Проверять нечего: окно говорит почему, а не молчит."""
    toasts = []
    monkeypatch.setattr(Toast, 'show', toasts.append)
    page = make_page(state)
    await page._check_proxies([add_profile(state, name='Shop').profile_id])
    assert toasts == ['These profiles have no proxy.']
    page.check_quietly.assert_not_awaited()


async def test_new_task_takes_picked_profiles(state: GuiState):
    """Прошлая задача создавала новые профили, а эта начинается с тех, что отмечены в таблице."""
    profiles = [add_profile(state, name=f'Shop {index}') for index in range(3)]
    picked = [profile.profile_id for profile in profiles[:2]]
    state.ai.save_task(AiTask(text='Look', uses_new_profiles=True, new_profiles=NewProfiles(count=5)))
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.show_new_for(picked)
        assert (page.form.task.profile_ids, page.form.task.uses_new_profiles) == (picked, False)
        assert (page.task_id, page.tabs.value) == (None, 'tasks')


@pytest.mark.parametrize(('error', 'can_renew', 'repair'), [
    (REFUSED, False, ('fix_proxy', 'Fix the proxy…')),
    (REFUSED, True, ('fix_proxy', 'Fix the proxy…')),
    ('timeout', False, ('fix_proxy', 'Fix the proxy…')),
    ('timeout', True, ('renew_ip', 'New IP')),
])
def test_repair_fits_reason(
    state: GuiState, monkeypatch: pytest.MonkeyPatch, error: str, can_renew: bool, repair: tuple[str, str],
):
    """Новый IP предлагают, только когда он поможет: прокси, не принявшему пароль, он не поможет."""
    entry = add_proxy(state, '203.0.113.7:8080:bob:pass', error=error)
    profile = add_profile(state, name='Shop', proxy_id=entry.proxy_id)
    rows = RowGenerator(state)
    monkeypatch.setattr(rows.texts, 'can_renew', lambda profile: can_renew)
    row = rows.generate_profile_row(profile=profile, new_profile_id=None)
    assert (row['repair_event'], row['repair_title']) == repair


def test_reason_of_proxy_stands_once(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Причину уже говорит столбец места, без номера ответа: второй раз под именем её нет."""
    entry = add_proxy(state, '203.0.113.7:8080:bob:pass', error=REFUSED)
    profile = add_profile(state, name='Shop', proxy_id=entry.proxy_id)
    problem = f'Proxy http://bob:***@203.0.113.7:8080 does not work: {REFUSED}'
    monkeypatch.setattr(state, 'find_problem', lambda profile_id: problem)
    row = RowGenerator(state).generate_profile_row(profile=profile, new_profile_id=None)
    assert (row['place_text'], row['place_text_class']) == ('Wrong login or password', 'bad')
    assert row['state_text'] == 'Did not open'
    assert 'password' not in row['state_note']
    assert row['is_repair_offered']


@pytest.mark.parametrize(('address', 'is_started'), [('http://bob:right@203.0.113.7:8080', True), ('nonsense', False)])
async def test_fixed_proxy_starts_profile(
    state: GuiState, monkeypatch: pytest.MonkeyPatch, address: str, is_started: bool,
):
    """Прежняя строка стоит в поле, после Enter она сохранена и профиль открывается, с неверной окно остаётся."""
    monkeypatch.setattr('antidetect.gui.proxy_field.ProxyActions.check', AsyncMock())
    entry = add_proxy(state, '203.0.113.7:8080:bob:wrong', error=REFUSED)
    start = AsyncMock()
    dialog = ProxyEditDialog(state=state, start=start)
    async with user_simulation(partial(dialog.show, entry.proxy_id)) as user:
        await user.open('/')
        assert dialog.address_input.value == entry.url
        with user:
            dialog.address_input.set_value(address)
            await dialog._start()
        assert (start.await_count, dialog.dialog.value) == (int(is_started), not is_started)
    assert (state.manager.store.get_proxy(entry.proxy_id).url == address) is is_started


async def test_repair_of_row_opens_address(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """«Fix the proxy…» в строке открывает адрес её прокси, а пуск получает этот же профиль."""
    shown = Mock()
    monkeypatch.setattr(ProxyEditDialog, 'show', lambda self, proxy_id: shown(proxy_id, self.start.args))
    entry = add_proxy(state, '203.0.113.7:8080:bob:wrong', error=REFUSED)
    profile = add_profile(state, name='Shop', proxy_id=entry.proxy_id)
    page = make_page(state)
    await page._handle_row_event('fix_proxy', SimpleNamespace(args={'profile_id': profile.profile_id}))
    shown.assert_called_once_with(entry.proxy_id, (profile.profile_id,))
