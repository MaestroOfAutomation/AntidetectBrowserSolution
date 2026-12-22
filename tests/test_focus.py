import asyncio
import json
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from patchright._impl._driver import compute_driver_executable
from patchright._impl._element_handle import ElementHandle as ElementHandleImpl
from patchright._impl._errors import Error as PlaywrightError
from patchright._impl._frame import Frame as FrameImpl
from patchright._impl._input import Keyboard, Mouse
from patchright._impl._locator import Locator as LocatorImpl
from patchright._impl._page import Page as PageImpl
from pyee import EventEmitter

from antidetect import focus
from antidetect.constants import FOCUS_POLLING_MS, PAGE_PAINTED_JS
from antidetect.focus import (
    ELEMENT_ACTIONS,
    FRAME_ACTIONS,
    INPUT_ACTIONS,
    LOCATOR_ACTIONS,
    LOCK_ATTRIBUTE,
    PAINTED_ATTRIBUTE,
    FocusGuard,
    FrontLock,
    bring_to_front,
    find_page,
    in_front,
    wait_for_paint,
)


def make_context(real_focus: bool = True) -> SimpleNamespace:
    context = SimpleNamespace()
    if real_focus:
        setattr(context, LOCK_ATTRIBUTE, FrontLock())
    return context


def make_page(state: str | Exception = 'visible', closed: bool = False, context: SimpleNamespace | None = None) -> PageImpl:
    page = object.__new__(PageImpl)
    evaluate = AsyncMock(side_effect=state) if isinstance(state, Exception) else AsyncMock(return_value=state)
    page._main_frame = SimpleNamespace(evaluate=evaluate)
    page._is_closed = closed
    page._browser_context = context or make_context()
    page.bring_to_front = AsyncMock()
    return page


def make_frame(page: PageImpl) -> FrameImpl:
    frame = object.__new__(FrameImpl)
    frame._page = page
    return frame


def make_keyboard(page: PageImpl) -> Keyboard:
    keyboard = object.__new__(Keyboard)
    keyboard._channel = SimpleNamespace(_object=page)
    return keyboard


@pytest.fixture
def original_actions(monkeypatch: pytest.MonkeyPatch):
    """Возвращает методы patchright на место после теста."""
    actions = ((FrameImpl, FRAME_ACTIONS), (ElementHandleImpl, ELEMENT_ACTIONS), (LocatorImpl, LOCATOR_ACTIONS))
    for owner, names in (*actions, *INPUT_ACTIONS.items(), (FrameImpl, ('wait_for_function',))):
        for name in names:
            monkeypatch.setattr(owner, name, getattr(owner, name))


@pytest.fixture
def fronts(monkeypatch: pytest.MonkeyPatch) -> list:
    """Записывает, чья вкладка выходила вперёд."""
    calls = []

    async def front(owner):
        calls.append(owner)

    monkeypatch.setattr(focus, 'bring_to_front', front)
    return calls


def test_page_found_from_every_owner():
    """Страница находится у кадра, хэндла элемента, мыши и клавиатуры."""
    page = make_page()
    frame = make_frame(page)
    handle = object.__new__(ElementHandleImpl)
    handle._parent = frame
    mouse = object.__new__(Mouse)
    mouse._channel = SimpleNamespace(_object=page)
    locator = object.__new__(LocatorImpl)
    locator._frame = frame
    owners = (page, frame, handle, mouse, make_keyboard(page), locator)
    assert [find_page(owner) for owner in owners] == [page] * 6
    assert find_page(SimpleNamespace()) is None


@pytest.mark.parametrize(('state', 'closed', 'brought'), [
    ('hidden', False, True),
    ('visible', False, False),
    ('hidden', True, False),
    (PlaywrightError('Execution context was destroyed'), False, False),
    (TimeoutError(), False, False),
])
async def test_only_hidden_tab_comes_to_front(state, closed: bool, brought: bool):
    """Вперёд выходит только скрытая вкладка; закрытая, переходящая на другой адрес и молчащая остаются."""
    page = make_page(state, closed)
    await bring_to_front(make_frame(page))
    assert page.bring_to_front.await_count == int(brought)


@pytest.mark.usefixtures('original_actions')
async def test_action_waits_for_front(monkeypatch: pytest.MonkeyPatch, fronts: list):
    """Действие кадра идёт после выхода вкладки вперёд, повторная установка не оборачивает его второй раз."""
    calls = []

    async def click(self, selector: str, **_):
        calls.append(f'click {selector} after {len(fronts)} front')

    monkeypatch.setattr(FrameImpl, '_click', click)
    FocusGuard.install()
    FocusGuard.install()
    frame = make_frame(make_page())
    await FrameImpl._click(frame, '#b')
    assert calls == ['click #b after 1 front']
    assert fronts == [frame._page]
    assert FrameImpl._click.__name__ == 'click'


@pytest.mark.usefixtures('original_actions')
async def test_tabs_of_context_take_turns(monkeypatch: pytest.MonkeyPatch, fronts: list):
    """Две вкладки одного контекста действуют по очереди: вторая ждёт, пока первая закончит."""
    calls = []

    async def click(self, selector: str, **_):
        calls.append(f'start {selector}')
        await asyncio.sleep(0.01)
        calls.append(f'end {selector}')

    monkeypatch.setattr(FrameImpl, '_click', click)
    FocusGuard.install()
    context = make_context()
    first, second = make_frame(make_page(context=context)), make_frame(make_page(context=context))
    await asyncio.gather(FrameImpl._click(first, 'a'), FrameImpl._click(second, 'b'))
    assert calls == ['start a', 'end a', 'start b', 'end b']
    assert fronts == [first._page, second._page]


@pytest.mark.usefixtures('original_actions')
async def test_tab_in_loop_lets_other_tab_in(monkeypatch: pytest.MonkeyPatch, fronts: list):
    """Вкладка, которая кликает в цикле, после своего действия отдаёт очередь ждущей вкладке."""
    calls = []
    started, go = asyncio.Event(), asyncio.Event()

    async def click(self, selector: str, **_):
        calls.append(selector)
        if selector == 'a0':
            started.set()
            await go.wait()

    async def loop(frame):
        for index in range(3):
            await FrameImpl._click(frame, f'a{index}')

    monkeypatch.setattr(FrameImpl, '_click', click)
    FocusGuard.install()
    context = make_context()
    first, second = make_frame(make_page(context=context)), make_frame(make_page(context=context))
    looping = asyncio.ensure_future(loop(first))
    await started.wait()
    clicking = asyncio.ensure_future(FrameImpl._click(second, 'b'))
    await asyncio.sleep(0)
    go.set()
    await asyncio.gather(looping, clicking)
    assert calls == ['a0', 'b', 'a1', 'a2']
    assert fronts == [first._page, second._page, first._page, first._page]


@pytest.mark.usefixtures('original_actions')
async def test_actions_of_one_tab_run_together(monkeypatch: pytest.MonkeyPatch, fronts: list):
    """Действия одной вкладки идут вместе, как без настоящего фокуса: вперёд она выходит один раз."""
    calls = []

    async def click(self, selector: str, **_):
        calls.append(f'start {selector}')
        await asyncio.sleep(0.01)
        calls.append(f'end {selector}')

    monkeypatch.setattr(FrameImpl, '_click', click)
    FocusGuard.install()
    frame = make_frame(make_page())
    await asyncio.gather(FrameImpl._click(frame, 'a'), FrameImpl._click(frame, 'b'))
    assert calls == ['start a', 'start b', 'end a', 'end b']
    assert fronts == [frame._page]


@pytest.mark.usefixtures('original_actions')
async def test_handler_inside_action_not_blocked(monkeypatch: pytest.MonkeyPatch, fronts: list):
    """Обработчик add_locator_handler кликает в той же вкладке из другой задачи, пока её действие ждёт его."""
    calls = []

    async def click(self, selector: str, **_):
        if selector == '#target':
            await asyncio.get_running_loop().create_task(FrameImpl._click(self, '#close'))
        calls.append(selector)

    monkeypatch.setattr(FrameImpl, '_click', click)
    FocusGuard.install()
    await asyncio.wait_for(FrameImpl._click(make_frame(make_page()), '#target'), 1)
    assert calls == ['#close', '#target']


@pytest.mark.usefixtures('original_actions')
async def test_cancelled_action_lets_other_tab_in(monkeypatch: pytest.MonkeyPatch, fronts: list):
    """Отменённое действие отпускает вкладку: следующая вкладка не ждёт его вечно."""
    async def click(self, selector: str, **_):
        await asyncio.sleep(10 if selector == 'slow' else 0)

    monkeypatch.setattr(FrameImpl, '_click', click)
    FocusGuard.install()
    context = make_context()
    first, second = make_frame(make_page(context=context)), make_frame(make_page(context=context))
    slow = asyncio.ensure_future(FrameImpl._click(first, 'slow'))
    await asyncio.sleep(0)
    waiting = asyncio.ensure_future(FrameImpl._click(second, 'fast'))
    await asyncio.sleep(0)
    slow.cancel()
    await asyncio.wait_for(waiting, 1)
    lock = getattr(context, LOCK_ATTRIBUTE)
    assert (lock.holders, lock.page, list(lock.waiters)) == (0, None, [])


async def test_front_handed_before_cancel_passed_on():
    """Ожидание, которому отдали вкладку прямо перед отменой, отдаёт её дальше и не держит вечно."""
    lock = FrontLock()
    first, second, third = make_page(), make_page(), make_page()
    assert await lock.acquire(first)
    handed = asyncio.ensure_future(lock.acquire(second))
    after = asyncio.ensure_future(lock.acquire(third))
    await asyncio.sleep(0)
    lock.release()
    handed.cancel()
    assert await asyncio.wait_for(after, 1) is True
    assert (lock.page, lock.holders) == (third, 1)


@pytest.mark.usefixtures('original_actions')
@pytest.mark.parametrize(('real_focus', 'polling', 'expected'), [
    (True, None, FOCUS_POLLING_MS),
    (True, 'raf', FOCUS_POLLING_MS),
    (True, 500, 500),
    (False, None, None),
])
async def test_wait_for_function_polls_by_time(monkeypatch: pytest.MonkeyPatch, fronts: list, real_focus: bool, polling, expected):
    """С настоящим фокусом wait_for_function опрашивает по времени и не держит вкладку впереди."""
    wait = AsyncMock(return_value='handle')
    monkeypatch.setattr(FrameImpl, 'wait_for_function', wait)
    FocusGuard.install()
    frame = make_frame(make_page(context=make_context(real_focus)))
    assert await FrameImpl.wait_for_function(frame, '() => true', polling=polling) == 'handle'
    assert wait.await_args.kwargs['polling'] == expected
    assert fronts == []


@pytest.mark.usefixtures('original_actions')
async def test_context_without_real_focus_left_alone(monkeypatch: pytest.MonkeyPatch, fronts: list):
    """В контексте без настоящего фокуса вкладки не выходят вперёд и действуют одновременно."""
    calls = []

    async def click(self, selector: str, **_):
        calls.append(f'start {selector}')
        await asyncio.sleep(0.01)
        calls.append(f'end {selector}')

    monkeypatch.setattr(FrameImpl, '_click', click)
    FocusGuard.install()
    context = make_context(real_focus=False)
    first, second = make_frame(make_page(context=context)), make_frame(make_page(context=context))
    await asyncio.gather(FrameImpl._click(first, 'a'), FrameImpl._click(second, 'b'))
    assert calls == ['start a', 'start b', 'end a', 'end b']
    assert fronts == []


@pytest.mark.usefixtures('original_actions')
async def test_flow_in_front_skips_check(monkeypatch: pytest.MonkeyPatch, fronts: list):
    """Поток humanize уже держит вкладку впереди: его события идут без лишней проверки и без лока."""
    monkeypatch.setattr(Keyboard, 'press', AsyncMock())
    FocusGuard.install()
    keyboard = make_keyboard(make_page())
    with in_front():
        await Keyboard.press(keyboard, 'a')
    assert fronts == []
    await Keyboard.press(keyboard, 'b')
    assert fronts == [keyboard._channel._object]


@pytest.mark.usefixtures('original_actions')
def test_attach_gives_context_lock():
    """attach ставит обёртки и даёт контексту лок, с которым его вкладки действуют по очереди."""
    context = SimpleNamespace(_impl_obj=SimpleNamespace())
    FocusGuard.attach(context=context, has_real_focus=True)
    assert isinstance(getattr(context._impl_obj, LOCK_ATTRIBUTE), FrontLock)
    assert getattr(FrameImpl._click, focus.MARKER)


@pytest.fixture
def painted_page(monkeypatch: pytest.MonkeyPatch) -> PageImpl:
    """Страница своего контекста с окном: первые два опроса ещё пустая, на третьем отрисована."""
    monkeypatch.setattr(focus, 'PAGE_PAINTED_POLLING_MS', 1)
    monkeypatch.setattr(Keyboard, 'press', AsyncMock())
    context = SimpleNamespace(_impl_obj=make_context(real_focus=False))
    FocusGuard.attach(context=context, has_real_focus=False)
    page = make_page(context=context._impl_obj)
    page._main_frame._event_emitter = EventEmitter()
    page.evaluate = AsyncMock(side_effect=[[False, None], [False, None], [True, True]] * 2)

    return page


@pytest.mark.usefixtures('original_actions')
async def test_input_waits_for_paint_once(painted_page: PageImpl):
    """Клавиша ждёт отрисовки документа, следующие идут без вопросов. Новый документ спрашивают снова, pushState нет."""
    keyboard = make_keyboard(painted_page)
    polls = []
    for event in (None, None, {'url': '/#a'}, {'url': '/b', 'newDocument': {}}, None):
        if event:
            painted_page.main_frame._event_emitter.emit('navigated', event)
        await keyboard.press('a')
        polls.append(painted_page.evaluate.await_count)
    assert polls == [3, 3, 3, 6, 6]


@pytest.mark.usefixtures('original_actions')
async def test_silent_page_gets_input(monkeypatch: pytest.MonkeyPatch, painted_page: PageImpl):
    """Страница не отвечает, закрылась или занята диалогом: ввод всё равно уходит, и второй раз её не ждут."""
    monkeypatch.setattr(focus, 'FOCUS_CHECK_TIMEOUT_S', 0.01)

    async def hang(*_):
        await asyncio.sleep(9.0)

    for answer in (PlaywrightError('Target page, context or browser has been closed'), hang):
        painted_page.evaluate = AsyncMock(side_effect=answer)
        for _ in range(2):
            await make_keyboard(painted_page).press('a')
        assert painted_page.evaluate.await_count == 1
        painted_page.main_frame._event_emitter.emit('navigated', {'url': '/b', 'newDocument': {}})


@pytest.mark.usefixtures('original_actions')
@pytest.mark.parametrize('wait', [bring_to_front, wait_for_paint])
async def test_cancel_with_answer_is_kept(painted_page: PageImpl, wait):
    """Действие отменили вместе с ответом страницы: отмена доходит, на Python 3.11 её терял asyncio.wait_for."""
    painted_page.evaluate = AsyncMock(return_value=[True, True])
    for turn_count in range(8):
        setattr(painted_page, PAINTED_ATTRIBUTE, False)
        action = asyncio.create_task(wait(painted_page))
        for _ in range(turn_count):
            await asyncio.sleep(0.0)
        is_running = action.cancel()
        await asyncio.wait({action})
        assert action.cancelled() == is_running, f'the cancel is lost after {turn_count} turns of the loop'


@pytest.mark.usefixtures('original_actions', 'painted_page')
async def test_foreign_browser_waits_for_nothing():
    """Обёртки стоят на всём процессе, а чужой браузер того же скрипта не ждёт отрисовки и вопросов не получает."""
    page = make_page(context=make_context(real_focus=False))
    page.evaluate = AsyncMock()
    await make_keyboard(page).press('a')
    Keyboard.press.__wrapped__.assert_awaited_once()
    page.evaluate.assert_not_awaited()


@pytest.mark.parametrize(('times', 'state', 'expected'), [
    ({}, 'visible', False),
    ({}, 'hidden', True),
    ({'first-paint': 4900.0, 'first-contentful-paint': 4900.0}, 'visible', True),
    ({'first-paint': 4900.0, 'domComplete': 4900.0}, 'visible', False),
    ({'first-paint': 4400.0}, 'visible', True),
    ({'domComplete': 4400.0}, 'visible', True),
    ({'domComplete': 4400.0, 'visibility-state': 4900.0}, 'visible', False),
    ({'responseStart': 1900.0}, 'visible', True),
    ({'responseStart': 0.0}, 'visible', True),
])
def test_paint_rules(times: dict[str, float], state: str, expected: bool):
    """Правила на 5000-й мс: первый байт на 4000-й, load ещё не было, вкладка видна с начала, если не сказано иначе."""
    times = {'responseStart': 4000.0, 'domComplete': 0.0, 'visibility-state': 0.0} | times
    script = f"""
      const times = {json.dumps(times)};
      const page = [{{responseStart: times.responseStart, domComplete: times.domComplete}}];
      const find = name => name === 'navigation' ? page : name in times ? [{{startTime: times[name]}}] : [];
      globalThis.document = {{visibilityState: '{state}'}};
      globalThis.performance = {{now: () => 5000, getEntriesByName: find, getEntriesByType: find}};
      console.log(({PAGE_PAINTED_JS})());
    """
    node, _ = compute_driver_executable()
    completed = subprocess.run([node, '--eval', script], capture_output=True, text=True, check=True, timeout=30)
    assert completed.stdout.strip() == str(expected).lower()
