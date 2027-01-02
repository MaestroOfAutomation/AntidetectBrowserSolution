from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from nicegui import ui
from nicegui.testing import UserInteraction, user_simulation

from antidetect.ai.forecast import RunForecast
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
from antidetect.gui.batch_view import BatchView, RunCard
from antidetect.gui.run_pictures import RunPictures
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
    """Имена карточек в том порядке, в каком они стоят на странице."""
    name_by_box = {card.box: card.run.profile_name for card in view.card_by_run_id.values()}

    return [name_by_box[box] for box in view.grid.default_slot.children]


async def test_runs_that_wait_for_person_stand_first(state: GuiState):
    """Пять прогонов: сначала вопросы, старший первым, очередь одной строкой, ответ уходит прямо с карточки."""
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
        assert list_names(page.batch_view) == ['Shop 3', 'Shop 2', 'Shop 1', 'Shop 5']
        for text in ('Which code?', 'Shop 1 sees the shop', 'price: 3 EUR', 'Waits for its turn: Shop 4'):
            await user.should_see(text)
        user.find(kind=ui.button, content='Yes').click()
        field = page.batch_view.card_by_run_id['Shop 2'].answer_box.descendants()
        [text_input] = [element for element in field if isinstance(element, ui.textarea)]
        with user:
            text_input.set_value('482913')
            page.batch_view.card_by_run_id['Shop 2'].message_field._send(text_input)
        assert said == [('Shop 3', 'Yes'), ('Shop 2', '482913')]
        with user:
            page.batch_view.filter.segments._pick('asking')
        assert list_names(page.batch_view) == ['Shop 3', 'Shop 2']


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
            view = page.batch_view
            assert not view.same_box.visible
            field = view.card_by_run_id['Shop 0'].message_field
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
            field._send(SimpleNamespace(value='sand', set_value=print))
        assert view.same_label.text == '1 more run asks the same.'


async def test_answer_in_card_is_not_disturbed(state: GuiState):
    """Человек набирает ответ, а соседние прогоны идут дальше: его поле и слова остаются теми же."""
    runs = [make_run(state, name) for name in ('Shop 1', 'Shop 2', 'Shop 3')]
    ask(runs[1], text='Which code?', minutes_ago=1.0)
    ask(runs[2], text='Which city?')
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task('t1')
        card: RunCard = page.batch_view.card_by_run_id['Shop 3']
        [text_input] = [element for element in card.answer_box.descendants() if isinstance(element, ui.textarea)]
        with user:
            text_input.set_value('Ber')
            runs[1].status = RunStatus.RUNNING
            runs[0].entries.append(RunEntry(kind=EntryKind.STEP, text='click', seen='The cart'))
            state.ai.mark_changed()
            page._refresh()
        assert list_names(page.batch_view) == ['Shop 3', 'Shop 1', 'Shop 2']
        assert text_input in card.answer_box.descendants()
        assert (text_input.value, state.draft_by_run['Shop 3']) == ('Ber', 'Ber')


async def test_run_opens_from_its_card(state: GuiState):
    """Из карточки в прогон и стрелкой назад, запуск из одного прогона открывается сразу им."""
    make_run(state, 'Shop 1')
    make_run(state, 'Shop 2')
    make_run(state, 'Lonely', batch_id='b2')
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task('t1')
        assert page.run_id == 'Lonely'
        assert page.run_page.screen.image.props['src'] == '/run-pictures/Lonely/001.jpg'
        with user:
            page._pick_run(SimpleNamespace(value='b1'))
        picture, *_ = [element for element in page.batch_view.card_by_run_id['Shop 2'].box.descendants() if element.tag == 'button']
        UserInteraction(user=user, elements={picture}, target=None).trigger('click')
        assert page.run_id == 'Shop 2'
        with user:
            page._open_batch('b1')
        assert (page.run_id, list_names(page.batch_view)) == (None, ['Shop 1', 'Shop 2'])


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
        assert (page.run_id, list(state.ai.run_by_id)) == ('Old', ['Old'])
        [title] = user.find('Delete this run…').elements
        UserInteraction(user=user, elements={title.parent_slot.parent}, target=None).click()
        await user.should_see('Its result and screenshots go too.')
        assert list(state.ai.run_by_id) == ['Old']
        user.find(kind=ui.button, content='Delete').click()
        await user.should_see('Say in your words')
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


async def test_board_of_big_start_grows_by_hand(state: GuiState):
    """Семьдесят прогонов: сначала шестьдесят карточек, остальные по кнопке."""
    for index in range(70):
        make_run(state, f'Shop {index}', status=RunStatus.DONE)
    view = BatchView(state=state, on_open=print, on_retry=print)
    async with user_simulation(view.render) as user:
        await user.open('/')
        with user:
            view.show(state.ai.list_batches('t1')[0])
        assert len(view.card_by_run_id) == 60
        user.find('Show 10 more of 10').click()
        assert len(view.card_by_run_id) == 70


@pytest.mark.parametrize(('durations', 'waiting_count', 'summary'), [
    ([], 4, '$0.010'),
    ([60.0, 180.0], 5, '$0.010 · about 5 min left'),
    ([20.0], 1, '$0.010 · under 1 min left'),
    ([20.0], 0, '$0.010'),
])
def test_money_and_time_of_start(state: GuiState, durations: list[float], waiting_count: int, summary: str):
    """Остаток времени считается по законченным прогонам задачи, ждущие человека в него не входят."""
    ended = [make_run(state, f'Old {index}', status=RunStatus.DONE, duration_s=duration) for index, duration in enumerate(durations)]
    asking = make_run(state, 'Asks', status=RunStatus.ASKING, cost_usd=0.01)
    waiting = [make_run(state, f'Next {index}', status=RunStatus.WAITING) for index in range(waiting_count)]
    view = BatchView(state=state, on_open=print, on_retry=print)
    assert view.generate_summary(runs=[asking, *waiting], forecast=RunForecast([*ended, asking, *waiting]), parallel=2) == summary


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
