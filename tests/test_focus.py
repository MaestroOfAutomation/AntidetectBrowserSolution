import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from patchright._impl._element_handle import ElementHandle as ElementHandleImpl
from patchright._impl._errors import Error as PlaywrightError
from patchright._impl._frame import Frame as FrameImpl
from patchright._impl._input import Keyboard, Mouse
from patchright._impl._locator import Locator as LocatorImpl
from patchright._impl._page import Page as PageImpl

from antidetect import focus
from antidetect.constants import FOCUS_POLLING_MS
from antidetect.focus import (
    ELEMENT_ACTIONS,
    FRAME_ACTIONS,
    INPUT_ACTIONS,
    LOCATOR_ACTIONS,
    LOCK_ATTRIBUTE,
    FocusGuard,
    FrontLock,
    bring_to_front,
    find_page,
    in_front,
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
    FocusGuard.attach(context)
    assert isinstance(getattr(context._impl_obj, LOCK_ATTRIBUTE), FrontLock)
    assert getattr(FrameImpl._click, focus.MARKER)
