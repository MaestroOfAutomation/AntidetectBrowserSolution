import os
import subprocess
import sys
from datetime import datetime, time, timedelta
from pathlib import Path

import pytest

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

    async def start(self: AiService, task: AiTask):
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

    async def start(self: AiService, task: AiTask):
        calls.append(task.task_id)
        if len(calls) == 2:
            service.is_closing = True
        if task.task_id == 'broken':
            raise RuntimeError('no way')

    monkeypatch.setattr(AiService, 'start', start)
    await planner.start_worker()
    assert sorted(calls) == ['broken', good.task_id]
