from pathlib import Path

import pytest
from nicegui import ui
from nicegui.testing import user_simulation

from antidetect.ai.catalog import ModelCatalog
from antidetect.ai.service import AiService
from antidetect.ai.structures import AiTask, ModelInfo
from antidetect.gui.state import GuiState
from antidetect.gui.tasks import TasksPage
from antidetect.manager import ProfileManager
from antidetect.structures import AiSource, Profile


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> GuiState:
    """Два профиля, подключённый ИИ и одна задача."""
    async def fetch(self: ModelCatalog, url: str, key: str) -> list[ModelInfo]:
        return [ModelInfo('cheap', 'Cheap', task_cost_usd=0.001, can_see=True, is_private=True)]

    monkeypatch.setattr(ModelCatalog, 'fetch', fetch)
    state = GuiState(ProfileManager(tmp_path / 'data'))
    for name in ('ann', 'bob'):
        state.manager.store.save_profile(Profile(profile_id=name, name=name))
    state.ai.save_source(AiSource(source_id='s1', name='AI', url='http://ai.example/v1', key='k', model='cheap'))
    state.ai.save_task(AiTask(task_id='t1', prompt='Log in with {email}', profile_ids=['ann'], source_id='s1', model='cheap'))

    return state


async def test_undo_brings_text_back(state: GuiState):
    """Текст стёрли и записали другой: он записан сам, Undo возвращает прежний, и в форме, и в файле."""
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(state.ai.task_by_id['t1'])
        assert (page.form.save_status.label.text, page.form.save_status.undo_button.visible) == ('Saved', False)
        for text in ('B', 'Buy', 'Buy {bread}'):
            page.form.prompt_input.set_value(text)
            with user:
                page._refresh()
        assert AiService(state.manager).task_by_id['t1'].prompt == 'Buy {bread}'
        # Слова, набранные с остановками, это один шаг.
        user.find('Undo').click()
        assert page.form.prompt_input.value == 'Log in with {email}'
        assert AiService(state.manager).task_by_id['t1'].prompt == 'Log in with {email}'
        assert not page.form.save_status.undo_button.visible


async def test_undo_goes_step_by_step(state: GuiState):
    """Сменили профили, потом имя: каждый Undo возвращает одно."""
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(state.ai.task_by_id['t1'])
            page.form.task.profile_ids = ['bob']
            page._refresh()
        with user:
            page.form.task.name = 'Letters'
            page._refresh()
        user.find('Undo').click()
        saved = state.ai.task_by_id['t1']
        assert (saved.name, saved.profile_ids) == ('', ['bob'])
        user.find('Undo').click()
        saved = state.ai.task_by_id['t1']
        assert (saved.name, saved.profile_ids) == ('', ['ann'])


async def test_new_task_is_saved_with_its_text(state: GuiState):
    """Пустая новая задача не записана и ничего о записи не говорит, с текстом записана, отменять создание нечем."""
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(page.form.generate_task())
        assert not page.form.save_box.visible
        user.find(kind=ui.textarea).type('Buy bread')
        with user:
            page._refresh()
        assert page.form.save_box.visible
        assert not page.form.save_status.undo_button.visible
        assert sorted(task.prompt for task in state.ai.task_by_id.values()) == ['Buy bread', 'Log in with {email}']


async def test_full_disk_is_said(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Диск полон: вместо «Saved» стоит причина, и правка не теряется."""
    page = TasksPage(state)
    write_atomic = state.manager.store.write_atomic

    def refuse(path: Path, text: str):
        raise OSError(28, 'No space left on device')

    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(state.ai.task_by_id['t1'])
            monkeypatch.setattr(state.manager.store, 'write_atomic', refuse)
            page.form.prompt_input.set_value('Buy bread')
            page._refresh()
        assert page.form.save_status.label.text.startswith('Not saved: ')
        monkeypatch.setattr(state.manager.store, 'write_atomic', write_atomic)
        with user:
            page._refresh()
        assert page.form.save_status.label.text == 'Saved'
        assert AiService(state.manager).task_by_id['t1'].prompt == 'Buy bread'


async def test_renamed_profile_is_no_step(state: GuiState):
    """Профиль переименовали на другой странице: порядок в форме сменился, но отменять человеку нечего."""
    state.ai.save_task(state.ai.task_by_id['t1'].model_copy(update={'profile_ids': ['ann', 'bob']}))
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(state.ai.task_by_id['t1'])
            state.manager.store.save_profile(Profile(profile_id='ann', name='zoe'))
            state.mark_changed()
            page._refresh()
            page._refresh()
        assert page.form.task.profile_ids == ['bob', 'ann']
        assert not page.form.save_status.undo_button.visible
