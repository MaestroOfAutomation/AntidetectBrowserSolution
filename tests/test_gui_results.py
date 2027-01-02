"""Страница Results: что найдено, числа по столбцам, отметка исхода и действия над отмеченными."""
from datetime import timedelta
from pathlib import Path

import pytest
from nicegui import ui
from nicegui.testing import User, user_simulation

from antidetect.ai.structures import AiRun, AiTask, EntryKind, RunEntry, RunStatus, Verdict
from antidetect.gui.formatter import Formatter
from antidetect.gui.state import GuiState
from antidetect.gui.structures import Amount
from antidetect.gui.tasks import TasksPage
from antidetect.manager import ProfileManager
from antidetect.structures import AiSource, Profile, utc_now
from tests.test_gui_cookies import find_button


@pytest.fixture
def state(tmp_path: Path) -> GuiState:
    """Задача про часы в трёх профилях и вторая задача без прогонов."""
    state = GuiState(ProfileManager(tmp_path / 'data'))
    for name in ('ann', 'bob', 'eve'):
        state.manager.store.save_profile(Profile(profile_id=name, name=f'Shop {name}'))
    state.ai.save_source(AiSource(source_id='s1', name='AI', url='http://ai.example/v1', key='k', model='m'))
    state.ai.save_task(AiTask(task_id='t1', name='Watches', prompt='Find {item}, write down {price}', source_id='s1', model='m'))

    return state


def save_run(state: GuiState, name: str, **changes) -> AiRun:
    """Законченный прогон в профиле."""
    fields = {
        'run_id': name,
        'task_id': 't1',
        'batch_id': 'b1',
        'profile_id': name,
        'profile_name': f'Shop {name}',
        'model': 'm',
        'status': RunStatus.DONE,
        'verdict': Verdict.SUCCESS,
        'entries': [RunEntry(kind=EntryKind.PERSON, text='Find {item}')],
    }
    state.ai._save_run(AiRun(**(fields | changes)))

    return state.ai.run_by_id[name]


async def open_results(user: User, page: TasksPage):
    """Открыть Results из меню слева."""
    await user.open('/')
    with user:
        page.open_tab('results')


def pick(page: TasksPage, *names: str):
    """Отметить строки, как это делают галочки."""
    page.results.table.selected = [{'run_id': name} for name in names]
    page.results.show_bulk_bar()


def get_row(page: TasksPage, name: str) -> dict:
    """Строка прогона."""
    return next(row for row in page.results.table.rows if row['run_id'] == name)


@pytest.mark.parametrize(('text', 'amount'), [
    ('1 104 €', Amount(1104, '€')),
    ('749 €', Amount(749, '€')),
    ('$1,099.50', Amount(1099.5, '$')),
    ('1.099,50 EUR', Amount(1099.5, 'EUR')),
    ('4.90', Amount(4.9, '')),
    ('0.125 kg', Amount(0.125, 'kg')),
    ('-5 %', Amount(-5, '%')),
    ('R$ 1.099', Amount(1099, 'R$')),
    ('CHF 5', Amount(5, 'CHF')),
    ('0', Amount(0, '')),
    ('A-102', None),
    ('FB1', None),
    ('5012-B', None),
    ('01512345678', None),
    ('7 January', None),
    ('+49 151 2345678', None),
    ('18:30', None),
    ('2027-01-02', None),
    ('sold out', None),
    ('', None),
])
def test_number_of_short_text(text: str, amount: Amount | None):
    """Цена узнаётся в любой записи, телефон, дата и слова числом не становятся."""
    assert Formatter.find_amount(text) == amount


async def test_numbers_stand_and_sort_as_numbers(state: GuiState):
    """Цены одной валюты прижаты вправо и стоят по величине: '1 104 €' после '749 €'. Даты остаются словами."""
    for name, price, day in (('ann', '1 104 €', '7 January'), ('bob', '749 €', '12 January'), ('eve', '', '8 January')):
        save_run(state, name, text_by_name={'item': name}, result_by_name={'price': price, 'day': day})
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await open_results(user, page)
    columns = {column['label']: column for column in page.results.table.columns}
    assert (columns['Price']['align'], columns['Day']['align'], columns['Item']['align']) == ('right', 'left', 'left')
    assert [get_row(page, name)[columns['Price']['field']] for name in ('ann', 'bob', 'eve')] == [1104, 749, None]
    assert [get_row(page, name)[columns['Day']['field']] for name in ('ann', 'bob')] == ['00000007 january', '00000012 january']


async def test_failure_says_why_in_place_of_finds(state: GuiState):
    """Неудача: причина во всю ширину найденного. У неясного найденное на месте, а причина в Remark."""
    save_run(state, 'ann', result_by_name={'price': '9 €'})
    save_run(state, 'bob', verdict=Verdict.FAILED, verdict_reason='The shop asked for a login', is_reason_by_ai=True)
    save_run(
        state, 'eve', verdict=Verdict.UNCLEAR, verdict_reason='The price changed', is_reason_by_ai=True,
        result_by_name={'price': '8 €'},
    )
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await open_results(user, page)
    cells = [(row['has_found'], row['found_0'], row['remark'], row['found_look']) for row in map(get_row, [page] * 3, ('ann', 'bob', 'eve'))]
    assert 'remark' in [column['name'] for column in page.results.table.columns]
    assert cells == [(True, '9 €', '', ''), (False, '', 'The shop asked for a login', 'bad'), (True, '8 €', 'The price changed', '')]


async def test_new_try_stands_first(state: GuiState):
    """Сначала свежее: у новой попытки своё время, и стоит она выше соседей по прежнему запуску. Сами они в своём порядке."""
    long_ago = utc_now() - timedelta(hours=3)
    for index, name in enumerate(('ann', 'bob', 'eve')):
        save_run(state, name, created_at=long_ago + timedelta(milliseconds=index))
    save_run(state, 'later', batch_id='b2', created_at=long_ago + timedelta(hours=1))
    save_run(state, 'bob-2', profile_id='bob', first_run_id='bob', created_at=utc_now())
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await open_results(user, page)
    assert [run.run_id for run in page.results._list_runs()] == ['bob-2', 'later', 'ann', 'eve']


@pytest.mark.parametrize(('has_task', 'text'), [(False, 'What shall the AI do for you?'), (True, 'Write in {braces}')])
async def test_empty_results_lead_to_example(state: GuiState, has_task: bool, text: str):
    """Прогонов ещё не было: пустая страница ведёт к примерам, у первой задачи они на первом экране, дальше в форме."""
    if not has_task:
        state.ai.task_by_id.clear()
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await open_results(user, page)
        await user.should_see('No results yet')
        user.find(kind=ui.button, content='Start from an example').click()
        await user.should_see(text)
        assert (page.tabs.value, page.is_form_open) == ('tasks', has_task)


async def test_empty_remark_takes_no_column(state: GuiState):
    """Сказать нечего или слова повторяют найденное: столбца Remark нет, причина неудачи стоит над найденным."""
    save_run(state, 'ann', result_by_name={'price': '9 €'}, verdict_reason='9 €', is_reason_by_ai=True)
    save_run(state, 'bob', verdict=Verdict.FAILED, verdict_reason='The shop asked for a login', is_reason_by_ai=True)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await open_results(user, page)
    names = [column['name'] for column in page.results.table.columns]
    assert 'found_0' in names
    assert 'remark' not in names
    assert get_row(page, 'ann')['remark'] == ''


async def test_outcome_is_marked_in_row(state: GuiState):
    """Исход это кнопка: слово человека сохранено. У остановленного без итога её нет."""
    save_run(state, 'ann', verdict=Verdict.UNCLEAR)
    save_run(state, 'bob', verdict=None, status=RunStatus.STOPPED)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await open_results(user, page)
        assert [get_row(page, name)['can_mark'] for name in ('ann', 'bob')] == [True, False]
        with user:
            await page.results._act(type('Event', (), {'args': {'run_id': 'ann', 'name': 'success'}}))
        assert get_row(page, 'ann')['outcome'] == 'Success'
    assert state.ai.run_by_id['ann'].is_verdict_by_person


async def test_actions_on_picked_rows(state: GuiState):
    """Отмечены успех и неудача: отметка ставится обоим, повторяется только неудача, снятая галочка прячет плашку."""
    save_run(state, 'ann')
    save_run(state, 'bob', verdict=Verdict.FAILED)
    page = TasksPage(state)
    retried = []
    page.results.on_retry = retried.append
    async with user_simulation(page.render) as user:
        await open_results(user, page)
        assert not page.results.bulk_bar.visible
        with user:
            pick(page, 'ann')
        await user.should_not_see('Try 1 again')
        with user:
            pick(page, 'ann', 'bob')
        find_button(user, 'Try 1 again')
        with user:
            page.results._retry_picked()
            page.results._mark_picked(Verdict.UNCLEAR)
        assert [[run.run_id for run in runs] for runs in retried] == [['bob']]
        assert {run.verdict for run in state.ai.run_by_id.values()} == {Verdict.UNCLEAR}
        with user:
            page.results.clear_selection()
        assert not page.results.bulk_bar.visible


async def test_old_runs_show_their_time(state: GuiState):
    """Сегодняшний прогон это «5 min ago», у прежнего видны день и час: у задачи по расписанию важен час."""
    save_run(state, 'ann', created_at=utc_now() - timedelta(minutes=5))
    old = save_run(state, 'bob', created_at=utc_now() - timedelta(days=9), batch_id='b0')
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await open_results(user, page)
    assert get_row(page, 'ann')['started_text'] == '5 min ago'
    assert get_row(page, 'bob')['started_text'].endswith(f'at {old.created_at.astimezone():%H:%M}')
    assert page.results.total_label.text == '2 starts'


async def test_header_of_results(state: GuiState):
    """В шапке Results выбор задачи, поиск и файл вместо «New task». Без единого прогона там пусто."""
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await open_results(user, page)
        await user.should_see('No results yet')
        assert not any(element.visible for element in (page.results.task_select, page.results.export_button, page.new_button))
        save_run(state, 'ann')
        with user:
            page.results.refresh()
        assert find_button(user, 'Export 1…').visible
        await user.should_see(kind=ui.select)
        with user:
            page.open_tab('tasks')
        await user.should_not_see('Export 1…')
        assert page.new_button.visible
        for name in ('lists', 'experience'):
            with user:
                page.open_tab(name)
            assert not page.new_button.visible
