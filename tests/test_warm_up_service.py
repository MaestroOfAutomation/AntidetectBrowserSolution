import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock, Mock

import pytest
from loguru import logger
from patchright.async_api import Error as PlaywrightError
from pydantic import ValidationError

from antidetect.ai.service import AiService
from antidetect.ai.structures import AiRun, AiTask
from antidetect.constants import DELETED_PROFILE_TEXT, NEW_IP_WARM_UP_TEXT
from antidetect.cookie_jar import CookieJar
from antidetect.launcher import BrowserSession, ExitMovedError
from antidetect.manager import ProfileOpenElsewhereError, ProfileOpenError
from antidetect.store import ProfileNotFoundError
from antidetect.structures import HistoryEventKind, SiteCookie, utc_now
from antidetect.warm_up.service import NewExitError, ProfileBusyError
from antidetect.warm_up.structures import (
    Deed,
    DeedCounts,
    DeedKind,
    WarmUpPlan,
    WarmUpRequest,
    WarmUpRun,
    WarmUpStatus,
)
from antidetect.warm_up.visitor import WarmUpError
from tests.conftest import wait_until
from tests.warm_up_browser import BERLIN, PARIS, WarmPage, WarmUpStand, open_stand


@pytest.fixture
async def stand(tmp_path, monkeypatch):
    """Служба с подставными браузерами."""
    async with open_stand(tmp_path / 'data', monkeypatch) as stand:
        yield stand


def read_warm_ups(stand: WarmUpStand, run: WarmUpRun) -> list[tuple[DeedCounts, int]]:
    """Записи журнала о прогревах: числа дел и новых cookies."""
    return [
        (DeedCounts(event.search_count, event.site_count, event.video_count), event.cookie_count)
        for event in stand.manager.history.list_events(run.profile_id)
        if event.event is HistoryEventKind.WARMED_UP
    ]


async def test_warm_up_goes_whole_way(stand):
    """Очередь, браузер без звука, дела, журнал, закрытый браузер. Сохранённые вкладки профиля остались его вкладками."""
    stand.geo = BERLIN
    stand.cookies = [SiteCookie(name=name, value='x', domain='shop.example') for name in ('old', 'SID', 'PREF')]
    profile = stand.add_profile('Shop', tabs=['https://shop.example/'], proxy_id=stand.add_proxy('http://203.0.113.1:8080'))
    run = stand.start(profile)
    assert run.status is WarmUpStatus.WAITING
    assert stand.service.list_busy_runs() == [run]
    await stand.wait_for(run, WarmUpStatus.WORKING)
    assert (stand.launches[0]['muted'], stand.launches[0]['cdp']) == (True, False)
    # Менеджер сохраняет вкладки человека раз в тик, вкладка прогрева к ним не относится.
    await asyncio.sleep(0.05)
    assert await stand.finish(run) is run
    assert (run.status, run.reason, run.new_cookie_count) == (WarmUpStatus.DONE, '', 2)
    assert run.counts == DeedCounts(searches=1, sites=1, videos=1)
    assert read_warm_ups(stand, run) == [(run.counts, 2)]
    assert not stand.manager.is_open(profile.profile_id)
    assert stand.manager.store.reload_profile(profile.profile_id).tabs == ['https://shop.example/']
    assert stand.keys == [{'key': f'{profile.profile_id}-{profile.seed}', 'country_code': 'DE', 'languages': ['de-DE', 'de'], 'plan': run.plan}]
    assert (stand.service.list_busy_runs(), stand.manager.warm_up_stop_by_id) == ([], {})


async def test_warm_up_has_hand_of_profile(stand):
    """Рука та же, что у задач AI и скриптов этого профиля. Своего зерна запуску не дают: с ним мышь шла бы одной дорожкой."""
    profile = stand.add_profile('Shop')
    stand.ending.set()
    for _ in range(2):
        await stand.finish(stand.start(profile))
    assert [(options['setting'], options['seed']) for options in stand.inputs] == [(True, profile.seed)] * 2


async def test_queue_keeps_order_and_limit(stand):
    """Разом работают столько, сколько просили, следующий берёт место ушедшего."""
    runs = [stand.start(stand.add_profile(name), parallel=2) for name in 'abcd']
    await wait_until(lambda: len(stand.visitors) == 2, message='Two warm-ups have not begun')
    await asyncio.sleep(0.02)
    assert [run.status for run in runs] == [WarmUpStatus.WORKING] * 2 + [WarmUpStatus.WAITING] * 2
    assert stand.manager.sleep_guard.reasons == {'warm-up'}
    await stand.service.stop(runs[1].profile_id)
    await stand.wait_for(runs[2], WarmUpStatus.WORKING)
    assert runs[3].status is WarmUpStatus.WAITING
    await stand.finish(runs[3])
    names = [launch['name'] for launch in stand.launches]
    # Первые два запускаются разом, кто из них откроется раньше, решает система.
    assert (sorted(names[:2]), names[2:]) == (['a', 'b'], ['c', 'd'])
    assert not stand.manager.sleep_guard.reasons


async def test_stop_of_waiting_opens_nothing(stand):
    """Выход из приложения сначала опустошает очередь: ни один ждущий профиль не открывается."""
    runs = [stand.start(stand.add_profile(name), parallel=1) for name in 'abc']
    await stand.wait_for(runs[0], WarmUpStatus.WORKING)
    await stand.service.stop_all()
    assert [run.status for run in runs] == [WarmUpStatus.STOPPED] * 3
    assert [launch['name'] for launch in stand.launches] == ['a']
    # Дела сделаны, пока его не остановили: журнал их помнит. У тех, кто ждал, писать нечего.
    assert [len(read_warm_ups(stand, run)) for run in runs] == [1, 0, 0]


async def test_stop_before_first_step(stand):
    """«Stop» в тот же миг, что и запуск."""
    run = stand.start(stand.add_profile('Shop'))
    await stand.service.stop(run.profile_id)
    assert (run.status, stand.launches, stand.service.slots) == (WarmUpStatus.STOPPED, [], [])


async def test_stop_while_browser_opens(stand):
    """«Stop», пока браузер запускается: он не остаётся открытым."""
    stand.launching.clear()
    run = stand.start(stand.add_profile('Shop'))
    await wait_until(lambda: stand.launches, message='The browser does not start')
    await stand.service.stop(run.profile_id)
    assert run.status is WarmUpStatus.STOPPED
    assert not stand.manager.is_open(run.profile_id)


@pytest.mark.parametrize('is_done', [True, False])
async def test_warm_up_ends_with_its_browser(stand, monkeypatch, is_done: bool):
    """Браузер закрывается не сразу: «Stop» и второй щелчок ждут его, а конец виден, только когда профиль свободен."""
    run = stand.start(stand.add_profile('Shop'))
    await stand.wait_for(run, WarmUpStatus.WORKING)
    closing, stop, statuses = asyncio.Event(), stand.manager.stop, []

    async def stop_slowly(profile_id: str):
        closing.set()
        await asyncio.sleep(0.05)
        statuses.append(run.status)
        await stop(profile_id)

    monkeypatch.setattr(stand.manager, 'stop', stop_slowly)
    stops = []
    if is_done:
        stand.ending.set()
    else:
        stops.append(asyncio.create_task(stand.service.stop(run.profile_id)))
    await closing.wait()
    await asyncio.gather(*stops, stand.service.stop(run.profile_id))
    assert [*statuses, run.status] == [WarmUpStatus.WORKING, WarmUpStatus.DONE if is_done else WarmUpStatus.STOPPED]
    assert not stand.manager.is_open(run.profile_id)


@pytest.mark.parametrize('is_script', [False, True])
async def test_start_by_others_ends_warm_up(stand, is_script: bool):
    """Человек и скрипт важнее: их запуск ждёт конца прогрева и получает свой браузер, а не его."""
    profile = stand.add_profile('Shop')
    run = stand.start(profile)
    await stand.wait_for(run, WarmUpStatus.WORKING)
    warm_session = stand.manager.get_session(profile.profile_id)
    if is_script:
        opened = await stand.manager.open_session(profile_id=profile.profile_id, headless=False, restore_tabs=False)
        assert opened.is_new
    else:
        await stand.manager.start(profile.profile_id)
    assert (run.status, run.reason) == (WarmUpStatus.STOPPED, 'The profile was opened for other work')
    assert stand.manager.get_session(profile.profile_id) is not warm_session
    assert warm_session.closed.is_set()
    assert [launch['muted'] for launch in stand.launches] == [True, False]


async def test_task_of_ai_ends_warm_up(stand, monkeypatch):
    """Задача AI не берёт браузер прогрева себе, она запускает свой."""
    monkeypatch.setattr('antidetect.ai.service.attach_humanize', Mock())
    ai = AiService(stand.manager)
    ai.save_task(AiTask(task_id='t1', prompt='Log in'))
    profile = stand.add_profile('Shop')
    run = stand.start(profile)
    await stand.wait_for(run, WarmUpStatus.WORKING)
    ai_run = AiRun(task_id='t1', profile_id=profile.profile_id, profile_name='Shop', model='m')
    session = await ai._open_known_browser(run=ai_run, slot=Mock())
    assert run.status is WarmUpStatus.STOPPED
    assert (session.run_id, session.plan.muted) == (ai_run.run_id, False)


async def test_waiting_warm_up_lets_person_work(stand):
    """Человек открыл профиль, пока прогрев ждал очереди: его окно остаётся, прогрев говорит, почему не начался."""
    busy, waiting = stand.add_profile('a'), stand.add_profile('b')
    first_run, run = stand.start(busy, parallel=1), stand.start(waiting, parallel=1)
    await stand.wait_for(first_run, WarmUpStatus.WORKING)
    session = await stand.manager.start(waiting.profile_id)
    await stand.service.stop(busy.profile_id)
    await stand.service.wait(waiting.profile_id)
    assert (run.status, run.reason) == (WarmUpStatus.STOPPED, 'b is open: close it before a warm-up')
    assert stand.manager.get_session(waiting.profile_id) is session


async def test_refused_profile_has_no_warm_up(stand):
    """Занятый профиль: причина сразу, прежний прогрев не забыт."""
    profile = stand.add_profile('Shop')
    stand.manager.importing_ids.append(profile.profile_id)
    with pytest.raises(ProfileBusyError, match='Shop takes cookies or browsing history'):
        stand.start(profile)
    stand.manager.importing_ids.clear()
    stand.service.has_task = lambda profile_id: profile_id == profile.profile_id
    with pytest.raises(ProfileBusyError, match='Shop has a task of AI automation'):
        stand.start(profile)
    stand.service.has_task = None
    await stand.manager.start(profile.profile_id)
    with pytest.raises(ProfileOpenError, match='Shop is open'):
        stand.start(profile)
    await stand.manager.stop(profile.profile_id)
    run = stand.start(profile)
    with pytest.raises(ProfileBusyError, match='Shop is warming up already'):
        stand.start(profile)
    assert stand.service.run_by_profile == {profile.profile_id: run}
    with pytest.raises(ProfileNotFoundError):
        stand.service.start(profile_id='nobody', request=WarmUpRequest())


async def test_lost_proxy_is_refused(stand):
    """Сайты знают профиль с выходом в Берлине, прокси у него больше нет: свой IP только с согласия."""
    profile = stand.add_profile('Shop', geo=BERLIN)
    with pytest.raises(NewExitError, match='Shop has no proxy now, and sites know it from DE Berlin'):
        stand.start(profile)
    run = await stand.finish(stand.start(profile, allow_new_exit=True))
    assert run.status is WarmUpStatus.DONE


async def test_moved_exit_is_refused(stand):
    """Прокси вышел в другой стране: ни один сайт профиль не увидел, причина называет обе."""
    profile = stand.add_profile('Shop', geo=BERLIN, proxy_id='gone')
    stand.launch_error = ExitMovedError(known_geo=BERLIN, geo=PARIS)
    stand.manager.sticky.determine_proxy = Mock(return_value=(None, BERLIN))
    stand.manager.sticky.claim_steady_session = AsyncMock(side_effect=lambda saved: saved)
    run = await stand.finish(stand.start(profile))
    assert run.status is WarmUpStatus.FAILED
    assert run.reason == 'The exit of Shop is in FR Paris now, and sites know it from DE Berlin: check the proxy or allow a new exit'
    assert stand.launches[0]['known_geo'] == BERLIN


@pytest.mark.parametrize(('error', 'reason'), [
    (WarmUpError('Nothing opens: net::ERR_TUNNEL_CONNECTION_FAILED'), 'Nothing opens: net::ERR_TUNNEL_CONNECTION_FAILED'),
    (PlaywrightError('Page.goto: Timeout 30000ms exceeded.\nCall log:\n  - navigating'), 'Page.goto: Timeout 30000ms exceeded.'),
    (KeyError('player'), "'player'"),
])
async def test_broken_visit_fails_with_reason(stand, error: Exception, reason: str):
    """Причина в одной строке, браузер закрыт, место в очереди свободно."""
    stand.error = error
    run = await stand.finish(stand.start(stand.add_profile('Shop')))
    assert (run.status, run.reason) == (WarmUpStatus.FAILED, reason)
    assert not stand.manager.is_open(run.profile_id)
    assert stand.service.slots == []


async def test_failed_start_has_reason(stand):
    """Профиль открыт в другой программе."""
    stand.launch_error = ProfileOpenElsewhereError('Shop runs in another program: close it there first')
    run = await stand.finish(stand.start(stand.add_profile('Shop')))
    assert (run.status, run.reason) == (WarmUpStatus.FAILED, 'Shop runs in another program: close it there first')


async def test_warm_up_without_pages_fails(stand):
    """Ни одна страница не открылась: это не «сделано», и журналу писать не о чем."""
    stand.deeds = []
    run = await stand.finish(stand.start(stand.add_profile('Shop')))
    assert (run.status, run.reason) == (WarmUpStatus.FAILED, 'No page has opened')
    assert read_warm_ups(stand, run) == []


@pytest.mark.parametrize(('is_done', 'status', 'reason'), [
    (False, WarmUpStatus.STOPPED, 'Its browser was closed'),
    (True, WarmUpStatus.DONE, ''),
])
async def test_dead_driver_is_closed_browser(
    stand,
    monkeypatch: pytest.MonkeyPatch,
    is_done: bool,
    status: WarmUpStatus,
    reason: str,
):
    """Приложение живёт на uvloop, и запись в трубу закончившего драйвера бросает там RuntimeError вместо ошибки patchright."""
    run = stand.start(stand.add_profile('Shop'))
    await stand.wait_for(run, WarmUpStatus.WORKING)
    session = stand.manager.get_session(run.profile_id)
    WarmPage(session.context, url='https://mail.example/')
    error = RuntimeError('unable to perform operation on <WriteUnixTransport closed=True>; the handler is closed')
    monkeypatch.setattr(CookieJar, 'list_open', AsyncMock(side_effect=error))
    monkeypatch.setattr(WarmPage, 'close', AsyncMock(side_effect=error))
    if is_done:
        stand.ending.set()
    else:
        session.closed.set()
    await stand.service.wait(run.profile_id)
    assert (run.status, run.reason) == (status, reason)


@pytest.mark.parametrize('is_whole_window', [True, False])
async def test_closed_window_is_no_error(stand, is_whole_window: bool):
    """Человек закрыл окно или вкладку прогрева: он так и хотел, журнал ошибок чист."""
    errors: list[str] = []
    sink = logger.add(lambda message: errors.append(str(message)), level='WARNING')
    try:
        run = stand.start(stand.add_profile('Shop'))
        await stand.wait_for(run, WarmUpStatus.WORKING)
        session = stand.manager.get_session(run.profile_id)
        stand.error = PlaywrightError('Page.evaluate: Target page, context or browser has been closed')
        if is_whole_window:
            session.closed.set()
        else:
            WarmPage(session.context, url='https://mail.example/')
            await stand.visitors[0].pages[0].close()
            stand.ending.set()
        await stand.service.wait(run.profile_id)
    finally:
        logger.remove(sink)
    assert (run.status, run.reason) == (WarmUpStatus.STOPPED, 'Its browser was closed')
    assert errors == []
    assert stand.manager.is_open(run.profile_id) is not is_whole_window


@pytest.mark.parametrize('is_headless', [False, True])
async def test_tabs_of_person_keep_window(stand, is_headless: bool):
    """Человек открыл в окне прогрева свою вкладку: она остаётся и сохранена к прежним. Без окна человека там нет."""
    run = stand.start(stand.add_profile('Shop', tabs=['https://shop.example/']), headless=is_headless)
    await stand.wait_for(run, WarmUpStatus.WORKING)
    context = stand.manager.get_session(run.profile_id).context
    page = WarmPage(context, url='https://mail.example/')
    if not is_headless:
        await wait_until(
            lambda: stand.manager.store.get_profile(run.profile_id).tabs == ['https://shop.example/', 'https://mail.example/'],
            message='The tab of the person is not saved',
        )
    await stand.finish(run)
    assert run.status is WarmUpStatus.DONE
    assert context.pages == [page] or is_headless
    assert stand.manager.is_open(run.profile_id) is not is_headless


async def test_hung_page_ends_in_time(stand):
    """Страница повисла и не отвечает: прогрев кончается по своему времени с тем, что успел."""
    stand.service.spare_time_s = 0.1 - 60.0
    run = stand.start(stand.add_profile('Shop'))
    await stand.service.wait(run.profile_id)
    assert (run.status, run.reason) == (WarmUpStatus.DONE, '')


@pytest.mark.parametrize('silent_calls', [{1}, {2}])
@pytest.mark.parametrize('is_hung', [False, True])
async def test_uncounted_cookies_are_no_new_ones(stand, monkeypatch: pytest.MonkeyPatch, silent_calls: set[int], is_hung: bool):
    """Браузер не отдал cookies до прогрева или после: старые не выдаём за новые, сам прогрев удался."""
    stand.service.cookies_wait_s = 0.02
    calls: list[int] = []

    async def list_open(_jar: CookieJar, _session: BrowserSession) -> list[SiteCookie]:
        calls.append(len(calls) + 1)
        if calls[-1] not in silent_calls:
            return [SiteCookie(name='SID', value='x', domain='shop.example')]

        if is_hung:
            await asyncio.sleep(60)
        raise PlaywrightError('Target page, context or browser has been closed')

    monkeypatch.setattr(CookieJar, 'list_open', list_open)
    run = await stand.finish(stand.start(stand.add_profile('Shop')))
    assert (run.status, run.new_cookie_count, len(calls)) == (WarmUpStatus.DONE, 0, 2)


@pytest.mark.parametrize('is_on', [True, False])
async def test_new_ip_ends_warm_up(stand, monkeypatch: pytest.MonkeyPatch, is_on: bool):
    """Провайдер сменил IP. Человек велел останавливать страницы: прогрев на чужом IP не продолжается."""
    guards: list[dict] = []
    monkeypatch.setattr(stand.manager.sticky, 'guard_pages', lambda **options: guards.append(options))
    stand.manager.store.update_settings({'stops_pages_on_new_ip': is_on})
    run = stand.start(stand.add_profile('Shop'))
    await stand.wait_for(run, WarmUpStatus.WORKING)
    assert [guard['session'] for guard in guards] == [stand.session_by_profile[run.profile_id]] * is_on
    if is_on:
        guards[0]['on_stop']()
        await stand.service.wait(run.profile_id)
        assert (run.status, run.reason) == (WarmUpStatus.FAILED, NEW_IP_WARM_UP_TEXT)


@pytest.mark.parametrize(('minutes', 'parallel', 'passed_s', 'left_s'), [
    ([10], 3, 240, 360),
    # Двое греются, третий начнёт, когда кончит первый из них.
    ([10, 2, 5], 2, 60, 9 * 60),
    ([10, 10, 10], 1, 0, 30 * 60),
    # Время вышло, а браузер ещё закрывается.
    ([1], 3, 90, 0),
])
async def test_left_time_of_queue(stand, minutes: list[int], parallel: int, passed_s: int, left_s: int):
    """Сколько осталось до конца последнего прогрева очереди."""
    runs = [
        stand.start(stand.add_profile(f'Shop {number}'), minutes=count, parallel=parallel)
        for number, count in enumerate(minutes)
    ]
    await wait_until(lambda: len(stand.visitors) == min(parallel, len(runs)), message='The queue does not go')
    for run in runs[:parallel]:
        run.started_at = utc_now() - timedelta(seconds=passed_s)
    assert stand.service.calculate_left_s() == pytest.approx(left_s, abs=2)
    await stand.service.stop_all()
    assert stand.service.calculate_left_s() == 0


async def test_unsaved_mark_stops_no_warm_up(stand, monkeypatch: pytest.MonkeyPatch):
    """Диск полон, отметка о первом прогреве не записалась: сам прогрев идёт."""
    monkeypatch.setattr(stand.manager.store, 'update_settings', Mock(side_effect=OSError(28, 'No space left on device')))
    run = stand.start(stand.add_profile('Shop'))
    await stand.finish(run)
    assert run.status is WarmUpStatus.DONE


def test_left_wishes_share_line():
    """Свои сайты не поместились в минуты: одна строка о всех, а не полсотни. Сделанное стоит по одному со своим временем."""
    sites = [Deed(kind=DeedKind.SITE, text=name, host=name) for name in ('chefkoch.de', 'wetter.com')]
    dead = Deed(kind=DeedKind.SITE, text='dead.example', host='dead.example', problem='does not answer')
    left = [Deed(kind=DeedKind.SEARCH, text='camping with a dog', problem='no time left')]
    left += [Deed(kind=DeedKind.SITE, text=f'shop-{number}.example', problem='no time left') for number in range(5)]
    run = WarmUpRun(profile_id='p1', profile_name='Shop', plan=WarmUpPlan(), deeds=[*sites, dead, *left])
    assert run.list_lines() == [
        (sites[0].at, 'Read chefkoch.de', False),
        (sites[1].at, 'Read wetter.com', False),
        (dead.at, 'Skipped dead.example: does not answer', True),
        (left[0].at, 'Skipped camping with a dog, shop-0.example, shop-1.example and 3 more: no time left', True),
    ]
    assert [line.text for line in run.list_lines(start=8)] == ['Skipped shop-4.example: no time left']


@pytest.mark.parametrize(('text', 'site'), [
    ('shop.example', 'shop.example'),
    (' HTTPS://Shop.Example/sale?page=2#top ', 'shop.example'),
    ('http://shop.example:8443', 'shop.example'),
    ('www.shop.example/', 'www.shop.example'),
    ('bücher.example', 'xn--bcher-kva.example'),
])
def test_site_of_any_address(text: str, site: str):
    """Сайт пишут как угодно, прогрев берёт его имя."""
    assert WarmUpRequest(sites=[text]).plan.sites == [site]


@pytest.mark.parametrize('text', [
    'localhost', 'router', 'nas.local', '127.1', '0x7f.1', '192.168.0.1', '[::1]', 'ftp://shop.example', 'javascript:alert(1)', '',
])
def test_private_place_is_no_site(text: str):
    """Компьютер, домашняя сеть и не веб: прогрев туда не ходит."""
    with pytest.raises(ValidationError):
        WarmUpRequest(sites=[text])


async def test_deleted_profile_ends_warm_up(stand):
    """Профиль удалили во время прогрева: папка не возвращается."""
    run = stand.start(stand.add_profile('Shop'))
    await stand.wait_for(run, WarmUpStatus.WORKING)
    await stand.manager.delete_profile(run.profile_id)
    await stand.service.wait(run.profile_id)
    assert run.status is WarmUpStatus.STOPPED
    assert not (stand.manager.store.profiles_path / run.profile_id).exists()


async def test_deleted_profile_leaves_queue(stand):
    """Профиль удалили, пока прогрев ждал очереди: браузер не открывается, следующий идёт дальше."""
    runs = [stand.start(stand.add_profile(name), parallel=1) for name in 'abc']
    await stand.wait_for(runs[0], WarmUpStatus.WORKING)
    await stand.manager.delete_profile(runs[1].profile_id)
    await stand.service.stop(runs[0].profile_id)
    await stand.wait_for(runs[2], WarmUpStatus.WORKING)
    assert (runs[1].status, runs[1].reason) == (WarmUpStatus.STOPPED, DELETED_PROFILE_TEXT)
    assert [launch['name'] for launch in stand.launches] == ['a', 'c']
    assert not (stand.manager.store.profiles_path / runs[1].profile_id).exists()


async def test_profiles_of_one_exit_share_searches(stand):
    """Поисковик считает поиски на выходной IP, а не на профиль."""
    proxy_ids = [None, None, *(stand.add_proxy(f'http://203.0.113.{number}:8080') for number in (1, 2, 3))]
    # Два прокси выходят в Берлине с одного IP, у третьего выход не проверить.
    for number, (proxy_id, stand.geo) in enumerate(zip(proxy_ids, [None, None, BERLIN, BERLIN, None], strict=True)):
        await stand.finish(stand.start(stand.add_profile(f'Shop {number}', proxy_id=proxy_id)))
    gates = [visitor.gate for visitor in stand.visitors]
    assert [gates.index(gate) for gate in gates] == [0, 0, 2, 2, 4]
    assert [options['country_code'] for options in stand.keys] == [None, None, 'DE', 'DE', None]
