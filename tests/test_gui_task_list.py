from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from nicegui import ui
from nicegui.testing import user_simulation

from antidetect.ai.catalog import ModelCatalog
from antidetect.ai.structures import (
    AiRun,
    AiTask,
    EntryKind,
    ModelInfo,
    RunEntry,
    RunStatus,
    Verdict,
)
from antidetect.gui.state import GuiState
from antidetect.gui.tasks import TasksPage
from antidetect.manager import ProfileManager
from antidetect.structures import AiSource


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


def save_run(state: GuiState, task: AiTask, batch_id: str = 'b1', minutes_ago: float = 0.0) -> AiRun:
    """Удачный прогон задачи, который начался несколько минут назад."""
    run = AiRun(
        task_id=task.task_id,
        profile_id='p1',
        profile_name='Shop 1',
        batch_id=batch_id,
        model='cheap',
        status=RunStatus.DONE,
        verdict=Verdict.SUCCESS,
        entries=[RunEntry(kind=EntryKind.PERSON, text=task.prompt)],
    )
    run.created_at -= timedelta(minutes=minutes_ago)
    state.ai._save_run(run)

    return run


def list_titles(page: TasksPage) -> list[str]:
    """Заголовки задач в списке слева."""
    return [line.title for line in page.task_list.lines]


async def test_name_stands_for_task(state: GuiState):
    """Имя вместо длинного текста в списке и в результатах, поиск понимает и имя, и текст."""
    tasks = save_tasks(state, count=8)
    save_run(state, task=tasks[3])
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(tasks[3])
        user.find(kind=ui.input, content='Name (optional)').type('Sofas in Berlin')
        with user:
            page._refresh()
            page._open_tab('results')
        assert list_titles(page)[4] == 'Sofas in Berlin'
        assert page.results.task_select.options == {'': 'All tasks', 't3': 'Sofas in Berlin'}
        [row] = page.results.table.rows
        assert (row['task'], row['task_text']) == ('Sofas in Berlin', tasks[3].prompt)
        with user:
            page.results._set_search(SimpleNamespace(value='berlin'))
            assert len(page.results.table.rows) == 1
            page._open_tab('tasks')
        for words, titles in (('BERLIN', ['Sofas in Berlin']), ('sofa 5', [tasks[5].prompt]), ('oslo', [])):
            page.task_list.search_input.set_value(words)
            assert list_titles(page) == titles
        await user.should_see('Nothing found.')


async def test_cut_title_is_readable_in_full(state: GuiState):
    """Длинное имя не помещается в список: целиком оно в подсказке."""
    [task] = save_tasks(state, count=1)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        [item] = page.task_list.box.default_slot.children
        assert item.default_slot.children[0].props['title'] == task.title


@pytest.mark.parametrize(('count', 'has_search', 'line_count'), [(0, False, 1), (7, False, 7), (8, True, 8), (120, True, 101)])
async def test_long_list_has_search(state: GuiState, count: int, has_search: bool, line_count: int):
    """Поиск появляется, когда список не помещается, а сотни задач не рисуются все сразу."""
    save_tasks(state, count=count)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        assert page.task_list.search_input.visible is has_search
        assert len(page.task_list.box.default_slot.children) == line_count
        if count == 120:
            await user.should_see('20 more: search for them.')


async def test_list_keeps_its_buttons(state: GuiState):
    """Кнопки списка живут, пока в нём ничего не изменилось: иначе клавиатура теряет место каждые полсекунды."""
    [task] = save_tasks(state, count=1)
    run = save_run(state, task=task)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        [button] = page.task_list.box.default_slot.children
        with user:
            state.ai.mark_changed()
            page._refresh()
            assert page.task_list.box.default_slot.children == [button]
            run.verdict = Verdict.FAILED
            state.ai.mark_changed()
            page._refresh()
        assert page.task_list.box.default_slot.children != [button]
        await user.should_see('Failed · Just now')


async def test_ages_go_on_without_news(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Прогонов больше нет, а время идёт: «Just now» не остаётся в списке навсегда."""
    [task] = save_tasks(state, count=1)
    run = save_run(state, task=task)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        await user.should_see('Success · Just now')
        run.created_at -= timedelta(minutes=12)
        monkeypatch.setattr('antidetect.gui.tasks.time', lambda: 10_000_000_000.0)
        with user:
            page._refresh()
        await user.should_see('Success · 12 min ago')


def test_list_counts_last_start_only(state: GuiState):
    """В строке задачи только её последний запуск, чужие и прошлые прогоны не примешаны."""
    first, second = save_tasks(state, count=2)
    save_run(state, task=first, batch_id='old', minutes_ago=9.0)
    last_runs = [save_run(state, task=first, batch_id='new', minutes_ago=minutes) for minutes in (2.0, 1.0)]
    other_run = save_run(state, task=second, batch_id='other', minutes_ago=5.0)
    assert state.ai.group_last_runs() == {'t0': last_runs[::-1], 't1': [other_run]}
