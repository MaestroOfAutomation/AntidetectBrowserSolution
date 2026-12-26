import asyncio
import random
from time import monotonic
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from patchright.async_api import (
    Error as PlaywrightError,
    TimeoutError as PlaywrightTimeoutError,
)

from antidetect.warm_up.clock import Clock
from antidetect.warm_up.constants import CHALLENGE_JS, SIGHT_JS, WHEEL_POINT_JS
from antidetect.warm_up.reading import ChallengeError, SiteReader, VisitError
from antidetect.warm_up.word_filter import WordFilter

SITE_URL = 'https://shop.example/'


@pytest.fixture(autouse=True)
def no_pauses(monkeypatch: pytest.MonkeyPatch):
    """Человеческие паузы в тестах длятся миллисекунду."""
    async def pause(self: Clock, least_s: float, most_s: float):
        await asyncio.sleep(0.001)

    monkeypatch.setattr(Clock, 'pause', pause)


class FakePage:
    """Страница: колесо двигает её, скрипты прогрева получают её размеры."""

    def __init__(self, page_height_px: float = 5000.0, word_count: int = 300):
        self.url = SITE_URL
        self.page_height_px = page_height_px
        self.word_count = word_count
        self.top_px = 0.0
        self.is_stuck = False
        self.challenges: list[str] = []
        self.steps_px: list[float] = []
        self.keys: list[str] = []
        self.text = ''
        self.mouse = SimpleNamespace(wheel=self.wheel, move=AsyncMock())
        self.keyboard = SimpleNamespace(press=self.press)
        self.goto = AsyncMock(return_value=SimpleNamespace(status=200))
        self.wait_for_load_state = AsyncMock()

    async def evaluate(self, script: str, argument: object) -> object:
        """Отвечает скриптам прогрева."""
        if script == SIGHT_JS:
            return [self.word_count, self.top_px, 800.0, self.page_height_px, 1280.0]

        if script == WHEEL_POINT_JS:
            return [640.0, 440.0]

        assert script == CHALLENGE_JS

        return self.challenges.pop(0) if self.challenges else ''

    async def wheel(self, _: float, step_px: float):
        """Прокручивает страницу."""
        self.steps_px.append(step_px)
        if not self.is_stuck:
            last_px = max(0.0, self.page_height_px - 800.0)
            self.top_px = min(max(0.0, self.top_px + step_px), last_px)

    async def press(self, key: str):
        """Помнит клавиши."""
        self.keys.append(key)

    def locator(self, _: str) -> SimpleNamespace:
        """Текст страницы ошибки Chrome."""
        return SimpleNamespace(inner_text=AsyncMock(return_value=self.text))


@pytest.fixture
def reader() -> SiteReader:
    """Читатель без окон про куки, времени у него минута."""
    clock = Clock()
    clock.start(60.0)
    windows = SimpleNamespace(
        accept_cookies=AsyncMock(return_value=False),
        close_window=AsyncMock(return_value=False),
    )

    return SiteReader(
        clock=clock,
        tabs=SimpleNamespace(),
        windows=windows,
        word_filter=WordFilter('en'),
    )


async def test_page_is_read_to_its_end(reader: SiteReader):
    """Колесо доводит до конца страницы шагами разной длины, иногда назад."""
    random.seed(5)
    page = FakePage(page_height_px=20000.0)
    await reader.read(page=page, limit_s=30.0)
    assert page.top_px == 19200.0
    assert len(set(page.steps_px)) == len(page.steps_px)
    assert any(step_px < 0 for step_px in page.steps_px)
    assert max(page.steps_px) < 800.0
    # Окна многих сайтов приходят позже страницы: их ждут на каждом экране.
    assert reader.windows.accept_cookies.await_count > len(page.steps_px)
    assert reader.windows.close_window.await_count > len(page.steps_px)


async def test_cookies_are_accepted_once(reader: SiteReader):
    """Согласие дано: дальше страницу про куки не спрашивают."""
    reader.windows.accept_cookies.side_effect = [False, True]
    page = FakePage(page_height_px=20000.0)
    await reader.read(page=page, limit_s=30.0)
    assert len(page.steps_px) > 2
    assert reader.windows.accept_cookies.await_count == 2


async def test_short_page_is_not_scrolled(reader: SiteReader):
    """Страница помещается в окно целиком: колесо не нужно."""
    page = FakePage(page_height_px=780.0)
    await reader.read(page=page, limit_s=30.0)
    assert not page.steps_px


async def test_page_that_does_not_scroll(reader: SiteReader):
    """Колесо не двигает страницу: прогрев закрывает окно над ней, после трёх попыток идёт дальше."""
    page = FakePage()
    page.is_stuck = True
    await reader.read(page=page, limit_s=30.0)
    assert len(page.steps_px) == 3
    held = [call.kwargs['holds_page'] for call in reader.windows.close_window.await_args_list]
    assert held == [False, True] * 3 + [False]
    assert page.keys == ['Escape'] * 3


async def test_reading_ends_in_time(reader: SiteReader):
    """Бесконечная лента не держит дольше отведённого."""
    page = FakePage(page_height_px=10.0 ** 9)
    started_at = monotonic()
    await reader.read(page=page, limit_s=0.2)
    assert monotonic() - started_at < 1.0
    assert page.steps_px


async def test_page_that_hangs(reader: SiteReader, monkeypatch: pytest.MonkeyPatch):
    """Страница зависла в своём скрипте: у вопроса к ней есть предел."""
    monkeypatch.setattr('antidetect.warm_up.page_scripts.SCRIPT_TIMEOUT_S', 0.05)
    page = FakePage()
    page.evaluate = lambda *_: asyncio.sleep(60.0)
    with pytest.raises(TimeoutError):
        await reader.look(page)


async def test_page_that_opens_again(reader: SiteReader):
    """Сайт сам открыл страницу заново посреди вопроса: вопрос повторяется."""
    page = FakePage()
    answers = [
        PlaywrightError('Page.evaluate: Execution context was destroyed'),
        [10, 0.0, 800.0, 900.0, 1280.0],
    ]
    page.evaluate = AsyncMock(side_effect=answers)
    assert (await reader.look(page)).word_count == 10


async def test_error_page_of_chrome(reader: SiteReader):
    """Chrome показал свою страницу ошибки: причина названа словами."""
    page = FakePage()
    page.url = 'chrome-error://chromewebdata/'
    page.text = "This site can't be reached\nERR_INTERNET_DISCONNECTED"
    with pytest.raises(VisitError, match='there is no internet'):
        await reader.arrive(page)


@pytest.mark.parametrize(('challenge', 'reason'), [
    ('captcha', 'asks for a captcha'),
    ('refusal', 'does not let the browser in'),
])
async def test_page_with_captcha(reader: SiteReader, challenge: str, reason: str):
    """Проверка не ушла сама за несколько секунд: прогрев её не решает, а уходит."""
    page = FakePage()
    page.challenges = [challenge] * 2
    with pytest.raises(ChallengeError, match=f'^{reason}$'):
        await reader.arrive(page)
    reader.windows.accept_cookies.assert_not_awaited()


async def test_page_that_checks_and_lets_in(reader: SiteReader):
    """«Just a moment…» Cloudflare пропускает сам: сайт читается."""
    page = FakePage()
    page.challenges = ['captcha', '']
    await reader.arrive(page)
    reader.windows.accept_cookies.assert_awaited_once()


@pytest.mark.parametrize(('status', 'word_count', 'is_open'), [
    (200, 3, True),
    (403, 12, False),
    # Сайт за проверкой отвечает 403, а потом показывает себя.
    (403, 300, True),
    (404, 300, True),
    (503, 0, False),
])
async def test_status_of_site(
    reader: SiteReader,
    status: int,
    word_count: int,
    is_open: bool,
):
    """Отказ это код ошибки и пустая страница, сам код ничего не значит."""
    page = FakePage(word_count=word_count)
    page.goto.return_value = SimpleNamespace(status=status)
    if is_open:
        await reader.open_address(page=page, url=SITE_URL)
        return

    with pytest.raises(VisitError, match=rf'does not let the browser in \(HTTP {status}\)'):
        await reader.open_address(page=page, url=SITE_URL)


@pytest.mark.parametrize(('error', 'expected'), [
    (PlaywrightTimeoutError('Page.goto: Timeout 30000ms exceeded'), 'does not answer'),
    (PlaywrightError('Page.goto: net::ERR_INTERNET_DISCONNECTED at …'), 'there is no internet'),
    # Сайт ответил кодом 500 без текста.
    (PlaywrightError('Page.goto: net::ERR_HTTP_RESPONSE_CODE_FAILURE at …'), 'has an error of its own'),
])
async def test_site_that_does_not_open(reader: SiteReader, error: Exception, expected: str):
    """Причина названа словами, а не текстом Playwright."""
    page = FakePage()
    page.goto.side_effect = error
    with pytest.raises(VisitError, match=expected):
        await reader.open_address(page=page, url=SITE_URL)


async def test_three_articles_at_most(reader: SiteReader, monkeypatch: pytest.MonkeyPatch):
    """С одного сайта прогрев уходит после нуля, одной, двух или трёх статей."""
    monkeypatch.setattr(reader, 'read', AsyncMock())
    counts = set()
    for _ in range(60):
        follow = AsyncMock(side_effect=lambda page: page)
        monkeypatch.setattr(reader, 'follow_article', follow)
        await reader.browse(page=FakePage(), limit_s=30.0)
        counts.add(follow.await_count)
    assert counts == {0, 1, 2, 3}
