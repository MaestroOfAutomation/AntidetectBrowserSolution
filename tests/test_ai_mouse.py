import asyncio
import io
from time import monotonic
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from patchright.async_api import Error as PlaywrightError
from PIL import Image

from antidetect.ai.mouse_watch import MouseWatch
from antidetect.ai.picture import PagePicture
from antidetect.ai.structures import MouseTrail, Point
from tests.conftest import wait_until

ORANGE = (255, 77, 0)


def make_page() -> SimpleNamespace:
    """Вкладка, в которой мышь ведёт humanize."""
    return SimpleNamespace(_antidetect_humanize=SimpleNamespace(host=SimpleNamespace(listener=None)))


def make_watch(session: AsyncMock, is_shown: bool = True) -> MouseWatch:
    """Мышь прогона, команды вкладке видны в session."""
    watch = MouseWatch(SimpleNamespace(new_cdp_session=AsyncMock(return_value=session)))
    watch.is_shown = is_shown

    return watch


def list_circles(session: AsyncMock) -> list[tuple[int, int, int] | str | None]:
    """Кружки на странице по порядку: где и какой, None — кружок убран."""
    circles = []
    for made in session.send.mock_calls:
        circle = made.args[1]['displayCutoutConfig'] if len(made.args) > 1 else None
        if circle and circle['contentColor']['a'] == 0.0:
            circles.append('unseen')
        else:
            circles.append(circle and (circle['cx'], circle['cy'], circle['radius']))

    return circles


def test_person_sees_way_of_mouse():
    """На снимке для человека путь, круг на месте нажатия и стрелка, снимок для модели остаётся чистым."""
    output = io.BytesIO()
    Image.new('RGB', (2000, 1600), '#336699').save(output, 'PNG')
    picture = PagePicture(screenshot=output.getvalue(), width=2000.0, height=1600.0)
    clean = picture.generate_square()
    trail = MouseTrail(points=[Point(100, 200), Point(1000, 200), Point(1000, 1000)], presses=[Point(400, 200)])
    page = Image.open(io.BytesIO(picture.generate_page(trail)))
    assert page.size == (1000, 800)
    # Линия, край круга вокруг нажатия и сама стрелка: снимок вдвое меньше страницы.
    for place, color in (((300, 100), ORANGE), ((200, 89), ORANGE), ((503, 508), (0, 0, 0))):
        assert all(abs(a - b) < 60 for a, b in zip(page.getpixel(place), color, strict=True)), place
    assert picture.generate_square() == clean


def test_way_ends_with_wheel():
    """Колесо сдвинуло страницу: дальше места уже не те, новый снимок начинает там, где мышь стоит."""
    watch = make_watch(session=AsyncMock())
    watch.start_trail()
    assert watch.trail.points == []
    watch.move(10.0, 20.0)
    watch.scroll()
    watch.move(30.0, 40.0)
    assert watch.trail.points == [(10.0, 20.0)]
    watch.start_trail()
    assert watch.trail.points == [(30.0, 40.0)]


async def test_circle_follows_mouse():
    """Кружок идёт за мышью, у края не уходит за ноль, при нажатии больше, потом снова обычный."""
    session = AsyncMock()
    watch = make_watch(session)
    watch.press_s = 0.05
    page = make_page()
    await watch.follow(page)
    assert page._antidetect_humanize.host.listener is watch
    # Первый кружок на странице Chrome рисует долго: это до движения мыши, и его не видно.
    await wait_until(lambda: list_circles(session) == ['unseen'], 'первый кружок ждёт мышь')
    watch.move(-3.2, 40.6)
    await wait_until(lambda: list_circles(session)[1:] == [(0, 41, 9)], 'кружка нет')
    watch.press()
    await wait_until(lambda: len(session.send.mock_calls) == 4, 'нажатия не видно')
    assert list_circles(session)[2:] == [(0, 41, 15), (0, 41, 9)]
    await watch.leave()


async def test_model_gets_page_without_circle():
    """На время снимка для модели кружок убирают, потом он снова на месте."""
    session = AsyncMock()
    watch = make_watch(session)
    await watch.follow(make_page())
    async with watch.hide():
        assert not session.send.mock_calls
    watch.move(5.0, 5.0)
    await wait_until(lambda: list_circles(session)[-1:] == [(5, 5, 9)], 'кружка нет')
    async with watch.hide():
        assert list_circles(session)[-1] is None
        watch.move(6.0, 6.0)
    await wait_until(lambda: list_circles(session)[-3:] == [(5, 5, 9), None, (6, 6, 9)], 'кружок не вернулся')
    await watch.leave()


async def test_browser_without_window_has_no_circle():
    """Окна никто не видит: вкладке ничего не посылают, а путь для снимков есть."""
    watch = make_watch(session=AsyncMock(), is_shown=False)
    page = make_page()
    await watch.follow(page)
    page._antidetect_humanize.host.listener.move(5.0, 5.0)
    async with watch.hide():
        pass
    assert not watch.context.new_cdp_session.mock_calls
    assert watch.trail.points == [(5.0, 5.0)]


async def test_busy_page_draws_circle_rarely():
    """Chrome рисует кружок долго: он ждёт вчетверо дольше, чем рисуется, и не отнимает время у страницы."""
    async def draw(*_):
        await asyncio.sleep(0.03)

    session = AsyncMock()
    session.send.side_effect = draw
    watch = make_watch(session)
    started_at = monotonic()
    await watch.follow(make_page())
    for step in range(60):
        watch.move(step, step)
        await asyncio.sleep(0.005)
    assert 1 <= len(session.send.mock_calls) <= (monotonic() - started_at) / 0.15 + 1
    await watch.leave()


@pytest.mark.parametrize('answer', [
    'Target page, context or browser has been closed',
    "Protocol error (Overlay.setShowDisplayCutout): 'Overlay.setShowDisplayCutout' wasn't found",
])
async def test_run_goes_on_without_circle(answer: str):
    """Вкладку закрыли или Chrome старый: кружка нет, снимки делаются, прогон идёт дальше."""
    session = AsyncMock()
    session.send.side_effect = PlaywrightError(answer)
    session.detach.side_effect = PlaywrightError(answer)
    watch = make_watch(session)
    await watch.follow(make_page())
    watch.move(5.0, 5.0)
    await wait_until(lambda: watch.painter.done(), 'кружок рисуют снова и снова')
    async with watch.hide():
        watch.move(6.0, 6.0)
    await watch.leave()
    assert len(session.send.mock_calls) == 1


async def test_other_tab_takes_mouse_over():
    """Задача ушла в другую вкладку: в старой кружка нет и её мышь больше не слушают."""
    session = AsyncMock()
    watch = make_watch(session)
    first, second = make_page(), make_page()
    await watch.follow(first)
    watch.move(5.0, 5.0)
    await watch.follow(first)
    assert watch.place == (5.0, 5.0)
    await watch.follow(second)
    session.detach.assert_awaited_once_with()
    assert first._antidetect_humanize.host.listener is None
    assert second._antidetect_humanize.host.listener is watch
    assert watch.place is None
    await watch.leave()
    assert second._antidetect_humanize.host.listener is None
