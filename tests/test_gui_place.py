import asyncio
import json
import re
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit
from uuid import uuid4

import pytest
from nicegui import Client, ui
from nicegui.testing import user_simulation

from antidetect.ai.structures import AiRun, AiTask, EntryKind, RunEntry, RunStatus, Verdict
from antidetect.gui.app import GuiServer, GuiShell, PageTimers
from antidetect.gui.constants import (
    CONNECTION_LOST_SCRIPT,
    LANGUAGE_TITLE_BY_CODE,
    PAGE_CLOSED_SCRIPT,
    QUASAR_LANGUAGE_BY_CODE,
    START_CSS_BY_THEME,
)
from antidetect.gui.editor import ProfileEditor
from antidetect.gui.language import LANGUAGE
from antidetect.gui.state import GuiState
from antidetect.manager import ProfileManager
from antidetect.structures import GuiTheme, Profile, ProxyEntry
from tests.conftest import wait_until
from tests.test_driver import run_node

# Слова, которых нет в других языках окна: «no», «to» и «for» есть в испанском и португальском.
ENGLISH_WORDS = re.compile(r'\b(the|of|and|with|this|from|have|your|does|not)\b', re.IGNORECASE)


@pytest.fixture
def state(tmp_path: Path) -> GuiState:
    """Приложение с профилями, прокси, двумя задачами, у первой два прогона, и списком."""
    state = GuiState(ProfileManager(tmp_path / 'data'))
    store = state.manager.store
    store.take_proxies([
        ProxyEntry(proxy_id=f'x{index}', url=f'socks5://203.0.113.{index}:1080')
        for index in (1, 2)
    ])
    for index in (1, 2, 3):
        profile = Profile(profile_id=f'p{index}', name=f'Shop {index}', tags=['work'] if index < 3 else [], proxy_id='x1')
        store.save_profile(profile)
    state.ai.save_task(AiTask(task_id='t1', prompt='Buy bread', uses_new_profiles=False, profile_ids=['p1', 'p2']))
    state.ai.save_task(AiTask(task_id='t2', prompt='Buy milk', uses_new_profiles=False, profile_ids=['p3']))
    for number, verdict in ((1, Verdict.SUCCESS), (2, Verdict.FAILED)):
        state.ai._save_run(AiRun(
            run_id=f'r{number}',
            task_id='t1',
            profile_id=f'p{number}',
            profile_name=f'Shop {number}',
            batch_id='b1',
            model='cheap',
            status=RunStatus.DONE,
            verdict=verdict,
            entries=[RunEntry(kind=EntryKind.PERSON, text='Buy bread')],
        ))
    state.ai.lists.save(list_name='emails', lines=['ann@mail.example'])

    return state


@pytest.fixture
def shells(state: GuiState) -> list[GuiShell]:
    """Окна, которые открыла страница, последнее после каждой загрузки в конце."""
    return []


def render_shell(state: GuiState, shells: list[GuiShell]):
    """Новое окно на каждую загрузку страницы, как в приложении."""
    shells.append(GuiShell(state=state, api_port=8188, api_token=None))
    shells[-1].render()


def read_address(address: str) -> dict[str, str]:
    """Место из адреса: './?page=tasks&tab=lists' -> {'page': 'tasks', 'tab': 'lists'}."""
    return dict(parse_qsl(urlsplit(address).query))


def list_shown_texts(client: Client) -> set[str]:
    """Всё, что человек читает на странице: надписи, подсказки полей, заголовки таблиц."""
    shown: set[str] = set()
    for element in client.elements.values():
        shown.add(str(getattr(element, 'text', '')))
        for name in ('label', 'placeholder', 'aria-label', 'prefix', 'suffix', 'title'):
            shown.add(str(element.props.get(name, '')))
        shown |= {column['label'] for column in element.props.get('columns', [])}

    return shown


@pytest.mark.parametrize('code', [code for code in LANGUAGE.title_by_code if code != 'en'])
async def test_pages_speak_language(
    state: GuiState,
    shells: list[GuiShell],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    code: str,
):
    """Страницы открываются на каждом языке, и английских слов программы на них нет."""
    monkeypatch.setattr(LANGUAGE, 'catalog', LANGUAGE.load(code))
    translations = {text for text in LANGUAGE.catalog.text_by_english.values() if isinstance(text, str)}
    async with user_simulation(lambda: render_shell(state, shells)) as user:
        for address in (
            '/',
            '/?profile_id=p2',
            '/?page=proxies&expanded_ids=x1',
            '/?page=tasks',
            '/?page=tasks&task_id=t1&batch_id=b1',
            '/?page=tasks&task_id=t1&batch_id=b1&run_id=r1',
            '/?page=tasks&task_id=t1&batch_id=b1&view=form',
            '/?page=tasks&tab=results',
            '/?page=tasks&tab=lists&list_name=emails',
            '/?page=tasks&tab=experience',
            '/?page=settings',
            '/?page=logs',
        ):
            await user.open(address)
            assert not {
                text
                for text in list_shown_texts(user.client)
                if ENGLISH_WORDS.search(text) or LANGUAGE.catalog.text_by_english.get(text, text) != text
                if text not in translations and str(tmp_path) not in text
            }, address


@pytest.mark.parametrize(('chosen', 'accepted', 'code'), [
    ('', 'ru-RU,ru;q=0.9', 'ru'),
    ('', 'it', 'en'),
    ('', 'ko-KR,ko;q=0.9', 'ko'),
    ('zh-CN', 'ru-RU,ru;q=0.9', 'zh-CN'),
    ('eo', 'ru-RU,ru;q=0.9', 'ru'),
    ('ru', '', 'ru'),
])
async def test_window_picks_language(
    state: GuiState,
    monkeypatch: pytest.MonkeyPatch,
    chosen: str,
    accepted: str,
    code: str,
):
    """Язык из настроек важнее языка браузера, у страницы и у самого Quasar он один."""
    monkeypatch.setattr(LANGUAGE, 'catalog', LANGUAGE.load('en'))
    monkeypatch.setattr(LANGUAGE, 'title_by_code', LANGUAGE_TITLE_BY_CODE)
    state.manager.store.update_settings({'language': chosen})
    server = GuiServer(state.manager)
    async with user_simulation(server._render_index) as user:
        user.http_client.headers['accept-language'] = accepted
        await user.open('/')
        assert LANGUAGE.catalog.code == code
        assert user.client.page.language == QUASAR_LANGUAGE_BY_CODE.get(code, code)


async def test_request_without_language_changes_nothing(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Проверка «curl /» не говорит языка: открытые вкладки остаются на своём."""
    monkeypatch.setattr(LANGUAGE, 'catalog', LANGUAGE.load('ru'))
    server = GuiServer(state.manager)
    async with user_simulation(server._render_index) as user:
        assert 'accept-language' not in user.http_client.headers
        await user.open('/')
        assert LANGUAGE.catalog.code == 'ru'


async def test_language_is_picked_in_settings(state: GuiState, shells: list[GuiShell]):
    """Выбор в настройках сохраняется и загружает заново каждую открытую вкладку."""
    async with user_simulation(lambda: render_shell(state, shells)) as user:
        await user.open('/?page=settings')
        scripts: list[str] = []
        user.client.run_javascript = scripts.append
        [select] = [found for found in user.find(kind=ui.select).elements if 'zh-CN' in found.options]
        select.set_value('zh-CN')
        assert state.manager.store.settings.language == 'zh-CN'
        assert scripts == ['location.reload()']


@pytest.mark.parametrize('address', [
    '/',
    '/?search=shop&tags=work&sort_by=-last_started',
    '/?profile_id=p2',
    '/?page=proxies&search=203&shown_filter=unused&sort_by=address&expanded_ids=x1',
    '/?page=proxies&profile_id=p3',
    '/?page=tasks',
    '/?page=tasks&task_id=t1&batch_id=b1&shown_filter=failed',
    '/?page=tasks&task_id=t1&batch_id=b1&run_id=r1&view=details',
    '/?page=tasks&task_id=t1&batch_id=b1&view=form',
    '/?page=tasks&task_id=t1&batch_id=b1&view=repeat',
    '/?page=tasks&task_id=t2&view=form',
    '/?page=tasks&tab=results&task_id=t1&search=shop&shown_filter=success&sort_by=profile',
    '/?page=tasks&tab=lists&list_name=emails',
    '/?page=tasks&tab=experience',
    '/?page=settings',
    '/?page=logs&token=t0ken',
])
async def test_page_loads_where_it_was(state: GuiState, shells: list[GuiShell], tmp_path: Path, address: str):
    """Страница загрузилась заново: место то же, и открытие места ничего не меняет в папке данных."""
    content_by_path = {path: path.read_bytes() for path in tmp_path.rglob('*') if path.is_file()}
    async with user_simulation(lambda: render_shell(state, shells)) as user:
        await user.open(address)
        [shell] = shells
        place = read_address(address)
        assert shell.panels.value == place.get('page', 'profiles')
        with user:
            assert read_address(shell._read_address()) == place
    assert {path: path.read_bytes() for path in tmp_path.rglob('*') if path.is_file()} == content_by_path


@pytest.mark.parametrize(('address', 'opened'), [
    ('/?page=nothing&profile_id=gone&tags=gone', '/'),
    ('/?shown_filter=nothing&table_page=two', '/'),
    ('/?shown_filter=failed', '/'),
    ('/?table_page=99', '/'),
    ('/?page=proxies&expanded_ids=gone,,x1&profile_id=gone', '/?page=proxies&expanded_ids=x1'),
    ('/?page=tasks&tab=nothing', '/?page=tasks'),
    ('/?page=tasks&task_id=gone&run_id=gone', '/?page=tasks'),
    ('/?page=tasks&task_id=t1&batch_id=gone&run_id=gone', '/?page=tasks&task_id=t1&batch_id=b1'),
    ('/?page=tasks&task_id=t2&view=repeat', '/?page=tasks&task_id=t2&view=form'),
    ('/?page=tasks&run_id=r1&view=nothing', '/?page=tasks&task_id=t1&batch_id=b1&run_id=r1'),
    ('/?page=tasks&tab=results&task_id=gone&shown_filter=nothing&table_page=99', '/?page=tasks&tab=results'),
    ('/?page=tasks&tab=lists&list_name=gone', '/?page=tasks&tab=lists'),
])
async def test_page_opens_without_lost_place(state: GuiState, shells: list[GuiShell], address: str, opened: str):
    """Задачу, список или профиль за это время удалили, адрес правили руками: открывается то, что ещё есть."""
    async with user_simulation(lambda: render_shell(state, shells)) as user:
        await user.open(address)
        with user:
            assert read_address(shells[0]._read_address()) == read_address(opened)


async def test_address_follows_page(state: GuiState, shells: list[GuiShell], monkeypatch: pytest.MonkeyPatch):
    """Адрес вкладки меняется один раз на остановке человека: Chrome кладёт в историю каждый новый адрес."""
    addresses: list[str] = []
    monkeypatch.setattr(ui.navigate.history, 'replace', addresses.append)
    async with user_simulation(lambda: render_shell(state, shells)) as user:
        await user.open('/')
        with user:
            shells[0]._open_page('tasks')
            shells[0]._show_state()
            shells[0].tasks_page.open_tab('results')
            shells[0]._show_state()
            assert addresses == []
            shells[0]._show_state()
            shells[0]._show_state()
    assert addresses == ['./?page=tasks&tab=results']


async def test_long_place_leaves_only_page(state: GuiState, shells: list[GuiShell]):
    """Поиск на 9000 букв: такой длинный адрес сервер может не взять, вкладка не открылась бы."""
    async with user_simulation(lambda: render_shell(state, shells)) as user:
        await user.open('/?page=proxies')
        with user:
            shells[0].proxies_page.search_input.set_value('x' * 9000)
            assert shells[0]._read_address() == './?page=proxies'


@pytest.mark.parametrize(('address', 'page', 'table_page', 'has_buttons'), [
    ('/?table_page=2', 'profiles', 2, True),
    ('/?page=proxies', 'proxies', 1, False),
])
async def test_table_opens_on_its_page(
    state: GuiState,
    shells: list[GuiShell],
    monkeypatch: pytest.MonkeyPatch,
    address: str,
    page: str,
    table_page: int,
    has_buttons: bool,
):
    """Вторая страница длинной таблицы открывается снова, а под короткой кнопки страниц не мелькают."""
    monkeypatch.setattr('antidetect.gui.table_page.TABLE_PAGE_SIZE', 2)
    async with user_simulation(lambda: render_shell(state, shells)) as user:
        await user.open(address)
        table = shells[0].view_by_page[page].table
        assert table.pagination.get('page', 1) == table_page
        assert ('hide-pagination' not in table.props) is has_buttons


def find_editor(shell: GuiShell) -> ProfileEditor:
    """Панель профиля на странице Profiles."""
    return shell.view_by_page['profiles'].editor


async def test_new_profile_comes_back(state: GuiState, shells: list[GuiShell]):
    """Незаконченный новый профиль после загрузки страницы открыт с тем, что набрали, а закрытый забыт."""
    async with user_simulation(lambda: render_shell(state, shells)) as user:
        await user.open('/')
        user.find(kind=ui.button, content='New profile').click()
        with user:
            find_editor(shells[0]).form.name = 'My shop'
            find_editor(shells[0])._refresh()
            address = shells[0]._read_address()
        await user.open(address.removeprefix('.'))
        assert find_editor(shells[1]).form.name == 'My shop'
        with user:
            find_editor(shells[1])._finish()
            assert shells[1]._read_address() == './'
    assert state.draft_by_profile == {}
    assert [profile.name for profile in state.manager.store.list_profiles()] == ['Shop 1', 'Shop 2', 'Shop 3']


async def connect_again(client: Client):
    """Браузер вернулся к странице, которая у него открыта."""
    await client.handle_handshake(
        socket_id=f'test-{uuid4()}',
        tab_id=client.tab_id or str(uuid4()),
        old_tab_id=None,
        document_id=str(uuid4()),
        next_message_id=None,
    )


async def test_silent_page_rests(state: GuiState):
    """Окно свернули надолго: страница на сервере ничего не считает, а с возвратом браузера идёт дальше."""
    ticks: list[int] = []

    def render():
        PageTimers().silence_s = 0.1
        ui.timer(0.02, lambda: ticks.append(1))

    async with user_simulation(render) as user:
        client = await user.open('/')
        await wait_until(lambda: ticks, 'Таймер не пошёл')
        [socket_id] = client._socket_to_document_id
        client.handle_disconnect(socket_id)
        await asyncio.sleep(0.3)
        count = len(ticks)
        await asyncio.sleep(0.3)
        assert len(ticks) == count
        await connect_again(client)
        await wait_until(lambda: len(ticks) > count, 'Таймер не пошёл дальше')


async def test_page_of_short_break_goes_on(state: GuiState):
    """Связь пропала на миг: таймеры страницы не останавливались."""
    ticks: list[int] = []

    def render():
        PageTimers().silence_s = 0.2
        ui.timer(0.02, lambda: ticks.append(1))

    async with user_simulation(render) as user:
        client = await user.open('/')
        [socket_id] = client._socket_to_document_id
        client.handle_disconnect(socket_id)
        await connect_again(client)
        await asyncio.sleep(0.4)
        count = len(ticks)
        await wait_until(lambda: len(ticks) > count, 'Таймер стоит при открытой странице')


async def test_closed_tab_is_forgotten(state: GuiState, shells: list[GuiShell]):
    """Вкладку закрыли: её страница уходит с сервера сразу, а набранное в форме задачи сохранено."""
    async with user_simulation(lambda: render_shell(state, shells)) as user:
        client = await user.open('/?page=tasks&view=new')
        shells[0].tasks_page.form.task.prompt = 'Buy a cup'
        [listener] = [
            listener
            for listener in client.layout._event_listeners.values()
            if listener.type == 'page_closed'
        ]
        client.handle_event({'id': client.layout.id, 'listener_id': listener.id, 'args': []})
        assert client.id not in Client.instances
    assert 'Buy a cup' in [task.prompt for task in state.ai.list_tasks()]


@pytest.mark.parametrize(('is_kept', 'events'), [(False, ['page_closed']), (True, [])])
def test_browser_tells_of_closed_page(is_kept: bool, events: list[str]):
    """Страница, которую Chrome держит в памяти для кнопки «Назад», ещё вернётся: о ней сервер не узнаёт."""
    script = PAGE_CLOSED_SCRIPT.replace('<script>', '').replace('</script>', '')
    assert run_node(f"""
        const events = [], handlers = {{}};
        const addEventListener = (name, handler) => {{ handlers[name] = handler; }};
        const emitEvent = (name) => events.push(name);
        {script}
        handlers.pagehide({{ persisted: {json.dumps(is_kept)} }});
        console.log(JSON.stringify(events));
    """) == events


@pytest.mark.parametrize(('silence_ms', 'is_shown'), [(1000, False), (6000, True)])
def test_lost_connection_is_told_later(silence_ms: int, is_shown: bool):
    """
    После сна связь возвращается за секунду: «Connection lost» не мигает, а через 5 секунд без связи видно.

    Часы и страница поддельные: таймер срабатывает, когда прошло его время.
    """
    script = CONNECTION_LOST_SCRIPT.replace('<script>', '').replace('</script>', '')
    assert run_node(f"""
        const classes = new Set(), timers = new Map(), shown = [];
        let now = 0, observe = null;
        const popup = {{
          ariaHidden: 'true',
          classList: {{ add: (name) => classes.add(name), remove: (name) => classes.delete(name) }},
        }};
        const document = {{ getElementById: () => popup }};
        const addEventListener = (name, handler) => handler();
        class MutationObserver {{
          constructor(handler) {{ observe = handler; }}
          observe() {{}}
        }}
        const setTimeout = (handler, delay) => {{ timers.set(timers.size + 1, [now + delay, handler]); return timers.size; }};
        const clearTimeout = (number) => timers.delete(number);
        const wait = (ms) => {{
          now += ms;
          for (const [number, [at, handler]] of [...timers]) if (at <= now) {{ timers.delete(number); handler(); }}
        }};
        {script}
        popup.ariaHidden = 'false';
        observe();
        wait({silence_ms});
        shown.push(classes.has('shown'));
        popup.ariaHidden = 'true';
        observe();
        wait(60000);
        shown.push(classes.has('shown'));
        console.log(JSON.stringify(shown));
    """) == [is_shown, False]


async def test_menu_counts_running(state: GuiState, shells: list[GuiShell], monkeypatch: pytest.MonkeyPatch):
    """Рядом с «Профилями» стоит одно число: слово на длинном языке его обрезало, оно в подсказке."""
    monkeypatch.setattr(LANGUAGE, 'catalog', LANGUAGE.load('ru'))
    running_ids = {'p1', 'p3'}
    monkeypatch.setattr(state.manager, 'is_running', running_ids.__contains__)
    async with user_simulation(lambda: render_shell(state, shells)) as user:
        await user.open('/')
        with user:
            shells[-1]._show_state()
            label = shells[-1].running_label
            assert (label.text, label.props['title']) == ('2', 'Работает: 2')
            running_ids.clear()
            shells[-1]._show_state()
            assert label.text == ''


@pytest.mark.parametrize(('statuses', 'count', 'title', 'color'), [
    ([], '', '', None),
    ([RunStatus.RUNNING] * 2 + [RunStatus.DONE, RunStatus.WAITING], '2', '2 running', 'run'),
    ([RunStatus.RUNNING] * 3 + [RunStatus.ASKING], '1', '3 running · What waits for you: 1', 'warn'),
    ([RunStatus.ASKING], '1', 'What waits for you: 1', 'warn'),
])
async def test_menu_counts_runs_of_ai(
    state: GuiState,
    shells: list[GuiShell],
    statuses: list[RunStatus],
    count: str,
    title: str,
    color: str | None,
):
    """У «AI automation» видно, сколько прогонов ждёт человека, оранжевым, а когда никто не ждёт, сколько идёт."""
    for number, status in enumerate(statuses):
        state.ai._save_run(AiRun(
            run_id=f'busy{number}',
            task_id='t1',
            profile_id='p1',
            profile_name='ann',
            model='cheap',
            status=status,
            entries=[RunEntry(kind=EntryKind.PERSON, text='Buy bread')],
        ))
    async with user_simulation(lambda: render_shell(state, shells)) as user:
        await user.open('/')
        with user:
            shells[-1]._show_state()
            label = shells[-1].tasks_label
            assert (label.text, label.props.get('title', '')) == (count, title)
            assert {'run', 'warn'} & set(label.classes) == ({color} if color else set())


@pytest.mark.parametrize('theme', list(GuiTheme))
async def test_page_is_dark_from_first_frame(state: GuiState, shells: list[GuiShell], theme: GuiTheme):
    """Цвет страницы стоит в её разметке: класс темы приходит со скриптами Quasar, и тёмная вспыхивала белым."""
    state.manager.store.settings.theme = theme
    async with user_simulation(lambda: render_shell(state, shells)) as user:
        response = await user.http_client.get('/')
    has_dark_css = START_CSS_BY_THEME[GuiTheme.DARK] in response.text
    assert has_dark_css is (theme is not GuiTheme.LIGHT)
    assert ('@media (prefers-color-scheme: dark) { body' in response.text) is (theme is GuiTheme.SYSTEM)


async def test_menu_goes_back_to_list(state: GuiState, shells: list[GuiShell]):
    """Профиль открыт поверх списка: «Profiles» в меню возвращает список, из него и из адреса страница профиля ушла."""
    async with user_simulation(lambda: render_shell(state, shells)) as user:
        await user.open('/?profile_id=p2')
        [shell] = shells
        editor = shell.view_by_page['profiles'].editor
        assert editor.opened_id == 'p2'
        with user:
            assert read_address(shell._read_address())['profile_id'] == 'p2'
            shell._press_page('profiles')
            assert editor.opened_id == ''
            assert 'profile_id' not in read_address(shell._read_address())
