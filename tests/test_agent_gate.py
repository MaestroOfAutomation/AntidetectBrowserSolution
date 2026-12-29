"""Ключи подключённых ИИ-агентов: отключённому отказ сразу, у остальных видно, в каком профиле они работают."""
from datetime import timedelta
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from antidetect.agents.agent_book import AgentBook
from antidetect.agents.app_client import AppClient
from antidetect.agents.constants import AGENT_HEADER, AGENT_NAME_HEADER
from antidetect.agents.tools import AgentTools
from antidetect.ai.service import AiService
from antidetect.gui.api import LocalApi
from antidetect.manager import ProfileManager
from antidetect.structures import Profile, utc_now
from antidetect.warm_up.service import WarmUpService
from tests.conftest import serve


@pytest.fixture
def manager(tmp_path: Path) -> ProfileManager:
    """Профиль, в имени которого есть косая черта."""
    manager = ProfileManager(tmp_path)
    manager.store.save_profile(Profile(name='Shop 1/2'))

    return manager


@pytest.fixture
def ai(manager: ProfileManager) -> AiService:
    """Служба с ключами агентов."""
    return AiService(manager)


@pytest.fixture
def app(manager: ProfileManager, ai: AiService) -> FastAPI:
    """Приложение с настоящим API."""
    app = FastAPI()
    LocalApi(manager=manager, ai=ai, warm_up=WarmUpService(manager)).register(app=app, token=None)

    return app


async def test_disconnected_agent_is_refused(app: FastAPI, ai: AiService):
    """Человек отключил Codex, а окно Codex открыто: следующий же вызов получает отказ, другие программы работают."""
    keys = {program: ai.agents.give_key(program) for program in ('codex', 'claude')}
    async with serve(app) as port:
        texts = {}
        for program in ('codex', 'codex', 'claude', ''):
            tools = AgentTools(generate_client=lambda key=keys.get(program, ''): AppClient(
                address=f'http://127.0.0.1:{port}',
                token='',
                agent_key=key,
            ))
            answer = await tools.call(name='list_profiles', raw_arguments={})
            texts[program] = (answer.is_error, answer.content[0]['text'])
            if program == 'codex':
                ai.agents.take_key('codex')
    is_error, text = texts.pop('codex')
    assert is_error
    assert 'disconnected this program' in text
    assert 'connect you there again, then close this program and start it again' in text
    assert not any(is_error for is_error, _ in texts.values())


@pytest.mark.parametrize(('path', 'is_noted'), [
    ('/api/profiles/Shop%201%2F2/page', True),
    ('/api/profiles/Shop%201%2F2/start-other', False),
    ('/api/profiles/Shop%201%2F2', False),
    ('/api/profiles', False),
])
def test_place_of_work_is_noted(app: FastAPI, ai: AiService, manager: ProfileManager, path: str, is_noted: bool):
    """Страница профиля открыта агентом: запись есть у него, а просмотр списка работой не считается."""
    profile = manager.store.get_profile('Shop 1/2')
    TestClient(app, base_url='http://127.0.0.1:8188').get(path, headers={AGENT_NAME_HEADER: quote('Мой агент')})
    work = ai.agents.find_work(profile_id=profile.profile_id, started_at=utc_now() - timedelta(minutes=1))
    assert (work is not None and work.title == 'Мой агент') is is_noted


def test_key_names_program(app: FastAPI, ai: AiService, manager: ProfileManager):
    """Имя подключённой программы берётся по ключу, а не из того, как она себя назвала."""
    profile = manager.store.get_profile('Shop 1/2')
    headers = {AGENT_HEADER: ai.agents.give_key('claude'), AGENT_NAME_HEADER: 'claude-code'}
    TestClient(app, base_url='http://127.0.0.1:8188').get('/api/profiles/Shop%201%2F2/page', headers=headers)
    assert ai.agents.find_work(profile_id=profile.profile_id, started_at=utc_now() - timedelta(minutes=1)).title == 'Claude Code'
    # Браузер открыт уже после этого: прежняя работа к нему не относится.
    assert ai.agents.find_work(profile_id=profile.profile_id, started_at=utc_now() + timedelta(seconds=1)) is None


def test_quiet_agent_is_forgotten(manager: ProfileManager):
    """Агент молчит несколько минут: строка профиля больше не говорит, что он там работает."""
    book = AgentBook(manager.store)
    book.note_work(profile_id='p1', title='Codex')
    started_at = utc_now() - timedelta(hours=1)
    assert book.find_work(profile_id='p1', started_at=started_at).title == 'Codex'
    book.work_pause_s = 0.0
    assert book.find_work(profile_id='p1', started_at=started_at) is None


@pytest.mark.parametrize('text', ['{', '[]', '{"codex": 1}'])
def test_broken_keys_refuse_everybody(manager: ProfileManager, text: str):
    """Файл с ключами испорчен: ключ никому не подходит, приложение работает дальше."""
    book = AgentBook(manager.store)
    key = book.give_key('codex')
    assert book.give_key('codex') == key
    book.path.write_text(text, encoding='utf-8')
    assert book.find_program(key) is None
    assert book.give_key('codex') != key
    # Прежние ключи остаются рядом: ими могли пользоваться другие программы.
    assert [path.read_text(encoding='utf-8') for path in book.path.parent.glob('agents.json.broken-*')] == [text]
