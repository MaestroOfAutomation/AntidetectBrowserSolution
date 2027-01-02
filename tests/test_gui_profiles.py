import json
import re
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from nicegui import ui
from nicegui.testing import user_simulation

from antidetect.ai.structures import (
    AiRun,
    AiTask,
    EntryKind,
    RunEntry,
    RunStatus,
    StartPlan,
    Verdict,
)
from antidetect.gui.constants import (
    DOUBLE_CLICK_SCRIPT,
    ROW_CLICK_HANDLER,
    ROW_MENU_SCRIPT,
    WINDOW_NEEDED_TEXT,
)
from antidetect.gui.profiles import ProfilesPage
from antidetect.gui.proxy_field import ProxyActions
from antidetect.gui.slots import PICK_ROWS_HANDLERS
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Toast
from antidetect.manager import ProfileAlreadyRunningError, ProfileManager
from antidetect.proxy import ProxyParser
from antidetect.structures import (
    BrowserKind,
    FamilyKind,
    HeadlessMode,
    Profile,
    ProxyCheck,
    utc_now,
)
from tests.conftest import needs_posix, wait_until
from tests.family_tools import (
    add_children,
    add_parent,
    make_families,
    make_parent,
)
from tests.provider_proxy import ProviderProxy
from tests.test_driver import run_node
from tests.test_gui_wall import SitePage, show_running
from tests.test_manager import make_session


@pytest.mark.parametrize(
    ('refused_names', 'texts'),
    [
        ([], []),
        (['Shop 1'], ['Shop 1 runs in another program: close it there first.']),
        (
            ['Shop 0', 'Shop 2'],
            ['2 of 4 profiles were not deleted. Shop 0 runs in another program: close it there first.'],
        ),
    ],
)
async def test_refused_delete_does_not_stop_others(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    refused_names: list[str],
    texts: list[str],
):
    """Профиль открыт в другой программе: он остаётся, причина показана, остальные выбранные удалены."""
    manager = ProfileManager(tmp_path)
    profiles = [manager.store.save_profile(Profile(name=f'Shop {index}')) for index in range(3)]
    delete_profile = manager.delete_profile
    toasts: list[str] = []
    undos: list[str] = []

    async def delete(profile_id: str):
        name = manager.store.get_profile(profile_id).name
        if name in refused_names:
            raise ProfileAlreadyRunningError(f'{name} runs in another program: close it there first')

        return await delete_profile(profile_id)

    monkeypatch.setattr(manager, 'delete_profile', delete)
    monkeypatch.setattr(Toast, 'error', toasts.append)
    monkeypatch.setattr(Toast, 'show_undo', lambda text, on_undo: undos.append(text))
    page = ProfilesPage(state=GuiState(manager), open_proxies=lambda: None, connect_script=lambda profile_id: None, open_run=print, open_logins=print)
    await page._delete_profiles([profile.profile_id for profile in profiles] + ['gone1234'])
    assert [profile.name for profile in manager.store.list_profiles()] == refused_names
    assert toasts == texts
    deleted_count = 3 - len(refused_names)
    assert undos == [f'{deleted_count} profile{"s" * (deleted_count > 1)} {"are" if deleted_count > 1 else "is"} in the trash.']


async def test_new_profile_is_on_its_page(tmp_path: Path):
    """«Shop 9» стоит перед «Shop 10» на первой странице таблицы, а «Shop 105» на второй, и таблица открыта на ней."""
    store = ProfileManager(tmp_path).store
    created_at = utc_now()
    for index in range(1, 121):
        store.save_profile(Profile(profile_id=f'p{index}', name=f'Shop {index}', created_at=created_at))
    page = ProfilesPage(
        state=GuiState(ProfileManager(tmp_path)),
        open_proxies=lambda: None,
        connect_script=lambda profile_id: None,
        open_run=print,
        open_logins=print,
    )
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page._show_created('p9')
            assert page.table.pagination['page'] == 1
            page._show_created('p105')
            assert page.table.pagination['page'] == 2
        names = [row['name'] for row in page.table.rows]
        assert (names[8:10], names[104]) == (['Shop 9', 'Shop 10'], 'Shop 105')


async def test_rows_stand_by_what_they_need(tmp_path: Path):
    """Сверху тот, кто спрашивает, потом открытые, потом по времени: неудача по своему. Под указателем строки не прыгают."""
    state = GuiState(ProfileManager(tmp_path))
    store = state.manager.store
    for index, name in enumerate(['Old', 'Failed', 'Recent', 'Open', 'Asks']):
        started_at = utc_now() - timedelta(days=5 - index)
        store.save_profile(Profile(profile_id=name, name=name, last_started_at=started_at))
    for name in ('Open', 'Asks'):
        show_running(state, make_session(tmp_path, store.get_profile(name), [SitePage('https://shop.example/')], headless=False))
    run = AiRun(task_id='t1', profile_id='Asks', profile_name='Asks', model='m', status=RunStatus.ASKING)
    run.entries.append(RunEntry(kind=EntryKind.QUESTION, text='Which size?'))
    state.ai.run_by_id[run.run_id] = run
    state.manager.determine_state('Failed').changed_at = utc_now()
    state.problem_by_profile['Failed'] = 'The browser did not start'
    page = ProfilesPage(state=state, open_proxies=print, connect_script=print, open_run=print, open_logins=print)
    async with user_simulation(page.render) as user:
        await user.open('/')

        def list_names() -> list[str]:
            page.refresh()

            return [row['name'] for row in page.table.rows]

        with user:
            assert list_names() == ['Asks', 'Open', 'Failed', 'Recent', 'Old']
            assert page.filters.count_label_by_value['problems'].text == '2'
            page._take_pointer(is_over=True)
            run.status = RunStatus.RUNNING
            state.problem_by_profile.clear()
            store.update_profile(profile_id='Old', changes={'last_started_at': utc_now()})
            assert list_names() == ['Asks', 'Open', 'Failed', 'Recent', 'Old']
            # Другой отбор это другой список, старый порядок ему ни к чему.
            page._set_filter('running')
            assert list_names() == ['Asks', 'Open']
            page._set_filter('all')
            page._take_pointer(is_over=False)
            assert list_names() == ['Asks', 'Open', 'Old', 'Recent', 'Failed']


async def test_taken_page_is_given_back_from_row(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Забранная страница ждёт человека: профиль в отборе «Needs you», и «Give back» в строке возвращает её нейросети."""
    state = GuiState(ProfileManager(tmp_path))
    state.manager.store.save_profile(Profile(profile_id='p1', name='Shop'))
    run = AiRun(task_id='t1', profile_id='p1', profile_name='Shop', model='m', status=RunStatus.RUNNING, is_page_taken=True)
    state.ai.run_by_id[run.run_id] = run
    given: list[str] = []

    async def give_back(profile_id: str, text: str):
        given.append(profile_id)

    monkeypatch.setattr(state.ai.drivers, 'give_back', give_back)
    page = ProfilesPage(state=state, open_proxies=print, connect_script=print, open_run=print, open_logins=print)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page._set_filter('problems')
            assert [(row['state_text'], row['action']) for row in page.table.rows] == [('Waits for you', 'give_back')]
            await page._handle_row_event('give_back', SimpleNamespace(args={'profile_id': 'p1'}))
    assert given == ['p1']


async def test_row_says_who_drives(tmp_path: Path):
    """Человек взял управление, пока модель думает: строка тут же говорит «You drive» и попадает в «Needs you», после ухода «Waits for you»."""
    state = GuiState(ProfileManager(tmp_path))
    state.ai.save_task(AiTask(task_id='t1', name='Compare prices', prompt='Find the price'))
    state.manager.store.save_profile(Profile(profile_id='p1', name='Shop'))
    run = AiRun(task_id='t1', profile_id='p1', profile_name='Shop', model='m', status=RunStatus.RUNNING)
    state.ai.run_by_id[run.run_id] = run
    page = ProfilesPage(state=state, open_proxies=print, connect_script=print, open_run=print, open_logins=print)

    def read_row() -> tuple[str, str, str, int]:
        page._refresh_runs()
        [row] = page.table.rows

        return row['state_text'], row['state_note'], row['action'], page._needs_person(state.manager.store.get_profile('p1'))

    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            assert read_row() == ('AI task', 'Compare prices', 'watch', False)
            run.is_page_taken = True
            state.ai.drivers.driver_by_profile['p1'] = SimpleNamespace()
            assert read_row() == ('You drive', 'Compare prices', 'give_back', True)
            state.ai.drivers.driver_by_profile.clear()
            assert read_row() == ('Waits for you', 'You took control', 'give_back', True)
            run.is_page_taken = False
            assert read_row() == ('AI task', 'Compare prices', 'watch', False)


async def test_last_run_opens_from_row(tmp_path: Path):
    """Щелчок по «Success · Compare prices» открывает последнюю законченную задачу профиля, а не первую."""
    state = GuiState(ProfileManager(tmp_path))
    state.ai.save_task(AiTask(task_id='t1', name='Compare prices', prompt='Find the price'))
    state.manager.store.save_profile(Profile(profile_id='p1', name='Shop', last_started_at=utc_now() - timedelta(hours=3)))
    for hours, verdict in ((2, Verdict.FAILED), (1, Verdict.SUCCESS)):
        ended_at = utc_now() - timedelta(hours=hours)
        run = AiRun(
            run_id=f'r{hours}', task_id='t1', profile_id='p1', profile_name='Shop', model='m', status=RunStatus.DONE, verdict=verdict, created_at=ended_at,
            entries=[RunEntry(kind=EntryKind.RESULT, text='749', created_at=ended_at)],
        )
        state.ai.run_by_id[run.run_id] = run
    opened: list[AiRun] = []
    page = ProfilesPage(state=state, open_proxies=print, connect_script=print, open_run=opened.append, open_logins=print)
    async with user_simulation(page.render) as user:
        await user.open('/')
        assert page.table.rows[0]['state_note'] == 'Success · Compare prices'
        with user:
            await page._handle_row_event('open_run', SimpleNamespace(args={'profile_id': 'p1'}))
    assert [run.run_id for run in opened] == ['r1']


@needs_posix
@pytest.mark.parametrize(
    ('system', 'offered_names'),
    [
        ('mac', {'Mac', 'Windows'}),
        ('mac with old ABS', set()),
        ('linux', {'Own Chrome'}),
        ('linux with old Chrome', set()),
    ],
)
async def test_headless_start_is_for_hidden_browsers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    host_mac: Callable,
    host_linux: Callable,
    system: str,
    offered_names: set[str],
):
    """Без окна запускается только браузер, который это скрывает: остальные выбранные остаются закрытыми, и сказано почему."""
    host_mac(abs_version='159.0.8154.110-1' if system != 'mac' else '159.0.8154.113-1')
    if 'linux' in system:
        host_linux((135, 0, 7049, 42) if 'old' in system else (159, 0, 8154, 110))
    state = GuiState(ProfileManager(tmp_path))
    for name, fields in {
        'Mac': {'browser': BrowserKind.ABS},
        'Windows': {'browser': BrowserKind.ABS, 'fingerprint_platform': 'windows'},
        'Own Chrome': {'browser': BrowserKind.CHROME},
        'No fingerprint': {'browser': BrowserKind.ABS, 'fingerprint_config': {'seed': 0}},
    }.items():
        state.manager.store.save_profile(Profile(name=name, **fields))
    starts: list[tuple[set[str], HeadlessMode]] = []
    toasts: list[str] = []

    async def start_many(profile_ids: list[str], headless: HeadlessMode = False):
        starts.append(({state.manager.store.get_profile(profile_id).name for profile_id in profile_ids}, headless))

    page = ProfilesPage(state=state, open_proxies=lambda: None, connect_script=lambda profile_id: None, open_run=print, open_logins=print)
    monkeypatch.setattr(page.starter, 'start_many', start_many)
    monkeypatch.setattr(Toast, 'show', toasts.append)
    async with user_simulation(page.render) as user:
        await user.open('/')
        assert {row['name'] for row in page.table.rows if row['can_start_headless']} == offered_names
        page.table.selected = page.table.rows
        page.show_bulk_bar()
        assert page.headless_item.visible is bool(offered_names)
        if offered_names:
            await page._start_headless(page.list_selected_ids())
            assert starts == [(offered_names, True)]
            assert toasts == [WINDOW_NEEDED_TEXT.format(count=4 - len(offered_names))]


async def test_rows_of_all_pages_are_selected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Профилей больше, чем на одной странице таблицы: одна кнопка выбирает всех, кого показывает поиск."""
    monkeypatch.setattr('antidetect.gui.table_page.TABLE_PAGE_SIZE', 2)
    manager = ProfileManager(tmp_path)
    for index in range(5):
        manager.store.save_profile(Profile(name=f'Shop {index}', tags=['new'] if index < 3 else []))
    page = ProfilesPage(state=GuiState(manager), open_proxies=lambda: None, connect_script=lambda profile_id: None, open_run=print, open_logins=print)
    async with user_simulation(page.render) as user:
        await user.open('/')
        page.table.selected = page.table.rows[:2]
        page.show_bulk_bar()
        assert (page.all_button.visible, page.all_button.text) == (True, 'Select all 5')
        page.search_input.set_value('new')
        page.select_all()
        names = {manager.store.get_profile(profile_id).name for profile_id in page.list_selected_ids()}
        assert (names, page.all_button.visible) == ({'Shop 0', 'Shop 1', 'Shop 2'}, False)


@pytest.mark.parametrize(
    ('names', 'is_shown'),
    [
        (['Shop 0'], True),
        (['Shop 1'], False),
        (['Shop 0', 'Shop 1'], True),
    ],
)
async def test_delete_names_what_it_breaks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    names: list[str],
    is_shown: bool,
):
    """
    Вопрос перед удалением называет открытый браузер и задачу по расписанию. Ломать нечего — профиль
    сразу в корзине, без вопроса.
    """
    state = GuiState(ProfileManager(tmp_path))
    for index in range(2):
        state.manager.store.save_profile(Profile(profile_id=f'p{index}', name=f'Shop {index}'))
    monkeypatch.setattr(state.manager, 'is_open', lambda profile_id: profile_id == 'p0')
    for prompt, plan in (('Daily check', StartPlan(week_days=[0])), ('By hand', StartPlan())):
        task = AiTask(prompt=prompt, profile_ids=['p0'], plan=plan)
        state.ai.task_by_id[task.task_id] = task
    page = ProfilesPage(state=state, open_proxies=lambda: None, connect_script=lambda profile_id: None, open_run=print, open_logins=print)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            await page.confirm_delete([state.manager.store.find_profile(name).profile_id for name in names])
        if not is_shown:
            assert not state.manager.store.find_profile('Shop 1')
            assert [trashed.name for trashed in state.manager.trash.list_profiles()] == ['Shop 1']
            return

        text = page._generate_delete_text(profile_ids=[state.manager.store.find_profile(name).profile_id for name in names], is_question_due=False)
        await user.should_see(text)
    assert ' close' in text
    assert '“Daily check”' in text
    assert 'can come back from there for 30 days' in text
    assert 'By hand' not in text


@pytest.mark.parametrize(('names', 'status', 'text'), [
    (['Shop 0'], RunStatus.ASKING, 'Unfinished AI tasks stop in it: “Buy milk”. The profile goes to the trash.'),
    (['Shop 0', 'Shop 1'], RunStatus.WAITING, 'Unfinished AI tasks stop in them: “Buy milk”. The profiles go to the trash.'),
    (['Shop 1'], RunStatus.ASKING, ''),
    (['Shop 0'], RunStatus.STOPPED, ''),
])
def test_delete_names_unfinished_task(tmp_path: Path, names: list[str], status: RunStatus, text: str):
    """Задача в профиле работает, ждёт очереди или ответа: вопрос называет её, даже когда браузер закрыт."""
    state = GuiState(ProfileManager(tmp_path))
    for index in range(2):
        state.manager.store.save_profile(Profile(profile_id=f'p{index}', name=f'Shop {index}'))
    for prompt in ('Buy milk', 'Other task'):
        state.ai.save_task(AiTask(task_id=prompt, prompt=prompt, profile_ids=['p0', 'p1']))
    for run_id in ('r1', 'r2'):
        run = AiRun(run_id=run_id, task_id='Buy milk', profile_id='p0', profile_name='Shop 0', model='m', status=status)
        state.ai.run_by_id[run_id] = run
    page = ProfilesPage(state=state, open_proxies=print, connect_script=print, open_run=print, open_logins=print)
    profile_ids = [state.manager.store.get_profile(name).profile_id for name in names]
    question = page._generate_delete_text(profile_ids=profile_ids, is_question_due=False)
    assert question.startswith(text) if text else not question


@pytest.mark.parametrize(('names', 'text'), [
    (['One-time 1'], 'One-time 1 vanishes with everything in it.'),
    (
        ['One-time 1', 'Shop'],
        'The profiles go to the trash. They can come back from there for 30 days, with their cookies and '
        'logins. One-time 1 does not go there: it vanishes with everything in it.',
    ),
    (['Shop'], ''),
])
async def test_delete_warns_about_one_time(tmp_path: Path, names: list[str], text: str):
    """Одноразовый профиль в корзину не попадает: вопрос говорит это и не обещает вернуть."""
    state = GuiState(ProfileManager(tmp_path))
    state.manager.store.save_profile(Profile(name='One-time 1', throwaway=True))
    state.manager.store.save_profile(Profile(name='Shop'))
    page = ProfilesPage(state=state, open_proxies=print, connect_script=print, open_run=print, open_logins=print)
    profile_ids = [state.manager.store.get_profile(name).profile_id for name in names]
    assert page._generate_delete_text(profile_ids=profile_ids, is_question_due=False) == text


async def test_delete_many_asks_and_comes_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Пять профилей удаляются после вопроса с числом, Undo возвращает их все."""
    undos: list[Callable] = []
    monkeypatch.setattr(Toast, 'show_undo', lambda text, on_undo: undos.append(on_undo))
    manager = ProfileManager(tmp_path)
    profiles = [manager.store.save_profile(Profile(name=f'Shop {index}')) for index in range(5)]
    page = ProfilesPage(state=GuiState(manager), open_proxies=print, connect_script=print, open_run=print, open_logins=print)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            await page.confirm_delete([profile.profile_id for profile in profiles])
        await user.should_see('Delete 5 profiles?')
        assert len(manager.store.profile_by_id) == 5
        user.find(kind=ui.button, content='Delete').click()
        await wait_until(lambda: undos, 'Профили не удалены')
        assert manager.store.profile_by_id == {}
        with user:
            await undos[0]()
    assert {profile.name for profile in manager.store.list_profiles()} == {profile.name for profile in profiles}


async def test_clone_tries_own_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Копия профиля на адресе с id получает в окне свой id, и его сразу пробуют."""
    tried_ids: list[str] = []
    monkeypatch.setattr(ProxyActions, 'try_sessions', lambda actions, profile_ids, client: tried_ids.extend(profile_ids))
    manager = ProfileManager(tmp_path)
    url = 'http://bob-session-mine1234:secret@proxy.example:8080'
    entry = manager.store.add_proxies([ProxyParser().parse(url)], tags=[])[0]
    source = manager.store.save_profile(Profile(name='Shop', proxy_id=entry.proxy_id))
    page = ProfilesPage(state=GuiState(manager), open_proxies=lambda: None, connect_script=lambda profile_id: None, open_run=print, open_logins=print)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page._clone_profile(source.profile_id)
    clone = manager.store.find_profile('Shop 2')
    assert tried_ids == [clone.profile_id]
    logins = [manager.sticky.determine_login(profile).proxy for profile in (source, clone)]
    assert logins[0].username == 'bob-session-mine1234' != logins[1].username


@pytest.mark.parametrize(
    ('kind', 'toast'),
    [
        (FamilyKind.SESSION, r'Shop 1: New IP 203\.0\.113\.\d+ \(DE\)\.'),
        (FamilyKind.PORTS, r'Shop 1: New IP 203\.0\.113\.\d+ \(DE\)\.'),
        (FamilyKind.ROTATION, r'New exit IP 203\.0\.113\.\d+\.'),
        (FamilyKind.SINGLE, r'The app cannot change the IP of .+: add the link that changes it.+'),
    ],
)
async def test_new_ip_in_row(
    tmp_path: Path,
    provider: ProviderProxy,
    monkeypatch: pytest.MonkeyPatch,
    kind: FamilyKind,
    toast: str,
):
    """«New IP» в строке профиля меняет адрес у прокси любого вида, а где не может, говорит, чего не хватает."""
    toasts: list[str] = []
    monkeypatch.setattr(Toast, 'show', toasts.append)
    monkeypatch.setattr(Toast, 'error', toasts.append)
    provider.session_pattern = r'-s-([a-z0-9]+):secret$'
    families = make_families(tmp_path)
    entry = await make_parent(families, provider, kind)
    profile = add_children(families, entry, count=1)[0]
    page = ProfilesPage(
        state=GuiState(families.manager),
        open_proxies=lambda: None,
        connect_script=lambda profile_id: None,
        open_run=print,
        open_logins=print,
    )
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            await page._handle_row_event('renew_ip', SimpleNamespace(args={'profile_id': profile.profile_id}))
    assert len(toasts) == 1
    assert re.fullmatch(toast, toasts[0])


async def test_new_ip_replaces_pasted_id(tmp_path: Path, provider: ProviderProxy, monkeypatch: pytest.MonkeyPatch):
    """Id сессии пришёл во вставленном логине: «New IP» в строке меняет его у профиля, прокси остаётся прежним."""
    toasts: list[str] = []
    monkeypatch.setattr(Toast, 'show', toasts.append)
    provider.session_pattern = r'-session-([a-z0-9]+):secret$'
    families = make_families(tmp_path)
    entry = add_parent(families, f'http://bob-session-mine1234:secret@127.0.0.1:{provider.port}')
    profile = add_children(families, entry, count=1)[0]
    page = ProfilesPage(
        state=GuiState(families.manager),
        open_proxies=lambda: None,
        connect_script=lambda profile_id: None,
        open_run=print,
        open_logins=print,
    )
    await page._handle_row_event('renew_ip', SimpleNamespace(args={'profile_id': profile.profile_id}))
    saved = families.store.get_profile(profile.profile_id)
    assert saved.proxy_id == entry.proxy_id
    assert 'mine1234' not in families.manager.determine_proxy(saved)[0].username
    assert families.store.get_proxy(entry.proxy_id).url == entry.url
    assert [text.split(' New IP ')[0] for text in toasts] == ['Shop 1:']


@pytest.mark.parametrize(('selector', 'text', 'title', 'is_stopped'), [
    ('.cell-button', 'Berlin', 'Change proxy', True),
    ('', 'more_vert', 'Copy the address…', True),
    ('', 'Check…', '', True),
    ('', 'more_vert', 'More actions', False),
    ('', 'Start', '', False),
])
def test_second_click_opens_nothing_twice(selector: str, text: str, title: str, is_stopped: bool):
    """Двойной щелчок по месту или прокси в строке открывал окно дважды: второе мигало поверх первого."""
    script = DOUBLE_CLICK_SCRIPT.replace('<script>', '').replace('</script>', '')
    button = json.dumps({'innerText': text, 'title': title})
    assert run_node(f"""
        const stopped = [];
        let press = null;
        const document = {{ addEventListener: (name, handler) => {{ press = handler; }} }};
        {script}
        const button = {{ ...{button}, matches: (selectors) => selectors.split(', ').includes({json.dumps(selector)}) }};
        for (const detail of [1, 2]) press({{
          detail,
          target: {{ closest: () => button }},
          preventDefault() {{}},
          stopImmediatePropagation() {{ stopped.push(detail); }},
        }});
        console.log(JSON.stringify(stopped));
    """) == ([2] if is_stopped else [])


@pytest.mark.parametrize(('selected', 'last', 'clicked', 'added', 'shift', 'keys'), [
    ('', '', 'c', True, False, 'c'),
    ('', '', 'c', True, True, 'c'),
    ('b', 'b', 'e', True, True, 'cde'),
    ('e', 'e', 'b', True, True, 'bcd'),
    ('b', 'b', 'e', True, False, 'e'),
    ('abcde', 'e', 'b', False, True, 'bcde'),
    # Выделение уже снято кнопкой «Clear»: тянуть его не от чего.
    ('', 'b', 'e', True, True, 'e'),
    # Последней отмеченной строки поиск не показывает.
    ('z', 'z', 'c', True, True, 'c'),
])
def test_shift_click_takes_rows_between(selected: str, last: str, clicked: str, added: bool, shift: bool, keys: str):
    """Галочка с Shift отмечает и снимает всё от прошлой до этой в том порядке, какой на экране."""
    [handler] = re.findall(r'@update:model-value="(.+?)"\n', PICK_ROWS_HANDLERS, re.DOTALL)
    [change] = run_node(f"""
        const changes = [];
        const $parent = {{
          rowKey: 'profile_id',
          filteredSortedRows: [...'abcde'].map((key) => ({{ profile_id: key }})),
          isRowSelected: (key) => {json.dumps(selected)}.includes(key),
          $el: {{ dataset: {{ lastPicked: {json.dumps(last)} }} }},
          $emit: (name, change) => changes.push({{ name, ...change, last: $parent.$el.dataset.lastPicked }}),
        }};
        const props = {{ key: {json.dumps(clicked)} }};
        ({handler})({json.dumps(added)}, {{ shiftKey: {json.dumps(shift)} }});
        console.log(JSON.stringify(changes));
    """)
    assert change == {
        'name': 'selection',
        'added': added,
        'keys': list(keys),
        'rows': [{'profile_id': key} for key in keys],
        'last': clicked,
    }


@pytest.mark.parametrize(('place', 'picked_text', 'is_menu'), [
    ('td', False, True),
    ('td', True, False),
    ('input', False, False),
    ('outside', False, False),
])
def test_right_click_opens_menu_of_row(place: str, picked_text: bool, is_menu: bool):
    """Правая кнопка открывает меню «⋮», а на выделенном тексте, в поле и вне строк остаётся меню системы."""
    script = ROW_MENU_SCRIPT.replace('<script>', '').replace('</script>', '')
    assert run_node(f"""
        const done = [];
        const handlers = {{}};
        const [innerWidth, innerHeight] = [800, 600];
        const menu = {{
          offsetWidth: 200, offsetHeight: 300,
          classList: {{ add: () => {{}} }}, style: {{ setProperty: (name, value) => done.push(value) }},
        }};
        const document = {{
          addEventListener: (name, handler) => {{ handlers[name] = handler; }},
          querySelectorAll: () => [menu],
        }};
        const getSelection = () => ({{
          isCollapsed: !{json.dumps(picked_text)}, containsNode: () => true, empty: () => {{}},
        }});
        const requestAnimationFrame = (step) => step();
        {script}
        const row = {{ querySelector: () => ({{ click: () => done.push('menu') }}) }};
        const target = {{ closest: (selectors) => {{
          if (selectors.startsWith('.ledger')) return {json.dumps(place)} === 'outside' ? null : row;
          return {json.dumps(place)} === 'input' ? {{}} : null;
        }} }};
        handlers.mousedown({{ target }});
        handlers.contextmenu({{ target, clientX: 700, clientY: 100, preventDefault: () => done.push('own') }});
        console.log(JSON.stringify(done));
    """) == (['own', 'menu', '592px', '100px'] if is_menu else [])


@pytest.mark.parametrize(('place', 'picked', 'presses', 'is_opened'), [
    ('empty', '', [1], True),
    ('text', '', [1], True),
    ('text', 'word', [1, 2], False),
    ('empty', 'word', [1], False),
    ('tool', '', [1], False),
    ('actions', '', [1], False),
    ('checkbox', '', [1], False),
])
def test_click_on_row_opens_profile(place: str, picked: str, presses: list[int], is_opened: bool):
    """Профиль открывает щелчок по всей строке: не по кнопкам, не рядом с галочкой и не тот, которым выделяют слово."""
    assert run_node(f"""
        const opened = [];
        const window = {{}};
        const emit = (row) => opened.push(row.profile_id);
        const getSelection = () => ({{ isCollapsed: !{json.dumps(picked)} }});
        const cell = {{
          matches: () => {json.dumps(place)} === 'actions',
          querySelector: () => {json.dumps(place)} === 'checkbox' ? {{}} : null,
        }};
        const target = {{
          childNodes: {json.dumps(place)} === 'text' ? [{{ nodeType: 3, data: 'Berlin' }}] : [],
          closest: (selectors) => selectors === 'td' ? cell : {json.dumps(place)} === 'tool' ? {{}} : null,
        }};
        const click = {ROW_CLICK_HANDLER};
        for (const detail of {json.dumps(presses)}) click({{ target, detail }}, {{ profile_id: 'p1' }});
        setTimeout(() => console.log(JSON.stringify(opened)), 300);
    """) == (['p1'] if is_opened else [])


async def test_failed_list_shows_only_them(tmp_path: Path):
    """«Show» после запуска пачки показывает только тех, кто не запустился, в адрес этот список не попадает."""
    manager = ProfileManager(tmp_path)
    profiles = [manager.store.save_profile(Profile(name=f'Shop {index}')) for index in range(3)]
    opened: list[bool] = []
    page = ProfilesPage(
        state=GuiState(manager),
        open_proxies=lambda: None,
        connect_script=lambda profile_id: None,
        open_run=print,
        open_logins=print,
        open_profiles=lambda: opened.append(True),
    )
    async with user_simulation(page.render) as user:
        await user.open('/')
        page.search_input.set_value('nothing')
        with user:
            page.show_failed([profiles[1].profile_id])
        assert ([row['name'] for row in page.table.rows], opened) == (['Shop 1'], [True])
        await user.should_see('1 profile did not start.')
        assert page.read_place()['shown_filter'] == 'all'
        with user:
            page.clear_filters()
        assert (len(page.table.rows), page.failed_bar.visible) == (3, False)


@pytest.mark.parametrize('shown_filter', ['all', 'problems'])
async def test_check_again_is_for_problems(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shown_filter: str):
    """«Check again» стоит в строке только на отборе «Needs you» и проверяет прокси этого профиля."""
    manager = ProfileManager(tmp_path)
    [entry] = manager.store.add_proxies([ProxyParser().parse('203.0.113.7:8080')], tags=[])
    failed = ProxyCheck(is_ok=False, error='timeout')
    manager.store.save_proxy_check(proxy_id=entry.proxy_id, check=failed)
    profile = manager.store.save_profile(Profile(name='Shop', proxy_id=entry.proxy_id))
    checked: list[str] = []

    async def check(self: ProxyActions, proxy_id: str):
        checked.append(proxy_id)

    monkeypatch.setattr(ProxyActions, 'check', check)
    page = ProfilesPage(state=GuiState(manager), open_proxies=lambda: None, connect_script=lambda profile_id: None, open_run=print, open_logins=print)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page._set_filter(shown_filter)
            [row] = page.table.rows
            assert (row['is_repair_offered'], row['is_check_offered']) == (True, shown_filter == 'problems')
            await page._handle_row_event('check_proxy', SimpleNamespace(args={'profile_id': profile.profile_id}))
    assert checked == [entry.proxy_id]
