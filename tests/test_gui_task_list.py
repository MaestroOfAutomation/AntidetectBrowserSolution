from datetime import datetime, timedelta
from inspect import isawaitable
from pathlib import Path
from types import SimpleNamespace

import pytest
from nicegui import ui
from nicegui.testing import user_simulation

from antidetect.ai.catalog import ModelCatalog
from antidetect.ai.service import AiService
from antidetect.ai.structures import (
    AiRun,
    AiTask,
    EntryKind,
    ModelInfo,
    RunEntry,
    RunStatus,
    StartPlan,
    ValueKind,
    ValueSource,
    Verdict,
)
from antidetect.gui.run_pictures import RunPictures
from antidetect.gui.state import GuiState
from antidetect.gui.tasks import TasksPage
from antidetect.manager import ProfileManager
from antidetect.structures import AiSource, Profile, utc_now


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> GuiState:
    """Приложение с подключённым ИИ."""
    async def fetch(self: ModelCatalog, url: str, key: str) -> list[ModelInfo]:
        return [ModelInfo('cheap', 'Cheap', task_cost_usd=0.001, can_see=True, is_private=True)]

    monkeypatch.setattr(ModelCatalog, 'fetch', fetch)
    state = GuiState(ProfileManager(tmp_path / 'data'))
    source = AiSource(source_id='s1', name='AI', url='http://ai.example/v1', model='cheap')
    state.ai.save_source(source)

    return state


def save_tasks(state: GuiState, count: int) -> list[AiTask]:
    """Задачи с похожими текстами, последняя использована позже всех."""
    tasks = [
        AiTask(task_id=f't{index}', prompt=f'Open shop.example and find sofa {index}', source_id='s1')
        for index in range(count)
    ]
    for index, task in enumerate(tasks):
        task.used_at += timedelta(minutes=index)
        state.ai.save_task(task)

    return tasks


def save_run(state: GuiState, task: AiTask, minutes_ago: float = 0.0, **changes) -> AiRun:
    """Удачный прогон задачи, который начался несколько минут назад."""
    started_at = utc_now() - timedelta(minutes=minutes_ago)
    fields = {
        'task_id': task.task_id,
        'profile_id': 'p1',
        'profile_name': 'Shop 1',
        'batch_id': 'b1',
        'model': 'cheap',
        'status': RunStatus.DONE,
        'verdict': Verdict.SUCCESS,
        'is_reason_by_ai': True,
        'created_at': started_at,
        'entries': [RunEntry(kind=EntryKind.PERSON, text=task.prompt, created_at=started_at)],
    }
    run = AiRun(**(fields | changes))
    state.ai._save_run(run)

    return run


def list_titles(page: TasksPage) -> list[str]:
    """Задачи таблицы сверху вниз."""
    return [row['title'] for row in page.task_list.table.rows]


async def press(page: TasksPage, name: str, task_id: str = 't0'):
    """Нажать кнопку или пункт меню в строке задачи."""
    work = page.task_list._act(SimpleNamespace(args={'task_id': task_id, 'name': name}))
    if isawaitable(work):
        await work


async def test_name_stands_for_task(state: GuiState):
    """Имя вместо длинного текста в списке и в результатах, поиск понимает и имя, и текст."""
    tasks = save_tasks(state, count=8)
    save_run(state, task=tasks[3])
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(tasks[3])
        user.find(kind=ui.input, content='Optional').type('Sofas in Berlin')
        with user:
            page.open_tab('tasks')
            assert list_titles(page)[4] == 'Sofas in Berlin'
            page.open_tab('results')
        assert page.results.task_select.options == {'': 'All tasks', 't3': 'Sofas in Berlin'}
        [row] = page.results.table.rows
        assert (row['task'], row['task_text']) == ('Sofas in Berlin', tasks[3].prompt)
        with user:
            page.results._set_search(SimpleNamespace(value='berlin'))
            assert len(page.results.table.rows) == 1
            page.open_tab('tasks')
        for words, titles in (('BERLIN', ['Sofas in Berlin']), ('sofa 5', [tasks[5].prompt]), ('oslo', [])):
            page.task_list.search_input.set_value(words)
            assert list_titles(page) == titles
        await user.should_see('Nothing found.')


@pytest.mark.parametrize(('count', 'has_filter'), [(12, False), (13, True)])
async def test_long_list_has_filter(state: GuiState, count: int, has_filter: bool):
    """До двенадцати задач видно и так, дальше над таблицей слова, и каждое оставляет свои задачи."""
    tasks = save_tasks(state, count=count)
    save_run(state, task=tasks[0], verdict=Verdict.FAILED)
    save_run(state, task=tasks[1], status=RunStatus.ASKING, verdict=None)
    save_run(state, task=tasks[2], status=RunStatus.WAITING, verdict=None)
    tasks[3].plan = StartPlan(week_days=[0], is_on=True)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        assert page.task_list.filter_box.visible is has_filter
        if not has_filter:
            return

        for word, places in (('asking', [1]), ('working', [1, 2]), ('failed', [0]), ('planned', [3])):
            with user:
                page.task_list.filter._pick(word)
            assert list_titles(page) == [tasks[place].title for place in places], word
        with user:
            await page._delete(tasks[12])
            page.open_list()
        # Слов больше нет, и задачи из-за нажатого раньше не пропали.
        assert (page.task_list.filter_box.visible, len(list_titles(page))) == (False, 12)


async def test_pictures_take_room_when_there_are_some(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Ни у одной видимой задачи нет картинки: столбца для них нет. Отбор убрал задачу с картинкой, и столбца снова нет."""
    tasks = save_tasks(state, count=2)
    run = save_run(state, task=tasks[0])
    page = TasksPage(state)

    def list_columns() -> list[str]:
        return [column['name'] for column in page.task_list.table.columns]

    async with user_simulation(page.render) as user:
        await user.open('/')
        assert list_columns() == ['task', 'now', 'next', 'cost', 'actions']
        monkeypatch.setattr(RunPictures, 'find_last', lambda other: 'last.webp' if other is run else None)
        with user:
            page.task_list.show()
        assert list_columns() == ['picture', 'task', 'now', 'next', 'cost', 'actions']
        with user:
            page.task_list.search_input.set_value('sofa 1')
        assert list_columns() == ['task', 'now', 'next', 'cost', 'actions']


async def test_what_needs_look_stands_first(state: GuiState):
    """Сверху задача, что ждёт человека, за ней идущая и неудачная. Удачные и незапущенные по последнему использованию."""
    tasks = save_tasks(state, count=5)
    save_run(state, task=tasks[1], verdict=Verdict.SUCCESS)
    save_run(state, task=tasks[2], verdict=Verdict.FAILED)
    save_run(state, task=tasks[3], status=RunStatus.RUNNING, verdict=None)
    save_run(state, task=tasks[4], status=RunStatus.ASKING, verdict=None)
    usual = [task.title for task in state.ai.list_tasks() if task in (tasks[0], tasks[1])]
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        assert list_titles(page) == [tasks[4].title, tasks[3].title, tasks[2].title, *usual]


@pytest.mark.parametrize('next_at', [None, utc_now() + timedelta(days=1)])
async def test_schedule_that_cannot_start_is_seen(state: GuiState, next_at: datetime | None):
    """
    Список для расписания кончился: об этом говорят и строка задачи, и её страница, а не только форма. Время следующего
    пуска ещё не посчитано, и отказ виден всё равно.
    """
    [task] = save_tasks(state, count=1)
    state.ai.save_source(AiSource(source_id='s1', name='AI', url='http://ai.example/v1', key='k', model='cheap'))
    state.manager.store.save_profile(Profile(profile_id='p1', name='ann'))
    task.prompt, task.model, task.profile_ids = 'Sign up with {email}', 'cheap', ['p1']
    task.source_by_name = {'email': ValueSource(kind=ValueKind.LIST, list_name='emails')}
    task.plan = StartPlan(week_days=[0], is_on=True)
    task.planned.next_at = next_at
    save_run(state, task=task, verdict=Verdict.SUCCESS)
    state.ai.lists.save('emails', [])
    reason = 'It could not start now: {email}: the list emails has 0 fitting lines for 1 run.'
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        [row] = page.task_list.table.rows
        assert (row['plan'], row['next_look'], row['plan_reason']) == ('would not start', 'warn', reason)
        with user:
            page._open_task_page(task.task_id)
        assert page.batch_view.facts.plan_fact.text_label.text == reason
        state.ai.lists.save('emails', ['ann@mail.example'])
        with user:
            page._show_batch()
            page.open_list()
        assert 'could not' not in page.batch_view.facts.plan_fact.text_label.text
        [row] = page.task_list.table.rows
        assert (row['plan_reason'], row['next_look']) == (None, '')


@pytest.mark.parametrize(('changes', 'button', 'now', 'detail'), [
    ([], 'start', 'Not started yet', ''),
    ([{'verdict': Verdict.SUCCESS}], 'start', 'Success', 'Just now, took under 1 min'),
    ([{'verdict': Verdict.FAILED, 'verdict_reason': 'No sofas'}], 'start', 'Failed', 'Just now: “No sofas”'),
    ([{'verdict': Verdict.UNCLEAR, 'verdict_reason': 'Half a page'}], 'start', 'Unclear', 'Just now: “Half a page”'),
    ([{'verdict': Verdict.SUCCESS, 'waiting_row_ids': ['p2', 'p3']}], 'others', 'Success', '2 more wait for your word'),
    ([{'status': RunStatus.RUNNING, 'verdict': None}], 'watch', 'Working', ''),
    ([{'status': RunStatus.RUNNING, 'verdict': None}, {'status': RunStatus.WAITING, 'verdict': None}], 'watch', 'Working', '0 of 2 done, 1\u00a0works, 1\u00a0waits'),
    ([{'status': RunStatus.ASKING, 'verdict': None}, {'verdict': Verdict.SUCCESS}], 'answer', '1 needs you', '1 of 2 done'),
])
async def test_row_has_one_button(state: GuiState, changes: list[dict], button: str, now: str, detail: str):
    """В строке одна кнопка по последнему запуску: ответить, смотреть, начать остальные или начать задачу."""
    [task] = save_tasks(state, count=1)
    for profile_id in ('p2', 'p3'):
        state.manager.store.save_profile(Profile(profile_id=profile_id, name=profile_id))
    task.profile_ids = ['p1', 'p2', 'p3']
    for change in changes:
        save_run(state, task=task, **change)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        [row] = page.task_list.table.rows
        assert (row['button'], row['now'], row['detail']) == (button, now, detail)


async def test_row_leads_to_page_of_task(state: GuiState):
    """Строка ведёт на страницу задачи даже с одним прогоном, не запускавшаяся задача открывает форму."""
    first, second = save_tasks(state, count=2)
    save_run(state, task=first)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.task_list._open(SimpleNamespace(args={'task_id': 't0'}))
        assert (page.task_id, page.run_id, page.batch_id, page.is_form_open) == ('t0', None, 'b1', False)
        with user:
            page.open_list()
            page.task_list._open(SimpleNamespace(args={'task_id': second.task_id}))
        assert (page.task_id, page.is_form_open) == ('t1', True)
        with user:
            page._leave_form()
        assert page.is_list_open


async def test_menu_of_row_works_in_place(state: GuiState):
    """Расписание выключается и включается из меню строки, форма, запуски и результаты открываются оттуда же."""
    [task] = save_tasks(state, count=1)
    save_run(state, task=task)
    task.plan = StartPlan(week_days=[0], is_on=True)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        names = [item['name'] for item in page.task_list.table.rows[0]['menu']]
        assert names == ['edit', 'start', 'plan', 'starts', 'results', '', 'share', 'script', '', 'delete']
        for is_on in (False, True):
            with user:
                await press(page, 'plan')
            assert AiService(state.manager).task_by_id['t0'].plan.is_on is is_on
        with user:
            await press(page, 'results')
        assert (page.tabs.value, page.results.task_select.value) == ('results', 't0')
        with user:
            page.open_tab('tasks')
            await press(page, 'start')
        # Начать нельзя: форма открыта и говорит почему.
        assert (page.is_form_open, page.form.card.refusal_label.text) == (True, 'Choose a model first, and give this AI its key in Settings')
        with user:
            page.open_list()
            await press(page, 'edit')
        assert page.is_form_open


async def test_facts_stand_above_list(state: GuiState):
    """Над таблицей то, за чем приходят: кто ждёт, когда следующий запуск и сколько ушло за месяц."""
    tasks = save_tasks(state, count=2)
    save_run(state, task=tasks[0], cost_usd=0.5)
    save_run(state, task=tasks[0], cost_usd=9.0, minutes_ago=60.0 * 24 * 31)
    save_run(state, task=tasks[1], cost_usd=0.25, status=RunStatus.ASKING, verdict=None)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        labels = [page.task_list.asking_label, page.task_list.next_label, page.task_list.month_label]
        assert [label.text for label in labels] == ['1 run needs you', '', '2 runs in 30 days for $0.75']


async def test_big_list_has_pages(state: GuiState):
    """Сто двадцать задач: на странице сто, остальные на следующей."""
    save_tasks(state, count=120)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        table = page.task_list.table
        assert (len(table.rows), table.pagination['rowsPerPage']) == (120, 100)


async def test_list_keeps_its_rows(state: GuiState):
    """Строки те же, пока в них ничего не изменилось: иначе клавиатура теряет место каждые полсекунды."""
    [task] = save_tasks(state, count=1)
    run = save_run(state, task=task)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        [row] = page.task_list.table.rows
        with user:
            state.ai.mark_changed()
            page._refresh()
            assert page.task_list.table.rows[0] is row
            run.verdict = Verdict.FAILED
            state.ai.mark_changed()
            page._refresh()
        assert page.task_list.table.rows[0]['now'] == 'Failed'


async def test_ages_go_on_without_news(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Прогонов больше нет, а время идёт: «Just now» не остаётся в списке навсегда."""
    [task] = save_tasks(state, count=1)
    run = save_run(state, task=task)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        assert page.task_list.table.rows[0]['detail'].startswith('Just now')
        run.entries[-1].created_at -= timedelta(minutes=12)
        monkeypatch.setattr('antidetect.gui.tasks.time', lambda: 10_000_000_000.0)
        with user:
            page._refresh()
        assert page.task_list.table.rows[0]['detail'].startswith('12 min ago')


def test_list_counts_last_start_only(state: GuiState):
    """В строке задачи только её последний запуск, чужие и прошлые прогоны не примешаны."""
    first, second = save_tasks(state, count=2)
    save_run(state, task=first, batch_id='old', minutes_ago=9.0)
    last_runs = [save_run(state, task=first, batch_id='new', minutes_ago=minutes) for minutes in (2.0, 1.0)]
    other_run = save_run(state, task=second, batch_id='other', minutes_ago=5.0)
    assert state.ai.group_last_runs() == {'t0': last_runs[::-1], 't1': [other_run]}
