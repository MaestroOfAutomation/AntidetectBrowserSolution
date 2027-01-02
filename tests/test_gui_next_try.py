from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from nicegui import ui
from nicegui.testing import User, user_simulation

from antidetect.ai.catalog import ModelCatalog
from antidetect.ai.structures import (
    AiRun,
    AiTask,
    EntryKind,
    NewProfiles,
    RunEntry,
    RunStatus,
    ValueSource,
    Verdict,
)
from antidetect.gui.constants import MAYBE_SENT_TEXT
from antidetect.gui.state import GuiState
from antidetect.gui.tasks import TasksPage
from antidetect.manager import ProfileManager
from antidetect.structures import AiSource, Profile
from tests.conftest import wait_until
from tests.test_gui_extension_page import pick_menu, press_last


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> GuiState:
    """Приложение с нейросетью и тремя профилями, прогон удаётся сразу и браузер не открывает."""
    monkeypatch.setattr(ModelCatalog, 'fetch', AsyncMock(return_value=[]))
    state = GuiState(ProfileManager(tmp_path / 'data'))
    for name in ('ann', 'bob', 'eve'):
        state.manager.store.save_profile(Profile(profile_id=name, name=name))
    state.ai.save_source(AiSource(source_id='s1', name='Venice', url='https://ai.example/v1', key='k', model='cheap'))

    async def run_job(run: AiRun, **options):
        run.status = RunStatus.DONE
        run.verdict = Verdict.SUCCESS
        state.ai._save_run(run)

    monkeypatch.setattr(state.ai, '_run_job', run_job)
    monkeypatch.setattr('antidetect.ai.service.ChromeSetup.check_browser', lambda setup, browser: None)

    return state


def save_task(state: GuiState, **changes) -> AiTask:
    """Задача в трёх профилях."""
    fields = {
        'task_id': 't1',
        'prompt': 'Log in with {email} and {password}',
        'profile_ids': ['ann', 'bob', 'eve'],
        'source_id': 's1',
        'model': 'cheap',
        'text_by_name_by_profile': {
            name: {'email': f'{name}@mail.example', 'password': 'Old-1'}
            for name in ('ann', 'bob', 'eve')
        },
    }
    task = AiTask(**(fields | changes))
    state.ai.save_task(task)

    return task


def save_run(state: GuiState, name: str, verdict: Verdict, **changes) -> AiRun:
    """Законченный прогон одного запуска."""
    task = state.ai.task_by_id['t1']
    fields = {
        'run_id': f'{name}-1',
        'task_id': 't1',
        'batch_id': 'b1',
        'profile_id': name,
        'profile_name': name,
        'row_id': name,
        'model': 'cheap',
        'status': RunStatus.DONE,
        'verdict': verdict,
        'verdict_reason': f'{name} saw a wrong page',
        'source_by_name': {'email': ValueSource(), 'password': ValueSource()},
        'text_by_name': task.text_by_name_by_profile.get(name, {}),
        'cost_usd': 0.01,
        'entries': [
            RunEntry(kind=EntryKind.PERSON, text=task.prompt),
            RunEntry(kind=EntryKind.STEP, text='open shop.example'),
        ],
    }
    run = AiRun(**(fields | changes))
    state.ai._save_run(run)

    return run


def find_input(user: User, name: str) -> ui.input:
    """Поле значения в диалоге."""
    return next(
        element
        for element in user.find(kind=ui.input).elements
        if element.props.get('aria-label') == name
    )


def list_titles(box: ui.element) -> list[str]:
    """Кнопки со словами."""
    return [button.text for button in box.descendants() if isinstance(button, ui.button) and button.text]


async def test_wrong_password_is_corrected_in_place(state: GuiState):
    """Прогон не вошёл: человек правит пароль прямо тут, на место прогона встаёт новая попытка, прежняя рядом."""
    save_task(state)
    save_run(state, 'bob', verdict=Verdict.SUCCESS)
    run = save_run(state, 'ann', verdict=Verdict.FAILED)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_tab('tasks')
            page.open_task('t1', run_id=run.run_id)
        assert list_titles(page.run_page.button_box) == ['Edit task']
        with user:
            find_input(user, 'password').set_value('New-2')
        user.find(kind=ui.button, content='Try again').click()
        await wait_until(lambda: page.run_id != run.run_id, 'новая попытка не открылась')
        next_run = state.ai.run_by_id[page.run_id]
        assert next_run.text_by_name == {'email': 'ann@mail.example', 'password': 'New-2'}
        assert state.ai.task_by_id['t1'].get_typed_text(row_id='ann', name='password') == 'New-2'
        await wait_until(lambda: not state.ai.is_busy(next_run), 'прогон не кончился')
        with user:
            page._refresh()
        await user.should_see('Try 2 of 2')
        await user.should_see('Success')
        # Кнопка одна: после удачи начать заново, у прежней попытки нет ни одной.
        assert list_titles(page.run_page.button_box) == ['Try again']
        user.find('The one before: Failed').click()
        await user.should_see('Try 1 of 2')
        assert not list_titles(page.run_page.button_box)
        assert not page.run_page.talk_box.visible
        user.find('The last one: Success').click()
        assert page.run_id == next_run.run_id


@pytest.mark.parametrize(('has_values', 'verdict', 'is_asked'), [
    (False, Verdict.FAILED, False),
    (True, Verdict.FAILED, True),
    # Форма могла уйти: сначала предупреждение, даже когда править нечего.
    (False, Verdict.UNCLEAR, True),
])
async def test_question_only_when_needed(state: GuiState, has_values: bool, verdict: Verdict, is_asked: bool):
    """Без значений и без сомнений новая попытка начинается одним нажатием. Она одна, и кнопка только в шапке."""
    save_task(state, **({} if has_values else {'prompt': 'Buy bread', 'text_by_name_by_profile': {}}))
    save_run(state, 'bob', verdict=Verdict.SUCCESS)
    save_run(state, 'ann', verdict=verdict)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task('t1')
        row_by_id = {row['run_id']: row for row in page.batch_view.table.table.rows}
        assert row_by_id['bob-1']['button'] == ''
        is_unclear = verdict is Verdict.UNCLEAR
        assert row_by_id['ann-1']['button'] == ('check' if is_unclear else '')
        assert ('retry' in [item['name'] for item in row_by_id['ann-1']['menu']]) is True
        assert page.task_header.main_button.text == ('Start 3 runs' if is_unclear else 'Try 1 failed again')
        with user:
            page._ask_retry(state.ai.run_by_id['ann-1'])
        if is_asked:
            await user.should_see('Try again in ann?')
            assert len(state.ai.run_by_id) == 2
        else:
            await wait_until(lambda: 'ann-1' not in [row['run_id'] for row in page.batch_view.table.table.rows], 'строка прежняя')
            assert [run.profile_id for run in state.ai.list_batches('t1')[0]] == ['bob', 'ann']
        if verdict is Verdict.UNCLEAR:
            await user.should_see(MAYBE_SENT_TEXT)


async def test_unclear_runs_wait_for_word(state: GuiState):
    """Два не удались, один непонятен: кнопка берёт два, непонятный ждёт в меню со своим предупреждением."""
    save_task(state, prompt='Buy bread', text_by_name_by_profile={})
    runs = [
        save_run(state, name, verdict=verdict)
        for name, verdict in (('ann', Verdict.FAILED), ('bob', Verdict.UNCLEAR), ('eve', Verdict.FAILED))
    ]
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task('t1')
        assert page.task_header.main_button.text == 'Try 2 failed again'
        pick_menu(user, 'Try 1 unclear again…')
        await user.should_see(MAYBE_SENT_TEXT)
        user.find(kind=ui.button, content='Cancel').click()
        assert len(state.ai.run_by_id) == 3
        user.find('Try 2 failed again').click()
        press_last(user, 'Try 2 again')
        await wait_until(lambda: len(state.ai.run_by_id) == 5, 'попытки не начались')
        shown = state.ai.list_batches('t1')[0]
        assert [run.profile_id for run in shown] == ['ann', 'bob', 'eve']
        assert shown[1] is runs[1]
        # Деньги прежних попыток из итога не пропадают.
        assert state.ai.calculate_cost(shown) == pytest.approx(0.03)
        await user.should_see('$0.03')


async def test_start_again_runs_same_rows(state: GuiState):
    """Всё удалось: главная кнопка спрашивает и начинает всю задачу заново, с профилями из её формы."""
    save_task(state, prompt='Buy bread', text_by_name_by_profile={})
    for name in ('ann', 'bob'):
        save_run(state, name, verdict=Verdict.SUCCESS)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task('t1')
        user.find(kind=ui.button, content='Start 3 runs').click()
        await user.should_see('Start 3 runs?')
        with user:
            await page._start_task('t1')
        new_batch, old_batch = state.ai.list_batches('t1')
        assert [run.profile_id for run in new_batch] == ['ann', 'bob', 'eve']
        assert all(run.first_run_id == '' for run in new_batch)
        assert [run.run_id for run in old_batch] == ['ann-1', 'bob-1']
        assert page.batch_id == new_batch[0].batch_id
        assert state.ai.task_by_id['t1'].profile_ids == ['ann', 'bob', 'eve']


async def test_start_again_says_what_is_missing(state: GuiState):
    """Начать нельзя: человек оказывается в форме, причина рядом с кнопкой."""
    save_task(state, text_by_name_by_profile={})
    save_run(state, 'ann', verdict=Verdict.SUCCESS)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task('t1')
            await page._start_shown_again()
        assert page.is_form_open
        await user.should_see('{email} has no value')


async def test_failed_runs_go_to_new_profiles(state: GuiState):
    """Задача делает новые профили: неудачные можно начать и в новых, через форму."""
    save_task(
        state, prompt='Sign up', text_by_name_by_profile={}, uses_new_profiles=True, profile_ids=[],
        new_profiles=NewProfiles(count=3),
    )
    for index, name in enumerate(('ann', 'bob', 'eve')):
        verdict = Verdict.SUCCESS if name == 'bob' else Verdict.FAILED
        save_run(state, name, verdict=verdict, row_id=f'new-{index + 1}')
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task('t1')
        user.find('Try 2 failed again').click()
        await user.should_see('In new profiles…')
        user.find('In new profiles…').click()
        await user.should_see('Start 2 runs')
        assert page.form.list_row_ids() == ['new-1', 'new-3']


async def test_deleted_run_takes_its_tries_along(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Удаление места: прежняя неудача не возвращается в пачку, Undo вернёт обе попытки."""
    save_task(state, prompt='Buy bread', text_by_name_by_profile={})
    first = save_run(state, 'ann', verdict=Verdict.FAILED)
    save_run(state, 'bob', verdict=Verdict.SUCCESS)
    page = TasksPage(state)
    undos: list[str] = []
    monkeypatch.setattr(page, '_offer_undo', lambda text, trash_ids: undos.append(f'{text} {len(trash_ids)}'))
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task('t1')
            next_run = state.ai.try_again(first)
            await wait_until(lambda: not state.ai.is_busy(next_run), 'прогон не кончился')
            await page._delete_runs([next_run])
        assert [[run.run_id for run in runs] for runs in state.ai.list_batches('t1')] == [['bob-1']]
        assert undos == ['1 run is in the trash. 1']
        assert list(state.ai.run_by_id) == ['bob-1']
        assert [row['run_id'] for row in page.batch_view.table.table.rows] == ['bob-1']
