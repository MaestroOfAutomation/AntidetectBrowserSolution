import warnings
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from patchright._impl._browser_context import BrowserContext as ContextImpl
from patchright._impl._element_handle import ElementHandle as ElementHandleImpl
from patchright._impl._errors import (
    Error as PlaywrightError,
    TimeoutError as PlaywrightTimeoutError,
)
from patchright._impl._frame import Frame as FrameImpl
from patchright._impl._locator import Locator as LocatorImpl
from patchright._impl._page import Page as PageImpl

from antidetect import page_world
from antidetect.page_world import (
    CALLS,
    IDENTITY_ATTRIBUTE,
    PageWorldGuard,
    PageWorldWarning,
    find_context,
    wait_for_function,
)


def make_frame(identity: bool = True) -> FrameImpl:
    context = object.__new__(ContextImpl)
    if identity:
        setattr(context, IDENTITY_ATTRIBUTE, True)
    page = object.__new__(PageImpl)
    page._browser_context = context
    frame = object.__new__(FrameImpl)
    frame._page = page
    return frame


@pytest.fixture
def original_calls(monkeypatch: pytest.MonkeyPatch):
    """Возвращает методы patchright на место после теста и подменяет их записью вызова."""
    for call in CALLS:
        monkeypatch.setattr(call.owner, call.method, AsyncMock(return_value=call.method))
    for owner in (PageImpl, ContextImpl):
        monkeypatch.setattr(owner, 'expose_function', owner.expose_function)


def test_context_found_from_every_owner():
    """Контекст находится у кадра, локатора, хэндла элемента, страницы и самого контекста."""
    frame = make_frame()
    context = frame._page._browser_context
    locator = object.__new__(LocatorImpl)
    locator._frame = frame
    handle = object.__new__(ElementHandleImpl)
    handle._parent = frame
    assert [find_context(owner) for owner in (context, frame._page, frame, locator, handle)] == [context] * 5
    assert find_context(SimpleNamespace()) is None


@pytest.mark.usefixtures('original_calls')
async def test_page_world_calls_warn_with_identity():
    """С личностью вызовы в мире страницы предупреждают и называют замену; без личности молчат."""
    PageWorldGuard.attach(SimpleNamespace(_impl_obj=SimpleNamespace()))
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        assert await FrameImpl.wait_for_function(make_frame(), '() => true') == 'wait_for_function'
        await FrameImpl.eval_on_selector(make_frame(identity=False), '#a', 'e => e')
    assert [warning.category for warning in caught] == [PageWorldWarning]
    assert 'antidetect.wait_for_function' in str(caught[0].message)


@pytest.mark.usefixtures('original_calls')
@pytest.mark.parametrize(('isolated', 'warned'), [({}, False), ({'isolatedContext': True}, False), ({'isolatedContext': False}, True)])
async def test_eval_on_selector_all_warns_only_in_page_world(isolated: dict, warned: bool):
    """eval_on_selector_all страницы работает в изолированном мире и предупреждает только с isolated_context=False."""
    PageWorldGuard.attach(SimpleNamespace(_impl_obj=SimpleNamespace()))
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        await FrameImpl.eval_on_selector_all(make_frame(), 'div', 'e => e.length', **isolated)
    assert len(caught) == int(warned)


@pytest.mark.usefixtures('original_calls')
async def test_handle_eval_on_selector_all_warns():
    """eval_on_selector_all хэндла элемента работает в мире страницы и предупреждает без isolated_context."""
    PageWorldGuard.attach(SimpleNamespace(_impl_obj=SimpleNamespace()))
    handle = object.__new__(ElementHandleImpl)
    handle._parent = make_frame()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        await ElementHandleImpl.eval_on_selector_all(handle, 'a', 'e => e.length')
    assert [str(warning.message).split(' runs')[0] for warning in caught] == ['eval_on_selector_all of an element handle']


@pytest.mark.usefixtures('original_calls')
async def test_expose_function_warns_once():
    """expose_function идёт через expose_binding: предупреждение одно и называет обе."""
    PageWorldGuard.attach(SimpleNamespace(_impl_obj=SimpleNamespace()))
    page = make_frame()._page
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        await PageImpl.expose_function(page, 'f', lambda: 1)
    assert [str(warning.message).split(' runs')[0] for warning in caught] == ['expose_function and expose_binding']


@pytest.mark.usefixtures('original_calls')
def test_attach_marks_context_once():
    """attach помечает контекст личностью, повторный attach не оборачивает методы второй раз."""
    context = SimpleNamespace(_impl_obj=SimpleNamespace())
    PageWorldGuard.attach(context)
    wrapped = FrameImpl.wait_for_function
    PageWorldGuard.attach(context)
    assert FrameImpl.wait_for_function is wrapped
    assert getattr(context._impl_obj, IDENTITY_ATTRIBUTE)


class AsyncTarget:
    """Страница async API: evaluate отдаёт ответы обёртки по очереди: [истинно ли в JS, значение]."""

    def __init__(self, *values):
        self.values = list(values)
        self.calls = []

    async def evaluate(self, expression, arg=None):
        self.calls.append(arg)
        value = self.values.pop(0)
        if isinstance(value, Exception):
            raise value
        return value

    async def wait_for_timeout(self, timeout):
        pass


class SyncTarget:
    """Страница sync API: ждёт через wait_for_timeout, чтобы шли события браузера."""

    def __init__(self, *values):
        self.values = list(values)
        self.waits = []

    def evaluate(self, expression, arg=None):
        value = self.values.pop(0)
        if isinstance(value, Exception):
            raise value
        return value

    def wait_for_timeout(self, timeout):
        self.waits.append(timeout)


FALSE = [False, None]


async def test_async_wait_polls_until_truthy():
    """Условие опрашивается, пока не станет истинным; ошибка перехода не прерывает ожидание."""
    navigation = PlaywrightError('Execution context was destroyed, most likely because of a navigation')
    target = AsyncTarget(FALSE, navigation, FALSE, [True, []])
    assert await wait_for_function(target, 'document.title', 5, polling=1) == []
    assert target.calls == [['document.title', 5]] * 4


async def test_async_wait_raises_script_error():
    """Ошибка самого условия выходит сразу, без ожидания."""
    target = AsyncTarget(PlaywrightError('ReferenceError: x is not defined'))
    with pytest.raises(PlaywrightError, match='ReferenceError'):
        await wait_for_function(target, 'x', polling=1)


async def test_async_wait_times_out():
    """Ложное условие кончается TimeoutError patchright."""
    target = AsyncTarget(*[FALSE] * 100)
    with pytest.raises(PlaywrightTimeoutError, match='Timeout 20ms'):
        await wait_for_function(target, 'false', timeout=20, polling=5)


async def test_async_wait_without_timeout(monkeypatch: pytest.MonkeyPatch):
    """timeout=0 ждёт без конца, как в Playwright; polling='raf' опрашивает каждые 16 мс."""
    sleeps = []

    async def sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(page_world.asyncio, 'sleep', sleep)
    monkeypatch.setattr(page_world, 'time', SimpleNamespace(monotonic=iter(range(0, 10_000, 1000)).__next__))
    target = AsyncTarget(FALSE, FALSE, FALSE, [True, 1])
    assert await wait_for_function(target, 'x', timeout=0, polling='raf') == 1
    assert sleeps == [0.016] * 3


async def test_async_wait_defaults_of_playwright(monkeypatch: pytest.MonkeyPatch):
    """timeout=None и polling=None берут значения Playwright: 30 секунд и опрос раз в 100 мс."""
    sleeps = []

    async def sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(page_world.asyncio, 'sleep', sleep)
    monkeypatch.setattr(page_world, 'time', SimpleNamespace(monotonic=iter([0, 10, 31]).__next__))
    target = AsyncTarget(FALSE, FALSE)
    with pytest.raises(PlaywrightTimeoutError, match='Timeout 30000ms'):
        await wait_for_function(target, 'x', timeout=None, polling=None)
    assert sleeps == [0.1]


def test_locator_refused():
    """Ждать можно на странице или кадре: у локатора нет wait_for_timeout для sync API."""
    with pytest.raises(TypeError):
        wait_for_function(SimpleNamespace(evaluate=None), 'true')


def test_sync_wait_lets_events_in(monkeypatch: pytest.MonkeyPatch):
    """Sync-ожидание ждёт через wait_for_timeout patchright, а не time.sleep."""
    monkeypatch.setattr(page_world.time, 'sleep', None)
    target = SyncTarget(FALSE, FALSE, [True, [1]])
    assert wait_for_function(target, '[...document.links]', polling=7) == [1]
    assert target.waits == [7, 7]
