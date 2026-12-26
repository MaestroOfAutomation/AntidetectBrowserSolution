import asyncio
import json
import math
import random
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest
from patchright._impl._dialog import Dialog
from patchright._impl._driver import compute_driver_executable
from patchright._impl._errors import (
    Error as PlaywrightError,
    TimeoutError as PlaywrightTimeoutError,
)
from patchright.async_api import ElementHandle, Page

from antidetect.constants import HUMANIZE_FILLED_JS, HUMANIZE_WAY_JS, MAX_PRESS_MS
from antidetect.humanize import (
    TARGET,
    HumanizeOptions,
    Humanizer,
    PageHost,
    PageHumanizer,
    _to_impl_params,
)
from antidetect.keyboard import ProfileKeyboard
from antidetect.library import LibraryLaunch
from antidetect.mouse import PageSide

FRENCH_KEYS = {'KeyQ': 'a', 'KeyA': 'q', 'KeyW': 'z', 'KeyZ': 'w', 'Semicolon': 'm', 'Comma': ';'}


def test_true_turns_every_channel_on():
    """humanize=True: myuri ведёт мышь, клавиатуру и прокрутку."""
    options = HumanizeOptions(setting=True)
    assert options.channels == {'mouse': True, 'keyboard': True, 'scroll': True}
    assert options.settings == {'typing': {'mistake_multiplier': 0.0}}


def test_dict_picks_channels_seed_and_settings():
    """Словарь выключает каналы, задаёт свой seed и настройки myuri."""
    settings = {'typing': {'wpm': 70}, 'mouse': {'speed_factor': 1.2}}
    options = HumanizeOptions({'scroll': False, 'seed': 2**32 + 7, 'settings': settings})
    assert options.channels == {'mouse': True, 'keyboard': True, 'scroll': False}
    assert options.seed == 7
    assert options.settings == settings | {'typing': {'wpm': 70, 'mistake_multiplier': 0.0}}


@pytest.mark.parametrize('setting', [True, {'scroll': False}])
def test_every_start_moves_anew(setting):
    """Без своего seed два запуска двигают мышь по-разному, и random.seed() скрипта этого не меняет."""
    random.seed(1)
    first = HumanizeOptions(setting)
    random.seed(1)
    assert HumanizeOptions(setting).seed != first.seed


@pytest.mark.parametrize('setting', [False, None])
def test_off_settings(setting):
    """False и None оставляют ввод Playwright."""
    assert not HumanizeOptions.is_enabled(setting)


def test_unknown_key_refused():
    """Опечатка в ключе даёт понятную ошибку до запуска."""
    with pytest.raises(ValueError, match='Unknown humanize keys: mose'):
        LibraryLaunch(humanize={'mose': False})


def test_public_arguments_become_impl_arguments():
    """Аргументы публичного метода переходят во внутренний метод patchright."""
    assert _to_impl_params({'click_count': 2, 'no_wait_after': True, 'timeout': None}) == {
        'clickCount': 2,
        'noWaitAfter': True,
    }


async def test_frames_around_element():
    """Кнопка во фрейме, а тот в другом: myuri крутит до них страницу. У кнопки самой страницы фреймов нет."""
    page = SimpleNamespace(parent_frame=None)
    outer = SimpleNamespace(parent_frame=page, frame_element=AsyncMock())
    inner = SimpleNamespace(parent_frame=outer, frame_element=AsyncMock())
    host = PageHost(SimpleNamespace(_impl_obj=AsyncMock(on=Mock())))
    target = AsyncMock()
    target.element_handle.return_value.owner_frame.return_value = page
    assert not await host.frames(target)
    target.element_handle.return_value.owner_frame.return_value = inner
    elements = await host.frames(target)
    assert [element.handle for element in elements] == [
        inner.frame_element.return_value,
        outer.frame_element.return_value,
    ]
    await host.evaluate(elements[0], 'e => e', {'x': 1.0})
    inner.frame_element.return_value.evaluate.assert_awaited_once_with('e => e', {'x': 1.0})


async def test_mouse_is_heard():
    """Кто слушает мышь страницы, узнаёт о движении, нажатии и колесе в их порядке, до ответа браузера."""
    host = PageHost(SimpleNamespace(_impl_obj=AsyncMock(on=Mock())))
    host.listener = heard = Mock()
    await host.move(1.0, 2.0)
    await host.click(button='left', click_count=1, hold_ms=0.0)
    await host.down('left')
    await host.wheel(0.0, 300.0)
    assert heard.mock_calls == [call.move(1.0, 2.0), call.press(), call.press(), call.scroll()]


def make_page_humanizer(events: AsyncMock, setting: dict, os: str, is_abs: bool) -> PageHumanizer:
    """Страница профиля этой системы с такой настройкой humanize, все вызовы видны в events."""
    pytest.importorskip('myuri')
    events.on, events._objects, events._locator_handlers = lambda *_: None, {}, {}
    person = Humanizer(options=HumanizeOptions(setting), os=os, seed=1, languages=['en-US'], is_abs=is_abs)

    return PageHumanizer(
        page=SimpleNamespace(_impl_obj=events),
        options=person.options,
        keyboard=person.keyboard,
        mouse=person.mouse,
        hand=person.hand,
        rng=person.rng,
        is_async=True,
    )


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Часы страницы без ожидания: пауза руки только двигает их вперёд."""
    clock = SimpleNamespace(ms=0.0)

    async def sleep(ms: float):
        clock.ms += max(ms, 0.0)
        await asyncio.sleep(0)

    monkeypatch.setattr(PageHost, 'now', staticmethod(lambda: clock.ms))
    monkeypatch.setattr(PageHost, 'sleep', staticmethod(sleep))

    return clock


async def answer_page(function: str, *_, **__) -> int | None:
    """Ответ элемента без браузера: любой путь мыши к нему подходит, рамки вокруг него нет."""
    return 0 if HUMANIZE_WAY_JS in function else None


def answer_window(_: str, question: dict | None = None) -> list[int] | int:
    """Ответ страницы без браузера: окно 1280x720, любой путь мыши подходит."""
    return 0 if question else [1280, 720, 1]


LEFT_PAGE = 'Locator.evaluate: Execution context was destroyed, most likely because of a navigation.'


@pytest.mark.parametrize('is_redirect', [False, True])
async def test_click_tries_again(is_redirect: bool):
    """
    Ячейка широкой таблицы и кнопка в прокрученном фрейме ниже окна: колесо крутит только вверх и вниз и
    до них не доходит. Клик кончался по сроку, а без humanize проходил. Теперь их показывает сам браузер.
    Страница перешла на другой адрес, пока мышь ехала: кнопку ищут на новой, без humanize так и было.
    """
    myuri = pytest.importorskip('myuri')
    events = AsyncMock(_parent=None)
    humanizer = make_page_humanizer(events, setting={'seed': 1}, os='windows', is_abs=True)
    attempts = []

    def click(*arguments, **_):
        attempts.append(arguments)
        if len(attempts) == 1:
            raise PlaywrightError(LEFT_PAGE) if is_redirect else myuri.Missed('<body> intercepts pointer events')

        yield from ()

    humanizer.actions.click = click
    flow = humanizer.pointer_flow(
        target=events.cell,
        name='click',
        params={},
        timeout=1000.0,
        original=AsyncMock(),
    )
    await humanizer.run(owner=None, flow=flow)
    assert len(attempts) == 2
    is_shown = any('scrollIntoView' in str(step) for step in events.cell.evaluate.await_args_list)
    assert is_shown is not is_redirect


@pytest.mark.parametrize(('name', 'params', 'is_waited'), [
    ('click', {}, True),
    ('dblclick', {}, True),
    ('press', {}, True),
    ('click', {'no_wait_after': True}, False),
    ('press', {'no_wait_after': True}, False),
    ('hover', {}, False),
])
async def test_press_waits_for_next_page(name: str, params: dict, is_waited: bool):
    """
    Нажали ссылку или Enter: скрипт тут же читал старую страницу, `page.url` и `title()` были от неё, без humanize
    такого не было. Chrome отвечает на команду только на новой странице. Нажатие могло и закрыть вкладку: не ошибка.
    """
    events = AsyncMock(_parent=None)
    humanizer = make_mouse_humanizer(events, os='windows', is_abs=True)
    humanizer.actions.click = humanizer.press = lambda *_, **__: (yield events.pressed())
    session = events.context.new_cdp_session.return_value
    session.send.side_effect = PlaywrightError('Target page, context or browser has been closed')
    method = humanizer.keys_flow if name == 'press' else humanizer.pointer_flow
    arguments = ('press', 'Enter') if name == 'press' else (name,)
    flow = method(events.link, *arguments, params, 1000.0, AsyncMock())
    await humanizer.run(owner=None, flow=flow)
    calls = [step[0] for step in events.mock_calls]
    assert ('context.new_cdp_session().send' in calls) is is_waited
    if is_waited:
        assert calls.index('context.new_cdp_session') < calls.index('pressed')
        assert calls.index('pressed') < calls.index('context.new_cdp_session().send')


@pytest.mark.parametrize(('error', 'expected'), [
    (
        PlaywrightTimeoutError('Locator.evaluate: Timeout 9ms exceeded.\nCall log:\n  - waiting for locator("#buy")'),
        'Locator.click: Timeout 9ms exceeded.\nCall log:\n  - waiting for locator("#buy")',
    ),
    (PlaywrightTimeoutError(': Timeout 9ms exceeded.'), 'Locator.click: Timeout 9ms exceeded.'),
    (None, 'Locator.click: Timeout 1000ms exceeded: #buy: <div> intercepts pointer events'),
])
async def test_error_names_call_and_locator(error: PlaywrightError | None, expected: str):
    """
    Скрипт звал click, а ошибка говорила про Locator.evaluate, или не говорила, какую из кнопок закрыл <div>.
    """
    myuri = pytest.importorskip('myuri')
    events = AsyncMock(_parent=None)
    humanizer = make_mouse_humanizer(events, os='windows', is_abs=True)
    humanizer.actions.click = Mock(side_effect=error or myuri.Missed('<div> intercepts pointer events'))
    events.link._selector = '#buy'
    flow = Humanizer._locator_flow(humanizer, SimpleNamespace(_impl_obj=events.link), 'click', {'timeout': 1000.0})
    with pytest.raises(PlaywrightTimeoutError) as raised:
        await humanizer.run(owner=None, flow=flow)
    assert str(raised.value) == expected


async def test_stuck_checkbox_is_playwright_error():
    """Флажок не переключился: скрипт с `except Error` падал, ошибка была RuntimeError, без humanize это Error."""
    events = AsyncMock(_parent=None)
    events.box.is_checked.return_value = False
    humanizer = make_mouse_humanizer(events, os='windows', is_abs=True)
    humanizer.actions.click = lambda *_, **__: (yield events.pressed())
    with pytest.raises(PlaywrightError, match='did not change its state'):
        await humanizer.run(None, humanizer.pointer_flow(events.box, 'check', {}, 1000.0, AsyncMock()))


async def test_drag_takes_path():
    """
    drag_to и page.drag_and_drop при humanize=True переставляли карточку прыжком: мышь оказывалась на месте без пути.
    Кнопку отпускаем и тогда, когда цели нет.
    """
    myuri = pytest.importorskip('myuri')
    events = AsyncMock(_parent=None)
    humanizer = make_mouse_humanizer(events, os='windows', is_abs=True)
    steps = []

    def click(target, **options):
        steps.append((target, options['press'], options['force']))
        if len(steps) > 1:
            raise myuri.Missed('element is not visible')

        yield from ()

    humanizer.actions.click = click
    flow = humanizer.drag_flow(events.card, events.column, params={}, timeout=1000.0)
    with pytest.raises(PlaywrightTimeoutError, match='element is not visible'):
        await humanizer.run(owner=None, flow=flow)
    assert steps[:2] == [(events.card, False, False), (events.column, False, True)]
    assert events.mouse.mock_calls == [call.down(button='left'), call.up(button='left')]


async def test_drag_after_click_is_no_double_click(monkeypatch: pytest.MonkeyPatch):
    """
    drag_to сразу после клика по тому же месту ничего не тащил: ABS, как настоящая мышь, считает нажатие вторым в
    двойном щелчке, и Chrome выделяет слово.
    """
    events = AsyncMock(_parent=None)
    humanizer = make_mouse_humanizer(events, os='windows', is_abs=True)
    humanizer.actions.click = lambda *_, **__: iter(())
    waits = []
    monkeypatch.setattr(PageHost, 'sleep', AsyncMock(side_effect=waits.append))
    await humanizer.host.click(button='left', click_count=1, hold_ms=0.0)
    await humanizer.run(owner=None, flow=humanizer.drag_flow(events.card, events.column, {}, 1000.0))
    assert 500.0 < waits[0] <= 600.0


@pytest.mark.parametrize(('checked', 'clicks'), [(True, 1), (False, 0)])
async def test_set_checked_and_element_click(checked: bool, clicks: int):
    """
    set_checked и действия элемента из query_selector и wait_for_selector шли мимо humanize: мышь прыгала. Галочка
    уже снята: второй раз её не нажимают.
    """
    events = AsyncMock(_parent=None)
    humanizer = make_mouse_humanizer(events, os='windows', is_abs=True)
    pressed = []

    def click(target, **_):
        pressed.append(target)
        events.box.is_checked.return_value = True
        yield from ()

    humanizer.actions.click = click
    events.box.is_checked.return_value = False
    box = ElementHandle(events.box)
    flow = Humanizer._locator_flow(humanizer, box, 'set_checked', {'checked': checked, 'timeout': 1000.0})
    await humanizer.run(owner=None, flow=flow)
    assert [target.handle for target in pressed] == [events.box] * clicks


@pytest.mark.parametrize('name', ['click', 'hover', 'scroll_into_view_if_needed'])
async def test_removed_element_is_error_at_once(name: str):
    """
    Сайт перерисовал список, элемента из query_selector больше нет: щелчок стоял весь срок и писал «not visible», а
    прокрутка молчала. Без humanize ошибка приходит сразу.
    """
    events = AsyncMock(_parent=None)
    humanizer = make_mouse_humanizer(events, os='windows', is_abs=True)

    async def evaluate(fn: str, *_):
        """Ответ элемента, который удалили со страницы: размеров у него нет."""
        return None if 'isConnected' not in fn else False

    events.box.evaluate = evaluate
    flow = Humanizer._locator_flow(humanizer, ElementHandle(events.box), name, {'timeout': 60_000.0})
    with pytest.raises(PlaywrightError, match=f'ElementHandle.{name}: Element is not attached to the DOM'):
        async with asyncio.timeout(3.0):
            await humanizer.run(owner=None, flow=flow)


@pytest.mark.parametrize('name', ['drag_and_drop', 'click'])
def test_page_method_takes_names_and_places(name: str):
    """page.drag_and_drop('#card', '#b') и те же слова с именами доходят до локатора первого элемента."""
    page = Mock()
    setattr(page, name, getattr(Page, name).__get__(page))
    method = Humanizer._route_selector(page, name)
    if name == 'click':
        method(selector='#card', timeout=5.0)
        page.locator.return_value.first.click.assert_called_once_with(timeout=5.0)
        return

    method('#card', '#b', timeout=5.0)
    method(source='#card', target='#b', timeout=5.0)
    first = page.locator.return_value.first
    assert first.drag_to.mock_calls == [call(target=first, timeout=5.0)] * 2


@pytest.mark.parametrize('is_closed', [False, True])
async def test_dialog_after_click_ends_wait(is_closed: bool):
    """
    Сайт спрашивает `setTimeout(() => confirm('Sure?'))`, а скрипт ждёт окно через `expect_event('dialog')` и отвечает
    после щелчка: щелчок стоял до своего срока. Закрытое окно ожиданию новой страницы не мешает.
    """
    events = AsyncMock(_parent=None)
    humanizer = make_mouse_humanizer(events, os='windows', is_abs=True)
    humanizer.actions.click = lambda *_, **__: (yield events.pressed())
    dialog = Mock(spec=Dialog)
    events._objects['dialog'] = dialog
    if is_closed:
        humanizer.host.closed_dialogs.append(dialog)
    left = asyncio.Event()

    async def hold(*_):
        """Chrome молчит, пока на странице открыто окно или пока она уходит."""
        await left.wait()

    events.context.new_cdp_session.return_value.send = hold
    flow = humanizer._timed(60_000.0, humanizer.pointer_flow(events.link, 'click', {}, 60_000.0, AsyncMock()))
    click = asyncio.create_task(humanizer.run(owner=None, flow=flow))
    done, _ = await asyncio.wait({click}, timeout=1.0)
    assert bool(done) is not is_closed
    left.set()
    await click


def make_plan(top: float, is_in_view: bool = False) -> dict:
    """Где кнопка и сколько до неё крутить, как отвечает myuri."""
    return {'inView': is_in_view, 'deltaY': 0.0 if is_in_view else top, 'box': {'x': 0.0, 'y': top, 'width': 90.0, 'height': 30.0}}


@pytest.mark.parametrize(('plans', 'roll_count', 'is_script'), [
    ([make_plan(200.0, is_in_view=True)], 0, False),
    ([make_plan(900.0), make_plan(200.0, is_in_view=True)], 1, False),
    # Первый поворот забрал список под мышью, после паузы страница поехала.
    ([make_plan(900.0), make_plan(900.0), make_plan(200.0, is_in_view=True)], 2, False),
    # Список держит колесо у себя (`overscroll-behavior: contain`): кнопку показывает сам браузер.
    ([make_plan(900.0), make_plan(900.0), make_plan(900.0)], 2, True),
    ([make_plan(900.0), None], 1, False),
])
async def test_button_below_list_is_shown(plans: list[dict | None], roll_count: int, is_script: bool):
    """Мышь стоит над списком внутри страницы: `scroll_into_view_if_needed()` молча оставлял кнопку за экраном."""
    humanizer = make_mouse_humanizer(AsyncMock(_parent=None), os='windows', is_abs=True)
    humanizer.wheel_rest_s = 0.0
    answers = iter(plans)
    roll, target = AsyncMock(), AsyncMock()

    def measure(_):
        yield from ()

        return next(answers)

    humanizer.actions.measure = measure
    await humanizer._roll_into_view(host=humanizer.host, target=target, default=roll)
    assert roll.await_count == roll_count
    assert target.evaluate.await_count == is_script


# Окно 1200x700 на странице в 3000 px. Элементы идут снизу вверх: верхний закрывает остальных.
WINDOW_JS = """
const window = Object.assign(globalThis, {innerWidth: 1200, innerHeight: 700, scrollY: page.scrollY});
window.top = window;
const document = globalThis.document = {defaultView: window};
globalThis.Element = class {
  constructor([x, y, width, height], position, parent) {
    const box = {x, y, width, height, left: x, top: y, right: x + width, bottom: y + height};
    Object.assign(this, {box, position, parentElement: parent, parentNode: parent, ownerDocument: document});
    this.scrollHeight = this.clientHeight = height;
  }
  getBoundingClientRect() { return page.isContents && this === button ? {width: 0, height: 0} : this.box; }
  getRootNode() { return document; }
};
document.createRange = () => ({selectNodeContents() {}, getClientRects: () => [{width: 0, height: 0}, button.box]});
globalThis.getComputedStyle = ({position}) => ({
  display: page.isContents ? 'contents' : 'block', position, overflowY: 'visible', visibility: 'visible', borderLeftWidth: '0px', borderTopWidth: '0px',
});
document.documentElement = new Element([0, -scrollY, 1200, 3000], 'static', null);
document.body = new Element([0, -scrollY, 1200, 3000], 'static', document.documentElement);
const bar = new Element(page.bar, page.barPosition, document.body);
const button = new Element(page.button, page.position, page.isInBar ? bar : document.body);
const isAt = ({box}, x, y) => x >= box.left && x < box.right && y >= box.top && y < box.bottom;
const drawn = page.isInBar || page.isOverBar ? [button, bar, document.body] : [bar, button, document.body];
document.elementFromPoint = (x, y) => drawn.find(element => isAt(element, x, y)) ?? null;
"""


async def measure_button(
    button: list[float],
    position: str = 'fixed',
    bar: tuple[float, ...] = (0, 0, 0, 0),
    bar_position: str = 'fixed',
    is_in_bar: bool = False,
    is_over_bar: bool = False,
    scroll_y: float = 0.0,
    is_contents: bool = False,
) -> dict:
    """Где myuri нажмёт кнопку и куда покрутит до неё: расчёт идёт в node драйвера, настоящими функциями страницы."""
    page = {
        'button': button,
        'position': position,
        'bar': bar,
        'barPosition': bar_position,
        'isInBar': is_in_bar,
        'isOverBar': is_over_bar,
        'scrollY': scroll_y,
        'isContents': is_contents,
    }

    async def evaluate(function: str, argument: dict | None = None, timeout: float | None = None):
        script = (
            f'const page = {json.dumps(page)};{WINDOW_JS}'
            f'console.log(JSON.stringify(({function})(button, {json.dumps(argument)})))'
        )
        node, _ = compute_driver_executable()
        completed = subprocess.run([node, '-e', script], capture_output=True, check=True, timeout=30)

        return json.loads(completed.stdout)

    events, target = AsyncMock(_parent=None), AsyncMock()
    events.evaluate.return_value = [1200, 700, 1]
    target.evaluate = evaluate
    target.element_handle.return_value.owner_frame.return_value = None
    humanizer = make_mouse_humanizer(events, os='windows', is_abs=True)

    return await humanizer._measure(target)


@pytest.mark.parametrize(('button', 'position', 'is_rolled'), [
    ([300, 0, 80, 12], 'fixed', False),
    ([300, 688, 80, 12], 'fixed', False),
    ([0, 300, 12, 40], 'fixed', False),
    ([1188, 300, 12, 40], 'fixed', False),
    ([1188, 688, 12, 12], 'fixed', False),
    # Ссылка в самом верху страницы: выше страницу не прокрутить.
    ([300, 3, 80, 14], 'static', False),
    # Страницу под этой кнопкой колесо сдвинет, и мышь уйдёт от края, как и раньше.
    ([300, 680, 80, 14], 'static', True),
])
async def test_small_button_at_edge(button: list[float], position: str, is_rolled: bool):
    """
    Кнопка в 12-20 px у края окна: клик кончался ошибкой «outside of the viewport or covered», а страница из-за
    неподвижной кнопки уезжала до конца. Нажать можно в любом месте кнопки, а не в полоске подальше от края.
    """
    plan = await measure_button(button, position=position)
    assert list(plan['region'].values()) == button
    assert (abs(plan['deltaY']) >= 1.0) is is_rolled


@pytest.mark.parametrize(('button', 'is_rolled'), [
    ([300, 688.2, 80, 12], False),
    # На целую точку дальше: это уже не округление, кнопка и правда уходит под край.
    ([300, 689.2, 80, 12], True),
])
async def test_button_below_rounded_edge(button: list[float], is_rolled: bool):
    """При масштабе 125 % Chrome округляет `innerHeight`: неподвижная кнопка внизу нажималась, но страница уезжала."""
    plan = await measure_button(button)
    assert (abs(plan['deltaY']) >= 1.0) is is_rolled


@pytest.mark.parametrize(('button', 'is_contents'), [
    ([30, 104, 1, 1], False),
    ([300, 300, 300, 3], False),
    # Chrome рисует только то, что внутри `display: contents`: своего места у такой ссылки нет.
    ([300, 300, 80, 30], True),
])
async def test_thin_and_boxless_elements(button: list[float], is_contents: bool):
    """Линия графика в 3 px и ссылка с `display: contents` нажимаются: клик кончался по сроку, без humanize проходил."""
    plan = await measure_button(button, position='static', is_contents=is_contents)
    assert plan['inView']
    assert list(plan['region'].values()) == list(plan['box'].values()) == button


async def test_point_of_one_pixel():
    """Мышь встаёт на сам элемент 1x1: точка 30.5 округлялась до 31, это уже соседний пиксель."""
    myuri = pytest.importorskip('myuri')
    humanizer = make_mouse_humanizer(AsyncMock(_parent=None), os='windows', is_abs=True)
    TARGET.set(AsyncMock(evaluate=AsyncMock(side_effect=[None, None, 0])))
    humanizer.actions.moved(400.0, 400.0)
    point = await myuri.run_async(humanizer.actions._part('point', myuri.BoundingBox(30.0, 104.0, 1, 1), 0))
    assert point == (30, 104)


async def test_link_of_sticky_bar():
    """Страницу прокрутили, меню прилипло к верху: ради ссылки в нём она уезжала к началу."""
    plan = await measure_button(
        [300, 3, 80, 14],
        position='static',
        bar=(0, 0, 1200, 24),
        bar_position='sticky',
        is_in_bar=True,
        scroll_y=900,
    )
    assert list(plan['region'].values()) == [300, 3, 80, 14]
    assert plan['deltaY'] == 0


@pytest.mark.parametrize(('bar', 'region'), [
    # Под шапкой в 30 px от кнопки остались нижние 10, ещё 2 px myuri оставляет самой шапке.
    ((0, 0, 1200, 30), [300, 32, 80, 8]),
    ((0, 0, 1200, 60), None),
])
async def test_button_under_bar(bar: tuple[float, ...], region: list[float] | None):
    """Клик приходит в открытую часть кнопки, а у закрытой целиком нажимать нечего."""
    plan = await measure_button([300, 16, 80, 24], bar=bar)
    assert (plan['region'] and list(plan['region'].values())) == region


@pytest.mark.parametrize('position', ['fixed', 'static'])
async def test_button_over_bar(position: str):
    """Крестик окна и «Accept all» лежат поверх липкой шапки: клик ждал до срока и называл кнопку закрытой."""
    button = [300, 16, 80, 24]
    plan = await measure_button(button, position=position, bar=(0, 0, 1200, 60), is_over_bar=True)
    assert (list(plan['region'].values()), plan['deltaY']) == (button, 0)


async def test_cancelled_click_releases_button():
    """Клик отменили, пока кнопка нажата: она оставалась нажатой, и мышь тянула за собой выделение и карточки."""
    host = PageHost(SimpleNamespace(_impl_obj=AsyncMock(on=Mock())))
    click = asyncio.create_task(host.click(button='left', click_count=1, hold_ms=60000.0))
    await asyncio.sleep(0.01)
    click.cancel()
    await asyncio.wait([click])
    assert click.cancelled()
    assert host.mouse.mock_calls == [
        call.down(button='left', clickCount=1),
        call.up(button='left', clickCount=1),
    ]


@pytest.mark.parametrize('is_held', [False, True])
async def test_moves_with_held_button_wait(is_held: bool):
    """
    Карточка, которую тянут мышью, раз в семь не доезжала: `mousedown dragstart pointercancel` и ни одного `drop`.
    Драйвер ищет начало перетаскивания в каждом движении и терял его, когда следующее шло, не дождавшись ответа.
    """
    page = SimpleNamespace(_impl_obj=AsyncMock(on=Mock()))
    host = PageHost(page)
    answer = asyncio.get_running_loop().create_future()
    host.mouse.move = Mock(return_value=answer)
    if is_held:
        await host.down('left')
    moves = asyncio.create_task(host.move(1, 1))
    await asyncio.sleep(0)
    assert moves.done() is not is_held
    answer.set_result(None)
    await moves
    await host.up('left')
    assert not host.is_button_held


def make_mouse_humanizer(events: AsyncMock, os: str, is_abs: bool, settings: dict | None = None) -> PageHumanizer:
    """Страница профиля этой системы, движения и повороты колеса видны в events.mouse."""
    setting = {'seed': 1, 'settings': {'scroll': {'speed_factor': 20.0} | (settings or {})}}

    return make_page_humanizer(events, setting=setting, os=os, is_abs=is_abs)


async def roll_wheel(humanizer: PageHumanizer, events: AsyncMock, dx: float, dy: float) -> list[tuple[float, float]]:
    """События колеса на один вызов mouse.wheel()."""
    await humanizer.run(owner=None, flow=humanizer.actions.wheel(dx, dy))

    return [(roll.kwargs['deltaX'], roll.kwargs['deltaY']) for roll in events.mouse.wheel.mock_calls]


@pytest.mark.parametrize(('os', 'is_abs', 'distance', 'steps'), [
    ('windows', True, 2000.0, {100, 200}),
    ('windows', False, 2000.0, {100}),
    ('linux', True, 2400.0, {120, 240}),
    ('linux', False, -2400.0, {-120}),
])
async def test_wheel_rolls_by_notches(os: str, is_abs: bool, distance: float, steps: set[int]):
    """
    Щелчок мыши на Windows это 100 px, на Linux 120 px: раньше шли куски по 8-60 px, каких мышь не даёт.
    Chrome считает любое событие протокола одним щелчком, поэтому в нём щелчки одного кадра идут порознь.
    """
    events = AsyncMock(_parent=None)
    rolls = await roll_wheel(make_mouse_humanizer(events, os=os, is_abs=is_abs), events, dx=0.0, dy=distance)
    assert {x for x, _ in rolls} == {0.0}
    assert {y for _, y in rolls} == steps
    assert sum(y for _, y in rolls) == distance


async def test_wheel_does_not_wait_for_frames():
    """
    Chrome отвечает на событие колеса со следующим кадром: события по ответам шли ровно по 16,7 мс.
    Теперь колесо начинается после последнего движения мыши и дальше идёт в своём темпе.
    """
    sent, answered = [], []

    async def answer(*_, **wheel):
        sent.append((len(answered), bool(wheel)))
        await asyncio.sleep(0.05)
        answered.append(wheel)

    events = AsyncMock(_parent=None)
    events.mouse.move.side_effect = events.mouse.wheel.side_effect = answer
    humanizer = make_mouse_humanizer(events, os='windows', is_abs=True)
    await humanizer.host.move(10.0, 10.0)
    await roll_wheel(humanizer, events, dx=0.0, dy=2000.0)
    assert sent[:2] == [(0, False), (1, True)]
    assert max(index - answers for index, (answers, _) in enumerate(sent)) > 1
    assert len(answered) == len(sent)


@pytest.mark.parametrize(('is_abs', 'line'), [(True, 1.0), (False, 4.000244140625)])
async def test_wheel_of_macos(is_abs: bool, line: float):
    """Мак в ABS крутит тачпадом, целыми пикселями. Chrome на Маке слышит мышь: строки по 4.000244140625 px."""
    events = AsyncMock(_parent=None)
    rolls = await roll_wheel(make_mouse_humanizer(events, os='macos', is_abs=is_abs), events, dx=0.0, dy=960.0)
    assert all((y / line).is_integer() for _, y in rolls)
    assert len({y for _, y in rolls}) > 3
    assert sum(y for _, y in rolls) == pytest.approx(960.0, abs=1.0)


@pytest.mark.parametrize('os', ['windows', 'macos'])
async def test_wheel_rolls_sideways_without_shift(os: str):
    """Shift поворачивает колесо вбок не на каждом компьютере: профиль Windows на Маке ехал вниз."""
    events = AsyncMock(_parent=None)
    rolls = await roll_wheel(make_mouse_humanizer(events, os=os, is_abs=True), events, dx=-300.0, dy=200.0)
    assert [(sum(x), sum(y)) for x, y in [zip(*rolls, strict=True)]] == [(-300.0, 200.0)]
    events.keyboard.down.assert_not_called()


async def test_part_of_notch_is_exact():
    """Меньше половины щелчка уходит одним событием: до строки низкого списка целым щелчком не дойти."""
    events = AsyncMock(_parent=None)
    assert await roll_wheel(make_mouse_humanizer(events, os='windows', is_abs=True), events, dx=0.0, dy=-36.5) == [
        (0.0, -36.5),
    ]


@pytest.mark.parametrize(('os', 'pixel_ratio', 'places', 'is_whole'), [
    ('windows', 1.25, 1.25, False),
    ('windows', 1.0, 1.0, True),
    ('linux', 2.0, 2.0, False),
    ('macos', 2.0, 256.0, False),
])
async def test_mouse_stands_on_places_of_system(os: str, pixel_ratio: float, places: float, is_whole: bool):
    """
    Windows и X11 дают целые точки экрана: при 125 % clientX кратен 0,8. macOS даёт доли по 1/256.
    Раньше мышь стояла только на целых точках CSS: при 125 % из 195 мест на точку экрана попали 11.
    """
    events = AsyncMock(_parent=None)
    events.evaluate.return_value = [1280, 720, pixel_ratio]
    humanizer = make_mouse_humanizer(events, os=os, is_abs=True)
    await humanizer.run(owner=None, flow=humanizer.actions.move(521, 133))
    points = [move.args for move in events.mouse.move.mock_calls]
    assert len(points) > 10
    assert all(abs(side * places - round(side * places)) < 0.001 for point in points for side in point)
    assert all(side % 1 == 0 for point in points for side in point) is is_whole
    assert [math.floor(side) for side in points[-1]] == [521, 133]


async def test_mouse_stays_in_its_pixel():
    """Мышь уже стоит в этом пикселе CSS, пусть и не в его углу: движения нет, как и у руки."""
    events = AsyncMock(_parent=None)
    events.evaluate.return_value = [1280, 720, 1.25]
    humanizer = make_mouse_humanizer(events, os='windows', is_abs=True)
    await humanizer.run(owner=None, flow=humanizer.actions.move(521, 133))
    events.mouse.move.reset_mock()
    await humanizer.run(owner=None, flow=humanizer.actions.move(521, 133))
    events.mouse.move.assert_not_called()


@pytest.mark.parametrize('draw', [0.0, 0.5, 0.999])
@pytest.mark.parametrize('places', [1.0, 1.1, 1.25, 1.5, 1.75, 2.0, 2.625, 256.0])
def test_place_is_inside_pixel(places: float, draw: float):
    """Скрипт просит целую точку: clientX клика остаётся ею при любом масштабе и любом выборе места."""
    side = PageSide(size=2560, places=places)
    pixels = range(0, 2560, 7)
    assert [math.floor(side.pick(pixel, rng=lambda: draw) + 1e-6) for pixel in pixels] == list(pixels)


@pytest.mark.parametrize(('position', 'place'), [(100.5, 100.8), (5000.0, 1279.2), (-3.5, 0.0)])
def test_place_of_part_and_of_edge(position: float, place: float):
    """Доля ложится на ближайшую точку экрана, место вне страницы на её край."""
    assert PageSide(size=1280, places=1.25).pick(position, rng=lambda: 0.0) == place


async def test_script_picks_wheel():
    """Настройка скрипта сильнее системы профиля: тачпад вместо мыши."""
    events = AsyncMock(_parent=None)
    settings = {'device': 'trackpad'}
    humanizer = make_mouse_humanizer(events, os='windows', is_abs=True, settings=settings)
    assert len(await roll_wheel(humanizer, events, dx=0.0, dy=700.0)) > 20


def make_keyboard_humanizer(
    events: AsyncMock,
    settings: dict | None = None,
    char_by_code: dict[str, str] | None = None,
) -> PageHumanizer:
    """Страница, у которой myuri ведёт только клавиатуру, все вызовы видны в events."""
    events.evaluate.return_value = char_by_code
    setting = {'mouse': False, 'scroll': False, 'seed': 1, 'settings': settings}

    return make_page_humanizer(events, setting=setting, os='windows', is_abs=True)


async def test_first_key_waits_for_paint(monkeypatch: pytest.MonkeyPatch):
    """До первой отрисовки Chrome выбрасывает клавиши: поток ждёт её до своего первого события."""
    events = AsyncMock(_parent=None)
    monkeypatch.setattr('antidetect.humanize.wait_for_paint', events.wait_for_paint)
    humanizer = make_keyboard_humanizer(events)
    await humanizer.run(owner=None, flow=humanizer.actions.key('n'))
    names = [name for name, *_ in events.mock_calls]
    assert names == ['wait_for_paint', 'evaluate', 'keyboard.down', 'keyboard.up']


async def test_cancelled_keys_are_released():
    """Ввод отменили по сроку на зажатом Ctrl: он оставался нажатым, и следующий текст пропадал без ошибки."""
    events = AsyncMock(_parent=None)
    events.keyboard.down.side_effect = [None, asyncio.CancelledError]
    humanizer = make_keyboard_humanizer(events)
    with pytest.raises(asyncio.CancelledError):
        await humanizer.run(owner=None, flow=humanizer.actions.key('Control+a'))
    assert events.keyboard.mock_calls == [
        call.down('Control'),
        call.down('a'),
        call.up('a'),
        call.up('Control'),
    ]


async def test_fill_selects_old_text_without_keys():
    """Старый abs на Маке не выделяет текст по Ctrl+A: fill выделяет его сам до первой буквы."""
    events = AsyncMock(_parent=None)
    events.field.is_editable.return_value = True
    events.field.evaluate.return_value = 'text'
    humanizer = make_keyboard_humanizer(events)
    flow = humanizer.keys_flow(
        target=events.field,
        kind='fill',
        text='n',
        params={},
        timeout=1000.0,
        original=AsyncMock(),
    )
    await humanizer.run(owner=None, flow=flow)
    calls = events.mock_calls
    select_index = calls.index(call.field.select_text(force=None, timeout=1000.0))
    assert calls.index(call.keyboard.down('Control')) < select_index
    assert select_index < calls.index(call.keyboard.down('n'))


@pytest.mark.parametrize(('typing', 'has_misprints'), [
    ({'wpm': 900}, False),
    ({'wpm': 900, 'mistake_multiplier': 5.0}, True),
])
async def test_typing_has_no_misprints(typing: dict, has_misprints: bool):
    """Случайных опечаток нет, пока их не попросили в настройках."""
    events = AsyncMock(_parent=None)
    humanizer = make_keyboard_humanizer(events, settings={'typing': typing})
    text = 'the quick brown fox jumps over the lazy dog, 7700900123'
    await humanizer.run(owner=None, flow=humanizer.actions.type(text))
    pressed = [args[0] for name, args, _ in events.mock_calls if name == 'keyboard.down']
    assert ('Backspace' in pressed) is has_misprints
    assert has_misprints or ''.join(pressed).replace(' ', '') == text.replace(' ', '')


def list_own_keys(events: AsyncMock) -> list[tuple[str, str, str, int]]:
    """События клавиш, которые humanize послал сам, мимо patchright."""
    return [
        (params['type'], params['code'], params['key'], params.get('modifiers'))
        for method, params in (sent.args for sent in events.context.new_cdp_session.return_value.send.mock_calls)
        if method == 'Input.dispatchKeyEvent'
    ]


async def test_text_on_layout_of_page():
    """Браузер называет сайтам французскую раскладку: «a» приходит с KeyQ, а не с KeyA."""
    events = AsyncMock(_parent=None)
    humanizer = make_keyboard_humanizer(events, char_by_code=FRENCH_KEYS)
    await humanizer.run(owner=None, flow=humanizer.actions.type('aze'))
    await humanizer.run(owner=None, flow=humanizer.actions.key('m'))
    downs = [event for event in list_own_keys(events) if event[0] == 'keyDown']
    assert downs == [
        ('keyDown', 'KeyQ', 'a', 0),
        ('keyDown', 'KeyW', 'z', 0),
        ('keyDown', 'KeyE', 'e', 0),
        ('keyDown', 'Semicolon', 'm', 0),
    ]
    events.keyboard.down.assert_not_called()
    events.context.new_cdp_session.assert_awaited_once()
    events.evaluate.assert_awaited_once()


async def test_shortcut_on_layout_of_page():
    """Ctrl+A во Франции это KeyQ. Буква, отпущенная после Ctrl, приходит без ctrlKey."""
    events = AsyncMock(_parent=None)
    humanizer = make_keyboard_humanizer(events, char_by_code=FRENCH_KEYS)
    for _ in range(8):
        await humanizer.run(owner=None, flow=humanizer.actions.key('Control+a'))
    order = [
        ('keyUp', 'Control') if name == 'keyboard.up' else (args[1]['type'], args[1]['code'], args[1]['modifiers'])
        for name, args, _ in events.mock_calls
        if name in ('keyboard.up', 'context.new_cdp_session().send')
    ]
    shortcuts = [order[index:index + 3] for index in range(0, len(order), 3)]
    late, early = ('keyUp', 'KeyQ', 0), ('keyUp', 'KeyQ', 2)
    assert {tuple(shortcut) for shortcut in shortcuts} == {
        (('keyDown', 'KeyQ', 2), ('keyUp', 'Control'), late),
        (('keyDown', 'KeyQ', 2), early, ('keyUp', 'Control')),
    }


@pytest.mark.parametrize(('key', 'pressed'), [
    ('Control+A', ['Control', 'a']),
    ('Control+Shift+A', ['Control', 'Shift', 'A']),
    ('A', ['Shift', 'A']),
    ('Control++', ['Control', 'Shift', '+']),
])
async def test_capital_letter_of_shortcut(key: str, pressed: list[str]):
    """«Control+A» выделяет всё, как в Playwright: с лишним Shift браузер не выделял ничего."""
    events = AsyncMock(_parent=None)
    humanizer = make_keyboard_humanizer(events)
    await humanizer.run(owner=None, flow=humanizer.press(key))
    assert [down.args[0] for down in events.keyboard.down.mock_calls if down.args] == pressed


async def test_shortcut_of_macos_edits_text(monkeypatch: pytest.MonkeyPatch):
    """Chrome на Маке выделяет текст по команде события, одной клавиши Cmd+A ему мало."""
    monkeypatch.setattr('antidetect.keyboard.sys.platform', 'darwin')
    events = AsyncMock(_parent=None)
    humanizer = make_keyboard_humanizer(events, char_by_code=FRENCH_KEYS)
    await humanizer.run(owner=None, flow=humanizer.actions.key('Meta+a'))
    sent = [call.args[1] for call in events.context.new_cdp_session.return_value.send.mock_calls]
    assert [(params['type'], params['commands']) for params in sent] == [
        ('keyDown', ['selectAll']),
        ('keyUp', []),
    ]


@pytest.mark.parametrize(('text', 'held_key'), [('hello', None), ('aze', 'Shift')])
async def test_text_left_to_patchright(text: str, held_key: str | None):
    """Буквы на тех же местах, что в США, и текст под зажатой клавишей печатает сам patchright."""
    events = AsyncMock(_parent=None)
    humanizer = make_keyboard_humanizer(events, char_by_code=FRENCH_KEYS if held_key else {'KeyA': 'a'})
    if held_key:
        await humanizer.hold_key(events.keyboard.down, key=held_key)
    await humanizer.run(owner=None, flow=humanizer.actions.type(text))
    pressed = [down.args[0] for down in events.keyboard.down.mock_calls if down.args]
    assert ''.join(pressed[-len(text):]) == text
    events.context.new_cdp_session.assert_not_called()


async def test_cancelled_text_releases_keys_of_layout():
    """Текст отменили на «A» французской раскладки: страница слышит, что обе её клавиши отпущены."""
    events = AsyncMock(_parent=None)
    session = events.context.new_cdp_session.return_value
    session.send.side_effect = [None, asyncio.CancelledError, None, None]
    humanizer = make_keyboard_humanizer(events, char_by_code=FRENCH_KEYS)
    with pytest.raises(asyncio.CancelledError):
        await humanizer.run(owner=None, flow=humanizer.actions.type('A'))
    assert [event[:2] for event in list_own_keys(events)] == [
        ('rawKeyDown', 'ShiftLeft'),
        ('keyDown', 'KeyQ'),
        ('keyUp', 'KeyQ'),
        ('keyUp', 'ShiftLeft'),
    ]


async def test_page_without_keyboard_api():
    """На http navigator.keyboard нет: раскладку подсказывает язык профиля, следующая страница спрошена снова."""
    events = AsyncMock(_parent=None)
    humanizer = make_keyboard_humanizer(events)
    humanizer.keyboard = ProfileKeyboard(os='windows', languages=['de-DE', 'en-US'])
    for _ in range(2):
        await humanizer.run(owner=None, flow=humanizer.actions.type('z'))
    downs = [event for event in list_own_keys(events) if event[0] == 'keyDown']
    assert downs == [('keyDown', 'KeyY', 'z', 0)] * 2
    assert events.evaluate.await_count == 2


async def test_two_texts_take_turns(clock: SimpleNamespace):
    """
    asyncio.gather(page.fill('#a', ...), page.fill('#b', ...)): буквы двух полей шли вперемешку, или ввод падал с
    «list.remove(x): x not in list».
    """
    events = AsyncMock(_parent=None)
    humanizer = make_keyboard_humanizer(events)
    await asyncio.gather(*(
        humanizer.run(owner=None, flow=humanizer.actions.type(text)) for text in ('first', 'other')
    ))
    pressed = [args[0] for name, args, _ in events.mock_calls if name == 'keyboard.down']
    assert ''.join(pressed) == 'firstother'


async def test_waiting_click_lets_others_act(clock: SimpleNamespace):
    """Фоновая задача закрывает окно поверх кнопки: клик, который ждёт эту кнопку, не держит мышь до своего срока."""
    myuri = pytest.importorskip('myuri')
    events = AsyncMock(_parent=None)
    events.evaluate.return_value = [1280, 720, 1]
    events.buy.evaluate = events.cross.evaluate = answer_page
    humanizer = make_mouse_humanizer(events, os='windows', is_abs=True)
    pressed = []

    def click(target: AsyncMock, **_):
        yield from humanizer.actions.move(*((900, 80) if target is events.cross else (300, 400)))
        if target is events.buy and not pressed:
            raise myuri.Missed('<div> intercepts pointer events')

        pressed.append(target)

    humanizer.actions.click = click
    await asyncio.wait_for(asyncio.gather(*(
        humanizer.run(owner=None, flow=humanizer.pointer_flow(target, 'click', {}, 30_000.0, AsyncMock()))
        for target in (events.buy, events.cross)
    )), 5)
    assert pressed == [events.cross, events.buy]
    assert clock.ms < 10_000.0


async def test_handler_of_overlay_acts_inside_action(clock: SimpleNamespace):
    """Обработчик add_locator_handler кликает в той же вкладке, пока действие ждёт его: очереди между ними нет."""
    events = AsyncMock(_parent=None)
    events.evaluate.side_effect = answer_window
    humanizer = make_mouse_humanizer(events, os='windows', is_abs=True)
    events._locator_handlers = {'uid': Mock()}

    def act():
        yield from humanizer.actions.move(300, 400)
        yield asyncio.create_task(humanizer.run(owner=None, flow=humanizer.actions.move(900, 80)))
        yield from humanizer.actions.move(310, 410)

    await asyncio.wait_for(humanizer.run(owner=None, flow=act()), 2)
    assert [math.floor(side) for side in events.mouse.move.mock_calls[-1].args] == [310, 410]


async def test_cancelled_action_lets_next_one_act(clock: SimpleNamespace):
    """Клик отменили через asyncio.wait_for: следующее действие вкладки не ждёт его вечно."""
    events = AsyncMock(_parent=None)
    events.evaluate.side_effect = answer_window
    humanizer = make_mouse_humanizer(events, os='windows', is_abs=True)

    def hang():
        yield from humanizer.actions.move(300, 400)
        yield asyncio.sleep(60)

    first = asyncio.create_task(humanizer.run(owner=None, flow=hang()))
    waiting, last = (
        asyncio.create_task(humanizer.run(owner=None, flow=humanizer.actions.move(x, 80))) for x in (900, 500)
    )
    while events.mouse.move.await_count < 2:
        await asyncio.sleep(0.01)
    for task in (waiting, first):
        task.cancel()
    await asyncio.wait_for(last, 2)
    assert waiting.cancelled()
    assert first.cancelled()
    assert math.floor(events.mouse.move.mock_calls[-1].args[0]) == 500


@pytest.mark.parametrize(('timeout', 'tries'), [(1200.0, 3), (0.0, 9)])
async def test_time_of_click_counts_from_first_miss(clock: SimpleNamespace, timeout: float, tries: int):
    """Кнопку закрыло окно, клику дали 1200 мс: он сдавался через 3,6 с. Ноль, как в Playwright, срока не ставит."""
    myuri = pytest.importorskip('myuri')
    events = AsyncMock(_parent=None)
    humanizer = make_mouse_humanizer(events, os='windows', is_abs=True)
    tried = []

    def click(target: AsyncMock, **_):
        tried.append(target)
        yield humanizer.host.sleep(700.0)
        if len(tried) < 9:
            raise myuri.Missed('<div> intercepts pointer events')

    humanizer.actions.click = click
    flow = humanizer.pointer_flow(events.link, 'click', {}, timeout, AsyncMock())
    if timeout:
        with pytest.raises(PlaywrightTimeoutError, match='Timeout 1200ms exceeded'):
            await humanizer.run(owner=None, flow=flow)
    else:
        await humanizer.run(owner=None, flow=flow)
    assert len(tried) == tries


@pytest.mark.parametrize('delay', [None, 1500.0])
async def test_delay_of_click_holds_button(clock: SimpleNamespace, delay: float | None):
    """click(delay=1500) это долгое нажатие: меню телефона открывается на нём, а humanize отпускал через 90 мс."""
    events = AsyncMock(_parent=None)
    events.evaluate.return_value = [1280, 720, 1]
    humanizer = make_mouse_humanizer(events, os='windows', is_abs=True)
    humanizer.host.click = AsyncMock()
    await humanizer.run(owner=None, flow=humanizer.hold(delay, humanizer.actions.click_at(300, 400)))
    hold_ms = humanizer.host.click.await_args.kwargs['hold_ms']
    assert hold_ms == delay if delay else 10.0 < hold_ms <= MAX_PRESS_MS


@pytest.mark.parametrize('key', ['Enter', 'a', 'Control+k'])
async def test_delay_of_press_holds_key(clock: SimpleNamespace, key: str):
    """press('Enter', delay=700) держит клавишу 700 мс, модификатор отпускают не раньше неё."""
    events, downs, ups = AsyncMock(_parent=None), [], []
    events.keyboard.down.side_effect = lambda name: downs.append((name, clock.ms))
    events.keyboard.up.side_effect = lambda name: ups.append((name, clock.ms))
    humanizer = make_keyboard_humanizer(events)
    await humanizer.run(owner=None, flow=humanizer.hold(700.0, humanizer.press(key)))
    up_ms_by_name = dict(ups)
    letter_up_ms = min(up_ms for name, up_ms in ups if name != 'Control')
    assert letter_up_ms - downs[-1][1] == pytest.approx(700.0, abs=1.0)
    assert 'Control' not in up_ms_by_name or up_ms_by_name['Control'] - downs[-1][1] > 600.0


async def pick_point(humanizer: PageHumanizer, box: tuple[float, ...], index: int = 0) -> tuple[float, float]:
    """Точка нажатия в этой рамке, страница годной назвала точку с этим номером."""
    myuri = pytest.importorskip('myuri')
    TARGET.set(AsyncMock(evaluate=AsyncMock(side_effect=[None, None, index])))

    return await myuri.run_async(humanizer.actions._part('point', myuri.BoundingBox(*box), 0))


@pytest.mark.parametrize(('rested_ms', 'is_moved'), [(120.0, True), (900.0, False)])
async def test_second_click_is_no_double_click(clock: SimpleNamespace, rested_ms: float, is_moved: bool):
    """
    Два click() подряд это два щелчка: первый выбирает строку, второй снимает выбор. Второе нажатие на том же месте
    раньше чем через 500 мс Chrome считает двойным и открывает её.
    """
    events = AsyncMock(_parent=None)
    events.evaluate.return_value = [1280, 720, 1]
    humanizer = make_mouse_humanizer(events, os='windows', is_abs=True)
    humanizer.host.place = (300.0, 120.0)
    humanizer.actions.moved(300.0, 120.0)
    clock.ms = 1000.0
    humanizer.host.moved_at_ms, humanizer.host.released_at_ms = 800.0, 1000.0 - rested_ms
    if rested_ms > 200.0:
        humanizer.host.moved_at_ms = 0.0
    for _ in range(20):
        x, y = await pick_point(humanizer, box=(100.0, 100.0, 400.0, 40.0))
        assert (max(abs(x - 300.0), abs(y - 120.0)) >= 5.0) is is_moved


@pytest.mark.parametrize(('place', 'expected'), [((20.0, 20.0), (300, 120)), ((300.4, 120.0), (301, 120))])
async def test_card_drops_in_middle(place: tuple[float, float], expected: tuple[int, int]):
    """
    Список ставит карточку до или после соседа по его середине: туда же её бросает Playwright. Мышь уже на этом
    месте: без движения Chrome не шлёт `dragover`, а без него и `drop`.
    """
    humanizer = make_mouse_humanizer(AsyncMock(_parent=None), os='windows', is_abs=True)
    humanizer.host.place, humanizer.host.is_button_held = place, True
    assert await pick_point(humanizer, box=(100.0, 100.0, 400.0, 40.0)) == expected


@pytest.mark.parametrize('position', [None, {'x': 200, 'y': 3}])
async def test_knob_is_taken_by_middle(position: dict | None):
    """Ползунок едет на столько, на сколько ушла мышь от нажатия: до точного места его берут ровно за середину."""
    myuri = pytest.importorskip('myuri')
    events = AsyncMock(_parent=None)
    events.evaluate.return_value = [1280, 720, 1]
    events.knob.evaluate.side_effect = [None, None, 1]
    events.track.evaluate.return_value = None
    humanizer = make_mouse_humanizer(events, os='windows', is_abs=True)
    points = []

    def click(*_, **__):
        points.append((yield from humanizer.actions._part('point', myuri.BoundingBox(100.0, 100.0, 28.0, 28.0), 0)))

    humanizer.actions.click = click
    params = {'target_position': position}
    await humanizer.run(owner=None, flow=humanizer.drag_flow(events.knob, events.track, params, 1000.0))
    assert (events.knob.evaluate.await_count == 2) is bool(position)
    assert points[0] == (114, 114) or not position


async def test_button_that_moves_on_is_checked_again(clock: SimpleNamespace):
    """Страница вставила строку, пока рука отдыхала на кнопке: нажатие ушло бы в чужую."""
    humanizer = make_mouse_humanizer(AsyncMock(_parent=None), os='windows', is_abs=True)
    humanizer.host.moved_at_ms = 0.0
    hit_test = AsyncMock(side_effect=[None, '<button id="delete"> intercepts pointer events'])
    reason = await humanizer._check_point(
        host=humanizer.host,
        target=AsyncMock(),
        x=300.0,
        y=120.0,
        pressing=True,
        default=hit_test,
        rng=humanizer.actions.rng,
    )
    assert reason == '<button id="delete"> intercepts pointer events'
    assert clock.ms > 5.0


async def test_forced_click_follows_element(clock: SimpleNamespace):
    """click(force=True) по кнопке, которая едет: проверки попадания нет, мышь догоняет её, а потом жмёт."""
    events = AsyncMock(_parent=None)
    humanizer = make_mouse_humanizer(events, os='windows', is_abs=True)
    boxes = [{'x': x, 'y': 100.0, 'width': 80.0, 'height': 30.0} for x in (500.0, 340.0)]
    events.button.bounding_box = AsyncMock(side_effect=boxes)
    steps = []

    def click(target: AsyncMock, press: bool, **_):
        steps.append(press)
        humanizer.host.place = (350.0, 110.0)
        yield from ()

    humanizer.actions.click = click
    flow = humanizer.pointer_flow(events.button, 'click', {'force': True}, 1000.0, AsyncMock())
    await humanizer.run(owner=None, flow=flow)
    assert steps == [False, False, True]


@pytest.mark.parametrize('is_shown', [True, False])
async def test_drag_moves_before_wheel(clock: SimpleNamespace, is_shown: bool):
    """
    Карточку тянут к колонке ниже окна: колесо до первого движения уводило карточку из-под мыши, и перетаскивание
    не начиналось. Край колонки уже виден: крутить незачем, цель под мышью не должна уехать.
    """
    events = AsyncMock(_parent=None)
    events.evaluate.return_value = [1280, 720, 1]
    humanizer = make_mouse_humanizer(events, os='windows', is_abs=True)
    humanizer.host.place, humanizer.host.is_button_held = (300.0, 300.0), True
    plans = [make_plan(900.0) | {'region': {'x': 0.0} if is_shown else None}, make_plan(200.0, is_in_view=True)]

    def measure(_):
        yield from ()

        return plans.pop(0)

    humanizer.actions.measure = measure
    moves_before_roll = []
    roll = AsyncMock(side_effect=lambda _: moves_before_roll.append(events.mouse.move.await_count))
    await humanizer._roll_into_view(host=humanizer.host, target=AsyncMock(), default=roll)
    assert len(moves_before_roll) == (not is_shown)
    if not is_shown:
        assert moves_before_roll[0] >= 1
        assert 310.0 <= humanizer.host.place[1] <= 314.0


async def test_menu_by_coordinates_stays_open(clock: SimpleNamespace):
    """page.mouse.move(x, y) к строке подменю: прямая дорога идёт над соседней строкой, и та закрывает список."""
    events, answers = AsyncMock(_parent=None), [-1, 4]
    events.evaluate.side_effect = lambda _, question=None: answers.pop(0) if question else [1280, 720, 1]
    humanizer = make_mouse_humanizer(events, os='windows', is_abs=True)
    humanizer.host.place = (200.0, 100.0)
    await humanizer.run(owner=None, flow=humanizer.actions.move(600, 400))
    places = [move.args for move in events.mouse.move.mock_calls]
    assert min(math.dist(place, (600.0, 100.0)) for place in places) < 25.0
    assert not answers


async def test_held_button_draws_straight(clock: SimpleNamespace):
    """Рисунок и ползунок под нажатой кнопкой: сторона квадрата уходила от прямой на 40-150 px."""
    events = AsyncMock(_parent=None)
    events.evaluate.return_value = [1280, 720, 1]
    humanizer = make_mouse_humanizer(events, os='windows', is_abs=True)
    humanizer.host.place, humanizer.host.is_button_held = (200.0, 300.0), True
    for x in (800, 200) * 10:
        await humanizer.run(owner=None, flow=humanizer.actions.move(x, 300))
    heights = [move.args[1] for move in events.mouse.move.mock_calls]
    assert max(abs(y - 300.0) for y in heights) < 30.0


@pytest.mark.parametrize(('setting', 'is_paused'), [
    ({}, True),
    ({'settings': {'typing': {'pauses': {'rate': 0}}}}, False),
    ({'mouse': False}, False),
])
async def test_hand_comes_from_mouse_to_keys(clock: SimpleNamespace, setting: dict, is_paused: bool):
    """
    Первая буква приходила через 9 мс после клика в поле: рука не успевает дойти от мыши до клавиш.
    Паузы печати выключены, или мышь ведёт сам скрипт: ждать нечего.
    """
    events, times = AsyncMock(_parent=None), []
    events.evaluate.return_value = [1280, 720, 1]
    humanizer = make_page_humanizer(events, setting={'seed': 1} | setting, os='windows', is_abs=True)
    humanizer.keyboard.meet({'KeyA': 'a'})
    events.keyboard.down.side_effect = lambda _: times.append(clock.ms)
    await humanizer.run(owner=None, flow=humanizer.actions.move(300, 400))
    await humanizer.host.click(button='left', click_count=1, hold_ms=0.0)
    pressed_ms = clock.ms
    await humanizer.run(owner=None, flow=humanizer.actions.type('a'))
    assert (times[0] - pressed_ms >= 50.0) is is_paused


@pytest.mark.parametrize('waited_ms', [0.0, 2000.0])
@pytest.mark.parametrize(('first', 'low_ms', 'high_ms'), [('ArrowDown', 10.0, 250.0), ('port', 30.0, 950.0)])
async def test_keys_of_two_calls_have_pause(
    clock: SimpleNamespace,
    first: str,
    low_ms: float,
    high_ms: float,
    waited_ms: float,
):
    """
    press('ArrowDown') три раза подряд: от отпускания до следующего нажатия всегда проходило 3 мс, а стрелка сразу за
    последней буквой обгоняла список подсказок. Ожидание самого скрипта между вызовами идёт в счёт.
    """
    events, ups, pauses = AsyncMock(_parent=None), [], []
    events.keyboard.up.side_effect = lambda _: ups.append(clock.ms)
    events.keyboard.down.side_effect = lambda key: key == 'ArrowUp' and pauses.append(clock.ms - ups[-1])
    humanizer = make_keyboard_humanizer(events)
    for _ in range(10):
        act = humanizer.actions.type if first == 'port' else humanizer.press
        await humanizer.run(owner=None, flow=act(first))
        clock.ms += waited_ms
        await humanizer.run(owner=None, flow=humanizer.press('ArrowUp'))
        clock.ms += 5000.0
    if waited_ms:
        assert max(pauses) < waited_ms + 10.0
    else:
        assert low_ms <= min(pauses) < max(pauses) <= high_ms


@pytest.mark.parametrize('is_filled', [False, True])
async def test_empty_field_needs_no_select_all(is_filled: bool):
    """fill() нажимал Ctrl+A и в пустом поле, на каждой форме: человек стирает только то, что там есть."""
    events = AsyncMock(_parent=None)
    events.field.is_editable.return_value = True
    events.field.evaluate.side_effect = lambda function, **_: (
        is_filled if function == HUMANIZE_FILLED_JS else 'text'
    )
    humanizer = make_keyboard_humanizer(events)
    await humanizer.run(owner=None, flow=humanizer.keys_flow(events.field, 'fill', 'n', {}, 1000.0, AsyncMock()))
    pressed = [args[0] for name, args, _ in events.mock_calls if name == 'keyboard.down']
    assert pressed == (['Control', 'a', 'n'] if is_filled else ['n'])


async def test_capital_letter_is_released_by_place():
    """Shift отпустили раньше буквы: «H» для Chrome уже «h», и страница не слышала, что клавишу отпустили."""
    events = AsyncMock(_parent=None)
    humanizer = make_keyboard_humanizer(events)
    await humanizer.host.key_down('H')
    await humanizer.host.key_up('H')
    assert events.keyboard.mock_calls == [call.down('H'), call.up('KeyH')]
