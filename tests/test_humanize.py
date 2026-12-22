from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import pytest

from antidetect.humanize import HumanizeOptions, PageHumanizer, _to_impl_params
from antidetect.library import LibraryLaunch


def test_true_turns_every_channel_on():
    """humanize=True: myuri ведёт мышь, клавиатуру и прокрутку, seed — профиля."""
    options = HumanizeOptions(setting=True, seed=2**32 + 5)
    assert options.channels == {'mouse': True, 'keyboard': True, 'scroll': True}
    assert options.seed == 5
    assert options.settings is None


def test_dict_picks_channels_seed_and_settings():
    """Словарь выключает каналы, задаёт свой seed и настройки myuri."""
    options = HumanizeOptions({'scroll': False, 'seed': 7, 'settings': {'typing': {'wpm': 70}}}, seed=1)
    assert options.channels == {'mouse': True, 'keyboard': True, 'scroll': False}
    assert options.seed == 7
    assert options.settings == {'typing': {'wpm': 70}}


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


def make_keyboard_humanizer(events: AsyncMock) -> PageHumanizer:
    """Страница, у которой myuri ведёт только клавиатуру, все вызовы видны в events."""
    myuri = pytest.importorskip('myuri')

    return PageHumanizer(
        page=SimpleNamespace(_impl_obj=events),
        options=HumanizeOptions({'mouse': False, 'scroll': False}, seed=1),
        os='windows',
        rng=myuri.make_rng(1),
        is_async=True,
    )


async def test_first_key_waits_for_paint():
    """До первой отрисовки Chrome выбрасывает клавиши: буква ждёт, пока страница что-то покажет."""
    events = AsyncMock(_parent=None)
    events.evaluate.side_effect = [[False, None], [False, None], [True, True]]
    humanizer = make_keyboard_humanizer(events)
    await humanizer.run(owner=None, flow=humanizer.actions.key('n'))
    names = [name for name, *_ in events.mock_calls]
    assert names == ['evaluate', 'evaluate', 'evaluate', 'keyboard.down', 'keyboard.up']


async def test_fill_selects_old_text_without_keys():
    """Старый abs на Маке не выделяет текст по Ctrl+A: fill выделяет его сам до первой буквы."""
    events = AsyncMock(_parent=None)
    events.evaluate.return_value = [True, True]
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
