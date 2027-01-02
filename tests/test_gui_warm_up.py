"""Прогрев в окне: пожелания, вопросы, строка профиля, журнал, строка очереди и сообщение в конце."""
import asyncio
from collections.abc import AsyncIterator, Coroutine
from contextlib import asynccontextmanager
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from nicegui import ui
from nicegui.testing import User, UserInteraction, user_simulation

from antidetect.ai.structures import AiRun, EntryKind, RunEntry, RunStatus, StartPlan
from antidetect.browser import ChromeSetup
from antidetect.constants import AI_WORKS_THERE_TEXT, HEADLESS_TRACE_WARNING
from antidetect.geo import GeoLocator, GeoLookupError
from antidetect.gui.app import GuiShell
from antidetect.gui.constants import (
    WARM_UP_BLOCKED_TEXT,
    WARM_UP_LINES_ERROR,
    WARM_UP_LOGIN_TEXT,
    WARM_UP_LOGINS_TEXT,
    WARM_UP_LONG_ERROR,
    WARM_UP_NEW_EXIT_TEXT,
    WARM_UP_NO_PROXIES_TEXT,
    WARM_UP_NO_PROXY_TEXT,
    WARM_UP_OPEN_TEXT,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.profiles import ProfilesPage
from antidetect.gui.run_news import WarmUpNews
from antidetect.gui.state import GuiState
from antidetect.gui.structures import RunNotice
from antidetect.gui.warm_up_starter import WarmUpStarter
from antidetect.gui.widgets import Toast
from antidetect.manager import ProfileManager
from antidetect.structures import Profile, Proxy, ProxyCheck, utc_now
from antidetect.warm_up.structures import (
    Deed,
    Persona,
    WarmUpRequest,
    WarmUpRun,
    WarmUpStatus,
)
from antidetect.warm_up.visitor import WarmUpError
from tests.conftest import wait_until
from tests.cookie_browser import OLD_FILE, make_cookie, write_cookies
from tests.warm_up_browser import BERLIN, DEEDS, PARIS, WarmUpStand, open_stand

SITES = ['www.chefkoch.de', 'kicker.de', 'wetter.com', 'heise.de']


@pytest.fixture
async def stand(tmp_path, monkeypatch):
    """Окно и служба с подставными браузерами. Без окна не заметны все браузеры."""
    monkeypatch.setattr(ChromeSetup, 'is_headless_hidden', lambda *_: True)
    async with open_stand(tmp_path / 'data', monkeypatch) as stand:
        stand.state = GuiState(stand.manager)
        stand.service = stand.state.warm_up
        stand.service.close_wait_s = 0.05
        yield stand


@pytest.fixture
def toasts(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Сообщения, которые увидел человек."""
    texts: list[str] = []
    monkeypatch.setattr(Toast, 'show', texts.append)
    monkeypatch.setattr(Toast, 'error', texts.append)

    return texts


class PageUser:
    """Человек на странице профилей."""

    def __init__(self, user: User, page: ProfilesPage):
        self.user = user
        self.page = page

    async def press_row(self, event_name: str, profile: Profile):
        """Пункт меню или кнопка строки."""
        with self.user:
            await self.page._handle_row_event(event_name, SimpleNamespace(args={'profile_id': profile.profile_id}))

    def find_button(self, title: str) -> ui.button:
        """Видимая кнопка с этой надписью, верхняя из открытых окон."""
        return [
            button
            for button in self.user.client.elements.values()
            if isinstance(button, ui.button) and button.text == title and button.visible
        ][-1]

    def press(self, title: str):
        """Нажать кнопку."""
        UserInteraction(user=self.user, elements={self.find_button(title)}, target=None).click()

    def find_field(self, title: str) -> ui.element:
        """Поле с этим именем для чтения с экрана."""
        [control] = [
            element
            for element in self.user.client.elements.values()
            if element.props.get('aria-label') == title and hasattr(element, 'validation')
        ]

        return control

    def find_switch(self, title: str) -> ui.switch:
        """Выключатель с этим именем для чтения с экрана."""
        [switch] = [
            switch
            for switch in self.user.find(ui.switch).elements
            if switch.props.get('aria-label') == title
        ]

        return switch

    def find_row(self, profile: Profile) -> dict:
        """Строка профиля в таблице."""
        self.page.refresh()
        [row] = [row for row in self.page.table.rows if row['profile_id'] == profile.profile_id]

        return row


@asynccontextmanager
async def open_page(stand: WarmUpStand) -> AsyncIterator[PageUser]:
    """Страница профилей, как она открыта у человека."""
    page = ProfilesPage(state=stand.state, open_proxies=lambda: None, connect_script=lambda profile_id: None, open_run=print, open_logins=print)
    async with user_simulation(page.render) as user:
        await user.open('/')
        yield PageUser(user=user, page=page)


def add_deeds(run: WarmUpRun, *deeds: Deed):
    """Дела прогрева, который начался четыре с половиной минуты назад."""
    run.started_at = utc_now() - timedelta(minutes=4, seconds=30)
    run.deeds = list(deeds)


@pytest.mark.parametrize(('deeds', 'text'), [
    ([], '4 of 10 min'),
    (DEEDS[:1], '4 of 10 min: “how to cook salmon”'),
    (DEEDS[:2], '4 of 10 min: chefkoch.de'),
    # Сайт не открылся: профиль ещё там, где был.
    (DEEDS[:3], '4 of 10 min: chefkoch.de'),
    (DEEDS, '4 of 10 min: YouTube'),
])
async def test_row_says_what_profile_does(stand, deeds: list[Deed], text: str):
    """Строка называет минуту и последнее дело, которое вышло. Текст меняется с ними, а не каждую секунду."""
    profile = stand.add_profile('Shop')
    async with open_page(stand) as visitor:
        run = stand.start(profile, minutes=10)
        await stand.wait_for(run, WarmUpStatus.WORKING)
        add_deeds(run, *deeds)
        row = visitor.find_row(profile)
        assert (row['state_text'], row['state_note'], row['state_event']) == ('Warming up', text, 'warm_up_journal')
        assert row['action'] == 'stop'
        run.started_at -= timedelta(seconds=20)
        assert visitor.find_row(profile)['state_note'] == text


async def test_row_before_work_starts(stand):
    """В очереди профиль закрыт, и его можно открыть: тогда прогрев ждёт человека. Потом открывается его браузер."""
    stand.launching.clear()
    opening, waiting = (stand.start(stand.add_profile(name), parallel=1) for name in ('Shop', 'Mail'))
    await wait_until(lambda: stand.launches, message='The browser does not start')
    async with open_page(stand) as visitor:
        for run, text, action in ((opening, 'Warm-up starts', 'cancel'), (waiting, 'Warm-up waits for its turn', 'start')):
            row = visitor.find_row(stand.manager.store.get_profile(run.profile_id))
            assert (row['state_note'], row['action']) == (text, action)
        stand.launching.set()
        await stand.manager.start(waiting.profile_id)
        row = visitor.find_row(stand.manager.store.get_profile(waiting.profile_id))
        assert (row['state_text'], row['state_note']) == ('Open', WARM_UP_BLOCKED_TEXT)


@pytest.mark.parametrize(('launch_error', 'error', 'title', 'text'), [
    (None, None, '', 'Warmed up today: 1 search, 1 site, 1 video'),
    (None, WarmUpError('Google asks for a captcha'), 'Warm-up ended early', 'Google asks for a captcha.'),
    (
        GeoLookupError('Proxy socks5://203.0.113.7:1080 does not work: timeout'), None, 'Not warmed up',
        'The proxy does not answer (timeout). Check it or pick another one.',
    ),
])
async def test_row_keeps_end(stand, launch_error: Exception | None, error: Exception | None, title: str, text: str):
    """Итог стоит в строке до следующего запуска. Неудача лежит в Problems, пока профиль не поправили."""
    stand.launch_error, stand.error = launch_error, error
    profile = stand.add_profile('Shop')
    async with open_page(stand) as visitor:
        run = stand.start(profile, minutes=10)
        if not launch_error:
            await stand.wait_for(run, WarmUpStatus.WORKING)
            add_deeds(run, *DEEDS)
        await stand.finish(run)
        row = visitor.find_row(profile)
        assert (row['state_note'], row['state_event']) == (text, 'warm_up_journal')
        is_failed = bool(title)
        assert (row['state_text'] == title) is is_failed
        assert visitor.page.rows.is_problem(profile) is is_failed
        if is_failed:
            stand.state.forget_problem(profile.profile_id)
        else:
            # Часы Windows идут шагами по 15,6 мс: конец прогрева и новый запуск попадают в один шаг.
            run.ended_at -= timedelta(seconds=1)
            await stand.manager.start(profile.profile_id)
            await stand.manager.stop(profile.profile_id)
        assert visitor.find_row(profile).get('state_event') is None
        assert not visitor.page.rows.is_problem(profile)


async def test_stop_leaves_no_words(stand):
    """Человек остановил прогрев сам: в строке о нём ничего, ждавший профиль из очереди ушёл."""
    working, waiting = (stand.add_profile(name) for name in ('Shop', 'Mail'))
    runs = [stand.start(profile, parallel=1) for profile in (working, waiting)]
    await stand.wait_for(runs[0], WarmUpStatus.WORKING)
    async with open_page(stand) as visitor:
        await visitor.page.starter.stop_many([waiting.profile_id])
        await visitor.press_row('stop', working)
        assert [run.status for run in runs] == [WarmUpStatus.STOPPED] * 2
        assert [visitor.find_row(profile).get('state_event') for profile in (working, waiting)] == [None, None]
    assert len(stand.launches) == 1


@pytest.mark.parametrize('event_name', ['start', 'restart'])
async def test_person_takes_profile_from_warm_up(stand, monkeypatch: pytest.MonkeyPatch, event_name: str):
    """Запуск из окна кончает прогрев и открывает человеку браузер с окном, хотя прогрев шёл без него."""
    profile = stand.add_profile('Shop')
    async with open_page(stand) as visitor:
        monkeypatch.setattr(visitor.page.starter.start_page, 'open_first_tab', AsyncMock())
        run = stand.start(profile, headless=True)
        await stand.wait_for(run, WarmUpStatus.WORKING)
        await visitor.press_row(event_name, profile)
        assert run.status is WarmUpStatus.STOPPED
        assert [(launch['headless'], launch['muted']) for launch in stand.launches] == [(True, True), (False, False)]
        assert stand.manager.is_running(profile.profile_id)


async def test_window_asks_nothing(stand):
    """Всё заполнено само: страна и сайты из прокси, десять минут, без окна там, где это не заметно."""
    monkey_persona = Persona(language='de', country_code='DE', searches=[], videos=[], sites=SITES)
    stand.service.persona_maker = SimpleNamespace(draw=lambda **options: stand.keys.append(options) or monkey_persona)
    proxy_id = stand.add_proxy('http://203.0.113.1:8080')
    stand.manager.store.save_proxy_check(proxy_id=proxy_id, check=ProxyCheck(is_ok=True, geo=BERLIN))
    profile = stand.add_profile('Shop', proxy_id=proxy_id)
    async with open_page(stand) as visitor:
        await visitor.press_row('warm_up', profile)
        await visitor.user.should_see('Warm up Shop')
        await visitor.user.should_see('DE Berlin, de-DE: chefkoch.de, kicker.de, wetter.com and others')
        await visitor.user.should_see('About 250 MB of traffic')
        visitor.press('Warm up')
        await wait_until(lambda: stand.visitors, message='The warm-up has not begun')
    run = stand.service.run_by_profile[profile.profile_id]
    assert (run.plan.minutes, run.plan.videos, run.plan.searches, run.plan.sites, run.headless) == (10, True, [], [], True)
    # Те же привычки, что показало окно.
    assert {options['key'] for options in stand.keys} == {f'{profile.profile_id}-{profile.seed}'}
    assert {options['country_code'] for options in stand.keys[:1]} == {'DE'}


@pytest.mark.parametrize(('address', 'text'), [
    (None, WARM_UP_NO_PROXY_TEXT),
    ('http://203.0.113.1:8080', WARM_UP_NEW_EXIT_TEXT),
])
async def test_window_without_known_country(stand, address: str | None, text: str):
    """Без прокси страна своя, у нового прокси её ещё никто не проверял."""
    profile = stand.add_profile('Shop', proxy_id=stand.add_proxy(address) if address else None)
    async with open_page(stand) as visitor:
        await visitor.press_row('warm_up', profile)
        await visitor.user.should_see(text)


async def test_schedule_is_saved_and_removed(stand, toasts: list[str]):
    """Дни и время вместо запуска сейчас: ничего не начинается, окно помнит расписание и убирает его."""
    profile = stand.add_profile('Shop')
    planner = stand.state.warm_up_planner
    async with open_page(stand) as visitor:
        await visitor.press_row('warm_up', profile)
        visitor.press('By schedule')
        await visitor.user.should_see('or up to 20 minutes later')
        for title in ('Mon', 'Wed', 'Fri'):
            visitor.user.find(kind=ui.checkbox, content=title).click()
        await visitor.user.should_see('Choose a day.')
        assert not visitor.find_button('Save the schedule').enabled
        visitor.user.find(kind=ui.checkbox, content='Fri').click()
        with visitor.user:
            visitor.find_field('Time of the day').set_value('21:15')
            visitor.find_field('Minutes').set_value(25)
        visitor.press('Save the schedule')
        await wait_until(lambda: planner.schedules, message='The schedule is not saved')
        schedule = planner.find(profile.profile_id)
        assert (schedule.plan.week_days, [f'{moment:%H:%M}' for moment in schedule.plan.clock_times]) == ([4], ['21:15'])
        assert schedule.request.minutes == 25
        assert not stand.service.queue
        assert toasts[-1].startswith('Warms up by itself ')
        # План стоит в меню строки рядом с «Warm up…», а не под именем.
        assert visitor.find_row(profile)['warm_up_at'] == Formatter.at(schedule.next_at)
        await visitor.press_row('warm_up', profile)
        await visitor.user.should_see('Remove the schedule')
        assert [field.value for field in visitor.user.find(ui.number).elements] == [25, 25]
        visitor.press('Remove the schedule')
        await wait_until(lambda: not planner.schedules, message='The schedule is still there')
        assert 'warm_up_at' not in visitor.find_row(profile)


async def test_schedule_costs_per_week(stand):
    """Цена расписания за неделю по выбранным дням на всех, и когда закончит последний, а не один прогон."""
    profiles = [stand.add_profile(f'Shop {number}') for number in range(12)]
    async with open_page(stand) as visitor:
        with visitor.user:
            visitor.page.open_warm_up([profile.profile_id for profile in profiles])
        await visitor.user.should_not_see('a week')
        visitor.press('By schedule')
        await visitor.user.should_see('About 3 GB of traffic each time')
        await visitor.user.should_see('About 9 GB of traffic a week')
        await visitor.user.should_see('all are done within 1 hour.')
        visitor.user.find(kind=ui.checkbox, content='Sun').click()
        await visitor.user.should_see('About 12 GB of traffic a week')
        visitor.find_field('Minutes').set_value(60)
        await visitor.user.should_see('About 72 GB of traffic a week')
        await visitor.user.should_see('all are done within 5 hours.')
        visitor.press('Now')
        await visitor.user.should_not_see('a week')


async def test_all_schedules_in_one_window(stand):
    """Одно окно со всеми расписаниями: выключенное не стартует и пропадает из строки, а его дни и пожелания остаются."""
    shop, mail, gone = [stand.add_profile(name) for name in ('Shop', 'Mail', 'Gone')]
    planner = stand.state.warm_up_planner
    async with open_page(stand) as visitor:
        with visitor.user:
            visitor.page.warm_up_schedules.show()
        await visitor.user.should_see('No profile warms up by itself.')
        for profile, week_days in ((shop, [0, 3]), (mail, list(range(7))), (gone, [1])):
            planner.add(
                profile_ids=[profile.profile_id],
                plan=StartPlan(week_days=week_days),
                request=WarmUpRequest(minutes=20),
            )
        stand.manager.store.delete_profile(gone.profile_id)
        await visitor.user.should_see('Mon, Thu at 09:00, about 1 GB a week')
        await visitor.user.should_see('Every day at 09:00, about 3.5 GB a week')
        await visitor.user.should_see('All together: about 4.5 GB of traffic a week')
        await visitor.user.should_not_see('Gone')
        visitor.find_switch('Warm up Mail by itself').set_value(False)
        await visitor.user.should_not_see('All together: about 4.5 GB')
        await visitor.user.should_see('Off')
        schedule = planner.find(mail.profile_id)
        assert (schedule.is_on, schedule.next_at, schedule.request.minutes) == (False, None, 20)
        visitor.find_switch('Warm up Mail by itself').set_value(True)
        await wait_until(lambda: planner.find(mail.profile_id).next_at, message='The schedule is still off')


async def test_schedule_of_open_profile_changes(stand):
    """Профиль открыт: его расписание меняется без остановки браузера, а прогрев сейчас сначала просит закрыть."""
    profile = stand.add_profile('Shop')
    stand.state.warm_up_planner.add(
        profile_ids=[profile.profile_id],
        plan=StartPlan(week_days=[0]),
        request=WarmUpRequest(),
    )
    async with open_page(stand) as visitor:
        await stand.manager.start(profile.profile_id)
        await visitor.press_row('warm_up', profile)
        await visitor.user.should_see('Save the schedule')
        visitor.press('Now')
        visitor.press('Warm up')
        await visitor.user.should_see('Shop is open')


async def test_missed_warm_up_is_told(stand):
    """Приложение было закрыто: над профилями сказано, кто не прогрелся и почему, строка уходит по нажатию."""
    profile = stand.add_profile('Shop')
    planner = stand.state.warm_up_planner
    planner.add(profile_ids=[profile.profile_id], plan=StartPlan(week_days=[0]), request=WarmUpRequest())
    planner.schedules[0].next_at = utc_now() - timedelta(hours=3)
    planner._save()
    planner.start_due()
    async with open_page(stand) as visitor:
        await visitor.user.should_see('Shop. ABS was closed or the computer slept.')
        visitor.press('Skip')
        await visitor.user.should_not_see('ABS was closed or the computer slept')
    assert not planner.list_missed()


async def test_window_for_several(stand):
    """Для пачки видно, откуда профили, сколько времени и трафика уйдёт на всех. Разом греется, сколько сказано."""
    new_proxy_id = stand.add_proxy('http://203.0.113.9:8080')
    profiles = [stand.add_profile('Shop'), stand.add_profile('Mail', proxy_id=new_proxy_id)]
    for number, geo in enumerate((BERLIN, BERLIN, PARIS)):
        proxy_id = stand.add_proxy(f'http://203.0.113.{number + 1}:8080')
        stand.manager.store.save_proxy_check(proxy_id=proxy_id, check=ProxyCheck(is_ok=True, geo=geo))
        profiles.append(stand.add_profile(f'Ads {number}', proxy_id=proxy_id))
    async with open_page(stand) as visitor:
        with visitor.user:
            visitor.page.open_warm_up([profile.profile_id for profile in profiles])
        await visitor.user.should_see('Warm up 5 profiles')
        await visitor.user.should_see('Each profile has its own: DE 2, FR 1, yours 1, not known 1')
        await visitor.user.should_see('About 20 min and 1.2 GB of traffic for all')
        visitor.find_field('Minutes').set_value(30)
        visitor.find_field('Profiles at once').set_value(5)
        await visitor.user.should_see('About 30 min and 3.8 GB of traffic for all')
        visitor.press('Warm up')
        await wait_until(lambda: len(stand.visitors) == 5, message='Not all five work')
        assert {run.plan.minutes for run in stand.service.queue} == {30}


async def test_window_for_several_without_proxies(stand):
    """Без прокси страна у всех своя, а не «not known 2»."""
    profiles = [stand.add_profile('Shop'), stand.add_profile('Mail')]
    async with open_page(stand) as visitor:
        with visitor.user:
            visitor.page.open_warm_up([profile.profile_id for profile in profiles])
        await visitor.user.should_see(WARM_UP_NO_PROXIES_TEXT)


async def test_window_without_videos_costs_less(stand):
    """Ролики это половина трафика: без них число меньше, и прогрев идёт без YouTube."""
    profile = stand.add_profile('Shop')
    async with open_page(stand) as visitor:
        await visitor.press_row('warm_up', profile)
        await visitor.user.should_see('About 250 MB of traffic')
        [videos_switch] = [element for element in visitor.user.find(ui.switch).elements if element.text == 'Watch YouTube']
        videos_switch.set_value(False)
        await visitor.user.should_see('About 130 MB of traffic')
        visitor.press('Warm up')
        await wait_until(lambda: stand.visitors, message='The warm-up has not begun')
    assert not stand.service.run_by_profile[profile.profile_id].plan.videos


async def test_window_shows_browser(stand):
    """Человек захотел смотреть на прогрев: браузер открывается с окном."""
    profile = stand.add_profile('Shop')
    async with open_page(stand) as visitor:
        await visitor.press_row('warm_up', profile)
        [window_switch] = [element for element in visitor.user.find(ui.switch).elements if element.text == 'Show the browser']
        window_switch.set_value(True)
        visitor.press('Warm up')
        await wait_until(lambda: stand.launches, message='The warm-up has not begun')
    assert [launch['headless'] for launch in stand.launches] == [False]


async def test_missing_browser_is_downloaded_first(stand, monkeypatch: pytest.MonkeyPatch):
    """Первый прогрев на новом компьютере: ABS ещё качается, и профиль ждёт её, а не отказывает."""
    downloaded = asyncio.Event()
    monkeypatch.setattr(stand.state, 'is_download_needed', lambda _browser: not downloaded.is_set())
    monkeypatch.setattr(stand.state, 'ensure_browser', lambda _browser: downloaded.wait())
    profile = stand.add_profile('Shop')
    async with open_page(stand) as visitor:
        await visitor.press_row('warm_up', profile)
        visitor.press('Warm up')
        await wait_until(lambda: stand.state.waiting_profile_ids, message='Nothing waits for the browser')
        assert stand.service.queue == []
        downloaded.set()
        await wait_until(lambda: stand.visitors, message='The warm-up has not begun')


async def test_window_warns_of_missing_window(stand, monkeypatch: pytest.MonkeyPatch):
    """Там, где сайты заметят браузер без окна, он открывается с окном. Кто его выключил, видит предупреждение."""
    monkeypatch.setattr(ChromeSetup, 'is_headless_hidden', lambda *_: False)
    profile = stand.add_profile('Shop')
    async with open_page(stand) as visitor:
        await visitor.press_row('warm_up', profile)
        [window_switch] = [element for element in visitor.user.find(ui.switch).elements if element.text == 'Show the browser']
        assert window_switch.value
        await visitor.user.should_not_see(HEADLESS_TRACE_WARNING)
        window_switch.set_value(False)
        await visitor.user.should_see(HEADLESS_TRACE_WARNING)


@pytest.mark.parametrize(('title', 'text', 'error'), [
    ('Minutes', None, 'Write a number from 1 to 120.'),
    ('Sites', 'shop.example\nlocalhost', '"localhost" is not a public site. Write one like shop.example.'),
    ('Sites', 'shop.example\n' * 51, WARM_UP_LINES_ERROR),
    ('Searches', 'dog ' * 60, WARM_UP_LONG_ERROR),
])
async def test_window_names_wrong_field(stand, title: str, text: str | None, error: str):
    """Ошибка стоит у своего поля, прогрев не начался. Поправил: ошибка ушла, пустые строки не мешают."""
    profile = stand.add_profile('Shop')
    async with open_page(stand) as visitor:
        await visitor.press_row('warm_up', profile)
        control = visitor.find_field(title)
        control.set_value(text)
        visitor.press('Warm up')
        await visitor.user.should_see(error)
        assert (control.error, stand.service.queue) == (error, [])
        control.set_value(5 if title == 'Minutes' else ' shop.example \n\n')
        visitor.press('Warm up')
        await wait_until(lambda: stand.visitors, message='The warm-up has not begun')
    run = stand.service.run_by_profile[profile.profile_id]
    assert (run.plan.minutes, run.plan.sites, run.plan.searches) == {
        'Minutes': (5, [], []),
        'Sites': (10, ['shop.example'], []),
        'Searches': (10, [], ['shop.example']),
    }[title]


@pytest.mark.parametrize(('name', 'domain', 'is_warned'), [
    ('SID', '.google.com', True),
    ('NID', '.google.com', False),
    ('SID', '.shop.example', False),
])
async def test_window_warns_of_google_account(stand, name: str, domain: str, is_warned: bool):
    """Поиски и видео вошедшего профиля лягут в историю его аккаунта. Гость и чужая кука с тем же именем ни при чём."""
    profile = stand.add_profile('Shop')
    path = stand.manager.store.determine_browser_path(profile) / OLD_FILE
    write_cookies(path, [make_cookie(name, domain)])
    assert stand.manager.cookie_jar.is_signed_in(profile) is is_warned
    async with open_page(stand) as visitor:
        await visitor.press_row('warm_up', profile)
        if is_warned:
            await visitor.user.should_see(WARM_UP_LOGIN_TEXT)
        else:
            await asyncio.sleep(0.05)
            await visitor.user.should_not_see(WARM_UP_LOGIN_TEXT)


async def test_window_names_google_accounts(stand):
    """В пачке названы только те профили, где вход есть."""
    profiles = [stand.add_profile(name) for name in ('Shop', 'Mail', 'Ads')]
    for profile in profiles[:2]:
        write_cookies(stand.manager.store.determine_browser_path(profile) / OLD_FILE, [make_cookie('SID', '.google.com')])
    async with open_page(stand) as visitor:
        with visitor.user:
            visitor.page.open_warm_up([profile.profile_id for profile in profiles])
        await visitor.user.should_see(WARM_UP_LOGINS_TEXT.format(names='Shop, Mail'))


async def test_lost_proxy_is_told(stand):
    """Прокси профиля удалён из списка: окно открывается, а прогрев не начинается с чужим выходом и говорит почему."""
    profile = stand.add_profile('Shop', geo=BERLIN, proxy_id='gone')
    async with open_page(stand) as visitor:
        await visitor.press_row('warm_up', profile)
        await visitor.user.should_see('Warm up Shop')
        visitor.press('Warm up')
        await wait_until(lambda: stand.service.run_by_profile, message='Nothing has happened')
        await stand.service.wait(profile.profile_id)
        row = visitor.find_row(profile)
        assert (row['state_text'], row['place_text']) == ('Not warmed up', 'Deleted proxy')
        assert row['state_note'].startswith('This proxy was deleted. Pick another one')
    assert stand.launches == []


async def test_steady_exit_asks_nothing(stand, monkeypatch: pytest.MonkeyPatch):
    """Прокси проверен перед стартом, страна прежняя: вопроса нет."""
    check = AsyncMock(return_value=ProxyCheck(is_ok=True, geo=BERLIN))
    monkeypatch.setattr(GeoLocator, 'check_proxy', check)
    stand.geo = BERLIN
    profile = stand.add_profile('Shop', geo=BERLIN, proxy_id=stand.add_proxy('http://203.0.113.1:8080'))
    async with open_page(stand) as visitor:
        await visitor.press_row('warm_up', profile)
        visitor.press('Warm up')
        await wait_until(lambda: stand.visitors, message='The warm-up has not begun')
        await visitor.user.should_not_see('another country')
    check.assert_awaited_once()


async def test_silent_proxy_is_given_up(stand, monkeypatch: pytest.MonkeyPatch):
    """Прокси молчит полминуты: окно говорит, сколько проверено, и не держит остальных. Страну прогрев сверит в свой ход."""
    find_changes = WarmUpStarter.find_changes

    def find_soon(starter: WarmUpStarter, **options) -> Coroutine:
        starter.check_wait_s = 0.2

        return find_changes(starter, **options)

    async def check(_locator: GeoLocator, proxy: Proxy) -> ProxyCheck:
        await asyncio.sleep(60 if proxy.port == 8081 else 0)

        return ProxyCheck(is_ok=True, geo=BERLIN)

    monkeypatch.setattr(WarmUpStarter, 'find_changes', find_soon)
    monkeypatch.setattr(GeoLocator, 'check_proxy', check)
    profiles = [
        stand.add_profile(name, geo=BERLIN, proxy_id=stand.add_proxy(f'http://203.0.113.1:{port}'))
        for name, port in (('Shop', 8080), ('Mail', 8081))
    ]
    async with open_page(stand) as visitor:
        with visitor.user:
            visitor.page.open_warm_up([profile.profile_id for profile in profiles])
        visitor.press('Warm up')
        await visitor.user.should_see('Checking the proxies: 1 of 2')
        # Щелчок мимо окна отменил бы всё без слова, «Cancel» работает.
        [dialog] = [element for element in visitor.user.client.elements.values() if isinstance(element, ui.dialog) and element.value]
        assert 'persistent' in dialog.props
        await wait_until(lambda: len(stand.service.queue) == 2, message='The silent proxy holds the warm-ups')
        await visitor.user.should_not_see('another country')


async def test_profile_deleted_under_window(stand, toasts: list[str]):
    """Один из выбранных удалили, пока окно было открыто: он не мешает остальным, об ошибке не говорят."""
    gone, calm = stand.add_profile('Shop'), stand.add_profile('Mail')
    async with open_page(stand) as visitor:
        with visitor.user:
            visitor.page.open_warm_up([gone.profile_id, calm.profile_id])
        await stand.manager.delete_profile(gone.profile_id)
        visitor.press('Warm up')
        await wait_until(lambda: stand.visitors, message='The warm-up has not begun')
    assert (list(stand.service.run_by_profile), toasts) == ([calm.profile_id], [])


@pytest.mark.parametrize('content', [None, b'', b'not a database'])
def test_broken_cookies_mean_no_login(tmp_path, content: bytes | None):
    """Новый профиль и повреждённый файл: вход не найден, окно открывается."""
    manager = ProfileManager(tmp_path)
    profile = manager.store.save_profile(Profile(name='Shop'))
    if content is not None:
        path = manager.store.determine_browser_path(profile) / OLD_FILE
        path.parent.mkdir(parents=True)
        path.write_bytes(content)
    assert not manager.cookie_jar.is_signed_in(profile)


async def test_open_profile_is_closed_first(stand):
    """Браузер открыт у человека: окно предлагает закрыть его и потом спрашивает пожелания."""
    profile = stand.add_profile('Shop')
    await stand.manager.start(profile.profile_id)
    async with open_page(stand) as visitor:
        await visitor.press_row('warm_up', profile)
        await visitor.user.should_see(WARM_UP_OPEN_TEXT)
        visitor.press('Stop the browser')
        await visitor.user.should_see('Watch YouTube')
        assert not stand.manager.is_open(profile.profile_id)


@pytest.mark.parametrize('is_agreed', [True, False])
@pytest.mark.parametrize(('address', 'question'), [
    ('http://203.0.113.1:8080', 'Warm up Shop from another country?'),
    (None, 'Warm up Shop without a proxy?'),
])
async def test_another_exit_is_asked_first(stand, monkeypatch: pytest.MonkeyPatch, address: str | None, question: str, is_agreed: bool):
    """Сайты увидят профиль в другой стране или со своим IP человека: вопрос до старта, остальные не ждут ответа."""
    monkeypatch.setattr(GeoLocator, 'check_proxy', AsyncMock(return_value=ProxyCheck(is_ok=True, geo=PARIS)))
    stand.geo = PARIS
    risky = stand.add_profile('Shop', geo=BERLIN, proxy_id=stand.add_proxy(address) if address else None)
    calm = stand.add_profile('Mail')
    async with open_page(stand) as visitor:
        with visitor.user:
            visitor.page.open_warm_up([risky.profile_id, calm.profile_id])
        visitor.press('Warm up')
        await visitor.user.should_see(question)
        await wait_until(lambda: stand.visitors, message='Mail waits for the answer about Shop')
        assert list(stand.service.run_by_profile) == [calm.profile_id]
        visitor.press('Warm up' if is_agreed else 'Cancel')
        if is_agreed:
            await wait_until(lambda: len(stand.visitors) == 2, message='Shop has not begun')
        else:
            await asyncio.sleep(0.05)
        assert (risky.profile_id in stand.service.run_by_profile) is is_agreed


async def test_closed_window_starts_nothing(stand, monkeypatch: pytest.MonkeyPatch):
    """Передумал, пока проверяется прокси: прогрева и вопроса нет."""
    checking = asyncio.Event()

    async def check(_locator: GeoLocator, _proxy: object) -> ProxyCheck:
        checking.set()
        await asyncio.sleep(0.05)

        return ProxyCheck(is_ok=True, geo=PARIS)

    monkeypatch.setattr(GeoLocator, 'check_proxy', check)
    profile = stand.add_profile('Shop', geo=BERLIN, proxy_id=stand.add_proxy('http://203.0.113.1:8080'))
    async with open_page(stand) as visitor:
        await visitor.press_row('warm_up', profile)
        visitor.press('Warm up')
        await checking.wait()
        visitor.press('Cancel')
        await asyncio.sleep(0.1)
        await visitor.user.should_not_see('another country')
    assert (stand.service.queue, stand.launches) == ([], [])


async def test_refused_profiles_are_told(stand, toasts: list[str]):
    """Один из выбранных открыт у человека: он остаётся как есть, остальные греются, сказано почему."""
    busy, calm = stand.add_profile('Shop'), stand.add_profile('Mail')
    await stand.manager.start(busy.profile_id)
    async with open_page(stand) as visitor:
        with visitor.user:
            visitor.page.open_warm_up([busy.profile_id, calm.profile_id])
        visitor.press('Warm up')
        await wait_until(lambda: toasts, message='Nothing is told')
    assert toasts == ['1 of 2 did not start. Shop is open: close it before a warm-up.']
    assert list(stand.service.run_by_profile) == [calm.profile_id]


@pytest.mark.parametrize(('status', 'is_busy'), [
    (RunStatus.WAITING, True),
    (RunStatus.ASKING, True),
    (RunStatus.DONE, False),
])
async def test_task_of_ai_keeps_its_profile(stand, toasts: list[str], status: RunStatus, is_busy: bool):
    """Задаче AI профиль нужен и пока она ждёт очереди или ответа. Кончилась или идёт в другом профиле: прогрев можно."""
    profile, calm = stand.add_profile('Shop'), stand.add_profile('Mail')
    ai_run = AiRun(task_id='t1', profile_id=profile.profile_id, profile_name='Shop', model='m', status=status)
    ai_run.entries.append(RunEntry(kind=EntryKind.QUESTION, text='Which size?'))
    stand.state.ai.run_by_id[ai_run.run_id] = ai_run
    async with open_page(stand) as visitor:
        with visitor.user:
            visitor.page.open_warm_up([profile.profile_id, calm.profile_id])
        visitor.press('Warm up')
        await wait_until(lambda: len(stand.visitors) == 2 - is_busy, message='The warm-ups have not begun')
    assert (profile.profile_id in stand.service.run_by_profile) is not is_busy
    assert toasts == [f'1 of 2 did not start. {AI_WORKS_THERE_TEXT.format(profile="Shop")}.'] * is_busy


async def test_journal_follows_warm_up(stand):
    """Show открывает журнал: дела приходят сами, «Stop» кончает прогрев, следующий начинается с тех же пожеланий."""
    stand.deeds = DEEDS[:1]
    profile = stand.add_profile('Shop')
    run = stand.start(profile, sites=['shop.example'])
    await stand.wait_for(run, WarmUpStatus.WORKING)
    async with open_page(stand) as visitor:
        # Пункт меню во время прогрева ведёт туда же: второй прогрев начать нельзя.
        await visitor.press_row('warm_up', profile)
        await visitor.user.should_see('Warm-up of Shop')
        await visitor.user.should_see('Working, 0 of 1 min')
        await visitor.user.should_see('Searched how to cook salmon')
        run.deeds.append(DEEDS[2])
        await visitor.user.should_see('Skipped shop.example: asks for a captcha')
        run.deeds += [DEEDS[2].model_copy(update={'host': name, 'problem': 'no time left'}) for name in 'abcd']
        await visitor.user.should_see('Skipped a, b, c and 1 more: no time left')
        visitor.press('Stop')
        await visitor.user.should_see('Stopped. 1 search')
        assert run.status is WarmUpStatus.STOPPED
        visitor.press('Warm up again…')
        await visitor.user.should_see('Warm up Shop')
        assert [dialog.value for dialog in visitor.user.client.elements.values() if isinstance(dialog, ui.dialog)][-2:] == [False, True]
        assert (visitor.find_field('Minutes').value, visitor.find_field('Sites').value) == (1, 'shop.example')


@pytest.mark.parametrize(('status', 'counts', 'text'), [
    (WarmUpStatus.DONE, DEEDS, 'Done: 1 search, 1 site, 1 video, 2 new cookies'),
    (WarmUpStatus.FAILED, [], 'Not warmed up. The proxy does not answer (timeout). Check it or pick another one.'),
])
async def test_journal_of_ended(stand, status: WarmUpStatus, counts: list[Deed], text: str):
    """Журнал кончившегося: итог с новыми cookies или причина."""
    profile = stand.add_profile('Shop')
    run = stand.start(profile)
    await stand.finish(run)
    run.status, run.deeds, run.new_cookie_count = status, counts, 2
    run.reason = 'Proxy socks5://203.0.113.7:1080 does not work: timeout'
    async with open_page(stand) as visitor:
        await visitor.press_row('warm_up_journal', profile)
        await visitor.user.should_see(text)
        assert visitor.find_button('Warm up again…').visible


async def test_bar_tells_of_queue(stand):
    """Над таблицей видно, сколько готово и сколько осталось, в конце кто не прогрелся. Один профиль строки не даёт."""
    stand.deeds = DEEDS
    profiles = [stand.add_profile(name) for name in ('a', 'b', 'c')]
    async with open_page(stand) as visitor:
        bar = visitor.page.warm_up_bar
        assert not bar.box.visible
        runs = [stand.start(profile, parallel=2) for profile in profiles]
        for run in runs[:2]:
            await stand.wait_for(run, WarmUpStatus.WORKING)
            run.started_at -= timedelta(seconds=5)
        bar.refresh()
        # Второй круг на минуту начнётся, когда кончится первый: осталось почти две.
        assert (bar.label.text, bar.box.visible) == ('Warming up: 0 of 3 done, about 1 min left', True)
        assert (bar.stop_button.visible, bar.problems_button.visible, bar.close_button.visible) == (True, False, False)
        await stand.finish(runs[2])
        bar.refresh()
        assert (bar.label.text, bar.problems_button.visible) == ('3 profiles warmed up', False)
        runs[0].status, runs[1].status = WarmUpStatus.FAILED, WarmUpStatus.STOPPED
        bar.refresh()
        assert bar.label.text == '1 warmed up, 1 failed, 1 stopped'
        visitor.press('Show')
        assert (visitor.page.shown_filter, [row['name'] for row in visitor.page.table.rows]) == ('problems', ['a'])
        visitor.press('Close')
        assert not bar.box.visible


async def test_stop_all_empties_queue(stand):
    """«Stop all» закрывает браузеры, ждущие не открываются, строка уходит: человек сделал это сам."""
    runs = [stand.start(stand.add_profile(name), parallel=1) for name in 'abc']
    await stand.wait_for(runs[0], WarmUpStatus.WORKING)
    async with open_page(stand) as visitor:
        news = WarmUpNews(stand.state)
        visitor.press('Stop all')
        await wait_until(lambda: not stand.service.list_busy_runs(), message='The queue goes on')
        visitor.page.warm_up_bar.refresh()
        assert not visitor.page.warm_up_bar.box.visible
        assert news.take() is None
    assert [run.status for run in runs] == [WarmUpStatus.STOPPED] * 3
    assert len(stand.launches) == 1


@pytest.mark.parametrize(('names', 'error', 'title', 'text'), [
    (['Shop'], None, 'Shop is warmed up', '1 search, 1 site, 1 video'),
    (['Shop'], WarmUpError('Google asks for a captcha'), 'The warm-up of Shop ended early', 'Google asks for a captcha.'),
    (['Shop', 'Mail'], None, 'Warm-ups have ended', '2 profiles warmed up'),
])
async def test_end_is_told_once(stand, names: list[str], error: Exception | None, title: str, text: str):
    """Одно сообщение, когда кончились все, и только один раз. Щелчок по нему ведёт на страницу профилей."""
    stand.error = error
    old_run = stand.start(stand.add_profile('Old'))
    await stand.finish(old_run)
    news = WarmUpNews(stand.state)
    assert news.take() is None
    stand.ending.clear()
    runs = [stand.start(stand.add_profile(name)) for name in names]
    await stand.wait_for(runs[-1], WarmUpStatus.WORKING)
    assert news.take() is None
    await asyncio.gather(*map(stand.finish, runs))
    assert news.take() == RunNotice(title=title, text=text, tag='warm-up', run_id='', page='profiles')
    assert news.take() is None


async def test_message_opens_profiles(stand, toasts: list[str]):
    """Сообщение показывает любая страница, щелчок ведёт к профилям, а не к задачам AI."""
    shell = GuiShell(state=stand.state, api_port=8188, api_token=None)
    async with user_simulation(shell.render) as user:
        await user.open('/')
        await stand.finish(stand.start(stand.add_profile('Shop')))
        with user:
            shell._open_page('settings')
            shell._show_state()
            assert toasts == ['Shop is warmed up: 1 search, 1 site, 1 video']
            shell._open_notice(SimpleNamespace(args={'page': 'profiles', 'run_id': ''}))
        assert shell.panels.value == 'profiles'


@pytest.fixture
def offers(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """Предложения прогреть новый профиль."""
    shown: list[dict] = []
    monkeypatch.setattr(Toast, 'show_button', lambda **notice: shown.append(notice))

    return shown


async def create_profile(visitor: PageUser, name: str, is_started: bool = False) -> Profile:
    """Новый профиль через боковую форму."""
    editor = visitor.page.editor
    with visitor.user:
        editor.show(None)
        editor.form.name = name
        await editor._create(is_started=is_started)

    return visitor.page.store.find_profile(name)


async def test_new_profile_offers_warm_up(stand, offers: list[dict]):
    """Человек создал пустой профиль: сказано, что его можно прогреть, и кнопка открывает окно с ним."""
    async with open_page(stand) as visitor:
        await create_profile(visitor, 'Shop')
        [offer] = offers
        assert offer['text'] == 'Shop is new and empty. A warm-up gives it cookies and history.'
        assert offer['button_title'] == 'Warm up…'
        with visitor.user:
            offer['on_click']()
        await visitor.user.should_see('Warm up Shop')


async def test_clone_offers_warm_up(stand, offers: list[dict]):
    """Копия профиля тоже пустая: куки и историю она не берёт."""
    source = stand.add_profile('Shop')
    async with open_page(stand) as visitor:
        await visitor.press_row('clone', source)
    [offer] = offers
    assert offer['text'].startswith('Shop 2 is new and empty.')


async def test_started_profile_gets_no_offer(stand, monkeypatch: pytest.MonkeyPatch, offers: list[dict]):
    """«Create and start»: браузер уже открывается, греть нечего."""
    async with open_page(stand) as visitor:
        monkeypatch.setattr(visitor.page.starter.start_page, 'open_first_tab', AsyncMock())
        profile = await create_profile(visitor, 'Shop', is_started=True)
        assert stand.manager.is_running(profile.profile_id)
    assert offers == []


async def test_known_warm_up_is_not_offered(stand, offers: list[dict]):
    """Прогревал хоть раз, даже остановил: больше не предлагают, и после перезапуска приложения тоже."""
    await stand.service.stop(stand.start(stand.add_profile('Old')).profile_id)
    async with open_page(stand) as visitor:
        await create_profile(visitor, 'Shop')
    assert offers == []
    assert ProfileManager(stand.manager.store.data_path).store.settings.is_warm_up_known


async def test_deleted_profile_leaves_dead_offer(stand, offers: list[dict]):
    """Новый профиль уже удалили, а сообщение ещё на экране: кнопка ничего не открывает и не падает."""
    async with open_page(stand) as visitor:
        profile = await create_profile(visitor, 'Shop')
        await stand.manager.delete_profile(profile.profile_id)
        with visitor.user:
            offers[0]['on_click']()
        await visitor.user.should_not_see('Warm up Shop')


@pytest.mark.parametrize(('count', 'text', 'title'), [
    (1, 'Profile 1 is new and empty. A warm-up gives it cookies and history.', 'Warm up Profile 1'),
    (3, 'Created 3 profiles. They are empty, a warm-up gives them cookies and history.', 'Warm up 3 profiles'),
])
async def test_many_profiles_get_one_offer(stand, toasts: list[str], offers: list[dict], count: int, text: str, title: str):
    """Профили по списку прокси: одно сообщение на всех, оно же говорит, что они созданы. Кнопка ведёт к профилям."""
    for number in range(count):
        stand.add_proxy(f'http://203.0.113.{number + 1}:8080')
    shell = GuiShell(state=stand.state, api_port=8188, api_token=None)
    async with user_simulation(shell.render) as user:
        await user.open('/')
        with user:
            shell._open_page('proxies')
            shell.proxies_page.refresh()
            shell.proxies_page.table.selected = shell.proxies_page.table.rows
            shell.proxies_page._open_create_dialog()
        user.find(kind=ui.button, content=f'Create {count} profile').click()
        await wait_until(lambda: offers, message='No offer after the creation')
        assert [offer['text'] for offer in offers] == [text]
        assert (toasts, shell.panels.value) == ([], 'proxies')
        with user:
            offers[0]['on_click']()
        await user.should_see(title)
        assert shell.panels.value == 'profiles'


async def test_quit_names_warm_ups(stand, monkeypatch: pytest.MonkeyPatch):
    """Вопрос при выходе называет прогревы, выход сначала кончает их: очередь не открывает следующий профиль."""
    shell = GuiShell(state=stand.state, api_port=8188, api_token=None)
    monkeypatch.setattr('antidetect.gui.app.app', SimpleNamespace(shutdown=lambda: None))
    monkeypatch.setattr(shell, '_show_end', AsyncMock())
    runs = [stand.start(stand.add_profile(name), parallel=1) for name in ('Shop', 'Mail')]
    await stand.wait_for(runs[0], WarmUpStatus.WORKING)
    assert shell._generate_running_text() == '1 open browser will close. Quitting ends the warm-up of Shop, Mail.'
    await shell._end_app(pause_s=0.0)
    assert [run.status for run in runs] == [WarmUpStatus.STOPPED] * 2
    assert len(stand.launches) == 1
