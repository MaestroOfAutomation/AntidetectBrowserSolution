import asyncio
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from time import monotonic, time
from unittest.mock import AsyncMock

import pytest
from aiohttp import web

from antidetect.ai.catalog import ModelCatalog, ModelExam
from antidetect.ai.constants import OPENROUTER_HOST, VENICE_HOST
from antidetect.ai.model import ModelClient, ModelError, ProviderError
from antidetect.ai.structures import ModelInfo
from antidetect.network import NetworkCatalog

PNG_HEAD = b'\xff\xd8'


class FakeProvider:
    """Поставщик моделей с заранее записанными ответами."""

    def __init__(self):
        self.answers: list[tuple[int, dict]] = []
        self.failures: list[Callable[[web.Request], web.Response]] = []
        self.bodies: list[dict] = []
        self.asked_at: list[float] = []
        self.url: str = ''

    def add_text(self, text: str | list[dict], **extra):
        """Добавляет обычный ответ модели."""
        self.answers.append((200, {'choices': [{'message': {'content': text}}], **extra}))

    async def handle(self, request: web.Request) -> web.Response:
        """Отдаёт следующий сбой, а когда они кончились, ответ."""
        self.bodies.append(await request.json())
        self.asked_at.append(monotonic())
        if self.failures:
            return self.failures.pop(0)(request)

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
    # Места для '{sms_actions}' и '{look_action}' в правилах чем-то заняты.
    assert '_action' not in provider_api.bodies[0]['messages'][0]['content']


@pytest.mark.parametrize(('status', 'message', 'has_next_picture'), [
    (404, 'No endpoints found that support image input', False),
    (500, 'image input is not supported - hint: you may need to provide the mmproj', False),
    (400, 'Model does not support images. Please use a model that does.', False),
    (400, 'image_url is only supported by certain models', False),
    (400, 'qwen2 is not a multimodal model', False),
    (400, 'messages[1]: unknown variant `image_url`, expected `text`', False),
    (400, "'messages.1.content' must be a string", False),
    (500, 'this model is missing data required for image input', False),
    (422, 'Image dimensions exceed the maximum allowed.', True),
    (413, 'The request payload is too large.', True),
    (429, 'gemini-2.5-flash-image is rate-limited upstream', True),
    (502, 'Image generation is down', True),
])
async def test_model_without_pictures(provider_api: FakeProvider, status: int, message: str, has_next_picture: bool):
    """
    Модель не принимает картинки: вопрос уходит текстом, и дальше картинок нет.

    Не подошла одна картинка или слово «image» стоит в имени модели: следующий вопрос снова с картинкой.
    """
    provider_api.answers.append((status, {'error': {'message': message}}))
    provider_api.add_text('ok')
    provider_api.add_text('ok')
    async with ModelClient(url=provider_api.url, key='', model='any') as model:
        model.retry_pauses_s = (0.0,)
        for _ in range(2):
            assert (await model.ask(prompt='p', text='t', picture=PNG_HEAD)).text == 'ok'
    pictures = [isinstance(body['messages'][1]['content'], list) for body in provider_api.bodies]
    assert pictures == [True, status in (429, 502), has_next_picture]


async def test_model_with_its_own_temperature(provider_api: FakeProvider):
    """Температура уходит только с вопросом, который её назвал, и не уходит больше, если модель её не принимает."""
    message = "Unsupported value: 'temperature' does not support 0 with this model."
    provider_api.add_text('ok')
    provider_api.answers.append((400, {'error': {'message': message}}))
    provider_api.add_text('ok')
    provider_api.add_text('ok')
    async with ModelClient(url=provider_api.url, key='', model='any') as model:
        for temperature in (None, 0.0, 0.0):
            assert (await model.ask(prompt='p', text='t', temperature=temperature)).text == 'ok'
    assert [body.get('temperature') for body in provider_api.bodies] == [None, 0.0, None, None]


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


async def test_empty_answers_are_paid_too(provider_api: FakeProvider):
    """Модель дважды подумала и ничего не сказала: деньги за эти ответы входят в цену."""
    for _ in range(2):
        provider_api.add_text('', usage={'cost': 0.02})
    provider_api.add_text('ok', usage={'cost': 0.001})
    async with ModelClient(url=provider_api.url, key='', model='any') as model:
        model.retry_pauses_s = (0.0, 0.0)
        assert (await model.ask(prompt='p', text='t')).cost_usd == pytest.approx(0.041)
        for _ in range(3):
            provider_api.add_text('', usage={'cost': 0.02})
        with pytest.raises(ModelError, match='an empty answer') as caught:
            await model.ask(prompt='p', text='t')
    assert caught.value.cost_usd == pytest.approx(0.06)


async def test_answer_among_thoughts_is_taken(provider_api: FakeProvider):
    """Сервер OpenRouter кладёт весь ответ в reasoning, а content пуст. Настоящие мысли ответом не считаются."""
    answer = '{"seen": "Three products", "actions": [{"do": "click", "on": 4}]}'
    for thoughts in ('I should click the chair.', f'\n{answer}'):
        message = {'content': None, 'reasoning': thoughts}
        provider_api.answers.append((200, {'choices': [{'message': message, 'finish_reason': 'stop'}]}))
    async with ModelClient(url=provider_api.url, key='', model='any') as model:
        model.retry_pauses_s = (0.0,)
        assert (await model.ask(prompt='p', text='t')).text == answer
    assert provider_api.answers == []


async def test_answer_in_parts_is_taken(provider_api: FakeProvider):
    """Свой адрес Mistral: думающая модель отдаёт content списком, мысли отдельно от ответа. Прогон падал на .strip()."""
    provider_api.add_text([
        {'type': 'thinking', 'thinking': [{'type': 'text', 'text': 'I should click the chair.'}]},
        {'type': 'text', 'text': '{"do": "click", "on": 4}'},
    ])
    async with ModelClient(url=provider_api.url, key='', model='any') as model:
        assert (await model.ask(prompt='p', text='t')).text == '{"do": "click", "on": 4}'


def drop_connection(request: web.Request) -> web.Response:
    """Рвёт соединение, как шлюз при перезапуске."""
    request.transport.close()

    return web.Response()


@pytest.mark.parametrize('fail', [
    lambda request: web.Response(status=502, text='<html>Bad gateway</html>', content_type='text/html'),
    lambda request: web.Response(status=429, text='Too Many Requests'),
    drop_connection,
])
async def test_short_failure_is_waited_out(provider_api: FakeProvider, fail: Callable):
    """Шлюз раз ответил страницей 502, текстом 429 или оборвал связь: запрос повторяется, прогон жив."""
    provider_api.failures = [fail]
    provider_api.add_text('ok')
    async with ModelClient(url=provider_api.url, key='', model='any') as model:
        model.retry_pauses_s = (0.0, 0.0)
        assert (await model.ask(prompt='p', text='t')).text == 'ok'


async def test_model_is_asked_when_its_provider_says(provider_api: FakeProvider):
    """429 с Retry-After: следующий запрос идёт не раньше названного срока, а сутки прогон с местом не ждёт."""
    for pause in ('1', '86400'):
        provider_api.failures.append(
            lambda request, pause=pause: web.json_response(
                {'error': 'busy'},
                status=429,
                headers={'Retry-After': pause},
            ),
        )
    async with ModelClient(url=provider_api.url, key='', model='any') as model:
        model.retry_pauses_s = (0.0, 0.0)
        with pytest.raises(ProviderError) as caught:
            await model.ask(prompt='p', text='t')
    first_at, second_at = provider_api.asked_at
    assert second_at - first_at >= 0.95
    assert (caught.value.kind, caught.value.pause_s) == ('limit', 86400.0)


@pytest.mark.parametrize(('status', 'payload', 'headers', 'kind'), [
    (402, {'error': {'message': 'Insufficient credits. Add more', 'code': 402}}, {}, 'money'),
    (429, {'error': {'message': 'Check your billing', 'type': 'insufficient_quota'}}, {}, 'money'),
    (429, {'error': {'message': 'Limit', 'code': 'api_key_spend_limit_exceeded'}}, {}, 'money'),
    (400, {'error': {'message': 'Your credit balance is too low to access the API'}}, {}, 'money'),
    (402, {'error': {'message': 'Too many requests in flight'}}, {'Retry-After': '3600'}, 'limit'),
    (429, {'error': {'message': 'free-models-per-day. Add 10 credits to unlock 1000'}}, {}, 'limit'),
    (401, {'error': 'Authentication failed'}, {}, 'key'),
    (403, {'error': {'message': 'Key limit exceeded (total limit)', 'code': 403}}, {}, 'key'),
    (503, {'error': {'message': 'server_is_overloaded'}}, {}, 'network'),
    (200, {'error': {'message': 'Provider returned error', 'code': 502}}, {}, 'network'),
    (200, {'choices': [{'message': {'content': '{"se'}, 'error': {'code': 502, 'message': 'x'}}]}, {}, 'network'),
])
async def test_provider_that_answers_nobody(provider_api, status: int, payload: dict, headers: dict, kind: str):
    """Деньги, ключ, лимит и связь: все прогоны этого ИИ ждут, у каждого поставщика свои слова."""
    provider_api.failures = [lambda request: web.json_response(payload, status=status, headers=headers)]
    async with ModelClient(url=provider_api.url, key='', model='any') as model:
        model.retry_pauses_s = ()
        with pytest.raises(ProviderError) as caught:
            await model.ask(prompt='p', text='t')
    assert caught.value.kind == kind


@pytest.mark.parametrize(('status', 'payload', 'reason'), [
    (403, {'message': 'Input was flagged. No credits were charged', 'metadata': {'flagged_input': 'a'}}, 'flagged'),
    (400, {'message': 'maximum context length is 8192 tokens'}, 'context length'),
    (429, {'message': 'Request too large for m on tokens per minute (TPM): Limit 6000'}, 'too large'),
    (404, {'message': 'No endpoints found for model'}, 'No endpoints'),
])
async def test_provider_that_refuses_one_question(provider_api, status: int, payload: dict, reason: str):
    """Не понравилась одна страница или модель: другие прогоны этого ИИ ждать не должны."""
    provider_api.answers.append((status, {'error': payload}))
    async with ModelClient(url=provider_api.url, key='', model='any') as model:
        with pytest.raises(ModelError, match=reason) as caught:
            await model.ask(prompt='p', text='t')
    assert not isinstance(caught.value, ProviderError)


async def test_daily_limit_has_its_end(provider_api: FakeProvider):
    """Бесплатные модели OpenRouter кончились до завтра: срок стоит в миллисекундах от 1970 года."""
    reset_ms = int((time() + 7200) * 1000)
    provider_api.failures = [
        lambda request: web.json_response({'error': 'limit'}, status=429, headers={'X-RateLimit-Reset': str(reset_ms)}),
    ]
    async with ModelClient(url=provider_api.url, key='', model='any') as model:
        with pytest.raises(ProviderError) as caught:
            await model.ask(prompt='p', text='t')
    assert caught.value.pause_s == pytest.approx(7200, abs=30)


@pytest.mark.parametrize(('is_local', 'reason'), [
    (True, 'no program runs at http://127.0.0.1:{port}/v1, start it'),
    (False, 'no connection'),
])
async def test_closed_model_program(unused_tcp_port: int, monkeypatch, is_local: bool, reason: str):
    """Ollama не открыта: об этом сказано сразу и словами, а обрыв связи с облаком сначала пережидается."""
    monkeypatch.setattr(NetworkCatalog, 'is_local_host', lambda host: is_local)
    monkeypatch.setattr(asyncio, 'sleep', AsyncMock())
    async with ModelClient(url=f'http://127.0.0.1:{unused_tcp_port}/v1', key='', model='any') as model:
        with pytest.raises(ProviderError) as caught:
            await model.ask(prompt='p', text='t')
    assert (caught.value.kind, caught.value.reason) == ('network', reason.format(port=unused_tcp_port))
    assert asyncio.sleep.await_count == (0 if is_local else 2)


async def test_page_in_place_of_api(provider_api: FakeProvider):
    """Адрес ведёт на сайт, а не на API: об этом сказано сразу, без повторов."""
    provider_api.failures = [lambda request: web.Response(text='<html>Welcome</html>', content_type='text/html')]
    async with ModelClient(url=provider_api.url, key='', model='any') as model:
        with pytest.raises(ModelError, match='has no chat API at this address'):
            await model.ask(prompt='p', text='t')
    assert len(provider_api.bodies) == 1


async def test_wrong_model_key(provider_api: FakeProvider):
    """Неверный ключ называется прямо и без повторов, а сам он из слов поставщика вырезан."""
    provider_api.answers.append((401, {'error': 'Incorrect API key provided: sk-1234'}))
    async with ModelClient(url=provider_api.url, key='sk-1234', model='any') as model:
        with pytest.raises(ModelError) as caught:
            await model.ask(prompt='p', text='t')
    assert str(caught.value) == '127.0.0.1 does not accept the API key: Incorrect API key provided: ***'
    assert len(provider_api.bodies) == 1


@pytest.mark.parametrize(('host', 'field_name'), [
    ('https://api.venice.ai/api/v1', 'venice_parameters'),
    ('https://openrouter.ai/api/v1', 'provider'),
])
def test_provider_gets_only_its_options(host: str, field_name: str):
    """Чужие поля другой поставщик счёл бы ошибкой запроса."""
    body = ModelClient(url=host, key='k', model='any')._generate_body(prompt='p', text='t', picture=None)
    assert body.keys() - {'model', 'messages', 'usage', 'reasoning'} == {field_name}
