import asyncio
import re
import threading
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from nicegui import ui
from nicegui.testing.user_simulation import user_simulation

from antidetect.abs_install import AbsInstallation
from antidetect.gui import slots
from antidetect.gui.constants import HEADER_FIT_SCRIPT
from antidetect.gui.proxies import ProxiesPage, ProxyPaste
from antidetect.gui.proxy_children import ChildActions
from antidetect.gui.proxy_dialog import IpPreview, ProxyDialog
from antidetect.gui.proxy_field import ProxyActions
from antidetect.gui.rows import RowGenerator
from antidetect.gui.state import GuiState
from antidetect.gui.structures import ProxyForm
from antidetect.gui.widgets import ConfirmDialog, TagsField, Toast
from antidetect.manager import ProfileManager
from antidetect.structures import (
    GeoInfo,
    Profile,
    ProfileStatus,
    ProxyCheck,
    ProxyEntry,
)
from tests.provider_proxy import ProviderProxy
from tests.test_gui_cookies import wait_for

TEMPLATE = '{user}-s-{session}'
MODEM_LINE = 'http://bob:secret@modem.example:8080 http://modem.example/change?key=token'


@pytest.fixture
def state(tmp_path: Path) -> GuiState:
    """Состояние GUI, паузы между повторами короткие. О прогреве человек уже знает."""
    manager = ProfileManager(tmp_path)
    manager.store.update_settings({'is_warm_up_known': True})
    manager.rotate_interval_s = 0.01
    manager.rotate_wait_s = 0.1
    gui_state = GuiState(manager)
    gui_state.families.pause_s = 0.02
    manager.exit_renewal.pause_s = 0.02

    return gui_state


@pytest.fixture
async def page(state: GuiState) -> AsyncIterator[ProxiesPage]:
    """Открытая страница прокси."""
    proxies_page = ProxiesPage(state=state, open_profiles=lambda: None)
    async with user_simulation(proxies_page.render) as user:
        await user.open('/')
        yield proxies_page


@pytest.fixture
def toasts(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Сообщения, которые увидел человек."""
    texts: list[str] = []
    monkeypatch.setattr(Toast, 'show', texts.append)
    monkeypatch.setattr(Toast, 'error', texts.append)

    return texts


@pytest.fixture
def questions(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """Вопросы, которые задала программа."""
    asked: list[dict] = []
    monkeypatch.setattr(ConfirmDialog, 'show', lambda **fields: asked.append(fields))

    return asked


def add_proxy(state: GuiState, line: str, template: str | None = None) -> ProxyEntry:
    """Сохранённый прокси из вставленной строки."""
    store = state.manager.store
    entry = store.add_pasted(pasted=[store.parser.parse_line(line)], tags=[])[0]

    return store.update_proxy(proxy_id=entry.proxy_id, changes={'sticky_template': template})


def add_children(state: GuiState, entry: ProxyEntry, count: int) -> list[Profile]:
    """Профили со своим портом или своей сессией."""
    profiles = [
        state.manager.store.save_profile(Profile(name=f'Shop {index + 1}'))
        for index in range(count)
    ]
    state.families.assign(
        proxy_by_profile={profile.profile_id: entry.proxy_id for profile in profiles},
        keep_one_ip=True,
    )

    return [state.manager.store.get_profile(profile.profile_id) for profile in profiles]


def set_running(state: GuiState, profiles: list[Profile]):
    """Окна профилей открыты."""
    for profile in profiles:
        state.manager.determine_state(profile.profile_id).status = ProfileStatus.RUNNING


@pytest.mark.parametrize(
    ('line', 'text', 'is_expandable'),
    [
        ('customer-bob:secret@pr.oxylabs.io:7777', 'Oxylabs · own IP for each profile', True),
        ('203.0.113.7:10000-10099:bob:secret', 'Own IP for each profile · 100 of 100 ports free', True),
        (MODEM_LINE, 'One IP for all profiles · the link changes it', True),
        ('203.0.113.7:8080:bob:secret', '', False),
    ],
)
def test_row_says_how_many_ips(state: GuiState, line: str, text: str, is_expandable: bool):
    """В строке прокси видно, скольким профилям он даёт свой адрес, а одиночный без профилей не раскрывается."""
    row = RowGenerator(state).generate_proxy_row(entry=add_proxy(state, line), profiles=[], children=[])
    assert (row['reasons'], row['is_expandable']) == ([{'text': text, 'tone': ''}] if text else [], is_expandable)


async def test_paste_says_how_many_ips(state: GuiState, page: ProxiesPage):
    """При вставке названы прокси со своим IP на профиль, про одиночные без проверки нечего сказать, пароля и ссылки нет."""
    paste = ProxyPaste(page)
    with page.table:
        paste.render()
    paste.area.set_value('\n'.join([
        'customer-bob:secret@pr.oxylabs.io:7777',
        '203.0.113.7:10000-10099:bob:secret',
        MODEM_LINE,
        '203.0.113.8:8080:bob:secret',
        '203.0.113.9:8080:bob:secret',
    ]))
    assert paste.exits_label.text.splitlines() == [
        'pr.oxylabs.io:7777 · Oxylabs · own IP for each profile',
        '203.0.113.7:10000-10099 · Own IP for each profile · 100 of 100 ports free',
        'modem.example:8080 · One IP for all profiles · the link changes it',
    ]


async def test_bad_lines_are_explained(page: ProxiesPage):
    """Под списком видно номер каждой негодной строки, и у чужого типа и порта сказано, что не так."""
    paste = ProxyPaste(page)
    async with user_simulation(paste.render) as user:
        await user.open('/')
        paste.area.set_value('203.0.113.7:8080\n\nsocks4://203.0.113.8:1080\nhello\nhello\n203.0.113.9:0')
        assert paste.add_button.text == 'Add 1 proxy'
        assert paste.bad_label.text.splitlines() == [
            'Line 3 is not a proxy: socks4://203.0.113.8:1080. Unsupported proxy type socks4: use http or socks5.',
            'Line 4 is not a proxy: hello',
            'Line 5 is not a proxy: hello',
            '1 more line is not a proxy.',
        ]


async def test_repeated_line_is_one_proxy(state: GuiState, page: ProxiesPage, monkeypatch: pytest.MonkeyPatch):
    """Одна строка дважды — один прокси: и в кнопке, и в проверке после добавления."""
    checked_ids: list[str] = []

    async def check_proxies(proxy_ids: list[str]):
        checked_ids.extend(proxy_ids)

    monkeypatch.setattr(page, 'check_proxies', check_proxies)
    paste = ProxyPaste(page)
    with page.table:
        page.open_add_dialog()
        paste.render()
        paste.area.set_value('\n'.join(['203.0.113.8:8080:bob:secret'] * 2))
        assert (paste.add_button.text, paste.exits_label.text) == ('Add 1 proxy', '')
        await paste._add()
    assert checked_ids == list(state.manager.store.proxy_by_id)


@pytest.mark.parametrize(('hosts', 'text'), [
    (['203.0.113.8'], 'This proxy is saved already.'),
    (['203.0.113.8', '203.0.113.9'], 'All 2 proxies are saved already.'),
    (['203.0.113.8', '203.0.113.9', '203.0.113.10'], 'Added 1 new, 2 saved already.'),
    (['203.0.113.10'], None),
])
async def test_paste_says_what_is_saved_already(
    state: GuiState, page: ProxiesPage, monkeypatch: pytest.MonkeyPatch, hosts: list[str], text: str | None,
):
    """Список вставлен второй раз: окно закрывалось молча, и человек не знал, почему прокси не прибавилось."""
    texts: list[str] = []
    monkeypatch.setattr(Toast, 'show', texts.append)
    for host in ('203.0.113.8', '203.0.113.9'):
        add_proxy(state, f'{host}:8080:bob:secret')
    paste = ProxyPaste(page)
    with page.table:
        page.open_add_dialog()
        paste.render()
        paste.form.check_after_add = False
        paste.area.set_value('\n'.join(f'{host}:8080:bob:secret' for host in hosts))
        await paste._add()
    assert texts == ([text] if text else [])


@pytest.mark.parametrize(
    ('proxy_count', 'profile_count', 'text'),
    [
        (1, 0, ''),
        (1, 1, 'One profile uses it. It will not start until you pick another one.'),
        (1, 2, '2 profiles use it. They will not start until you pick another one.'),
        (2, 2, '2 profiles use these proxies. They will not start until you pick another one.'),
    ],
)
async def test_delete_names_what_is_used(
    state: GuiState,
    page: ProxiesPage,
    questions: list[dict],
    proxy_count: int,
    profile_count: int,
    text: str,
):
    """Вопрос перед удалением говорит об одном прокси как об одном."""
    entries = [add_proxy(state, f'203.0.113.{index}:8080:bob:secret') for index in range(1, proxy_count + 1)]
    for index in range(profile_count):
        state.manager.store.save_profile(Profile(name=f'Shop {index}', proxy_id=entries[0].proxy_id))
    page._confirm_delete([entry.proxy_id for entry in entries])
    assert questions[0]['text'] == text


async def test_children_of_open_row(state: GuiState, page: ProxiesPage, provider: ProviderProxy, toasts: list[str]):
    """Раскрытый родитель: дети не проверены, после проверки у каждого свой адрес, у мёртвого — причина."""
    entry = add_proxy(state, f'http://bob:secret@127.0.0.1:{provider.port}', template=TEMPLATE)
    profiles = add_children(state, entry, count=3)
    dead_id = state.families.get_child(profiles[2].profile_id).session_id
    provider.dead_sessions.add(dead_id)
    page.refresh()
    assert 'children' not in page.table.rows[0]
    page._toggle_children(entry.proxy_id)
    row = page.table.rows[0]
    assert row['children_text'] == '3 profiles: 3 not checked'
    assert {child['location_text'] for child in row['children']} == {'Not checked'}
    await page.child_actions.check_all(entry.proxy_id)
    page.refresh()
    row = page.table.rows[0]
    assert toasts == ['Checked 3 profiles: 2 working, 1 failed.']
    assert (row['children_text'], row['renew_count']) == ('3 profiles: 2 working, 1 failed', 1)
    ips = [child.get('ip') for child in row['children']]
    assert (sorted(ips[:2]), ips[2]) == (['203.0.113.2', '203.0.113.3'], None)
    checks = [(child['check_text'], child['check_note']) for child in row['children']]
    assert checks == [('Works', 'Just now'), ('Works', 'Just now'), ('Failed', 'Just now')]
    assert row['children'][2]['location_text'].startswith('Failed: ')
    assert row['children'][2]['session_text'] == dead_id
    assert 'secret' not in str(row['children'])
    page._toggle_children(entry.proxy_id)
    assert 'children' not in page.table.rows[0]


async def test_new_ip_for_failed_children(state: GuiState, page: ProxiesPage, provider: ProviderProxy, toasts: list[str]):
    """«New IP for 1 failed» меняет только мёртвого, адреса соседей прежние."""
    entry = add_proxy(state, f'http://bob:secret@127.0.0.1:{provider.port}', template=TEMPLATE)
    profiles = add_children(state, entry, count=3)
    provider.dead_sessions.add(state.families.get_child(profiles[2].profile_id).session_id)
    await page.child_actions.check_all(entry.proxy_id)
    old_ips = [child.ip for child in state.families.list_children(entry.proxy_id)]
    await page._renew_failed(entry.proxy_id)
    children = state.families.list_children(entry.proxy_id)
    assert [child.ip for child in children][:2] == old_ips[:2]
    assert children[2].is_alive
    assert toasts[-1] == f'Shop 3: new IP {children[2].ip} (DE).'
    assert not state.renewing_profile_ids


async def test_failed_child_keeps_proxy(state: GuiState, page: ProxiesPage, provider: ProviderProxy, toasts: list[str]):
    """Один из трёх профилей без связи: прокси виден в Failed, но «Delete failed» его не удаляет."""
    entry = add_proxy(state, f'http://bob:secret@127.0.0.1:{provider.port}', template=TEMPLATE)
    profiles = add_children(state, entry, count=3)
    provider.dead_sessions.add(state.families.get_child(profiles[2].profile_id).session_id)
    await page.child_actions.check_all(entry.proxy_id)
    page.shown_filter = 'failed'
    page.refresh()
    assert [row['reasons'][-1] for row in page.table.rows] == [{'text': '1 failed', 'tone': 'bad'}]
    assert not page._list_dead_ids()
    assert not page.delete_failed_button.visible


def test_open_row_spans_shown_columns():
    """Ширины, при которых theme.css прячет столбцы, те же, что в шаблоне раскрытой строки."""
    theme = (Path(slots.__file__).parent / 'theme.css').read_text(encoding='utf-8')
    hidden_below: dict[str, list[int]] = {}
    for width, column in re.findall(r'@media \(max-width: (\d+)px\) \{.*?\.(col-[a-z]+) \{ display: none; \} \}', theme):
        hidden_below.setdefault(column, []).append(int(width) + 1)
    columns = {column['classes'] for column in slots.PROXY_COLUMNS if 'classes' in column}
    shown_from = {column: widths for column, widths in hidden_below.items() if column in columns}
    assert shown_from == {
        column: [int(width) for width in re.findall(r'\d+', text)]
        for column, text in slots.PROXY_COLUMN_WIDTH_BY_CLASS.items()
    }


def test_notice_takes_room_of_page():
    """Полоса сообщения сверху сжимает страницу: с height: 100% последние кнопки уходили за край окна."""
    theme = (Path(slots.__file__).parent / 'theme.css').read_text(encoding='utf-8')
    assert '.main > .q-tab-panels { flex: 1 1 0; min-height: 0;' in theme
    assert '.page-notices { flex: none;' in theme


def test_theme_knows_steps_of_tight_header():
    """Шапка, которая не помещается, прячет слова по шагам: каждый шаг скрипта есть в theme.css, лишних там нет."""
    theme = (Path(slots.__file__).parent / 'theme.css').read_text(encoding='utf-8')
    [names] = re.findall(r'const steps = \[(.+)\]', HEADER_FIT_SCRIPT)
    assert set(re.findall(r"\[data-tight~='(\w+)'\]", theme)) == set(re.findall(r'\w+', names))


async def test_stop_keeps_finished_checks(state: GuiState, provider: ProviderProxy, toasts: list[str]):
    """Проверку детей остановили: строки больше не «проверяются», а сообщения об итоге нет."""
    entry = add_proxy(state, f'http://bob:secret@127.0.0.1:{provider.port}', template=TEMPLATE)
    add_children(state, entry, count=3)
    actions = ChildActions(state)
    check = asyncio.create_task(actions.check_all(entry.proxy_id))
    await asyncio.sleep(0)
    assert len(state.checking_profile_ids) == 3
    actions.stop(entry.proxy_id)
    await check
    assert not state.checking_profile_ids
    assert not toasts


async def test_second_check_all_does_nothing(state: GuiState, page: ProxiesPage, provider: ProviderProxy, toasts: list[str]):
    """«Check all» нажали дважды до перерисовки: проверка одна, и её останавливает Stop любой вкладки."""
    entry = add_proxy(state, f'http://bob:secret@127.0.0.1:{provider.port}', template=TEMPLATE)
    add_children(state, entry, count=3)
    page._toggle_children(entry.proxy_id)
    check = asyncio.create_task(page.child_actions.check_all(entry.proxy_id))
    await asyncio.sleep(0)
    await page.child_actions.check_all(entry.proxy_id)
    page.refresh()
    assert page.table.rows[0]['is_checking_children']
    assert len(state.checking_profile_ids) == 3
    ChildActions(state).stop(entry.proxy_id)
    await check
    page.refresh()
    assert not page.table.rows[0]['is_checking_children']
    assert not toasts


async def test_check_all_stops_from_another_tab(
    state: GuiState, page: ProxiesPage, monkeypatch: pytest.MonkeyPatch,
):
    """«Check all» идёт в одной вкладке: вторая видит его ход, и её Stop останавливает проверку."""
    for number in range(7, 9):
        add_proxy(state, f'203.0.113.{number}:8080:bob:secret')

    async def check_proxy(proxy_id: str):
        await asyncio.Event().wait()

    monkeypatch.setattr(state.manager, 'check_proxy', check_proxy)
    check = asyncio.create_task(ProxiesPage(state=state, open_profiles=lambda: None)._check_all())
    await asyncio.sleep(0)
    page.refresh()
    assert page.stop_button.visible
    assert page.stop_button.text == 'Stop, 0 of 2 checked'
    page._stop_check()
    await check
    page.refresh()
    assert page.check_button.visible
    assert not state.checking_proxy_ids


async def test_proxies_added_during_check_are_checked(
    state: GuiState, page: ProxiesPage, monkeypatch: pytest.MonkeyPatch,
):
    """Идёт проверка всех, человек добавил ещё: новые проверяются тут же. Раньше они молча оставались непроверенными."""
    old, new = [add_proxy(state, f'203.0.113.{number}:8080:bob:secret') for number in (7, 8)]
    is_answered = asyncio.Event()
    checked_ids: list[str] = []

    async def check_proxy(proxy_id: str) -> ProxyEntry:
        if proxy_id == old.proxy_id:
            await is_answered.wait()
        checked_ids.append(proxy_id)

        return state.manager.store.get_proxy(proxy_id)

    monkeypatch.setattr(state.manager, 'check_proxy', check_proxy)
    check = asyncio.create_task(page.check_proxies([old.proxy_id]))
    await asyncio.sleep(0)
    await page.check_proxies([old.proxy_id, new.proxy_id])
    assert checked_ids == [new.proxy_id]
    page.refresh()
    assert (page.stop_button.visible, page.stop_button.text) == (True, 'Stop, 1 of 2 checked')
    is_answered.set()
    await check
    page.refresh()
    assert (checked_ids, page.stop_button.visible) == ([new.proxy_id, old.proxy_id], False)


async def test_check_of_one_child_offers_no_stop(state: GuiState, page: ProxiesPage):
    """Проверяют одного из трёх: «Stop» нечего останавливать, остальных можно проверить тут же."""
    entry = add_proxy(state, '203.0.113.7:10000-10099:bob:secret')
    [profile, *_] = add_children(state, entry, count=3)
    page._toggle_children(entry.proxy_id)
    state.checking_profile_ids.add(profile.profile_id)
    page.refresh()
    row = page.table.rows[0]
    assert (row['is_checking_children'], row['children_text']) == (False, 'Checking, 1 of 3 profiles left')


async def test_search_finds_child(state: GuiState, page: ProxiesPage):
    """Поиск по имени профиля оставляет его прокси и в раскрытом списке — только его."""
    entry = add_proxy(state, '203.0.113.7:10000-10099:bob:secret')
    add_proxy(state, '203.0.113.8:8080:bob:secret')
    add_children(state, entry, count=12)
    page.expanded_ids.add(entry.proxy_id)
    page.search = 'Shop 12'
    page.refresh()
    assert [row['proxy_id'] for row in page.table.rows] == [entry.proxy_id]
    assert [child['name'] for child in page.table.rows[0]['children']] == ['Shop 12']
    assert page.table.rows[0]['children_text'] == '1 of 12 profiles match the search'


async def test_open_windows_are_asked_about(state: GuiState, questions: list[dict], provider: ProviderProxy, toasts: list[str]):
    """Ссылка смены при двух открытых окнах: вопрос с их именами, после «да» адрес новый."""
    provider.is_modem = True
    entry = add_proxy(state, f'http://bob:secret@127.0.0.1:{provider.port} {provider.rotate_url}')
    set_running(state, add_children(state, entry, count=2))
    await state.manager.check_proxy(entry.proxy_id)
    await ProxyActions(state).rotate(entry.proxy_id)
    assert questions[0]['text'] == '2 open profiles will get the new IP: Shop 1, Shop 2.'
    assert not provider.link_statuses
    await questions[0]['on_confirm']()
    assert provider.link_statuses == [200]
    assert toasts == ['New exit IP 203.0.113.3.']


async def test_check_counts_only_its_own(
    state: GuiState,
    monkeypatch: pytest.MonkeyPatch,
    provider: ProviderProxy,
    toasts: list[str],
):
    """Одного ребёнка уже проверяют, у второго проверка упала с ошибкой программы: в итоге только проверенные, и упавший не «работает»."""
    entry = add_proxy(state, f'http://bob:secret@127.0.0.1:{provider.port}', template=TEMPLATE)
    profiles = add_children(state, entry, count=3)
    state.checking_profile_ids.add(profiles[0].profile_id)
    check_child = state.families.check_child

    async def check(profile_id: str):
        if profile_id == profiles[1].profile_id:
            raise OSError('No space left on device')

        await check_child(profile_id)

    monkeypatch.setattr(state.families, 'check_child', check)
    await ChildActions(state).check_all(entry.proxy_id)
    assert toasts == ['Checked 2 profiles: 1 working, 1 not checked.']
    assert state.checking_profile_ids == {profiles[0].profile_id}


@pytest.mark.parametrize(
    ('line', 'text', 'is_switch_shown'),
    [
        ('customer-bob:secret@pr.oxylabs.io:7777', 'Each profile gets its own IP.', True),
        ('203.0.113.7:10000-10099:bob:secret', 'Each profile gets its own IP.', False),
        (MODEM_LINE, 'All 10 profiles get the same IP, the link changes it for all.', False),
        ('203.0.113.7:8080:bob:secret', 'All 10 profiles get the same IP.', False),
    ],
)
async def test_use_parent_for_ten(state: GuiState, line: str, text: str, is_switch_shown: bool):
    """Родитель раздан десяти профилям одним нажатием, у кого есть свой прокси — не тронуты."""
    store = state.manager.store
    entry = add_proxy(state, line)
    other = add_proxy(state, '198.51.100.9:8080:bob:secret')
    busy = store.save_profile(Profile(name='Busy', proxy_id=other.proxy_id))
    for index in range(10):
        store.save_profile(Profile(name=f'New {index}'))
    dialog = ProxyDialog(state=state, proxy_ids=[entry.proxy_id])
    async with user_simulation(dialog.show) as user:
        await user.open('/')
        assert dialog.use_button.text == 'Use for 10 profiles'
        assert dialog.preview.label.text == text
        assert dialog.preview.switch_line.visible is is_switch_shown
        assert dialog.names_label.text == 'New 0, New 1, New 2 and 7 more.'
        dialog._use()
    profiles = state.families.list_profiles(entry.proxy_id)
    assert len(profiles) == 10
    assert all(profile.sticky_session is is_switch_shown for profile in profiles)
    logins = {state.manager.sticky.determine_login(profile).proxy for profile in profiles}
    assert len(logins) == (10 if text.startswith('Each') else 1)
    assert store.get_profile(busy.profile_id).proxy_id == other.proxy_id


async def test_two_proxies_for_ten(state: GuiState):
    """Прокси меньше, чем профилей: сказано, что сайты могут связать тех, кому достался один IP."""
    entries = [add_proxy(state, f'203.0.113.{index}:8080:bob:secret') for index in (7, 8)]
    for index in range(10):
        state.manager.store.save_profile(Profile(name=f'New {index}'))
    dialog = ProxyDialog(state=state, proxy_ids=[entry.proxy_id for entry in entries])
    async with user_simulation(dialog.show) as user:
        await user.open('/')
        assert dialog.preview.label.text == (
            '10 profiles on 2 proxies: several of them get the same IP, and sites can link them.'
        )


async def test_too_few_ports_give_nobody(state: GuiState):
    """Портов меньше, чем профилей: кнопка выключена и сказано почему, а тег с меньшим числом профилей её включает."""
    store = state.manager.store
    entry = add_proxy(state, '203.0.113.7:10000-10003:bob:secret')
    for index in range(10):
        store.save_profile(Profile(name=f'New {index}', tags=['warm'] if index < 4 else []))
    dialog = ProxyDialog(state=state, proxy_ids=[entry.proxy_id])
    async with user_simulation(dialog.show) as user:
        await user.open('/')
        assert dialog.preview.label.text.startswith('No free port for 6 of 10 profiles.')
        assert not dialog.use_button.enabled
        dialog._use()
        assert not state.families.list_profiles(entry.proxy_id)
        dialog.choice.profile_tag = 'warm'
        dialog._show_choice()
        assert dialog.use_button.text == 'Use for 4 profiles'
        dialog._use()
    assert [profile.proxy_port for profile in state.families.list_profiles(entry.proxy_id)] == [10000, 10001, 10002, 10003]


async def test_double_click_creates_once(state: GuiState):
    """Двойной щелчок по «Create» создаёт по одному профилю на прокси, а не по два."""
    entry = add_proxy(state, 'socks5://bob:secret@203.0.113.7:1080')
    page = ProxiesPage(state=state, open_profiles=lambda: None)
    async with user_simulation(page.render) as user:
        await user.open('/')
        page.table.selected = page.table.rows
        with page.table:
            page._open_create_dialog()
        user.find('Create 1 profile').click().click()
        await user.should_see('Created 1 profile.')
    assert len(state.families.list_profiles(entry.proxy_id)) == 1


async def test_failed_creation_keeps_made_ones(
    state: GuiState,
    monkeypatch: pytest.MonkeyPatch,
    toasts: list[str],
):
    """Диск кончился на третьем профиле: окно не остаётся с мёртвой кнопкой, говорит причину и сколько профилей есть."""
    entry = add_proxy(state, '203.0.113.7:8080')
    store = state.manager.store
    save_profile = store.save_profile

    def save_two(profile: Profile) -> Profile:
        if len(store.list_profiles()) == 2:
            raise OSError(28, 'No space left on device')

        return save_profile(profile)

    monkeypatch.setattr(store, 'save_profile', save_two)
    page = ProxiesPage(state=state, open_profiles=lambda: None)
    async with user_simulation(page.render) as user:
        await user.open('/')
        page.table.selected = page.table.rows
        with page.table:
            page._open_create_dialog()
        [field] = user.find(kind=ui.number).elements
        field.set_value(5)
        user.find('Create 5 profiles').click()
        await wait_for(lambda: len(toasts) == 2)
        [dialog] = [element for element in page.create_button.ancestors() if isinstance(element, ui.dialog)]
        assert not dialog.value
    assert toasts == ['The disk is full, free some space', 'Created 2 profiles.']
    assert len(state.families.list_profiles(entry.proxy_id)) == 2


@pytest.mark.parametrize(
    ('count', 'title'),
    [
        (500, 'Create 500 profiles'),
        (501, None),
        (0, None),
        (-3, None),
        (2.7, None),
        (None, None),
    ],
)
async def test_count_has_limits(state: GuiState, count: float | None, title: str | None):
    """Только целое от 1 до 500: иначе кнопка выключена, причина под полем, а число человека остаётся как есть."""
    add_proxy(state, '203.0.113.7:8080')
    page = ProxiesPage(state=state, open_profiles=lambda: None)
    async with user_simulation(page.render) as user:
        await user.open('/')
        page.table.selected = page.table.rows
        with page.table:
            page._open_create_dialog()
        [field] = user.find(kind=ui.number).elements
        [button] = user.find('Create 1 profile').elements
        field.set_value(count)
        user.find(kind=ui.number).trigger('blur')
        assert (button.enabled, button.text) == (bool(title), title or 'Create profiles')
        assert (field.error, field.value) == (None if title else 'Write a number from 1 to 500.', count)


async def test_closed_dialog_stops_creation(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Устройства рисует поток: страница отвечает, кнопка считает профили. Окно закрыли: созданные остались, остальных не будет."""
    entry = add_proxy(state, '203.0.113.7:8080')
    is_first_drawn = threading.Event()

    def draw_slowly(profile: Profile) -> int:
        if state.manager.store.list_profiles():
            is_first_drawn.wait(5)

        return len(state.manager.store.list_profiles()) + 1

    monkeypatch.setattr(state.manager.store, 'draw_seed', draw_slowly)
    page = ProxiesPage(state=state, open_profiles=lambda: None)
    async with user_simulation(page.render) as user:
        await user.open('/')
        page.table.selected = page.table.rows
        with page.table:
            page._open_create_dialog()
        [field] = user.find(kind=ui.number).elements
        field.set_value(300)
        user.find('Create 300 profiles').click()
        await user.should_see('Creating 2 of 300…')
        user.find('Cancel').click()
        is_first_drawn.set()
        await user.should_see('Created 2 profiles.')
    profiles = state.families.list_profiles(entry.proxy_id)
    assert [(profile.name, profile.seed) for profile in profiles] == [('Profile 1', 1), ('Profile 2', 2)]


@pytest.mark.parametrize(
    ('line', 'count', 'text', 'is_sticky'),
    [
        ('customer-bob:secret@pr.oxylabs.io:7777', 3, 'Each profile gets its own IP.', True),
        ('customer-bob:secret@pr.oxylabs.io:7777', 1, '', True),
        ('203.0.113.7:10000-10001:bob:secret', 3, 'No free port for 1 of 3 profiles. Add ports or pick fewer profiles.', False),
    ],
)
async def test_create_from_parent(
    state: GuiState,
    page: ProxiesPage,
    toasts: list[str],
    monkeypatch: pytest.MonkeyPatch,
    line: str,
    count: int,
    text: str,
    is_sticky: bool,
):
    """Новые профили от родителя: свой адрес у каждого, без порта не создают."""
    monkeypatch.setattr(ProxyActions, 'try_sessions', lambda actions, profile_ids, client: None)
    entry = add_proxy(state, line)
    form = ProxyForm(profile_count=count)
    preview = IpPreview(state)
    with page.table:
        preview.render()
        hint = ui.label()
        page.create_button = button = ui.button()
        dialog = ui.dialog(value=True)
    page._show_new_profiles(entries=[entry], form=form, preview=preview, system_hint=hint)
    assert preview.label.text == text
    assert button.enabled is not text.startswith('No free port')
    is_allowed = button.enabled
    if is_allowed:
        await page._create_profiles(form=form, tags_field=TagsField(form), preview=preview, sheet=hint, dialog=dialog)
    profiles = state.families.list_profiles(entry.proxy_id)
    assert len(profiles) == (count if is_allowed else 0)
    assert all(profile.sticky_session is is_sticky for profile in profiles)


@pytest.mark.parametrize(('lines', 'exit_ips', 'ip_changes', 'warning'), [
    (['203.0.113.{n}:8080'] * 5, ['198.51.100.9'] * 5, False, '5 of these proxies have the same exit IP'),
    (
        ['203.0.113.{n}:8080'] * 4,
        ['198.51.100.9', '198.51.100.9', '198.51.100.8', '198.51.100.8'],
        False,
        '4 of these proxies have only 2 exit IPs',
    ),
    (['bob-session-mine123{n}:secret@proxy.example:8080'] * 2, ['198.51.100.9'] * 2, False, '2 of these proxies have'),
    (['203.0.113.{n}:8080'] * 2, ['198.51.100.9', '198.51.100.8'], False, ''),
    (['203.0.113.{n}:8080'] * 2, ['198.51.100.9'] * 2, True, ''),
    # Каждый профиль известного провайдера получит свой id, а с ним и другой выход.
    (['customer-bob{n}:secret@pr.oxylabs.io:7777'] * 2, ['198.51.100.9'] * 2, False, ''),
])
async def test_new_profiles_with_same_exit(
    state: GuiState,
    page: ProxiesPage,
    lines: list[str],
    exit_ips: list[str],
    ip_changes: bool,
    warning: str,
):
    """Об общем IP предупреждают, только когда новый профиль выйдет с тем адресом, который проверяли."""
    entries = []
    for index, (line, exit_ip) in enumerate(zip(lines, exit_ips, strict=True)):
        entry = add_proxy(state, line.format(n=index + 1))
        geo = GeoInfo(ip=exit_ip, country_code='DE', timezone='Europe/Berlin')
        check = ProxyCheck(is_ok=True, geo=geo, ip_changes=ip_changes)
        entries.append(state.manager.store.save_proxy_check(proxy_id=entry.proxy_id, check=check))
    preview = IpPreview(state)
    with page.table:
        preview.render()
    preview.show(entries=entries, profile_count=len(entries), left_count=0, owners=[])
    assert ('warn' in preview.label.classes) is bool(warning)
    assert preview.label.text.startswith(warning or 'Each profile gets')
    preview.show(entries=entries, profile_count=0, left_count=0, owners=[])
    assert preview.label.text == ''


@pytest.mark.parametrize(('system', 'hint', 'platforms'), [
    ('', '', [None] * 5),
    ('mix', '3 Windows, 2 macOS. ', ['windows', 'macos', 'windows', 'windows', 'macos']),
])
async def test_create_asks_for_system(
    state: GuiState,
    monkeypatch: pytest.MonkeyPatch,
    system: str,
    hint: str,
    platforms: list[str | None],
):
    """Система новых профилей: без выбора поле пустое, смесь говорит, сколько каких, и столько же создаёт."""
    monkeypatch.setattr(AbsInstallation, 'determine_target', lambda _: 'macos-arm64')
    monkeypatch.setattr('antidetect.gui.device.VISIBLE_PLATFORMS_BY_SYSTEM', {})
    for index in range(5):
        add_proxy(state, f'203.0.113.{index + 1}:8080')
    page = ProxiesPage(state=state, open_profiles=lambda: None)
    async with user_simulation(page.render) as user:
        await user.open('/')
        page.table.selected = page.table.rows
        with page.table:
            page._open_create_dialog()
        select = next(iter(user.find(kind=ui.select).elements))
        hint_label = select.parent_slot.children[-1]
        select.set_value(system)
        assert hint_label.text.startswith(hint)
        assert bool(hint_label.text) is bool(hint)
        user.find(kind=ui.button, content='Create 5 profiles').click()
        await wait_for(lambda: len(state.manager.store.list_profiles()) == 5)
    assert [profile.fingerprint_platform for profile in state.manager.store.list_profiles()] == platforms
