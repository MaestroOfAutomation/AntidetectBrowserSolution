import asyncio
from types import SimpleNamespace

import pytest
from patchright.async_api import (
    Error as PlaywrightError,
    TimeoutError as PlaywrightTimeoutError,
)

from antidetect.ai.actions import ActionError, ActionRunner, describe_error
from antidetect.ai.constants import CLICK_POINT_JS, FIELD_STATE_JS, FIELD_TRAITS_JS
from antidetect.ai.page_reader import PageReader
from antidetect.ai.secret_guard import SecretGuard
from antidetect.ai.structures import AgentAction, PageElement, PageView
from antidetect.ai.value_book import ValueBook

WINDOW_HEIGHT = 900.0


class Target:
    """Элемент и вкладка сразу: помнит, что с ними сделали. Нижнюю часть окна закрывает баннер."""

    def __init__(self, role: str, y: float = 100.0, size: float = 40.0, point: list | None = None, is_free: bool = True):
        self.url: str = 'https://shop.example/'
        self.role: str = role
        self.y: float = y
        self.size: float = size
        self.point: list | None = point
        self.is_free: bool = is_free
        self.is_gone: bool = False
        self.mouse = SimpleNamespace(click=self.click_place, move=self.move_mouse, wheel=self.roll_wheel)
        self.done: list[str] = []

    def check_cover(self):
        """Мышь humanize не достаёт до закрытого элемента и сдаётся по сроку."""
        if not self.is_free or self.y > WINDOW_HEIGHT * 0.7:
            raise PlaywrightTimeoutError('click: <div> intercepts pointer events')

    async def click(self, timeout: float):
        """Нажимает на сам элемент, точку выбирает мышь humanize."""
        self.check_cover()
        self.done.append('click')

    async def fill(self, text: str, timeout: float):
        """Вводит текст."""
        self.check_cover()
        self.done.append(f'type {text}')

    async def count(self) -> int:
        """Сколько таких элементов на странице."""
        return int(not self.is_gone)

    async def move_mouse(self, x: float, y: float):
        """Ведёт мышь."""
        self.done.append(f'move {x:g}, {y:g}')

    async def click_place(self, x: float, y: float):
        """Нажимает в точку окна."""
        self.done.append(f'click {x:g}, {y:g}')

    async def roll_wheel(self, delta_x: float, delta_y: float):
        """Крутит страницу, и элемент едет вверх."""
        self.y -= delta_y
        self.done.append(f'wheel {delta_y:g}')

    async def scroll_into_view_if_needed(self, timeout: float):
        """Элемент уже в окне."""

    async def bounding_box(self, timeout: float) -> dict[str, float]:
        """Место элемента в окне."""
        return {'x': 10.0, 'y': self.y, 'width': self.size, 'height': 40.0}

    async def evaluate(self, script: str, timeout: float = 0.0) -> object:
        """Ответы страницы на вопросы приложения."""
        answer_by_script = {
            CLICK_POINT_JS: self.point,
            FIELD_TRAITS_JS: ['text', -1],
            FIELD_STATE_JS: None,
            'window.innerHeight': WINDOW_HEIGHT,
        }

        return answer_by_script.get(script, 'shop.example')


async def run(target: Target, places: list[float] | None = None, **action):
    """Выполняет действие над элементом, страница рисует его заново на этих местах по высоте."""
    reader = PageReader(context=None, page=None, book=ValueBook({}))

    async def read_elements() -> list[PageElement]:
        return [element._replace(ref='e2', box=(10.0, places.pop(0), target.size, 40.0))]

    reader.read_elements = read_elements
    reader.get_page = lambda: asyncio.sleep(0, result=target)
    reader.wait_suggestions = lambda: asyncio.sleep(0)
    actions = ActionRunner(
        task_text='',
        reader=reader,
        guard=SecretGuard(book=reader.book, find_trusted_hosts=list, on_trust=print, site_by_name={}),
        phone=None,
        ask_person=None,
        find_given_text=str,
    )
    actions._locate = lambda **_: asyncio.sleep(0, result=target)
    box = (10.0, target.y, target.size, 40.0)
    element = PageElement(1, 'e1', target.role, 'City', '', '', (), (), box)
    await actions.run(AgentAction(on=1, **action), view=PageView(url=target.url, text='', elements=[element]))


@pytest.mark.parametrize(('url', 'found'), [
    # Сайт сам загрузил ту же страницу заново: та же кнопка под новым номером.
    ('https://shop.example/', 'aria-ref=f2e5'),
    # Сайт сам ушёл дальше, и там тоже есть «Next»: это уже другая кнопка.
    ('https://shop.example/step-2', 'the page has changed'),
])
async def test_element_of_page_that_loads_again(url: str, found: str):
    """Номер элемента не переживает новой загрузки, драйвер отвечает на него ошибкой."""

    class Page:
        """Вкладка после новой загрузки."""

        def __init__(self):
            self.url: str = url

        async def refuse(self):
            """Ответ драйвера."""
            raise PlaywrightError('Locator.count: Invalid frame in aria-ref selector "aria-ref=f1e5"')

        def locator(self, selector: str) -> SimpleNamespace:
            """Старый номер даёт ошибку."""
            return SimpleNamespace(selector=selector, count=self.refuse)

    def make_button(ref: str) -> PageElement:
        """Кнопка «Next» под номером."""
        return PageElement(1, ref, 'button', 'Next', '', '', (), (), (0.0, 0.0, 9.0, 9.0))

    reader = PageReader(context=None, page=None, book=ValueBook({}))
    reader.read_elements = lambda: asyncio.sleep(0, result=[make_button('f2e5')])
    actions = ActionRunner('', reader, guard=None, phone=None, ask_person=None, find_given_text=str)
    view = PageView(url='https://shop.example/', text='', elements=[make_button('f1e5')])
    try:
        target = await actions._locate(Page(), action=AgentAction(do='click', on=1), view=view)
        answer = target.selector

    except ActionError as error:
        answer = str(error)

    assert answer == found


@pytest.mark.parametrize(('role', 'size', 'point', 'done'), [
    # Поверх галочки лежит слой, который страница нарисовала сама.
    ('checkbox', 40.0, [17.0, 22.0, False], ['click 17, 22']),
    ('icon', 40.0, [17.0, 22.0, False], ['click 17, 22']),
    # Ничего не лежит: место внутри галочки выбирает мышь humanize.
    ('checkbox', 40.0, [17.0, 22.0, True], ['click']),
    # Поле в 2 пикселя внутри нарисованного списка: в него мышь humanize не попадает.
    ('combobox', 2.0, [17.0, 22.0, True], ['click 17, 22']),
    ('button', 40.0, [17.0, 22.0, False], ['click']),
])
async def test_place_of_click(role: str, size: float, point: list, done: list[str]):
    """В точку жмут только там, где иначе не достать."""
    target = Target(role, size=size, point=point)
    await run(target, do='click')
    assert target.done == done


@pytest.mark.parametrize('role', ['checkbox', 'button'])
async def test_banner_of_somebody_else_is_not_clicked(role: str):
    """Элемент посреди окна закрыт чужим слоем: приложение не жмёт в него вслепую и не ждёт десять секунд."""
    target = Target(role, y=340.0, is_free=False)
    with pytest.raises(PlaywrightTimeoutError, match='intercepts pointer events'):
        await run(target, do='click')
    assert not target.done


async def test_button_drawn_again_under_hand():
    """Цены идут в прямом эфире, и список рисуется заново раньше, чем доходит мышь: клик идёт в место новой кнопки."""
    target = Target('button', y=300.0, is_free=False)
    target.is_gone = True
    await run(target, places=[1740.0, 300.0, 304.0], do='click')
    # Кнопка была ниже окна: страница прокручена к ней, и место взято заново.
    assert target.done == ['wheel 1400', 'move 30, 320', 'click 30, 320']
    # Кнопка за это время уехала: в чужое место приложение не жмёт.
    target.done.clear()
    target.y = 300.0
    with pytest.raises(ActionError, match='the page moves button "City" all the time'):
        await run(target, places=[300.0, 300.0, 400.0], do='click')
    assert target.done == ['move 30, 320']
    # Колесо не довезло кнопку до окна: клик мимо окна Chrome принимает молча.
    with pytest.raises(ActionError, match='button "City" is outside of the window'):
        await run(target, places=[1740.0, 1740.0], do='click')


@pytest.mark.parametrize(('action', 'size', 'point', 'done'), [
    ({'do': 'click'}, 40.0, None, ['wheel 360', 'click']),
    ({'do': 'type', 'text': 'Porto'}, 40.0, None, ['wheel 360', 'type Porto']),
    ({'do': 'type', 'text': 'Porto'}, 2.0, [17.0, 22.0, True], ['click 17, 22', 'wheel 360', 'type Porto']),
])
async def test_element_under_banner(action: dict, size: float, point: list | None, done: list[str]):
    """Баннер у нижнего края закрывает поле или кнопку: страница прокручивается, и действие проходит."""
    target = Target('combobox', y=700.0, size=size, point=point)
    await run(target, **action)
    assert target.done == done


@pytest.mark.parametrize(('error', 'words'), [
    (
        PlaywrightError('Page.goto: net::ERR_SOCKS_CONNECTION_FAILED at https://shop.example/\nCall log:'),
        'the proxy of the profile does not connect to it (ERR_SOCKS_CONNECTION_FAILED)',
    ),
    (
        PlaywrightError('Page.goto: net::ERR_NETWORK_CHANGED at https://shop.example/'),
        'the network of this computer has just changed, try once more (ERR_NETWORK_CHANGED)',
    ),
    (PlaywrightTimeoutError('Page.goto: Timeout 45000ms exceeded.'), 'the site does not answer'),
    (
        PlaywrightTimeoutError('Timeout 2500ms exceeded: click: <div> intercepts pointer events'),
        'a window, a banner or another part of the page lies over it',
    ),
    (
        PlaywrightTimeoutError('Timeout 2500ms exceeded: click: element is not enabled'),
        'it is switched off, the page may wait for something else first',
    ),
    # Незнакомая ошибка остаётся как есть, и своя тоже.
    (PlaywrightError('Locator.fill: Error: Something new\nCall log:'), 'Locator.fill: Error: Something new'),
    (ActionError('the page has no [7]'), 'the page has no [7]'),
])
def test_browser_error_in_plain_words(error: Exception, words: str):
    """В шагах прогона причина словами, а не «Timeout 2500ms exceeded» и «net::ERR_…»."""
    assert describe_error(error) == words
