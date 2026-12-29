import asyncio
import json
from pathlib import Path

import pytest
from aiohttp import ClientSession, ClientWebSocketResponse, WSServerHandshakeError, web
from aiohttp.test_utils import TestServer
from fastapi import FastAPI

from antidetect.ai.service import AiService
from antidetect.geo import GeoLookupError
from antidetect.gui.api import LocalApi
from antidetect.launcher import BrowserSession
from antidetect.manager import ProfileManager
from antidetect.structures import HeadlessMode, Profile, ProfileFields, ProfileStatus
from antidetect.warm_up.service import WarmUpService
from tests.conftest import serve, wait_until
from tests.test_manager import FakePage, make_session


class FakeChrome:
    """
    Порт CDP и запуск вместо Chrome: помнит запуски и команды, на каждую отвечает пустым результатом.
    """

    def __init__(self, tmp_path: Path):
        self.tmp_path: Path = tmp_path
        self.cdp_url: str | None = None
        self.commands: list[dict] = []
        self.launches: list[tuple[str, HeadlessMode]] = []
        self.sessions: list[BrowserSession] = []
        self.error: Exception | None = None
        self.is_ready: asyncio.Event = asyncio.Event()
        self.is_ready.set()

    async def answer(self, request: web.Request) -> web.WebSocketResponse:
        """Отвечает на команды CDP."""
        websocket = web.WebSocketResponse()
        await websocket.prepare(request)
        async for message in websocket:
            self.commands.append(json.loads(message.data))
            await websocket.send_json({'id': self.commands[-1]['id'], 'result': {}})

        return websocket

    async def launch(self, profile: Profile, headless: HeadlessMode, cdp: bool, **_) -> BrowserSession:
        """Запускает подставной браузер, когда разрешит тест."""
        self.launches.append((profile.name, headless))
        await self.is_ready.wait()
        if self.error:
            raise self.error

        session = make_session(self.tmp_path, profile, pages=[FakePage('about:blank')], headless=headless is True)
        session.cdp_url = self.cdp_url if cdp else None
        self.sessions.append(session)

        return session


@pytest.fixture
async def chrome(manager: ProfileManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Подставной Chrome для всех профилей менеджера."""
    fake = FakeChrome(tmp_path)
    app = web.Application()
    app.router.add_get('/devtools/browser/1', fake.answer)
    async with TestServer(app) as server:
        fake.cdp_url = f'ws://127.0.0.1:{server.port}/devtools/browser/1'
        monkeypatch.setattr(manager, '_launch', fake.launch)
        yield fake
        await manager.stop_all()


@pytest.fixture
def manager(tmp_path) -> ProfileManager:
    """Менеджер с профилем shop-1."""
    profile_manager = ProfileManager(tmp_path)
    profile_manager.tab_interval_s = 0.01
    profile_manager.store.save_profile(Profile(name='shop-1'))

    return profile_manager


@pytest.fixture
async def relay_url(manager, chrome):
    """Адрес реле на настоящем порту, сервер такой же, как у приложения."""
    app = FastAPI()
    LocalApi(manager=manager, ai=AiService(manager), warm_up=WarmUpService(manager)).register(app=app, token=None)
    async with serve(app) as port:
        yield f'ws://127.0.0.1:{port}/cdp'


@pytest.fixture
async def http():
    """Клиент вебсокета."""
    async with ClientSession() as session:
        yield session


async def ask(client: ClientWebSocketResponse) -> dict:
    """Отправляет команду и возвращает ответ."""
    await client.send_json({'id': 7, 'method': 'Browser.getVersion'})

    return await client.receive_json(timeout=5)


async def refuse(http: ClientSession, url: str, **options) -> tuple[int, dict]:
    """Подключается туда, где откажут, и возвращает статус и тело отказа."""
    async with http.get(url.replace('ws://', 'http://'), headers={
        'Connection': 'Upgrade',
        'Upgrade': 'websocket',
        'Sec-WebSocket-Version': '13',
        'Sec-WebSocket-Key': 'dGhlIHNhbXBsZSBub25jZQ==',
    } | options.get('headers', {})) as answer:
        return answer.status, await answer.json()


@pytest.mark.parametrize(('query', 'expected'), [
    ('', ['Browser.getVersion']),
    ('&raw=false', ['Browser.getVersion']),
    ('&raw=true', ['Emulation.setEmulatedMedia', 'Browser.getVersion']),
])
async def test_relay_filters_unless_raw(relay_url: str, chrome, http, query: str, expected: list[str]):
    """Реле фильтрует CDP по умолчанию, с raw=true отдаёт Chrome всё, ответы клиент получает в обоих случаях."""
    async with http.ws_connect(f'{relay_url}/shop-1?start=true{query}') as client:
        await client.send_json({'id': 1, 'method': 'Emulation.setEmulatedMedia', 'params': {}})
        await client.send_json({'id': 2, 'method': 'Browser.getVersion'})
        answers = [await client.receive_json(timeout=5) for _ in range(2)]
    assert sorted(answer['id'] for answer in answers) == [1, 2]
    assert [command['method'] for command in chrome.commands] == expected


async def test_relay_survives_broken_command(relay_url: str, chrome, http):
    """Текст, который не JSON, не рвёт соединение фильтра."""
    async with http.ws_connect(f'{relay_url}/shop-1?start=true') as client:
        await client.send_str('not json')
        assert (await ask(client))['id'] == 7
    assert [command['method'] for command in chrome.commands] == ['Browser.getVersion']


@pytest.mark.parametrize(('query', 'headless'), [
    ('start=true', False),
    ('start=true&headless=true', True),
    ('start=true&headless=virtual', 'virtual'),
])
async def test_start_opens_closed_profile(relay_url: str, chrome, http, manager, query: str, headless: HeadlessMode):
    """start=true поднимает профиль в нужном виде, без stop он остаётся открытым."""
    async with http.ws_connect(f'{relay_url}/shop-1?{query}') as client:
        await ask(client)
    await asyncio.sleep(0.1)
    assert chrome.launches == [('shop-1', headless)]
    assert manager.is_running(manager.store.get_profile('shop-1').profile_id)


async def test_clients_at_once_share_one_start(relay_url: str, chrome, http, manager):
    """Пять клиентов сразу: один запуск, а stop=true закрывает браузер с последним из них."""
    profile_id = manager.store.get_profile('shop-1').profile_id
    chrome.is_ready.clear()
    url = f'{relay_url}/shop-1?start=true&stop=true'
    connecting = [asyncio.create_task(http.ws_connect(url)) for _ in range(5)]
    await asyncio.sleep(0.1)
    chrome.is_ready.set()
    clients = await asyncio.gather(*connecting)
    assert len(chrome.launches) == 1
    for client in clients[:-1]:
        await ask(client)
        await client.close()
    await asyncio.sleep(0.1)
    assert manager.is_running(profile_id)
    await clients[-1].close()
    await wait_until(lambda: not manager.is_running(profile_id), 'The browser is still open')


@pytest.mark.parametrize(('query', 'is_left_open'), [('start=true&stop=true', True), ('stop=true', False)])
async def test_stop_of_open_window(relay_url: str, chrome, http, manager, query: str, is_left_open: bool):
    """Окно, которое открыли раньше: start=true&stop=true его не трогает, один stop=true закрывает."""
    profile = manager.store.get_profile('shop-1')
    await manager.start(profile.profile_id, cdp=True)
    async with http.ws_connect(f'{relay_url}/shop-1?{query}') as client:
        await ask(client)
    await asyncio.sleep(0.2)
    assert manager.is_running(profile.profile_id) is is_left_open


async def test_pages_of_script_do_not_pile_up(relay_url: str, chrome, http, manager):
    """Скрипт с new_page() трижды запустил профиль: в нём прежние вкладки человека и ни одной новой."""
    profile = manager.store.get_profile('shop-1')
    manager.store.update_profile(profile_id=profile.profile_id, changes={'tabs': ['https://person.example/']})
    for _ in range(3):
        async with http.ws_connect(f'{relay_url}/shop-1?start=true&stop=true') as client:
            await ask(client)
            chrome.sessions[-1].context.pages.append(FakePage('https://script.example/'))
            await asyncio.sleep(0.05)
        await wait_until(lambda: not manager.is_running(profile.profile_id), 'The browser still runs')
    assert manager.store.get_profile('shop-1').tabs == ['https://person.example/']


async def test_stop_spares_browser_of_next_start(relay_url: str, chrome, http, manager):
    """Профиль перезапустили, пока клиент был подключён: его stop=true новый браузер не закрывает."""
    profile_id = manager.store.get_profile('shop-1').profile_id
    async with http.ws_connect(f'{relay_url}/shop-1?start=true&stop=true') as client:
        await ask(client)
        await manager.stop(profile_id)
        await manager.start(profile_id, cdp=True)
    await asyncio.sleep(0.2)
    assert manager.is_running(profile_id)


@pytest.mark.parametrize(('query', 'is_started'), [('start=true', True), ('start=true&stop=true', False)])
async def test_client_leaves_during_start(relay_url: str, chrome, http, manager, query: str, is_started: bool):
    """Клиент ушёл посреди старта: без stop старт доходит до конца, со stop отменяется."""
    profile_id = manager.store.get_profile('shop-1').profile_id
    chrome.is_ready.clear()
    connecting = asyncio.create_task(http.ws_connect(f'{relay_url}/shop-1?{query}'))
    await wait_until(lambda: chrome.launches, 'No start')
    connecting.cancel()
    await asyncio.wait([connecting])
    await asyncio.sleep(0.2)
    chrome.is_ready.set()
    await asyncio.sleep(0.1)
    assert manager.is_running(profile_id) is is_started
    assert manager.determine_status(profile_id) in (ProfileStatus.RUNNING, ProfileStatus.STOPPED)


@pytest.mark.parametrize(('path', 'status', 'code', 'text'), [
    ('/missing?start=true', 404, 'profile_not_found', 'No profile missing'),
    ('/?start=true&headless=true&stop=true', 404, 'profile_not_found', 'No profile name in the address'),
    ('/shop-1', 409, 'profile_not_running', 'add ?start=true'),
    ('/shop-1?start=true', 500, 'proxy_failed', 'does not work'),
    ('?os=windows', 500, 'proxy_failed', 'does not work'),
    ('?os=windows&device=linux-uhd-770-i7-12700', 400, 'bad_identity', 'is a linux device'),
    ('?proxy=nonsense:secret', 400, 'bad_proxy', 'Write socks5://user:pass@host:port'),
])
async def test_refusal_has_reason(
    relay_url: str, chrome, http, manager, path: str, status: int, code: str, text: str,
):
    """Отказ рукопожатия несёт статус и тело REST-ошибки, одноразовых профилей после него нет."""
    chrome.error = GeoLookupError('Proxy socks5://203.0.113.10:1080 does not work: timeout')
    answer_status, body = await refuse(http, relay_url + path)
    assert (answer_status, body['code']) == (status, code)
    assert text in body['detail']
    assert 'secret' not in body['detail']
    await wait_until(lambda: len(manager.store.list_profiles()) == 1, 'A throwaway profile is left')


@pytest.mark.parametrize(('query', 'name'), [
    ('headles=true', 'headles'),
    ('start=true&os=windows', 'os'),
])
async def test_unknown_parameter_refused(relay_url: str, chrome, http, query: str, name: str):
    """Опечатка в параметре не открывает окно молча: 422 с её именем и списком известных."""
    status, body = await refuse(http, f'{relay_url}/shop-1?{query}')
    assert (status, body['code'], body['detail'][0]['loc']) == (422, 'invalid_request', ['query', name])
    assert 'headless, raw, start, stop' in body['detail'][0]['msg']
    assert chrome.launches == []


async def test_puppeteer_gets_reason_as_command_error(relay_url: str, chrome, http):
    """Puppeteer прячет тело отказа, поэтому причина приходит ответом на его первую команду."""
    headers = {'User-Agent': 'Puppeteer 26.3.0'}
    async with http.ws_connect(f'{relay_url}/shop-1', headers=headers) as client:
        error = (await ask(client))['error']
        await client.receive(timeout=5)
        assert client.close_code == 1011
    assert 'shop-1 is not running: add ?start=true' in error['message']
    assert error['data'] == '[profile_not_running]'


async def test_foreign_page_starts_nothing(relay_url: str, chrome, http, manager):
    """Страница чужого сайта не поднимает ни профиль, ни одноразовый: 403 с кодом."""
    headers = {'Origin': 'https://evil.example'}
    for path in ('/shop-1?start=true', '?os=windows'):
        status, body = await refuse(http, relay_url + path, headers=headers)
        assert (status, body['code']) == (403, 'not_local')
    with pytest.raises(WSServerHandshakeError):
        await http.ws_connect(f'{relay_url}/shop-1?start=true', headers=headers)
    assert chrome.launches == []
    assert len(manager.store.list_profiles()) == 1


async def test_throwaway_vanishes_with_client(relay_url: str, chrome, http, manager):
    """Одноразовый профиль берёт поля из адреса и исчезает вместе с папкой и прокси, чужие остаются."""
    query = 'os=windows&headless=true&tags=a&tags=b&proxy=socks5%3A%2F%2Fbob%3Apw%40203.0.113.10%3A1080'
    async with http.ws_connect(f'{relay_url}?{query}') as client:
        await ask(client)
        profile = next(item for item in manager.store.list_profiles() if item.throwaway)
        profile_path = manager.store.determine_profile_path(profile)
        assert (profile.browser, profile.fingerprint_platform, profile.tags) == ('abs', 'windows', ['a', 'b'])
        assert profile_path.exists()
        assert len(manager.store.list_proxies()) == 1
    await wait_until(lambda: not profile_path.exists(), 'The folder is left')
    assert [item.name for item in manager.store.list_profiles()] == ['shop-1']
    assert manager.store.list_proxies() == []
    assert chrome.launches == [(profile.name, True)]


async def test_throwaway_keeps_saved_proxy(relay_url: str, chrome, http, manager):
    """Прокси, который был в списке, остаётся там после одноразового профиля."""
    entry = manager.store.add_pasted(manager.store.parser.parse_lines('203.0.113.10:1080:bob:pw')[0], tags=[])[0]
    async with http.ws_connect(f'{relay_url}?proxy={entry.proxy_id}') as client:
        await ask(client)
    await wait_until(lambda: len(manager.store.list_profiles()) == 1, 'The profile is left')
    assert manager.store.list_proxies() == [entry]


async def test_throwaway_vanishes_during_start(relay_url: str, chrome, http, manager):
    """Клиент ушёл, пока одноразовый профиль стартовал: старт отменён, профиля нет."""
    chrome.is_ready.clear()
    connecting = asyncio.create_task(http.ws_connect(relay_url))
    await wait_until(lambda: chrome.launches, 'No start')
    connecting.cancel()
    await wait_until(lambda: len(manager.store.list_profiles()) == 1, 'The profile is left')
    assert chrome.sessions == []


async def test_window_without_cdp_refused(relay_url: str, chrome, http, manager):
    """Профиль открыт без порта CDP: отказ говорит, что сделать, и окно остаётся."""
    profile_id = manager.store.get_profile('shop-1').profile_id
    await manager.start(profile_id)
    status, body = await refuse(http, f'{relay_url}/shop-1?stop=true')
    assert (status, body['code']) == (409, 'profile_without_cdp')
    assert manager.is_running(profile_id)


@pytest.mark.parametrize('query', ['', '?start=true', '?start=true&stop=true', '?raw=true'])
@pytest.mark.parametrize('is_opened_by_person', [True, False])
async def test_refused_script_erases_nothing(
    relay_url: str, chrome, http, manager, query: str, is_opened_by_person: bool,
):
    """
    Открыт одноразовый профиль со входами, скрипту в нём отказано: окно, профиль и папка остаются.
    """
    profile = manager.store.save_profile(Profile(name='One-time 1', throwaway=True))
    login_path = manager.store.determine_browser_path(profile) / 'Default/Cookies'
    login_path.parent.mkdir(parents=True)
    login_path.touch()
    manager.determine_state(profile.profile_id).is_opened_by_person = is_opened_by_person
    await manager.start(profile.profile_id)
    status, body = await refuse(http, f'{relay_url}/One-time%201{query}')
    assert (status, body['code']) == (409, 'profile_without_cdp')
    await asyncio.sleep(0.1)
    assert manager.is_running(profile.profile_id)
    assert manager.store.get_profile(profile.profile_id) == profile
    assert login_path.exists()


@pytest.mark.parametrize('query', ['', '?start=true'])
async def test_script_leaves_window_of_person(relay_url: str, chrome, http, manager, query: str):
    """Скрипт поработал в одноразовом профиле, который открыл человек: окно остаётся и после него."""
    profile = manager.store.save_profile(Profile(name='One-time 1', throwaway=True))
    manager.determine_state(profile.profile_id).is_opened_by_person = True
    await manager.start(profile.profile_id, cdp=True)
    async with http.ws_connect(f'{relay_url}/One-time%201{query}') as client:
        await ask(client)
    await asyncio.sleep(0.1)
    assert manager.is_running(profile.profile_id)
    await manager.stop(profile.profile_id)
    assert len(manager.store.list_profiles()) == 1


async def test_open_browser_with_old_proxy_refused(relay_url: str, chrome, http, manager):
    """
    Профилю дали прокси, а его браузер открыт ещё без него: start=true не выдаёт настоящий адрес за
    новый, а говорит остановить профиль. Клиент без start=true подключается как раньше.
    """
    profile = manager.store.get_profile('shop-1')
    await manager.start(profile.profile_id, cdp=True)
    fields = ProfileFields(proxy='203.0.113.10:1080')
    manager.writer.change_profile(profile=profile, fields=fields)
    status, body = await refuse(http, f'{relay_url}/shop-1?start=true&stop=true')
    assert (status, body['code']) == (409, 'needs_restart')
    assert f'POST /api/profiles/{profile.profile_id}/stop first' in body['detail']
    async with http.ws_connect(f'{relay_url}/shop-1') as client:
        await ask(client)
    assert manager.is_running(profile.profile_id)


async def test_reconnect_at_once_closes_browser(relay_url: str, chrome, http, manager):
    """
    Скрипт отключился и сразу подключился снова: прежний браузер ещё закрывается, новый запущен этим
    же скриптом, и start=true&stop=true закрывает каждый из них.
    """
    profile_id = manager.store.get_profile('shop-1').profile_id
    for _ in range(3):
        async with http.ws_connect(f'{relay_url}/shop-1?start=true&stop=true') as client:
            await ask(client)
    await wait_until(lambda: not manager.get_session(profile_id), 'The browser is still open')
    assert len(chrome.launches) == 3
    # Менеджер забывает сессию раньше, чем закроет её контекст.
    await wait_until(lambda: all(session.context.is_closed for session in chrome.sessions), 'An old browser is open')


async def test_client_leaves_start_of_person(relay_url: str, chrome, http, manager):
    """Человек нажал Start, скрипт ждал того же старта и ушёл: его stop=true чужой старт не отменяет."""
    profile_id = manager.store.get_profile('shop-1').profile_id
    chrome.is_ready.clear()
    starting = asyncio.create_task(manager.start(profile_id))
    await wait_until(lambda: chrome.launches, 'No start')
    connecting = asyncio.create_task(http.ws_connect(f'{relay_url}/shop-1?start=true&stop=true'))
    await asyncio.sleep(0.1)
    connecting.cancel()
    await asyncio.sleep(0.1)
    chrome.is_ready.set()
    await starting
    await asyncio.sleep(0.1)
    assert manager.is_running(profile_id)
    assert len(chrome.launches) == 1


async def test_first_client_leaves_shared_start(relay_url: str, chrome, http, manager):
    """Из двух скриптов ушёл тот, что запускал: второй получает этот же браузер, и он закрывается вместе с ним."""
    profile_id = manager.store.get_profile('shop-1').profile_id
    chrome.is_ready.clear()
    url = f'{relay_url}/shop-1?start=true&stop=true'
    first = asyncio.create_task(http.ws_connect(url))
    await wait_until(lambda: chrome.launches, 'No start')
    second = asyncio.create_task(http.ws_connect(url))
    await asyncio.sleep(0.1)
    first.cancel()
    await asyncio.sleep(0.1)
    chrome.is_ready.set()
    client = await second
    await ask(client)
    assert len(chrome.launches) == 1
    await client.close()
    await wait_until(lambda: not manager.is_running(profile_id), 'The browser is still open')


@pytest.mark.parametrize(('method', 'body'), [('PATCH', {'name': 'My shop'}), ('PUT', {})])
async def test_named_throwaway_outlives_client(relay_url: str, chrome, http, manager, method: str, body: dict):
    """
    Профилю из `/cdp?…` дали имя, пока скрипт был подключён: профиль, данные, прокси и открытый
    браузер остаются, когда скрипт уходит.
    """
    api_url = relay_url.replace('ws://', 'http://').removesuffix('/cdp')
    async with http.ws_connect(f'{relay_url}?proxy=bob:pw@203.0.113.10:8080') as client:
        await ask(client)
        profile = next(item for item in manager.store.list_profiles() if item.throwaway)
        path = f'{api_url}/api/profiles/{profile.profile_id}'
        async with http.request(method, path, json=body) as answer:
            assert (answer.status, (await answer.json())['throwaway']) == (200, False)
    await asyncio.sleep(0.1)
    assert manager.is_running(profile.profile_id)
    await manager.stop(profile.profile_id)
    await manager._delete_idle_throwaways()
    assert manager.store.get_profile(profile.profile_id).proxy_id == manager.store.list_proxies()[0].proxy_id
    assert manager.store.determine_profile_path(profile).exists()
