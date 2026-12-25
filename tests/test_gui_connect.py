"""Диалог Connect a script…: код как в examples/, свой адрес, подсказки по делу."""
import asyncio
from collections.abc import Callable
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest
from nicegui import ui
from nicegui.testing import user_simulation

from antidetect.ai.structures import AiTask
from antidetect.gui.app import GuiShell
from antidetect.gui.connect import ConnectDialog
from antidetect.gui.constants import (
    CDP_ADDRESS_HINT,
    CONNECT_STOP_TEXT,
    CONNECT_TOKEN_TEXT,
    EXAMPLE_BY_CLIENT,
    NO_WINDOW_TEXT,
)
from antidetect.gui.state import GuiState
from antidetect.gui.task_script import TaskScriptDialog
from antidetect.manager import ProfileManager
from antidetect.structures import BrowserKind, Profile
from tests.conftest import needs_posix

EXAMPLES_PATH = Path(__file__).parents[1] / 'examples'
FILE_BY_CLIENT = {
    'Playwright': 'python/connect_playwright.py',
    'Playwright for Node': 'node/connect_playwright.mjs',
    'Puppeteer': 'node/connect_puppeteer.mjs',
    'curl': 'bash/start_stop.sh',
}


@pytest.fixture
def state(tmp_path: Path) -> GuiState:
    """Состояние окна поверх пустой папки данных."""
    return GuiState(ProfileManager(tmp_path))


def generate_code(state: GuiState, client: str, is_headless: bool, host: str, profile_id: str) -> str:
    """Код, который диалог показал бы для профиля."""
    dialog = ConnectDialog(state=state, has_token=False)
    dialog.is_headless, dialog.host, dialog.profile_id = is_headless, host, profile_id

    return dialog._fill_example(EXAMPLE_BY_CLIENT[client].code)


@pytest.mark.parametrize('client', EXAMPLE_BY_CLIENT)
def test_script_is_the_example_file(state: GuiState, client: str):
    """Код в диалоге буква в букву файл из examples/."""
    text = (EXAMPLES_PATH / FILE_BY_CLIENT[client]).read_text(encoding='utf-8')
    code = generate_code(state, client=client, is_headless=True, host='127.0.0.1:8188', profile_id='shop-1')
    assert code == text


@pytest.mark.parametrize('client', EXAMPLE_BY_CLIENT)
def test_script_has_own_address(state: GuiState, client: str):
    """Адрес тот, по которому открыта панель, профиль свой, от примера ничего не осталось."""
    code = generate_code(state, client=client, is_headless=False, host='localhost:9000', profile_id='3f9a1c2e')
    address = 'http://localhost:9000/api/profiles/3f9a1c2e\n'
    if client != 'curl':
        address = "'ws://localhost:9000/cdp/3f9a1c2e?start=true&stop=true'"
    assert address in code
    for word in ('shop-1', '8188', 'headless', 'without a window'):
        assert word not in code


@needs_posix
@pytest.mark.parametrize(
    ('is_linux', 'fields', 'texts', 'hidden_texts'),
    [
        # Другой Mac держит один экран в окне и без окна.
        (False, {'browser': BrowserKind.ABS}, ['Start without a window'], [NO_WINDOW_TEXT]),
        (False, {'browser': BrowserKind.ABS, 'fingerprint_platform': 'windows'}, ['Start without a window'], [NO_WINDOW_TEXT]),
        # Chrome на Маке без окна оставляет сайту следы.
        (False, {'browser': BrowserKind.CHROME}, [], ['Start without a window', NO_WINDOW_TEXT]),
        (True, {'browser': BrowserKind.CHROME}, ['Start without a window', NO_WINDOW_TEXT], []),
        (True, {'browser': BrowserKind.CHROMIUM}, ['Start without a window', NO_WINDOW_TEXT], []),
    ],
)
async def test_window_switch_is_for_hidden_browsers(
    state: GuiState,
    host_mac: Callable,
    host_linux: Callable,
    is_linux: bool,
    fields: dict,
    texts: list[str],
    hidden_texts: list[str],
):
    """Без окна предлагаем только браузер, который это скрывает, и говорим, что увидит сайт."""
    host_mac()
    if is_linux:
        host_linux()
    profile = state.manager.store.save_profile(Profile(name='Shop', **fields))
    dialog = ConnectDialog(state=state, has_token=False)
    async with user_simulation(lambda: ui.button('Connect', on_click=lambda: dialog.show(profile.profile_id))) as user:
        await user.open('/')
        user.find('Connect').click()
        await user.should_see('Connect a script to Shop')
        for text in texts:
            await user.should_see(text)
        for text in hidden_texts:
            await user.should_not_see(text)
        if texts:
            user.find('Start without a window').click()
            assert '&headless=true&' in dialog.address_label.text
            assert dialog.copy_button.props['data-copy'] == dialog.address_label.text


@pytest.mark.parametrize(
    ('session', 'has_token', 'texts', 'hidden_texts'),
    [
        (None, False, [], [CONNECT_STOP_TEXT, CONNECT_TOKEN_TEXT]),
        (SimpleNamespace(cdp_url='ws://127.0.0.1:1'), True, [CONNECT_TOKEN_TEXT], [CONNECT_STOP_TEXT]),
        # Окно, открытое из панели, скрипту не даётся: у него нет порта.
        (SimpleNamespace(cdp_url=None), False, [CONNECT_STOP_TEXT], [CONNECT_TOKEN_TEXT]),
    ],
)
@pytest.mark.parametrize('client', EXAMPLE_BY_CLIENT)
async def test_address_stays_on_top(
    state: GuiState,
    monkeypatch: pytest.MonkeyPatch,
    client: str,
    session: SimpleNamespace | None,
    has_token: bool,
    texts: list[str],
    hidden_texts: list[str],
):
    """Адрес CDP с кнопкой копирования виден при любом клиенте, в коде тот же адрес."""
    profile = state.manager.store.save_profile(Profile(name='Shop'))
    monkeypatch.setattr(state.manager, 'get_session', lambda profile_id: session)
    dialog = ConnectDialog(state=state, has_token=has_token)
    async with user_simulation(lambda: ui.button('Connect', on_click=lambda: dialog.show(profile.profile_id))) as user:
        await user.open('/')
        user.find('Connect').click()
        await user.should_see('Connect a script to Shop')
        dialog._pick_client(client)
        address = f'ws://{dialog.host}/cdp/{profile.profile_id}?start=true&stop=true'
        assert dialog.copy_button.props['data-copy'] == address
        for text in (address, CDP_ADDRESS_HINT, *texts):
            await user.should_see(text)
        for text in hidden_texts:
            await user.should_not_see(text)
        if client != 'curl':
            await user.should_see(f"'{address}'")


async def test_open_profile_is_stopped_from_dialog(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Профиль открыт без порта: «Stop it» закрывает его, и предупреждение уходит само."""
    profile = state.manager.store.save_profile(Profile(name='Shop'))
    sessions = [SimpleNamespace(cdp_url=None)]
    stopped_ids: list[str] = []

    async def stop(profile_id: str):
        stopped_ids.append(profile_id)
        sessions.clear()

    monkeypatch.setattr(state.manager, 'get_session', lambda profile_id: sessions[0] if sessions else None)
    monkeypatch.setattr(state.manager, 'stop', stop)
    dialog = ConnectDialog(state=state, has_token=False)
    async with user_simulation(lambda: ui.button('Connect', on_click=lambda: dialog.show(profile.profile_id))) as user:
        await user.open('/')
        user.find('Connect').click()
        await user.should_see(CONNECT_STOP_TEXT)
        user.find('Stop it').click()
        await asyncio.sleep(0.7)
        await user.should_not_see(CONNECT_STOP_TEXT)
    assert stopped_ids == [profile.profile_id]


@pytest.mark.parametrize('window', ['profile', 'task', 'update'])
async def test_closed_window_with_code_is_deleted(state: GuiState, window: str):
    """Закрытое окно с кодом уходит из страницы: таймер блока кода работал бы дальше, десять раз в секунду."""
    profile = state.manager.store.save_profile(Profile(name='Shop'))
    state.latest_version = '99.0.0'
    show = {
        'profile': partial(ConnectDialog(state=state, has_token=False).show, profile.profile_id),
        'task': partial(TaskScriptDialog().show, AiTask(prompt='Tell the price')),
        'update': GuiShell(state=state, api_port=8188, api_token=None)._show_update,
    }[window]
    async with user_simulation(lambda: ui.button('Open', on_click=show)) as user:
        await user.open('/')
        user.find('Open').click()
        await user.should_see(ui.code)
        user.find(ui.dialog).trigger('hide')
        await user.should_not_see(ui.dialog)
        assert not [element for element in user.client.elements.values() if isinstance(element, ui.code | ui.timer)]
