import os
import subprocess
import sys
from datetime import datetime, time, timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest

from antidetect.ai.constants import AI_DIR, TASK_FILE
from antidetect.ai.service import AiService, AiUnavailableError
from antidetect.ai.start_planner import StartPlanner
from antidetect.ai.structures import AiRun, AiTask, PlannedStart, RunStatus, StartPlan
from antidetect.manager import ProfileManager
from antidetect.structures import utc_now
from tests.conftest import needs_posix

EVERY_DAY = list(range(7))
NEXT_IN_BERLIN_SCRIPT = (
    'from datetime import UTC, datetime, time\n'
    'from antidetect.ai.structures import StartPlan\n'
    'plan = StartPlan(week_days=list(range(7)), clock_times=[time(9)])\n'
    'print(plan.find_next(datetime(2027, 3, 27, 12, tzinfo=UTC)).astimezone(UTC))\n'
)
# Вторник, 9 марта 2027, 12:00.
NOON = datetime(2027, 3, 9, 12)


@pytest.fixture
def service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AiService:
    """Задачи без браузеров: запуск только записывает, что его просили."""
    service = AiService(ProfileManager(tmp_path / 'data'))
    service.started = []
    service.refusal = ''

    async def start(self: AiService, task: AiTask, row_ids: list[str] | None, is_planned: bool):
        if service.refusal:
            raise AiUnavailableError(service.refusal)

        service.started.append(task.task_id)
        task.planned = PlannedStart(next_at=task.planned.next_at)

    monkeypatch.setattr(AiService, 'start', start)

    return service


def save_task(service: AiService, minutes_ago: float, **changes) -> AiTask:
    """Задача на каждый день, время которой пришло столько минут назад."""
    task = AiTask(**({'name': 'Check prices', 'prompt': 'Open shop.example', 'plan': StartPlan(week_days=EVERY_DAY)} | changes))
    service.save_form(task)
    saved = service.task_by_id[task.task_id]
    saved.planned.next_at = utc_now() - timedelta(minutes=minutes_ago)
    service.save_task(saved)

    return saved


@pytest.mark.parametrize(('week_days', 'clock_times', 'days', 'clock_time'), [
    (EVERY_DAY, [time(18, 30)], 0, time(18, 30)),
    (EVERY_DAY, [time(9)], 1, time(9)),
    (EVERY_DAY, [time(9), time(15), time(21)], 0, time(15)),
    ([1], [time(9)], 7, time(9)),
    ([1], [time(12)], 7, time(12)),
    ([0, 4], [time(9)], 3, time(9)),
])
def test_next_start(week_days: list[int], clock_times: list[time], days: int, clock_time: time):
    """Следующий запуск: первое время из списка после нынешнего, в тот же день недели только через неделю."""
    plan = StartPlan(week_days=week_days, clock_times=clock_times)
    next_at = plan.find_next(NOON.astimezone())
    assert next_at.astimezone().replace(tzinfo=None) == datetime.combine(NOON + timedelta(days=days), clock_time)


@pytest.mark.parametrize(('after', 'interval_min', 'hours', 'week_days', 'expected'), [
    (NOON, 30, None, EVERY_DAY, NOON + timedelta(minutes=30)),
    (NOON, 2 * 60, (time(9), time(21)), EVERY_DAY, datetime(2027, 3, 9, 14)),
    (NOON, 2 * 60, (time(9), time(13, 30)), EVERY_DAY, datetime(2027, 3, 10, 9)),
    (NOON, 2 * 60, (time(9), time(14)), EVERY_DAY, datetime(2027, 3, 9, 14)),
    (NOON, 2 * 60, (time(12, 40), time(21)), EVERY_DAY, datetime(2027, 3, 9, 12, 40)),
    (NOON, 30, None, [0, 4], datetime(2027, 3, 12)),
    (NOON, 36 * 60, None, [1], datetime(2027, 3, 16)),
    (NOON, 30, (time(22), time(6)), EVERY_DAY, datetime(2027, 3, 9, 22)),
    (datetime(2027, 3, 9, 23, 50), 30, (time(22), time(6)), EVERY_DAY, datetime(2027, 3, 10, 0, 20)),
    (datetime(2027, 3, 9, 5, 50), 30, (time(22), time(6)), EVERY_DAY, datetime(2027, 3, 9, 22)),
    # Отмечен вторник: ночь со вторника идёт до утра среды, а ночь с понедельника не его.
    (datetime(2027, 3, 9, 23, 50), 30, (time(22), time(6)), [1, 3], datetime(2027, 3, 10, 0, 20)),
    (datetime(2027, 3, 10, 5, 50), 30, (time(22), time(6)), [1, 3], datetime(2027, 3, 11, 22)),
    (datetime(2027, 3, 9, 2), 30, (time(22), time(6)), [1, 3], datetime(2027, 3, 9, 22)),
    (datetime(2027, 3, 8, 5), 30, (time(22), time(6)), [6], datetime(2027, 3, 8, 5, 30)),
])
def test_next_start_after_interval(
    after: datetime,
    interval_min: int,
    hours: tuple[time, time] | None,
    week_days: list[int],
    expected: datetime,
):
    """Через столько минут, а вне дней и часов расписания с начала ближайших. Часы бывают и через полночь."""
    plan = StartPlan(week_days=week_days, interval_min=interval_min)
    if hours:
        plan.first_time, plan.last_time = hours
    next_at = plan.find_next(after.astimezone())
    assert next_at.astimezone().replace(tzinfo=None) == expected


def test_delay_makes_each_interval_longer():
    """Каждые 30 минут и до 10 позже: между запусками от 30 до 40 минут, каждый раз по-разному."""
    plan = StartPlan(week_days=EVERY_DAY, interval_min=30, max_delay_min=10)
    gaps = [(plan.find_next(NOON.astimezone()) - NOON.astimezone()).total_seconds() for _ in range(200)]
    assert 30 * 60 <= min(gaps) < max(gaps) <= 40 * 60
    assert max(gaps) - min(gaps) > 60


def test_task_without_days_never_starts():
    """Без дней недели задача сама не запускается."""
    assert StartPlan(clock_times=[time(9)]).find_next(utc_now()) is None


def test_delay_stays_within_its_limit():
    """Случайная задержка не раньше времени и не больше заданной."""
    plan = StartPlan(week_days=EVERY_DAY, clock_times=[time(18)], max_delay_min=20)
    base_at = datetime.combine(NOON, time(18)).astimezone()
    delays = [(plan.find_next(NOON.astimezone()) - base_at).total_seconds() for _ in range(200)]
    assert 0 <= min(delays) < max(delays) <= 20 * 60
    assert max(delays) - min(delays) > 60


def test_delay_leaves_no_time_out():
    """Времена через полчаса и до двух часов позже: каждый запуск случается, до следующего времени и не в одну минуту."""
    clock_times = [time(9), time(9, 30), time(10)]
    plan = StartPlan(week_days=EVERY_DAY, clock_times=clock_times, max_delay_min=120)
    moment = NOON.astimezone()
    starts = []
    for _ in range(300):
        moment = plan.find_next(moment)
        starts.append(moment.astimezone().replace(tzinfo=None))
    for index, start in enumerate(starts):
        planned_at = datetime.combine(NOON + timedelta(days=1 + index // 3), clock_times[index % 3])
        assert planned_at <= start < planned_at + timedelta(minutes=120 if index % 3 == 2 else 30)
    assert len({start.minute for start in starts[::3]}) > 10


@needs_posix
def test_local_clock_counts():
    """Ночью часы перевели на час вперёд, а запуск всё равно в девять по часам."""
    printed = subprocess.run(
        [sys.executable, '-c', NEXT_IN_BERLIN_SCRIPT],
        env=os.environ | {'TZ': 'Europe/Berlin'},
        capture_output=True,
        text=True,
        check=True,
    )
    assert printed.stdout.strip() == '2027-03-28 07:00:00+00:00'


async def test_due_task_starts_once(service: AiService):
    """Время пришло: задача запускается один раз, следующий запуск уже назначен и записан."""
    task = save_task(service, minutes_ago=1)
    later = save_task(service, minutes_ago=-60)
    planner = StartPlanner(service)
    await planner.start_due()
    await planner.start_due()
    assert service.started == [task.task_id]
    assert service.task_by_id[later.task_id].planned == later.planned
    planned = AiService(service.manager).task_by_id[task.task_id].planned
    assert planned.next_at > utc_now()
    assert (planned.missed_at, planned.problem) == (None, '')


async def test_two_apps_start_task_once(service: AiService):
    """Два приложения с одной папкой данных: задачу запускает одно, второе узнаёт с диска, что её время ушло дальше."""
    task = save_task(service, minutes_ago=1)
    other = AiService(ProfileManager(service.manager.store.data_path))
    other.started = []
    other.refusal = ''
    await StartPlanner(service).start_due()
    await StartPlanner(other).start_due()
    assert (service.started, other.started) == ([task.task_id], [])
    assert other.task_by_id[task.task_id].planned == service.task_by_id[task.task_id].planned


async def test_plan_changed_in_other_app(service: AiService):
    """Расписание выключили в окне другого приложения: старое время из памяти не срабатывает и не возвращается на диск."""
    task = save_task(service, minutes_ago=1)
    other = AiService(ProfileManager(service.manager.store.data_path))
    other.save_form(other.task_by_id[task.task_id].model_copy(update={'plan': StartPlan()}))
    planner = StartPlanner(service)
    await planner.start_due()
    await planner.start_due()
    assert service.started == []
    assert not AiService(service.manager).task_by_id[task.task_id].plan.week_days


async def test_text_changed_in_other_app(service: AiService):
    """В другом приложении задаче дали новый текст, а запускает её это: новый текст и идёт в дело, и остаётся на диске."""
    task = save_task(service, minutes_ago=1)
    other = AiService(ProfileManager(service.manager.store.data_path))
    other.save_form(other.task_by_id[task.task_id].model_copy(update={'prompt': 'Open new.example'}))
    await StartPlanner(service).start_due()
    assert service.started == [task.task_id]
    assert service.task_by_id[task.task_id].prompt == 'Open new.example'
    assert AiService(service.manager).task_by_id[task.task_id].prompt == 'Open new.example'


async def test_task_deleted_in_other_app(service: AiService):
    """Задачу удалили в другом приложении: по старому расписанию она не запускается и на диск не возвращается."""
    task = save_task(service, minutes_ago=1)
    other = AiService(ProfileManager(service.manager.store.data_path))
    await other.delete_task(task.task_id)
    await StartPlanner(service).start_due()
    assert service.started == []
    assert not AiService(service.manager).task_by_id


@pytest.mark.parametrize('is_locked', [True, False])
async def test_task_file_locked_for_moment(service: AiService, monkeypatch: pytest.MonkeyPatch, is_locked: bool):
    """Файл задачи держит антивирус или он битый: это не удаление, задача запускается, и расписание живёт дальше."""
    task = save_task(service, minutes_ago=1)
    if is_locked:
        monkeypatch.setattr(Path, 'read_bytes', Mock(side_effect=PermissionError(13, 'Permission denied')))
    else:
        (service.manager.store.data_path / AI_DIR / task.task_id / TASK_FILE).write_text('{')
    await StartPlanner(service).start_due()
    assert service.started == [task.task_id]
    assert task.planned.next_at > utc_now()


async def test_task_missed_by_hours_waits(service: AiService):
    """Приложение было закрыто: задача не запускается сама посреди дня, а ждёт человека."""
    task = save_task(service, minutes_ago=200)
    due_at = task.planned.next_at
    planner = StartPlanner(service)
    await planner.start_due()
    assert service.started == []
    assert planner.list_missed() == [task]
    assert (task.planned.missed_at, task.planned.problem) == (due_at, 'ABS was closed or the computer slept')
    assert await planner.start_missed([task]) == []
    assert (service.started, planner.list_missed()) == ([task.task_id], [])
    assert task.planned.next_at > utc_now()


async def test_task_that_cannot_start_says_why(service: AiService):
    """Запуск не удался: причина видна, а в следующий раз задача пробует снова."""
    task = save_task(service, minutes_ago=1)
    service.refusal = 'the list emails has 0 fitting lines for 1 runs'
    planner = StartPlanner(service)
    await planner.start_due()
    assert task.planned.problem == service.refusal
    assert task.planned.next_at > utc_now()
    assert await planner.start_missed([task]) == [f'Check prices: {service.refusal}']
    assert planner.list_missed() == [task]
    planner.forget_missed([task])
    assert planner.list_missed() == []


async def test_task_does_not_start_over_itself(service: AiService, monkeypatch: pytest.MonkeyPatch):
    """Прогоны прошлого запуска ещё идут или ждут ответа: второй запуск поверх них не начинается."""
    task = save_task(service, minutes_ago=1)
    run = AiRun(task_id=task.task_id, profile_id='p1', profile_name='ann', model='m', status=RunStatus.ASKING)
    service.run_by_id[run.run_id] = run
    monkeypatch.setattr(AiService, 'is_busy', lambda self, run: True)
    await StartPlanner(service).start_due()
    assert service.started == []
    assert task.planned.problem == 'the runs of its last start still work'


def make_interval(**changes) -> StartPlan:
    """Каждые полчаса, круглые сутки."""
    return StartPlan(**({'week_days': EVERY_DAY, 'interval_min': 30} | changes))


async def test_interval_does_not_drift(service: AiService):
    """Следующий запуск считается от назначенного времени: опоздания на секунды не складываются."""
    task = save_task(service, minutes_ago=0.05, plan=make_interval())
    due_at = task.planned.next_at
    await StartPlanner(service).start_due()
    assert service.started == [task.task_id]
    assert service.task_by_id[task.task_id].planned == PlannedStart(next_at=due_at + timedelta(minutes=30))


async def test_interval_after_closed_app(service: AiService):
    """Приложение было закрыто всю ночь: задача запускается один раз и сразу, пропущенные запуски не копятся и не жалуются."""
    task = save_task(service, minutes_ago=600, plan=make_interval())
    planner = StartPlanner(service)
    await planner.start_due()
    await planner.start_due()
    assert service.started == [task.task_id]
    assert planner.list_missed() == []
    left = task.planned.next_at - utc_now()
    assert timedelta(minutes=29) < left <= timedelta(minutes=30)


async def test_interval_waits_for_its_hours(service: AiService):
    """Приложение открыли, когда часы расписания уже прошли: задача молча ждёт следующих."""
    now = utc_now().astimezone()
    hours = {'first_time': (now + timedelta(hours=2)).time(), 'last_time': (now + timedelta(hours=3)).time()}
    task = save_task(service, minutes_ago=600, plan=make_interval(**hours))
    planner = StartPlanner(service)
    await planner.start_due()
    assert (service.started, planner.list_missed()) == ([], [])
    assert timedelta(minutes=119) < task.planned.next_at - utc_now() <= timedelta(minutes=120)


async def test_interval_shorter_than_runs(service: AiService, monkeypatch: pytest.MonkeyPatch):
    """Прогоны идут дольше перерыва: запуск пропускается без жалобы, следующий назначен."""
    task = save_task(service, minutes_ago=1, plan=make_interval())
    run = AiRun(task_id=task.task_id, profile_id='p1', profile_name='ann', model='m', status=RunStatus.RUNNING)
    service.run_by_id[run.run_id] = run
    monkeypatch.setattr(AiService, 'is_busy', lambda self, run: True)
    planner = StartPlanner(service)
    await planner.start_due()
    assert (service.started, planner.list_missed()) == ([], [])
    assert task.planned.next_at > utc_now()


async def test_same_trouble_is_told_once(service: AiService):
    """Список кончился, а задача пробует каждые полчаса: беда названа один раз, другая заново, после удачи её нет."""
    task = save_task(service, minutes_ago=1, plan=make_interval())
    planner = StartPlanner(service)
    missed_ats = []
    for minutes_ago, problem in ((4, 'no lines'), (3, 'no lines'), (2, 'no proxy'), (1, '')):
        service.refusal = problem
        task.planned.next_at = utc_now() - timedelta(minutes=minutes_ago)
        service.save_task(task)
        await planner.start_due()
        assert task.planned.problem == problem
        missed_ats.append(task.planned.missed_at)
    assert missed_ats[0] == missed_ats[1] < missed_ats[2]
    assert missed_ats[3] is None


def test_form_keeps_next_start(service: AiService):
    """Открытая форма сохраняет себя со старым временем: назначенный запуск от этого не меняется, а новое расписание считает его заново."""
    task = save_task(service, minutes_ago=-60)
    form_task = task.model_copy(update={'notes': '', 'name': 'Prices'}, deep=True)
    form_task.planned.next_at = utc_now() - timedelta(days=1)
    service.save_form(form_task)
    assert service.task_by_id[task.task_id].planned == task.planned
    form_task.plan = StartPlan()
    service.save_form(form_task)
    assert service.task_by_id[task.task_id].planned.next_at is None


async def test_broken_start_lets_others_start(service: AiService, monkeypatch: pytest.MonkeyPatch):
    """Неизвестная ошибка одной задачи: она не повторяется каждые пять секунд, другая задача запускается."""
    planner = StartPlanner(service)
    planner.check_interval_s = 0.0
    save_task(service, minutes_ago=1, task_id='broken')
    good = save_task(service, minutes_ago=1, task_id='good')
    calls = []

    async def start(self: AiService, task: AiTask, row_ids: list[str] | None, is_planned: bool):
        calls.append(task.task_id)
        if len(calls) == 2:
            service.is_closing = True
        if task.task_id == 'broken':
            raise RuntimeError('no way')

    monkeypatch.setattr(AiService, 'start', start)
    await planner.start_worker()
    assert sorted(calls) == ['broken', good.task_id]
