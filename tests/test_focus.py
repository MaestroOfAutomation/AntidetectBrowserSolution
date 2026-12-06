from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from patchright._impl._element_handle import ElementHandle as ElementHandleImpl
from patchright._impl._errors import Error as PlaywrightError
from patchright._impl._frame import Frame as FrameImpl
from patchright._impl._input import Keyboard, Mouse
from patchright._impl._page import Page as PageImpl

from antidetect import focus
from antidetect.focus import (
    ELEMENT_ACTIONS,
    FRAME_ACTIONS,
    INPUT_ACTIONS,
    FocusGuard,
    bring_to_front,
    find_page,
    in_front,
)


def make_page(state: str | Exception = 'visible', closed: bool = False) -> PageImpl:
    page = object.__new__(PageImpl)
    evaluate = AsyncMock(side_effect=state) if isinstance(state, Exception) else AsyncMock(return_value=state)
    page._main_frame = SimpleNamespace(evaluate=evaluate)
    page._is_closed = closed
    page.bring_to_front = AsyncMock()
    return page


def make_frame(page: PageImpl) -> FrameImpl:
    frame = object.__new__(FrameImpl)
    frame._page = page
    return frame


@pytest.fixture
def original_actions(monkeypatch: pytest.MonkeyPatch):
    """Возвращает методы patchright на место после теста."""
    monkeypatch.setattr(FocusGuard, 'installed', False)
    for owner, names in ((FrameImpl, FRAME_ACTIONS), (ElementHandleImpl, ELEMENT_ACTIONS), *INPUT_ACTIONS.items()):
        for name in names:
            monkeypatch.setattr(owner, name, getattr(owner, name))


def test_page_found_from_every_owner():
    """Страница находится у кадра, хэндла элемента, мыши и клавиатуры."""
    page = make_page()
    frame = make_frame(page)
    handle = object.__new__(ElementHandleImpl)
    handle._parent = frame
    mouse = object.__new__(Mouse)
    mouse._channel = SimpleNamespace(_object=page)
    keyboard = object.__new__(Keyboard)
    keyboard._channel = SimpleNamespace(_object=page)
    assert [find_page(owner) for owner in (page, frame, handle, mouse, keyboard)] == [page] * 5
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
async def test_action_waits_for_front(monkeypatch: pytest.MonkeyPatch):
    """Действие кадра идёт после выхода вкладки вперёд, повторная установка не оборачивает его второй раз."""
    calls = []

    async def click(self, selector: str, **_):
        calls.append(f'click {selector}')

    async def front(owner):
        calls.append('front')

    monkeypatch.setattr(FrameImpl, '_click', click)
    monkeypatch.setattr(focus, 'bring_to_front', front)
    FocusGuard.install()
    FocusGuard.install()
    await FrameImpl._click(make_frame(make_page()), '#b')
    assert calls == ['front', 'click #b']
    assert FrameImpl._click.__name__ == 'click'


@pytest.mark.usefixtures('original_actions')
async def test_flow_in_front_skips_check(monkeypatch: pytest.MonkeyPatch):
    """Поток humanize уже вывел вкладку вперёд: его события идут без лишней проверки."""
    fronts = []

    async def front(owner):
        fronts.append(owner)

    monkeypatch.setattr(Keyboard, 'press', AsyncMock())
    monkeypatch.setattr(focus, 'bring_to_front', front)
    FocusGuard.install()
    keyboard = object.__new__(Keyboard)
    with in_front():
        await Keyboard.press(keyboard, 'a')
    assert fronts == []
    await Keyboard.press(keyboard, 'b')
    assert fronts == [keyboard]
