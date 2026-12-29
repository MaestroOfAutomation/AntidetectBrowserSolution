import asyncio
from pathlib import Path

import pytest
from aiohttp import ClientSession, WSServerHandshakeError

from antidetect.abs_fetch import AbsFetcher
from antidetect.browser import BrowserUnavailableError, ChromeSetup
from antidetect.cli import Cli
from antidetect.constants import ABS_MISSING_HINT, TOKEN_COOKIE, TOKEN_ENV
from antidetect.geo import GeoLookupError
from antidetect.manager import ProfileManager
from antidetect.server.app import BrowserServer
from tests.conftest import serve, wait_until
from tests.test_cdp_relay import FakeChrome, ask, chrome, http, refuse  # noqa: F401
from tests.test_exit_renewal import log_lines  # noqa: F401

PROXY = 'socks5://bob:secret@203.0.113.10:1080'
PROXY_QUERY = 'proxy=socks5%3A%2F%2Fbob%3Asecret%40203.0.113.10%3A1080'


@pytest.fixture
def manager(tmp_path: Path) -> ProfileManager:
    """Менеджер без профилей."""
    return ProfileManager(tmp_path)


@pytest.fixture
def make_server(manager: ProfileManager, chrome: FakeChrome):  # noqa: F811
    """Делает сервер с короткими ожиданиями поверх подставного Chrome."""

    def make(token: str | None = None, limit: int = 3, idle_timeout_s: float = 60.0, time_limit_s: float | None = None):
        server = BrowserServer(
            manager=manager, token=token, limit=limit, idle_timeout_s=idle_timeout_s, time_limit_s=time_limit_s,
        )
        server.relay.check_interval_s = 0.01
        server.relay.place_timeout_s = 0.2

        return server

    return make


@pytest.fixture
def server(make_server) -> BrowserServer:
    """Сервер на три браузера без токена."""
    return make_server()


@pytest.fixture
async def url(server: BrowserServer):
    """Адрес сервера на свободном порту."""
    async with serve(server.generate_app(), ws='auto') as port:
        yield f'http://127.0.0.1:{port}'


@pytest.fixture
async def forgotten_worker(server: BrowserServer):
    """Цикл, который закрывает забытые сеансы: serve() тестов не зовёт lifespan."""
    worker = asyncio.create_task(server.relay.forgotten_worker())
    yield
    worker.cancel()


def to_cdp(url: str, tail: str = '') -> str:
    """http://127.0.0.1:1 -> ws://127.0.0.1:1/cdp?os=windows"""
    return f'{url.replace("http", "ws", 1)}/cdp{tail}'


async def test_clients_get_own_browsers(url: str, server: BrowserServer, http: ClientSession):  # noqa: F811
    """Два клиента с разными настройками: у каждого свой браузер, прокси и зерно, после них не остаётся ничего."""
    async with (
        http.ws_connect(to_cdp(url, f'?os=windows&{PROXY_QUERY}')) as first,
        http.ws_connect(to_cdp(url, '?os=macos&timezone=Europe/Paris')) as second,
    ):
        await ask(first)
        await ask(second)
        profiles = [session.profile for session in server.relay.session_by_id.values()]
        assert [profile.fingerprint_platform for profile in profiles] == ['windows', 'macos']
        assert [profile.timezone for profile in profiles] == [None, 'Europe/Paris']
        assert [server.relay.find_proxy(profile) for profile in profiles] == [PROXY.replace('secret', '***'), None]
        assert len({profile.seed for profile in profiles}) == 2
        folders = [server.manager.store.determine_profile_path(profile) for profile in profiles]
        assert len(set(folders)) == 2
    await wait_until(lambda: not server.relay.session_by_id, 'The sessions are still open')
    await wait_until(lambda: not server.manager.store.list_profiles(), 'The profiles are left')
    assert server.manager.store.list_proxies() == []


async def test_named_profile_stays(url: str, server: BrowserServer, chrome, http: ClientSession):  # noqa: F811
    """profile=shop-1 заводит профиль один раз, второй заход берёт тот же и меняет в нём только названное."""
    seeds = []
    for query in ('os=windows&timezone=Europe/Paris', 'timezone=Europe/Lisbon'):
        async with http.ws_connect(to_cdp(url, f'?profile=shop-1&{query}')) as client:
            await ask(client)
        await wait_until(lambda: not server.relay.session_by_id, 'The session is still open')
        seeds.append(server.manager.store.get_profile('shop-1').seed)
    saved = server.manager.store.get_profile('shop-1')
    assert seeds[0] == seeds[1]
    assert (saved.timezone, saved.fingerprint_platform, saved.throwaway) == ('Europe/Lisbon', 'windows', False)
    assert chrome.launches == [('shop-1', True), ('shop-1', True)]


async def test_request_opens_session(url: str, server: BrowserServer, chrome, http: ClientSession):  # noqa: F811
    """POST открывает браузер, к нему подключаются дважды по адресу из ответа, DELETE закрывает его насовсем."""
    async with http.post(f'{url}/api/sessions', json={'os': 'windows'}) as answer:
        opened = await answer.json()
        assert answer.status == 201
    assert (opened['os'], opened['browser'], opened['profile']) == ('windows', 'abs', None)
    assert opened['cdp_url'] == to_cdp(url, f'/{opened["session_id"]}')
    for _ in range(2):
        async with http.ws_connect(opened['cdp_url']) as client:
            await ask(client)
    async with http.get(f'{url}/api/sessions') as answer:
        listed = await answer.json()
    assert [session['session_id'] for session in listed['sessions']] == [opened['session_id']]
    assert (listed['limit'], len(chrome.launches)) == (3, 1)
    async with http.delete(f'{url}/api/sessions/{opened["session_id"]}') as answer:
        assert answer.status == 204
    assert server.relay.session_by_id == {}
    status, body = await refuse(http, opened['cdp_url'])
    assert (status, body['code']) == (404, 'session_not_found')
    assert server.manager.store.list_profiles() == []


async def test_answer_hides_proxy_password(url: str, server: BrowserServer, http: ClientSession):  # noqa: F811
    """Сеанс с прокси не называет пароль ни в ответе, ни в списке, а прокси из списка приложения не остаётся."""
    async with http.post(f'{url}/api/sessions', json={'proxy': PROXY}) as answer:
        opened = await answer.json()
    async with http.get(f'{url}/api/sessions') as answer:
        assert (await answer.json())['sessions'] == [opened]
    assert opened['proxy'] == PROXY.replace('secret', '***')
    async with http.delete(f'{url}/api/sessions/{opened["session_id"]}'):
        assert server.manager.store.list_proxies() == []


async def test_failed_start_frees_place(url: str, server: BrowserServer, chrome, http: ClientSession):  # noqa: F811
    """Мёртвый прокси: и адрес, и JSON называют причину без пароля, места на сервере после отказов прежние."""
    chrome.error = GeoLookupError('Proxy socks5://203.0.113.10:1080 does not work: timeout')
    for _ in range(4):
        status, body = await refuse(http, to_cdp(url, f'?{PROXY_QUERY}'))
        assert (status, body['code']) == (500, 'proxy_failed')
        async with http.post(f'{url}/api/sessions', json={'proxy': PROXY}) as answer:
            assert (answer.status, (await answer.json())['code']) == (500, 'proxy_failed')
    assert server.relay.session_by_id == {}
    await wait_until(lambda: not server.manager.store.list_profiles(), 'The profiles are left')


@pytest.mark.parametrize(('query', 'status', 'code'), [
    ('proxy=nonsense:secret', 400, 'bad_proxy'),
    ('os=amiga', 422, 'invalid_request'),
    ('headles=true', 422, 'invalid_request'),
    ('profile=', 422, 'invalid_request'),
    ('profile=%20', 422, 'invalid_request'),
    (f'profile={"a" * 201}', 422, 'invalid_request'),
])
async def test_bad_address_frees_place(
    url: str, server: BrowserServer, chrome, http: ClientSession, query: str, status: int, code: str,  # noqa: F811
):
    """Опечатка в адресе, пустое и слишком длинное имя профиля не съедают место, отказ не называет пароль."""
    for _ in range(4):
        answer_status, body = await refuse(http, to_cdp(url, f'?{query}'))
        assert (answer_status, body['code']) == (status, code)
        assert 'secret' not in str(body)
    assert chrome.launches == []


async def test_limit_refuses_one_more(make_server, http: ClientSession):  # noqa: F811
    """Мест два: третий браузер получает 429 с причиной, второй клиент того же профиля места не занимает."""
    async with serve(make_server(limit=2).generate_app(), ws='auto') as port:
        url = f'http://127.0.0.1:{port}'
        async with http.ws_connect(to_cdp(url, '?profile=shop-1')) as first, http.ws_connect(to_cdp(url)):
            async with http.ws_connect(to_cdp(url, '?profile=shop-1')) as same:
                await ask(same)
            status, body = await refuse(http, to_cdp(url))
            assert (status, body['code']) == (429, 'too_many_sessions')
            assert 'All 2 browsers' in body['detail']
            await ask(first)


async def test_client_waits_for_place(make_server, http: ClientSession):  # noqa: F811
    """Место одно: следующий клиент дожидается, пока закроется браузер предыдущего."""
    server = make_server(limit=1)
    server.relay.place_timeout_s = 10.0
    async with serve(server.generate_app(), ws='auto') as port:
        first = await http.ws_connect(to_cdp(f'http://127.0.0.1:{port}'))
        connecting = asyncio.create_task(http.ws_connect(to_cdp(f'http://127.0.0.1:{port}')))
        await asyncio.sleep(0.1)
        assert not connecting.done()
        await first.close()
        second = await asyncio.wait_for(connecting, timeout=10)
        await ask(second)
        await second.close()


@pytest.mark.parametrize('body', [{}, {'profile': 'shop-1'}])
async def test_forgotten_session_closes(
    url: str, server: BrowserServer, http: ClientSession, forgotten_worker, body: dict[str, str],  # noqa: F811
):
    """К сеансу никто не пришёл: сервер закрывает его сам, а подключённого не трогает."""
    async with http.post(f'{url}/api/sessions', json=body) as answer:
        opened = await answer.json()
    client = await http.ws_connect(opened['cdp_url'])
    server.relay.idle_timeout_s = 0.05
    await asyncio.sleep(0.2)
    await ask(client)
    await client.close()
    await wait_until(lambda: not server.relay.session_by_id, 'The session is still open')
    names = [body['profile']] if body else []
    await wait_until(
        lambda: [profile.name for profile in server.manager.store.list_profiles()] == names,
        'The profiles are left',
    )


async def test_time_limit_closes_busy_session(make_server, chrome, http: ClientSession):  # noqa: F811
    """--max-minutes закрывает и браузер, к которому подключены."""
    server = make_server(time_limit_s=0.1)
    worker = asyncio.create_task(server.relay.forgotten_worker())
    async with serve(server.generate_app(), ws='auto') as port, http.ws_connect(to_cdp(f'http://127.0.0.1:{port}')) as client:
        await ask(client)
        await wait_until(lambda: chrome.sessions[0].closed.is_set(), 'The browser is still open')
    worker.cancel()


async def test_token_guards_server(make_server, chrome, http: ClientSession):  # noqa: F811
    """С токеном без него нет ни браузера, ни списка, ни адреса для Playwright."""
    async with serve(make_server(token='letmein').generate_app(), ws='auto') as port:
        url = f'http://127.0.0.1:{port}'
        for path in ('/api/sessions', '/api/openapi.json', '/json/version', '/json/version/', '/'):
            async with http.get(url + path) as answer:
                assert answer.status == 401
        async with http.post(f'{url}/api/sessions', json={}) as answer:
            assert answer.status == 401
        status, body = await refuse(http, to_cdp(url))
        assert (status, body['code'], chrome.launches) == (401, 'token_required', [])
        async with http.get(f'{url}/json/version/?token=letmein&os=windows') as answer:
            address = (await answer.json())['webSocketDebuggerUrl']
        assert address == to_cdp(url, '?token=letmein&os=windows')
        async with http.ws_connect(address) as client:
            await ask(client)
        async with http.ws_connect(to_cdp(url), headers={'X-Token': 'letmein'}) as client:
            await ask(client)
        async with http.post(f'{url}/api/sessions?token=letmein', json={}) as answer:
            assert (await answer.json())['cdp_url'].endswith('?token=letmein')


@pytest.mark.parametrize('query', ['', '?token=', '?token=wrong', '?token=wrong&token=letmein'])
@pytest.mark.parametrize('path', [
    '/health', '/json/version', '/json/version/', '/cdp', '/api/sessions', '/api/sessions/3f9a1c2e', '/api/openapi.json',
    '/', '/health/', '//health', '/no-such-path',
])
async def test_stranger_learns_no_token(
    make_server, http: ClientSession, monkeypatch: pytest.MonkeyPatch, path: str, query: str,  # noqa: F811
):
    """Чужой без токена, с пустым и с неверным видит одно и то же: здоровье или отказ, без cookie и без самого токена."""
    monkeypatch.setattr(ChromeSetup, 'check_browser', lambda *_: None)
    async with serve(make_server(token='letmein').generate_app(), ws='auto') as port:
        for method in ('GET', 'POST', 'DELETE', 'OPTIONS'):
            async with http.request(method, f'http://127.0.0.1:{port}{path}{query}') as answer:
                text = f'{dict(answer.headers)} {await answer.text()}'
            assert 'set-cookie' not in answer.headers
            assert 'letmein' not in text
            is_health = path == '/health'
            assert answer.status == (200 if is_health and method == 'GET' else 401)
        if is_health:
            async with http.get(f'http://127.0.0.1:{port}{path}{query}') as answer:
                assert await answer.json() == {'status': 'ok'}
            async with http.head(f'http://127.0.0.1:{port}{path}{query}') as answer:
                assert answer.status == 200


@pytest.mark.parametrize('raw', ['true', 'false'])
@pytest.mark.parametrize(('method', 'params'), [
    ('DOM.setFileInputFiles', {'files': ['/etc/hosts'], 'nodeId': 1}),
    ('Input.dispatchDragEvent', {'type': 'drop', 'x': 1, 'y': 1, 'data': {'items': [], 'files': ['/etc/hosts']}}),
    ('Extensions.loadUnpacked', {'path': '/data'}),
    ('Target.openDevTools', {'targetId': 'A1'}),
    ('Target.sendMessageToTarget', {'message': '{}'}),
    ('Tracing.start', {'perfettoConfig': 'AA=='}),
])
async def test_server_for_others_keeps_files(
    server: BrowserServer, url: str, chrome, http: ClientSession, raw: str, method: str, params: dict,  # noqa: F811
):
    """Команда с путём файла сервера до Chrome не доходит ни через фильтр, ни мимо него, соединение живёт дальше."""
    server.manager.hides_files = True
    async with http.ws_connect(to_cdp(url, f'?raw={raw}')) as client:
        await client.send_json({'id': 3, 'method': method, 'params': params, 'sessionId': 'S1'})
        refusal = await client.receive_json(timeout=5)
        assert (refusal['id'], refusal['sessionId']) == (3, 'S1')
        assert refusal['error']['message'].startswith(f'{method} is off')
        await ask(client)
    assert [command['method'] for command in chrome.commands] == ['Browser.getVersion']


@pytest.mark.parametrize('hides_files', [True, False])
async def test_downloads_stay_in_profile(
    server: BrowserServer, url: str, chrome, http: ClientSession, hides_files: bool,  # noqa: F811
):
    """Папку загрузок на сервере для чужих выбирает он сам, у своего скрипта она прежняя. Повтор имени её не меняет."""
    server.manager.hides_files = hides_files
    async with http.ws_connect(to_cdp(url, '?raw=true')) as client:
        await client.send_str(
            '{"id": 1, "method": "Browser.getVersion", "method": "Browser.setDownloadBehavior", '
            '"params": {"behavior": "allow", "downloadPath": "/etc"}}',
        )
        await client.receive_json(timeout=5)
        await client.send_json({'id': 2, 'method': 'Page.setDownloadBehavior', 'params': {'behavior': 'deny'}})
        await client.receive_json(timeout=5)
        session = next(iter(server.relay.session_by_id.values()))
        folder = server.manager.store.determine_profile_path(session.profile) / 'downloads'
    assert [command['params'] for command in chrome.commands] == [
        {'behavior': 'allow', 'downloadPath': str(folder) if hides_files else '/etc'}, {'behavior': 'deny'},
    ]


async def test_server_knows_no_cookie(
    make_server, http: ClientSession, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
):
    """Верный токен из адреса не становится cookie, а в cookie сервер его не читает: браузер шлёт её на все порты узла."""
    monkeypatch.setattr(ChromeSetup, 'check_browser', lambda *_: None)
    async with serve(make_server(token='letmein').generate_app(), ws='auto') as port:
        url = f'http://127.0.0.1:{port}'
        for path in ('/health', '/json/version', '/api/sessions'):
            async with http.get(f'{url}{path}?token=letmein') as answer:
                assert (answer.status, 'set-cookie' in answer.headers) == (200, False)
        async with http.get(f'{url}/api/sessions', cookies={TOKEN_COOKIE: 'letmein'}) as answer:
            assert answer.status == 401


async def test_foreign_page_opens_nothing(url: str, chrome, http: ClientSession):  # noqa: F811
    """Без токена чужой сайт и чужое имя узла браузера не получают и не узнают, что сервер есть."""
    for headers in ({'Origin': 'https://evil.example'}, {'Host': 'evil.example'}):
        for path in ('/health', '/json/version'):
            async with http.get(url + path, headers=headers) as answer:
                assert answer.status == 403
        async with http.post(f'{url}/api/sessions', json={}, headers=headers) as answer:
            assert (answer.status, (await answer.json())['code']) == (403, 'not_local')
        with pytest.raises(WSServerHandshakeError):
            await http.ws_connect(to_cdp(url), headers=headers)
    assert chrome.launches == []


async def test_proxy_with_tls_gets_wss(url: str, http: ClientSession):  # noqa: F811
    """За nginx с TLS адрес подключения становится wss."""
    headers = {'X-Forwarded-Proto': 'https'}
    async with http.get(f'{url}/json/version', headers=headers) as answer:
        assert (await answer.json())['webSocketDebuggerUrl'].startswith('wss://127.0.0.1')


@pytest.mark.parametrize(('problem', 'status'), [(None, 200), (ABS_MISSING_HINT, 503)])
async def test_health_tells_about_browser(
    url: str, http: ClientSession, monkeypatch: pytest.MonkeyPatch, problem: str | None, status: int,  # noqa: F811
):
    """Проверка здоровья отличает сервер с браузером от сервера без него."""
    monkeypatch.setattr(ChromeSetup, 'check_browser', lambda *_: problem)
    async with http.get(f'{url}/health') as answer:
        assert (answer.status, await answer.json()) == (status, {'status': 'failed' if problem else 'ok'})


async def test_unknown_path_names_known(url: str, http: ClientSession):  # noqa: F811
    """Чужой путь отвечает JSON с путями, которые есть."""
    async with http.get(f'{url}/devtools/browser') as answer:
        body = await answer.json()
    assert (answer.status, body['code']) == (404, 'path_not_found')
    assert '/api/sessions' in body['detail']


async def test_log_has_no_secrets(url: str, server, http: ClientSession, log_lines: list[str]):  # noqa: F811
    """Журнал называет сеанс, клиента, прокси без пароля и причину конца."""
    async with http.ws_connect(to_cdp(url, f'?{PROXY_QUERY}')) as client:
        await ask(client)
    await wait_until(lambda: not server.relay.session_by_id, 'The session is still open')
    text = ''.join(log_lines)
    assert 'Session opened' in text
    assert 'its client has left' in text
    assert '127.0.0.1' in text
    assert 'secret' not in text


@pytest.mark.parametrize(('options', 'token', 'address'), [
    ([], None, 'http://127.0.0.1:9222?os=windows'),
    (['--token', 'letmein', '--host', '0.0.0.0'], 'letmein', 'http://127.0.0.1:9222?os=windows&token=<your token>'),
    (['--host', '0.0.0.0'], 'made-up', 'http://127.0.0.1:9222?os=windows&token=made-up'),
])
def test_command_asks_token_for_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, options: list[str], token: str | None, address: str,
):
    """Сервер для других компьютеров без токена не бывает: своего токена он не печатает, придуманный печатает."""
    servers = []
    monkeypatch.delenv(TOKEN_ENV, raising=False)
    monkeypatch.setattr(Cli, 'is_in_container', lambda *_: False)
    monkeypatch.setattr(ChromeSetup, 'check_browser', lambda *_: None)
    monkeypatch.setattr('antidetect.cli.secrets.token_urlsafe', lambda _: 'made-up')
    monkeypatch.setattr('antidetect.cli.socket.create_server', lambda *_, **__: None)
    monkeypatch.setattr(BrowserServer, 'run', lambda server, _: servers.append(server))
    Cli().run(['--data', str(tmp_path), 'serve', *options])
    assert servers[0].token == token
    assert servers[0].manager.hides_files is bool(token)
    assert capsys.readouterr().out.strip().endswith(f"playwright.chromium.connect_over_cdp('{address}')")


@pytest.mark.parametrize('problem', [ABS_MISSING_HINT, 'Intel Macs have no abs'])
def test_command_needs_browser(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, problem: str):
    """Без ABS сервер сначала скачивает её, а там, где её нет вовсе, не начинает."""
    fetches = []

    async def get_build(fetcher: AbsFetcher):
        fetches.append(fetcher)

    monkeypatch.setattr(ChromeSetup, 'check_browser', lambda *_: problem)
    monkeypatch.setattr(AbsFetcher, 'get_build', get_build)
    cli = Cli()
    cli.manager = ProfileManager(tmp_path)
    if problem == ABS_MISSING_HINT:
        cli._prepare_server_browser()
        assert len(fetches) == 1
    else:
        with pytest.raises(BrowserUnavailableError, match='Intel'):
            cli._prepare_server_browser()
        assert fetches == []
