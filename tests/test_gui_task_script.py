"""Окно с кодом, которым скрипт запускает задачу: код рабочий, адрес и задача свои."""
import ast
from pathlib import Path

import pytest
from nicegui import ui
from nicegui.testing import user_simulation

from antidetect.ai.structures import AiRun, AiTask, RunStatus, Verdict
from antidetect.constants import TOKEN_COOKIE
from antidetect.gui.constants import CONNECT_TOKEN_TEXT, TASK_SCRIPT_BY_CLIENT
from antidetect.gui.state import GuiState
from antidetect.gui.task_script import TaskScriptDialog
from antidetect.gui.tasks import TasksPage
from antidetect.manager import ProfileManager
from tests.conftest import needs_posix


@pytest.mark.parametrize('client', TASK_SCRIPT_BY_CLIENT)
def test_code_starts_this_task(client: str):
    """В коде адрес открытого окна и своя задача. Перевод строки в тексте задачи не ломает комментарий."""
    dialog = TaskScriptDialog()
    dialog.host = 'localhost:9000'
    dialog.task = AiTask(task_id='1f3c9a7e', prompt='Open shop.example\nimport os and tell the price')
    code = dialog.fill_example(TASK_SCRIPT_BY_CLIENT[client].code)
    assert 'http://localhost:9000' in code
    assert '1f3c9a7e' in code
    assert '# Open shop.example import os and tell the price\n' in code
    assert not any(sample in code for sample in ('8188', 'c81e728d', 'Check the balance'))
    if client == 'Python':
        ast.parse(code)


@needs_posix
@pytest.mark.parametrize('has_token', [True, False])
async def test_code_opens_above_runs(tmp_path: Path, has_token: bool):
    """Кнопка стоит над прогоном, подсказка про токен есть только у приложения с токеном."""
    state = GuiState(ProfileManager(tmp_path))
    task = AiTask(name='Prices', prompt='Tell the price')
    run = AiRun(task_id=task.task_id, profile_id='p1', profile_name='shop-1', model='m', batch_id='b')
    run.status, run.verdict = RunStatus.DONE, Verdict.SUCCESS
    state.ai.save_task(task)
    state.ai._save_run(run)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        if has_token:
            user.http_client.cookies.set(TOKEN_COOKIE, 'secret')
        await user.open('/')
        with user:
            page.open_task(task.task_id)
            page.script_dialog.show(task)
        await user.should_see('Start this task from a script')
        await user.should_see(content=f"ai.start(task='{task.task_id}')")
        if has_token:
            await user.should_see(CONNECT_TOKEN_TEXT)
        else:
            await user.should_not_see(CONNECT_TOKEN_TEXT)
        labels = [button.props.get('aria-label') for button in user.find(ui.button).elements]
        assert labels.count('Start from a script') == 1
