import asyncio
import random
import re
from collections import Counter
from collections.abc import Awaitable, Callable
from pathlib import Path
from time import monotonic

import pytest
from patchright.async_api import Error as PlaywrightError

from antidetect.downloads import SiteDownloads
from antidetect.humanize import PAGE_ATTRIBUTE
from antidetect.warm_up.clock import Clock
from antidetect.warm_up.constants import SEARCH_ENGINES
from antidetect.warm_up.reading import VisitError
from antidetect.warm_up.search_gate import SearchGate
from antidetect.warm_up.structures import Deed, DeedKind, Persona, WarmUpPlan, WarmUpRun
from antidetect.warm_up.visitor import Visitor, WarmUpError
from tests.download_tools import FileBrowser
from tests.warm_up_tools import FakeBrowser

PERSONA = Persona(
    language='en',
    country_code='US',
    searches=[f'habit {number}' for number in range(8)],
    videos=[f'video {number}' for number in range(6)],
    sites=[f'site{number}.example' for number in range(8)],
)


class WarmUpTime:
    """
    Часы прогрева, которые переводят вперёд вместо ожидания: на Windows пауза в 1 мс длится 16 мс, и дел
    за то же время выходило в десять раз меньше.
    """

    passed_s = 0.0

    @classmethod
    def now(cls) -> float:
        """Настоящее время и всё, что прошло без ожидания."""
        return monotonic() + cls.passed_s

    @classmethod
    async def wait(cls, pause_s: float):
        """Пауза длиной в один оборот цикла."""
        cls.passed_s += pause_s
        await asyncio.sleep(0)


@pytest.fixture(autouse=True)
def no_pauses(monkeypatch: pytest.MonkeyPatch):
    """Человеческие паузы в тестах никто не ждёт."""
    async def pause(self: Clock, least_s: float, most_s: float):
        await WarmUpTime.wait(0.001)

    monkeypatch.setattr(Clock, 'pause', pause)
    monkeypatch.setattr('antidetect.warm_up.clock.monotonic', WarmUpTime.now)


def make_visitor(work_s: float = 0.4, gate: SearchGate | None = None, **plan) -> Visitor:
    """Посетитель, у которого минуты плана проходят за доли секунды."""
    run = WarmUpRun(
        profile_id='p1',
        profile_name='Shop 1',
        plan=WarmUpPlan(minutes=1, **plan),
    )
    changes = []
    visitor = Visitor(
        context=FakeBrowser(),
        downloads=SiteDownloads(FileBrowser(Path('Downloads'))),
        run=run,
        persona=PERSONA,
        gate=gate or SearchGate(),
        on_change=lambda: changes.append(len(run.deeds)),
    )
    visitor.changes = changes
    visitor.end_reserve_s = 60.0 - work_s
    visitor.least_deed_s = 0.02
    visitor.least_video_s = 0.03

    return visitor


def replace_deeds(visitor: Visitor, do: Callable[[DeedKind, str], Awaitable[None]]) -> list[tuple]:
    """Подменяет сами дела и помнит, в каком порядке их просили."""
    asked: list[tuple[DeedKind, str]] = []

    async def record(kind: DeedKind, wish: str):
        asked.append((kind, wish))
        await do(kind, wish)

    visitor._do = record

    return asked


def add_deed(visitor: Visitor) -> Callable[[DeedKind, str], Awaitable[None]]:
    """Дело, которое всегда удаётся."""
    async def do(kind: DeedKind, wish: str):
        await WarmUpTime.wait(0.002)
        visitor._add_deed(Deed(kind=kind, text=wish))

    return do


async def test_warm_up_does_everything():
    """За прогрев есть поиски, сайты и ролики, служба узнаёт о каждом деле сразу."""
    visitor = make_visitor()
    asked = replace_deeds(visitor, add_deed(visitor))
    await visitor.work()
    counts = Counter(kind for kind, _ in asked)
    assert set(counts) == set(DeedKind)
    assert counts[DeedKind.SEARCH] > counts[DeedKind.SITE]
    assert visitor.changes == list(range(1, len(asked) + 1))


async def test_order_differs_every_time():
    """Два прогрева одного профиля идут в разном порядке."""
    orders = []
    for _ in range(3):
        visitor = make_visitor()
        orders.append(replace_deeds(visitor, add_deed(visitor)))
        await visitor.work()
    assert len({tuple(order[:12]) for order in orders}) == 3


async def test_own_wishes_go_first():
    """Свои запросы и сайты человека исполняются в начале, все и по одному разу."""
    random.seed(11)
    own = {
        DeedKind.SITE: ['shop.example', 'blog.example'],
        DeedKind.SEARCH: ['camping with a dog', 'tent for two'],
    }
    visitor = make_visitor(
        sites=own[DeedKind.SITE],
        searches=own[DeedKind.SEARCH],
    )
    asked = replace_deeds(visitor, add_deed(visitor))
    await visitor.work()
    for kind, wishes in own.items():
        assert [asked.count((kind, wish)) for wish in wishes] == [1, 1]
        assert max(asked.index((kind, wish)) for wish in wishes) < 16


async def test_short_warm_up_does_own_wishes():
    """Времени мало: прогрев делает только то, что просил человек, привычки ждут."""
    own = ['shop.example', 'blog.example', 'camping with a dog']
    for _ in range(10):
        visitor = make_visitor(sites=own[:2], searches=own[2:])
        visitor.own_wish_s = 10.0
        asked = replace_deeds(visitor, add_deed(visitor))
        await visitor.work()
        assert sorted(wish for _, wish in asked[:3]) == sorted(own)
        assert len(asked) > 3


async def test_own_wishes_without_time():
    """До трёх своих сайтов из четырёх дело не дошло: каждый назван, в счёт они не идут."""
    visitor = make_visitor(
        work_s=0.2,
        sites=[f'www.shop{number}.example' for number in range(4)],
    )

    async def read_for_long(kind: DeedKind, wish: str):
        visitor._add_deed(Deed(kind=kind, text=wish))
        await asyncio.sleep(30.0)

    replace_deeds(visitor, read_for_long)
    await visitor.work()
    left = [deed.describe() for deed in visitor.run.deeds[1:]]
    assert len(left) == 3
    assert all(re.fullmatch(r'Skipped shop\d\.example: no time left', text) for text in left)
    assert sum(visitor.run.counts) == 1


@pytest.mark.parametrize(('is_full', 'reason'), [
    (True, 'this IP has searched enough for now'),
    (False, 'no search engine answers'),
])
async def test_own_search_without_engines(is_full: bool, reason: str):
    """Искать негде: свой запрос человека не пропадает молча, прогрев называет причину."""
    gate = SearchGate()
    for engine in SEARCH_ENGINES:
        gate.close(engine.name)
    for _ in range(gate.max_searches * is_full):
        gate.add_search()
    visitor = make_visitor(gate=gate, searches=['camping with a dog'])
    replace_deeds(visitor, add_deed(visitor))
    await visitor.work()
    deed = visitor.run.deeds[-1]
    assert (deed.kind, deed.text, deed.problem) == (DeedKind.SEARCH, 'camping with a dog', reason)


async def test_plan_without_videos():
    """Без видео в плане YouTube не открывается."""
    visitor = make_visitor(videos=False)
    asked = replace_deeds(visitor, add_deed(visitor))
    await visitor.work()
    assert asked
    assert DeedKind.VIDEO not in {kind for kind, _ in asked}


async def test_searches_of_this_address_are_over():
    """За этим IP уже искали тридцать раз за час: остаются сайты и ролики."""
    gate = SearchGate()
    for _ in range(gate.max_searches):
        gate.add_search()
    visitor = make_visitor(gate=gate)
    asked = replace_deeds(visitor, add_deed(visitor))
    await visitor.work()
    assert {kind for kind, _ in asked} == {DeedKind.SITE, DeedKind.VIDEO}


async def test_youtube_refuses_this_address():
    """YouTube закрыт для этого IP: прогрев обходится без роликов."""
    gate = SearchGate()
    gate.close('YouTube')
    visitor = make_visitor(gate=gate)
    asked = replace_deeds(visitor, add_deed(visitor))
    await visitor.work()
    assert {kind for kind, _ in asked} == {DeedKind.SITE, DeedKind.SEARCH}


async def test_broken_videos_are_left_out():
    """Ролики не удались дважды: дальше прогрев живёт без них, человек видит оба промаха."""
    visitor = make_visitor()
    do = add_deed(visitor)

    async def fail_on_videos(kind: DeedKind, wish: str):
        if kind is DeedKind.VIDEO:
            raise VisitError('shows no results')

        await do(kind, wish)

    asked = replace_deeds(visitor, fail_on_videos)
    await visitor.work()
    assert sum(kind is DeedKind.VIDEO for kind, _ in asked) == 2
    problems = [deed for deed in visitor.run.deeds if deed.problem]
    assert {(deed.kind, deed.problem) for deed in problems} == {(DeedKind.VIDEO, 'shows no results')}
    assert visitor.run.counts.videos == 0 < visitor.run.counts.sites


async def test_nothing_opens():
    """Ничего не открывается четыре раза подряд: прогрев кончается и говорит, что именно молчит."""
    visitor = make_visitor(work_s=5.0)

    async def fail(kind: DeedKind, wish: str):
        raise PlaywrightError('Page.goto: net::ERR_INTERNET_DISCONNECTED at https://site1.example/')

    asked = replace_deeds(visitor, fail)
    with pytest.raises(WarmUpError, match=r'^Nothing opens\. site\d\.example: there is no internet'):
        await visitor.work()
    assert len(asked) == 4
    # Google бывает закрыт один: мёртвый прокси видно по двум обычным сайтам.
    assert [kind for kind, _ in asked[2:]] == [DeedKind.SITE] * 2


async def test_own_sites_are_dead():
    """Ни один свой сайт не открылся: каждый назван, а прогрев идёт дальше по известным сайтам."""
    own = [f'shop{number}.example' for number in range(6)]
    visitor = make_visitor(sites=[f'www.{site}' for site in own])
    do = add_deed(visitor)

    async def fail_on_own(kind: DeedKind, wish: str):
        if wish.removeprefix('www.') in own:
            raise PlaywrightError('Page.goto: net::ERR_NAME_NOT_RESOLVED at …')

        await do(kind, wish)

    replace_deeds(visitor, fail_on_own)
    await visitor.work()
    problems = [deed for deed in visitor.run.deeds if deed.problem]
    assert sorted(deed.text for deed in problems) == own
    assert all(deed.host == deed.text for deed in problems)
    assert visitor.run.counts.sites


async def test_one_failure_changes_nothing():
    """Каждый второй сайт не открывается: прогрев идёт до конца."""
    visitor = make_visitor()
    do = add_deed(visitor)

    async def fail_on_second_sites(kind: DeedKind, wish: str):
        is_site = kind is DeedKind.SITE
        if is_site and len([kind for kind, _ in asked if kind is DeedKind.SITE]) % 2 == 0:
            raise PlaywrightError('Page.goto: Timeout 30000ms exceeded')

        await do(kind, wish)

    asked = replace_deeds(visitor, fail_on_second_sites)
    await visitor.work()
    assert visitor.run.counts.sites
    problems = {deed.problem for deed in visitor.run.deeds if deed.problem}
    assert problems <= {'does not answer'}


async def test_failure_after_deed_is_no_problem():
    """Сайт открылся, а потом завис: в списке он прочитан, а не пропущен."""
    visitor = make_visitor()
    do = add_deed(visitor)

    async def hang_later(kind: DeedKind, wish: str):
        await do(kind, wish)
        raise TimeoutError

    replace_deeds(visitor, hang_later)
    await visitor.work()
    assert visitor.run.deeds
    assert not any(deed.problem for deed in visitor.run.deeds)


@pytest.mark.parametrize('is_browser', [True, False])
async def test_person_closes_browser(is_browser: bool):
    """Человек закрыл браузер или все вкладки прогрева: причина названа, дело не записано."""
    visitor = make_visitor(work_s=5.0)

    async def close(kind: DeedKind, wish: str):
        for page in visitor.pages:
            await page.close()
        if is_browser:
            visitor.context.send('close', visitor.context)
        raise PlaywrightError('Target page, context or browser has been closed')

    replace_deeds(visitor, close)
    with pytest.raises(WarmUpError, match='^Its browser was closed$'):
        await visitor.work()
    assert not visitor.run.deeds


async def test_warm_up_ends_inside_deed():
    """Минуты плана вышли посреди дела: прогрев кончается сразу и без ошибки."""
    visitor = make_visitor(work_s=0.2)

    async def read_for_long(kind: DeedKind, wish: str):
        visitor._add_deed(Deed(kind=kind, text=wish))
        await asyncio.sleep(30.0)

    replace_deeds(visitor, read_for_long)
    started_at = monotonic()
    await visitor.work()
    assert monotonic() - started_at < 2.0
    assert len(visitor.run.deeds) == 1


async def test_warm_up_needs_human_input():
    """Без живой мыши прогрев отказывается: ровные щелчки хуже, чем пустой профиль."""
    visitor = make_visitor()
    for page in visitor.context.pages:
        delattr(page, PAGE_ATTRIBUTE)
    with pytest.raises(RuntimeError, match='human input'):
        await visitor.work()


async def test_browser_is_left_as_it_was():
    """После прогрева его слушателей в браузере нет, а список вкладок всё тот же."""
    visitor = make_visitor()
    pages = visitor.pages
    replace_deeds(visitor, add_deed(visitor))
    await visitor.work()
    assert visitor.context.handlers == {'close': [], 'page': []}
    assert visitor.pages is pages
