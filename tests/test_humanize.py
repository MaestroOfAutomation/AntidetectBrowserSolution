import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest
from patchright._impl._errors import Error as PlaywrightError

from antidetect.humanize import HumanizeOptions, PageHost, PageHumanizer, _to_impl_params
from antidetect.library import LibraryLaunch


def test_true_turns_every_channel_on():
    """humanize=True: myuri ведёт мышь, клавиатуру и прокрутку, seed — профиля."""
    options = HumanizeOptions(setting=True, seed=2**32 + 5)
    assert options.channels == {'mouse': True, 'keyboard': True, 'scroll': True}
    assert options.seed == 5
    assert options.settings == {'typing': {'mistake_multiplier': 0.0}}


def test_dict_picks_channels_seed_and_settings():
    """Словарь выключает каналы, задаёт свой seed и настройки myuri."""
    settings = {'typing': {'wpm': 70}, 'mouse': {'speed_factor': 1.2}}
    options = HumanizeOptions({'scroll': False, 'seed': 7, 'settings': settings}, seed=1)
    assert options.channels == {'mouse': True, 'keyboard': True, 'scroll': False}
    assert options.seed == 7
    assert options.settings == settings | {'typing': {'wpm': 70, 'mistake_multiplier': 0.0}}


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
    host = PageHost(SimpleNamespace(_impl_obj=AsyncMock()))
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
    host = PageHost(SimpleNamespace(_impl_obj=AsyncMock()))
    host.listener = heard = Mock()
    await host.move(1.0, 2.0)
    await host.click(button='left', click_count=1, hold_ms=0.0)
    await host.down('left')
    await host.wheel(0.0, 300.0)
    assert heard.mock_calls == [call.move(1.0, 2.0), call.press(), call.press(), call.scroll()]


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
    humanizer = PageHumanizer(
        page=SimpleNamespace(_impl_obj=events),
        options=HumanizeOptions(setting=True, seed=1),
        os='windows',
        rng=myuri.make_rng(1),
        is_async=True,
    )
    attempts = []

    def click(*_, **options):
        attempts.append(options.get('attempts'))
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
    assert attempts == [1, None]
    is_shown = any('scrollIntoView' in str(step) for step in events.cell.evaluate.await_args_list)
    assert is_shown is not is_redirect


async def test_cancelled_click_releases_button():
    """Клик отменили, пока кнопка нажата: она оставалась нажатой, и мышь тянула за собой выделение и карточки."""
    host = PageHost(SimpleNamespace(_impl_obj=AsyncMock()))
    click = asyncio.create_task(host.click(button='left', click_count=1, hold_ms=60000.0))
    await asyncio.sleep(0.01)
    click.cancel()
    await asyncio.wait([click])
    assert click.cancelled()
    assert host.mouse.mock_calls == [
        call.down(button='left', clickCount=1),
        call.up(button='left', clickCount=1),
    ]


def make_keyboard_humanizer(events: AsyncMock, settings: dict | None = None) -> PageHumanizer:
    """Страница, у которой myuri ведёт только клавиатуру, все вызовы видны в events."""
    myuri = pytest.importorskip('myuri')

    return PageHumanizer(
        page=SimpleNamespace(_impl_obj=events),
        options=HumanizeOptions({'mouse': False, 'scroll': False, 'settings': settings}, seed=1),
        os='windows',
        rng=myuri.make_rng(1),
        is_async=True,
    )


async def test_first_key_waits_for_paint(monkeypatch: pytest.MonkeyPatch):
    """До первой отрисовки Chrome выбрасывает клавиши: поток ждёт её до своего первого события."""
    events = AsyncMock(_parent=None)
    monkeypatch.setattr('antidetect.humanize.wait_for_paint', events.wait_for_paint)
    humanizer = make_keyboard_humanizer(events)
    await humanizer.run(owner=None, flow=humanizer.actions.key('n'))
    names = [name for name, *_ in events.mock_calls]
    assert names == ['wait_for_paint', 'keyboard.down', 'keyboard.up']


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
