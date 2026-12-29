"""Строка команд: поиск, недавние, действия над профилем, клавиши."""
import json
from pathlib import Path

import pytest
from nicegui import ui
from nicegui.testing import User, user_simulation

from antidetect.ai.structures import AiTask
from antidetect.gui.app import GuiShell
from antidetect.gui.constants import PALETTE_SCRIPT, RECENT_COMMANDS_FILE
from antidetect.gui.palette_search import CommandSearch, RecentCommands
from antidetect.gui.state import GuiState
from antidetect.gui.structures import Command
from antidetect.manager import ProfileManager
from antidetect.structures import GuiTheme, Profile
from tests.test_driver import run_node
from tests.test_gui_wall import SitePage, show_running
from tests.test_manager import make_session

COMMANDS = [
    Command(key='new', title='New profile', icon='', words='new profile create'),
    Command(key='start', title='Start Shop DE', icon='', words='start open run shoes', is_main=True),
    Command(key='edit', title='Settings of Shop DE', icon='', words='settings edit shoes'),
    Command(key='dark', title='Тёмная тема', icon='', words='Dark theme colors'),
    Command(key='proxies', title='Proxies', icon='', words='Proxies page'),
]


@pytest.fixture
def shell(tmp_path: Path) -> GuiShell:
    """Окно с двумя профилями, задачей и прокси."""
    state = GuiState(ProfileManager(tmp_path / 'data'))
    store = state.manager.store
    store.save_profile(Profile(profile_id='shop0001', name='Shop DE', tags=['shoes']))
    store.save_profile(Profile(profile_id='mail0001', name='Mail Anna'))
    store.add_proxies(proxies=[store.parser.parse('socks5://user:secret@203.0.113.7:1080')], tags=['office'])
    state.ai.save_task(AiTask(task_id='t1', prompt='Collect prices'))

    return GuiShell(state=state, api_port=8188, api_token=None)


@pytest.mark.parametrize(
    ('query', 'keys'),
    [
        ('start shop', ['start']),
        ('shop', ['start', 'edit']),
        ('shoes set', ['edit']),
        # Буквы пропущены или перепутаны слова.
        ('strt shp', ['start']),
        ('de shop start', ['start']),
        # Окно на другом языке: английское слово тоже находит.
        ('dark', ['dark']),
        ('тёмн', ['dark']),
        ('prox', ['proxies']),
        ('zebra', []),
        # Из двух букв ничего не угадывается.
        ('sp', []),
    ],
)
def test_search_forgives(query: str, keys: list[str]):
    """Находятся все слова запроса в любом порядке, лучшее сверху."""
    assert [command.key for command in CommandSearch(commands=COMMANDS, recent_keys=[]).find(query)] == keys


def test_recent_go_first(tmp_path: Path):
    """Недавнее выше равного, список живёт между запусками, сломанный файл не мешает."""
    recent = RecentCommands(tmp_path)
    for key in ('new', 'edit', 'gone', 'edit'):
        recent.add(key)
    recent = RecentCommands(tmp_path)
    assert recent.keys == ['edit', 'gone', 'new']
    search = CommandSearch(commands=COMMANDS, recent_keys=recent.keys)
    assert [command.key for command in search.list_recent()] == ['edit', 'new']
    assert [command.key for command in search.find('shop')] == ['edit', 'start']
    (tmp_path / RECENT_COMMANDS_FILE).write_text('{', encoding='utf-8')
    assert RecentCommands(tmp_path).keys == []


async def type_query(user: User, shell: GuiShell, query: str):
    """Открыть строку команд и набрать запрос."""
    with user:
        shell.palette.toggle()
    [field] = [element for element in shell.palette.dialog.descendants() if isinstance(element, ui.input)]
    with user:
        field.set_value(query)


async def test_palette_runs_commands(shell: GuiShell):
    """Стрелка и Enter выполняют выбранное: раздел, прокси в таблице, задача, тема, панель профиля."""
    async with user_simulation(shell.render) as user:
        await user.open('/')
        await type_query(user, shell, '203.0.113.7')
        await user.should_not_see('secret')
        with user:
            await shell.palette._run_chosen()
        assert (shell.panels.value, shell.proxies_page.search) == ('proxies', 'socks5://user@203.0.113.7:1080')
        await type_query(user, shell, 'collect')
        with user:
            await shell.palette._run_chosen()
        assert (shell.panels.value, shell.tasks_page.task_id) == ('tasks', 't1')
        await type_query(user, shell, 'theme')
        with user:
            shell.palette._mark_chosen(1)
            await shell.palette._run_chosen()
        assert shell.store.settings.theme is GuiTheme.LIGHT
        await type_query(user, shell, 'settings mail')
        with user:
            await shell.palette._run_chosen()
        assert shell.panels.value == 'profiles'
        await user.should_see('What sites see')
        assert not shell.palette.dialog.value
    assert RecentCommands(shell.store.data_path).keys[0] == 'edit:mail0001'


async def test_actions_follow_state(shell: GuiShell, tmp_path: Path):
    """Закрытый профиль запускают, у запущенного показывают окно, останавливают его и берут адрес для скрипта."""
    profile = shell.store.get_profile('shop0001')
    async with user_simulation(shell.render) as user:
        await user.open('/')
        await type_query(user, shell, 'shop')
        assert [command.title for command in shell.palette.found] == ['Start Shop DE', 'Settings of Shop DE', 'Warm up Shop DE']
        with user:
            shell.palette.toggle()
        session = make_session(tmp_path, profile, pages=[SitePage('https://shop.example/')], headless=False)
        session.plan = session.plan._replace(cdp=True)
        session.cdp_url = 'ws://127.0.0.1:9222/devtools/browser/1'
        show_running(shell.state, session)
        await type_query(user, shell, 'shop')
        assert {command.key.partition(':')[0] for command in shell.palette.found} == {'open', 'stop', 'edit', 'warm-up', 'cdp'}
        assert shell.palette.found[0].title == 'Show Shop DE'


def press_keys(script: str) -> dict:
    """Что дошло до приложения и до поля, когда человек нажимает клавиши до и после появления поля."""
    body = PALETTE_SCRIPT.replace('<script>', '').replace('</script>', '')

    return run_node(f"""
        const handlers = {{keydown: [], focusin: []}};
        const sent = [], passed = [];
        let palette = null, dialog = null, row = null;
        globalThis.window = {{addEventListener: (name, handler) => handlers[name].push(handler)}};
        Object.defineProperty(globalThis, 'navigator', {{value: {{platform: 'MacIntel'}}, configurable: true}});
        globalThis.document = {{
          addEventListener: (name, handler) => handlers[name].push(handler),
          querySelector: (selector) => ({{'.palette': palette, '.q-dialog': dialog}}[selector] ?? row),
        }};
        const timers = [];
        globalThis.setTimeout = (run) => timers.push(run) - 1;
        globalThis.clearTimeout = (timer) => {{ if (timer !== null) timers[timer] = () => {{}}; }};
        globalThis.emitEvent = (name) => sent.push(name);
        {body}
        const press = (key, options = {{}}) => {{
          let isStopped = false;
          const event = {{key, code: `Key${{key.toUpperCase()}}`, target: {{matches: () => palette !== null}}, preventDefault() {{ isStopped = true; }},
                          stopImmediatePropagation() {{}}, ...options}};
          handlers.keydown.forEach((handler) => handler(event));
          if (!isStopped) passed.push(key);
        }};
        const field = {{value: '', matches: () => true, dispatchEvent: () => {{}}}};
        const show = () => {{ palette = {{}}; handlers.focusin.forEach((handler) => handler({{target: field}})); }};
        {script}
        console.log(JSON.stringify({{sent, passed, value: field.value}}));
    """)


@pytest.mark.parametrize(
    ('script', 'answer'),
    [
        # Быстрая рука: буквы до появления поля не теряются и не открывают новый профиль клавишей «n».
        (
            "press('k', {metaKey: true}); press('n'); press('e'); show(); press('w');",
            {'sent': ['toggle_palette'], 'passed': ['w'], 'value': 'ne'},
        ),
        # Строку открыли второй раз за две секунды: время первого раза не стирает новые буквы.
        (
            "press('k', {metaKey: true}); show(); palette = null; press('k', {metaKey: true}); press('n'); timers[0](); press('e'); show();",
            {'sent': ['toggle_palette'] * 2, 'passed': [], 'value': 'ne'},
        ),
        # Адрес для скрипта копирует сама страница, пока идёт нажатие.
        ("show(); row = {click: () => sent.push('copied')}; press('Enter');", {'sent': ['copied'], 'passed': ['Enter'], 'value': ''}),
        ("press('n'); press('k');", {'sent': [], 'passed': ['n', 'k'], 'value': ''}),
        # Ctrl+K на Mac стирает хвост строки, чужой диалог остаётся главным.
        ("press('k', {ctrlKey: true});", {'sent': [], 'passed': ['k'], 'value': ''}),
        ("dialog = {}; press('k', {metaKey: true}); press('n');", {'sent': [], 'passed': ['n'], 'value': ''}),
        ("press('k', {metaKey: true}); show(); press('k', {metaKey: true}); press('n');", {'sent': ['toggle_palette'] * 2, 'passed': ['n'], 'value': ''}),
    ],
)
def test_keys_open_palette(script: str, answer: dict):
    """Клавиши строки команд в окне."""
    assert press_keys(script) == json.loads(json.dumps(answer))
