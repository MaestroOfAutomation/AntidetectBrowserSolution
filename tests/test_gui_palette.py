"""Строка команд: поиск, недавние, действия над профилем, клавиши."""
import json
from pathlib import Path
from time import monotonic
from unittest.mock import AsyncMock

import pytest
from nicegui import ElementFilter, ui
from nicegui.testing import User, user_simulation

from antidetect.ai.structures import AiTask
from antidetect.gui.app import GuiShell
from antidetect.gui.constants import (
    DEVELOPER_PARTS,
    PALETTE_SCRIPT,
    PALETTE_WORDS,
    RECENT_COMMANDS_FILE,
)
from antidetect.gui.language import LANGUAGE
from antidetect.gui.launch import ProfileStarter
from antidetect.gui.palette_search import CommandSearch, RecentCommands
from antidetect.gui.profiles import ProfilesPage
from antidetect.gui.state import GuiState
from antidetect.gui.structures import Command
from antidetect.manager import ProfileManager
from antidetect.structures import GuiTheme, Profile, SiteLogin, TwoFactorKey
from tests.conftest import wait_until
from tests.test_driver import run_node
from tests.test_extensions import MANIFEST, make_folder
from tests.test_gui_cookies import press_button
from tests.test_gui_wall import SitePage, show_running
from tests.test_manager import make_session

COMMANDS = [
    Command(key='new', title='New profile', icon='', words='new profile create'),
    Command(key='start', title='Start Shop DE', icon='', words='start open run shoes', bonus=0.5),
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


@pytest.mark.parametrize(('query', 'title'), [
    ('İçe aktar', 'Profilleri içe aktar'),
    ('ISINMA', 'Isınma planı'),
    ('ISINMA', 'Yeni ısınma'),
    ('configuracion', 'Configuración de la tienda'),
    ('Configuración', 'Configuracion'),
    ('dang nhap', 'Đăng nhập'),
    ('еще', 'Ещё профиль'),
    ('설정', '설정'),
])
def test_search_forgives_accents(query: str, title: str):
    """Большая турецкая «İ» и слова без надстрочных знаков находят то же, что и точное написание."""
    commands = [Command(key='found', title=title, icon='', words='')]
    assert CommandSearch(commands=commands, recent_keys=[]).find(query)


def test_exact_title_goes_first():
    """«settings» это прежде всего страница Settings, даже если недавно переносили настройки на другой компьютер."""
    commands = [
        Command(key='move', title='Move settings, proxies and tasks', icon='', words='', bonus=1.2),
        Command(key='page', title='Settings', icon='', words='', bonus=1.3),
    ]
    found = CommandSearch(commands=commands, recent_keys=['move']).find('Settings')
    assert [command.key for command in found] == ['page', 'move']


def test_whole_word_beats_part_of_title():
    """«порт» это слово раздела про API, а в «Импорте» только середина слова, даже если строка важнее."""
    commands = [
        Command(key='import', title='Импорт профилей', icon='', words='импорт', bonus=1.2),
        Command(key='export', title='Сохранить список', icon='', words='экспорт', bonus=1.3),
        Command(key='api', title='Скрипты и API', icon='', words='скрипты токен порт'),
    ]
    found = CommandSearch(commands=commands, recent_keys=[]).find('порт')
    assert [command.key for command in found] == ['api', 'export', 'import']


JOINED_COMMANDS = [
    Command(key='import', title='导入环境', icon='', words='导入 添加 账号 表格'),
    Command(key='cookies', title='Shop 的 Cookies', icon='', words='导入 导出 登录状态'),
    Command(key='shop-2', title='启动 店铺2', icon='', words='启动 打开'),
    Command(key='shop-12', title='启动 店铺12', icon='', words='启动 打开'),
    Command(key='delete', title='プロファイルを削除', icon='', words='削除 消去 表'),
    Command(key='korean', title='창 정렬', icon='', words='창 정렬'),
]


@pytest.mark.parametrize(('query', 'keys'), [
    ('导入环境', ['import']),
    # Слова стоят в списке порознь или в другом порядке.
    ('添加账号', ['import']),
    ('环境导入', ['import']),
    ('导入cookie', ['cookies']),
    ('启动店铺2', ['shop-2']),
    ('店铺2', ['shop-2', 'shop-12']),
    ('プロファイルの削除', ['delete']),
    ('表を消去', ['delete']),
    # Часть слова незнакома: не находится и целое.
    ('导入熊猫', []),
    ('熊猫饭店', []),
    # В корейском между словами пробел, без него слово другое.
    ('정렬창', []),
])
def test_search_takes_joined_words_apart(query: str, keys: list[str]):
    """По-китайски и по-японски пробелов нет: запрос разбирается на куски из названия и слов команды."""
    found = CommandSearch(commands=JOINED_COMMANDS, recent_keys=[]).find(query)
    assert [command.key for command in found] == keys


@pytest.mark.parametrize(('query', 'note'), [('全部停止', '没有运行中的环境'), ('停止', '没有运行中的环境'), ('熊猫', '')])
def test_note_fits_joined_query(query: str, note: str):
    """Причина, почему ничего не нашлось, видна и на слитный запрос."""
    commands = [Command(key='', title='没有运行中的环境', icon='', words='停止 关闭', is_note=True)]
    assert CommandSearch(commands=commands, recent_keys=[]).find_note(query) == note


def test_number_is_whole_word():
    """Цифра из имени профиля сильнее той же цифры внутри другого слова: «2» и «2FA»."""
    commands = [
        Command(key='codes-1', title='2FA codes: Shop DE 1', icon='', words='', bonus=0.5),
        Command(key='codes-2', title='2FA codes: Shop DE 2', icon='', words=''),
        Command(key='edit-2', title='Settings of Shop DE 2', icon='', words=''),
    ]
    found = CommandSearch(commands=commands, recent_keys=[]).find('shop de 2')
    assert [command.key for command in found] == ['codes-2', 'edit-2', 'codes-1']


@pytest.mark.parametrize('query', ['a' * 17 + 'b', '新' * 23 + '旧', '新' * 5000])
def test_search_is_fast(query: str):
    """Длинное имя из одной буквы не заставляет поиск перебирать всё подряд."""
    commands = [Command(key='start', title=f'Start {"a" * 40} {"新" * 40}', icon='', words='')]
    started_at = monotonic()
    assert not CommandSearch(commands=commands, recent_keys=[]).find(query)
    assert monotonic() - started_at < 0.5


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


@pytest.mark.parametrize(
    ('query', 'title'),
    [
        ('import', 'Import profiles'),
        ('excel', 'Import profiles'),
        ('import automation', 'Import a task'),
        ('edit task', 'Edit the task Collect prices'),
        ('memory', 'Experience of Collect prices'),
        ('share task', 'Share the task Collect prices'),
        ('restore', 'Trash'),
        ('undo', 'Trash'),
        ('export', 'Move settings, proxies and tasks to another computer'),
        ('backup', 'Move settings, proxies and tasks to another computer'),
        ('help', 'Help'),
        ('support', 'Help'),
        ('proxy', 'Proxies'),
        ('schedule', 'Planned warm-ups'),
        ('language', 'Settings'),
        ('version', 'What is new'),
        ('exit', 'Quit'),
        ('delete', 'Delete Shop DE'),
        ('remove shop', 'Delete Shop DE'),
        ('rename shop', 'Settings of Shop DE'),
        ('duplicate mail', 'Clone Mail Anna'),
        ('playwright shop', 'Connect a script to Shop DE'),
        ('export mail', 'Export Mail Anna with its logins'),
        ('authenticator shop', 'Logins of Shop DE'),
        ('incognito', 'One-time profile'),
        ('temporary', 'One-time profile'),
        ('bookmarks', 'Shared bookmarks'),
        ('many profiles', 'Several new profiles'),
        ('template shop', 'Save Shop DE as a template'),
        ('codex', 'Use with your AI agent'),
        ('csv', 'Save the list as CSV'),
        ('add vpn', 'Add proxies'),
        ('vless', 'Add proxies'),
        ('vpn', 'Proxies'),
        ('own ip', 'Never open a profile with my own IP'),
        ('webhook', 'Messages about AI tasks'),
        ('5sim', 'Phone numbers'),
        ('openrouter', 'Connect an AI'),
        ('api', 'Scripts and API'),
        ('chromium', 'Browser of new profiles'),
        ('data folder', 'Folders'),
        ('recovery', 'Recovery password'),
        # Пароль чаще ищут от сайта, а не от хранилища.
        ('password', 'Add login'),
        ('ip', 'Proxies'),
        # Ничего похожего: вместо тупика справка.
        ('zebra', 'Help'),
    ],
)
async def test_palette_knows_usual_words(shell: GuiShell, query: str, title: str):
    """Находится по слову, которым это называет человек, а не только по заголовку."""
    async with user_simulation(shell.render) as user:
        await user.open('/')
        await type_query(user, shell, query)
        assert shell.palette.found[0].title == title


@pytest.mark.parametrize(('query', 'question'), [('delete', 'Delete Shop DE?'), ('delete mail', 'Delete Mail Anna?')])
async def test_unnamed_deletion_asks(shell: GuiShell, query: str, question: str):
    """«delete» и Enter не уносят первый попавшийся профиль: сначала вопрос. В недавние вопрос не попадает."""
    async with user_simulation(shell.render) as user:
        await user.open('/')
        await type_query(user, shell, query)
        with user:
            await shell.palette._run_chosen()
        await user.should_see(question)
        await user.should_see('The profile goes to the trash.')
        assert len(shell.store.list_profiles()) == 2
        assert not RecentCommands(shell.store.data_path).keys
        press_button(user, 'Delete')
        await wait_until(lambda: len(shell.store.list_profiles()) == 1, 'Профиль не удалён')
        assert f'Delete {shell.store.list_profiles()[0].name}?' != question


async def test_named_deletion_is_direct(shell: GuiShell):
    """С полным именем в строке профиль сразу в корзине, как из меню его строки."""
    async with user_simulation(shell.render) as user:
        await user.open('/')
        await type_query(user, shell, 'de shop delete')
        with user:
            await shell.palette._run_chosen()
        assert [profile.name for profile in shell.store.list_profiles()] == ['Mail Anna']


@pytest.mark.parametrize(
    ('query', 'question'),
    [
        ('stop de', 'Stop Shop DE?'),
        ('restart', 'Restart Shop DE?'),
        ('rotate', 'New IP for Shop DE?'),
    ],
)
async def test_unnamed_change_asks(
    shell: GuiShell, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, query: str, question: str,
):
    """Остановка, перезапуск и новый IP без имени в строке тоже спрашивают, с именем работают сразу."""
    session = make_session(tmp_path, shell.store.get_profile('shop0001'), pages=[SitePage('https://shop.example/')], headless=True)
    show_running(shell.state, session)
    done = AsyncMock()
    monkeypatch.setattr(ProfilesPage, 'run_action', done)
    monkeypatch.setattr(ProfileStarter, 'stop', done)
    [entry] = shell.store.list_proxies()
    shell.store.update_profile(profile_id='shop0001', changes={'proxy_id': entry.proxy_id})
    async with user_simulation(shell.render) as user:
        await user.open('/')
        await type_query(user, shell, query)
        with user:
            await shell.palette._run_chosen()
        await user.should_see(question)
        assert not done.await_count
        await type_query(user, shell, f'{query} Shop DE')
        with user:
            await shell.palette._run_chosen()
    done.assert_awaited_once()


async def test_stop_all_asks(shell: GuiShell, tmp_path: Path):
    """«stop» при двух запущенных предлагает остановить всех, но только после вопроса с именами."""
    for profile in shell.store.list_profiles():
        show_running(shell.state, make_session(tmp_path, profile, pages=[SitePage('https://shop.example/')], headless=True))
    async with user_simulation(shell.render) as user:
        await user.open('/')
        await type_query(user, shell, 'stop')
        with user:
            await shell.palette._run_chosen()
        await user.should_see('Stop all running profiles?')
        await user.should_see('Shop DE, Mail Anna')


@pytest.mark.parametrize('query', ['stop', 'close shop', 'restart shop', 'stop all'])
async def test_nothing_to_stop(shell: GuiShell, query: str):
    """Останавливать некого: строка так и говорит, а не «Nothing found»."""
    async with user_simulation(shell.render) as user:
        await user.open('/')
        await type_query(user, shell, query)
        await user.should_see('No profile is running')
        await user.should_not_see('Nothing found')
        assert not shell.palette.found


@pytest.mark.parametrize('query', ['arrange', 'tile windows'])
async def test_few_windows_to_arrange(shell: GuiShell, query: str):
    """Раскладывать нечего: строка говорит, чего не хватает."""
    async with user_simulation(shell.render) as user:
        await user.open('/')
        await type_query(user, shell, query)
        await user.should_see('Open the windows of two profiles to arrange them')
        await user.should_not_see('Nothing found')


async def test_palette_opens_extension(shell: GuiShell):
    """Своё расширение находится по имени и открывается на том, где оно грузится."""
    make_folder(shell.store.extensions_path / 'purse', MANIFEST | {'name': 'Coin Purse'})
    async with user_simulation(shell.render) as user:
        await user.open('/')
        await type_query(user, shell, 'purse')
        with user:
            await shell.palette._run_chosen()
        assert shell.panels.value == 'extensions'
        await user.should_see('Where Coin Purse loads')


@pytest.mark.parametrize(('query', 'name'), [
    ('own ip', 'own-ip'),
    ('chromium', 'browsers'),
    ('openrouter', 'ai'),
    ('5sim', 'phone-numbers'),
    ('webhook', 'webhook'),
    ('another computer proxies', 'config'),
    ('api', 'api'),
    ('files for agents', 'agent-files'),
    ('data folder', 'folders'),
    ('another binary', 'paths'),
])
async def test_palette_opens_setting(shell: GuiShell, monkeypatch: pytest.MonkeyPatch, query: str, name: str):
    """Настройка открывается на своём месте, а не вверху длинной страницы."""
    scripts: list[str] = []
    async with user_simulation(shell.render) as user:
        await user.open('/')
        await type_query(user, shell, query)
        monkeypatch.setattr(ui, 'run_javascript', scripts.append)
        with user:
            await shell.palette._run_chosen()
            places = [element for element in ElementFilter() if element.props.get('data-part') == name]
        assert shell.panels.value == 'settings'
        assert len(places) == 1
        assert [script for script in scripts if f'[data-part="{name}"]' in script]
        # Прокрутка к месту в свёрнутом разделе не видна: он раскрывается, остальные его не трогают.
        is_inside = shell.settings_page.developer_expansion in places[0].ancestors()
        assert shell.settings_page.developer_expansion.value is is_inside is (name in DEVELOPER_PARTS)


async def test_palette_knows_words_of_language(shell: GuiShell, monkeypatch: pytest.MonkeyPatch):
    """Окно на другом языке: ищут его словами, английские тоже работают."""
    monkeypatch.setitem(LANGUAGE.catalog.text_by_english, PALETTE_WORDS['delete'], 'удалить стереть')
    async with user_simulation(shell.render) as user:
        await user.open('/')
        for query in ('стереть shop', 'erase shop'):
            await type_query(user, shell, query)
            assert shell.palette.found[0].title == 'Delete Shop DE'
            with user:
                shell.palette.toggle()


async def test_actions_follow_state(shell: GuiShell, tmp_path: Path):
    """Закрытый профиль запускают, у запущенного показывают окно, останавливают его и берут адрес для скрипта."""
    profile = shell.store.get_profile('shop0001')
    async with user_simulation(shell.render) as user:
        await user.open('/')
        await type_query(user, shell, 'shop')
        titles = [command.title for command in shell.palette.found]
        assert titles[:3] == ['Start Shop DE', 'Settings of Shop DE', 'Warm up Shop DE']
        assert 'Restart Shop DE' not in {command.title for command in shell.palette.search.commands}
        with user:
            shell.palette.toggle()
        session = make_session(tmp_path, profile, pages=[SitePage('https://shop.example/')], headless=False)
        session.plan = session.plan._replace(cdp=True)
        session.cdp_url = 'ws://127.0.0.1:9222/devtools/browser/1'
        show_running(shell.state, session)
        await type_query(user, shell, 'shop')
        assert [command.title for command in shell.palette.found[:2]] == ['Show Shop DE', 'Stop Shop DE']
        titles = {command.title for command in shell.palette.search.commands}
        assert titles >= {'Restart Shop DE', 'Copy the CDP address of Shop DE', 'Stop all running profiles'}


async def test_palette_keeps_one_time_profile(shell: GuiShell):
    """«Keep» есть только у одноразового профиля."""
    async with user_simulation(shell.render) as user:
        await user.open('/')
        await type_query(user, shell, 'keep shop')
        assert 'Keep Shop DE' not in {command.title for command in shell.palette.search.commands}
        shell.store.update_profile(profile_id='shop0001', changes={'throwaway': True})
        with user:
            shell.palette.toggle()
        await type_query(user, shell, 'keep shop')
        assert shell.palette.found[0].title == 'Keep Shop DE'
        with user:
            await shell.palette._run_chosen()
        await wait_until(lambda: not shell.store.get_profile('shop0001').throwaway, 'Профиль не оставлен')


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


@pytest.mark.parametrize(('query', 'keys'), [
    ('code anna', ['code:anna']),
    ('2fa bank', ['code:anna']),
    ('sign in anna', ['sign-in:anna']),
    ('sign bob', ['sign-in:bob']),
    ('code bob', []),
    ('code mail', ['code:anna']),
])
async def test_palette_finds_codes(shell: GuiShell, query: str, keys: list[str]):
    """Код и вход находятся по логину, сайту и профилю, а код только у записи с ключом."""
    book = shell.state.manager.logins
    book.save_login(SiteLogin(
        login_id='anna', site='bank.example', login='anna', password='Kq7-violet',
        two_factor=TwoFactorKey(secret='JBSWY3DPEHPK3PXP'),
        profile_ids=['mail0001'],
    ))
    book.save_login(SiteLogin(login_id='bob', site='shop.example', login='bob'))
    async with user_simulation(shell.render) as user:
        await user.open('/')
        await type_query(user, shell, query)
        found = [command.key for command in shell.palette.found if command.key.startswith(('code:', 'sign-in:'))]
        assert found[:1] == keys
        if query == 'code anna':
            assert shell.palette.rows[0].props['data-code-login'] == 'anna'
            await shell.palette._run_chosen()
            assert shell.palette.dialog.value
        assert 'Kq7-violet' not in ' '.join(command.words + command.title for command in shell.palette.found)


@pytest.mark.parametrize(('query', 'text'), [
    ('add login', 'Or its QR code:'),
    ('import passwords', 'Import logins'),
    ('recovery', 'Set a recovery password'),
])
async def test_palette_opens_logins(shell: GuiShell, query: str, text: str):
    """Новый логин и импорт открываются прямо из строки команд, на своей странице."""
    async with user_simulation(shell.render) as user:
        await user.open('/')
        await type_query(user, shell, query)
        with user:
            await shell.palette._run_chosen()
        assert shell.panels.value == 'logins'
        await user.should_see(text)
