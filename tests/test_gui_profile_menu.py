"""Меню строки профиля: частое на виду, остальное в двух подменю, всё есть и в строке команд."""
import json
import re
from pathlib import Path

import pytest
from nicegui.testing import user_simulation

from antidetect.gui.app import GuiShell
from antidetect.gui.constants import SHORTCUTS_SCRIPT
from antidetect.gui.slots import PROFILE_ACTIONS_SLOT
from antidetect.gui.state import GuiState
from antidetect.manager import ProfileManager
from antidetect.structures import BrowserKind, Profile
from tests.test_driver import run_node
from tests.test_gui_wall import SitePage, show_running
from tests.test_manager import make_session

# Новый пункт добавляют сюда и в список команд: в меню он легко теряется.
ITEMS_BY_MENU = {
    '': ['stop', 'restart', 'edit', 'proxy', 'renew_ip', 'warm_up', 'cookies', 'logins', 'check', 'delete'],
    'Copy': ['clone', 'template', 'export', 'proxy_url', 'cdp_path'],
    'More': ['start_headless', 'connect', 'history', 'visits', 'fingerprint', 'reset'],
}
# Копирует сама страница, событие до приложения не доходит.
COPIED_CELLS = {'proxy_url': 'copy-proxy', 'cdp_path': 'cdp'}


def read_menu() -> dict[str, list[str]]:
    """Пункты меню и подменю в том порядке, в каком их видит человек."""
    [menu] = re.findall(r'<q-menu auto-close anchor="center left".*</q-menu>', PROFILE_ACTIONS_SLOT, re.DOTALL)
    items_by_menu: dict[str, list[str]] = {'': []}
    title = ''
    for submenu, item, cell, end in re.findall(
        r'@click\.stop>\s*<q-item-section>\[\[(\w+)]]|\$emit\(\'(\w+)\'|:data-copy="props\.row\.(\w+)"|(</q-menu>)', menu,
    ):
        if submenu or end:
            title = submenu
        else:
            items_by_menu.setdefault(title, []).append(item or cell)

    return items_by_menu


def test_menu_is_short_and_whole():
    """Ни один пункт не потерян, удаление последнее, постоянных пунктов на виду не больше семи и два подменю."""
    items_by_menu = read_menu()
    assert items_by_menu == ITEMS_BY_MENU
    assert items_by_menu[''][-1] == 'delete'
    # Перезапуск появляется, только когда строка сама об этом просит, Stop, когда на его месте другая кнопка.
    assert len(set(items_by_menu['']) - {'stop', 'restart', 'delete'}) == 7


async def test_menu_is_in_palette(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Каждый пункт меню окно слышит, и он же есть в строке команд: у закрытого профиля или у запущенного."""
    state = GuiState(ProfileManager(tmp_path / 'data'))
    store = state.manager.store
    store.add_proxies(proxies=[store.parser.parse('socks5://user:secret@203.0.113.7:1080')], tags=[])
    [entry] = store.list_proxies()
    profile = store.save_profile(Profile(name='Shop', proxy_id=entry.proxy_id, browser=BrowserKind.ABS))
    monkeypatch.setattr(store, 'has_saved_data', lambda profile: True)
    shell = GuiShell(state=state, api_port=8188, api_token=None)
    async with user_simulation(shell.render) as user:
        await user.open('/')
        page = shell.palette.list_commands.__self__.profiles_page
        monkeypatch.setattr(page, 'can_start_headless', lambda profile: True)
        commands = shell.palette.list_commands()
        session = make_session(tmp_path, profile, pages=[SitePage('https://shop.example/')], headless=True)
        session.cdp_url = 'ws://127.0.0.1:9222/devtools/browser/1'
        show_running(state, session)
        commands += shell.palette.list_commands()
        heard = {listener.type for listener in page.table._event_listeners.values()}
    items = {item for items in read_menu().values() for item in items}
    assert items - set(COPIED_CELLS) <= heard
    keys = {command.key.split(':')[0] for command in commands if command.key.endswith(f':{profile.profile_id}')}
    assert {COPIED_CELLS.get(item, item) for item in items} <= keys
    [copied] = {command.copied_text for command in commands if command.key.startswith('copy-proxy:')}
    assert copied == 'socks5://user:secret@203.0.113.7:1080'


@pytest.mark.parametrize(('code', 'place', 'pressed'), [
    ('ArrowRight', '.submenu-item', ['item']),
    ('ArrowRight', '.q-item', []),
    # Стрелка влево закрывает подменю тем же пунктом, которым его открыли.
    ('ArrowLeft', '.submenu', ['opened']),
    ('ArrowLeft', '.q-menu', []),
])
def test_arrows_open_and_close_submenu(code: str, place: str, pressed: list[str]):
    """Стрелки вправо и влево открывают и закрывают подменю, на обычных пунктах ничего не делают."""
    script = SHORTCUTS_SCRIPT.replace('<script>', '').replace('</script>', '')
    assert run_node(f"""
        const pressed = [], handlers = {{click: [], keydown: []}};
        const document = {{
          addEventListener: (name, handler) => handlers[name].push(handler), querySelector: () => null, querySelectorAll: () => [],
        }};
        {script}
        const opened = {{click: () => pressed.push('opened')}};
        handlers.click.forEach((handler) => handler({{target: {{closest: () => opened}}}}));
        const target = {{
          matches: (selector) => selector === {json.dumps(place)}, click: () => pressed.push('item'),
          closest: (selector) => selector === {json.dumps(place)} ? {{querySelectorAll: () => []}} : null,
        }};
        handlers.keydown.forEach((handler) => handler({{code: {json.dumps(code)}, target, preventDefault() {{}}}}));
        console.log(JSON.stringify(pressed));
    """) == pressed


@pytest.mark.parametrize(('focus_place', 'pressed'), [('', ['back']), ('input, textarea', ['blur']), ('.screen', [])])
def test_escape_leaves_page(focus_place: str, pressed: list[str]):
    """Esc возвращает к списку, из поля сначала выводит, а в живом экране принадлежит сайту."""
    script = SHORTCUTS_SCRIPT.replace('<script>', '').replace('</script>', '')
    assert run_node(f"""
        const pressed = [], handlers = {{click: [], keydown: []}};
        const back = {{offsetParent: {{}}, click: () => pressed.push('back')}};
        const document = {{
          addEventListener: (name, handler) => handlers[name].push(handler), querySelector: () => null,
          querySelectorAll: (selector) => selector === '.page-back' ? [{{offsetParent: null}}, back] : [],
        }};
        {script}
        const target = {{
          matches: (selector) => selector === {json.dumps(focus_place)}, closest: (selector) => selector === {json.dumps(focus_place)} ? {{}} : null,
          blur: () => pressed.push('blur'),
        }};
        handlers.keydown.forEach((handler) => handler({{code: 'Escape', target, preventDefault() {{}}}}));
        console.log(JSON.stringify(pressed));
    """) == pressed


def test_slash_finds_search_of_open_page():
    """Прежние страницы остаются в окне скрытыми: «/» ставит курсор в поиск той, что на экране."""
    script = SHORTCUTS_SCRIPT.replace('<script>', '').replace('</script>', '')
    assert run_node(f"""
        const focused = [], handlers = {{click: [], keydown: []}};
        const fields = [null, {{}}].map((place, index) => ({{offsetParent: place, focus: () => focused.push(index)}}));
        const document = {{
          addEventListener: (name, handler) => handlers[name].push(handler), querySelector: () => null,
          querySelectorAll: (selector) => selector === '.search input' ? fields : [],
        }};
        {script}
        const target = {{matches: () => false, closest: () => null}};
        handlers.keydown.forEach((handler) => handler({{code: 'Slash', target, preventDefault() {{}}}}));
        console.log(JSON.stringify(focused));
    """) == [1]


@pytest.mark.parametrize(('shown', 'pressed'), [([True, False], ['0']), ([False, True], ['1']), ([False, False], [])])
def test_shortcut_n_presses_visible_button(shown: list[bool], pressed: list[str]):
    """На пустой странице кнопка шапки скрыта: клавиша N нажимает ту, что на экране."""
    script = SHORTCUTS_SCRIPT.replace('<script>', '').replace('</script>', '')
    assert run_node(f"""
        const pressed = [], handlers = {{click: [], keydown: []}};
        const buttons = {json.dumps(shown)}.map((isShown, index) => ({{offsetParent: isShown ? {{}} : null, click: () => pressed.push(`${{index}}`)}}));
        const document = {{
          addEventListener: (name, handler) => handlers[name].push(handler), querySelector: () => null,
          querySelectorAll: (selector) => selector === '.page-main-action' ? buttons : [],
        }};
        {script}
        const target = {{matches: () => false, closest: () => null}};
        handlers.keydown.forEach((handler) => handler({{code: 'KeyN', target, preventDefault() {{}}}}));
        console.log(JSON.stringify(pressed));
    """) == pressed
