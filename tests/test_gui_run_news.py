import json
import sys
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from nicegui import ui
from nicegui.testing import user_simulation

from antidetect.ai.structures import (
    AiRun,
    AiTask,
    EntryKind,
    PlannedStart,
    RunEntry,
    RunStatus,
    Verdict,
)
from antidetect.gui.app import GuiShell
from antidetect.gui.formatter import Formatter
from antidetect.gui.run_news import RunNews, SystemNotice
from antidetect.gui.state import GuiState
from antidetect.gui.structures import RunNotice
from antidetect.manager import ProfileManager
from antidetect.structures import Profile, utc_now


@pytest.fixture
def state(tmp_path: Path) -> GuiState:
    """Приложение с одной задачей в трёх профилях."""
    state = GuiState(ProfileManager(tmp_path / 'data'))
    for profile_id in ('p1', 'p2', 'p3'):
        state.manager.store.save_profile(Profile(profile_id=profile_id, name=f'Shop {profile_id[1]}'))
    state.ai.save_task(AiTask(task_id='t1', prompt='Buy bread', profile_ids=['p1', 'p2', 'p3']))

    return state


def make_run(state: GuiState, number: int, batch_id: str = 'b1', **changes) -> AiRun:
    """Прогон, который работает."""
    fields = {
        'run_id': f'r{number}',
        'task_id': 't1',
        'profile_id': f'p{number}',
        'profile_name': f'Shop {number}',
        'batch_id': batch_id,
        'model': 'cheap',
        'status': RunStatus.RUNNING,
        'entries': [RunEntry(kind=EntryKind.PERSON, text='Buy bread')],
    }
    run = AiRun(**(fields | changes))
    state.ai._save_run(run)

    return run


def ask(run: AiRun, text: str):
    """Прогон задал вопрос."""
    run.status = RunStatus.ASKING
    run.entries.append(RunEntry(kind=EntryKind.QUESTION, text=text))


def end(run: AiRun, verdict: Verdict, **results):
    """Прогон кончился с итогом."""
    run.status = RunStatus.DONE
    run.verdict = verdict
    run.verdict_reason = 'The page says so'
    run.result_by_name = results


def test_question_is_told_once(state: GuiState):
    """Вопрос сообщают один раз, следующий вопрос того же прогона снова, старый до открытия страницы молча."""
    first, second = make_run(state, 1), make_run(state, 2)
    ask(second, 'An old question?')
    news = RunNews(state)
    assert news.take() == []
    second.status = RunStatus.RUNNING
    ask(first, 'What is the code?')
    assert news.take() == [RunNotice(title='Shop 1 asks', text='What is the code?', tag='asking', run_id='r1')]
    assert news.take() == []
    first.status = RunStatus.RUNNING
    assert news.take() == []
    ask(first, 'The code is wrong. Another one?')
    [notice] = news.take()
    assert notice.text == 'The code is wrong. Another one?'
    ask(second, 'Oslo or Bergen?')
    assert news.take() == [RunNotice(title='2 runs need you', text='Shop 2: Oslo or Bergen?', tag='asking', run_id='r2')]


def test_end_of_start_is_told(state: GuiState):
    """Сообщение приходит, когда кончился последний прогон запуска, а не каждый."""
    runs = [make_run(state, number) for number in (1, 2, 3)]
    news = RunNews(state)
    end(runs[0], Verdict.SUCCESS)
    end(runs[1], Verdict.FAILED)
    assert news.take() == []
    end(runs[2], Verdict.SUCCESS)
    [notice] = news.take()
    assert (notice.title, notice.text, notice.tag) == ('3 runs have ended', '2 success · 1 failed', 'b1')
    assert news.take() == []


@pytest.mark.parametrize(('waiting_row_ids', 'text'), [
    ([], 'price: 779 EUR'),
    (['p2', 'p3'], '2 more wait. price: 779 EUR'),
])
def test_end_of_one_run_says_its_outcome(state: GuiState, waiting_row_ids: list[str], text: str):
    """Один прогон: итог и найденное, пробный ещё и сколько прогонов ждут за ним."""
    run = make_run(state, 1, waiting_row_ids=waiting_row_ids)
    news = RunNews(state)
    end(run, Verdict.SUCCESS, price='779 EUR')
    [notice] = news.take()
    assert (notice.title, notice.text) == ('Shop 1: Success', text)


def test_run_that_goes_on_is_told_alone(state: GuiState):
    """Человек продолжил один прогон кончившегося запуска: сообщение про него, а не про все."""
    runs = [make_run(state, number) for number in (1, 2)]
    for run in runs:
        end(run, Verdict.FAILED)
    news = RunNews(state)
    runs[1].status, runs[1].verdict = RunStatus.RUNNING, None
    assert news.take() == []
    end(runs[1], Verdict.SUCCESS)
    assert [notice.title for notice in news.take()] == ['Shop 2: Success']


def test_stop_by_person_is_no_news(state: GuiState):
    """Остановленный и удалённый прогон: человек сделал это сам."""
    stopped, deleted = make_run(state, 1), make_run(state, 2, batch_id='b2')
    news = RunNews(state)
    stopped.status = RunStatus.STOPPED
    del state.ai.run_by_id[deleted.run_id]
    assert news.take() == []


async def test_missed_start_is_told_once(state: GuiState):
    """Плановый запуск сорвался: одно сообщение на задачу и время, с причиной, щелчок открывает AI automation."""
    news = RunNews(state)
    task = state.ai.task_by_id['t1']
    problem = 'the list emails has no lines'
    for hours in (3, 2):
        missed_at = utc_now() - timedelta(hours=hours)
        task.planned = PlannedStart(missed_at=missed_at, problem=problem)
        moment = Formatter.at(missed_at)
        assert news.take() == [RunNotice(
            title='Buy bread did not start',
            text=f'{moment[0].upper()}{moment[1:]}: {problem}.',
            tag='missed t1',
            run_id='',
        )]
        assert news.take() == []
    assert news.count() == 1
    shell = GuiShell(state=state, api_port=8188, api_token=None)
    async with user_simulation(shell.render) as user:
        await user.open('/')
        with user:
            shell._open_notice(SimpleNamespace(args={'page': 'tasks', 'run_id': ''}))
        assert shell.panels.value == 'tasks'


async def test_title_counts_questions(state: GuiState):
    """«(1) ABS» в заголовке вкладки, пока человека ждут."""
    run = make_run(state, 1)
    shell = GuiShell(state=state, api_port=8188, api_token=None)
    async with user_simulation(shell.render) as user:
        client = await user.open('/')
        assert client.title == 'ABS'
        for status, title in ((RunStatus.ASKING, '(1) ABS'), (RunStatus.RUNNING, 'ABS')):
            run.status = status
            with user:
                shell._show_state()
            assert client.title == title


async def test_message_opens_its_runs(state: GuiState):
    """Щелчок по сообщению ведёт с любой страницы к запуску, удалённый прогон ничего не ломает."""
    for number, batch_id in ((1, 'b1'), (2, 'b1'), (3, 'b2')):
        make_run(state, number, batch_id=batch_id)
    shell = GuiShell(state=state, api_port=8188, api_token=None)
    async with user_simulation(shell.render) as user:
        await user.open('/')
        with user:
            for run_id, opened in (('r1', ('b1', None)), ('r3', ('b2', 'r3')), ('gone', ('b2', 'r3'))):
                shell._open_page('settings')
                shell._open_notice(SimpleNamespace(args={'page': 'tasks', 'run_id': run_id}))
                assert (shell.tasks_page.batch_id, shell.tasks_page.run_id) == opened
                assert shell.panels.value == 'tasks'


@pytest.mark.parametrize('has_program', [True, False])
async def test_message_of_system(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, has_program: bool):
    """Слова сайта приходят программе системы отдельными словами, а не командой. Нет программы — тишина."""
    path = tmp_path / 'words.json'
    script = f'import json, pathlib, sys; pathlib.Path({str(path)!r}).write_text(json.dumps(sys.argv[1:]))'
    program = sys.executable if has_program else 'no-such-program'
    monkeypatch.setattr('antidetect.gui.run_news.NOTICE_COMMAND_BY_PLATFORM', {sys.platform: (program, '-c', script)})
    await SystemNotice.show(title='Shop 1 asks', text='"; $(id) What is the code?')
    assert path.exists() is has_program
    if has_program:
        assert json.loads(path.read_text()) == ['Shop 1 asks', '"; $(id) What is the code?']


async def test_script_gets_message_as_data(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Кавычки и теги вопроса не выходят из строки сценария страницы."""
    scripts = []
    monkeypatch.setattr(ui, 'run_javascript', scripts.append)
    run = make_run(state, 1)
    news = RunNews(state)
    ask(run, 'Say "yes"); alert(1)</script>')
    news.show()
    [script] = scripts
    assert json.loads(script.removeprefix('showNotice(').removesuffix(')'))['text'] == 'Say "yes"); alert(1)</script>'
