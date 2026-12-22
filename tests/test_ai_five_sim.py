import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from aiohttp import web

from antidetect.ai.actions import ActionError, ActionRunner
from antidetect.ai.five_sim import FiveSimClient, FiveSimError, FiveSimSilentError
from antidetect.ai.secret_guard import SecretGuard
from antidetect.ai.service import AiService
from antidetect.ai.structures import AgentAction, AiRun, RentedNumber, SmsLimits
from antidetect.ai.value_book import ValueBook
from antidetect.manager import ProfileManager
from tests.conftest import wait_until

CODE_MESSAGE = {'sender': 'Shop', 'text': '52797 is your code', 'code': '52797'}


class FakeFiveSim:
    """5sim, который отвечает так же, как настоящий: отказы простым текстом, новый заказ с "sms": null."""

    def __init__(self):
        self.order_by_id: dict[int, dict] = {}
        self.paths: list[str] = []
        self.buy_queries: list[dict[str, str]] = []
        self.answers: list[web.Response] = []
        self.is_answer_lost: bool = False
        self.url: str = ''

    def add_order(self, order_id: int, **changes) -> dict:
        """Кладёт заказ в список аккаунта."""
        order = {
            'id': order_id,
            'phone': '+447700900123',
            'product': 'other',
            'country': 'england',
            'price': 0.07,
            'status': 'PENDING',
            'expires': '2030-01-01T00:00:00.000000Z',
            'sms': None,
        }
        self.order_by_id[order_id] = order | changes

        return self.order_by_id[order_id]

    def buy(self, request: web.Request) -> web.Response:
        """Продаёт номер, а ответ по просьбе теста теряет."""
        self.buy_queries.append(dict(request.query))
        order = self.add_order(len(self.order_by_id) + 1)
        if self.is_answer_lost:
            return web.Response(status=502, text='bad gateway')

        return web.json_response(order)

    async def handle(self, request: web.Request) -> web.Response:
        """Отвечает на любой путь API."""
        path = request.match_info['path']
        self.paths.append(path)
        if self.answers:
            return self.answers.pop(0)

        parts = path.split('/')
        if path == 'guest/countries':
            return web.json_response({'england': {'prefix': {'+44': 1}}, 'spain': {'prefix': {'+34': 1}}})
        if parts[0] == 'guest':
            return web.json_response({'other': {'Qty': 5, 'Price': 0.07}, 'telegram': {'Qty': 1, 'Price': 0.3}})
        if request.headers.get('Authorization') != 'Bearer good':
            return web.Response(status=401)
        if parts[1] == 'profile':
            return web.json_response({'balance': 12.5})
        if parts[1] == 'orders':
            return web.json_response({'Data': list(self.order_by_id.values())})
        if parts[1] == 'buy':
            return self.buy(request)

        order = self.order_by_id[int(parts[2])]
        order['status'] = {'finish': 'FINISHED', 'cancel': 'CANCELED'}.get(parts[1], order['status'])

        return web.json_response(order)


@pytest.fixture
async def five_sim() -> AsyncIterator[FakeFiveSim]:
    """Поддельный 5sim на своём порту."""
    fake = FakeFiveSim()
    app = web.Application()
    app.router.add_get('/{path:.*}', fake.handle)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, '127.0.0.1', 0)
    await site.start()
    fake.url = f'http://127.0.0.1:{runner.addresses[0][1]}'
    yield fake
    await runner.cleanup()


@pytest.fixture
async def client(five_sim: FakeFiveSim) -> AsyncIterator[FiveSimClient]:
    """Клиент с верным ключом и без долгих пауз."""
    async with FiveSimClient('good', url=five_sim.url) as client:
        client.retry_pauses_s = (0.0, 0.0)
        client.poll_interval_s = 0.01
        yield client


async def test_rent_keeps_the_price_limit(five_sim: FakeFiveSim, client: FiveSimClient):
    """Лимит цены уходит в 5sim, номер приходит и без кода страны."""
    order = await client.rent(product='Other ', country='England', max_price=0.5)
    assert five_sim.buy_queries == [{'maxPrice': '0.5'}]
    assert (order.phone, order.local_phone) == ('+447700900123', '7700900123')


async def test_lost_answer_buys_one_number(five_sim: FakeFiveSim, client: FiveSimClient):
    """Ответ на покупку потерялся: клиент находит купленный номер в заказах, а не платит второй раз."""
    five_sim.add_order(1)
    five_sim.is_answer_lost = True
    order = await client.rent(product='other', country='england')
    assert order.order_id == 2
    assert order.local_phone == '7700900123'
    assert len(five_sim.buy_queries) == 1


async def test_lost_answer_without_an_order(five_sim: FakeFiveSim, client: FiveSimClient, monkeypatch):
    """Покупка не дошла до 5sim: клиент говорит об ошибке и сам не покупает снова."""
    monkeypatch.setattr(five_sim, 'buy', lambda request: web.Response(status=502))
    with pytest.raises(FiveSimSilentError, match='HTTP 502'):
        await client.rent(product='other', country='england')
    assert sum('/buy/' in path for path in five_sim.paths) == 1


@pytest.mark.parametrize('status', [429, 503, 500])
async def test_busy_server_asked_again(five_sim: FakeFiveSim, client: FiveSimClient, status: int):
    """Лимит запросов и сбой сервера клиент пережидает."""
    five_sim.answers = [web.Response(status=status)]
    assert await client.fetch_balance() == 12.5
    assert five_sim.paths == ['user/profile', 'user/profile']


async def test_always_busy_server(five_sim: FakeFiveSim, client: FiveSimClient):
    """Занятый сервер не держит задачу вечно."""
    five_sim.answers = [web.Response(status=429) for _ in range(3)]
    with pytest.raises(FiveSimError, match='busy'):
        await client.fetch_balance()


async def test_refusal_is_plain_text(five_sim: FakeFiveSim, client: FiveSimClient, monkeypatch):
    """Отказ 5sim приходит текстом со статусом 200 и не похож на заказ."""
    monkeypatch.setattr(five_sim, 'buy', lambda request: web.Response(text='no free phones'))
    with pytest.raises(FiveSimError, match='^5sim: '):
        await client.rent(product='other', country='england')


async def test_wrong_key(five_sim: FakeFiveSim):
    """Неверный ключ называется прямо."""
    async with FiveSimClient('bad', url=five_sim.url) as client:
        with pytest.raises(FiveSimError, match='does not accept the API key'):
            await client.fetch_balance()


@pytest.mark.parametrize(('product', 'country', 'hint'), [
    ('telegramm', 'england', 'similar: telegram'),
    ('other', 'englnd', 'similar: england'),
])
async def test_unknown_name_gets_a_hint(client: FiveSimClient, product: str, country: str, hint: str):
    """Опечатка в сервисе или стране даёт похожие имена, номер не покупается."""
    with pytest.raises(FiveSimError, match=hint):
        await client.rent(product=product, country=country)


async def test_wait_skips_seen_messages(five_sim: FakeFiveSim, client: FiveSimClient):
    """Старое сообщение не выдаётся за новое."""
    five_sim.add_order(7, status='RECEIVED', sms=[CODE_MESSAGE])
    assert (await client.wait_message(order_id=7, seen_count=0, timeout_s=1.0)).code == '52797'
    assert await client.wait_message(order_id=7, seen_count=1, timeout_s=0.03) is None


async def test_wait_ends_with_the_order(five_sim: FakeFiveSim, client: FiveSimClient):
    """Закрытый номер сообщений уже не получит."""
    five_sim.add_order(7, status='TIMEOUT')
    with pytest.raises(FiveSimError, match='TIMEOUT'):
        await client.wait_message(order_id=7, seen_count=0, timeout_s=5.0)


@pytest.mark.parametrize(('messages', 'status'), [(None, 'CANCELED'), ([CODE_MESSAGE], 'FINISHED')])
async def test_give_back(five_sim: FakeFiveSim, client: FiveSimClient, messages: list | None, status: str):
    """Номер без сообщений отменяется, деньги возвращаются; номер с сообщением завершается."""
    five_sim.add_order(7, sms=messages)
    await client.give_back(7)
    assert five_sim.order_by_id[7]['status'] == status


async def test_message_beats_the_cancel(five_sim: FakeFiveSim, client: FiveSimClient, monkeypatch):
    """Код пришёл между проверкой и отменой: 5sim отмену отклоняет, а код не теряется."""
    five_sim.add_order(7)
    fetch_order = client.fetch_order

    async def fetch_late(order_id: int):
        order = await fetch_order(order_id)
        five_sim.add_order(7, status='RECEIVED', sms=[CODE_MESSAGE])
        five_sim.answers = [web.Response(status=400, text='order has sms')] if not order.messages else []
        return order

    monkeypatch.setattr(client, 'fetch_order', fetch_late)
    order = await client.cancel(7)
    assert (order.is_open, order.messages[0].code) == (True, '52797')


class Hands:
    """Действия с номером без браузера: сроки в долях секунды."""

    def __init__(self, client: FiveSimClient, answer: str = 'yes', **limits):
        self.open_ids: set[int] = set()
        self.number: RentedNumber | None = None
        self.questions: list[str] = []
        self.answer = answer
        fields = {'max_price': 1.0, 'wait_s': 0.12, 'resend_s': 0.0, 'max_numbers': 2}
        book = ValueBook({})
        self.actions = ActionRunner(
            task_text='',
            reader=SimpleNamespace(book=book, get_page=lambda: asyncio.sleep(0), dialog=None),
            guard=SecretGuard(book=book, find_trusted_hosts=list, on_trust=print),
            sms=client,
            sms_limits=SmsLimits(**(fields | limits)),
            on_number=self.keep,
            ask_person=self.ask,
        )

    def keep(self, number: RentedNumber):
        """Помнит открытые номера, как прогон."""
        self.number = number
        others = self.open_ids - {number.order_id}
        self.open_ids = others | {number.order_id} if number.is_open else others

    async def ask(self, question: str) -> str:
        """Человек отвечает сразу."""
        self.questions.append(question)

        return self.answer

    async def do(self, orders: str = '', **action) -> str:
        """Выполняет одно действие модели."""
        return await self.actions.run(action=AgentAction(**action), view=None, orders=orders)

    async def rent(self):
        """Берёт номер и вводит его на сайте."""
        await self.do(do='rent_number', text='other', country='england')
        self.actions.is_number_used = True


async def test_silent_number_is_cancelled(five_sim: FakeFiveSim, client: FiveSimClient):
    """Код не пришёл в срок: приложение само отменяет номер, и модель узнаёт, сколько номеров осталось."""
    hands = Hands(client)
    await hands.rent()
    assert hands.open_ids == {1}
    with pytest.raises(ActionError, match='the number is cancelled: rent another one .* allows 1 more'):
        await hands.do(do='wait_sms')
    assert five_sim.order_by_id[1]['status'] == 'CANCELED'
    assert not hands.open_ids


async def test_site_is_asked_to_send_again(five_sim: FakeFiveSim, client: FiveSimClient):
    """До отмены модель один раз просит сайт выслать код снова, потом ждёт весь остаток срока."""
    hands = Hands(client, wait_s=0.3, resend_s=0.05)
    await hands.rent()
    with pytest.raises(ActionError, match='sends it again'):
        await hands.do(do='wait_sms')
    assert five_sim.order_by_id[1]['status'] == 'PENDING'
    five_sim.add_order(1, status='RECEIVED', sms=[CODE_MESSAGE])
    assert '{sms_code} = 52797' in await hands.do(do='wait_sms')


async def test_number_with_a_code_stays(five_sim: FakeFiveSim, client: FiveSimClient):
    """Второй код не пришёл: номер, который уже получил SMS, не отменяется, в конце он завершается."""
    hands = Hands(client)
    await hands.rent()
    five_sim.add_order(1, status='RECEIVED', sms=[CODE_MESSAGE])
    await hands.do(do='wait_sms')
    with pytest.raises(ActionError, match='the number stays open'):
        await hands.do(do='wait_sms')
    await hands.actions.give_back_number()
    assert five_sim.order_by_id[1]['status'] == 'FINISHED'
    assert (hands.number.has_message, hands.number.is_open) == (True, False)


async def test_more_numbers_after_a_question(five_sim: FakeFiveSim, client: FiveSimClient):
    """Номера кончились: новые берутся только после ответа человека."""
    hands = Hands(client, max_numbers=1)
    await hands.rent()
    with pytest.raises(ActionError, match='ask the person whether to rent more'):
        await hands.rent()
    await hands.do(do='ask', text='One more number?')
    await hands.rent()
    assert [order['status'] for order in five_sim.order_by_id.values()] == ['CANCELED', 'PENDING']


async def test_task_can_say_its_own_time(five_sim: FakeFiveSim, client: FiveSimClient):
    """Срок из запроса человека важнее срока из настроек."""
    hands = Hands(client, wait_s=100.0)
    await hands.rent()
    with pytest.raises(ActionError, match='cancelled'):
        await asyncio.wait_for(
            hands.do(do='wait_sms', text='0.001', orders='Жди код 0.001 минуты'),
            timeout=3.0,
        )


async def test_model_cannot_wait_longer_than_the_settings(five_sim: FakeFiveSim, client: FiveSimClient):
    """Модель сама назвала 10 минут, хотя в задаче их нет: действует срок из настроек."""
    hands = Hands(client)
    await hands.rent()
    with pytest.raises(ActionError, match='cancelled'):
        await asyncio.wait_for(
            hands.do(do='wait_sms', text='10', orders='Deliver to 10 Downing Street'),
            timeout=3.0,
        )


async def test_number_is_cancelled_before_it_expires(five_sim: FakeFiveSim, client: FiveSimClient, monkeypatch):
    """Прогон ждёт человека, а срок номера кончается: отмена успевает раньше, и деньги возвращаются."""
    expires = (datetime.now(UTC) + timedelta(seconds=10.1)).isoformat()
    monkeypatch.setattr(five_sim, 'buy', lambda request: web.json_response(five_sim.add_order(1, expires=expires)))
    hands = Hands(client)
    await hands.rent()
    await wait_until(lambda: not hands.open_ids, 'the number is still open')
    assert five_sim.order_by_id[1]['status'] == 'CANCELED'


async def test_unreachable_5sim_leaves_the_order(five_sim: FakeFiveSim, client: FiveSimClient):
    """5sim молчит в конце прогона: номер остаётся в записях, чтобы закрыть его при следующем запуске."""
    hands = Hands(client)
    await hands.rent()
    five_sim.answers = [web.Response(status=503) for _ in range(3)]
    await hands.actions.give_back_number()
    assert hands.open_ids == {1}


@pytest.mark.parametrize(('answers', 'status', 'left'), [
    ([], 'CANCELED', []),
    ([(400, 'order not found')], 'PENDING', []),
    ([(503, '')] * 3, 'PENDING', [1]),
])
async def test_left_numbers_close_at_the_next_start(five_sim, tmp_path, monkeypatch, answers, status, left):
    """Приложение упало с открытым номером: при запуске он закрывается, а при молчании 5sim ждёт следующего раза."""
    five_sim.add_order(1)
    five_sim.answers = [web.Response(status=code, text=text) for code, text in answers]
    manager = ProfileManager(tmp_path / 'data')
    manager.store.save_settings(manager.store.settings.model_copy(update={'five_sim_key': 'good'}))
    run = AiRun(task_id='t', profile_id='p', profile_name='ann', model='m')
    number = RentedNumber(order_id=1, phone='+447911123456', product='other', country='england', price=0.1)
    AiService(manager)._keep_number(run=run, number=number)

    def make_client(key: str) -> FiveSimClient:
        client = FiveSimClient(key, url=five_sim.url)
        client.retry_pauses_s = (0.0, 0.0)
        return client

    monkeypatch.setattr('antidetect.ai.service.FiveSimClient', make_client)
    await AiService(manager).close_left_numbers()
    assert AiService(manager).run_by_id[run.run_id].open_order_ids == left
    assert five_sim.order_by_id[1]['status'] == status


@pytest.mark.parametrize(('key', 'run_count', 'is_allowed'), [
    ('sim-key', 1, True),
    ('sim-key', 2, False),
    ('', 1, False),
])
def test_only_single_run_rents_number(tmp_path, key: str, run_count: int, is_allowed: bool):
    """Сам берёт номер только запуск в одном профиле, в пачке ИИ просит номер у человека."""
    service = AiService(ProfileManager(tmp_path / 'data'))
    store = service.manager.store
    store.save_settings(store.settings.model_copy(update={'five_sim_key': key}))
    runs = [
        AiRun(task_id='t1', profile_id=f'p{index}', profile_name='', batch_id='b1', model='m')
        for index in range(run_count)
    ]
    service.run_by_id = {run.run_id: run for run in runs}
    assert service._is_rent_allowed(runs[0]) is is_allowed
