import re
from datetime import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from nicegui.testing import user_simulation

from antidetect.ai.catalog import ModelCatalog
from antidetect.ai.model import ModelError
from antidetect.ai.service import AiService, AiUnavailableError
from antidetect.ai.structures import (
    AiRun,
    AiTask,
    ModelInfo,
    RunStatus,
    StartPlan,
    ValueKind,
    ValueSource,
)
from antidetect.ai.value_book import ValueBook
from antidetect.ai.value_lists import ValueLists
from antidetect.gui.constants import NEW_LIST_KEY, TASK_EXAMPLES
from antidetect.gui.language import LANGUAGE, say
from antidetect.gui.prompt_field import PromptField
from antidetect.gui.start_card import StartCard
from antidetect.gui.state import GuiState
from antidetect.gui.tasks import TasksPage
from antidetect.gui.value_fields import ValueFields
from antidetect.manager import ProfileManager
from antidetect.structures import AiSource, Profile
from tests.conftest import wait_until
from tests.test_gui_extension_page import pick_menu


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> GuiState:
    """Три профиля и подключённый ИИ."""
    async def fetch(self: ModelCatalog, url: str, key: str) -> list[ModelInfo]:
        return [ModelInfo('cheap', 'Cheap', task_cost_usd=0.001, can_see=True, is_private=True)]

    monkeypatch.setattr(ModelCatalog, 'fetch', fetch)
    state = GuiState(ProfileManager(tmp_path / 'data'))
    for name in ('ann', 'bob', 'eve'):
        state.manager.store.save_profile(Profile(profile_id=name, name=name))
    state.ai.save_source(AiSource(source_id='s1', name='AI', url='http://ai.example/v1', key='k', model='cheap'))

    return state


def save_task(state: GuiState, **changes) -> AiTask:
    """Задача в трёх профилях."""
    fields = {
        'task_id': 't1',
        'prompt': 'Open shop.example',
        'profile_ids': ['ann', 'bob', 'eve'],
        'source_id': 's1',
        'model': 'cheap',
    }
    state.ai.save_task(AiTask(**(fields | changes)))

    return state.ai.task_by_id['t1']


def save_run(state: GuiState, **changes):
    """Законченный прогон задачи."""
    fields = {
        'task_id': 't1',
        'profile_id': 'ann',
        'profile_name': 'ann',
        'model': 'cheap',
        'status': RunStatus.DONE,
        'duration_s': 120.0,
    }
    state.ai._save_run(AiRun(**(fields | changes)))


async def test_long_start_says_how_many_are_below(state: GuiState):
    """Двадцать четыре прогона: видны десять и ссылка на остальные, нажал, и видны все. Двенадцать видны сразу."""
    for index in range(24):
        state.manager.store.save_profile(Profile(profile_id=f's{index:02}', name=f'Shop {index:02}'))
    task = save_task(state, profile_ids=[f's{index:02}' for index in range(24)])
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(task)
        card = page.form.card
        assert (len(card.rows_box.default_slot.children), card.rest_button.text) == (10, 'and 14 more')
        user.find('and 14 more').click()
        assert (len(card.rows_box.default_slot.children), card.rest_button.visible) == (24, False)
        with user:
            page.open_form(save_task(state, profile_ids=task.profile_ids[:12]))
        assert (len(card.rows_box.default_slot.children), card.rest_button.visible) == (12, False)


async def test_silent_ai_is_named_at_button(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """ИИ не отвечает: причина стоит один раз, у кнопки «Start», и рядом с ней дорога к выбору другого ИИ."""
    async def refuse(self: ModelCatalog, url: str, key: str) -> list[ModelInfo]:
        raise ModelError('The AI does not answer: timeout')

    monkeypatch.setattr(ModelCatalog, 'fetch', refuse)
    task = save_task(state)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(task)
        await wait_until(lambda: page.form.card.ai_label.text, 'У кнопки нет причины')
        reason = page.form.card.ai_label.text
        assert not page.form.runs.fields_box.visible
        user.find('Choose another AI…').click()
        assert page.form.runs.fields_box.visible
        labels = [label for label in page.form.card.ai_label.client.elements.values() if getattr(label, 'text', '') == reason]
        assert [label for label in labels if label.visible] == [page.form.card.ai_label]


def read_rows(card: StartCard) -> list[tuple[str, str]]:
    """Кто что получит, по строкам карточки."""
    return [(row.name, row.text) for row in card.shown_rows]


async def test_card_says_who_gets_what(state: GuiState):
    """Карточка перед пуском: строка на профиль, значения из ячеек и из списка, пароля там нет."""
    state.ai.lists.save('cities', ['Berlin', 'Oslo'])
    task = save_task(
        state,
        prompt='Log in with {email} and {password}, choose {city}',
        source_by_name={'city': ValueSource(kind=ValueKind.LIST, list_name='cities')},
        text_by_name_by_profile={'ann': {'email': 'ann@mail.example', 'password': 'secret-1'}},
    )
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(task)
        card = page.form.card
        assert read_rows(card) == [('ann', 'ann@mail.example, Berlin'), ('bob', 'Oslo'), ('eve', '')]
        assert (card.title_label.text, card.start_button.text) == ('3 runs', 'Start 3 runs')
        await user.should_not_see('secret-1')
        with user:
            page.form.task.profile_ids = []
            page.form.refresh()
        assert (card.title_label.text, card.rows_box.visible, card.trial_button.visible) == ('No profiles chosen', False, False)


@pytest.mark.parametrize(('changes', 'facts'), [
    (None, ('', '')),
    ({'cost_usd': 0.02}, ('About $0.060', 'About 3 min')),
    ({'cost_usd': 0.0}, ('Price unknown', 'About 3 min')),
    ({'cost_usd': 0.02, 'model': 'other'}, ('', '')),
])
async def test_price_comes_from_earlier_runs(state: GuiState, changes: dict | None, facts: tuple[str, str]):
    """Цена и время считаются по прежним прогонам с той же моделью, без них карточка чисел не выдумывает."""
    task = save_task(state, parallel=2)
    if changes is not None:
        save_run(state, **changes)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(task)
        card = page.form.card
        shown = [fact.title_label.text if fact.box.visible else '' for fact in (card.price_fact, card.time_fact)]
        assert (tuple(shown), card.forecast_label.visible) == (facts, facts == ('', ''))


async def test_limit_of_start_in_form(state: GuiState):
    """Предел на весь запуск: по умолчанию его нет, введённый виден в строке и в карточке и записан в задачу."""
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(save_task(state))
        form = page.form
        assert (form.runs.words_label.text, form.card.limit_fact.title_label.text) == ('cheap, 3 at once', 'Asks after $0.50')
        with user:
            form.runs._set_limit(SimpleNamespace(value=2))
            form.save()
        assert (form.runs.words_label.text, form.card.limit_fact.title_label.text) == (
            'cheap, 3 at once, stops at $2.00', 'Stops at $2.00',
        )
        assert state.ai.task_by_id['t1'].start_limit_usd == 2
        with user:
            form.runs._set_limit(SimpleNamespace(value=None))
            form.save()
        assert state.ai.task_by_id['t1'].start_limit_usd is None


async def test_lines_are_pasted_in_form(state: GuiState):
    """Списков нет: форма сразу просит строки, делает список с именем значения, потом добавляет в него и в новый."""
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(save_task(state, prompt='Find {the city} and wait'))
            values = page.form.values
            values.pick_kind('the city', ValueKind.LIST)
        await user.should_see('Create the list')
        with user:
            type_lines(values, 'Berlin\nOslo\n\nBerlin')
        await user.should_see('2 lines are added to the city.')
        assert state.ai.lists.read('the city') == ['Berlin', 'Oslo']
        assert read_rows(page.form.card) == [('ann', 'Berlin'), ('bob', 'Oslo'), ('eve', '')]
        with user:
            values._open_lines('the city')
        await user.should_see('Add the lines')
        with user:
            type_lines(values, 'Rome')
        assert read_rows(page.form.card)[2] == ('eve', 'Rome')
        with user:
            values._pick_list('the city', SimpleNamespace(value=NEW_LIST_KEY))
            type_lines(values, 'Paris')
        assert page.form.task.source_by_name['the city'].list_name == 'the city 2'
    assert state.ai.lists.read('the city') == ['Berlin', 'Oslo', 'Rome']


def type_lines(values: ValueFields, text: str):
    """Строки вставлены в поле, и нажата кнопка под ним."""
    values._set_lines('the city', SimpleNamespace(value=text))
    values._take_lines('the city', Mock())


@pytest.mark.parametrize('leave', ['start', 'list', 'closed tab'])
async def test_waiting_lines_are_not_lost(state: GuiState, monkeypatch: pytest.MonkeyPatch, leave: str):
    """Строки вставлены, а кнопка не нажата: их берёт и запуск, и уход к списку, и закрытая вкладка. Пока человек здесь, поле не трогают."""
    started = []
    monkeypatch.setattr(AiService, 'raise_if_unready', lambda self, task, row_ids: started.append(self.lists.read('the city')))
    monkeypatch.setattr(AiService, 'start', AsyncMock(side_effect=AiUnavailableError('stop here')))
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        client = await user.open('/')
        with user:
            page.open_form(save_task(state, prompt='Find {the city} and wait'))
            page.form.values.pick_kind('the city', ValueKind.LIST)
            [field] = [element for element in client.elements.values() if element.props.get('placeholder') == 'One line for each run']
            field.set_value('Berlin\nOslo\nRome')
            page._refresh()
            page.form.values.show()
            assert state.ai.lists.list_names() == []
            if leave == 'start':
                await page._start(is_trial=False)
                assert started == [['Berlin', 'Oslo', 'Rome']]
                page._keep_form()
            elif leave == 'list':
                page.open_list()
        if leave == 'closed tab':
            client.delete()
    assert state.ai.lists.read('the city') == ['Berlin', 'Oslo', 'Rome']
    assert state.ai.task_by_id['t1'].source_by_name['the city'].list_name == 'the city'


@pytest.mark.parametrize(('profile_ids', 'text', 'full_text'), [
    ([], 'Choose the profiles', ''),
    (['ann'], 'ann', ''),
    (['ann', 'bob', 'eve'], '3 profiles', 'ann\nbob\neve'),
])
async def test_field_counts_profiles(state: GuiState, profile_ids: list[str], text: str, full_text: str):
    """В закрытом поле число профилей, а все имена в карточке под мышью. Один профиль назван по имени."""
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(save_task(state, profile_ids=profile_ids))
        places = page.form.places
        assert (places.profile_select.props['display-value'], places.own_box.props['data-full']) == (text, full_text)


@pytest.mark.parametrize(('name', 'free_name'), [
    ('city', 'city 2'),
    ('e-mail (new)', 'e-mail new'),
    ('../?', 'list'),
])
def test_free_name_of_list(tmp_path: Path, name: str, free_name: str):
    """Имя нового списка: имя значения без знаков, которых нет в именах файлов, с номером, если такой уже есть."""
    lists = ValueLists(tmp_path)
    lists.save('city', ['Berlin'])
    assert lists.find_free_name(name) == free_name
    assert lists.add(list_name=free_name, text='Oslo') == 1


async def test_found_name_comes_from_another_place(state: GuiState):
    """Имя в «The AI finds» нажимается: в меню другое место, и у значения появляются свои поля."""
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(save_task(state, prompt='Open the shop and write down {price}'))
        await user.should_see('They become columns in Results')
        assert '<mark class="found">{price}</mark>' in page.form.prompt.marks.content
        user.find(content='price', kind=None).click()
        pick_menu(user, 'Random password')
        assert page.form.task.source_by_name['price'].kind is ValueKind.PASSWORD
        await user.should_not_see('They become columns in Results')
        assert '<mark class="given">{price}</mark>' in page.form.prompt.marks.content


@pytest.mark.parametrize('language', [code for code in LANGUAGE.title_by_code if code != 'en'])
def test_examples_keep_names_in_every_language(language: str):
    """Пример на другом языке: имена в скобках и адреса те же, иначе значения примера к ним не подойдут."""
    LANGUAGE.choose(language)
    said = [say(example.prompt) for example in TASK_EXAMPLES]
    LANGUAGE.choose('en')
    for example, text in zip(TASK_EXAMPLES, said, strict=True):
        assert text != example.prompt
        assert ValueBook.list_names(text) == ValueBook.list_names(example.prompt)
        assert re.findall(r'[a-z\-]+\.(?:example|com)', text) == re.findall(r'[a-z\-]+\.(?:example|com)', example.prompt)


def test_marks_do_not_become_tags():
    """Текст задачи с тегами остаётся текстом: под полем лежит HTML."""
    task = AiTask(prompt='Type <b>{a<i>b}</b> & go')
    marks = PromptField.generate_marks(task)
    assert marks == 'Type &lt;b&gt;<mark class="given">{a&lt;i&gt;b}</mark>&lt;/b&gt; &amp; go'


async def test_header_of_form(state: GuiState):
    """Заголовок формы это имя задачи, у новой «New task» без «Saved», заметки в меню, только когда они есть."""
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        header = page.form_header
        for changes in ({}, {'notes': 'The shop closes at 8'}):
            with user:
                page.open_form(save_task(state, name='Sofas', **changes))
            assert (header.title_label.text, page.form.save_box.visible) == ('Sofas', True)
            assert header.notes_item.visible is bool(changes)
        with user:
            page.open_form(page.form.generate_task())
        assert (header.title_label.text, page.form.save_box.visible) == ('New task', False)
        assert not any(item.visible for item in header.saved_items)


async def test_schedule_beside_start(state: GuiState):
    """Задача по расписанию: под кнопкой сказано, что она начнётся сейчас, и когда начнётся сама."""
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(save_task(state, plan=StartPlan(week_days=list(range(7)), clock_times=[time(9)])))
        assert page.form.card.plan_label.text.startswith('Starts now. The next one by itself: ')
        page.form.plan.plan_switch.set_value(False)
        with user:
            page.form.refresh()
        assert not page.form.card.plan_label.visible
