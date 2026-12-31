"""
Прогрев профиля в настоящем браузере. Поисковики, YouTube и сайты поддельные, все на этом
компьютере, поэтому в сеть ничего не уходит. Два прогрева одного профиля по три минуты, третий, где
поисковики и YouTube его не пускают, две.

python tests/warm_up_check.py abs
python tests/warm_up_check.py chrome window 5
"""
import asyncio
import math
import sys
import tempfile
from collections import defaultdict
from itertools import pairwise
from pathlib import Path
from time import monotonic

from patchright.async_api import BrowserContext, Page
from warm_up_web import SITES, TRAP_PATHS, FakeWeb, SiteEvent
from window_check import Journal

from antidetect import AsyncAntidetect
from antidetect.downloads import SiteDownloads
from antidetect.warm_up import search, videos, visitor
from antidetect.warm_up.clock import Clock
from antidetect.warm_up.persona import PersonaMaker
from antidetect.warm_up.search_gate import SearchGate
from antidetect.warm_up.site_windows import SiteWindows
from antidetect.warm_up.structures import DeedKind, WarmUpPlan, WarmUpRun

PROFILE = 'Warm-up'
OWN_SEARCH = 'camping with a dog'
ANSWERS_BY_SITE = {'music': {'letter refused'}, 'cars': {'cookies true', 'letter refused'}}
PROBLEM_BY_SITE = {'shield': 'asks for a captcha', 'silent': 'does not answer', 'recipes': ''}


class WarmUpCheck:
    """Прогревы одного профиля и то, что увидели сайты."""

    def __init__(self, minutes: int):
        self.minutes = minutes
        self.web = FakeWeb()
        self.journal = Journal()
        self.runs: list[WarmUpRun] = []
        self.events_by_run: list[list[SiteEvent]] = []

    def replace_sites(self):
        """Ставит поддельные сайты на место настоящих."""
        google, bing, _ = search.SEARCH_ENGINES
        search.SEARCH_ENGINES = tuple(
            engine._replace(
                url=self.web.make_url(name),
                host_pattern=rf'^{name}\.localhost$',
            )
            for name, engine in (('google', google), ('bing', bing))
        )
        visitor.SITE_URL = self.web.make_url('{host}')
        videos.YOUTUBE_URL = self.web.make_url('youtube')
        videos.YOUTUBE_HOST = visitor.YOUTUBE_HOST = 'youtube.localhost'

    async def open_mail(self, context: BrowserContext) -> Page:
        """Открывает вкладку человека: прогрев идёт рядом и её не трогает."""
        page = await context.new_page()
        await page.goto(self.web.make_url('mail'))

        return page

    async def check_windows(self, context: BrowserContext):
        """Открывает сайты по одному: на куки прогрев согласен, рассылку закрывает."""
        clock = Clock()
        clock.start(300.0)
        windows = SiteWindows(clock)
        page = await context.new_page()
        for name in SITES:
            await page.goto(self.web.make_url(name))
            # Часть окон приходит через несколько секунд после страницы.
            await asyncio.sleep(4.0)
            await windows.accept_cookies(page)
            await windows.close_window(page=page, holds_page=False)
            await asyncio.sleep(0.3)
            said = self.web.said_by_host['consent.films' if name == 'films' else name]
            answers = {answer for answer in said if answer != 'cookies?'}
            self.journal.expect('windows', name, answers == ANSWERS_BY_SITE.get(name, {'cookies true'}), said)
        # Реклама открывается от первого щелчка по news, закрывает её сам прогрев.
        for page in context.pages[1:]:
            await page.close()
        await context.clear_cookies()

    async def warm_up(self, context: BrowserContext, plan: WarmUpPlan) -> list[Page]:
        """Греет профиль и отдаёт вкладки прогрева."""
        self.web.forget()
        run = WarmUpRun(profile_id='p1', profile_name=PROFILE, plan=plan)
        persona = PersonaMaker().draw(
            key='p1',
            country_code='US',
            languages=['en-US', 'en'],
            plan=plan,
        )
        guest = visitor.Visitor(
            context=context,
            downloads=SiteDownloads(context),
            run=run,
            persona=persona.model_copy(update={'sites': [*plan.sites, *SITES]}),
            gate=SearchGate(),
            on_change=lambda: print(f'  {run.deeds[-1].describe()}', flush=True),
        )
        # За три минуты должно случиться всё: чтение короче, до ролика дело доходит быстрее,
        # молчащий сайт ждут не полминуты.
        guest.pace = 0.3
        guest.new_kind_factor = 100.0
        guest.reader.open_timeout_ms = 6000.0
        started_at = monotonic()
        await guest.work()
        spent_s = monotonic() - started_at
        # Новое дело за последние секунды прогрев не начинает.
        planned_s = plan.minutes * 60
        self.journal.expect('time', 'as long as planned', planned_s - 25 < spent_s < planned_s, spent_s)
        # Последние события страницы шлют раз в секунду.
        await asyncio.sleep(1.5)
        self.runs.append(run)
        self.events_by_run.append(list(self.web.events))

        return guest.pages

    def check_visits(self, who: str):
        """Сверяет, куда прогрев ходил и куда не должен был."""
        visits = self.web.visits
        traps = [visit for visit in visits if visit[1] in {*TRAP_PATHS, '/login'}]
        self.journal.expect(who, 'no trap was followed', not traps, traps)
        # Реклама открывается только сама, рядом с первым щелчком по news.
        ads = sum(name == 'ads' for name, _ in visits)
        self.journal.expect(who, 'no ad was clicked', ads <= sum(name == 'news' for name, _ in visits), ads)
        # Минуты могли выйти, пока последний сайт ещё спрашивал.
        last_host = visits[-1][0]
        for host, said in self.web.said_by_host.items():
            if 'cookies?' in said and host != last_host:
                self.journal.expect(who, f'{host}: cookies are accepted with a real click', 'cookies true' in said, said)

    def check_events(self, who: str):
        """Сверяет мышь и клавиши: всё настоящее, к месту щелчка мышь приехала."""
        events = self.web.events
        self.journal.expect(who, 'every event is trusted', all(event.is_trusted for event in events), len(events))
        names = {event.name for event in events}
        self.journal.expect(who, 'mouse, wheel and keys are there', {'mousemove', 'click', 'wheel', 'keydown'} <= names, sorted(names))
        # Вкладки одного сайта шлют события вперемежку.
        by_page = defaultdict(list)
        for event in events:
            by_page[event.page].append(event)
        for seen in by_page.values():
            for before, event in pairwise(event for event in seen if event.name != 'keydown'):
                if event.name != 'mousedown':
                    continue

                jump_px = math.dist((before.x, before.y), (event.x, event.y))
                self.journal.expect(who, f'{event.host}: the mouse comes to the click', jump_px < 4, [before, event])

    def check_own_wishes(self, run: WarmUpRun):
        """Сверяет дела с тем, что просил человек: сделано всё, а чего не вышло, названо."""
        deeds = {deed.text: deed.problem for deed in run.deeds}
        own = {name: deeds.get(name) for name in (OWN_SEARCH, *PROBLEM_BY_SITE)}
        expected = {OWN_SEARCH: '', **PROBLEM_BY_SITE}
        self.journal.expect('first', 'own search and own sites', own == expected, own)

    def check_refusals(self, run: WarmUpRun):
        """
        Google держит своё окно, Bing не пускает, YouTube просит войти: прогрев дошёл до конца по
        сайтам, а журнал называет каждый отказ.
        """
        self.journal.expect('refused', 'only sites', run.counts.sites > 1 and sum(run.counts) == run.counts.sites, run.counts)
        problems = {deed.host: deed.problem for deed in run.deeds if deed.problem}
        self.journal.expect('refused', 'reasons', problems.get('bing.localhost') == 'does not let the browser in'
            and problems.get('youtube.localhost') == 'does not play videos'
            and problems.get('google.localhost'), problems)
        searches = {deed.text for deed in run.deeds if deed.kind is DeedKind.SEARCH}
        self.journal.expect('refused', 'both own searches are named', {OWN_SEARCH, 'tent for two'} <= searches, sorted(searches))

    def compare_runs(self):
        """Сверяет два прогрева одного профиля: ни порядок дел, ни мышь не повторяются."""
        deeds = [deed for run in self.runs for deed in run.deeds]
        kinds = sorted({deed.kind.value for deed in deeds if not deed.problem})
        self.journal.expect('both', 'searches, sites and videos', len(kinds) == len(DeedKind), kinds)
        texts = [deed.text for deed in deeds]
        self.journal.expect('both', 'no unwanted search', 'pregnan' not in ' '.join(texts), texts)
        orders = [[deed.text for deed in run.deeds] for run in self.runs]
        self.journal.expect('both', 'another order', orders[0] != orders[1], orders)
        clicks = [
            {(event.x, event.y) for event in events if event.name == 'click'}
            for events in self.events_by_run
        ]
        same = clicks[0] & clicks[1]
        self.journal.expect('both', 'other places of clicks', len(same) <= 1, sorted(same))

    async def check(self, context: BrowserContext):
        """Греет профиль дважды, во второй раз Google просит капчу."""
        self.replace_sites()
        await self.check_windows(context)
        mail = await self.open_mail(context)
        plan = WarmUpPlan(minutes=self.minutes, searches=[OWN_SEARCH])
        pages = await self.warm_up(
            context=context,
            plan=plan.model_copy(update={'sites': list(PROBLEM_BY_SITE)}),
        )
        self.check_visits('first')
        self.check_events('first')
        self.check_own_wishes(self.runs[0])
        for page in pages:
            await page.close()

        self.web.is_google_blocked = True
        await self.warm_up(context=context, plan=WarmUpPlan(minutes=self.minutes))
        self.check_visits('second')
        self.check_events('second')
        engines = {
            deed.host: deed.problem
            for deed in self.runs[1].deeds
            if deed.kind is DeedKind.SEARCH
        }
        self.journal.expect('second', 'Bing after a captcha of Google', engines == {
            'google.localhost': 'asks for a captcha',
            'bing.localhost': '',
        }, engines)
        self.compare_runs()
        self.web.refuses_robots = True
        await self.warm_up(
            context=context,
            plan=WarmUpPlan(minutes=2, searches=[OWN_SEARCH, 'tent for two']),
        )
        self.check_visits('refused')
        self.check_refusals(self.runs[2])
        self.journal.expect('mail', 'the tab of a person stays', mail.url == self.web.make_url('mail'), mail.url)
        # Когда вкладка выходит вперёд, Chrome шлёт ей мышь самого экрана: та стоит на месте.
        touches = {
            (event.name, event.x, event.y)
            for events in self.events_by_run
            for event in events
            if event.host == 'mail'
        }
        self.journal.expect('mail', 'nobody moves the mouse there', len(touches) < 2, sorted(touches))
        strangers = [page.url for page in context.pages if '//ads.' in page.url]
        self.journal.expect('tabs', 'pop-ups are closed', not strangers, strangers)


async def main(browser: str, *options: str):
    """Проверяет один браузер: с окном, если просят, иначе без него."""
    minutes = next((int(option) for option in options if option.isdigit()), 3)
    check = WarmUpCheck(minutes)
    with tempfile.TemporaryDirectory(prefix='warm-up-check-', ignore_cleanup_errors=True) as folder:
        async with AsyncAntidetect(
            user_data_dir=Path(folder) / 'profile',
            browser=browser,
            headless='window' not in options,
            humanize=True,
        ) as context:
            await check.check(context)
    for run in check.runs:
        print(run.counts.describe())
    print(f'{check.journal.passed} checks passed, {len(check.journal.failures)} failed')
    sys.exit(bool(check.journal.failures))


if __name__ == '__main__':
    try:
        # Окно приложения живёт на uvloop, на Windows его нет.
        from uvloop import run as run_loop

    except ImportError:
        run_loop = asyncio.run
    run_loop(main(*sys.argv[1:]))
