import json
import re
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from antidetect import __version__
from antidetect.ai.service import AiService
from antidetect.ai.structures import AiRun, AiTask
from antidetect.browser import BrowserUnavailableError
from antidetect.constants import BROKEN_PROXY_URL, HEADLESS_ABS_WARNING
from antidetect.gui.api import LocalApi
from antidetect.gui.api_constants import (
    ERROR_FACT_BY_CODE,
    HISTORY_FORM_TEXT,
)
from antidetect.gui.api_structures import (
    AppInfo,
    CreateProfileRequest,
    ProfileSummary,
    ProxySummary,
)
from antidetect.gui.language import LANGUAGE
from antidetect.manager import (
    ProfileAlreadyRunningError,
    ProfileManager,
    ProfileStartCancelledError,
)
from antidetect.sticky import ExitUnavailableError
from antidetect.store import ProxyNotFoundError
from antidetect.structures import (
    ExitChange,
    ExitFailure,
    FindingCode,
    GeoInfo,
    HistoryEvent,
    ProfileCheck,
    ProfileFinding,
    ProfileStatus,
    ProxyCheck,
    SeenDevice,
    StickyStatus,
    StorageState,
)
from antidetect.warm_up.service import WarmUpService
from antidetect.warm_up.structures import WarmUpPlan, WarmUpRun
from tests.cookie_browser import SECRET, FakeBrowser, fake_launches, make_cookie
from tests.test_manager import make_session
from tests.visit_browser import (
    count_visits,
    make_visit,
    read_pages,
    write_chrome,
)

OPENAPI_PATH = Path(__file__).parents[1] / 'docs' / 'openapi.json'
GUIDE_PATH = OPENAPI_PATH.with_name('api.md')


@pytest.fixture
def manager(tmp_path) -> ProfileManager:
    """Менеджер профилей на пустой временной папке."""
    return ProfileManager(tmp_path)


@pytest.fixture
def browser(monkeypatch: pytest.MonkeyPatch) -> FakeBrowser:
    """Подставной браузер, у которого есть cookies."""
    return fake_launches(monkeypatch)


@pytest.fixture
def ai(manager) -> AiService:
    """Задачи AI automation того же приложения."""
    return AiService(manager)


@pytest.fixture
def warm_up(manager) -> WarmUpService:
    """Прогревы того же приложения."""
    return WarmUpService(manager)


@pytest.fixture
def client(manager, ai, warm_up) -> TestClient:
    """API без токена на адресе 127.0.0.1."""
    app = FastAPI()
    LocalApi(manager=manager, ai=ai, warm_up=warm_up).register(app=app, token=None)

    return TestClient(app, base_url='http://127.0.0.1:8188')


def test_openapi_file_matches_routes(client):
    """docs/openapi.json совпадает с документом, который отдаёт API."""
    served = client.get('/api/openapi.json').json()

    assert json.loads(OPENAPI_PATH.read_text(encoding='utf-8')) == served, (
        'docs/openapi.json is stale: save GET /api/openapi.json of the running app into it'
    )


def test_profile_lifecycle_without_browser(client):
    """Создание, список, остановка незапущенного и удаление по имени."""
    created = client.post('/api/profiles', json={'name': 'shop-1', 'tags': ['shop']})
    profile_id = created.json()['profile_id']

    assert created.status_code == 200
    assert created.json()['status'] == 'stopped'
    assert created.json()['cdp_path'] is None
    assert [item['name'] for item in client.get('/api/profiles').json()] == ['shop-1']
    assert client.post('/api/profiles/shop-1/stop').json()['status'] == 'stopped'
    assert client.delete('/api/profiles/shop-1').json() == {'deleted': profile_id}
    assert client.get('/api/profiles').json() == []


@pytest.mark.parametrize(
    'body',
    [
        {'name': 'shop-1', 'proxy': 'not a proxy'},
        {'name': 'taken'},
        {'name': 'shop-1', 'browser': 'chrome', 'os': 'windows'},
        {'name': 'shop-1', 'device': 'windows-rtx-9999'},
        {'name': 'shop-1', 'device': 'windows-rtx-3060', 'os': 'linux'},
    ],
)
def test_create_bad_body_answers_400(client, body: dict):
    """Прокси в чужом формате, занятое имя и невозможная личность — 400 с текстом в detail."""
    client.post('/api/profiles', json={'name': 'taken'})
    answer = client.post('/api/profiles', json=body)

    assert answer.status_code == 400
    assert isinstance(answer.json()['detail'], str)


def test_create_taken_name_adds_no_proxy(client, manager):
    """Занятое имя — 400, а прокси нового профиля не попадает в пул."""
    client.post('/api/profiles', json={'name': 'shop-1'})
    answer = client.post('/api/profiles', json={'name': 'shop-1', 'proxy': 'socks5://1.2.3.4:1080'})
    assert answer.status_code == 400
    assert manager.store.list_proxies() == []


def test_create_without_name_answers_422(client):
    """Тело без имени не проходит проверку полей."""
    answer = client.post('/api/profiles', json={'tags': []})

    assert answer.status_code == 422
    assert answer.json()['detail'][0]['loc'] == ['body', 'name']


@pytest.mark.parametrize(
    ('method', 'path'),
    [
        ('POST', '/api/profiles/missing/start'),
        ('POST', '/api/profiles/missing/stop'),
        ('DELETE', '/api/profiles/missing'),
        ('PATCH', '/api/profiles/missing'),
        ('GET', '/api/profiles/missing'),
        ('GET', '/api/profiles/missing/cookies'),
        ('PUT', '/api/profiles/missing/browsing-history'),
        ('POST', '/api/profiles/missing/clone'),
        ('POST', '/api/profiles/missing/fingerprint/renew'),
    ],
)
def test_missing_profile_answers_404(client, method: str, path: str):
    """Ручки профиля на неизвестное имя отвечают 404."""
    answer = client.request(method, path, json={} if method == 'PATCH' else None)

    assert answer.status_code == 404
    assert answer.json() == {
        'detail': 'No profile missing: GET /api/profiles lists all, PUT /api/profiles/<name> makes one',
        'code': 'profile_not_found',
    }


@pytest.mark.parametrize(
    ('error', 'status_code'),
    [
        (ProfileAlreadyRunningError('Profile shop-1 is running already'), 200),
        (BrowserUnavailableError('Google Chrome is not installed'), 500),
    ],
)
def test_start_errors(client, manager, monkeypatch, error: Exception, status_code: int):
    """Запущенный профиль возвращается как есть, сбой запуска — 500 с причиной."""

    async def fail_start(**_):
        raise error

    client.post('/api/profiles', json={'name': 'shop-1'})
    monkeypatch.setattr(manager, 'start', fail_start)
    answer = client.post('/api/profiles/shop-1/start', params={'headless': True})

    assert answer.status_code == status_code
    if status_code == 500:
        assert answer.json() == {'detail': 'Google Chrome is not installed', 'code': 'browser_missing'}


@pytest.mark.parametrize(
    ('body', 'browser', 'platform'),
    [
        ({'os': 'windows', 'seed': 77}, 'abs', 'windows'),
        ({'device': 'linux-uhd-770-i7-12700', 'seed': 77}, 'abs', 'linux'),
        ({'browser': 'abs', 'seed': 77}, 'abs', None),
    ],
)
def test_create_with_identity(client, manager, body: dict, browser: str, platform: str | None):
    """ОС, устройство и зерно из тела попадают в профиль, а браузер без явного выбора — abs."""
    created = client.post('/api/profiles', json={'name': 'shop-1'} | body).json()
    assert (created['browser'], created['os'], created['device'], created['seed']) == (browser, platform, body.get('device'), 77)
    assert manager.store.get_profile('shop-1').seed == 77


def test_update_changes_only_given_fields(client, manager):
    """PATCH меняет только переданное: прокси остаётся без поля proxy и уходит при null."""
    client.post('/api/profiles', json={'name': 'shop-1', 'proxy': 'socks5://1.2.3.4:1080', 'tags': ['old']})
    renamed = client.patch('/api/profiles/shop-1', json={'name': 'shop-2'}).json()
    assert (renamed['name'], renamed['tags']) == ('shop-2', ['old'])
    assert manager.store.get_profile('shop-2').proxy_id
    client.patch('/api/profiles/shop-2', json={'proxy': 'socks5://5.6.7.8:1080', 'tags': []})
    changed = manager.store.get_profile('shop-2')
    assert manager.store.get_proxy(changed.proxy_id).url.endswith('5.6.7.8:1080')
    assert changed.tags == []
    client.patch('/api/profiles/shop-2', json={'proxy': None})
    assert manager.store.get_profile('shop-2').proxy_id is None


@pytest.mark.parametrize('body', [{'name': 'taken'}, {'proxy': 'not a proxy', 'name': 'other'}])
def test_update_bad_body_changes_nothing(client, manager, body: dict):
    """Занятое имя и прокси в чужом формате — 400, профиль остаётся прежним."""
    client.post('/api/profiles', json={'name': 'taken'})
    client.post('/api/profiles', json={'name': 'shop-1'})
    assert client.patch('/api/profiles/shop-1', json=body).status_code == 400
    assert manager.store.get_profile('shop-1').name == 'shop-1'


def test_sticky_switch_and_template(client, manager):
    """PATCH включает сессию и ставит шаблон, сохранённый логин прокси не меняется, null убирает шаблон."""
    client.post('/api/profiles', json={'name': 'shop-1', 'proxy': 'http://bob:pw@proxy.example:80'})
    url = manager.store.list_proxies()[0].url
    assert client.get('/api/profiles/shop-1/sticky').json()['state'] == 'off'
    assert client.patch('/api/profiles/shop-1/sticky', json={'enabled': True}).json()['state'] == 'unknown'
    body = {'template': '{user}-session-{session}'}
    assert client.patch('/api/profiles/shop-1/sticky', json=body).json()['state'] == 'active'
    assert client.patch('/api/profiles/shop-1/sticky', json={}).json()['state'] == 'active'
    assert client.patch('/api/profiles/shop-1/sticky', json={'template': None}).json()['state'] == 'unknown'
    assert manager.store.list_proxies()[0].url == url


@pytest.mark.parametrize(
    ('method', 'path', 'body'),
    [
        ('PATCH', 'proxied/sticky', {'enabled': True, 'template': '{user}-session'}),
        ('PATCH', 'direct/sticky', {'enabled': True, 'template': '{user}-{session}'}),
        ('POST', 'proxied/sticky/renew', None),
        ('POST', 'direct/sticky/renew', None),
    ],
)
def test_sticky_impossible_answers_400(client, manager, method: str, path: str, body: dict | None):
    """Плохой шаблон, шаблон без прокси и новый адрес без сессии — 400 с текстом, профиль прежний."""
    client.post('/api/profiles', json={'name': 'proxied', 'proxy': 'http://bob:pw@proxy.example:80'})
    client.post('/api/profiles', json={'name': 'direct'})
    answer = client.request(method, f'/api/profiles/{path}', json=body)
    assert answer.status_code == 400
    assert isinstance(answer.json()['detail'], str)
    assert not any(profile.sticky_session for profile in manager.store.list_profiles())


def test_sticky_renew_answers_new_exit(client, manager, monkeypatch: pytest.MonkeyPatch):
    """Новый адрес: ответ содержит выход нового id сессии, логин прокси в пуле прежний."""
    client.post('/api/profiles', json={'name': 'shop-1', 'proxy': 'http://customer-bob:pw@pr.oxylabs.io:7777'})
    client.patch('/api/profiles/shop-1/sticky', json={'enabled': True})
    key = manager.store.get_profile('shop-1').sticky_key

    async def check_proxy(proxy) -> ProxyCheck:
        geo = GeoInfo(ip='203.0.113.9', country_code='DE', timezone='Europe/Berlin', source='test')

        return ProxyCheck(is_ok=True, geo=geo)

    monkeypatch.setattr(manager.locator, 'check_proxy', check_proxy)
    monkeypatch.setattr(manager.locator, 'watch_proxy', check_proxy)
    renewed = client.post('/api/profiles/shop-1/sticky/renew')
    assert renewed.status_code == 200
    assert renewed.json()['current_exit']['ip'] == '203.0.113.9'
    assert manager.store.get_profile('shop-1').sticky_key != key
    assert manager.store.list_proxies()[0].url == 'http://customer-bob:pw@pr.oxylabs.io:7777'


def test_server_link_needs_engine(client, manager):
    """Профиль со ссылкой сервера без движка: код говорит, чего не хватает, ключа ссылки в ответах нет."""
    created = client.post('/api/profiles', json={'name': 'shop-1', 'proxy': 'trojan://s3cret@203.0.113.7:443#Berlin'})
    answer = client.post('/api/profiles/shop-1/start', params={'headless': True})
    assert (answer.status_code, answer.json()['code']) == (500, 'tunnel_missing')
    [proxy] = client.get('/api/proxies').json()
    assert (proxy['address'], proxy['label']) == ('trojan://***@203.0.113.7:443', 'Berlin')
    checked = client.post(f'/api/proxies/{proxy["proxy_id"]}/check')
    assert 'Mihomo' in checked.json()['check']['error']
    assert 's3cret' not in f'{created.text}{answer.text}{checked.text}'


@pytest.mark.parametrize(
    ('failure', 'status', 'code'),
    [
        (ExitFailure.BUSY, 409, 'proxy_busy'),
        (ExitFailure.DEAD, 500, 'exit_not_changed'),
        (ExitFailure.BAD_LOGIN, 500, 'proxy_failed'),
    ],
)
def test_sticky_renew_failure_has_status(client, manager, monkeypatch, failure: ExitFailure, status: int, code: str):
    """Адрес занят открытыми профилями — 409, провайдер не дал нового — 500, причина в ответе."""
    client.post('/api/profiles', json={'name': 'shop-1'})

    async def renew_exit(_profile_id):
        raise ExitUnavailableError('No new exit', failure=failure)

    monkeypatch.setattr(manager, 'renew_exit', renew_exit)
    answer = client.post('/api/profiles/shop-1/sticky/renew')
    assert (answer.status_code, answer.json()) == (status, {'detail': 'No new exit', 'code': code})


def test_modem_of_open_profile_answers_409(client, manager):
    """Модемом пользуется открытый профиль: API адрес не меняет и называет этот профиль."""
    for name in ('shop-1', 'shop-2'):
        client.post('/api/profiles', json={'name': name, 'proxy': 'http://bob:pw@proxy.example:80'})
    proxy_id = manager.store.list_proxies()[0].proxy_id
    manager.store.update_proxy(proxy_id=proxy_id, changes={'rotate_url': 'http://modem.example/?key=token'})
    manager.determine_state(manager.store.get_profile('shop-2').profile_id).status = ProfileStatus.RUNNING
    answer = client.post('/api/profiles/shop-1/sticky/renew')
    assert answer.status_code == 409
    assert 'shop-2' in answer.json()['detail']
    assert 'token' not in answer.text


def test_reset_gives_new_exit(client, manager):
    """Сброс через API: новая сессия и ответ об адресе, с keep_exit=true сессия прежняя."""
    client.post('/api/profiles', json={'name': 'shop-1', 'proxy': 'http://customer-bob:pw@pr.oxylabs.io:7777'})
    client.patch('/api/profiles/shop-1/sticky', json={'enabled': True})
    keys = [manager.store.get_profile('shop-1').sticky_key]
    outcomes = []
    for query in ('?keep_exit=true', ''):
        answer = client.post(f'/api/profiles/shop-1/reset{query}')
        assert answer.status_code == 200
        outcomes.append((answer.json()['is_new'], answer.json()['outcome']))
        keys.append(manager.store.get_profile('shop-1').sticky_key)
    assert outcomes == [(False, 'kept'), (True, 'session')]
    assert keys[0] == keys[1] != keys[2]


@pytest.mark.parametrize(
    ('error', 'status', 'code'),
    [
        (ProfileAlreadyRunningError('shop-1 runs in another program'), 409, 'open_elsewhere'),
        (OSError('No space left'), 500, 'disk_error'),
    ],
)
def test_failed_reset_has_reason(client, manager, monkeypatch, error: Exception, status: int, code: str):
    """Данные не удалить: 409 для чужого браузера, 500 для диска, причина в ответе."""
    client.post('/api/profiles', json={'name': 'shop-1'})

    async def reset_browser_data(**_):
        raise error

    monkeypatch.setattr(manager, 'reset_browser_data', reset_browser_data)
    answer = client.post('/api/profiles/shop-1/reset')
    assert (answer.status_code, answer.json()) == (status, {'detail': str(error), 'code': code})


def test_delete_of_running_profile_refused(client, manager, monkeypatch):
    """Профиль открыт в другой программе: 409 с причиной, профиль на месте."""
    client.post('/api/profiles', json={'name': 'shop-1'})
    monkeypatch.setattr('antidetect.manager.ChromeProcess.is_running', lambda _: True)
    answer = client.delete('/api/profiles/shop-1')
    assert answer.status_code == 409
    assert answer.json()['detail'].startswith('shop-1 runs in another program')
    assert manager.store.get_profile('shop-1')


def test_sticky_of_missing_profile_answers_404(client):
    """Нет профиля — 404 у сессии и у сброса."""
    path = '/api/profiles/missing/sticky'
    answers = [client.get(path), client.patch(path, json={}), client.post(f'{path}/renew')]
    answers.append(client.post('/api/profiles/missing/reset'))
    assert [answer.status_code for answer in answers] == [404] * 4


FULL_BODY = {
    'proxy': 'socks5://bob:s3cret@203.0.113.10:1080',
    'sticky_session': True,
    'browser': 'abs',
    'os': 'windows',
    'device': 'windows-rtx-3060',
    'seed': 77,
    'fingerprint_config': {'device_memory': 16},
    'timezone': 'Europe/Paris',
    'language': 'fr_fr',
    'geolocation': False,
    'webrtc': 'disabled',
    'start_urls': ['https://example.com'],
    'window': {'width': 1440, 'height': 900},
    'lean': True,
    'extensions': False,
    'extension_names': [],
    'tags': ['shop'],
    'color': 'red',
    'notes': 'Paid until March',
}


def test_put_creates_once_then_changes(client, manager):
    """PUT: первый раз 201, повтор 200 без ошибки, непереданное остаётся, второй записи прокси нет."""
    body = {'proxy': 'socks5://bob:s3cret@203.0.113.10:1080', 'os': 'windows', 'tags': ['shop']}
    created = client.put('/api/profiles/shop-1', json=body)
    repeated = client.put('/api/profiles/shop-1', json=body)
    changed = client.put('/api/profiles/shop-1', json={'notes': 'Paid'})
    assert [answer.status_code for answer in (created, repeated, changed)] == [201, 200, 200]
    assert created.json() == repeated.json()
    assert (changed.json()['tags'], changed.json()['settings']['notes']) == (['shop'], 'Paid')
    assert changed.json()['seed'] == created.json()['seed']
    assert (len(manager.store.list_profiles()), len(manager.store.list_proxies())) == (1, 1)


@pytest.mark.parametrize('path', [
    '/api/profiles/shop-1',
    '/api/profiles/shop-1/identity',
    '/api/profiles/shop-1/history',
    '/api/profiles/shop-1/sticky',
    '/api/profiles/shop-1/warm-up',
    '/api/proxies',
    '/api/devices',
    '/api/profiles/missing',
])
def test_api_is_english_in_every_window(client, monkeypatch: pytest.MonkeyPatch, path: str):
    """Скрипты сравнивают ответы: от языка окна они не зависят."""
    client.put('/api/profiles/shop-1', json=FULL_BODY)
    english = client.get(path).json()
    monkeypatch.setattr(LANGUAGE, 'catalog', LANGUAGE.load('ru'))
    assert client.get(path).json() == english


@pytest.mark.parametrize('method', ['POST', 'PUT', 'PATCH'])
def test_every_field_is_saved(client, method: str):
    """Все поля проходят через создание, PUT и PATCH и видны в ответе под теми же именами."""
    if method == 'POST':
        shown = client.post('/api/profiles', json={'name': 'shop-1'} | FULL_BODY).json()
    else:
        client.post('/api/profiles', json={'name': 'shop-1'})
        shown = client.request(method, '/api/profiles/shop-1', json=FULL_BODY).json()
    top = {name: shown[name] for name in ('browser', 'os', 'device', 'seed', 'tags', 'color')}
    expected = FULL_BODY | {'language': 'fr-FR'}
    assert shown['proxy'] == 'socks5://bob:***@203.0.113.10:1080'
    assert top | shown['settings'] == {name: value for name, value in expected.items() if name != 'proxy'}


def test_null_returns_to_automatic(client):
    """null снимает прокси, ОС, устройство, пояс, язык и окно, а seed не трогает."""
    client.post('/api/profiles', json={'name': 'shop-1'} | FULL_BODY)
    names = ('proxy', 'os', 'device', 'timezone', 'language', 'window')
    shown = client.patch('/api/profiles/shop-1', json=dict.fromkeys(names)).json()
    assert [shown[name] for name in ('proxy', 'proxy_id', 'os', 'device', 'seed')] == [None, None, None, None, 77]
    assert [shown['settings'][name] for name in ('timezone', 'language', 'window')] == [None, None, None]


@pytest.mark.parametrize(('body', 'loc', 'text'), [
    ({'proxy_url': 'socks5://bob:s3cret@203.0.113.10:1080'}, ['body', 'proxy_url'], 'Known: browser, color, device'),
    ({'timezone': 'Europe/Pariss'}, ['body', 'timezone'], 'Write one like Europe/Berlin'),
    ({'language': 'French'}, ['body', 'language'], 'Write one like fr-CA'),
    ({'webrtc': 'off'}, ['body', 'webrtc'], 'proxy_only'),
    ({'color': '#ff0000'}, ['body', 'color'], "'teal', 'orange'"),
    ({'window': {'width': 1440}}, ['body', 'window', 'height'], 'Field required'),
    ({'seed': 0}, ['body', 'seed'], 'greater than or equal to 1'),
])
def test_wrong_field_answers_422(client, manager, body: dict, loc: list[str], text: str):
    """Опечатка и плохое значение: 422 называет поле и не повторяет значение, профиля нет."""
    answer = client.put('/api/profiles/shop-1', json=body)
    assert (answer.status_code, answer.json()['code']) == (422, 'invalid_request')
    assert answer.json()['detail'][0]['loc'] == loc
    assert text in answer.json()['detail'][0]['msg']
    assert 's3cret' not in answer.text
    assert manager.store.list_profiles() == []


def test_unknown_field_answers_422(client):
    """Опечатка в имени поля не проходит молча ни по одному пути с телом JSON: ответ называет известные имена."""
    for path, operations in client.get('/api/openapi.json').json()['paths'].items():
        bodies = {method: operation['requestBody']['content'] for method, operation in operations.items() if 'requestBody' in operation}
        for method in (name for name, content in bodies.items() if 'application/json' in content):
            answer = client.request(method, re.sub(r'{.*?}', 'none', path), json={'enabeld': True})
            assert (path, answer.status_code) == (path, 422)
            assert 'Unknown name. Known: ' in answer.text, path


@pytest.mark.parametrize(('method', 'path', 'body', 'loc'), [
    ('PATCH', 'profiles/shop-1', '{"notes": "Shop \\ud83d"}', ['body', 'notes']),
    ('PATCH', 'profiles/shop-1/sticky', '{"template": "{session}\\ud83d"}', ['body', 'template']),
    ('POST', 'proxies', '{"proxies": ["203.0.113.11:1080"], "tags": ["\\ud83d"]}', ['body', 'tags', 0]),
    ('PATCH', 'proxies/{proxy_id}', '{"label": "Berlin \\ud83d"}', ['body', 'label']),
    ('POST', 'runs', '{"prompt": "\\ud83d", "profiles": ["shop-1"]}', ['body', 'prompt']),
])
def test_half_of_emoji_answers_422(client, method: str, path: str, body: str, loc: list[str | int]):
    """Скрипт обрезал текст посреди эмодзи. С такой меткой прокси не открывались ни их список, ни само окно."""
    profile = client.put('/api/profiles/shop-1', json={'proxy': '203.0.113.10:1080'}).json()
    before = client.get('/api/proxies').json()
    answer = client.request(
        method,
        f'/api/{path.format(**profile)}',
        content=body,
        headers={'Content-Type': 'application/json'},
    )
    assert (answer.status_code, answer.json()['detail'][0]['loc']) == (422, loc)
    assert client.get('/api/proxies').json() == before


def test_body_without_json_header_explained(client):
    """Тело без Content-Type: application/json: ответ говорит, какой заголовок добавить."""
    answer = client.put('/api/profiles/shop-1', content='{"os": "windows"}', headers={'Content-Type': 'text/plain'})
    assert answer.status_code == 422
    assert 'Content-Type: application/json' in answer.json()['detail'][0]['msg']


@pytest.mark.parametrize(('method', 'path', 'content', 'text'), [
    ('PUT', 'profiles/shop-1', "'{tags:", 'This is not JSON: Expecting value'),
    ('PUT', 'profiles/shop-1', '["shop"]', 'Send a JSON object with the header Content-Type: application/json'),
    ('PUT', 'profiles/shop-1', '{"window": "1440x900"}', 'Input should be a JSON object'),
    ('POST', 'proxies', '', 'Send a JSON object with the header Content-Type: application/json'),
    ('POST', 'runs', '{}', 'Send prompt with what to do, or task with the name of one'),
])
def test_wrong_body_explained(client, method: str, path: str, content: str, text: str):
    """cmd.exe не знает одинарных кавычек, и curl шлёт обрывок JSON. Совет про заголовок только всему телу."""
    answer = client.request(method, f'/api/{path}', content=content, headers={'Content-Type': 'application/json'})
    assert answer.status_code == 422
    assert answer.json()['detail'][0]['msg'].startswith(text)


def test_put_makes_profile_without_body(client):
    """curl -X PUT без тела создаёт профиль с настройками по умолчанию, второй такой же запрос его не меняет."""
    created, repeated = (client.put('/api/profiles/shop-1') for _ in range(2))
    assert (created.status_code, repeated.status_code) == (201, 200)
    assert repeated.json() == created.json()


@pytest.mark.parametrize(('address', 'body', 'headless'), [
    ('start', {'headless': True}, True),
    ('start', {'headless': 'virtual', 'other': [1]}, 'virtual'),
    ('start?headless=false', {'headless': True}, False),
    ('start', {'headless': None}, False),
    ('start', ['headless'], False),
])
def test_start_takes_parameters_of_body(client, manager, monkeypatch, address: str, body: object, headless: object):
    """{"headless": true} в теле пропадал молча, и браузер открывался с окном. Адрес главнее тела."""
    start = AsyncMock(side_effect=ProfileStartCancelledError('stopped'))
    monkeypatch.setattr(manager, 'start', start)
    client.put('/api/profiles/shop-1')
    client.post(f'/api/profiles/shop-1/{address}', json=body)
    assert start.await_args.kwargs['headless'] == headless


@pytest.mark.parametrize('content', [b'', b'{', b'\xff', b'[' * 200_000])
def test_odd_body_of_path_without_one_ignored(client, content: bytes):
    """Путь, который тела не ждёт, не падает на любом: ни на обрывке, ни на скобках без конца."""
    client.put('/api/profiles/shop-1')
    assert client.post('/api/profiles/shop-1/stop', content=content).status_code == 200


def test_lists_saved_as_window_saves_them(client):
    """Пробелы вокруг меток и адресов, пустые строки и повторы не сохраняются: по ' shop' ничего не найти."""
    given = {'tags': [' shop', 'shop', ''], 'start_urls': ['https://a.example ', '  ']}
    shown = client.put('/api/profiles/shop-1', json=given).json()
    added = client.post('/api/proxies', json={'proxies': ['203.0.113.10:1080'], 'tags': ['de ', '']}).json()
    assert (shown['tags'], shown['settings']['start_urls']) == (['shop'], ['https://a.example'])
    assert added['proxies'][0]['tags'] == ['de']


@pytest.mark.parametrize('proxy', [
    'bob:s3cret', 'socks5://bob:s3cret@', 'socks5://bob:***@203.0.113.10:1080', 'trojan://***@203.0.113.10:443',
])
def test_bad_proxy_hides_password(client, manager, proxy: str):
    """Негодный прокси и скрытый пароль из ответа API: 400 без самого адреса, ничего не создано."""
    answer = client.put('/api/profiles/shop-1', json={'proxy': proxy})
    assert (answer.status_code, answer.json()['code']) == (400, 'bad_proxy')
    assert 'proxy_id' in answer.json()['detail']
    assert 's3cret' not in answer.text
    assert (manager.store.list_profiles(), manager.store.list_proxies()) == ([], [])


def test_proxy_by_id(client):
    """proxy_id из ответа годится вместо адреса для второго профиля."""
    first = client.put('/api/profiles/shop-1', json={'proxy': '203.0.113.10:1080:bob:s3cret'}).json()
    second = client.put('/api/profiles/shop-2', json={'proxy': first['proxy_id']}).json()
    assert second['proxy_id'] == first['proxy_id']
    assert 's3cret' not in json.dumps([first, second])


@pytest.mark.parametrize(('query', 'names'), [
    ('', ['a', 'b', 'c']),
    ('?tag=shop', ['a', 'b']),
    ('?tag=shop&tag=paid', ['b']),
    ('?status=running', ['c']),
    ('?status=running&status=stopped', ['a', 'b', 'c']),
    ('?status=running&tag=shop', []),
])
def test_list_filters(client, manager, query: str, names: list[str]):
    """Список по состоянию (любое из названных) и меткам (все названные)."""
    for name, tags in (('a', ['shop']), ('b', ['shop', 'paid']), ('c', [])):
        client.put(f'/api/profiles/{name}', json={'tags': tags})
    manager.determine_state(manager.store.get_profile('c').profile_id).status = ProfileStatus.RUNNING
    assert sorted(item['name'] for item in client.get(f'/api/profiles{query}').json()) == names


@pytest.mark.parametrize(('path', 'known'), [('?tags=shop', 'status, tag'), ('/shop-1?full=true', 'none')])
def test_unknown_parameter_answers_422(client, path: str, known: str):
    """Опечатка в фильтре не возвращает молча все профили."""
    client.put('/api/profiles/shop-1', json={})
    answer = client.get(f'/api/profiles{path}')
    assert (answer.status_code, answer.json()['code']) == (422, 'invalid_request')
    assert answer.json()['detail'][0]['msg'] == f'Unknown name. Known: {known}'


@pytest.mark.parametrize(('level', 'status'), [('off', 200), (None, 200), ('careful', 422)])
def test_settings_of_3_0_come_back(client, level: str | None, status: int):
    """3.0.1 отдавала save_traffic в settings каждого профиля: сохранённые настройки с "off" годятся и сейчас."""
    source = client.put('/api/profiles/shop-1', json={'language': 'fr-FR', 'notes': 'warm'}).json()
    saved = source['settings'] | {'save_traffic': level}
    answers = [
        client.put('/api/profiles/shop-2', json=saved),
        client.patch('/api/profiles/shop-1', json=saved),
        client.post('/api/profiles', json={'name': 'shop-3'} | saved),
    ]
    assert [answer.status_code // 100 for answer in answers] == [status // 100] * 3
    if status == 200:
        assert [answer.json()['settings'] for answer in answers] == [source['settings']] * 3


def test_clone_takes_settings(client):
    """Копия: настройки и прокси те же, seed свой, имя своё или следующее по счёту."""
    source = client.post('/api/profiles', json={'name': 'shop-1', 'os': 'windows', 'proxy': '203.0.113.10:1080'}).json()
    numbered = client.post('/api/profiles/shop-1/clone').json()
    named = client.post('/api/profiles/shop-1/clone', json={'name': 'other'}).json()
    taken = client.post('/api/profiles/shop-1/clone', json={'name': 'other'})
    typo = client.post('/api/profiles/shop-1/clone', json={'nme': 'other'})
    assert (numbered['name'], named['name'], taken.status_code) == ('shop-1 2', 'other', 400)
    assert typo.json()['detail'][0]['msg'] == 'Unknown name. Known: name'
    assert (named['os'], named['proxy_id']) == ('windows', source['proxy_id'])
    assert len({source['seed'], numbered['seed'], named['seed']}) == 3
    assert len(client.get('/api/profiles').json()) == 3


@pytest.mark.parametrize('path', ['fingerprint/renew', 'reset?new_fingerprint=true'])
def test_new_fingerprint(client, path: str):
    """Новый отпечаток: новый seed и устройство из него, ОС та же, а у Chrome его нет, и это 400."""
    client.post('/api/profiles', json={'name': 'shop-1', 'device': 'windows-rtx-3060', 'seed': 77})
    client.post('/api/profiles', json={'name': 'plain', 'browser': 'chrome'})
    assert client.post(f'/api/profiles/shop-1/{path}').status_code == 200
    changed = client.get('/api/profiles/shop-1').json()
    refused = client.post(f'/api/profiles/plain/{path}')
    assert (changed['os'], changed['device'], changed['seed'] == 77) == ('windows', None, False)
    assert (refused.status_code, refused.json()['code']) == (400, 'bad_identity')
    assert 'plain runs on chrome' in refused.json()['detail']


def test_throwaway_needs_no_name(client, manager):
    """Одноразовый профиль называется сам, его прокси помечен, а обычное добавление метку снимает."""
    body = {'throwaway': True, 'os': 'windows', 'proxy': '203.0.113.10:1080:bob:pw'}
    shown = client.post('/api/profiles', json=body).json()
    assert (shown['name'], shown['throwaway']) == (f'Throwaway {shown["profile_id"]}', True)
    assert manager.store.list_proxies()[0].throwaway
    client.put('/api/profiles/shop-1', json={'proxy': '203.0.113.10:1080:bob:pw'})
    assert not manager.store.list_proxies()[0].throwaway


@pytest.mark.parametrize('name', ['', '   ', None])
def test_blank_name_answers_422(client, name: str | None):
    """Пустое имя обычного профиля не проходит."""
    answer = client.post('/api/profiles', json={'name': name})
    assert (answer.status_code, answer.json()['detail'][0]['loc']) == (422, ['body', 'name'])


@pytest.mark.parametrize(('method', 'path', 'status', 'code', 'text'), [
    ('GET', '/api/profile/shop-1', 404, 'path_not_found', '/api/openapi.json'),
    ('GET', '/api/profiles/shop-1/start', 405, 'method_not_allowed', 'takes POST, not GET'),
    ('GET', '/cdp/shop-1?start=true', 426, 'websocket_only', "connect_over_cdp('ws://127.0.0.1:8188/cdp/shop-1')"),
])
def test_wrong_address_explained(client, method: str, path: str, status: int, code: str, text: str):
    """Чужой путь, не тот метод и вебсокет без рукопожатия: JSON с кодом и подсказкой."""
    answer = client.request(method, path)
    assert (answer.status_code, answer.json()['code']) == (status, code)
    assert text in answer.json()['detail']


def test_no_get_changes_anything(client, manager, ai, warm_up, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """
    Картинка с адресом API на чужом сайте приходит без Origin и проходит охрану, поэтому ни один GET
    ничего не создаёт, не запускает и не пишет на диск.
    """
    client.put('/api/profiles/shop-1', json={'os': 'windows', 'proxy': '203.0.113.10:1080:bob:pw'})
    profile_id = manager.store.get_profile('shop-1').profile_id
    warm_up.run_by_profile[profile_id] = WarmUpRun(profile_id=profile_id, profile_name='shop-1', plan=WarmUpPlan())
    monkeypatch.setattr(manager, 'start', None)
    monkeypatch.setattr(manager, 'stop', None)
    task = AiTask(prompt='Log in')
    run = AiRun(task_id=task.task_id, profile_id='p1', profile_name='shop-1', model='m', status='done', files=['bill.pdf'])
    ai.save_task(task)
    ai._save_run(run)
    ai.get_files_folder(run).mkdir()
    (ai.get_files_folder(run) / 'bill.pdf').write_bytes(b'%PDF')
    name_by_place = {
        '{reference}': 'shop-1',
        '{proxy_id}': manager.store.list_proxies()[0].proxy_id,
        '{run_id}': run.run_id,
        '{name}': 'bill.pdf',
    }
    before = {path: path.read_bytes() for path in tmp_path.rglob('*') if path.is_file()}
    paths = [
        re.sub(r'{\w+}', lambda place: name_by_place[place.group()], path)
        for path, operations in client.get('/api/openapi.json').json()['paths'].items()
        if 'get' in operations
    ]
    assert len(paths) >= 3
    # У закрытого профиля страницы нет.
    assert {(client.get(path).status_code, '/page' in path) for path in paths} == {(200, False), (409, True)}
    for path in ('/cdp?os=windows&start=true&proxy=203.0.113.20:1080:bob:pw', '/cdp/shop-1?start=true'):
        assert client.get(path).status_code == 426
    assert {path: path.read_bytes() for path in tmp_path.rglob('*') if path.is_file()} == before
    assert len(manager.store.list_profiles()) == 1


def test_connect_url_of_open_profile(client, manager, monkeypatch: pytest.MonkeyPatch):
    """connect_url: адрес реле на хосте запроса у открытого с CDP, иначе null."""
    profile_id = client.put('/api/profiles/shop-1', json={}).json()['profile_id']
    session = make_session(manager.store.data_path, manager.store.get_profile('shop-1'), pages=[], headless=True)
    assert client.get('/api/profiles/shop-1').json()['connect_url'] is None
    manager.determine_state(profile_id).session = session
    assert client.get('/api/profiles/shop-1').json()['connect_url'] is None
    session.cdp_url = 'ws://127.0.0.1:53110/devtools/browser/1'
    shown = client.get('/api/profiles/shop-1', headers={'Host': 'localhost:9000'}).json()
    assert shown['connect_url'] == f'ws://localhost:9000/cdp/{profile_id}'
    assert (shown['cdp_path'], shown['headless']) == (f'/cdp/{profile_id}', True)


def test_open_profile_shows_warnings(client, manager, abs_state):
    """Мак без abs: Google Chrome без окна заметен сайтам, ответ говорит об этом и даёт команду загрузки abs."""
    abs_state(has_abs=False)
    profile_id = client.put('/api/profiles/shop-1', json={}).json()['profile_id']
    assert client.get('/api/profiles/shop-1').json()['warnings'] == []
    manager.determine_state(profile_id).session = make_session(
        manager.store.data_path, manager.store.get_profile('shop-1'), pages=[], headless=True,
    )
    shown = client.get('/api/profiles/shop-1').json()
    assert (shown['browser'], shown['warnings']) == ('chrome', [HEADLESS_ABS_WARNING])


def test_failed_start_is_shown(client, manager, monkeypatch: pytest.MonkeyPatch):
    """Причина последнего неудачного старта видна в профиле, у остальных error пустой."""
    client.put('/api/profiles/shop-1', json={})
    assert client.get('/api/profiles/shop-1').json()['error'] is None

    async def launch(**_):
        raise BrowserUnavailableError('Google Chrome is not installed')

    monkeypatch.setattr(manager, '_launch', launch)
    client.post('/api/profiles/shop-1/start')
    shown = client.get('/api/profiles/shop-1').json()
    assert (shown['status'], shown['error']) == ('failed', 'Google Chrome is not installed')


ROTATE_URL = 'https://modem.example/rotate?key=t0ken'


def test_proxies_added_in_bulk(client, manager):
    """Пачка в разных форматах: повтор не создаёт второй записи, негодные строки возвращаются, паролей нет."""
    body = {
        'proxies': ['203.0.113.10:1080:bob:s3cret', 'socks5://ann:s3cret@203.0.113.11:1080', 'not a proxy', '# note'],
        'tags': ['mobile'],
    }
    added = client.post('/api/proxies', json=body).json()
    again = client.post('/api/proxies', json=body).json()
    assert added['bad_lines'] == [{'line': 3, 'text': 'not***'}]
    assert [item['proxy_id'] for item in added['proxies']] == [item['proxy_id'] for item in again['proxies']]
    assert [item['address'] for item in added['proxies']] == [
        'http://bob:***@203.0.113.10:1080', 'socks5://ann:***@203.0.113.11:1080',
    ]
    assert len(manager.store.list_proxies()) == 2
    refused = client.post('/api/proxies', json={'proxies': ['bob:s3cret']})
    assert (refused.status_code, refused.json()['code']) == (400, 'bad_proxy')
    assert 's3cret' not in json.dumps([added, client.get('/api/proxies').json(), refused.json()])


def test_line_that_is_no_proxy_is_listed(client, manager):
    """Строка 'bob:s3cret@shop.example/list:80' из старой версии: список прокси открывается, пароля в нём нет."""
    entry = manager.store.add_proxies(proxies=[manager.store.parser.parse('203.0.113.10:1080')], tags=[])[0]
    entry.url = 'http://bob:s3cret@shop.example/list:80'
    answer = client.get('/api/proxies')
    assert (answer.status_code, answer.json()[0]['address']) == (200, BROKEN_PROXY_URL)
    assert 's3cret' not in answer.text


def test_proxy_lifecycle(client, manager):
    """Правка, список по метке, занятый адрес, отказ удалить прокси профиля и удаление свободного."""
    first, second = client.post('/api/proxies', json={
        'proxies': [f'203.0.113.10:1080:bob:pw[{ROTATE_URL}]', '203.0.113.11:1080'],
    }).json()['proxies']
    profile_id = client.put('/api/profiles/shop-1', json={'proxy': first['proxy_id']}).json()['profile_id']
    path = f'/api/proxies/{first["proxy_id"]}'
    changed = client.patch(path, json={
        'label': 'Berlin', 'tags': ['mobile'], 'proxy': 'socks5://bob:pw@203.0.113.12:1080',
    }).json()
    assert (changed['label'], changed['address']) == ('Berlin', 'socks5://bob:***@203.0.113.12:1080')
    assert (changed['has_rotate_url'], changed['profile_ids']) == (True, [profile_id])
    assert 't0ken' not in client.get('/api/proxies').text
    assert client.patch(path, json={'rotate_url': None}).json()['has_rotate_url'] is False
    assert [item['proxy_id'] for item in client.get('/api/proxies?tag=mobile').json()] == [first['proxy_id']]
    assert client.get(path).json() == client.get('/api/proxies?tag=mobile').json()[0]
    refusals = [
        client.patch(path, json={'proxy': '203.0.113.11:1080'}),
        client.patch(path, json={'rotate_url': 'modem'}),
        client.patch(path, json={'sticky_template': '{user}'}),
        client.delete(path),
        client.get('/api/proxies/missing'),
    ]
    assert [(answer.status_code, answer.json()['code']) for answer in refusals] == [
        (400, 'proxy_taken'), (422, 'invalid_request'), (400, 'bad_template'), (409, 'proxy_in_use'),
        (404, 'proxy_not_found'),
    ]
    assert 'shop-1' in refusals[3].json()['detail']
    assert client.delete(f'/api/proxies/{second["proxy_id"]}').json() == {'deleted': second['proxy_id']}
    assert len(manager.store.list_proxies()) == 1


@pytest.mark.parametrize(('body', 'checked_count'), [(None, 2), ({'proxy_ids': None}, 2), ({'proxy_ids': []}, 0)])
def test_proxies_checked(client, manager, monkeypatch: pytest.MonkeyPatch, body: dict | None, checked_count: int):
    """Проверка всех или названных: мёртвый прокси это ответ с причиной, а не ошибка HTTP."""

    async def check_proxy(proxy) -> ProxyCheck:
        if proxy.host == '203.0.113.11':
            return ProxyCheck(is_ok=False, error='timeout', failure=ExitFailure.DOWN)

        geo = GeoInfo(ip='203.0.113.9', country_code='DE', timezone='Europe/Berlin', source='test')

        return ProxyCheck(is_ok=True, geo=geo, latency_ms=412)

    monkeypatch.setattr(manager.locator, 'check_proxy', check_proxy)
    monkeypatch.setattr(manager.locator, 'watch_proxy', check_proxy)
    ids = [
        item['proxy_id']
        for item in client.post('/api/proxies', json={'proxies': ['203.0.113.10:1', '203.0.113.11:1']}).json()['proxies']
    ]
    assert len(client.post('/api/proxies/check', json=body).json()) == checked_count
    checks = [client.post(f'/api/proxies/{proxy_id}/check').json()['check'] for proxy_id in ids]
    assert [(check['is_ok'], check['ip'], check['error']) for check in checks] == [
        (True, '203.0.113.9', None), (False, None, 'timeout'),
    ]
    missing = client.post('/api/proxies/check', json={'proxy_ids': ['missing']})
    assert (missing.status_code, missing.json()['code']) == (404, 'proxy_not_found')


@pytest.mark.parametrize(('asn', 'network', 'is_known'), [
    (24940, 'Hetzner Online GmbH', True),
    (3320, 'Deutsche Telekom AG', False),
    (None, None, False),
])
def test_proxy_names_owner_of_network(client, manager, asn: int | None, network: str | None, is_known: bool):
    """В проверке прокси владелец сети и дата-центр ли это по таблице, у старой проверки владельца нет."""
    proxy_id = client.post('/api/proxies', json={'proxies': ['203.0.113.10:1']}).json()['proxies'][0]['proxy_id']
    geo = GeoInfo(ip='203.0.113.9', country_code='DE', timezone='Europe/Berlin', asn=asn, network=network)
    manager.store.save_proxy_check(proxy_id=proxy_id, check=ProxyCheck(is_ok=True, geo=geo))
    check = client.get(f'/api/proxies/{proxy_id}').json()['check']
    assert (check['asn'], check['network'], check['is_known_data_center']) == (asn, network, is_known)


def test_rotate_without_link_refused(client):
    """У прокси нет ссылки смены IP: 400, ничего не спрашивали."""
    proxy_id = client.post('/api/proxies', json={'proxies': ['203.0.113.10:1']}).json()['proxies'][0]['proxy_id']
    answer = client.post(f'/api/proxies/{proxy_id}/rotate')
    assert (answer.status_code, answer.json()['code']) == (400, 'no_other_exit')


def test_info_names_browsers(client, monkeypatch: pytest.MonkeyPatch):
    """Версия и браузеры: у неготового причина, у готового версия, папок пользователя в ответе нет."""
    monkeypatch.setattr('antidetect.browser.ChromeSetup.is_chromium_ready', lambda _: True)
    monkeypatch.setattr('antidetect.abs_install.AbsInstallation.determine_target', lambda _: 'macos-arm64')
    info = client.get('/api/info').json()
    browsers = {item['browser']: item for item in info['browsers']}
    assert info['version'] == __version__
    assert set(browsers) == {'abs', 'chrome', 'chromium'}
    assert (browsers['abs']['is_ready'], browsers['abs']['version']) == (False, None)
    assert 'antidetect abs install' in browsers['abs']['problem']
    assert browsers['chromium']['is_ready']
    assert browsers['chromium']['version'].count('.') == 3
    assert set(info) == {'version', 'browsers', 'default_browser'}


@pytest.mark.parametrize(('has_abs', 'browser'), [(True, 'abs'), (False, 'chrome')])
def test_new_profile_takes_default_browser(client, abs_state, has_abs: bool, browser: str):
    """Профиль без браузера получает тот, который назван в /api/info: abs, если он уже скачан."""
    abs_state(has_abs=has_abs)
    assert client.get('/api/info').json()['default_browser'] == browser
    assert client.post('/api/profiles', json={'name': 'shop-1'}).json()['browser'] == browser
    chosen = client.put('/api/profiles/shop-1', json={'browser': 'chromium'}).json()
    assert (chosen['browser'], client.put('/api/profiles/shop-1', json={}).json()['browser']) == ('chromium',) * 2


def test_extension_of_one_profile(client, manager: ProfileManager):
    """Расширение выбирается по имени из списка: в списке видно, кто его грузит, а null возвращает все общие."""
    store = manager.store
    for path in (store.extensions_path / 'ads', store.picked_extensions_path / 'sample-wallet'):
        path.mkdir(parents=True)
        manifest = {'manifest_version': 3, 'name': path.name, 'version': '1.2.0', 'permissions': ['storage'], 'host_permissions': ['https://*/*']}
        (path / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
    (store.extensions_path / 'ads' / 'manifest.json').write_text('{', encoding='utf-8')
    shop = client.post('/api/profiles', json={'name': 'shop', 'extension_names': ['sample-wallet']}).json()
    other = client.post('/api/profiles', json={'name': 'other'}).json()
    assert (shop['settings']['extension_names'], shop['settings']['extensions']) == (['sample-wallet'], True)
    ads, wallet = client.get('/api/extensions').json()
    assert (ads['name'], ads['every_profile'], ads['profile_ids'], ads['extension_id']) == ('ads', True, [other['profile_id']], None)
    assert ads['problem'] == 'manifest.json is broken at line 1.'
    assert (wallet['every_profile'], wallet['profile_ids'], wallet['problem']) == (False, [shop['profile_id']], None)
    assert wallet['permissions'] == ['storage', 'https://*/*']
    refused = client.patch('/api/profiles/shop', json={'extension_names': ['sample-walet'], 'notes': 'x'})
    assert (refused.status_code, refused.json()['code']) == (400, 'bad_extension')
    assert refused.json()['detail'] == 'The app has no extension "sample-walet". It has: ads, sample-wallet'
    assert client.get('/api/profiles/shop').json()['settings']['notes'] == ''
    changed = client.patch('/api/profiles/shop', json={'extension_names': None}).json()
    assert (changed['settings']['extension_names'], changed['settings']['extensions']) == (None, True)


def test_devices_fit_profiles(client):
    """Любое имя из списка устройств принимает профиль, фильтр по ОС оставляет свои."""
    devices = client.get('/api/devices?os=windows').json()
    assert {item['os'] for item in devices} == {'windows'}
    assert len(devices) < len(client.get('/api/devices').json())
    shown = client.put('/api/profiles/shop-1', json={'device': devices[0]['name']}).json()
    assert (shown['os'], shown['device']) == ('windows', devices[0]['name'])


def test_identity_without_browser(client, manager, host_mac: Callable):
    """Личность закрытого профиля: ключи abs, место последней проверки прокси и строки карточки."""
    host_mac()
    client.put('/api/profiles/shop-1', json={
        'device': 'windows-rtx-3060', 'seed': 77, 'proxy': '203.0.113.10:1080',
    })
    geo = GeoInfo(ip='203.0.113.9', country_code='DE', timezone='Europe/Berlin', city='Berlin', source='test')
    manager.store.save_proxy_check(
        proxy_id=manager.store.list_proxies()[0].proxy_id,
        check=ProxyCheck(is_ok=True, geo=geo),
    )
    identity = client.get('/api/profiles/shop-1/identity').json()
    assert (identity['fingerprint']['seed'], identity['fingerprint']['platform']) == (77, 'windows')
    assert 'RTX 3060' in identity['fingerprint']['gpu_renderer']
    assert not {'fonts', 'font_aliases'} & set(identity['fingerprint'])
    assert (identity['timezone'], identity['languages'][0]) == ('Europe/Berlin', 'de-DE')
    assert identity['exit']['ip'] == '203.0.113.9'
    assert {'Device', 'Graphics', 'Place', 'Time zone', 'WebRTC'} <= {line['title'] for line in identity['summary']}
    client.put('/api/profiles/plain', json={'browser': 'chromium'})
    plain = client.get('/api/profiles/plain/identity').json()
    assert (plain['fingerprint'], plain['exit'], plain['timezone']) == ({}, None, None)


def test_identity_of_deleted_proxy(client, manager):
    """Прокси профиля удалён в окне: личность не выдаёт адрес компьютера за нужный, а называет причину."""
    client.put('/api/profiles/shop-1', json={'proxy': '203.0.113.10:1080'})
    manager.store.delete_proxies([manager.store.list_proxies()[0].proxy_id])
    answer = client.get('/api/profiles/shop-1/identity')
    assert (answer.status_code, answer.json()['code']) == (500, 'proxy_gone')
    shown = client.get('/api/profiles/shop-1').json()
    assert (shown['proxy'], shown['proxy_id'] is None) == (None, False)


@pytest.mark.parametrize(('query', 'status'), [
    ('', 200),
    ('?status=stopped', 200),
    ('?status=running&status=starting&timeout_s=0.05', 408),
    ('?timeout_s=99999', 422),
])
def test_wait_answers(client, query: str, status: int):
    """Состояние уже наступило: ответ сразу. Не наступило за срок: 408 с нынешним состоянием."""
    client.put('/api/profiles/shop-1', json={})
    answer = client.get(f'/api/profiles/shop-1/wait{query}')
    assert answer.status_code == status
    if status == 408:
        assert answer.json() == {
            'detail': 'shop-1 is stopped after 0.05 seconds, not running or starting',
            'code': 'wait_timeout',
        }


def test_wait_for_deleted_profile(client, manager, monkeypatch):
    """Профиль удалили, пока его ждали: 404, а не «shop-1 is stopped»."""
    client.put('/api/profiles/shop-1')
    profile = manager.store.get_profile('shop-1')
    monkeypatch.setattr(manager, 'wait_status', AsyncMock(
        side_effect=lambda **_: manager.store.delete_profile(profile.profile_id),
    ))
    answer = client.get('/api/profiles/shop-1/wait?status=running')
    assert (answer.status_code, answer.json()['code']) == (404, 'profile_not_found')


def test_taken_name_says_what_to_do(client):
    """Второй POST с тем же именем: ответ называет путь, который меняет сохранённый профиль."""
    client.put('/api/profiles/shop-1')
    answer = client.post('/api/profiles', json={'name': 'shop-1'})
    assert (answer.status_code, answer.json()['code']) == (400, 'name_taken')
    assert 'PUT /api/profiles/<name>' in answer.json()['detail']


@pytest.mark.parametrize(('path', 'name'), [('/llms.txt', 'index_path'), ('/llms-full.txt', 'guide_path')])
def test_guide_has_address_of_app(manager, tmp_path: Path, path: str, name: str):
    """Короткая страница и весь гайд идут обычным текстом с тем адресом, по которому приложение открыли."""
    api = LocalApi(manager=manager, ai=AiService(manager), warm_up=WarmUpService(manager))
    text_path = tmp_path / 'agents.md'
    text_path.write_text('# Guide — start\nhttp://127.0.0.1:8188/api/info\n', encoding='utf-8')
    setattr(api, name, text_path)
    app = FastAPI()
    api.register(app=app, token=None)
    answer = TestClient(app, base_url='http://localhost:9000').get(path)
    assert answer.text == '# Guide — start\nhttp://localhost:9000/api/info\n'
    assert answer.headers['content-type'] == 'text/plain; charset=utf-8'


def test_every_operation_is_described(client):
    """У каждой операции контракта есть описание, примеры полей и ошибки с кодами."""
    document = client.get('/api/openapi.json').json()
    for path, operations in document['paths'].items():
        for method, operation in operations.items():
            name = f'{method} {path}'
            assert operation['summary'], name
            assert operation['description'], name
            for status in ('401', '403', '422'):
                assert operation['responses'][status]['content']['application/json']['examples'], name
    codes = document['components']['schemas']['ErrorCode']['enum']
    assert sorted(codes) == sorted(code.value for code in ERROR_FACT_BY_CODE)


def test_guide_lists_whole_contract(client):
    """docs/api.md называет каждый путь, каждое поле профиля и каждый код ошибки с его статусом."""
    guide = GUIDE_PATH.read_text(encoding='utf-8')
    document = client.get('/api/openapi.json').json()
    rows = [
        *(f'| `{method.upper()} {path}` |' for path, operations in document['paths'].items() for method in operations),
        *(f'| `{name}` |' for name in CreateProfileRequest.model_fields),
        *(f'| `{code.value}` | {fact.status_code} |' for code, fact in ERROR_FACT_BY_CODE.items()),
    ]
    assert [row for row in rows if row not in guide] == []


@pytest.mark.parametrize(('heading', 'model'), [
    ('### Choose the device', AppInfo),
    ('### See what sites saw', HistoryEvent),
    ('### Move cookies', StorageState),
    ('## The profile', ProfileSummary),
    ('## The proxy', ProxySummary),
    ('## Reset', ExitChange),
    ('## Sticky session (experimental)', StickyStatus),
])
def test_guide_answer_matches_model(heading: str, model: type[BaseModel]):
    """Ответы в docs/api.md настоящие: у каждого все поля своей модели и ничего лишнего."""
    section = GUIDE_PATH.read_text(encoding='utf-8').split(f'\n{heading}\n')[1]
    answer = json.loads(re.search(r'```json\n(.*?)```', section, flags=re.DOTALL)[1])
    model.model_validate(answer)
    assert set(answer) == set(model.model_fields)


def test_history_starts_with_newest_event(client, manager):
    """Ручка отдаёт все поля каждой записи, новые первыми, а чужое имя получает profile_not_found."""
    profile_id = client.put('/api/profiles/shop-1', json={}).json()['profile_id']
    assert client.get('/api/profiles/shop-1/history').json() == []
    manager.history.add_cookies(profile_id=profile_id, cookie_count=211)
    manager.history.add_reset(profile_id)
    events = client.get('/api/profiles/shop-1/history').json()
    assert [(event['event'], event['cookie_count']) for event in events] == [('reset', None), ('cookies_imported', 211)]
    assert events[0].keys() == HistoryEvent.model_fields.keys()
    refused = client.get('/api/profiles/shop-2/history')
    assert (refused.status_code, refused.json()['code']) == (404, 'profile_not_found')


@pytest.mark.parametrize(('method', 'path', 'body', 'is_kept'), [
    ('PUT', '/api/profiles/{name}', {}, True),
    ('PATCH', '/api/profiles/{name}', {'name': 'shop-1'}, True),
    ('PATCH', '/api/profiles/{name}', {'notes': 'warm'}, False),
])
def test_named_throwaway_is_kept(client, method: str, path: str, body: dict, is_kept: bool):
    """PUT и новое имя делают из одноразового профиля обычный, правка полей нет."""
    name = client.post('/api/profiles', json={'throwaway': True}).json()['name']
    answer = client.request(method, path.format(name=name), json=body)
    assert (answer.status_code, answer.json()['throwaway']) == (200, not is_kept)


@pytest.mark.parametrize('proxy', [
    'http://bob\uff1as3cret@203.0.113.10:80',
    'bob:s3cret@203.0.113.10:\u00b2',
])
def test_odd_login_is_no_crash(client, proxy: str):
    """Широкое двоеточие, порт «²»: понятный отказ без пароля, пачка сохраняет остальные."""
    refused = client.post('/api/profiles', json={'name': 'shop-1', 'proxy': proxy})
    assert (refused.status_code, refused.json()['code']) == (400, 'bad_proxy')
    assert 's3cret' not in refused.text
    added = client.post('/api/proxies', json={'proxies': [proxy, '203.0.113.11:1080']}).json()
    assert (len(added['proxies']), [item['line'] for item in added['bad_lines']]) == (1, [1])
    assert 's3cret' not in str(added)


def test_profile_checked(client, manager, monkeypatch: pytest.MonkeyPatch):
    """Проверка отвечает находками со статусом 200, а браузер, который не запустился, это ошибка с кодом."""
    profile_id = client.put('/api/profiles/shop-1', json={}).json()['profile_id']
    seen = dict.fromkeys(SeenDevice.model_fields)
    finding = ProfileFinding(code=FindingCode.PROXY_FAILED, title='The proxy does not answer', text='x', advice='y')
    answers = [
        ProfileCheck(profile_id=profile_id, findings=[finding], seen=SeenDevice(**seen), geo=None, is_exit_checked=False),
        BrowserUnavailableError('ABS is not downloaded'),
        ProxyNotFoundError('The saved proxy 9c1f22ab is gone'),
    ]
    monkeypatch.setattr(manager, 'check_profile', AsyncMock(side_effect=answers))
    checked = client.post('/api/profiles/shop-1/check')
    assert (checked.status_code, checked.json()['findings'][0]['code']) == (200, 'proxy_failed')
    refusals = [client.post('/api/profiles/shop-1/check') for _ in range(2)]
    assert [(answer.status_code, answer.json()['code']) for answer in refusals] == [
        (500, 'browser_missing'), (500, 'proxy_gone'),
    ]


def test_trailing_slash_leads_to_path(client):
    """Адрес с косой чертой в конце работал в 2.10: он ведёт на свой путь вместе с параметрами."""
    assert client.post('/api/profiles/', json={'name': 'shop-1', 'tags': ['shop']}).status_code == 200
    assert client.post('/api/profiles', json={'name': 'shop-2'}).status_code == 200
    assert [item['name'] for item in client.get('/api/profiles/?tag=shop').json()] == ['shop-1']
    assert client.get('/api/nothing/').json()['code'] == 'path_not_found'


def test_cookies_move_between_profiles(client, browser: FakeBrowser):
    """Ответ GET одного профиля это готовое тело PUT другого, повторный запрос ничего не удваивает."""
    client.put('/api/profiles/shop-1', json={})
    client.put('/api/profiles/shop-2', json={})
    cookies = [make_cookie('sid', sameSite='Lax'), make_cookie('chat', 'widget.example', partitionKey='https://shop.example', _crHasCrossSiteAncestor=True)]
    assert client.put('/api/profiles/shop-1/cookies', json={'cookies': cookies}).json() == {'saved': 2, 'skipped': []}
    state = client.get('/api/profiles/shop-1/cookies').json()
    assert state == {'cookies': cookies, 'origins': [], 'bound_sites': [], 'unreadable_count': 0}
    for _ in range(2):
        assert client.put('/api/profiles/shop-2/cookies', json=state).json()['saved'] == 2
        assert client.get('/api/profiles/shop-2/cookies').json() == state


@pytest.mark.parametrize(('query', 'media_type', 'start'), [
    ('', 'application/json', '{"cookies":[{'),
    ('?format=json', 'application/json', '[\n  {\n    "domain"'),
    ('?format=netscape', 'text/plain; charset=utf-8', '# Netscape HTTP Cookie File\n'),
])
def test_cookies_never_cached(client, browser: FakeBrowser, query: str, media_type: str, start: str):
    """Каждый формат отдаётся как вход: ни браузер, ни прокси по дороге его не сохраняют."""
    client.put('/api/profiles/shop-1', json={})
    client.put('/api/profiles/shop-1/cookies', json={'cookies': [make_cookie('sid')]})
    answer = client.get(f'/api/profiles/shop-1/cookies{query}')
    assert answer.text.startswith(start)
    assert (answer.headers['content-type'], answer.headers['cache-control']) == (media_type, 'no-store')


def test_cookies_of_one_site(client, browser: FakeBrowser):
    """?site= отдаёт cookies этого сайта и его поддоменов, адрес страницы тоже годится."""
    client.put('/api/profiles/shop-1', json={})
    cookies = [make_cookie('sid', '.shop.example'), make_cookie('cart', 'pay.shop.example'), make_cookie('other', 'mail.example')]
    client.put('/api/profiles/shop-1/cookies', json={'cookies': cookies})
    for site in ('shop.example', 'https://shop.example/login'):
        answer = client.get('/api/profiles/shop-1/cookies', params={'site': site})
        assert {cookie['name'] for cookie in answer.json()['cookies']} == {'sid', 'cart'}


def test_bad_cookies_named_good_saved(client, browser: FakeBrowser):
    """Просроченная cookie названа с номером, соседние сохранены, список без единой годной это ноль, а не ошибка."""
    client.put('/api/profiles/shop-1', json={})
    late = make_cookie('late', expires=1_600_000_000)
    refusal = {'item': 2, 'name': 'late', 'domain': 'shop.example', 'reason': 'it has expired'}
    answer = client.put('/api/profiles/shop-1/cookies', json={'cookies': [make_cookie('sid'), late]})
    assert answer.json() == {'saved': 1, 'skipped': [refusal]}
    answer = client.put('/api/profiles/shop-1/cookies', json={'cookies': [late]})
    assert (answer.status_code, answer.json()) == (200, {'saved': 0, 'skipped': [{**refusal, 'item': 1}]})


@pytest.mark.parametrize('is_text', [False, True])
def test_half_of_emoji_is_named(client, browser: FakeBrowser, is_text: bool):
    """Половина эмодзи в имени, списком или текстом файла: cookie пропущена с причиной, а не ошибка сервера."""
    client.put('/api/profiles/shop-1', json={})
    cookies = [make_cookie('sid'), make_cookie('a\ud83d')]
    body = json.dumps({'cookies': json.dumps(cookies) if is_text else cookies})
    answer = client.put('/api/profiles/shop-1/cookies', content=body, headers={'Content-Type': 'application/json'})
    refusal = {'item': 2, 'name': 'a?', 'domain': 'shop.example', 'reason': 'it has a character that browsers refuse'}
    assert (answer.status_code, answer.json()) == (200, {'saved': 1, 'skipped': [refusal]})


@pytest.mark.parametrize(('method', 'query', 'body', 'status', 'code', 'text'), [
    ('PUT', '', {'cookies': f'sid={SECRET}; lang=en'}, 400, 'bad_cookies', 'This is a Cookie header'),
    ('PUT', '', {'cookies': '[{"name": "sid",'}, 400, 'bad_cookies', 'This JSON is broken at line 1'),
    ('PUT', '', {'cookies': ''}, 400, 'bad_cookies', 'no cookies in an empty text'),
    ('PUT', '', {'cookies': [{'sid': SECRET}]}, 400, 'bad_cookies', 'Item 1 of this JSON is not a cookie'),
    pytest.param('PUT', '', {'cookies': '[' * 200_000}, 400, 'bad_cookies', 'no cookies in this JSON', id='deep JSON'),
    ('PUT', '', {'cookies': [SECRET]}, 422, 'invalid_request', 'valid dictionary'),
    ('PUT', '', {'cookies': [], 'replase': True}, 422, 'invalid_request', 'Known: bound_sites, cookies'),
    ('GET', '?site=my shop', None, 422, 'invalid_request', 'is not a site. Write one like shop.example.'),
    ('GET', '?format=csv', None, 422, 'invalid_request', "'json', 'playwright' or 'netscape'"),
])
def test_wrong_cookies_explained(client, method: str, query: str, body: dict | None, status: int, code: str, text: str):
    """Отказ говорит, что не так с файлом или параметром, и не повторяет значений."""
    client.put('/api/profiles/shop-1', json={})
    answer = client.request(method, f'/api/profiles/shop-1/cookies{query}', json=body)
    assert (answer.status_code, answer.json()['code']) == (status, code)
    assert text in answer.text
    assert SECRET not in answer.text


def test_unreadable_cookies_refuse_import(client, browser: FakeBrowser):
    """Cookies другого компьютера: чтение отдаёт остальные и называет число, запись отказывает с кодом."""
    client.put('/api/profiles/shop-1', json={})
    client.put('/api/profiles/shop-1/cookies', json={'cookies': [make_cookie('sid'), make_cookie('other', 'mail.example')]})
    browser.foreign_domains = {'mail.example'}
    state = client.get('/api/profiles/shop-1/cookies').json()
    assert ([cookie['name'] for cookie in state['cookies']], state['unreadable_count']) == (['sid'], 1)
    answer = client.put('/api/profiles/shop-1/cookies', json={'cookies': [make_cookie('lang')]})
    assert (answer.status_code, answer.json()['code']) == (409, 'cookies_unreadable')


@pytest.fixture
def pages_path(client, manager) -> Path:
    """Файл истории профиля shop-1, пока пустой."""
    client.put('/api/profiles/shop-1', json={})
    path = manager.store.determine_browser_path(manager.store.find_profile('shop-1')) / 'Default' / 'History'
    write_chrome(path, [])
    manager.browsing_history.lock_wait_s = 0.05

    return path


def test_history_of_other_browser(client, tmp_path: Path, pages_path: Path):
    """Тело запроса сам файл. Ответ считает и то, что не взято, повтор ничего не удваивает, в журнале одна запись."""
    write_chrome(tmp_path / 'History', [
        make_visit('https://shop.example/', 'Shop'),
        make_visit('https://news.example/', 'News'),
        make_visit('https://old.example/', days=95.0),
        make_visit('chrome://settings/'),
    ])
    content = (tmp_path / 'History').read_bytes()
    saved = client.put('/api/profiles/shop-1/browsing-history', content=content)
    assert (saved.status_code, saved.json()) == (200, {'saved': 2, 'known': 0, 'old': 1, 'wrong': 1})
    again = client.put('/api/profiles/shop-1/browsing-history', content=content)
    assert again.json() == {'saved': 0, 'known': 2, 'old': 1, 'wrong': 1}
    assert list(read_pages(pages_path)) == ['https://shop.example/', 'https://news.example/']
    events = client.get('/api/profiles/shop-1/history').json()
    assert [(event['event'], event['visit_count']) for event in events] == [('visits_imported', 2)]


def test_wrong_history_file_explained(client, pages_path: Path):
    """Пустое тело и чужой файл: 400 с названиями файлов, которые подходят. Лишний параметр: 422."""
    for content in (b'', b'{"cookies": []}'):
        answer = client.put('/api/profiles/shop-1/browsing-history', content=content)
        assert (answer.status_code, answer.json()['code']) == (400, 'bad_history')
        assert 'places.sqlite of Firefox' in answer.json()['detail']
    answer = client.put('/api/profiles/shop-1/browsing-history?replace=true', content=b'')
    assert (answer.status_code, answer.json()['code']) == (422, 'invalid_request')
    assert not count_visits(pages_path)


def test_history_in_form(client, pages_path: Path):
    """requests.put(files=...) и curl -F кладут файл в форму: ответ говорит, как послать сам файл."""
    answer = client.put('/api/profiles/shop-1/browsing-history', files={'file': b'{"Browser History": []}'})
    assert (answer.status_code, answer.json()) == (400, {'code': 'bad_history', 'detail': HISTORY_FORM_TEXT})
    assert not count_visits(pages_path)


def test_history_needs_closed_browser(client, manager, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pages_path: Path):
    """Открыт здесь и открыт в другой программе: у отказов разные коды, первый скрипт чинит сам."""
    write_chrome(tmp_path / 'History', [make_visit('https://shop.example/')])
    content = (tmp_path / 'History').read_bytes()
    with closing(sqlite3.connect(pages_path, isolation_level=None)) as other_program:
        other_program.execute('BEGIN EXCLUSIVE')
        answer = client.put('/api/profiles/shop-1/browsing-history', content=content)
    assert (answer.status_code, answer.json()['code']) == (409, 'open_elsewhere')
    profile = manager.store.find_profile('shop-1')
    state = manager.determine_state(profile.profile_id)
    monkeypatch.setattr(state, 'session', make_session(tmp_path, profile, pages=[], headless=True))
    answer = client.put('/api/profiles/shop-1/browsing-history', content=content)
    assert (answer.status_code, answer.json()['code']) == (409, 'profile_open')
    assert not count_visits(pages_path)


async def test_sender_of_file_goes_away(client, pages_path: Path):
    """curl остановили на середине файла: ни следа ошибки в консоли, ни посещений в профиле."""
    messages = iter([{'type': 'http.request', 'body': b'SQLite format 3', 'more_body': True}, {'type': 'http.disconnect'}])
    receive = AsyncMock(side_effect=lambda: next(messages))
    send = AsyncMock()
    scope = {
        'type': 'http',
        'method': 'PUT',
        'path': '/api/profiles/shop-1/browsing-history',
        'query_string': b'',
        'headers': [(b'host', b'127.0.0.1:8188')],
    }
    await client.app(scope, receive, send)
    assert send.await_args_list[0].args[0]['status'] == 400
    assert not count_visits(pages_path)


def test_deleted_profile_goes_through_trash(client, manager):
    """DELETE отвечает как раньше, профиль ждёт в корзине и возвращается, причина нового имени названа."""
    profile = client.put('/api/profiles/shop-1', json={'tags': ['shop'], 'proxy': '203.0.113.10:1080'}).json()
    deleted = client.delete('/api/profiles/shop-1')
    assert (deleted.status_code, deleted.json()) == (200, {'deleted': profile['profile_id']})
    assert client.get('/api/profiles/shop-1').status_code == 404
    assert client.get('/api/profiles').json() == []
    [trashed] = client.get('/api/trash').json()
    assert (trashed['trash_id'], trashed['name']) == (profile['profile_id'], 'shop-1')
    client.put('/api/profiles/shop-1', json={})
    restored = client.post('/api/trash/shop-1/restore').json()
    assert restored['profile'] == {**profile, 'name': 'shop-1 2'}
    assert restored['changes'] == ['Another profile is called shop-1 now, so this one is shop-1 2.']
    assert client.get('/api/trash').json() == []


def test_deletion_for_good(client):
    """Навсегда удаляют forever=true, DELETE одного из корзины и её очистка, пустое имя корзину не стирает."""
    for name in ('shop-1', 'shop-2', 'shop-3', 'shop-4'):
        client.put(f'/api/profiles/{name}', json={})
    assert client.delete('/api/profiles/shop-1', params={'forever': 'true'}).status_code == 200
    for name in ('shop-2', 'shop-3', 'shop-4'):
        client.delete(f'/api/profiles/{name}')
    assert sorted(trashed['name'] for trashed in client.get('/api/trash').json()) == ['shop-2', 'shop-3', 'shop-4']
    assert client.delete('/api/trash/shop-3').status_code == 200
    assert client.delete('/api/trash/').status_code == 405
    assert client.post('/api/trash/empty').json() == {'deleted': 2}
    answer = client.post('/api/trash/shop-2/restore')
    assert (answer.status_code, answer.json()['code']) == (404, 'trash_not_found')
    assert answer.json()['detail'] == 'No deleted profile shop-2: GET /api/trash lists all'
