from contextlib import nullcontext
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from antidetect.gui.guard import AccessGuard, ChangeMarker


def make_client(token: str | None, base_url: str = 'http://127.0.0.1:8188') -> TestClient:
    """Приложение с охраной доступа и двумя ручками: API и страница."""
    app = FastAPI()
    app.add_middleware(AccessGuard, token=token)

    @app.get('/api/ping')
    def ping() -> dict:
        return {'ok': True}

    @app.post('/api/ping')
    def reset() -> dict:
        return {'ok': True}

    @app.get('/')
    def index() -> dict:
        return {'page': True}

    @app.websocket('/cdp/{name}')
    async def cdp(websocket: WebSocket, name: str):
        await websocket.accept()
        await websocket.send_text(name)
        await websocket.close()

    return TestClient(app, base_url=base_url)


@pytest.mark.parametrize(
    ('header', 'host'),
    [
        ('127.0.0.1:8188', '127.0.0.1'),
        ('localhost', 'localhost'),
        ('[::1]:8188', '::1'),
        ('evil.example:8188', 'evil.example'),
    ],
)
def test_parse_host_strips_port(header: str, host: str):
    """Из заголовка Host берётся имя без порта, IPv6 без скобок."""
    assert AccessGuard.parse_host(header) == host


def test_guard_without_token_serves_only_localhost():
    """Без токена отвечает только localhost: чужой домен на 127.0.0.1 (DNS rebinding) получает 403."""
    assert make_client(None).get('/api/ping').status_code == 200
    assert make_client(None, base_url='http://evil.example:8188').get('/api/ping').status_code == 403


@pytest.mark.parametrize('token', [None, 's3cret'])
@pytest.mark.parametrize('place', ['iframe', 'embed'])
def test_guard_refuses_frames(token: str | None, place: str):
    """Страница с другого порта этого компьютера показывает окно в рамке, и кука токена приходит с ней: ни окна, ни API там нет."""
    client = make_client(token)
    headers = {'Sec-Fetch-Dest': place, 'Sec-Fetch-Site': 'same-site', 'Cookie': 'antidetect_token=s3cret'}
    for path in ('/', '/api/ping'):
        assert client.get(path, headers=headers).status_code == 403
        assert client.get(path, headers=headers | {'Sec-Fetch-Dest': 'document'}).status_code == 200


def test_guard_with_token_checks_header_query_cookie():
    """С токеном доступ даёт заголовок X-Token, ?token= один раз и потом кука."""
    client = make_client('s3cret', base_url='http://192.168.1.10:8188')
    assert client.get('/api/ping').status_code == 401
    assert client.get('/api/ping', headers={'X-Token': 'wrong'}).status_code == 401
    assert client.get('/api/ping', headers={'X-Token': 's3cret'}).status_code == 200
    page = client.get('/?token=s3cret')
    assert page.status_code == 200
    assert 'antidetect_token=s3cret' in page.headers['set-cookie']
    assert client.get('/').status_code == 200


@pytest.mark.parametrize('query', ['', '?token=', '?token=wrong'])
@pytest.mark.parametrize('path', ['/', '/api/ping', '/cdp/shop'])
def test_stranger_gets_no_token(path: str, query: str):
    """Окно с --token: чужой без токена, с пустым и с неверным не получает ни cookie, ни самого токена."""
    denial = make_client('s3cret', base_url='http://192.168.1.10:8188').get(f'{path}{query}')
    assert denial.status_code == 401
    assert 's3cret' not in f'{denial.headers} {denial.text}'
    assert 'set-cookie' not in denial.headers


@pytest.mark.parametrize(('query', 'has_cookie'), [('', False), ('?token=', False), ('?token=wrong', False), ('?token=s3cret', True)])
def test_open_path_gives_no_token(query: str, has_cookie: bool):
    """Наследник охраны впускает без токена: cookie с настоящим токеном всё равно только тому, кто его прислал."""

    class OpenGuard(AccessGuard):
        """Охрана, которая впускает всех."""

        def find_denial(self, **_):
            return None

    app = FastAPI()
    app.add_middleware(OpenGuard, token='s3cret')
    answer = TestClient(app).get(f'/{query}')
    assert ('s3cret' in answer.headers.get('set-cookie', '')) == has_cookie


@pytest.mark.parametrize(
    ('origin', 'status_code'),
    [
        ('http://localhost:8188', 200),
        ('http://[::1]:8188', 200),
        ('https://evil.example', 403),
        ('null', 403),
        ('http://[', 403),
        ('http://[abc]', 403),
    ],
)
def test_guard_without_token_checks_origin(origin: str, status_code: int):
    """Без токена запрос со страницы чужого сайта (заголовок Origin) получает 403, и с адресом, который не разобрать, тоже."""
    response = make_client(None).get('/api/ping', headers={'Origin': origin})
    assert response.status_code == status_code


@pytest.mark.parametrize(
    ('headers', 'status_code'),
    [
        ({'Sec-Fetch-Site': 'cross-site', 'Sec-Fetch-Dest': 'image'}, 403),
        ({'Sec-Fetch-Site': 'cross-site', 'Sec-Fetch-Dest': 'iframe'}, 403),
        ({'Sec-Fetch-Site': 'cross-site', 'Sec-Fetch-Dest': 'document'}, 200),
        ({'Sec-Fetch-Site': 'none', 'Sec-Fetch-Dest': 'document'}, 200),
        # fetch() и рамка расширения, которому доступны все сайты.
        ({'Sec-Fetch-Site': 'none', 'Sec-Fetch-Dest': 'empty'}, 403),
        ({'Sec-Fetch-Site': 'none', 'Sec-Fetch-Dest': 'iframe'}, 403),
        ({'Sec-Fetch-Site': 'same-origin', 'Sec-Fetch-Dest': 'image'}, 200),
        ({'Sec-Fetch-Site': 'cross-site', 'Sec-Fetch-Dest': 'empty', 'Origin': 'http://localhost:3000'}, 200),
    ],
)
def test_guard_hides_app_from_foreign_page(headers: dict[str, str], status_code: int):
    """Чужой сайт и расширение приходят без Origin и получают 403, ссылка и вставленный адрес открывают окно."""
    assert make_client(None).get('/', headers=headers).status_code == status_code


@pytest.mark.parametrize('path', ['/api/ping', '/cdp/shop/json/version', '/cdp'])
def test_foreign_link_opens_no_api(path: str):
    """Ссылка чужого сайта на API подняла бы браузер профиля: отказ с советом, а вставленный адрес работает."""
    client = make_client(None)
    denial = client.get(path, headers={'Sec-Fetch-Site': 'cross-site', 'Sec-Fetch-Dest': 'document'})
    assert (denial.status_code, 'Paste the address into the address bar' in denial.text) == (403, True)
    typed = client.get(path, headers={'Sec-Fetch-Site': 'none', 'Sec-Fetch-Dest': 'document'})
    assert typed.status_code != 403


@pytest.mark.parametrize('token', ['my secret; "1"', 'пароль', 'clé'])
def test_token_takes_any_characters(token: str):
    """Токен с пробелом, кавычкой или не из ASCII работает в заголовке, в ссылке и потом в куке."""
    base_url = 'http://192.168.1.10:8188'
    assert make_client(token, base_url=base_url).get('/api/ping', headers={'X-Token': token.encode()}).status_code == 200
    client = make_client(token, base_url=base_url)
    assert client.get('/', params={'token': token}).status_code == 200
    assert client.get('/api/ping').status_code == 200


@pytest.mark.parametrize(('header', 'status_code'), [(b'cl\xe9', 200), (b'cl\xc3\xa9', 200), (b'cl\xe8', 401)])
async def test_token_header_in_both_encodings(header: bytes, status_code: int):
    """Букву é токена requests шлёт в latin-1, а curl в UTF-8: подходят оба заголовка."""
    # TestClient сам переводит заголовки в UTF-8, поэтому запрос идёт мимо него.
    headers = [(b'host', b'127.0.0.1:8188'), (b'x-token', header)]
    scope = {'type': 'http', 'method': 'GET', 'path': '/api/ping', 'query_string': b'', 'headers': headers}
    send = AsyncMock()
    await make_client('clé').app(scope, AsyncMock(), send)
    assert send.await_args_list[0].args[0]['status'] == status_code


@pytest.mark.parametrize(
    ('query', 'headers', 'is_open'),
    [
        ('', {}, False),
        ('', {'X-Token': 's3cret'}, True),
        ('?token=s3cret', {}, True),
    ],
)
def test_cdp_takes_no_token_from_cookie(query: str, headers: dict[str, str], is_open: bool):
    """Кука уходит на все порты хоста: страница с порта 3000 открывала порт CDP. Окну кука нужна по-прежнему."""
    client = make_client('s3cret', base_url='http://192.168.1.10:8188')
    assert client.get('/?token=s3cret').status_code == 200
    answer = client.get(f'/cdp/shop/json/version{query}', headers=headers)
    assert (answer.status_code != 401) == is_open
    with nullcontext() if is_open else pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f'ws://192.168.1.10:8188/cdp/shop{query}', headers=headers) as websocket:
            assert websocket.receive_text() == 'shop'
    assert client.get('/').status_code == 200


@pytest.mark.parametrize(
    ('method', 'headers', 'status_code'),
    [
        ('GET', {}, 200),
        ('POST', {}, 401),
        ('POST', {'X-Token': 's3cret'}, 200),
    ],
)
def test_cookie_changes_nothing_in_api(method: str, headers: dict[str, str], status_code: int):
    """POST /api/profiles/<имя>/reset без тела слала и страница с порта 3000: кука уходит на все порты хоста."""
    client = make_client('s3cret', base_url='http://192.168.1.10:8188')
    assert client.get('/?token=s3cret').status_code == 200
    assert client.request(method, '/api/ping', headers=headers).status_code == status_code


def test_guard_closes_foreign_page_websocket():
    """Вебсокет CDP без CORS: скрипт без Origin подключается, страница чужого сайта — нет."""
    client = make_client(None)
    # TestClient берёт для вебсокета хост testserver, если адрес не полный.
    url = 'ws://127.0.0.1:8188/cdp/shop'
    with client.websocket_connect(url) as websocket:
        assert websocket.receive_text() == 'shop'
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(url, headers={'Origin': 'https://evil.example'}):
            pass


@pytest.mark.parametrize(
    ('method', 'path', 'change_count'),
    [
        ('POST', '/api/ping', 1),
        ('GET', '/api/ping', 0),
        ('GET', '/', 0),
    ],
)
def test_change_of_script_redraws_window(method: str, path: str, change_count: int):
    """Скрипт поменял что-то через API: открытое окно перерисуется сразу, а не раз в полминуты. Чтение его не трогает."""
    client = make_client(token=None)
    on_change = Mock()
    client.app.add_middleware(ChangeMarker, on_change=on_change)
    assert client.request(method, path).status_code == 200
    assert on_change.call_count == change_count
