"""Секрет печатается только в то поле и в тот документ, которые проверили: рука спрашивает перед каждой клавишей."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from patchright.async_api import Error as PlaywrightError

from antidetect.constants import TYPING_PLACE_JS
from antidetect.humanize import KEY_CHECK, PageHost, watch_keys
from antidetect.secret_text import hide_secrets
from antidetect.typing_guard import FocusTakenError, TypingGuard, TypingStoppedError
from tests.test_humanize import make_keyboard_humanizer

OWN = 'https://shop.example'


def make_field(
    origin: str = OWN,
    is_focused: bool = True,
    is_taken: bool = False,
    frames: tuple[bool, ...] = (),
) -> SimpleNamespace:
    """Поле документа, вокруг него рамки: в каждой либо есть курсор, либо его уже забрали."""
    frame = SimpleNamespace(parent_frame=None)
    for has_focus in frames:
        element = SimpleNamespace(evaluate=AsyncMock(return_value=has_focus))
        frame = SimpleNamespace(parent_frame=frame, frame_element=AsyncMock(return_value=element))

    return SimpleNamespace(
        owner_frame=AsyncMock(return_value=frame),
        evaluate=AsyncMock(return_value=[origin, is_focused, is_taken]),
    )


def make_guard(text_field: SimpleNamespace, is_row: bool = False) -> TypingGuard:
    """Проверка для сайта shop.example."""
    guard = TypingGuard(text_field=text_field, is_allowed=OWN.__eq__, is_row=is_row)
    guard.answer_limit_s = 0.05

    return guard


@pytest.mark.parametrize('text_field', [
    make_field(origin='https://evil.example'),
    make_field(origin='null 1798516824698.7'),
    make_field(is_focused=False),
])
async def test_other_place_stops_typing(text_field: SimpleNamespace):
    """Чужой сайт, песочница без сайта, курсор в другом поле: следующей клавиши не будет."""
    async with make_guard(text_field).watch():
        with pytest.raises(TypingStoppedError) as error:
            await KEY_CHECK.get()()
    assert error.type is TypingStoppedError


@pytest.mark.parametrize('text_field', [
    make_field(is_taken=True, is_focused=False),
    make_field(frames=(False,)),
    make_field(frames=(True, False)),
])
async def test_frame_that_takes_focus_is_known(text_field: SimpleNamespace):
    """Курсор забрала рамка, ей могла достаться буква: это не то же, что перерисованная форма."""
    async with make_guard(text_field).watch():
        with pytest.raises(FocusTakenError):
            await KEY_CHECK.get()()


@pytest.mark.parametrize('failure', [
    PlaywrightError('Execution context was destroyed'),
    asyncio.Event().wait,
])
async def test_dead_page_stops_typing(failure: object):
    """Документ ушёл или его закрыло окно alert(): поле молчит, и это тоже отказ."""
    field = make_field()
    if isinstance(failure, PlaywrightError):
        field.evaluate.side_effect = failure
    else:
        field.evaluate = lambda *_: failure()
    async with make_guard(field).watch():
        with pytest.raises(TypingStoppedError):
            await KEY_CHECK.get()()


async def test_own_place_goes_on():
    """Поле своего сайта в рамках своего сайта: ввод идёт, а после него проверки нет."""
    field = make_field(frames=(True, True))
    async with make_guard(field, is_row=True).watch():
        await KEY_CHECK.get()()
    assert field.evaluate.await_args.args == (TYPING_PLACE_JS, True)
    assert KEY_CHECK.get() is None


@pytest.mark.parametrize(('method', 'params', 'is_checked'), [
    ('Input.dispatchKeyEvent', {'type': 'rawKeyDown'}, True),
    ('Input.dispatchKeyEvent', {'type': 'char'}, True),
    ('Input.dispatchKeyEvent', {'type': 'keyUp'}, False),
    ('Input.insertText', {'text': 'n'}, True),
    ('Input.imeSetComposition', {'text': 'n'}, True),
    ('Input.dispatchMouseEvent', {'type': 'mouseMoved'}, False),
])
async def test_every_letter_is_checked(method: str, params: dict[str, str], is_checked: bool):
    """Буква идёт клавишей, вставкой или составным знаком, и каждая после проверки, а отпустить клавишу можно всегда."""
    host = PageHost(SimpleNamespace(_impl_obj=AsyncMock(on=Mock())))
    host.session = AsyncMock()
    with watch_keys(AsyncMock(side_effect=TypingStoppedError('gone'))):
        if is_checked:
            with pytest.raises(TypingStoppedError):
                await host.send(method, params)
        else:
            await host.send(method, params)
    assert host.session.send.await_count == int(not is_checked)


async def test_stopped_hand_lets_keys_go():
    """Ввод оборван посреди слова: ни одной буквы больше, и зажатых клавиш не остаётся."""
    events = AsyncMock(_parent=None)
    events.field.is_editable.return_value = True
    events.field.evaluate.side_effect = lambda function, **_: '' if 'type' in function else False
    humanizer = make_keyboard_humanizer(events)
    check = AsyncMock(side_effect=[None, None, TypingStoppedError('gone')])
    with watch_keys(check), pytest.raises(TypingStoppedError):
        await humanizer.run(owner=None, flow=humanizer.keys_flow(events.field, 'fill', 'aaaaaa', {}, 1000.0, AsyncMock()))
    pressed = [args for name, args, _ in events.mock_calls if name == 'keyboard.down']
    released = [args for name, args, _ in events.mock_calls if name == 'keyboard.up']
    assert len(pressed) == len(released) == 2


@pytest.mark.parametrize('is_editable', [True, False])
async def test_secret_never_waits_for_locked_field(is_editable: bool):
    """fill() Playwright ждёт закрытое поле и находит такое же на следующей странице: секрет идёт только в сам элемент."""
    events = AsyncMock(_parent=None)
    events.field.is_editable.side_effect = [is_editable, is_editable]
    events.field.evaluate.return_value = 'date'
    original = AsyncMock()
    humanizer = make_keyboard_humanizer(events)
    flow = humanizer.keys_flow(events.field, 'fill', '1990-02-14', {}, 1000.0, original)
    with watch_keys(AsyncMock()):
        if is_editable:
            await humanizer.run(owner=None, flow=flow)
        else:
            with pytest.raises(PlaywrightError, match='not editable'):
                await humanizer.run(owner=None, flow=flow)
    original.assert_not_awaited()
    assert events.field.element_handle.return_value.fill.await_count == int(is_editable)


@pytest.mark.parametrize(('text', 'shown'), [
    ('fill("K7\\"&q!")', 'fill("***")'),
    ("type('K7\"&q!')", "type('***')"),
    ('at https://shop.example/?p=K7%22%26q%21', 'at https://shop.example/?p=***'),
    ('at https://shop.example/?p=K7%22%26q!', 'at https://shop.example/?p=***'),
    ('Timeout 30000ms exceeded', 'Timeout 30000ms exceeded'),
])
def test_secret_leaves_error(text: str, shown: str):
    """Пароль с кавычкой в ошибке записан строкой JavaScript, в адресе кодами: наружу не выходит ни один вид."""
    assert hide_secrets(text, secrets=['', 'K7"&q!']) == shown
