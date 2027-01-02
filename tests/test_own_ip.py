import json
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from nicegui import ui
from nicegui.testing import user_simulation

from antidetect import Antidetect, AsyncAntidetect
from antidetect.ai.service import AiService
from antidetect.browser import ChromeSetup
from antidetect.cli import Cli
from antidetect.gui.api import LocalApi
from antidetect.gui.constants import (
    ALLOWS_OWN_IP_TITLE,
    NO_PROXY_FORBIDDEN_TEXT,
    NO_PROXY_TEXT,
)
from antidetect.gui.editor import ProfileEditor
from antidetect.gui.launch import ProfileStarter
from antidetect.gui.proxy_dialog import ProxyDialog
from antidetect.gui.rows import RowGenerator
from antidetect.gui.state import GuiState
from antidetect.launcher import Launcher
from antidetect.manager import ProfileManager
from antidetect.own_ip import LostProxyError, OwnIpForbiddenError
from antidetect.sticky import StickySessions
from antidetect.store import ProxyNotFoundError
from antidetect.structures import BrowserKind, GeoInfo, Profile, ProfileStatus, StickyExit
from antidetect.warm_up.service import NewExitError, WarmUpService
from antidetect.warm_up.structures import WarmUpRequest
from tests.conftest import add_browser_data, show_editor, wait_until

BERLIN = GeoInfo(ip='198.51.100.1', country_code='DE', city='Berlin', timezone='Europe/Berlin')
LOST_TEXT = (
    '{} has no proxy now, and sites know it from DE Berlin: give it a proxy, or allow your own IP with allow_own_ip, '
    '--allow-own-ip on the command line'
)


class WentOnError(OSError):
    """Запуск прошёл проверку своего IP."""


@pytest.fixture
def stand(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Профили без прокси: lost раньше ходил через прокси, moved из другой программы, fresh новый, exempt с разрешением."""
    monkeypatch.setattr(ChromeSetup, 'check_browser', lambda self, browser: None)
    monkeypatch.setattr(Launcher, 'open_route', AsyncMock(side_effect=WentOnError('went on')))
    manager = ProfileManager(tmp_path)
    lost_exit = StickyExit(login_id='', geo=BERLIN)
    for name, fields in {
        'lost': {'sticky_exit': lost_exit},
        'moved': {'needs_proxy': True},
        'fresh': {},
        'exempt': {'sticky_exit': lost_exit, 'allows_own_ip': True},
    }.items():
        profile = manager.store.save_profile(Profile(name=name, browser=BrowserKind.CHROME, **fields))
        add_browser_data(store=manager.store, profile=profile)

    def forbid():
        manager.store.update_settings({'never_own_ip': True})

    return SimpleNamespace(manager=manager, path=tmp_path, forbid=forbid)


@pytest.fixture
def client(stand: SimpleNamespace) -> TestClient:
    """Локальный API этих профилей."""
    app = FastAPI()
    LocalApi(
        manager=stand.manager,
        ai=AiService(stand.manager),
        warm_up=WarmUpService(stand.manager),
    ).register(app=app, token=None)

    return TestClient(app, base_url='http://127.0.0.1:8188')


# Профиль, выключатель, согласие скрипта, чем кончается запуск.
STARTS = [
    ('fresh', False, False, WentOnError),
    ('lost', False, False, LostProxyError),
    ('lost', False, True, WentOnError),
    ('moved', False, False, LostProxyError),
    ('moved', False, True, WentOnError),
    ('exempt', False, False, WentOnError),
    ('fresh', True, False, OwnIpForbiddenError),
    ('fresh', True, True, OwnIpForbiddenError),
    ('lost', True, True, OwnIpForbiddenError),
    ('exempt', True, False, WentOnError),
]


@pytest.mark.parametrize(('name', 'is_forbidden', 'is_allowed', 'error'), STARTS)
async def test_manager_start(
    stand: SimpleNamespace,
    name: str,
    is_forbidden: bool,
    is_allowed: bool,
    error: type[Exception],
):
    """Свой IP: новый профиль как раньше, потерявший прокси с согласия, под выключателем только исключение."""
    if is_forbidden:
        stand.forbid()
    profile = stand.manager.store.get_profile(name)
    with pytest.raises(error):
        await stand.manager.start(profile.profile_id, allow_own_ip=is_allowed)
    assert stand.manager.determine_status(profile.profile_id) is ProfileStatus.FAILED
    assert Launcher.open_route.await_count == (error is WentOnError)


@pytest.mark.parametrize('is_library', [False, True])
async def test_proxy_taken_while_home_is_searched(
    stand: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    is_library: bool,
):
    """Прокси убрали, пока старт ищет дом новой сессии: браузер не открывается со своим IP."""
    stand.forbid()
    [entry] = stand.manager.store.add_proxies(
        proxies=[stand.manager.store.parser.parse('http://bob-session-abc:secret@203.0.113.10:8080')],
        tags=[],
    )
    profile = stand.manager.store.update_profile('fresh', {'proxy_id': entry.proxy_id})

    async def lose_proxy(sessions: StickySessions, draft: Profile) -> Profile:
        sessions.store.update_profile(profile.profile_id, {'proxy_id': None})

        return draft

    monkeypatch.setattr(StickySessions, 'find_steady_session', lose_proxy)
    if is_library:
        browser = AsyncAntidetect('fresh', data_path=stand.path)
        browser.target = browser.resolve_target()
        with pytest.raises(OwnIpForbiddenError):
            await browser.settle_session()
        return

    with pytest.raises(OwnIpForbiddenError):
        await stand.manager.start(profile.profile_id)
    assert not Launcher.open_route.await_count


@pytest.mark.parametrize('library', [AsyncAntidetect, Antidetect])
@pytest.mark.parametrize(('name', 'is_forbidden', 'is_allowed', 'error'), STARTS)
def test_library_start(
    stand: SimpleNamespace,
    name: str,
    is_forbidden: bool,
    is_allowed: bool,
    error: type[Exception],
    library: type[AsyncAntidetect | Antidetect],
):
    """Библиотека судит так же, ещё до браузера."""
    if is_forbidden:
        stand.forbid()
    browser = library(name, data_path=stand.path, allow_own_ip=is_allowed)
    if error is WentOnError:
        assert browser.resolve_target().profile.name == name
        return

    with pytest.raises(error, match=name):
        browser.resolve_target()


@pytest.mark.parametrize(('proxy', 'is_refused'), [(None, True), ('http://203.0.113.10:8080', False)])
def test_throwaway_of_library(stand: SimpleNamespace, proxy: str | None, is_refused: bool):
    """Временный профиль скрипта тоже слушается выключателя, с прокси он ему не мешает."""
    AsyncAntidetect(data_path=stand.path).resolve_target()
    stand.forbid()
    browser = AsyncAntidetect(data_path=stand.path, proxy=proxy)
    if not is_refused:
        assert browser.resolve_target().proxy.host == '203.0.113.10'
        return

    with pytest.raises(OwnIpForbiddenError, match='A throwaway profile without a proxy shows your own IP'):
        browser.resolve_target()
    assert browser.temp_path is None


def test_new_proxy_ends_question(stand: SimpleNamespace):
    """Скрипт дал профилю прокси той же строкой: спрашивать не о чем."""
    stand.forbid()
    browser = AsyncAntidetect('lost', data_path=stand.path, proxy='http://203.0.113.10:8080')
    assert browser.resolve_target().proxy.host == '203.0.113.10'


def test_api_start(stand: SimpleNamespace, client: TestClient):
    """У обоих отказов свой код, параметр запуска снимает только первый."""
    refused = client.post('/api/profiles/lost/start')
    allowed = client.post('/api/profiles/lost/start', params={'allow_own_ip': 'true'})
    stand.forbid()
    forbidden = client.post('/api/profiles/lost/start', params={'allow_own_ip': 'true'})
    assert (refused.status_code, refused.json()) == (409, {'code': 'lost_proxy', 'detail': LOST_TEXT.format('lost')})
    assert allowed.json() == {'code': 'disk_error', 'detail': 'went on'}
    assert (forbidden.status_code, forbidden.json()['code']) == (409, 'own_ip_forbidden')


@pytest.mark.parametrize('method', ['post', 'patch'])
def test_script_cannot_exempt_profile(stand: SimpleNamespace, client: TestClient, method: str):
    """Исключение ставит человек в окне: скрипт обошёл бы им выключатель."""
    path = '/api/profiles' if method == 'post' else '/api/profiles/lost'
    answer = getattr(client, method)(path, json={'name': 'shop', 'allows_own_ip': True})
    assert (answer.status_code, answer.json()['code']) == (422, 'invalid_request')


@pytest.mark.parametrize(('options', 'code'), [('', 'lost_proxy'), ('&allow_own_ip=true', 'disk_error')])
def test_relay_start(stand: SimpleNamespace, client: TestClient, options: str, code: str):
    """Адрес CDP, который открывает профиль сам, отвечает так же."""
    with pytest.raises(Exception) as refusal, client.websocket_connect(f'ws://127.0.0.1:8188/cdp/lost?start=true{options}'):
        pass
    assert json.loads(refusal.value.content)['code'] == code


@pytest.mark.parametrize(('name', 'options', 'text'), [
    ('lost', [], LOST_TEXT.format('lost')),
    ('lost', ['--allow-own-ip'], 'went on'),
    ('fresh', [], 'went on'),
])
def test_command_line(
    stand: SimpleNamespace,
    capsys: pytest.CaptureFixture[str],
    name: str,
    options: list[str],
    text: str,
):
    """Команда start говорит, что делать, и выходит с ошибкой."""
    with pytest.raises(SystemExit) as ending:
        Cli().run(['--data', str(stand.path), 'start', name, *options])
    assert ending.value.code == 1
    assert text in capsys.readouterr().err


async def test_warm_up_obeys_switch(stand: SimpleNamespace):
    """Прогрев под выключателем не начинается и с согласием на новый выход."""
    service = WarmUpService(stand.manager)
    stand.forbid()
    with pytest.raises(OwnIpForbiddenError):
        service.start(
            profile_id=stand.manager.store.get_profile('fresh').profile_id,
            request=WarmUpRequest(allow_new_exit=True),
        )
    assert service.run_by_profile == {}


@pytest.mark.parametrize(('name', 'place'), [('lost', 'and sites know it from DE Berlin'), ('moved', 'and it had one before')])
async def test_warm_up_wants_old_proxy(stand: SimpleNamespace, name: str, place: str):
    """Прогрев не открывает профиль без прежнего прокси, место называет, когда знает."""
    with pytest.raises(NewExitError, match=f'{name} has no proxy now, {place}'):
        WarmUpService(stand.manager).start(
            profile_id=stand.manager.store.get_profile(name).profile_id,
            request=WarmUpRequest(),
        )


@pytest.mark.parametrize('has_place', [True, False])
async def test_start_through_proxy_is_remembered(stand: SimpleNamespace, has_place: bool):
    """Прокси убрали после запуска через него: вопрос есть и тогда, когда место выхода осталось неизвестным."""
    store = stand.manager.store
    profile = store.save_profile(Profile(name='shop', sticky_exit=StickyExit(login_id='', geo=BERLIN if has_place else None)))
    started = {'profile_id': profile.profile_id, 'device_table': profile.device_table, 'headless': True}
    assert store.mark_started(**started, has_proxy=True).needs_proxy
    assert stand.manager.own_ip.has_lost_proxy(store.get_profile('shop'))
    assert not stand.manager.own_ip.has_lost_proxy(store.clone_profile(profile.profile_id))
    # Человек согласился на свой IP: сайты видели его, второй раз спрашивать не о чем.
    store.mark_started(**started, has_proxy=False)
    assert not stand.manager.own_ip.has_lost_proxy(store.get_profile('shop'))


async def test_reset_forgets_proxy(stand: SimpleNamespace):
    """После сброса сайты видят нового человека: прежний прокси ему не нужен."""
    profile = stand.manager.store.get_profile('moved')
    await stand.manager.reset_browser_data(profile.profile_id)
    assert not stand.manager.own_ip.has_lost_proxy(stand.manager.store.get_profile('moved'))


async def test_profile_from_trash_without_proxy(stand: SimpleNamespace):
    """Прокси удалили, пока профиль лежал в корзине: он не откроется даже с согласием на свой IP."""
    store = stand.manager.store
    [entry] = store.add_proxies(proxies=[store.parser.parse('http://203.0.113.10:8080')], tags=[])
    profile = store.save_profile(Profile(name='shop', proxy_id=entry.proxy_id))
    await stand.manager.delete_profile(profile.profile_id)
    store.delete_proxies([entry.proxy_id])
    await stand.manager.restore_profile(profile.profile_id)
    with pytest.raises(ProxyNotFoundError):
        await stand.manager.start(profile.profile_id, allow_own_ip=True)
    assert Launcher.open_route.await_count == 0


@pytest.mark.parametrize(('name', 'is_forbidden', 'is_asked', 'error_text'), [
    ('lost', False, True, 'went on'),
    ('moved', False, True, 'went on'),
    ('exempt', False, False, 'went on'),
    ('exempt', True, False, 'went on'),
    ('lost', True, False, 'Settings never open a profile with your own IP'),
])
async def test_window_start(
    stand: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    is_forbidden: bool,
    is_asked: bool,
    error_text: str,
):
    """Окно спрашивает как раньше, под выключателем вопроса нет, а в строке профиля стоит, что делать, и кнопка выбора прокси."""
    if is_forbidden:
        stand.forbid()
    state = GuiState(stand.manager)
    starter = ProfileStarter(state)
    profile_id = stand.manager.store.get_profile(name).profile_id

    def render():
        ui.button('Run', on_click=lambda: starter.start(profile_id))

    async with user_simulation(render) as user:
        await user.open('/')
        user.find('Run').click()
        if is_asked:
            await user.should_see(f'Start {name} without a proxy?')
            assert Launcher.open_route.await_count == 0
            user.find(kind=ui.button, content='Start').click()
        await wait_until(lambda: error_text in state.find_problem(profile_id), 'В строке нет причины')
        profile = stand.manager.store.get_profile(name)
        row = RowGenerator(state).generate_profile_row(profile=profile, new_profile_id=None)
        assert row.get('is_repair_offered', False) is error_text.startswith('Settings')


@pytest.mark.parametrize('way', ['settings', 'profile', 'proxy'])
@pytest.mark.parametrize('is_throwaway', [False, True])
async def test_refusal_goes_with_its_cause(stand: SimpleNamespace, way: str, is_throwaway: bool):
    """Выключатель сняли, профилю дали разрешение или прокси, хоть скриптом: красной строки больше нет, другая ошибка остаётся."""
    store = stand.manager.store
    profile = store.update_profile(
        profile_id=store.get_profile('fresh').profile_id,
        changes={'throwaway': is_throwaway},
    )
    stand.forbid()
    state = GuiState(stand.manager)
    with pytest.raises(OwnIpForbiddenError):
        await stand.manager.start(profile.profile_id)
    store.update_profile(profile_id=profile.profile_id, changes={'name': 'renamed'})
    row = RowGenerator(state).generate_profile_row(profile=profile, new_profile_id=None)
    assert row['status'] == 'failed'
    assert row['place_text'].startswith('Settings never') is is_throwaway
    if way == 'settings':
        store.update_settings({'never_own_ip': False})
    elif way == 'profile':
        store.update_profile(profile_id=profile.profile_id, changes={'allows_own_ip': True})
    else:
        [entry] = store.add_proxies(proxies=[store.parser.parse('http://203.0.113.10:8080')], tags=[])
        store.update_profile(profile_id=profile.profile_id, changes={'proxy_id': entry.proxy_id})
    row = RowGenerator(state).generate_profile_row(
        profile=store.get_profile('renamed'),
        new_profile_id=None,
    )
    assert (row['status'], row['place_text_class']) != ('failed', 'bad')
    assert state.find_problem(profile.profile_id) == ''
    state.problem_by_profile[profile.profile_id] = 'The browser closed'
    assert state.find_problem(profile.profile_id) == 'The browser closed'


@pytest.mark.parametrize(('name', 'is_forbidden', 'text'), [
    ('fresh', False, NO_PROXY_TEXT),
    ('fresh', True, NO_PROXY_FORBIDDEN_TEXT),
    ('exempt', True, NO_PROXY_TEXT),
])
async def test_line_below_no_proxy(stand: SimpleNamespace, name: str, is_forbidden: bool, text: str):
    """Подпись под «No proxy» говорит, что будет на самом деле, и уходит, как только в поле вставили прокси."""
    if is_forbidden:
        stand.forbid()
    dialog = ProxyDialog(
        state=GuiState(stand.manager),
        profiles=[stand.manager.store.get_profile(name)],
    )
    async with user_simulation(lambda: None) as user:
        await user.open('/')
        with user:
            dialog.show()
        await user.should_see(text)
        dialog.proxy_field.paste_input.set_value('ss://YWVzLTI1Ni1nY206cGFzcw==@203.0.113.7:8397#Berlin')
        assert dialog.proxy_field.state_line.label.text == ''
        dialog.proxy_field.paste_input.set_value('')
        assert dialog.proxy_field.state_line.label.text == text


@pytest.mark.parametrize(('is_forbidden', 'has_proxy', 'is_shown'), [
    (False, False, False),
    (True, True, False),
    (True, False, True),
])
async def test_editor_offers_exception(
    stand: SimpleNamespace,
    is_forbidden: bool,
    has_proxy: bool,
    is_shown: bool,
):
    """Разрешение видно только там, где без него профиль не откроется."""
    store = stand.manager.store
    profile = store.get_profile('fresh')
    if has_proxy:
        [entry] = store.add_proxies(proxies=[store.parser.parse('http://203.0.113.10:8080')], tags=[])
        store.update_profile(profile_id=profile.profile_id, changes={'proxy_id': entry.proxy_id})
    if is_forbidden:
        stand.forbid()
    state = GuiState(stand.manager)
    editor = ProfileEditor(state=state, starter=ProfileStarter(state), on_created=lambda profile_id: None)
    async with user_simulation(partial(show_editor, editor, profile.profile_id)) as user:
        await user.open('/')
        if not is_shown:
            await user.should_not_see(ALLOWS_OWN_IP_TITLE)
            return

        await user.should_see(NO_PROXY_FORBIDDEN_TEXT)
        user.find(ALLOWS_OWN_IP_TITLE).click()
        await user.should_see(NO_PROXY_TEXT)
        await wait_until(lambda: store.get_profile('fresh').allows_own_ip, 'Разрешение не сохранилось')
