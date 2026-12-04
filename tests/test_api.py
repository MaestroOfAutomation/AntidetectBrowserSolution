import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from antidetect.browser import BrowserUnavailableError
from antidetect.gui.api import LocalApi
from antidetect.manager import ProfileAlreadyRunningError, ProfileManager

OPENAPI_PATH = Path(__file__).parents[1] / 'docs' / 'openapi.json'


@pytest.fixture
def manager(tmp_path) -> ProfileManager:
    """Менеджер профилей на пустой временной папке."""
    return ProfileManager(tmp_path)


@pytest.fixture
def client(manager) -> TestClient:
    """API без токена на адресе 127.0.0.1."""
    app = FastAPI()
    LocalApi(manager).register(app=app, token=None)

    return TestClient(app, base_url='http://127.0.0.1:8188')


def test_openapi_file_matches_routes(client):
    """docs/openapi.json совпадает с документом, который отдаёт API."""
    served = client.get('/api/openapi.json').json()

    assert json.loads(OPENAPI_PATH.read_text()) == served, (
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
    ],
)
def test_create_bad_body_answers_400(client, body: dict):
    """Прокси в чужом формате и занятое имя — 400 с текстом в detail."""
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
    ],
)
def test_missing_profile_answers_404(client, method: str, path: str):
    """Ручки профиля на неизвестное имя отвечают 404."""
    answer = client.request(method, path)

    assert answer.status_code == 404
    assert answer.json() == {'detail': 'No profile missing'}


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
        assert answer.json() == {'detail': 'Google Chrome is not installed'}
