"""Прогрев по расписанию: когда начинается, что с пропущенным, кто в каком расписании."""
from datetime import time, timedelta
from unittest.mock import Mock

import pytest

from antidetect.ai.structures import StartPlan
from antidetect.browser import BrowserUnavailableError
from antidetect.structures import utc_now
from antidetect.warm_up.planner import WarmUpPlanner
from antidetect.warm_up.structures import WarmUpRequest, WarmUpStatus
from tests.warm_up_browser import WarmUpStand, open_stand

DAILY = StartPlan(week_days=list(range(7)), clock_times=[time(9)])


@pytest.fixture
async def stand(tmp_path, monkeypatch):
    """Служба с подставными браузерами."""
    async with open_stand(tmp_path / 'data', monkeypatch) as stand:
        yield stand


def make_due(planner: WarmUpPlanner, late: timedelta = timedelta(seconds=1)):
    """Время первого расписания пришло столько назад."""
    planner.schedules[0].next_at = utc_now() - late
    planner._save()


async def test_time_starts_queue(stand: WarmUpStand):
    """Пришло время: профили встали в очередь с пожеланиями расписания, а не открылись все сразу, следующий раз уже назначен."""
    profiles = [stand.add_profile(f'Shop {index}') for index in range(3)]
    planner = WarmUpPlanner(stand.service)
    schedule = planner.add(
        profile_ids=[profile.profile_id for profile in profiles],
        plan=DAILY,
        request=WarmUpRequest(minutes=5, parallel=1),
    )
    assert schedule.next_at > utc_now()
    planner.start_due()
    assert not stand.service.queue
    make_due(planner)
    planner.start_due()
    assert {run.profile_name for run in stand.service.queue} == {'Shop 0', 'Shop 1', 'Shop 2'}
    assert {run.plan.minutes for run in stand.service.queue} == {5}
    await stand.wait_for(stand.service.queue[0], WarmUpStatus.WORKING)
    assert len(stand.launches) == 1
    assert planner.schedules[0].next_at > utc_now()
    planner.start_due()
    assert len(stand.service.queue) == 3
    assert not planner.list_missed()


async def test_late_start_waits_for_person(stand: WarmUpStand):
    """Компьютер спал: сам прогрев не начинается, человек читает почему и начинает его или пропускает."""
    profile = stand.add_profile('Shop')
    planner = WarmUpPlanner(stand.service)
    planner.add(profile_ids=[profile.profile_id], plan=DAILY, request=WarmUpRequest())
    make_due(planner, late=timedelta(hours=2))
    planner.start_due()
    assert not stand.service.queue
    [missed] = planner.list_missed()
    assert (missed.missed_ids, missed.problem) == ([profile.profile_id], 'ABS was closed or the computer slept')
    assert planner.start_missed() == []
    assert not planner.list_missed()
    await stand.wait_for(stand.service.queue[0], WarmUpStatus.WORKING)


async def test_open_profile_is_left_alone(stand: WarmUpStand):
    """В профиле работает человек: его не закрывают и не жалуются, остальные греются."""
    busy, free = stand.add_profile('Busy'), stand.add_profile('Free')
    await stand.manager.start(busy.profile_id)
    planner = WarmUpPlanner(stand.service)
    planner.add(profile_ids=[busy.profile_id, free.profile_id, 'gone1234'], plan=DAILY, request=WarmUpRequest())
    make_due(planner)
    planner.start_due()
    assert [run.profile_name for run in stand.service.queue] == ['Free']
    assert not planner.list_missed()
    assert stand.manager.is_running(busy.profile_id)


async def test_lost_proxy_is_told(stand: WarmUpStand, monkeypatch: pytest.MonkeyPatch):
    """Браузера больше нет: пропущенными названы только те, кто не начал."""
    profile = stand.add_profile('Shop')
    planner = WarmUpPlanner(stand.service)
    planner.add(profile_ids=[profile.profile_id], plan=DAILY, request=WarmUpRequest())
    make_due(planner)
    monkeypatch.setattr('antidetect.warm_up.service.ChromeSetup.check_browser', lambda *_: 'Chrome is not installed')
    planner.start_due()
    [missed] = planner.list_missed()
    assert missed.problem == 'Chrome is not installed'
    planner.forget_missed()
    assert not planner.list_missed()


@pytest.mark.parametrize('is_whole', [True, False])
async def test_broken_schedules_are_kept(stand: WarmUpStand, is_whole: bool):
    """Файл не читается целиком или одной записью: его копия остаётся, о ней скажет окно, годные расписания живут дальше."""
    first, second = stand.add_profile('First'), stand.add_profile('Second')
    planner = WarmUpPlanner(stand.service)
    for profile in (first, second):
        planner.add(profile_ids=[profile.profile_id], plan=DAILY, request=WarmUpRequest())
    text = '[{' if is_whole else planner.path.read_text().replace('"minutes": 10', '"minutes": "ten"', 1)
    planner.path.write_text(text)
    planner.add(profile_ids=[stand.add_profile('Third').profile_id], plan=DAILY, request=WarmUpRequest())
    names = [stand.manager.store.get_profile(schedule.profile_ids[0]).name for schedule in planner.schedules]
    assert names == (['Third'] if is_whole else ['Second', 'Third'])
    [kept] = stand.manager.store.data_path.glob('warm-up-schedules.json.broken-*')
    assert kept.read_text() == text
    assert stand.manager.store.broken_paths == {kept}


async def test_missed_stays_while_problem_stays(stand: WarmUpStand, monkeypatch: pytest.MonkeyPatch):
    """«Start now», а причина прежняя: полоса над профилями не пропадает, пока прогрев не начнётся."""
    profile = stand.add_profile('Shop')
    planner = WarmUpPlanner(stand.service)
    planner.add(profile_ids=[profile.profile_id], plan=DAILY, request=WarmUpRequest())
    make_due(planner, late=timedelta(hours=3))
    planner.start_due()
    with monkeypatch.context() as patch:
        patch.setattr(stand.service, 'start', Mock(side_effect=BrowserUnavailableError('Google Chrome is not installed')))
        assert planner.start_missed() == ['Google Chrome is not installed']
        [missed] = planner.list_missed()
        assert (missed.missed_ids, missed.problem) == ([profile.profile_id], 'Google Chrome is not installed')
    assert planner.start_missed() == []
    assert not planner.list_missed()
    assert [run.profile_id for run in stand.service.queue] == [profile.profile_id]


async def test_profile_has_one_schedule(stand: WarmUpStand):
    """Новое расписание забирает профиль из прежнего, пустое исчезает. Другое приложение видит то же самое."""
    first, second = stand.add_profile('First'), stand.add_profile('Second')
    planner = WarmUpPlanner(stand.service)
    planner.add(profile_ids=[first.profile_id, second.profile_id], plan=DAILY, request=WarmUpRequest())
    planner.add(profile_ids=[first.profile_id], plan=DAILY, request=WarmUpRequest(minutes=30))
    other = WarmUpPlanner(stand.service)
    other.load()
    assert [schedule.profile_ids for schedule in other.schedules] == [[second.profile_id], [first.profile_id]]
    assert other.find(first.profile_id).request.minutes == 30
    planner.remove([first.profile_id, second.profile_id])
    other.load()
    assert other.schedules == []
    assert other.find(first.profile_id) is None
