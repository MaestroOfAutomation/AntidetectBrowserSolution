import asyncio
from pathlib import Path

import pytest
from nicegui import ui
from nicegui.testing import User, UserInteraction, user_simulation

from antidetect.ai.catalog import ModelCatalog
from antidetect.ai.model import ProviderError
from antidetect.ai.pause_book import SourcePause
from antidetect.ai.structures import (
    AiRun,
    AiTask,
    EntryKind,
    ModelInfo,
    PlannedStart,
    RunEntry,
    RunStatus,
    TroubleKind,
    Verdict,
)
from antidetect.gui.app import GuiShell
from antidetect.gui.batch_facts import BatchFacts
from antidetect.gui.rows import RowGenerator
from antidetect.gui.run_news import RunNews
from antidetect.gui.run_words import RunWords
from antidetect.gui.state import GuiState
from antidetect.gui.structures import RunNotice
from antidetect.gui.task_notices import PauseLine
from antidetect.gui.tasks import TasksPage
from antidetect.manager import ProfileManager
from antidetect.structures import AiSource, Profile, utc_now
from tests.conftest import wait_until

NO_MONEY_TEXT = 'Venice has no money left. Add money and press Go on.'


@pytest.fixture
async def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> GuiState:
    """Приложение с двумя нейросетями и двумя задачами, обе работают с первой."""
    async def fetch(self: ModelCatalog, url: str, key: str) -> list[ModelInfo]:
        return [
            ModelInfo('cheap', 'Cheap', task_cost_usd=0.001, can_see=True, is_private=True),
            ModelInfo('dear', 'Dear', task_cost_usd=0.4, can_see=True, is_private=True),
        ]

    monkeypatch.setattr(ModelCatalog, 'fetch', fetch)
    state = GuiState(ProfileManager(tmp_path / 'data'))
    for source_id, name in (('s1', 'Venice'), ('s2', 'OpenRouter')):
        source = AiSource(source_id=source_id, name=name, url=f'https://{source_id}.example/v1', key='k', model='cheap')
        state.ai.save_source(source)
    for number in (1, 2, 3):
        state.manager.store.save_profile(Profile(profile_id=f'p{number}', name=f'Shop {number}'))
    for task_id in ('t1', 't2'):
        task = AiTask(
            task_id=task_id,
            prompt='Open shop.example and buy bread',
            source_id='s1',
            model='cheap',
            uses_new_profiles=False,
            profile_ids=['p1', 'p2', 'p3'],
        )
        state.ai.save_task(task)
    yield state
    for pause in state.ai.list_pauses():
        pause.worker.cancel()


def make_run(state: GuiState, number: int, status: RunStatus = RunStatus.WAITING, **changes) -> AiRun:
    """Прогон, который уже открыл страницу."""
    fields = {
        'run_id': f'r{number}',
        'task_id': 't1',
        'profile_id': f'p{number}',
        'profile_name': f'Shop {number}',
        'batch_id': 'b1',
        'source_id': 's1',
        'source_name': 'Venice',
        'model': 'cheap',
        'status': status,
        'entries': [
            RunEntry(kind=EntryKind.PERSON, text='Buy bread'),
            RunEntry(kind=EntryKind.STEP, text='open shop.example', seen='The shop'),
        ],
    }
    run = AiRun(**(fields | changes))
    state.ai._save_run(run)

    return run


def pause(state: GuiState, run: AiRun, kind: TroubleKind = TroubleKind.MONEY) -> SourcePause:
    """Нейросеть прогона никому не отвечает."""
    error = ProviderError(kind=kind, name=run.source_name, reason='Insufficient credits')
    state.ai.pauses.begin(run=run, error=error)

    return state.ai.pauses.find(run)


def list_lines(page: TasksPage) -> list[str]:
    """Первые слова видимых полос над задачами, сверху вниз."""
    texts: list[str] = []
    for bar in page.notices.box.default_slot.children:
        if isinstance(bar, ui.dialog) or not bar.visible:
            continue

        [label, *_] = [element for element in bar.descendants() if isinstance(element, ui.label)]
        texts.append(label.text)

    return texts


def find_line(page: TasksPage) -> PauseLine:
    """Единственная полоса паузы."""
    [line] = page.notices.line_by_key.values()

    return line


@pytest.mark.parametrize(('kind', 'text', 'titles', 'is_urgent'), [
    (TroubleKind.MONEY, f'{NO_MONEY_TEXT} 2 runs wait.', ['Go on', 'Choose another AI…'], True),
    (
        TroubleKind.KEY,
        'Venice does not accept the API key. Check it in Settings and press Go on. 2 runs wait.',
        ['Go on', 'Change the key…', 'Choose another AI…'],
        True,
    ),
    (
        TroubleKind.DELETED,
        'Venice is not connected any more. Choose another AI for these runs. 2 runs wait.',
        ['Choose another AI…'],
        True,
    ),
    (
        TroubleKind.LIMIT,
        'Venice takes no more questions for now. The runs go on by themselves. 2 runs wait. Next try in 15 s.',
        ['Try now', 'Choose another AI…'],
        False,
    ),
])
async def test_line_says_what_to_do(
    state: GuiState,
    monkeypatch: pytest.MonkeyPatch,
    kind: TroubleKind,
    text: str,
    titles: list[str],
    is_urgent: bool,
):
    """Одна полоса на все стоящие прогоны: почему стоят, сколько их и что с этим делают."""
    now = utc_now()
    monkeypatch.setattr('antidetect.ai.pause_book.utc_now', lambda: now)
    runs = [make_run(state, number) for number in (1, 2)]
    pause(state, run=runs[0], kind=kind)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        line = find_line(page)
        assert list_lines(page) == [text]
        assert line.reason_label.text == 'cheap: Insufficient credits'
        assert ('urgent' in line.bar.classes) == is_urgent
        buttons = [element for element in line.bar.descendants() if isinstance(element, ui.button)]
        assert [button.text for button in buttons if button.visible] == titles


async def test_double_click_asks_once(state: GuiState):
    """Двойной щелчок по «Go on»: один вопрос. Пока идёт попытка, это видно, после отказа видно, когда она была."""
    asked: list[SourcePause] = []
    is_refused = asyncio.Event()

    async def refuse(asked_pause: SourcePause):
        asked.append(asked_pause)
        await is_refused.wait()
        raise ProviderError(kind=TroubleKind.MONEY, name='Venice', reason='Still nothing')

    state.ai.pauses.try_model = refuse
    pause(state, run=make_run(state, 1))
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        line = find_line(page)
        with user:
            line._retry()
            line._retry()
        assert (line.retry_button.text, line.retry_button.enabled) == ('Trying…', False)
        await wait_until(lambda: asked, 'нейросеть не спросили')
        with user:
            line._retry()
        is_refused.set()
        await wait_until(lambda: not line.is_trying, 'попытка не кончилась')
        with user:
            page._refresh()
        assert (line.retry_button.text, line.retry_button.enabled) == ('Go on', True)
        assert line.reason_label.text == 'Tried just now. cheap: Still nothing'
        assert len(asked) == 1


async def test_two_lines_at_once(state: GuiState):
    """Причин пять, полос две: сначала те, где ждут человека, а сама пройдёт — последней. Полосы не пересоздаются."""
    limited = make_run(state, 1, model='free')
    pause(state, run=limited, kind=TroubleKind.LIMIT)
    make_run(state, 3, status=RunStatus.FAILED, verdict=Verdict.FAILED, is_broken_off=True)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        assert [text.split('.')[0] for text in list_lines(page)] == [
            'ABS was closed in the middle of 1 run',
            'Venice takes no more questions for now',
        ]
        first = make_run(state, 2)
        second = make_run(state, 4, source_id='s2', source_name='OpenRouter')
        pause(state, run=first)
        with user:
            page._refresh()
        line = page.notices.line_by_key['s1', 'cheap']
        pause(state, run=second)
        with user:
            page._refresh()
        assert [text.split('.')[0] for text in list_lines(page)] == [
            'Venice has no money left',
            'OpenRouter has no money left',
        ]
        assert page.notices.line_by_key['s1', 'cheap'] is line
        for run in (first, second):
            run.status = RunStatus.STOPPED
        planned = PlannedStart(missed_at=utc_now(), problem='the list emails has no lines')
        state.ai.task_by_id['t2'].planned = planned
        with user:
            page._refresh()
        assert [text[:35] for text in list_lines(page)] == [
            '“Open shop.example and buy bread” d',
            'ABS was closed in the middle of 1 r',
        ]
        user.find('Skip').click()
        user.find('Leave as is').click()
        with user:
            page._refresh()
        assert [text.split('.')[0] for text in list_lines(page)] == ['Venice takes no more questions for now']


async def choose_other_ai(user: User, page: TasksPage, stopped: SourcePause, is_for_tasks: bool):
    """Нажимает «Choose another AI…», берёт первую предложенную и продолжает."""
    with user:
        await page.notices._change_ai(stopped)
    dialog = page.notices.change_dialog
    assert (dialog.source_id, dialog.model) == ('s2', 'cheap')
    if is_for_tasks:
        user.find(kind=ui.switch, content='Also for the next starts of the task').click()
    buttons = user.find(kind=ui.button, content='Go on').elements
    [go_on] = [button for button in buttons if 'btn-primary' in button.classes]
    UserInteraction(user=user, elements={go_on}, target=None).click()


@pytest.mark.parametrize('is_for_tasks', [False, True])
async def test_other_ai_takes_runs_of_stopped_one(state: GuiState, is_for_tasks: bool):
    """Другую нейросеть получают и стоящие прогоны, и те, что ещё работают: их следующий вопрос встал бы там же. Другая
    модель того же поставщика остаётся. Задача меняет свою, если человек так сказал, и открытая форма тоже."""
    standing, limited, working = (
        make_run(state, 1),
        make_run(state, 2, model='free'),
        make_run(state, 3, status=RunStatus.RUNNING),
    )
    stopped = pause(state, run=standing)
    pause(state, run=limited, kind=TroubleKind.LIMIT)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(state.ai.task_by_id['t1'])
        await user.should_see('Venice')
        await choose_other_ai(user, page=page, stopped=stopped, is_for_tasks=is_for_tasks)
        source_id = 's2' if is_for_tasks else 's1'
        await wait_until(lambda: standing.source_id == 's2', 'нейросеть не сменилась')
        await wait_until(lambda: page.form.runs.source_field.select.value == source_id, 'форма показывает другую')
        assert [(run.source_id, run.model) for run in (standing, limited, working)] == [
            ('s2', 'cheap'),
            ('s1', 'free'),
            ('s2', 'cheap'),
        ]
        assert state.ai.task_by_id['t1'].source_id == source_id
        assert state.ai.task_by_id['t2'].source_id == 's1'


async def test_choice_without_other_ai_connects_one(state: GuiState):
    """Денег нет у единственной нейросети: вместе с выбором сразу открыто подключение новой."""
    state.ai.delete_source('s2')
    stopped = pause(state, run=make_run(state, 1))
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            await page.notices._change_ai(stopped)
        await user.should_see('Choose another AI for this run')
        await user.should_see('Create a key at Venice')


@pytest.mark.parametrize(('changes', 'words'), [
    ({'task_id': 't2', 'profile_id': 'p2'}, 'Waits for its turn'),
    ({'task_id': 't2'}, 'Waits for “Open shop.example and buy bread” in the same profile'),
    ({}, 'Waits for an earlier run in the same profile'),
    ({'source_id': 's2', 'source_name': 'OpenRouter'}, 'Waits for OpenRouter'),
    ({'source_id': 's2', 'verdict': Verdict.SUCCESS, 'verdict_reason': 'Bread is bought'}, 'Bread is bought'),
])
async def test_words_say_what_run_waits_for(state: GuiState, changes: dict, words: str):
    """Профиль занят, нет места или стоит нейросеть: каждый ждущий прогон говорит, чего он ждёт, готовый говорит итог."""
    working = make_run(state, 1, status=RunStatus.RUNNING)
    slot = state.ai.queue.join(run=working, limit=1, is_continued=False)
    slot.has_begun = True
    waiting = make_run(state, 2, **({'profile_id': 'p1'} | changes))
    if waiting.source_id == 's2':
        pause(state, run=waiting)
    run_words = RunWords(state.ai)
    assert run_words.generate_text(waiting) == words
    if not waiting.verdict:
        assert run_words.describe(waiting)[0] == 'Waiting'


async def test_step_speaks_language_of_window(state: GuiState):
    """Шаг в плитке и в таблице сказан словами окна, а не строкой для модели."""
    entries = [RunEntry(kind=EntryKind.PERSON, text='Buy bread'), RunEntry(kind=EntryKind.STEP, text='click button "Find"')]
    run = make_run(state, 1, status=RunStatus.RUNNING, entries=entries)
    assert RunWords(state.ai).generate_text(run) == 'Clicked “Find”'


async def test_run_waits_for_answers_of_others(state: GuiState):
    """Мест хватает, но слишком много браузеров уже ждут человека: новый прогон говорит, что дело за ответами."""
    asking = make_run(state, 1, status=RunStatus.ASKING, browser='abs 160')
    state.ai.queue.join(run=asking, limit=1, is_continued=False).has_begun = True
    waiting = make_run(state, 2, profile_id='p2')
    job = asyncio.create_task(state.ai.queue.join(run=waiting, limit=1, is_continued=False).acquire())
    state.ai.queue.max_open_count = 1
    await asyncio.sleep(0)
    assert RunWords(state.ai).generate_text(waiting) == 'Waits until you answer other runs'
    job.cancel()


async def test_check_that_waits_is_not_done(state: GuiState):
    """Дело сделано, а проверка ждёт денег: прогон среди ждущих, в счёт готовых он не входит."""
    runs = [make_run(state, 1, status=RunStatus.DONE), make_run(state, 2, status=RunStatus.DONE, verdict=Verdict.SUCCESS)]
    state.ai.job_by_run_id['r1'] = asyncio.create_task(asyncio.sleep(60.0))
    pause(state, run=runs[0])
    words = RunWords(state.ai)
    assert words.describe(runs[0]) == ('Waiting', 'warn')
    assert words.generate_counts(runs) == '1 of 2 done'
    assert words.count(runs)['waiting'] == 1


async def test_stop_is_told_once(state: GuiState):
    """Деньги кончились у тридцати прогонов: сообщение одно. Предел, который пройдёт сам, не сообщают, пока он не стал бедой."""
    shell = GuiShell(state=state, api_port=8188, api_token=None)
    runs = [make_run(state, number) for number in range(1, 31)]
    news = RunNews(state)
    stopped = pause(state, run=runs[0], kind=TroubleKind.LIMIT)
    assert news.take() == []
    error = ProviderError(kind=TroubleKind.MONEY, name='Venice', reason='Insufficient credits')
    state.ai.pauses._plan_try(pause=stopped, error=error)
    assert news.take() == [RunNotice(title='30 runs need you', text=NO_MONEY_TEXT, tag='pause s1', run_id='r1')]
    assert news.take() == []
    async with user_simulation(shell.render) as user:
        client = await user.open('/')
        with user:
            shell._show_state()
        assert client.title == '(1) ABS'


async def test_standing_start_has_no_time_left(state: GuiState):
    """Сколько стоять, никто не знает: «About 1 min left» не обещают."""
    runs = [make_run(state, 1, status=RunStatus.DONE, duration_s=60.0, cost_usd=0.01), make_run(state, 2)]
    view = BatchFacts(service=state.ai, on_show_last=lambda: None, on_show_starts=lambda: None)
    async with user_simulation(view.render) as user:
        await user.open('/')
        with user:
            view.show(runs=runs, is_last=True)
            assert view.time_fact.title_label.text == 'About 1 min left'
            pause(state, run=runs[1])
            view.show(runs=runs, is_last=True)
        assert (view.time_fact.title_label.text, view.time_fact.text_label.text) == ('1\u00a0works, 1\u00a0waits', '')


@pytest.mark.parametrize(('kind', 'look'), [(TroubleKind.MONEY, 'asks'), (TroubleKind.LIMIT, 'go')])
async def test_profile_says_why_ai_stands(state: GuiState, kind: TroubleKind, look: str):
    """На странице профилей видно, что нейросеть здесь стоит и почему, а не её задание."""
    run = make_run(state, 1)
    stopped = pause(state, run=run, kind=kind)
    row = RowGenerator(state).generate_profile_row(
        profile=state.manager.store.get_profile('p1'),
        new_profile_id=None,
        run=run,
    )
    assert (row['state_note'], row['state_look'], row['action']) == (stopped.text, look, 'watch')
