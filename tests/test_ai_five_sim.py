from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from aiohttp import web

from antidetect.ai.five_sim import FiveSimClient, FiveSimError, FiveSimSilentError
from antidetect.ai.phone_line import PhoneLine, PhoneLineError
from antidetect.ai.service import AiService, AiUnavailableError
from antidetect.ai.structures import (
    AiRun,
    AiTask,
    EntryKind,
    NumberChoice,
    RentedNumber,
    RunEntry,
    TaskPath,
    ValueKind,
    ValueSource,
)
from antidetect.ai.value_book import ValueBook
from antidetect.manager import ProfileManager
from tests.conftest import wait_until

CODE_MESSAGE = {'sender': 'Shop', 'text': '52797 is your code', 'code': '52797'}
CHOICE = NumberChoice(
    product='other',
    service_title='Other: any site or app',
    country='england',
    country_title='England',
    prefix='+44',
    operator='virtual1',
    max_price=0.1,
)
COUNTRIES = {
    'england': {'iso': {'gb': 1}, 'prefix': {'+44': 1}, 'text_en': 'England'},
    'spain': {'iso': {'es': 1}, 'prefix': {'+34': 1}, 'text_en': 'Spain'},
}
OPERATORS_BY_COUNTRY = {
    'england': {
        'virtual1': {'cost': 0.07, 'count': 5, 'rate': 3.2, 'rate24': 38.1},
        'virtual2': {'cost': 0.3, 'count': 2, 'rate720': 61.0},
        'virtual3': {'cost': 0.01, 'count': 0},
    },
    'spain': {'virtual1': {'cost': 0.2, 'count': 0}},
    'belarus': {'virtual1': {'cost': 0.2, 'count': 7}},
}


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

    @staticmethod
    def list_prices(product: str, country: str = '') -> dict | None:
        """Цены: с одной страной она снаружи, без неё снаружи сервис, а на неизвестную пару приходит null."""
        if not country:
            return {product: OPERATORS_BY_COUNTRY}

        return {country: {product: OPERATORS_BY_COUNTRY[country]}} if product == 'other' else None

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
            return web.json_response(COUNTRIES)
        if path == 'guest/prices':
            return web.json_response(self.list_prices(**request.query))
        if parts[0] == 'guest':
            prices = {'zoo': (5, 0.07), 'other': (5, 0.07), 'gone': (0, 0.1), 'telegram': (1, 0.3)}
            return web.json_response({name: {'Qty': qty, 'Price': price} for name, (qty, price) in prices.items()})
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


async def test_services_popular_first(client: FiveSimClient):
    """Известные сервисы сверху, без номеров не показаны, имена как у людей."""
    services = await client.fetch_services()
    assert [offer.title for offer in services] == ['Telegram', 'Other: any site or app', 'Zoo']


async def test_countries_with_their_operators(client: FiveSimClient):
    """Операторы стоят по доставке, без номеров не видны ни они, ни страны."""
    (england,) = await client.fetch_countries('other')
    assert [offer.operator for offer in england.operators] == ['virtual2', 'virtual1']
    assert (england.title, england.prefix, england.rate) == ('England', '+44', 61.0)
    assert (england.total.price, england.total.count) == (0.07, 7)
    assert england.operators[1].rate_by_period == {'24 hours': 38.1}


@pytest.mark.parametrize(('changes', 'price'), [
    ({}, 0.07),
    ({'operator': 'any'}, 0.07),
    ({'operator': 'virtual3'}, None),
    ({'country': 'spain'}, None),
    ({'product': 'telegram'}, None),
])
async def test_offer_of_a_choice(client: FiveSimClient, changes: dict, price: float | None):
    """Цена выбранного номера сейчас, а без номеров её нет."""
    offer = await client.find_offer(CHOICE.model_copy(update=changes))
    assert (offer.price if offer else None) == price


@pytest.mark.parametrize(('operator', 'query'), [('virtual1', {}), ('any', {'maxPrice': '0.5'})])
async def test_chosen_operator_is_rented(five_sim, client, operator: str, query: dict):
    """Номер берётся у выбранного оператора, лимит цены 5sim понимает только у любого."""
    order = await client.rent(CHOICE.model_copy(update={'operator': operator}), max_price=0.5)
    assert five_sim.paths[-1] == f'user/buy/activation/england/{operator}/other'
    assert five_sim.buy_queries == [query]
    assert (order.phone, order.local_phone) == ('+447700900123', '7700900123')


async def test_lost_answer_buys_one_number(five_sim: FakeFiveSim, client: FiveSimClient):
    """Ответ на покупку потерялся: клиент находит купленный номер в заказах, а не платит второй раз."""
    five_sim.add_order(1)
    five_sim.is_answer_lost = True
    order = await client.rent(CHOICE, max_price=0.1)
    assert order.order_id == 2
    assert order.local_phone == '7700900123'
    assert len(five_sim.buy_queries) == 1


async def test_lost_answer_without_an_order(five_sim: FakeFiveSim, client: FiveSimClient, monkeypatch):
    """Покупка не дошла до 5sim: клиент говорит об ошибке и сам не покупает снова."""
    monkeypatch.setattr(five_sim, 'buy', lambda request: web.Response(status=502))
    with pytest.raises(FiveSimSilentError, match='HTTP 502'):
        await client.rent(CHOICE, max_price=0.1)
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
        await client.rent(CHOICE, max_price=0.1)


async def test_wrong_key(five_sim: FakeFiveSim):
    """Неверный ключ называется прямо."""
    async with FiveSimClient('bad', url=five_sim.url) as client:
        with pytest.raises(FiveSimError, match='does not accept the API key'):
            await client.fetch_balance()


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


class Line:
    """Линия номера без браузера: сроки в долях секунды, человек отвечает сразу."""

    def __init__(self, client: FiveSimClient, answers: tuple[str, ...] = (), texts: dict | None = None, **choice):
        self.number: RentedNumber | None = None
        self.questions: list[str] = []
        self.answers = list(answers)
        self.choice = CHOICE.model_copy(update={'wait_s': 0.12, 'resend_s': 0.0} | choice)
        self.book = ValueBook(texts or {})
        self.phone = self.make(client)

    def make(self, client: FiveSimClient, asks_always: bool = False) -> PhoneLine:
        """Линия с одним значением для номера и одним для кода."""
        return PhoneLine(
            sms=client,
            book=self.book,
            number_names=['mobile'],
            code_names=['code'],
            find_choice=lambda: self.choice,
            asks_always=asks_always,
            on_number=self.keep,
        )

    def keep(self, number: RentedNumber):
        """Помнит последний номер, как прогон."""
        self.number = number

    async def ask(self, question: str, answers: tuple[str, ...]) -> str:
        """Отвечает на вопрос приложения."""
        self.questions.append(question)

        return self.answers.pop(0)

    async def type(self, text: str) -> str:
        """Модель вводит значение в поле, поле его принимает."""
        news = await self.phone.prepare(text=text, ask_person=self.ask)
        self.phone.mark_typed(self.book.fill(text))

        return news


async def test_typed_number_is_rented_once(five_sim: FakeFiveSim, client: FiveSimClient):
    """Номер берётся в момент ввода и остаётся тем же: и целиком, и без кода страны."""
    line = Line(client)
    assert '{mobile} is a phone number of England, +44' in line.phone.generate_values()[0]
    assert await line.type('{mobile}') == 'rented +447700900123 for $0.07'
    assert await line.type('{mobile_local}') == ''
    assert line.book.text_by_name == {'mobile': '+447700900123', 'mobile_local': '7700900123'}
    assert five_sim.paths.count('user/buy/activation/england/virtual1/other') == 1
    assert not line.questions


async def test_code_is_typed_once(five_sim: FakeFiveSim, client: FiveSimClient):
    """Код приходит при вводе. Поле его не приняло: повторный ввод не ждёт нового SMS."""
    line = Line(client)
    await line.type('{mobile}')
    five_sim.add_order(1, status='RECEIVED', sms=[CODE_MESSAGE])
    assert await line.phone.prepare(text='{code}', ask_person=line.ask) == 'the message: 52797 is your code'
    assert await line.type('{code}') == ''
    assert line.book.fill('{code}') == '52797'
    with pytest.raises(PhoneLineError, match='no new message has come, the number stays open'):
        await line.type('{code}')
    await line.phone.give_back()
    assert five_sim.order_by_id[1]['status'] == 'FINISHED'
    assert (line.number.has_message, line.number.is_open) == (True, False)


async def test_code_before_the_number(five_sim: FakeFiveSim, client: FiveSimClient):
    """Кода нет, пока на сайте нет номера: приложение не ждёт впустую."""
    line = Line(client)
    with pytest.raises(PhoneLineError, match='type {mobile} into the site first'):
        await line.type('{code}')
    await line.phone.prepare(text='{mobile}', ask_person=line.ask)
    with pytest.raises(PhoneLineError, match='does not have the number yet'):
        await line.type('{code}')


async def test_message_without_a_code(five_sim: FakeFiveSim, client: FiveSimClient):
    """5sim не нашёл в SMS кода: модель читает текст сама."""
    line = Line(client)
    await line.type('{mobile}')
    five_sim.add_order(1, status='RECEIVED', sms=[{'text': 'Open shop.example/a7', 'code': ''}])
    with pytest.raises(PhoneLineError, match='Open shop.example/a7'):
        await line.type('{code}')


async def test_silent_number_is_replaced(five_sim: FakeFiveSim, client: FiveSimClient):
    """Код не пришёл в срок: номер отменён, следующий ввод берёт другой, а сверх лимита спрашивает человека."""
    line = Line(client, answers=('No',), max_numbers=2)
    for _ in range(2):
        await line.type('{mobile}')
        with pytest.raises(PhoneLineError, match='type {mobile} there, it is another number now'):
            await line.type('{code}')
    with pytest.raises(PhoneLineError, match='rents no number'):
        await line.type('{mobile}')
    assert line.questions == ['This run has rented 2 numbers. Go on with others? One costs $0.07 now.']
    assert [order['status'] for order in five_sim.order_by_id.values()] == ['CANCELED', 'CANCELED']
    assert not line.book.text_by_name


async def test_no_of_the_person_holds(five_sim: FakeFiveSim, client: FiveSimClient):
    """Человек отказался платить: второй раз прогон его не спрашивает."""
    line = Line(client, answers=('No',), max_price=0.05)
    for _ in range(2):
        with pytest.raises(PhoneLineError, match='rents no number'):
            await line.type('{mobile}')
    assert len(line.questions) == 1


async def test_site_is_asked_to_send_again(five_sim: FakeFiveSim, client: FiveSimClient):
    """До отмены модель один раз просит сайт выслать код снова, потом ждёт весь остаток срока."""
    line = Line(client, wait_s=0.3, resend_s=0.05)
    await line.type('{mobile}')
    with pytest.raises(PhoneLineError, match='sends it again'):
        await line.type('{code}')
    assert five_sim.order_by_id[1]['status'] == 'PENDING'
    five_sim.add_order(1, status='RECEIVED', sms=[CODE_MESSAGE])
    assert '52797' in await line.type('{code}')


@pytest.mark.parametrize(('operator', 'max_price', 'question', 'query'), [
    ('virtual1', 0.05, 'costs $0.07 now, more than your $0.05', {}),
    ('any', 0.05, 'costs $0.07 now, more than your $0.05', {'maxPrice': '0.07'}),
    ('any', 0.5, '', {'maxPrice': '0.5'}),
])
async def test_dear_number_needs_a_yes(five_sim, client, operator: str, max_price: float, question: str, query: dict):
    """Номер подорожал: прогон спрашивает и платит не больше, чем человек разрешил."""
    line = Line(client, answers=('Yes, rent it',), operator=operator, max_price=max_price)
    await line.type('{mobile}')
    assert [question in asked for asked in line.questions] == [True] * bool(question)
    assert five_sim.buy_queries == [query]


async def test_each_of_many_runs_asks(five_sim: FakeFiveSim, client: FiveSimClient):
    """Запуск в нескольких профилях не скупает номера молча: каждый прогон спрашивает."""
    line = Line(client, answers=('Yes, rent it',))
    line.phone = line.make(client, asks_always=True)
    await line.type('{mobile}')
    assert line.questions == ['Other: any site or app, England, operator virtual1: rent a number for $0.07?']


async def test_sold_out_operator_is_changed(five_sim: FakeFiveSim, client: FiveSimClient):
    """Номера оператора кончились: человек выбирает в задаче другого, и прогон продолжает с ним."""
    line = Line(client, operator='virtual3')

    async def choose(question: str, answers: tuple[str, ...]) -> str:
        line.questions.append(question)
        line.choice = line.choice.model_copy(update={'operator': 'virtual2', 'max_price': 1.0})
        return answers[0]

    line.ask = choose
    await line.type('{mobile}')
    assert '5sim has no numbers now' in line.questions[0]
    assert 'user/buy/activation/england/virtual2/other' in five_sim.paths


async def test_refused_number_is_replaced(five_sim: FakeFiveSim, client: FiveSimClient):
    """Сайт не принял номер: модель возвращает его, следующий ввод берёт другой."""
    line = Line(client)
    with pytest.raises(PhoneLineError, match='no number is rented yet'):
        await line.phone.take_another()
    await line.type('{mobile}')
    await line.phone.take_another()
    await line.type('{mobile}')
    assert [order['status'] for order in five_sim.order_by_id.values()] == ['CANCELED', 'PENDING']


async def test_run_that_goes_on_keeps_its_number(five_sim: FakeFiveSim, client: FiveSimClient):
    """Прогон продолжается после конца: вход идёт с прежним номером, новый не покупается."""
    line = Line(client, texts={'mobile': '+447700900123'})
    assert await line.type('{mobile_local}') == ''
    assert line.book.fill('{mobile_local}') == '7700900123'
    with pytest.raises(PhoneLineError, match='closed and gets no more messages'):
        await line.type('{code}')
    assert not five_sim.order_by_id


async def test_number_is_cancelled_before_it_expires(five_sim: FakeFiveSim, client: FiveSimClient, monkeypatch):
    """Прогон ждёт человека, а срок номера кончается: отмена успевает раньше, и деньги возвращаются."""
    expires = (datetime.now(UTC) + timedelta(seconds=10.1)).isoformat()
    monkeypatch.setattr(five_sim, 'buy', lambda request: web.json_response(five_sim.add_order(1, expires=expires)))
    line = Line(client)
    await line.type('{mobile}')
    await wait_until(lambda: not line.number.is_open, 'the number is still open')
    assert five_sim.order_by_id[1]['status'] == 'CANCELED'
    assert not line.book.text_by_name


async def test_unreachable_5sim_leaves_the_order(five_sim: FakeFiveSim, client: FiveSimClient):
    """5sim молчит в конце прогона: номер остаётся в записях, чтобы закрыть его при следующем запуске."""
    line = Line(client)
    await line.type('{mobile}')
    five_sim.answers = [web.Response(status=503) for _ in range(3)]
    await line.phone.give_back()
    assert line.number.is_open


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


@pytest.fixture
def service(tmp_path) -> AiService:
    """Сервис с задачей, где телефон и код берутся в 5sim."""
    service = AiService(ProfileManager(tmp_path / 'data'))
    service.save_task(
        AiTask(
            task_id='t1',
            prompt='Sign up with {mobile}, then type {code}',
            source_by_name={
                'mobile': ValueSource(kind=ValueKind.NUMBER),
                'code': ValueSource(kind=ValueKind.CODE),
            },
            number=CHOICE,
        ),
    )

    return service


def make_run(service: AiService, **changes) -> AiRun:
    """Прогон этой задачи."""
    task = service.task_by_id['t1']
    fields = {'task_id': 't1', 'profile_id': 'p1', 'profile_name': 'ann', 'batch_id': 'b1', 'model': 'm'}
    run = AiRun(**(fields | changes), entries=[RunEntry(kind=EntryKind.PERSON, text=task.prompt)])
    service.run_by_id[run.run_id] = run

    return run


@pytest.mark.parametrize(('run_count', 'asks_always'), [(1, False), (2, True)])
def test_only_single_run_rents_without_a_question(service, client, run_count: int, asks_always: bool):
    """Сам берёт номер только запуск в одном профиле, в пачке каждый прогон спрашивает человека."""
    runs = [make_run(service, profile_id=f'p{index}') for index in range(run_count)]
    phone = service._generate_phone_line(run=runs[0], sms=client, book=ValueBook({}))
    assert (phone.number_names, phone.code_names, phone.asks_always) == (['mobile'], ['code'], asks_always)


def test_task_without_a_number_has_no_line(service: AiService, client: FiveSimClient):
    """Ни одно значение не из 5sim: прогон ничего не покупает и спрашивает номер у человека."""
    service.task_by_id['t1'].source_by_name['mobile'] = ValueSource()
    assert service._generate_phone_line(run=make_run(service), sms=client, book=ValueBook({})) is None


def test_number_with_a_message_is_in_the_results(service: AiService):
    """Номер аккаунта виден в результатах, а отменённый без SMS там не остаётся: он уже чужой."""
    run = make_run(service)
    number = RentedNumber(order_id=1, phone='+447700900123', product='other', country='england', price=0.07)
    service._keep_number(run=run, number=number)
    assert run.text_by_name == {'mobile': '+447700900123'}
    service._keep_number(run=run, number=number.model_copy(update={'is_open': False}))
    assert not run.text_by_name
    service._keep_number(run=run, number=number.model_copy(update={'is_open': False, 'has_message': True}))
    assert run.text_by_name == {'mobile': '+447700900123'}


@pytest.mark.parametrize(('changes', 'key', 'reason'), [
    ({'number': NumberChoice()}, 'good', '{mobile}: choose a number at 5sim'),
    ({}, '', '{mobile}: add the key'),
    ({'source_by_name': {'code': ValueSource(kind=ValueKind.CODE)}}, 'good', '{code} is a code from 5sim'),
])
def test_start_without_a_number(service: AiService, changes: dict, key: str, reason: str):
    """Нет ключа, выбора или самого номера: сказано до запуска браузера."""
    store = service.manager.store
    store.save_settings(store.settings.model_copy(update={'five_sim_key': key}))
    task = service.task_by_id['t1'].model_copy(update=changes)
    name = next(iter(task.source_by_name))
    with pytest.raises(AiUnavailableError, match=reason):
        service._raise_if_empty(task=task, name=name)


def test_code_of_a_message_is_no_secret():
    """{otp} похоже на пароль, но код из SMS прогон вводит без вопроса о сайте."""
    assert ValueBook({'otp': '52797'}).is_secret('otp')
    assert not ValueBook({'otp': '52797'}, open_names=['otp']).is_secret('otp')


def test_task_of_3_1_0_loads():
    """Действия rent_number больше нет: задача открывается, только путь повтора начинается заново."""
    task = AiTask.model_validate({
        'prompt': 'Sign up',
        'path': {'run_id': 'r1', 'turns': [{'key': 'a', 'actions': [{'do': 'rent_number', 'text': 'other'}]}]},
    })
    assert (task.prompt, task.path) == ('Sign up', TaskPath())
