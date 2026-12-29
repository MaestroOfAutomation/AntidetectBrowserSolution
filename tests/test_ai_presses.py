import asyncio
from types import SimpleNamespace

import pytest
from patchright.async_api import TimeoutError as PlaywrightTimeoutError

from antidetect.ai import site_watch
from antidetect.ai.actions import ActionError, ActionRunner
from antidetect.ai.page_reader import PageReader
from antidetect.ai.secret_guard import SecretGuard
from antidetect.ai.site_watch import SiteWatch
from antidetect.ai.structures import AgentAction, PageElement, PageView
from antidetect.ai.value_book import ValueBook

ORDER = AgentAction(do='click', on=2)
CHECKOUT_URL = 'https://shop.example/checkout'


class Clock:
    """Часы, которые идут по команде."""

    def __init__(self):
        self.now: float = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    """Часы для запросов браузера."""
    clock = Clock()
    monkeypatch.setattr(site_watch, 'monotonic', clock)

    return clock


def make_request(url: str, method: str = 'POST', kind: str = 'fetch', in_frame: bool = False) -> SimpleNamespace:
    """Запрос страницы или её фрейма."""
    return SimpleNamespace(
        url=url,
        method=method,
        resource_type=kind,
        is_navigation_request=lambda: kind == 'document',
        frame=SimpleNamespace(parent_frame=SimpleNamespace() if in_frame else None, page=None),
    )


class Request(SimpleNamespace):
    """Запрос, который можно держать в наборе."""

    __hash__ = object.__hash__


def send(watch: SiteWatch, **traits) -> Request:
    """Отправляет запрос."""
    request = Request(**vars(make_request(**traits)))
    watch._add(request)

    return request


@pytest.mark.parametrize(('traits', 'is_waited'), [
    ({'url': 'https://shop.example/order'}, True),
    ({'url': 'https://api.shop.example/order'}, True),
    ({'url': 'https://shop.example/next', 'method': 'GET', 'kind': 'document'}, True),
    # Счётчик посещений за прокси молчит минутами, чат держит GET открытым, реклама грузит свой фрейм.
    ({'url': 'https://stats.example/collect'}, False),
    ({'url': 'https://shop.example/chat', 'method': 'GET'}, False),
    ({'url': 'https://ads.example/', 'method': 'GET', 'kind': 'document', 'in_frame': True}, False),
])
def test_what_press_waits_for(clock: Clock, traits: dict, is_waited: bool):
    """Сайт думает над заказом 9 секунд: этого ответа стоит дождаться, чужих и вечных запросов нет."""
    watch = SiteWatch(context=None, is_own=lambda page: True)
    watch.start_press('shop.example')
    request = send(watch, **traits)
    clock.now += 9.0
    assert (watch.is_sending(), watch.is_loading()) == (is_waited, is_waited)
    watch._receive(SimpleNamespace(request=request))
    # Ответ пришёл, страница рисует его ещё мгновение.
    assert not watch.is_sending()
    assert watch.is_loading() is is_waited
    clock.now += 0.5
    assert not watch.is_loading()


def test_answer_that_never_comes(clock: Clock):
    """Ждать дольше 15 секунд незачем, но минуту после нажатия второе такое же ещё опасно."""
    watch = SiteWatch(context=None, is_own=lambda page: True)
    watch.start_press('shop.example')
    send(watch, url='https://shop.example/order')
    clock.now += 16.0
    assert (watch.is_sending(), watch.is_unanswered()) == (False, True)
    clock.now += 45.0
    assert not watch.is_unanswered()


def test_requests_that_follow_each_other(clock: Clock):
    """Сайт сначала проверяет форму, потом шлёт заказ: ждём и второй запрос, но не вечный опрос."""
    watch = SiteWatch(context=None, is_own=lambda page: True)
    watch.start_press('shop.example')
    for _ in range(3):
        request = send(watch, url='https://shop.example/check')
        clock.now += 14.0
        assert watch.is_sending()
        watch._receive(SimpleNamespace(request=request))
    send(watch, url='https://shop.example/check')
    assert not watch.is_sending()


def test_own_requests_of_page(clock: Clock):
    """Страница сама шлёт данные до нажатия и через полминуты после него: к нажатию это не относится."""
    watch = SiteWatch(context=None, is_own=lambda page: True)
    send(watch, url='https://shop.example/poll')
    watch.start_press('shop.example')
    clock.now += 30.0
    send(watch, url='https://shop.example/poll')
    assert not watch.is_unanswered()
    assert not watch.has_sent


class SlowPage:
    """Вкладка, где кнопка исчезает вскоре после ответа сайта."""

    url = CHECKOUT_URL

    def __init__(self):
        self.lines: str = '- button "Order" [ref=e1] [box=0,0,90,30]'

    def is_closed(self) -> bool:
        """Вкладка открыта."""
        return False

    async def aria_snapshot(self, mode: str, boxes: bool, timeout: float) -> str:
        """Строки страницы сейчас."""
        return self.lines

    def locator(self, selector: str) -> SimpleNamespace:
        """Полей для сообщений на странице нет."""
        return SimpleNamespace(evaluate_all=lambda script: asyncio.sleep(0, result=[]))


async def test_page_is_read_after_answer():
    """Ответ пришёл между двумя снимками: читается страница с ответом, а не прежняя с кнопкой."""
    page = SlowPage()
    reader = PageReader(context=None, page=page, book=ValueBook({}))
    reader.settle_interval_s = 0.02
    reader.settle_timeout_s = 0.4
    reader.watch.draw_pause_s = 0.15
    reader.watch.is_own = lambda page: True
    reader.watch.start_press('shop.example')
    request = send(reader.watch, url='https://shop.example/order')

    async def answer():
        await asyncio.sleep(0.6)
        reader.watch._receive(SimpleNamespace(request=request))
        await asyncio.sleep(0.05)
        page.lines = '- heading "Your order is A-17" [ref=e2] [box=0,0,90,30]'

    answering = asyncio.create_task(answer())
    elements = await asyncio.wait_for(reader.settle(), timeout=5.0)
    assert [element.name for element in elements] == ['Your order is A-17']
    await answering


def make_view(url: str = CHECKOUT_URL, count: str = '2', button: str = 'Order', nearby: str = '') -> PageView:
    """Страница заказа: количество и кнопка."""
    box = (0.0, 0.0, 90.0, 30.0)
    elements = [
        PageElement(1, 'e1', 'textbox', 'Tickets', count, '', (), (), box),
        PageElement(2, f'ref of {button}', 'button', button, '', nearby, (), (), box),
    ]

    return PageView(url=url, text='', elements=elements)


class Hands:
    """Действия над страницей заказа, нажатия только записываются."""

    def __init__(self):
        reader = PageReader(context=None, page=None, book=ValueBook({}))
        reader.get_page = lambda: asyncio.sleep(0, result=SimpleNamespace(url=CHECKOUT_URL))
        reader.watch.is_own = lambda page: True
        reader.watch.poll_s = 0.01
        reader.watch.draw_pause_s = 0.15
        self.watch: SiteWatch = reader.watch
        self.reader: PageReader = reader
        self.press_count: int = 0
        self.is_covered: bool = False
        self.actions = ActionRunner(
            task_text='',
            reader=reader,
            guard=SecretGuard(book=reader.book, find_trusted_hosts=list, on_trust=print, site_by_name={}),
            phone=None,
            ask_person=None,
            find_given_text=str,
        )
        self.actions._locate = lambda **_: asyncio.sleep(0, result=self)

    async def evaluate(self, script: str, timeout: float) -> str:
        """Сайт, на котором стоит кнопка."""
        return 'shop.example'

    async def count(self) -> int:
        """Кнопка на странице."""
        return 1

    async def bounding_box(self, timeout: float) -> None:
        """Прокрутить кнопку некуда."""

    async def click(self, timeout: float):
        """Нажимает, если кнопка ничем не закрыта."""
        if self.is_covered:
            raise PlaywrightTimeoutError('Timeout 10000ms exceeded: click: <div> intercepts pointer events')

        self.press_count += 1

    async def press(self, view: PageView, action: AgentAction = ORDER):
        """Нажимает кнопку страницы."""
        self.reader.elements = view.elements
        await self.actions.run(action=action, view=view)


@pytest.mark.parametrize(('again', 'action'), [
    ({}, ORDER),
    ({'count': '3'}, ORDER),
    # Enter в поле и кнопка рядом шлют одну и ту же форму.
    ({}, AgentAction(do='press', text='Enter')),
    ({}, AgentAction(do='press', text='return')),
])
async def test_second_press_waits_for_answer(again: dict, action: AgentAction):
    """Заказ ещё у сайта: второй раз он не уходит, а после ответа с ошибкой та же кнопка нажимается сразу."""
    hands = Hands()
    await hands.press(make_view())
    request = send(hands.watch, url='https://shop.example/order')
    with pytest.raises(ActionError, match='has not answered to the last press yet'):
        await hands.press(make_view(**again), action=action)
    assert hands.press_count == 1
    hands.watch._receive(SimpleNamespace(request=request))
    await hands.press(make_view())
    assert hands.press_count == 2


async def test_rest_of_plan_waits_for_answer():
    """В одном ответе модели «Сохранить» и следующий шаг: шаг идёт после ответа сайта и только на той же странице."""
    hands = Hands()
    view = make_view()
    await hands.press(view)
    request = send(hands.watch, url='https://shop.example/order')
    shown = [view.elements]
    hands.reader.read_elements = lambda: asyncio.sleep(0, result=shown[0])

    async def answer():
        await asyncio.sleep(0.05)
        hands.watch._receive(SimpleNamespace(request=request))
        await asyncio.sleep(0.05)
        shown[0] = make_view(button='Print the ticket').elements

    answering = asyncio.create_task(answer())
    change = await hands.actions.find_change(action=ORDER, last_action=ORDER, view=view)
    assert change == 'the page has no button "Order" any more'
    await answering


async def test_check_gets_what_button_sent():
    """Проверке итога мало последней страницы: какой товар взят из каких и что было в полях, видно только при нажатии."""
    hands = Hands()
    view = make_view(button='Add to cart', nearby='$29.99')
    others = [
        element._replace(number=number, nearby=nearby)
        for number, nearby in ((3, '$9.99'), (4, '$7.99'), (5, '$9.99'))
        for element in view.elements[1:]
    ]
    hands.is_covered = True
    with pytest.raises(PlaywrightTimeoutError):
        await hands.press(view)
    hands.is_covered = False
    # Щелчок по полю ничего не отправляет, но поля перед кнопкой те же.
    await hands.press(view, action=AgentAction(do='click', on=1))
    await hands.press(view._replace(elements=[*view.elements, *others]))
    await hands.press(make_view(url='https://shop.example/cart'))
    assert hands.actions.presses.generate_proof().splitlines() == [
        'click button "Add to cart" near: $29.99. the others there: $9.99 | $7.99. fields: textbox "Tickets" = "2"',
        'click button "Order". fields: the same',
    ]


def leave_empty(view: PageView, *names: str) -> PageView:
    """Та же страница, где в форме пусты эти поля, а под ней стоит рассылка."""
    field, button = view.elements
    empty_fields = [field._replace(ref=name, name=name, value='') for name in (*names, 'News to your e-mail')]

    return view._replace(elements=[field, *empty_fields[:-1], button, empty_fields[-1]])


async def test_check_sees_empty_fields():
    """Поля формы, которые ИИ пропустил, проверка итога видит, рассылку под кнопкой нет, и пустой пароль не делает из заказа вход."""
    hands = Hands()
    await hands.press(leave_empty(make_view(), 'Phone', 'Password'))
    assert hands.actions.presses.generate_proof() == (
        'click button "Order". fields: textbox "Tickets" = "2"; textbox "Phone" = ""; textbox "Password" = ""'
    )
    assert not hands.actions.presses.last.has_password


@pytest.mark.parametrize(('name', 'value', 'field_name', 'steps', 'is_left'), [
    ('last_name', 'Lee', 'Last name *', 'type Ann in textbox "First name"', True),
    # Имя и почтовый сайт в шагах есть, самой почты нет.
    ('email', 'ann@mail.example', 'Your e-mail address', 'open https://mail.example\ntype Ann in textbox "Name"', True),
    ('password', 'violet-42', 'Password', 'type {password} in textbox "Password"', False),
    # Имя разошлось по двум полям, а необязательная фирма осталась пустой.
    ('name', 'Ann Lee', 'Company name', 'type Ann in textbox "First name"\ntype Lee in textbox "Last name"', False),
    # Сайт вернул форму из-за пустого поля, и ИИ заполнил его по-своему: 9 июня стало «06/09».
    ('birthday', '9 June', 'Birthday', 'type 06/09 in textbox "Birthday"', False),
    # В слове Message есть age, но это другое поле. Рассылка под кнопкой к форме не относится.
    ('age', '31', 'Message', '', False),
    ('news', 'yes please', 'Message', '', False),
])
async def test_value_left_out_of_form(name: str, value: str, field_name: str, steps: str, is_left: bool):
    """Форма ушла с пустым полем, а значение для него человек дал: без модели видно, какое."""
    hands = Hands()
    hands.reader.book.text_by_name[name] = value
    await hands.press(leave_empty(make_view(), field_name))
    assert hands.actions.presses.find_left_value(steps) == (name if is_left else None)


@pytest.mark.parametrize(('after', 'again', 'is_stopped'), [
    # Модель вернулась и заказывает то же самое ещё раз.
    ({'url': 'https://shop.example/thanks'}, {}, True),
    ({'button': 'Print the ticket'}, {}, True),
    ({'url': 'https://shop.example/thanks'}, {'count': '3'}, False),
    ({'url': 'https://shop.example/thanks'}, {'nearby': 'Another concert'}, False),
    # Страница осталась на месте: «+», «следующий месяц», исправленная ошибка.
    ({}, {}, False),
])
async def test_same_order_needs_second_thought(after: dict, again: dict, is_stopped: bool):
    """Сайт принял заказ и пошёл дальше: такое же нажатие с теми же полями проходит только со второго раза."""
    hands = Hands()
    await hands.press(make_view())
    send(hands.watch, url='https://shop.example/order')
    hands.watch.sent_requests.clear()
    await hands.actions.run(action=AgentAction(do='wait', text='0'), view=make_view(**after))
    if is_stopped:
        with pytest.raises(ActionError, match='would be sent twice'):
            await hands.press(make_view(**again))
        assert hands.press_count == 1
    await hands.press(make_view(**again))
    assert hands.press_count == 2
    # Второй заказ ушёл на сайт, несмотря на предупреждение: об этом узнает проверка итога.
    send(hands.watch, url='https://shop.example/order')
    hands.actions.presses.follow(make_view(url='https://shop.example/thanks/2'))
    assert hands.actions.presses.double_step == 'click button "Order"' * is_stopped


@pytest.mark.parametrize(('field_name', 'method'), [('Password', 'POST'), ('City', 'GET')])
async def test_second_login_is_no_second_order(field_name: str, method: str):
    """Модель входит или ищет ещё раз: вход узнаётся по полю пароля, поиск ничего на сайт не отправляет."""
    hands = Hands()
    form = make_view(button='Go')
    form = form._replace(elements=[form.elements[0]._replace(name=field_name), form.elements[1]])
    await hands.press(form)
    for number in (1, 2):
        send(hands.watch, url='https://shop.example/form', method=method)
        hands.watch.sent_requests.clear()
        hands.actions.presses.follow(make_view(url=f'https://shop.example/{number}'))
        if number == 1:
            with pytest.raises(ActionError, match='would be sent twice'):
                await hands.press(form)
            await hands.press(form)
    assert hands.press_count == 2
    assert hands.actions.presses.double_step == ''
