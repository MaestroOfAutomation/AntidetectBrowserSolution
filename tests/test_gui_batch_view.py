from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from nicegui import ui
from nicegui.testing import UserInteraction, user_simulation

from antidetect.ai.service import AiService
from antidetect.ai.structures import (
    AiRun,
    AiTask,
    EntryKind,
    NewProfiles,
    RunEntry,
    RunStatus,
    Verdict,
)
from antidetect.gui.batch_facts import BatchFacts
from antidetect.gui.batch_view import BatchView
from antidetect.gui.failure_reasons import FailureReasons
from antidetect.gui.run_pictures import RunPictures
from antidetect.gui.run_words import RunWords
from antidetect.gui.state import GuiState
from antidetect.gui.tasks import TasksPage
from antidetect.manager import ProfileManager
from antidetect.structures import Profile, utc_now
from tests.conftest import wait_until


@pytest.fixture
def state(tmp_path: Path) -> GuiState:
    """Общее состояние приложения с одним профилем."""
    state = GuiState(ProfileManager(tmp_path / 'data'))
    state.manager.store.save_profile(Profile(profile_id='p1', name='ann'))

    return state


def make_run(state: GuiState, name: str, status: RunStatus = RunStatus.RUNNING, **changes) -> AiRun:
    """Прогон одного запуска с шагом и снимком."""
    if 't1' not in state.ai.task_by_id:
        state.ai.save_task(AiTask(task_id='t1', prompt='Buy bread', parallel=2, profile_ids=['p1']))
    fields = {
        'run_id': name,
        'task_id': 't1',
        'profile_id': 'p1',
        'profile_name': name,
        'batch_id': 'b1',
        'model': 'cheap',
        'status': status,
        'entries': [
            RunEntry(kind=EntryKind.PERSON, text='Buy bread'),
            RunEntry(kind=EntryKind.STEP, text='open shop.example', seen=f'{name} sees the shop', picture='001.jpg'),
        ],
        # Часы Windows в Python 3.11 стоят по 16 мс, а порядок прогонов видно по времени.
        'created_at': utc_now() + timedelta(microseconds=len(state.ai.run_by_id)),
    }
    run = AiRun(**(fields | changes))
    state.ai._save_run(run)

    return run


def ask(run: AiRun, text: str, answers: tuple[str, ...] = (), minutes_ago: float = 0.0):
    """Прогон задал вопрос."""
    run.status = RunStatus.ASKING
    run.entries.append(RunEntry(
        kind=EntryKind.QUESTION,
        text=text,
        seen='The page asks',
        answers=answers,
        created_at=utc_now() - timedelta(minutes=minutes_ago),
    ))


def list_names(view: BatchView) -> list[str]:
    """Профили строк в том порядке, в каком они стоят в таблице."""
    return [row['profile'] for row in sorted(view.table.table.rows, key=lambda row: row['rank'])]


def press(page: TasksPage, name: str, button: str):
    """Нажать кнопку в строке таблицы прогонов."""
    [row] = [row for row in page.batch_view.table.table.rows if row['profile'] == name]
    page.batch_view.table._act(SimpleNamespace(args={'run_id': row['run_id'], 'name': button}))


def find_answer(page: TasksPage) -> ui.textarea:
    """Поле ответа в карточке вопроса."""
    card = page.batch_view.live_row.question_card
    [text_input] = [element for element in card.words_box.descendants() if isinstance(element, ui.textarea)]

    return text_input


async def test_runs_that_wait_for_person_stand_first(state: GuiState):
    """Пять прогонов: сверху самый старый вопрос, в таблице сначала вопросы, «Answer» в строке показывает её вопрос."""
    said: list[tuple[str, str]] = []
    state.ai.say = lambda run, text, source_id, model: said.append((run.profile_name, text))
    runs = [make_run(state, name) for name in ('Shop 1', 'Shop 2', 'Shop 3')]
    make_run(state, 'Shop 4', status=RunStatus.WAITING, entries=[RunEntry(kind=EntryKind.PERSON, text='Buy bread')])
    make_run(state, 'Shop 5', status=RunStatus.DONE, verdict=Verdict.SUCCESS, result_by_name={'price': '3 EUR'})
    ask(runs[1], text='Which code?', minutes_ago=1.0)
    ask(runs[2], text='Rent it?', answers=('Yes', 'No'), minutes_ago=5.0)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task('t1')
        assert list_names(page.batch_view) == ['Shop 2', 'Shop 3', 'Shop 1', 'Shop 5', 'Shop 4']
        row_by_name = {row['profile']: row for row in page.batch_view.table.table.rows}
        assert {name: row['button'] for name, row in row_by_name.items() if row['button']} == {'Shop 2': 'answer', 'Shop 3': 'answer'}
        assert (row_by_name['Shop 1']['words'], row_by_name['Shop 5']['found_0']) == ('Now: Shop 1 sees the shop', '3 EUR')
        for text in ('Shop 3 needs you', 'Rent it?', 'Shop 1 sees the shop'):
            await user.should_see(text)
        user.find(kind=ui.button, content='Yes').click()
        with user:
            press(page, name='Shop 2', button='answer')
        await user.should_see('Which code?')
        with user:
            text_input = find_answer(page)
            text_input.set_value('482913')
            page.batch_view.live_row.question_card.message_field._send(text_input)
        assert said == [('Shop 3', 'Yes'), ('Shop 2', '482913')]


@pytest.mark.parametrize(('entry', 'words'), [
    (RunEntry(kind=EntryKind.STEP, text='click button "Check"'), 'Clicked “Check”'),
    (RunEntry(kind=EntryKind.STEP, text='click button "Check"', seen='The cart is open'), 'Now: The cart is open'),
])
async def test_done_step_stands_without_now(state: GuiState, entry: RunEntry, words: str):
    """Сделанный шаг без слов модели стоит в строке сам, «Now:» бывает только перед словами модели."""
    make_run(state, 'Shop 1', entries=[RunEntry(kind=EntryKind.PERSON, text='Buy bread'), entry])
    make_run(state, 'Shop 2', status=RunStatus.DONE, verdict=Verdict.SUCCESS, result_by_name={'price': '3 EUR'})
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task('t1')
        words_by_name = {row['profile']: row['words'] for row in page.batch_view.table.table.rows}
        assert words_by_name['Shop 1'] == words


@pytest.mark.parametrize(('count', 'is_long'), [(12, False), (13, True)])
async def test_long_start_has_filter(state: GuiState, count: int, is_long: bool):
    """До двенадцати прогонов видно и так, дальше над таблицей слова, и они прячут остальные строки."""
    for index in range(count):
        make_run(state, f'Shop {index}', status=RunStatus.DONE, verdict=Verdict.FAILED if index < 2 else Verdict.SUCCESS)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task('t1')
            view = page.batch_view
            assert view.filter_box.visible is is_long
            view.filter.segments._pick('failed')
        assert list_names(view) == ['Shop 0', 'Shop 1']
        with user:
            view.show(runs=state.ai.list_batches('t1')[0], is_last=True)
        assert len(view.table.table.rows) == (2 if is_long else count)


@pytest.mark.parametrize('is_card', [True, False])
async def test_button_answers_its_question_once(state: GuiState, is_card: bool):
    """Второй щелчок приходит, когда прогон уже пошёл дальше или спрашивает о другом: он не слова человека и не ответ."""
    said: list[str] = []
    state.ai.say = lambda run, text, source_id, model: said.append(text)
    run = make_run(state, 'Shop 1')
    if is_card:
        make_run(state, 'Shop 2')
    ask(run, text='Rent it?', answers=('Yes', 'No'))
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task('t1')
        [button] = user.find(kind=ui.button, content='Yes').elements
        old_button = UserInteraction(user=user, elements={button}, target=None)
        old_button.click()
        run.status = RunStatus.RUNNING
        old_button.click()
        ask(run, text='Rent another?', answers=('Yes', 'No'))
        old_button.click()
    assert said == ['Yes']


async def test_one_answer_for_same_question(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Двадцать прогонов спросили одно и то же: ответ набирают один раз, остальным он уходит по кнопке."""
    runs = [make_run(state, f'Shop {index}') for index in range(5)]
    for run in runs[:3]:
        ask(run, 'Which colour?')
    ask(runs[3], 'Which size?')
    ask(runs[4], 'Which colour?', answers=('Green', 'Sand'))
    said: list[tuple[str, str]] = []

    def say(run: AiRun, text: str, source_id: str, model: str):
        said.append((run.run_id, text))
        run.status = RunStatus.RUNNING

    monkeypatch.setattr(state.ai, 'say', say)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task('t1')
            view = page.batch_view.live_row
            assert not view.same_box.visible
            field = view.question_card.message_field
            field._send(SimpleNamespace(value='green', set_value=print))
        assert (said, view.same_box.visible) == ([('Shop 0', 'green')], True)
        await user.should_see('2 more runs ask the same.')
        user.find('Send your answer there too').click()
        assert said[1:] == [('Shop 1', 'green'), ('Shop 2', 'green')]
        assert not view.same_box.visible
        # Код из письма не подошёл, вопрос тот же: прежний ответ второй раз не предлагается, новый можно.
        with user:
            for run in runs[:2]:
                ask(run, 'Which colour?')
            view.show(runs)
            assert not view.same_box.visible
            view.pick(runs[0])
            view.question_card.message_field._send(SimpleNamespace(value='sand', set_value=print))
        assert view.same_label.text == '1 more run asks the same.'


async def test_answer_in_card_is_not_disturbed(state: GuiState):
    """Человек набирает ответ, а соседние прогоны идут дальше: его поле и слова остаются теми же."""
    runs = [make_run(state, name) for name in ('Shop 1', 'Shop 2', 'Shop 3')]
    ask(runs[2], text='Which city?', minutes_ago=1.0)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task('t1')
            text_input = find_answer(page)
            text_input.set_value('Ber')
            ask(runs[1], text='Which code?')
            runs[0].entries.append(RunEntry(kind=EntryKind.STEP, text='click', seen='The cart'))
            state.ai.mark_changed()
            page._refresh()
        assert find_answer(page) is text_input
        assert (text_input.value, state.draft_by_run['Shop 3']) == ('Ber', 'Ber')
        await user.should_see('The cart')


async def test_taken_page_is_given_back(state: GuiState):
    """Человек взял управление и ушёл: строка и карточка говорят об этом, «Give back» возвращает страницу ИИ."""
    run = make_run(state, 'Shop 1')
    make_run(state, 'Shop 2')
    run.is_page_taken = True
    given: list[str] = []

    async def give_back(profile_id: str, text: str):
        given.append(profile_id)

    state.ai.drivers.give_back = give_back
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        assert page.task_list.table.rows[0]['button'] == 'give_back'
        with user:
            page.open_task('t1')
        [row] = [row for row in page.batch_view.table.table.rows if row['profile'] == 'Shop 1']
        assert (row['outcome'], row['words'], row['button']) == ('Needs you', 'You took control', 'give_back')
        with user:
            await page.batch_view.table._act(SimpleNamespace(args={'run_id': run.run_id, 'name': 'give_back'}))
        user.find('Give back to the AI').click()
        await wait_until(lambda: given == ['p1', 'p1'], 'страницу не вернули')


async def test_live_pages_come_and_go(state: GuiState):
    """Без вопроса рядом четыре живые страницы, остальные по кнопке, законченный прогон свою убирает."""
    runs = [make_run(state, f'Shop {index}') for index in range(6)]
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task('t1')
        live_row = page.batch_view.live_row
        assert list(live_row.tile_by_run_id) == ['Shop 0', 'Shop 1', 'Shop 2', 'Shop 3']
        assert all(tile.screen.is_smooth for tile in live_row.tile_by_run_id.values())
        user.find('Show all 6 pages').click()
        assert [tile.screen.is_smooth for tile in live_row.tile_by_run_id.values()] == [True] * 4 + [False] * 2
        assert not any('data-live' in tile.screen.live_image.props for tile in live_row.tile_by_run_id.values() if not tile.screen.is_smooth)
        user.find('Show fewer').click()
        kept_tile = live_row.tile_by_run_id['Shop 1']
        runs[0].status, runs[0].verdict = RunStatus.DONE, Verdict.SUCCESS
        with user:
            page._show_batch()
        assert list(live_row.tile_by_run_id) == ['Shop 1', 'Shop 2', 'Shop 3', 'Shop 4']
        assert live_row.tile_by_run_id['Shop 1'] is kept_tile
        for run in runs:
            run.status, run.verdict = RunStatus.DONE, Verdict.SUCCESS
        with user:
            page._show_batch()
        assert not live_row.tile_by_run_id
        assert not live_row.row.visible


async def test_way_back_goes_through_task(state: GuiState):
    """Из страницы прогона стрелка ведёт на страницу задачи, оттуда в список. Один прогон открывается сразу."""
    for name in ('Shop 1', 'Shop 2'):
        make_run(state, name)
    make_run(state, 'Lonely', batch_id='b2')
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        assert page.is_list_open
        with user:
            page.open_task('t1')
        assert page.run_id == 'Lonely'
        assert page.run_page.screen.image.props['src'] == '/run-pictures/Lonely/001.jpg'
        with user:
            page._leave_run()
        assert (page.run_id, page.batch_id, list_names(page.batch_view)) == (None, 'b2', ['Lonely'])
        with user:
            page._show_start(state.ai.run_by_id['Shop 1'])
            page.batch_view.live_row.tile_by_run_id['Shop 2'].screen._open()
        assert page.run_id == 'Shop 2'
        with user:
            page._leave_run()
        assert (page.batch_id, list_names(page.batch_view)) == ('b1', ['Shop 1', 'Shop 2'])
        [back] = [button for button in user.find(ui.button).elements if button.props.get('title') == 'All tasks']
        UserInteraction(user=user, elements={back}, target=None).click()
        assert (page.is_list_open, page.task_id) == (True, None)


async def test_runs_of_start_are_deleted_together(state: GuiState):
    """Весь запуск удаляется одной кнопкой, открывается предыдущий, без него — форма задачи."""
    make_run(state, 'Old')
    batch = [make_run(state, name, batch_id='b2', status=RunStatus.STOPPED) for name in ('Shop 1', 'Shop 2')]
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task('t1')
            await page._delete_runs(batch)
        assert (page.batch_id, list_names(page.batch_view), list(state.ai.run_by_id)) == ('b1', ['Old'], ['Old'])
        with user:
            page._open_run('Old')
        [title] = user.find('Delete this run…').elements
        UserInteraction(user=user, elements={title.parent_slot.parent}, target=None).click()
        await user.should_see('Its result and screenshots go too.')
        assert list(state.ai.run_by_id) == ['Old']
        user.find(kind=ui.button, content='Delete').click()
        await user.should_see('What to do')
        assert (page.is_form_open, state.ai.run_by_id) == (True, {})


async def test_run_of_earlier_start_is_deleted(state: GuiState):
    """Удалён прогон из прошлого запуска: открыты остальные прогоны того же запуска, а не последний запуск."""
    batch = [make_run(state, name, batch_id='b1', status=RunStatus.STOPPED) for name in ('Shop 1', 'Shop 2', 'Shop 3')]
    make_run(state, 'New', batch_id='b2', status=RunStatus.STOPPED)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task('t1', run_id='Shop 2')
            await page._delete_runs([batch[1]])
            # Второй щелчок по «Delete».
            await page._delete_runs([batch[1]])
        assert (page.batch_id, list_names(page.batch_view)) == ('b1', ['Shop 1', 'Shop 3'])


async def test_earlier_starts_are_chosen(state: GuiState):
    """Сто двадцать запусков по расписанию: таблица показывает последний, прежние в окне по полсотни."""
    for index in range(120):
        make_run(
            state, f'Shop {index}', batch_id=f'b{index}', status=RunStatus.DONE,
            verdict=Verdict.SUCCESS if index else Verdict.FAILED, cost_usd=0.01,
        )
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page._open_task_page('t1')
            assert list_names(page.batch_view) == ['Shop 119']
            assert not page.batch_view.facts.last_button.visible
            assert page.batch_view.facts.time_fact.text_label.text.startswith('ended ')
            page._show_shown_starts()
        lines = [element for element in user.client.elements.values() if 'start-line' in element.classes]
        assert len(lines) == 50
        user.find('Show more, 70 left').click()
        user.find('Show more, 20 left').click()
        lines = [element for element in user.client.elements.values() if 'start-line' in element.classes]
        assert [label.text for label in lines[-1].default_slot.children[1:]] == ['1\u00a0failed', '$0.010']
        UserInteraction(user=user, elements={lines[-1]}, target=None).trigger('click')
        assert (page.batch_id, list_names(page.batch_view)) == ('b0', ['Shop 0'])
        assert page.batch_view.facts.time_fact.text_label.text.startswith('started ')
        user.find('Show the last one').click()
        assert page.batch_id == 'b119'


@pytest.mark.parametrize(('durations', 'waiting_count', 'facts'), [
    ([], 4, ('4\u00a0wait', '')),
    ([60.0, 180.0], 5, ('About 5 min left', '5\u00a0wait')),
    ([20.0], 1, ('Under 1 min left', '1\u00a0waits')),
    ([20.0], 0, ('Needs you', '')),
])
async def test_money_and_time_of_start(state: GuiState, durations: list[float], waiting_count: int, facts: tuple[str, str]):
    """Остаток времени считается по законченным прогонам задачи, ждущие человека в него не входят."""
    for index, duration in enumerate(durations):
        make_run(state, f'Old {index}', batch_id='old', status=RunStatus.DONE, duration_s=duration)
    runs = [make_run(state, 'Asks', cost_usd=0.01)]
    ask(runs[0], text='Which code?')
    runs += [make_run(state, f'Next {index}', status=RunStatus.WAITING) for index in range(waiting_count)]
    view = BatchFacts(service=state.ai, on_show_last=lambda: None, on_show_starts=lambda: None)
    async with user_simulation(view.render) as user:
        await user.open('/')
        with user:
            view.show(runs=runs, is_last=True)
        assert (view.time_fact.title_label.text, view.time_fact.text_label.text) == facts
        assert (view.cost_fact.title_label.text, view.cost_fact.text_label.text) == ('$0.010', 'for the AI')
        assert view.done_fact.title_label.text == f'0 of {len(runs)} done'
        assert not view.plan_fact.box.visible


async def test_failures_stand_by_reason(state: GuiState):
    """Одна причина у двух прогонов и мёртвый прокси получают карточки с починкой, одинокая причина остаётся в строке."""
    proxy_text = 'The proxy of Shop 3 does not work: timeout. Check it or give the profile another one.'
    for name, text, is_by_ai in (
        ('Shop 1', 'The shop asked for a login', True),
        ('Shop 2', 'The shop asked for a login', True),
        ('Shop 3', proxy_text, False),
        ('Shop 4', 'The watch is sold out', True),
    ):
        make_run(state, name, status=RunStatus.DONE, verdict=Verdict.FAILED, verdict_reason=text, is_reason_by_ai=is_by_ai)
    make_run(state, 'Shop 5', status=RunStatus.DONE, verdict=Verdict.UNCLEAR, verdict_reason='The shop asked for a login', is_reason_by_ai=True)
    page = TasksPage(state)
    retried: list[list[str]] = []
    page.batch_view.failures.on_retry = lambda runs: retried.append([run.profile_name for run in runs])
    page.batch_view.failures.on_change_proxy = page.batch_view.failures.on_retry
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task('t1')
        groups = page.batch_view.failures.reasons.group(state.ai.list_batches('t1')[0])
        assert [(group.text, len(group.runs)) for group in groups] == [
            ('The shop asked for a login', 2),
            ('The proxy does not work: timeout', 1),
            ('The watch is sold out', 1),
        ]
        assert len(page.batch_view.failures.box.default_slot.children) == 2
        user.find('Try 2 again').click()
        user.find('Change proxy…').click()
        assert retried == [['Shop 1', 'Shop 2'], ['Shop 3']]


async def test_earlier_starts_are_counted(state: GuiState):
    """У задачи с тремя пусками их число стоит ссылкой рядом с временем, у единственного пуска его нет."""
    make_run(state, 'Now', status=RunStatus.DONE, verdict=Verdict.SUCCESS)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page._open_task_page('t1')
        button = page.batch_view.facts.starts_button
        assert not button.visible
        for name in ('first', 'second'):
            make_run(state, name, batch_id=name, status=RunStatus.DONE, created_at=utc_now() - timedelta(days=1))
        with user:
            page._show_batch()
        assert (button.visible, button.text) == (True, '3 starts')
        user.find('3 starts').click()
        await user.should_see('Starts of the task')


async def test_same_reason_has_one_button(state: GuiState):
    """Причина одна на всех: повтор в шапке, вторая такая же кнопка в карточке не нужна. Снимка нет, и серого места нет."""
    for index in range(3):
        make_run(
            state, f'Shop {index}', status=RunStatus.DONE, verdict=Verdict.FAILED, is_reason_by_ai=True,
            verdict_reason='The shop is closed', entries=[RunEntry(kind=EntryKind.PERSON, text='Buy bread')],
        )
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task('t1')
        assert page.task_header.main_button.text == 'Try 3 failed again'
        [card] = page.batch_view.failures.box.default_slot.children
        await user.should_see('The shop is closed')
        assert [element for element in card.descendants() if isinstance(element, ui.button)] == []
        assert not any('small-screen' in element.classes for element in card.descendants())


async def test_changed_proxy_offers_new_try(state: GuiState):
    """Прокси сменили из карточки: она больше не красная и сразу зовёт повторить. В строке причина та же, что в карточке."""
    text = 'Proxy http://ann:***@203.0.113.7:8080 does not work: 407 Proxy Authentication Required'
    make_run(state, 'Shop 1', status=RunStatus.DONE, verdict=Verdict.SUCCESS)
    make_run(state, 'Shop 2', status=RunStatus.DONE, verdict=Verdict.FAILED, verdict_reason=text)
    page = TasksPage(state)
    retried: list[list[str]] = []
    page.batch_view.failures.on_retry = lambda runs: retried.append([run.profile_name for run in runs])
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task('t1')
        [words] = [row['words'] for row in page.batch_view.table.table.rows if row['profile'] == 'Shop 2']
        assert words.startswith('The proxy does not work: ')
        assert 'http://' not in words
        await user.should_see(words)
        user.find('Change proxy…').click()
        await user.should_see('Proxy for ann')
        user.find(kind=ui.button, content='Use').click()
        await user.should_see('Proxy changed')
        await user.should_not_see('Change proxy…')
        user.find(kind=ui.button, content='Try again').click()
        assert retried == [['Shop 2']]


async def test_queue_says_nothing_under_finds(state: GuiState):
    """Цена уже найдена, и столбец зовётся Price: «Starts after…» в нём не стоит. До первой находки столбец общий."""
    first = make_run(state, 'Shop 1')
    make_run(state, 'Shop 2', status=RunStatus.WAITING, entries=[RunEntry(kind=EntryKind.PERSON, text='Buy bread')])
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task('t1')
        table = page.batch_view.table
        assert [row['words'] for row in table.table.rows] == ['Shop 1 sees the shop', 'Waits for its turn']
        first.status, first.verdict, first.result_by_name = RunStatus.DONE, Verdict.SUCCESS, {'price': '3 EUR'}
        with user:
            page._show_batch()
        assert table.values.names_by_kind['found'] == ['price']
        assert [row['words'] for row in table.table.rows] == ['', '']


@pytest.mark.parametrize(('is_by_ai', 'texts', 'count'), [
    (False, ['The browser of Shop 1 was closed', 'The browser of Shop 2 was closed'], 1),
    (True, ['The browser of Shop 1 was closed', 'The browser of Shop 2 was closed'], 2),
    (True, ['The page is empty', 'The page is empty.'], 2),
])
def test_only_same_reasons_are_joined(state: GuiState, is_by_ai: bool, texts: list[str], count: int):
    """Слова программы совпадают без имени профиля, слова модели только целиком."""
    runs = [
        make_run(
            state, f'Shop {index}', status=RunStatus.DONE, verdict=Verdict.FAILED,
            verdict_reason=text, is_reason_by_ai=is_by_ai,
        )
        for index, text in enumerate(texts, start=1)
    ]
    groups = FailureReasons(RunWords(state.ai)).group(runs)
    assert len(groups) == count
    if not is_by_ai:
        assert groups[0].text == 'The browser of Shop 1, Shop 2 was closed'


async def test_person_judges_unclear_run(state: GuiState):
    """«Is it right?» прямо в строке: слово человека сохранено, а лишние значения и пароли столбцами не стали."""
    password = {'password': 'k7-plum', 'city': 'Berlin'}
    unclear = make_run(
        state, 'Shop 1', status=RunStatus.DONE, verdict=Verdict.UNCLEAR, verdict_reason='The page is empty',
        text_by_name={'item': 'ring'} | password, secret_names=['password'],
    )
    make_run(
        state, 'Shop 2', status=RunStatus.DONE, verdict=Verdict.SUCCESS, result_by_name={'price': '3 EUR'},
        text_by_name={'item': 'watch'} | password, secret_names=['password'],
    )
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task('t1')
        table = page.batch_view.table
        assert table.values.names_by_kind == {'given': ['item'], 'found': ['price']}
        [row, _] = sorted(table.table.rows, key=lambda row: row['rank'])
        assert (row['button'], row['words'], row['given_0']) == ('check', 'The page is empty', 'ring')
        with user:
            press(page, name='Shop 1', button='failed')
        assert unclear.verdict is Verdict.FAILED
        assert AiService(state.manager).run_by_id['Shop 1'].verdict is Verdict.FAILED


@pytest.mark.parametrize(('address', 'content'), [
    ('/run-pictures/Shop%201/001.2.jpg', b'page'),
    # Скрипт или окно спросили прежний снимок шага, а его уже нарисовали заново.
    ('/run-pictures/Shop%201/001.jpg', b'page'),
    ('/run-pictures/Shop%201/001-closer.jpg', b'photo'),
    ('/run-pictures/Shop%201/002.jpg', None),
    ('/run-pictures/Shop%201/run.json', None),
    ('/run-pictures/gone/001.jpg', None),
])
def test_only_screenshots_have_address(state: GuiState, address: str, content: bytes | None):
    """По адресу отдаётся снимок прогона и ничего больше: рядом лежит файл с паролями."""
    run = make_run(state, 'Shop 1')
    [step] = [entry for entry in run.entries if entry.picture]
    step.picture, step.close_up = '001.2.jpg', '001-closer.jpg'
    (state.ai.get_run_folder(run) / step.picture).write_bytes(b'page')
    (state.ai.get_run_folder(run) / step.close_up).write_bytes(b'photo')
    app = FastAPI()
    RunPictures(state.ai).register(app)
    answer = TestClient(app).get(address)
    assert (answer.status_code, answer.content if content else None) == (200 if content else 404, content)


async def test_step_shows_what_it_looked_at(state: GuiState):
    """AI посмотрел на фото ближе: под строкой шага стоит этот крупный снимок и открывается, а рядом осталась страница."""
    make_run(state, 'Bike', entries=[
        RunEntry(kind=EntryKind.PERSON, text='Find my bike'),
        RunEntry(kind=EntryKind.STEP, text='click "Blue bike"', seen='Twelve ads', picture='001.1.jpg'),
        RunEntry(kind=EntryKind.STEP, text='look closer at img "Photo"', outcome='flat bar: yes', close_up='002-closer.jpg'),
        RunEntry(kind=EntryKind.STEP, text='click "Message"', seen='The ad of a bike', picture='002.1.jpg'),
    ])
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task('t1')
        run_page = page.run_page
        pictures = [element.props.get('src') for element in run_page.steps.box.descendants()]
        assert [picture for picture in pictures if picture] == ['/run-pictures/Bike/002-closer.jpg']
        assert run_page.screen.image.props['src'] == '/run-pictures/Bike/002.1.jpg'
        with user:
            run_page.steps.pick(2)
            assert run_page.screen.image.props['src'] == '/run-pictures/Bike/002-closer.jpg'
            run_page.details.show_files(run_page.run)
        assert run_page.details._list_pictures() == {
            '001.1.jpg': 'Twelve ads\nclick "Blue bike"',
            '002-closer.jpg': 'look closer at img "Photo"\nflat bar: yes',
            '002.1.jpg': 'The ad of a bike\nclick "Message"',
        }
        await user.should_see('3. The ad of a bike')


async def test_browser_that_opens_is_no_queue(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Очередь прошла, браузер ещё открывается: так и сказано, а в файле прогона этого нет."""
    seen: list[tuple[str, bool]] = []

    async def open_browser(run: AiRun, **_):
        page._refresh()
        seen.append((page.run_page.state_label.text, run.is_queued))
        raise ConnectionError('No browser here')

    monkeypatch.setattr(state.ai, '_open_browser', open_browser)
    monkeypatch.setattr(state.ai, '_raise_if_no_browser', lambda task, row_ids: None)
    monkeypatch.setattr(state.ai, 'raise_if_unready', lambda task, row_ids: None)
    monkeypatch.setattr(state.ai, '_get_source', lambda source_id: SimpleNamespace(name='AI', url='http://127.0.0.1:1', key='', source_id='s1'))
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            [run] = await state.ai.start(AiTask(prompt='Buy bread', model='cheap', uses_new_profiles=True, new_profiles=NewProfiles()))
            page.open_task(run.task_id)
            assert run.is_queued
            await wait_until(lambda: seen, 'браузер не открывали')
        assert seen == [('Opening the browser', False)]
        await wait_until(lambda: run.verdict, 'прогон не кончился')
    assert 'is_opening' not in run.model_dump_json()
    assert AiService(state.manager).run_by_id[run.run_id].status is RunStatus.FAILED
