from pathlib import Path

import pytest
from nicegui import ui
from nicegui.testing import user_simulation

from antidetect.ai.catalog import ModelCatalog
from antidetect.ai.service import AiService, AiUnavailableError
from antidetect.ai.structures import (
    AiTask,
    ModelInfo,
    PlannedStart,
    ValueKind,
    ValueSource,
)
from antidetect.gui.state import GuiState
from antidetect.gui.tasks import TasksPage
from antidetect.manager import ProfileManager
from antidetect.structures import AiSource, Profile, utc_now


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> GuiState:
    """Два профиля и подключённый ИИ."""
    async def fetch(self: ModelCatalog, url: str, key: str) -> list[ModelInfo]:
        return [ModelInfo('cheap', 'Cheap', task_cost_usd=0.001, can_see=True, is_private=True)]

    monkeypatch.setattr(ModelCatalog, 'fetch', fetch)
    state = GuiState(ProfileManager(tmp_path / 'data'))
    for name in ('ann', 'bob'):
        state.manager.store.save_profile(Profile(profile_id=name, name=name))
    state.ai.save_source(AiSource(source_id='s1', name='AI', url='http://ai.example/v1', key='k', model='cheap'))

    return state


def save_task(state: GuiState, **changes) -> AiTask:
    """Задача в двух профилях."""
    fields = {'task_id': 't1', 'prompt': 'Open shop.example', 'profile_ids': ['ann', 'bob'], 'source_id': 's1', 'model': 'cheap'}
    state.ai.save_task(AiTask(**(fields | changes)))

    return state.ai.task_by_id['t1']


def read_kinds(page: TasksPage) -> dict[str, str]:
    """Откуда берутся значения задачи в форме."""
    return {name: source.kind.value for name, source in page.form.task.source_by_name.items()}


async def test_found_value_is_chosen_and_shown(state: GuiState):
    """Имя после «write down» находит ИИ: выбор виден в форме, пустых ячеек для него нет, пуску оно не мешает."""
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(save_task(state))
            page.form.prompt.input.set_value('Open the page of {product} and write down {price}')
        assert read_kinds(page) == {'product': 'own', 'price': 'found'}
        await user.should_see('The AI finds')
        await user.should_see('They become columns in Results')
        assert page.form.values.table.list_names() == ['product']
        with user:
            page._refresh()
        assert AiService(state.manager).task_by_id['t1'].source_by_name['price'].kind is ValueKind.FOUND


async def test_choice_follows_text_until_person_chooses(state: GuiState):
    """Текст ещё пишут: «write down {text} in the field» делает из находки ввод. Выбор человека текст не меняет."""
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(save_task(state))
            page.form.prompt.input.set_value('Write down {text}')
            assert read_kinds(page) == {'text': 'found'}
            page.form.prompt.input.set_value('Write down {text} in the field')
            assert read_kinds(page) == {'text': 'own'}
            page.form.prompt.input.set_value('Write down {text}')
            page.form.values._change(name='text', changes={'kind': ValueKind.OWN})
            page.form.values.refresh()
            page.form.prompt.input.set_value('Write down {text} and {day}')
        assert read_kinds(page) == {'text': 'own', 'day': 'found'}


@pytest.mark.parametrize(('changes', 'kind'), [
    ({'source_by_name': {'price': ValueSource()}}, 'found'),
    ({'source_by_name': {'price': ValueSource()}, 'text_by_name_by_profile': {'ann': {'price': '5 €'}}}, 'own'),
    ({'source_by_name': {'price': ValueSource(kind=ValueKind.LIST)}}, 'list'),
    ({'text_by_name_by_profile': {'ann': {'price': '5 €'}}}, 'own'),
    ({}, 'found'),
])
async def test_saved_choice_stays(state: GuiState, changes: dict, kind: str):
    """Прежняя задача: «впечатываю сам» без единого текста писала сама 6.2, остальное выбрал человек."""
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(save_task(state, prompt='Write down {price}', **changes))
        assert read_kinds(page) == {'price': kind}


async def test_old_task_changes_only_with_person(state: GuiState):
    """Задачу 6.2 открыли и закрыли: записана она по-прежнему. Поправили имя, и записан выбор формы."""
    task = save_task(state, prompt='Write down {price}', source_by_name={'price': ValueSource()})
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(task)
            page._refresh()
            page.open_list()
        assert state.ai.task_by_id['t1'].source_by_name == {'price': ValueSource()}
        with user:
            page.open_form(task)
            page.form.task.name = 'Prices'
            page.open_list()
        assert state.ai.task_by_id['t1'].source_by_name['price'].kind is ValueKind.FOUND


async def test_schedule_of_old_task_leads_to_form(state: GuiState):
    """Задача 6.2 не запустилась по расписанию: полоса ведёт в форму, там её сохраняют, и она готова к запуску."""
    task = save_task(state, prompt='Write down {price}', source_by_name={'price': ValueSource()})
    with pytest.raises(AiUnavailableError) as refusal:
        state.ai.raise_if_unready(task, row_ids=['ann'])
    problem = '{price} has no value: open the task and save it, then the AI finds it'
    assert str(refusal.value) == problem
    task.planned = PlannedStart(missed_at=utc_now(), problem=problem)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        await user.should_see(problem)
        await user.should_not_see('Start now')
        user.find('Open the task').click()
        await user.should_see('The saved task still asks you for them.')
        with user:
            page._refresh()
        assert state.ai.task_by_id['t1'].source_by_name == {'price': ValueSource()}
        user.find(kind=ui.button, content='Save').click()
        with user:
            page._refresh()
        await user.should_not_see('The saved task still asks you for them.')
        assert state.ai.task_by_id['t1'].source_by_name['price'].kind is ValueKind.FOUND
        state.ai.raise_if_unready(state.ai.task_by_id['t1'], row_ids=['ann'])


async def test_emptied_cell_stays(state: GuiState):
    """Человек стёр свой текст, чтобы набрать другой: ячейка от него не уходит."""
    texts = {'ann': {'price': '5 €'}}
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(save_task(state, prompt='Write down {price}', source_by_name={'price': ValueSource()}, text_by_name_by_profile=texts))
            page.form.task.set_typed_text(row_id='ann', name='price', text='')
            page.form.values.refresh()
        assert read_kinds(page) == {'price': 'own'}


async def test_undo_of_choice(state: GuiState):
    """Undo возвращает и текст, и выбор формы, своих шагов у неё нет."""
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(save_task(state))
            page.form.prompt.input.set_value('Write down {price}')
            page._refresh()
            page.form.values._change(name='price', changes={'kind': ValueKind.OWN})
            page.form.values.refresh()
            page._refresh()
        user.find('Undo').click()
        assert read_kinds(page) == {'price': 'found'}
        user.find('Undo').click()
        assert page.form.task.prompt == 'Open shop.example'
        assert not page.form.save_status.undo_button.visible


async def test_password_is_never_found_by_itself(state: GuiState):
    """Пароль в результаты сам собой не попадает: его место выбирает человек."""
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(save_task(state, prompt='Sign up and write down {password}'))
        assert read_kinds(page) == {'password': 'own'}
