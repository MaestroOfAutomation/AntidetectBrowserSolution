import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from patchright.async_api import Error as PlaywrightError

from antidetect.warm_up.clock import Clock
from antidetect.warm_up.constants import (
    PLAY_BUTTON,
    SKIP_AD_BUTTON,
    YOUTUBE_RESULT,
    YOUTUBE_WINDOW_BUTTONS,
)
from antidetect.warm_up.page_structures import PlayerState
from antidetect.warm_up.reading import VisitError
from antidetect.warm_up.search_gate import SearchGate
from antidetect.warm_up.structures import Deed
from antidetect.warm_up.videos import VideoWatcher
from antidetect.warm_up.word_filter import WordFilter

LENGTH_S = 300.0


@pytest.fixture
def watcher(monkeypatch: pytest.MonkeyPatch) -> VideoWatcher:
    """Зритель без пауз, его нажатия складываются в список pressed, дела в deeds."""
    async def pause(self: Clock, least_s: float, most_s: float):
        await asyncio.sleep(0)

    monkeypatch.setattr(Clock, 'pause', pause)
    clock = Clock()
    clock.start(60.0)
    deeds: list[Deed] = []
    watcher = VideoWatcher(
        clock=clock,
        reader=SimpleNamespace(),
        gate=SearchGate(),
        search_field=SimpleNamespace(word_filter=WordFilter('en')),
        on_deed=deeds.append,
    )
    watcher.deeds = deeds
    watcher.pressed = []

    async def press_shown(page: object, selector: str) -> bool:
        watcher.pressed.append(selector)

        return True

    watcher._press_shown = press_shown
    watcher._move_a_little = AsyncMock()

    return watcher


def make_state(position_s: float = 0.0, **marks: bool) -> PlayerState:
    """Состояние плеера: по умолчанию ролик идёт."""
    values = {'is_paused': False, 'has_ended': False, 'is_ad': False, 'has_error': False} | marks

    return PlayerState(position_s=position_s, duration_s=LENGTH_S, **values)


def play(watcher: VideoWatcher, *states: PlayerState | None):
    """Плеер проходит эти состояния и остаётся в последнем."""
    rest = list(states)

    async def read_player(page: object) -> PlayerState | None:
        return rest.pop(0) if len(rest) > 1 else rest[0]

    watcher._read_player = read_player


async def test_video_is_watched_as_long_as_wanted(watcher: VideoWatcher):
    """Смотреть столько секунд ролика, сколько захотелось, не меньше."""
    play(watcher, None, *(make_state(second * 3.0) for second in range(1, 40)))
    await watcher._watch(page=None, title='Pasta', wanted_s=60.0)
    assert watcher._move_a_little.await_count == 20
    assert set(watcher.pressed) == {YOUTUBE_WINDOW_BUTTONS}
    assert [(deed.text, deed.host) for deed in watcher.deeds] == [('Pasta', 'youtube.com')]


async def test_ad_is_skipped(watcher: VideoWatcher):
    """Секунды рекламы не считаются роликом, «Skip» нажимается, пока реклама идёт."""
    ad = make_state(position_s=900.0, is_ad=True)
    play(watcher, ad, ad, make_state(1.0), make_state(40.0))
    await watcher._watch(page=None, title='Pasta', wanted_s=30.0)
    assert watcher.pressed.count(SKIP_AD_BUTTON) == 2


async def test_endless_ad(watcher: VideoWatcher):
    """
    Реклама не кончается: зритель уходит, а не сидит перед ней до конца прогрева. Ролика он не
    видел, поэтому в журнале его нет.
    """
    watcher.max_ad_s = 0.05
    play(watcher, make_state(is_ad=True))
    with pytest.raises(VisitError, match='does not play videos'):
        await asyncio.wait_for(
            watcher._watch(page=None, title='Pasta', wanted_s=0.05),
            timeout=2.0,
        )
    assert not watcher.deeds


async def test_paused_video_goes_on(watcher: VideoWatcher):
    """Ролик стоит: нажимается кнопка «Play»."""
    play(watcher, make_state(is_paused=True), make_state(40.0))
    await watcher._watch(page=None, title='Pasta', wanted_s=30.0)
    assert watcher.pressed.count(PLAY_BUTTON) == 1


async def test_short_video_ends(watcher: VideoWatcher):
    """Ролик кончился раньше, чем надоел."""
    play(watcher, make_state(12.0), make_state(14.0, is_paused=True, has_ended=True))
    await watcher._watch(page=None, title='Pasta', wanted_s=60.0)
    assert PLAY_BUTTON not in watcher.pressed
    assert len(watcher.deeds) == 1


async def test_player_refuses_twice(watcher: VideoWatcher):
    """«Sign in to confirm you’re not a bot» во второй раз закрывает YouTube для этого IP."""
    play(watcher, make_state(has_error=True))
    for is_open in (True, False):
        with pytest.raises(VisitError, match='does not play videos'):
            await watcher._watch(page=None, title='Pasta', wanted_s=60.0)
        assert watcher.can_watch() is is_open
    assert not watcher.deeds


async def test_player_stands_still(watcher: VideoWatcher):
    """Плеер молчит дольше, чем терпит человек: ролик бросают."""
    watcher.max_silence_s = 0.05
    play(watcher, make_state())
    with pytest.raises(VisitError, match='does not play videos'):
        await watcher._watch(page=None, title='Pasta', wanted_s=60.0)


def show_videos(
    monkeypatch: pytest.MonkeyPatch,
    facts: list[tuple[str, float]],
) -> SimpleNamespace:
    """Страница со списком роликов, щелчок по любому открывает его."""
    page = SimpleNamespace(
        url='https://www.youtube.com/results',
        locator=lambda _: SimpleNamespace(first=SimpleNamespace(wait_for=AsyncMock())),
        wait_for_url=AsyncMock(),
    )
    monkeypatch.setattr(
        'antidetect.warm_up.videos.PageScripts',
        SimpleNamespace(
            find=AsyncMock(),
            read=AsyncMock(return_value=facts),
            find_element=AsyncMock(return_value=SimpleNamespace(click=AsyncMock())),
        ),
    )

    return page


async def test_choice_of_video(watcher: VideoWatcher, monkeypatch: pytest.MonkeyPatch):
    """Эфир без длины и ролики не для истории профиля пропускаются, дважды одно и то же не идёт."""
    page = show_videos(monkeypatch, [
        ('Football LIVE', 0.0),
        ('Pasta in ten minutes', 600.0),
        ('Symptoms of a disease', 300.0),
        ('Bread at home', 700.0),
        ('Soup', 90.0),
    ])
    videos = [await watcher._open_video(page=page, selector=YOUTUBE_RESULT) for _ in range(3)]
    assert sorted(video.length_s for video in videos) == [90.0, 600.0, 700.0]
    with pytest.raises(VisitError, match='shows no results'):
        await watcher._open_video(page=page, selector=YOUTUBE_RESULT)


async def test_list_without_videos(watcher: VideoWatcher):
    """Списка нет: видео не удалось, а прогрев идёт дальше."""
    first = SimpleNamespace(wait_for=AsyncMock(side_effect=PlaywrightError('Timeout')))
    page = SimpleNamespace(locator=lambda _: SimpleNamespace(first=first))
    with pytest.raises(VisitError, match='shows no results'):
        await watcher._open_video(page=page, selector=YOUTUBE_RESULT)
