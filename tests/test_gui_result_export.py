"""Окно «Export the results»: какие прогоны и поля попадают в файл и что запоминается до следующего раза."""

import json
from datetime import timedelta
from pathlib import Path

import pytest
from nicegui import ui
from nicegui.testing import User, UserInteraction, user_simulation

from antidetect.ai.catalog import ModelCatalog
from antidetect.ai.constants import TASK_FILE
from antidetect.ai.structures import (
    AiRun,
    AiTask,
    EntryKind,
    ModelInfo,
    ResultChoice,
    ResultFormat,
    RunEntry,
    RunStatus,
    Verdict,
)
from antidetect.gui.constants import RESULT_SECRET_TEXT
from antidetect.gui.result_export import ResultExport
from antidetect.gui.state import GuiState
from antidetect.gui.tasks import TasksPage
from antidetect.manager import ProfileManager
from tests.conftest import wait_until
from tests.test_gui_cookies import find_button
from tests.test_gui_extension_page import pick_menu

NAMES = ('ann', 'bob', 'kim')


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> GuiState:
    """Приложение с задачей, которая завела три учётки."""
    async def fetch(self: ModelCatalog, url: str, key: str) -> list[ModelInfo]:
        return []

    monkeypatch.setattr(ModelCatalog, 'fetch', fetch)
    state = GuiState(ProfileManager(tmp_path / 'data'))
    state.ai.save_task(AiTask(task_id='0000000a', prompt='Sign up with {email}', name='Shop: Berlin'))
    for name in NAMES:
        save_run(state, name=name)

    return state


def save_run(state: GuiState, name: str, task_id: str = '0000000a', **found: str) -> AiRun:
    """Удачный прогон с почтой, паролем и номером учётки."""
    run = AiRun(
        run_id=name,
        task_id=task_id,
        profile_id=name,
        profile_name=f'Shop {name}',
        model='small',
        status=RunStatus.DONE,
        verdict=Verdict.SUCCESS,
        text_by_name={'email': f'{name}@mail.example', 'password': f'Kq7-{name}'},
        result_by_name=found or {'account': f'A-{name}'},
        entries=[RunEntry(kind=EntryKind.PERSON, text='Sign up with {email}')],
    )
    state.ai._save_run(run)

    return run


def select(page: TasksPage, *names: str):
    """Отметить прогоны в таблице, как это делают галочки."""
    page.results.table.selected = [{'run_id': name} for name in names]
    page.results.show_bulk_bar()


def press(user: User, title: str):
    """Нажать поле с этой надписью."""
    [button] = [button for button in user.find(ui.button).elements if button.text == title and 'field-pick' in button.classes]
    UserInteraction(user=user, elements={button}, target=None).click()


def list_pressed(user: User) -> dict[str, str]:
    """Номер каждого нажатого поля, по порядку в файле."""
    numbers = {
        button.text: next(label.text for label in button.descendants() if isinstance(label, ui.label))
        for button in user.find(ui.button).elements
        if {'field-pick', 'pressed'} <= set(button.classes)
    }

    return dict(sorted(numbers.items(), key=lambda line: int(line[1])))


async def open_results(user: User, page: TasksPage):
    """Открыть вкладку Results."""
    await user.open('/')
    with user:
        page.open_tab('results')


async def test_selected_runs_and_fields_go_into_file(state: GuiState):
    """Отмечены два прогона из трёх и нажаты два поля: в файле две строки, поля в порядке нажатия."""
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await open_results(user, page)
        assert find_button(user, 'Export 3…').enabled
        select(page, 'ann', 'kim')
        user.find('Export…').click()
        await user.should_see('Export the results')
        assert list_pressed(user) == {'profile': '1', 'email': '2', 'password': '3', 'account': '4', 'outcome': '5'}
        user.find('No fields').click()
        assert not find_button(user, 'Download').enabled
        assert not find_button(user, 'Copy').enabled
        press(user, 'account')
        press(user, 'email')
        user.find('Lines').click()
        assert list_pressed(user) == {'account': '1', 'email': '2'}
        assert find_button(user, 'Copy').props['data-copy-note'] == 'Copied 2 runs'
        user.find('Download').click()
        saved = await user.download.next()
    assert set(saved.text.splitlines()) == {'A-ann:ann@mail.example', 'A-kim:kim@mail.example'}


async def test_all_runs_instead_of_selected(state: GuiState):
    """В окне можно передумать и взять все прогоны, нажатые поля при этом не сбиваются."""
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await open_results(user, page)
        select(page, 'ann')
        user.find('Export…').click()
        await user.should_see('1 selected')
        press(user, 'password')
        user.find('All 3 shown').click()
        assert list_pressed(user) == {'profile': '1', 'email': '2', 'account': '3', 'outcome': '4'}
        assert len(find_button(user, 'Copy').props['data-copy'].splitlines()) == 4


async def test_password_is_hidden_until_download(state: GuiState):
    """В окне вместо пароля точки и предупреждение, сам пароль уходит только в файл и в буфер."""
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await open_results(user, page)
        user.find('Export 3…').click()
        await user.should_see(RESULT_SECRET_TEXT)
        await user.should_not_see('Kq7-ann')
        assert 'Kq7-ann' in find_button(user, 'Copy').props['data-copy']
        press(user, 'password')
        await user.should_not_see(RESULT_SECRET_TEXT)
        assert 'Kq7-ann' not in find_button(user, 'Copy').props['data-copy']


async def test_choice_stays_for_task(state: GuiState):
    """Поля, формат и разделитель прошлой выгрузки уже стоят в следующей, и после перезапуска тоже."""
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await open_results(user, page)
        user.find('Export 3…').click()
        await user.should_see('Export the results')
        press(user, 'profile')
        user.find('Lines').click()
        user.find(';').click()
        user.find('Copy').click()
    task_path = next(state.manager.store.data_path.rglob(f'0000000a/{TASK_FILE}'))
    saved = AiTask.model_validate_json(task_path.read_text(encoding='utf-8')).result_choice
    assert saved == ResultChoice(columns=['email', 'password', 'found: account'], file_format=ResultFormat.LINES, separator=';')
    export = ResultExport(service=state.ai, runs=[*state.ai.run_by_id.values()], selected_runs=[])
    assert export.choice == saved


def test_field_that_runs_lack_is_not_forgotten(state: GuiState):
    """Прогон без номера учётки не вычёркивает этот номер из выбора задачи, а новый ответ сам входит в обычный набор."""
    task = state.ai.task_by_id['0000000a']
    task.result_choice.columns = ['email', 'found: account']
    export = ResultExport(service=state.ai, runs=[save_run(state, name='eve', city='Oslo')], selected_runs=[])
    assert export.choice.columns == ['email']
    export._remember()
    assert task.result_choice.columns == ['email', 'found: account']
    task.result_choice.columns = []
    export = ResultExport(service=state.ai, runs=[*state.ai.run_by_id.values()], selected_runs=[])
    assert set(export.choice.columns) == {'profile', 'email', 'password', 'found: account', 'found: city', 'outcome'}
    export._remember()
    assert task.result_choice.columns == []


async def test_hidden_run_does_not_stay_selected(state: GuiState):
    """Прогон, который скрыл поиск, больше не отмечен: он не попадёт в файл незаметно."""
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await open_results(user, page)
        select(page, 'ann', 'kim')
        user.find(kind=ui.input, content='Search').type('kim@')
        await user.should_see('Export 1…')
        assert [row['run_id'] for row in page.results.table.selected] == ['kim']
        with user:
            page._refresh()
        assert [row['run_id'] for row in page.results.table.selected] == ['kim']


async def test_runs_of_several_tasks(state: GuiState):
    """Прогоны двух задач: в файле поля обеих, выбор ни одной не запоминается."""
    state.ai.save_task(AiTask(task_id='0000000b', prompt='Find the price'))
    save_run(state, name='eve', task_id='0000000b', price='749 €')
    export = ResultExport(service=state.ai, runs=[*state.ai.run_by_id.values()], selected_runs=[])
    assert export.choice.columns[-3:] == ['found: account', 'found: price', 'outcome']
    assert export._generate_file_name() == 'ai-automation.csv'
    export.choice.columns = ['email']
    export._remember()
    assert not any(task.result_choice.columns for task in state.ai.task_by_id.values())


@pytest.mark.parametrize(('name', 'file_format', 'file_name'), [
    ('Sofas in Berlin', ResultFormat.EXCEL, 'sofas-in-berlin.xlsx'),
    ('../<b>Кафе</b> №1', ResultFormat.JSON, 'b-кафе-b-1.json'),
    ('', ResultFormat.CSV, 'ai-automation.csv'),
    ('№', ResultFormat.LINES, 'ai-automation.txt'),
])
def test_name_of_file(state: GuiState, name: str, file_format: ResultFormat, file_name: str):
    """Файл назван по задаче, и такое имя годится для любой системы."""
    state.ai.task_by_id['0000000a'].name = name
    export = ResultExport(service=state.ai, runs=[*state.ai.run_by_id.values()], selected_runs=[])
    export.choice.file_format = file_format
    assert export._generate_file_name() == file_name


async def test_no_runs_no_export(state: GuiState):
    """Когда показывать нечего, кнопки нет, а таблица говорит, чего не нашла."""
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await open_results(user, page)
        user.find(kind=ui.input, content='Search').type('nobody')
        await user.should_see('No result matches "nobody".')
        await user.should_not_see('Export 0…')


async def test_preview_shows_first_runs(state: GuiState):
    """Под полями видно начало файла: первые три прогона, без паролей."""
    save_run(state, name='eve')
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await open_results(user, page)
        user.find('Export 4…').click()
        await user.should_see('Export the results')
        user.find('JSON').click()
        [preview] = [label for label in user.find(ui.label).elements if 'export-preview' in label.classes]
    assert [record['password'] for record in json.loads(preview.text)] == ['••••••••'] * 3


@pytest.mark.parametrize(('names', 'title', 'left_names'), [
    (('ann',), 'Delete this run?', ['bob', 'kim']),
    (('ann', 'kim'), 'Delete these 2 runs?', ['bob']),
])
async def test_selected_runs_are_deleted(state: GuiState, names: tuple[str, ...], title: str, left_names: list[str]):
    """Прогоны со снимками копятся: отмеченные удаляются разом, вопрос говорит, сколько места они занимают."""
    page = TasksPage(state)
    folder = state.ai.get_run_folder(state.ai.run_by_id['ann'])
    (folder / '001.jpg').write_bytes(bytes(3_000_000))
    async with user_simulation(page.render) as user:
        await open_results(user, page)
        await user.should_not_see('Delete')
        select(page, *names)
        user.find('Delete…').click()
        await user.should_see(title)
        await user.should_see('screenshots go too, 3 MB on the disk')
        await user.should_not_see('is stopped first')
        button = find_button(user, 'Delete')
        UserInteraction(user=user, elements={button}, target=None).click()
        await wait_until(lambda: sorted(state.ai.run_by_id) == left_names, 'прогоны не удалены')
        await wait_until(lambda: not folder.exists(), 'снимки остались')


async def test_working_run_is_stopped_before_delete(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Отмечен прогон, который ещё работает: вопрос предупреждает, что он остановится."""
    monkeypatch.setattr(state.ai, 'is_busy', lambda run: run.run_id == 'ann')
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await open_results(user, page)
        select(page, 'ann')
        user.find('Delete…').click()
        await user.should_see('What still works is stopped first.')


def add_later_runs(state: GuiState, **changes) -> list[AiRun]:
    """Неудача ann, затем удача ann и неясный прогон bob."""
    ann = state.ai.run_by_id['ann']
    failed = ann.model_copy(update={
        'run_id': 'ann-old',
        'verdict': Verdict.FAILED,
        'verdict_reason': 'The password is wrong',
        'result_by_name': {},
        'created_at': ann.created_at - timedelta(hours=1),
    } | changes)
    state.ai._save_run(failed)
    state.ai.run_by_id['bob'].verdict = Verdict.UNCLEAR
    state.ai.run_by_id['bob'].verdict_reason = 'The page did not say it'

    return [*state.ai.run_by_id.values()]


def test_last_run_of_each_profile(state: GuiState):
    """Прежняя неудача профиля в файл не идёт, у остальных стоят исход и причина."""
    runs = add_later_runs(state)
    export = ResultExport(service=state.ai, runs=runs)
    assert sorted(run.run_id for run in export.runs) == ['ann', 'bob', 'kim']
    assert export.choice.columns[-2:] == ['outcome', 'reason']
    records = {line['profile']: (line['outcome'], line['reason']) for line in export.table.lines}
    assert records == {
        'Shop ann': ('success', ''),
        'Shop bob': ('unclear', 'The page did not say it'),
        'Shop kim': ('success', ''),
    }
    export = ResultExport(service=state.ai, runs=runs, selected_runs=[state.ai.run_by_id['ann-old']])
    assert [run.run_id for run in export.runs] == ['ann-old']


@pytest.mark.parametrize(('changes', 'names'), [
    ({'status': RunStatus.STOPPED, 'verdict': None}, ['first']),
    ({'status': RunStatus.FAILED, 'verdict': Verdict.FAILED}, ['first']),
    ({'status': RunStatus.STOPPED, 'verdict': Verdict.UNCLEAR, 'entries': [RunEntry(kind=EntryKind.STEP, text='open')]}, ['second']),
])
def test_run_without_begin_hides_no_result(state: GuiState, changes: dict, names: list[str]):
    """Второй прогон остановили в очереди или не пустил прокси: заказ первого остаётся в файле. Начатый его заменяет."""
    state.ai.run_by_id.clear()
    first = save_run(state, 'first', order='A-103')
    second = save_run(state, 'second')
    first.profile_id = second.profile_id = 'ann'
    second.created_at = first.created_at + timedelta(minutes=5)
    second.result_by_name = {}
    for name, value in changes.items():
        setattr(second, name, value)
    export = ResultExport(service=state.ai, runs=[second, first])
    assert [run.run_id for run in export.runs] == names
    assert [run.run_id for run in ResultExport(service=state.ai, runs=[second]).runs] == ['second']


def test_history_of_schedule_goes_whole(state: GuiState):
    """Задача по расписанию копит цены месяца: в файле все прогоны."""
    runs = add_later_runs(state, is_planned=True)
    assert len(ResultExport(service=state.ai, runs=runs).runs) == 4


async def test_switch_of_last_runs(state: GuiState):
    """Переключатель виден, только когда он что-то меняет, и говорит, сколько прогонов попадёт в файл."""
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await open_results(user, page)
        user.find('Export 3…').click()
        await user.should_see('All 3 shown')
        await user.should_not_see('Only the last run of each profile')
    add_later_runs(state)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await open_results(user, page)
        user.find('Export 4…').click()
        await user.should_see('3 of 4 runs')
        user.find('Only the last run of each profile').click()
        await user.should_see('4 of 4 runs')
        assert len(find_button(user, 'Copy').props['data-copy'].splitlines()) == 5


async def test_rare_fields_wait_under_link(state: GuiState):
    """Сразу видны исход, причина и время, остальное под «More fields». Выбранное прежде раскрывает их само."""
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await open_results(user, page)
        user.find('Export 3…').click()
        await user.should_see('outcome')
        await user.should_see('started')
        await user.should_not_see('last page')
        user.find('More fields').click()
        press(user, 'last page')
        user.find('Copy').click()
        user.find('Close').click()
        user.find('Export 3…').click()
        await user.should_see('last page')


async def test_lines_have_no_outcome(state: GuiState):
    """Строки «почта:пароль» уходят в другую программу: исход к ним не приписан, а в таблицу возвращается."""
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await open_results(user, page)
        user.find('Export 3…').click()
        await user.should_see('outcome')
        user.find('Lines').click()
        assert 'outcome' not in list_pressed(user)
        user.find('CSV').click()
        assert 'outcome' in list_pressed(user)
        press(user, 'profile')
        user.find('Lines').click()
        assert list(list_pressed(user)) == ['email', 'password', 'account']


async def test_export_of_shown_start(state: GuiState):
    """Из прогонов задачи в файл два нажатия: «⋮» → «Export the results…», выбран только этот пуск."""
    for name in NAMES:
        state.ai.run_by_id[name].batch_id = 'b2' if name == 'kim' else 'b1'
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_start(state.ai.run_by_id['ann'])
        pick_menu(user, 'Export the results…')
        await user.should_see('All 2 shown')
