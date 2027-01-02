from datetime import datetime, time, timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest
from nicegui import ui
from nicegui.testing import user_simulation

from antidetect.ai.catalog import ModelCatalog
from antidetect.ai.service import AiService, AiUnavailableError
from antidetect.ai.structures import (
    AiRun,
    AiTask,
    ModelInfo,
    PlannedStart,
    RunStatus,
    StartPlan,
    Verdict,
)
from antidetect.gui.constants import PLAN_HOURS_PROBLEM, PLAN_TIMES_PROBLEM
from antidetect.gui.formatter import Formatter
from antidetect.gui.state import GuiState
from antidetect.gui.tasks import TasksPage
from antidetect.manager import ProfileManager
from antidetect.structures import AiSource, Profile

NOON = datetime(2027, 3, 9, 12).astimezone()


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> GuiState:
    """Полдень вторника, один профиль и подключённый ИИ."""
    async def fetch(self: ModelCatalog, url: str, key: str) -> list[ModelInfo]:
        return [ModelInfo('cheap', 'Cheap', task_cost_usd=0.001, can_see=True, is_private=True)]

    monkeypatch.setattr(ModelCatalog, 'fetch', fetch)
    for module in ('ai.service', 'ai.start_planner', 'gui.formatter', 'gui.plan_fields'):
        monkeypatch.setattr(f'antidetect.{module}.utc_now', lambda: NOON)
    state = GuiState(ProfileManager(tmp_path / 'data'))
    state.manager.store.save_profile(Profile(profile_id='p1', name='ann'))
    state.ai.save_source(AiSource(source_id='s1', name='AI', url='http://ai.example/v1', key='k', model='cheap'))

    return state


def save_task(state: GuiState, **changes) -> AiTask:
    """Задача в одном профиле."""
    fields = {'name': 'Check prices', 'prompt': 'Open shop.example', 'source_id': 's1', 'model': 'cheap', 'profile_ids': ['p1']}
    task = AiTask(**(fields | changes))
    state.ai.save_task(task)

    return task


def save_run(state: GuiState, task: AiTask):
    """Удачный прогон задачи."""
    state.ai._save_run(AiRun(
        task_id=task.task_id,
        batch_id=task.task_id,
        profile_id='p1',
        profile_name='ann',
        model='cheap',
        status=RunStatus.DONE,
        verdict=Verdict.SUCCESS,
    ))


@pytest.mark.parametrize(('shift', 'text'), [
    (timedelta(hours=6, minutes=30), 'today at 18:30'),
    (timedelta(hours=21), 'tomorrow at 09:00'),
    (timedelta(hours=-27), 'yesterday at 09:00'),
    (timedelta(days=6), 'Mon at 12:00'),
    (timedelta(days=7), '16 Mar at 12:00'),
    (timedelta(days=-3), '6 Mar at 12:00'),
])
def test_moment_in_words(state: GuiState, shift: timedelta, text: str):
    """Ближние дни словами, неделя вперёд днём недели, дальше числом."""
    assert Formatter.at(NOON + shift) == text


async def test_schedule_in_form(state: GuiState):
    """Расписание выбрано в форме: сразу видно, когда запуск, он записан без Start и стоит в списке слева."""
    task = save_task(state)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(task)
        plan = page.form.plan
        assert (plan.fields_box.visible, plan.next_label.text) == (False, '')
        plan.plan_switch.set_value(True)
        assert plan.next_label.text == 'Next start: tomorrow at 09:00. ABS has to be open then.'
        plan.time_input.set_value('18.30, 9:00')
        plan.delay_input.set_value(20)
        with user:
            plan._show_times()
        assert plan.time_input.value == '09:00, 18:30'
        assert plan.next_label.text == 'Next start: today at 18:30 or up to 20 min later. ABS has to be open then.'
        with user:
            page._refresh()
        saved = state.ai.task_by_id[task.task_id]
        assert saved.plan == StartPlan(week_days=list(range(7)), clock_times=[time(9), time(18, 30)], max_delay_min=20)
        with user:
            page.open_list()
        [row] = page.task_list.table.rows
        assert (row['next'][:12], row['plan']) == ('Today at 18:', 'Every day at 09:00, 18:30')


async def test_chosen_days(state: GuiState):
    """Выбор дней: сначала будни, без единого дня форма просит день, а задача сама не идёт."""
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(save_task(state, plan=StartPlan(week_days=[2])))
            page.form.plan._toggle()
        plan = page.form.plan
        assert plan.days_box.visible
        assert [day.value for day in plan.days_box.default_slot.children] == [index == 2 for index in range(7)]
        user.find(kind=ui.checkbox, content='Wed').click()
        assert (plan.task.plan.week_days, plan.next_label.text) == ([], 'Choose a day.')
        assert plan.time_input.visible
        user.find(kind=ui.checkbox, content='Mon').click()
        user.find(kind=ui.checkbox, content='Sat').click()
        assert (plan.task.plan.week_days, plan.next_label.text[:27]) == ([0, 5], 'Next start: Sat at 09:00. A')


async def test_interval_in_form(state: GuiState):
    """Каждые N минут: число, дни и часы видны и записаны, следующий запуск в форме тот же, что в списке."""
    task = save_task(state)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(task)
        plan = page.form.plan
        assert not plan.fields_box.visible
        plan.plan_switch.set_value(True)
        user.find(kind=ui.select, content='Every day').click()
        user.find('Every N minutes').click()
        assert (plan.interval_input.value, plan.interval_input.props['suffix'], plan.time_input.visible) == (30, 'min', False)
        assert all(day.value for day in plan.days_box.default_slot.children)
        assert plan.next_label.text == 'Next start: today at 12:30. ABS has to be open then.'
        plan.interval_input.set_value(45)
        plan.delay_input.set_value(10)
        plan.hours_input.set_value('9.00 - 24:00')
        with user:
            plan._show_hours()
        assert plan.hours_input.value == '09:00–23:59'
        assert plan.next_label.text == 'Next start: today at 12:45 or up to 10 min later. ABS has to be open then.'
        user.find(kind=ui.checkbox, content='Sun').click()
        with user:
            page._refresh()
        saved = state.ai.task_by_id[task.task_id]
        hours = {'first_time': time(9), 'last_time': time(23, 59)}
        assert saved.plan == StartPlan(week_days=list(range(6)), interval_min=45, max_delay_min=10, **hours)
        moment = Formatter.at(saved.planned.next_at)
        assert plan.next_label.text == f'Next start: {moment}. ABS has to be open then.'
        with user:
            page.open_list()
        assert page.task_list.table.rows[0]['next'] == Formatter.upper_start(moment)


async def test_interval_becomes_hours_and_ends(state: GuiState):
    """Минуты сменили на часы, потом на каждый день: от прежнего выбора ничего не остаётся."""
    task = save_task(state, plan=StartPlan(week_days=[0], interval_min=90))
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(task)
        plan = page.form.plan
        assert (plan.choice, plan.interval_input.value) == ('minutes', 90)
        with user:
            plan._toggle()
        user.find(kind=ui.select, content='Every N minutes').click()
        user.find('Every N hours').click()
        assert (plan.interval_input.value, plan.interval_input.props['suffix']) == (2, 'h')
        plan.interval_input.set_value(3)
        assert plan.task.plan == StartPlan(week_days=list(range(7)), interval_min=180)
        user.find(kind=ui.select, content='Every N hours').click()
        user.find('Every day').click()
        assert plan.task.plan == StartPlan(week_days=list(range(7)))
        assert (plan.time_input.visible, plan.interval_input.visible, plan.days_box.visible) == (True, False, False)


@pytest.mark.parametrize(('plan', 'choice', 'number'), [
    (StartPlan(week_days=[0], interval_min=120), 'hours', 2),
    (StartPlan(week_days=[0, 1], interval_min=45), 'minutes', 45),
    (StartPlan(interval_min=45), 'minutes', 45),
    (StartPlan(off_days=[1]), 'days', 0),
    (StartPlan(week_days=[0]), 'days', 0),
])
async def test_saved_plan_opens_again(state: GuiState, plan: StartPlan, choice: str, number: int):
    """Записанное расписание открывается в форме тем же выбором и само не меняется."""
    task = save_task(state, plan=plan)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(task)
        fields = page.form.plan
        assert (fields.choice, fields.interval_input.value) == (choice, number)
        assert (fields.interval_input.visible, fields.hours_input.value) == (choice in ('minutes', 'hours'), '')
        assert page.form.task.plan == plan


async def test_hours_that_end_at_24_minutes(state: GuiState):
    """Конец в 21:24 это время, а не полночь: сохранённые так часы открываются без ошибки."""
    plan = StartPlan(week_days=[0], interval_min=30, first_time=time(9), last_time=time(21, 24))
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(save_task(state, plan=plan))
        hours_input = page.form.plan.hours_input
        assert (hours_input.value, hours_input.error) == ('09:00–21:24', None)
        with user:
            hours_input.set_value('9-20.24')
        assert (hours_input.error, page.form.task.plan.last_time) == (None, time(20, 24))


@pytest.mark.parametrize('text', ['9', '9-', '09:00', '09:00–25:00', '09:00–12:00–21:00', 'at night'])
async def test_wrong_hours_change_nothing(state: GuiState, text: str):
    """Недописанные или неверные часы названы, а расписание остаётся прежним."""
    task = save_task(state, plan=StartPlan(week_days=[0], interval_min=30, first_time=time(8), last_time=time(20)))
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(task)
            page.form.plan.hours_input.set_value(text)
        assert page.form.plan.hours_input.error == PLAN_HOURS_PROBLEM
        assert page.form.task.plan == task.plan


async def test_empty_hours_are_whole_day(state: GuiState):
    """Часы стёрли: задача снова идёт круглые сутки."""
    task = save_task(state, plan=StartPlan(week_days=[0], interval_min=30, first_time=time(8), last_time=time(20)))
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(task)
            assert page.form.plan.hours_input.value == '08:00–20:00'
            page.form.plan.hours_input.set_value('')
        assert page.form.task.plan == StartPlan(week_days=[0], interval_min=30)


@pytest.mark.parametrize(('text', 'times'), [
    ('9', '09:00'),
    ('21', '21:00'),
    ('9 pm', '21:00'),
    ('9:00 PM', '21:00'),
    ('12am, 12 p.m.', '00:00, 12:00'),
    ('2130', '21:30'),
    ('09:00 7', '07:00, 09:00'),
])
async def test_time_is_typed_in_any_way(state: GuiState, text: str, times: str):
    """«9 pm» и «21» это девять вечера, а не прежние 09:00."""
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(save_task(state, plan=StartPlan(week_days=[0], clock_times=[time(7)])))
            plan = page.form.plan
            plan.time_input.set_value(text)
            assert plan.time_input.error is None
            plan._show_times()
        assert plan.time_input.value == times


@pytest.mark.parametrize(('text', 'hours'), [
    ('9-21', '09:00–21:00'),
    ('9am – 9:30pm', '09:00–21:30'),
    ('10-24', '10:00–23:59'),
])
async def test_hours_are_typed_in_any_way(state: GuiState, text: str, hours: str):
    """Часы дня пишут как удобно, поле показывает, что понято."""
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(save_task(state, plan=StartPlan(week_days=[0], interval_min=30)))
            plan = page.form.plan
            plan.hours_input.set_value(text)
            plan._show_hours()
        assert plan.hours_input.value == hours


@pytest.mark.parametrize('text', ['25:00', 'at noon', '13 pm', '09:00, 90'])
async def test_wrong_time_stays_in_field(state: GuiState, text: str):
    """Непонятное время остаётся в поле вместе с ошибкой: прежнее на его месте выглядит принятым."""
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(save_task(state, plan=StartPlan(week_days=[0], clock_times=[time(7)])))
            plan = page.form.plan
            plan.time_input.set_value(text)
            plan._show_times()
            plan.hours_input.set_value(text)
            plan._show_hours()
        assert (plan.time_input.value, plan.time_input.error) == (text, PLAN_TIMES_PROBLEM)
        assert (plan.hours_input.value, plan.hours_input.error) == (text, PLAN_HOURS_PROBLEM)


@pytest.mark.parametrize('text', ['', '25:00', 'at noon', '09:00, 90'])
async def test_wrong_time_changes_nothing(state: GuiState, text: str):
    """Неверное время названо, а расписание остаётся прежним."""
    task = save_task(state, plan=StartPlan(week_days=[0], clock_times=[time(7)]))
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(task)
            page.form.plan.time_input.set_value(text)
        assert page.form.plan.time_input.error == PLAN_TIMES_PROBLEM
        assert page.form.task.plan == task.plan


async def test_form_says_why_start_fails(state: GuiState):
    """Значения нет: о том, что ночью задача не запустится, сказано сейчас, а не утром."""
    task = save_task(state, prompt='Log in with {email}', plan=StartPlan(week_days=[0]))
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(task)
        await user.should_see('It could not start now: {email} has no value.')


async def test_new_profiles_at_every_start(state: GuiState):
    """Задача на каждый день в новых профилях: форма говорит, что профили новые каждый раз, а не один раз."""
    task = save_task(state, uses_new_profiles=True, plan=StartPlan(week_days=[0]))
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(task)
        await user.should_see('Every start creates new ones')


async def test_start_that_fails_opens_form(state: GuiState):
    """Значения всё ещё нет: Start now говорит, чего не хватает, и открывает форму, где это вписывают."""
    task = save_task(state, name='', prompt='Log in to the shop of the client and check the orders for {email}')
    task.planned = PlannedStart(missed_at=NOON - timedelta(hours=3), problem='{email} has no value')
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        await user.should_see(
            '“Log in to the shop of the client and check the orders for {…” did not start today at 09:00: '
            '{email} has no value.',
        )
        with user:
            page.open_tab('results')
        user.find('Start now').click()
        await user.should_see(f'{task.prompt[:80]}: {{email}} has no value')
        assert (page.tabs.value, page.form.task.task_id) == ('tasks', task.task_id)
        assert page.notices.missed_starts.bar.visible


async def test_start_by_hand_covers_missed_one(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Человек вписал, чего не хватало, и нажал обычный Start: о пропущенном больше не говорят, следующий запуск остался."""
    monkeypatch.setattr(AiService, '_raise_if_no_browser', Mock())
    monkeypatch.setattr(AiService, '_start_job', Mock())
    next_at = NOON + timedelta(days=6)
    problem = '{email} has no value'
    task = save_task(state, planned=PlannedStart(next_at=next_at, missed_at=NOON - timedelta(hours=3), problem=problem))
    await state.ai.start(task.model_copy(deep=True))
    assert state.planner.list_missed() == []
    assert state.ai.task_by_id[task.task_id].planned == PlannedStart(next_at=next_at)


async def test_missed_start_is_offered(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Пропущенный запуск: полоса говорит, какая задача и почему, Start now запускает, Skip убирает."""
    started = []

    async def start(self: AiService, task: AiTask, row_ids: list[str] | None, is_planned: bool):
        if task.name == 'Broken':
            raise AiUnavailableError('Choose a model first')

        started.append(task.name)
        task.planned = PlannedStart()

    monkeypatch.setattr(AiService, 'start', start)
    changes = {'missed_at': NOON - timedelta(hours=3), 'problem': 'ABS was closed or the computer slept'}
    for name in ('Check prices', 'Broken'):
        task = save_task(state, name=name, plan=StartPlan(week_days=[0]))
        task.planned = task.planned.model_copy(update=changes)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        await user.should_see('2 tasks did not start by their schedule:')
        assert [(row['next'], row['plan']) for row in page.task_list.table.rows] == [('Missed', 'Today at 09:00')] * 2
        user.find('Start now').click()
        await user.should_see('Broken: Choose a model first')
        assert started == ['Check prices']
        await user.should_see('“Broken” did not start today at 09:00: ABS was closed or the computer slept.')
        user.find('Skip').click()
        assert not page.notices.missed_starts.bar.visible
        assert state.planner.list_missed() == []


async def test_switch_remembers_days_and_times(state: GuiState):
    """Расписание выключили и включили: дни и время прежние, выключенная задача сама не идёт."""
    plan = StartPlan(week_days=[0, 2], clock_times=[time(18, 30)])
    task = save_task(state, plan=plan)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(task)
        page.form.plan.plan_switch.set_value(False)
        with user:
            page._refresh()
        saved = state.ai.task_by_id[task.task_id]
        assert (saved.plan.week_days, saved.planned.next_at) == ([], None)
        assert (page.form.plan.words_label.text, page.form.plan.next_label.text) == ('Starts by hand', '')
        page.form.plan.plan_switch.set_value(True)
        with user:
            page._refresh()
        assert state.ai.task_by_id[task.task_id].plan == plan
        assert page.form.plan.next_label.text == 'Next start: tomorrow at 18:30. ABS has to be open then.'


async def test_switch_on_page_of_task(state: GuiState):
    """На странице задачи видно расписание, одно нажатие выключает его, задача без расписания о нём молчит."""
    save_run(state, save_task(state, task_id='t1', plan=StartPlan(week_days=list(range(7)))))
    save_run(state, save_task(state, task_id='t2'))
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page._open_task_page('t1')
        facts = page.batch_view.facts
        plan_fact = facts.plan_fact
        assert (plan_fact.box.visible, plan_fact.title_label.text) == (True, 'Every day at 09:00')
        with user:
            facts.plan_switch.set_value(False)
            page._refresh()
        saved = state.ai.task_by_id['t1']
        assert (saved.plan.is_on, saved.plan.is_set, saved.planned.next_at) == (False, True, None)
        assert (plan_fact.title_label.text, plan_fact.text_label.text) == ('Schedule off', 'Every day at 09:00')
        with user:
            page._open_task_page('t2')
        assert (plan_fact.box.visible, facts.plan_switch.visible) == (False, False)


@pytest.mark.parametrize(('plan', 'text'), [
    (StartPlan(week_days=list(range(7))), 'Every day at 09:00'),
    (StartPlan(off_days=[0, 2], clock_times=[time(9), time(18, 30)]), 'Mon, Wed at 09:00, 18:30'),
    (StartPlan(week_days=list(range(7)), interval_min=45), 'Every 45 min'),
    (StartPlan(week_days=[5, 6], interval_min=120, first_time=time(9), last_time=time(21)), 'Every 2 h, Sat, Sun, 09:00–21:00'),
])
def test_schedule_in_words(plan: StartPlan, text: str):
    """Расписание одной строкой: каждый день, по дням, через промежуток."""
    assert Formatter().plan(plan) == text
