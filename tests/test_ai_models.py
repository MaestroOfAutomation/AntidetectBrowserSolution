from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from aiohttp import web

from antidetect.ai.catalog import ModelCatalog, ModelExam
from antidetect.ai.constants import OPENROUTER_HOST, VENICE_HOST
from antidetect.ai.model import ModelClient, ModelError
from antidetect.ai.structures import ModelInfo

PNG_HEAD = b'\xff\xd8'


class FakeProvider:
    """Поставщик моделей с заранее записанными ответами."""

    def __init__(self):
        self.answers: list[tuple[int, dict]] = []
        self.bodies: list[dict] = []
        self.url: str = ''

    def add_text(self, text: str, **extra):
        """Добавляет обычный ответ модели."""
        self.answers.append((200, {'choices': [{'message': {'content': text}}], **extra}))

    async def handle(self, request: web.Request) -> web.Response:
        """Отдаёт следующий ответ."""
        self.bodies.append(await request.json())
        status, payload = self.answers.pop(0)

        return web.json_response(payload, status=status)


@pytest.fixture
async def provider_api() -> AsyncIterator[FakeProvider]:
    """Поддельный поставщик на своём порту."""
    fake = FakeProvider()
    app = web.Application(client_max_size=10_000_000)
    app.router.add_post('/v1/chat/completions', fake.handle)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, '127.0.0.1', 0).start()
    fake.url = f'http://127.0.0.1:{runner.addresses[0][1]}/v1'
    yield fake
    await runner.cleanup()


def make_venice_model(model_id: str, usd: float, **capabilities) -> dict:
    """Модель в том виде, в каком её отдаёт GET /models Venice."""
    return {
        'id': model_id,
        'model_spec': {
            'name': model_id.title(),
            'privacy': 'private',
            'pricing': {'input': {'usd': usd}, 'output': {'usd': usd}},
            'capabilities': {'supportsVision': True, 'supportsE2EE': False} | capabilities,
        },
    }


def make_openrouter_model(model_id: str, price: str = '0.0000001', sees: bool = True, draws: bool = False) -> dict:
    """Модель в том виде, в каком её отдаёт GET /models OpenRouter."""
    return {
        'id': model_id,
        'name': model_id,
        'pricing': {'prompt': price, 'completion': price},
        'architecture': {
            'input_modalities': ['text', 'image'] if sees else ['text'],
            'output_modalities': ['text', 'image'] if draws else ['text'],
        },
    }


def test_venice_models_that_can_work():
    """Слепые модели и модели со сквозным шифрованием не предлагаются, проверенные стоят первыми."""
    models = ModelCatalog()._parse_models(host=VENICE_HOST, raw_models=[
        make_venice_model('blind', 0.01, supportsVision=False),
        make_venice_model('e2ee-glm', 0.01, supportsE2EE=True),
        make_venice_model('dear', 5.0),
        make_venice_model('cheap', 0.02),
        make_venice_model('qwen-4-35b-a3b', 0.04),
    ])
    assert [model.model_id for model in models] == ['qwen-4-35b-a3b', 'cheap', 'dear']
    assert models[0].is_private


def test_openrouter_models_that_can_work():
    """Модели, которые рисуют или отвечают часами, не предлагаются, роутер без цены стоит последним."""
    models = ModelCatalog()._parse_models(host=OPENROUTER_HOST, raw_models=[
        make_openrouter_model('openrouter/auto', price='-1'),
        make_openrouter_model('painter', draws=True),
        make_openrouter_model('blind', sees=False),
        make_openrouter_model('slow:batch'),
        make_openrouter_model('good'),
    ])
    assert [(model.model_id, model.task_cost_usd is None) for model in models] == [
        ('good', False),
        ('openrouter/auto', True),
    ]


@pytest.mark.parametrize(('url', 'has_access'), [
    ('http://host.docker.internal:11434/v1', True),
    ('http://192.168.1.10:1234/v1', True),
    ('https://api.example.com/v1', False),
])
def test_own_server_needs_no_key(url: str, has_access: bool):
    """Без ключа спрашивают только серверы своего компьютера и своей сети."""
    assert ModelClient(url=url, key='', model='m').has_access is has_access


@pytest.mark.parametrize(('mark_name', 'found_url'), [
    ('.dockerenv', 'http://host.docker.internal:1234/v1'),
    ('missing', None),
])
async def test_model_server_beside_a_container(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mark_name: str,
    found_url: str | None,
):
    """Приложение в Docker, LM Studio на самом компьютере: кнопка Find it находит её, вне Docker туда не ходят."""
    async def fetch(self: ModelCatalog, url: str, key: str) -> list[ModelInfo]:
        if url != 'http://host.docker.internal:1234/v1':
            raise ModelError('no answer')
        return []

    (tmp_path / '.dockerenv').touch()
    monkeypatch.setattr('antidetect.ai.catalog.CONTAINER_MARK_PATHS', (tmp_path / mark_name,))
    monkeypatch.setattr(ModelCatalog, 'fetch', fetch)
    assert await ModelCatalog().find_local_url() == found_url


def test_local_models_have_no_price():
    """Ollama и LM Studio отдают только имена."""
    [model] = ModelCatalog()._parse_models(host='127.0.0.1', raw_models=[{'id': 'qwen3-vl:8b', 'object': 'model'}])
    assert (model.model_id, model.task_cost_usd, model.can_see) == ('qwen3-vl:8b', None, None)


@pytest.mark.parametrize(('answer', 'can_see', 'can_act'), [
    ('{"seen": "The number is 4827", "actions": [{"do": "click", "on": 2}]}', True, True),
    ('{"seen": "A page", "actions": [{"do": "click", "on": 2}]}', False, True),
    ('{"seen": "4827", "actions": [{"do": "click", "on": 1}]}', True, False),
    ('I cannot help with that', False, False),
])
async def test_exam(provider_api: FakeProvider, answer: str, can_see: bool, can_act: bool):
    """Проверка отличает модель, которая видит картинку, и модель, которая отвечает в нужном виде."""
    provider_api.add_text(answer)
    async with ModelClient(url=provider_api.url, key='', model='any') as model:
        check = await ModelExam(model).run()
    assert (check.can_see, check.can_act) == (can_see, can_act)


async def test_model_without_pictures(provider_api: FakeProvider):
    """Модель отказалась от картинки: тот же вопрос уходит текстом."""
    provider_api.answers.append((404, {'error': {'message': 'No endpoints found that support image input'}}))
    provider_api.add_text('ok')
    async with ModelClient(url=provider_api.url, key='', model='any') as model:
        assert (await model.ask(prompt='p', text='t', picture=PNG_HEAD)).text == 'ok'
    contents = [body['messages'][1]['content'] for body in provider_api.bodies]
    assert isinstance(contents[0], list)
    assert contents[1] == 't'


@pytest.mark.parametrize(('extra', 'cost_usd'), [
    ({'usage': {'cost': 0.0004}}, 0.0004),
    ({'cost': {'usd': 0.0002}}, 0.0002),
    ({'usage': {'total_tokens': 5}}, None),
])
async def test_price_of_an_answer(provider_api: FakeProvider, extra: dict, cost_usd: float | None):
    """Цена берётся из ответа OpenRouter или Venice, локальная модель цены не называет."""
    provider_api.add_text('ok', **extra)
    async with ModelClient(url=provider_api.url, key='', model='any') as model:
        assert (await model.ask(prompt='p', text='t')).cost_usd == cost_usd


async def test_wrong_model_key(provider_api: FakeProvider):
    """Неверный ключ называется прямо и без повторов."""
    provider_api.answers.append((401, {'error': 'Authentication failed'}))
    async with ModelClient(url=provider_api.url, key='bad', model='any') as model:
        with pytest.raises(ModelError, match='does not accept the API key'):
            await model.ask(prompt='p', text='t')
    assert len(provider_api.bodies) == 1


@pytest.mark.parametrize(('host', 'field_name'), [
    ('https://api.venice.ai/api/v1', 'venice_parameters'),
    ('https://openrouter.ai/api/v1', 'provider'),
])
def test_provider_gets_only_its_options(host: str, field_name: str):
    """Чужие поля другой поставщик счёл бы ошибкой запроса."""
    body = ModelClient(url=host, key='k', model='any')._generate_body(prompt='p', text='t', picture=None)
    assert body.keys() - {'model', 'messages', 'usage', 'reasoning'} == {field_name}
