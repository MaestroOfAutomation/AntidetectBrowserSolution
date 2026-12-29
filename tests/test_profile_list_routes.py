import csv
import io

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from antidetect.ai.service import AiService
from antidetect.gui import body_limit
from antidetect.gui.api import LocalApi
from antidetect.gui.api_constants import LIST_FORM_TEXT
from antidetect.manager import ProfileManager
from antidetect.structures import Profile
from antidetect.warm_up.service import WarmUpService
from tests.test_cli import run_cli

TABLE = b"""name,proxy,password
shop-1,,
shop-2,http://bob:pw@203.0.113.5:80,x
shop-3,ssh://203.0.113.5:22,
"""


@pytest.fixture
def manager(tmp_path) -> ProfileManager:
    """Менеджер, где имя shop-1 уже занято."""
    manager = ProfileManager(tmp_path)
    manager.store.save_profile(Profile(name='shop-1'))

    return manager


@pytest.fixture
def client(manager) -> TestClient:
    """API без токена."""
    app = FastAPI()
    LocalApi(
        manager=manager,
        ai=AiService(manager),
        warm_up=WarmUpService(manager),
    ).register(app=app, token=None)

    return TestClient(app, base_url='http://127.0.0.1:8188')


def test_import_dry_run(client, manager):
    """Пробный импорт показывает план и ничего не сохраняет."""
    answer = client.post('/api/profiles/import', params={'dry_run': 'true'}, content=TABLE).json()

    assert [(line['line'], line['name'], line['profile_id']) for line in answer['profiles']] == [
        (3, 'shop-2', None),
    ]
    assert [(line['line'], line['name']) for line in answer['left_out']] == [(2, 'shop-1'), (4, 'shop-3')]
    assert answer['unknown_columns'] == ['password']
    assert answer['without_proxy_count'] == 0
    assert len(manager.store.profile_by_id) == 1


def test_import_twice(client, manager):
    """Тот же файл второй раз не делает копий, а с rename_taken даёт номер."""
    first = client.post('/api/profiles/import', content=TABLE).json()
    second = client.post('/api/profiles/import', content=TABLE).json()
    renamed = client.post('/api/profiles/import?rename_taken=true', content=TABLE).json()

    profile = manager.store.get_profile(first['profiles'][0]['profile_id'])
    assert profile.name == 'shop-2'
    assert manager.store.proxy_by_id[profile.proxy_id].url == 'http://bob:pw@203.0.113.5:80'
    assert second['profiles'] == []
    assert [line['name'] for line in renamed['profiles']] == ['shop-1 2', 'shop-2 2']
    assert renamed['without_proxy_count'] == 1


@pytest.mark.parametrize(('body', 'detail'), [
    ({'content': b''}, 'There are no profiles here'),
    ({'files': {'file': TABLE}}, LIST_FORM_TEXT),
])
def test_import_bad_body(client, body, detail):
    """Пустой файл и файл в форме отвечают, что послать."""
    answer = client.post('/api/profiles/import', **body)

    assert (answer.status_code, answer.json()) == (400, {'code': 'bad_list', 'detail': detail})


@pytest.mark.parametrize('is_streamed', [True, False])
@pytest.mark.parametrize(('method', 'path', 'status_code'), [
    ('POST', '/api/profiles/import', 413),
    ('PUT', '/api/profiles/shop-1/cookies', 413),
    ('PUT', '/api/profiles/shop-1/browsing-history', 400),
    ('POST', '/mcp', 413),
])
def test_body_limit(client, monkeypatch, method, path, status_code, is_streamed):
    """Слишком длинное тело не читается целиком, у истории браузера предел больше."""
    monkeypatch.setattr(body_limit, 'BODY_SIZE_LIMIT', 1_000_000)
    content = b'x' * 1_000_001

    answer = client.request(
        method,
        path,
        content=iter([content[:600_000], content[600_000:]]) if is_streamed else content,
        headers={'Content-Type': 'application/json'},
    )

    assert answer.status_code == status_code
    if status_code == 413:
        assert answer.json() == {'code': 'too_large', 'detail': 'The body of the request is over 1 MB'}


def test_cli_imports_and_exports(manager, monkeypatch, tmp_path):
    """Команда показывает план, добавляет профили и пишет таблицу без пароля."""
    source_path = tmp_path / 'profiles.csv'
    source_path.write_bytes(TABLE)
    argv = ('table', 'import', str(source_path))
    shown = run_cli(monkeypatch, tmp_path, *argv, '--dry-run')
    assert 'Would add 1, leave out 2' in shown
    assert 'No proxy' not in shown
    shown = run_cli(monkeypatch, tmp_path, *argv, '--dry-run', '--rename-taken')
    assert 'No proxy: 1. Sites see your own IP and location.' in shown
    assert 'Added 1, left out 2' in run_cli(monkeypatch, tmp_path, *argv)
    target_path = tmp_path / 'saved.csv'

    run_cli(monkeypatch, tmp_path, 'table', 'export', str(target_path))

    text = target_path.read_bytes().decode('utf-8-sig')
    assert [row['Name'] for row in csv.DictReader(io.StringIO(text))] == ['shop-1', 'shop-2']
    assert 'pw' not in text
