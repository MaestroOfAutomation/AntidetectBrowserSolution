"""Задачи AI automation из скрипта: класс AiTasks и пути /api/runs приложения на настоящем порту."""
import asyncio
from collections.abc import AsyncIterator
from datetime import time
from pathlib import Path

import pytest
from fastapi import FastAPI, Response
from fastapi.responses import HTMLResponse, JSONResponse

from antidetect import AiTaskError, AiTasks
from antidetect.ai.api_structures import MadeUpAnswer, RunState, TaskRun
from antidetect.ai.pause_book import SourcePause
from antidetect.ai.structures import (
    AfterRun,
    AiRun,
    AiTask,
    EntryKind,
    MadeUpValue,
    PlannedStart,
    RunEntry,
    RunStatus,
    StartPlan,
    ValueKind,
    ValueSource,
)
from antidetect.gui.api import LocalApi
from antidetect.structures import utc_now
from antidetect.warm_up.service import WarmUpService
from tests.conftest import serve, wait_until
from tests.test_ai_pauses import NO_MONEY, Stand, StubAgent, Trouble, stand  # noqa: F401

PROMPT = 'Tell the price of {product}'
LAMP = {'product': 'desk lamp'}
# Опыт прогона остаётся в задаче, кто бы её ни запустил.
LEARNED_FIELDS = {'path', 'result_names', 'used_at'}


class PricingAgent(StubAgent):
    """Агент, который находит цену. Вопросы человеку задаёт из списка questions."""
    questions: list[tuple[str, tuple[str, ...]]] = []
    answers: list[str] = []

    async def work(self):
        """Спрашивает всё, что велел тест, и записывает цену."""
        for question, ready_answers in self.questions:
            self.answers.append(await self.ask_person(question, ready_answers))
        await super().work()
        self.run.result_by_name = {'price': '24.90 €'}
        self.run.made_up_values = [MadeUpValue(field_name='Colour', text='Pink', host='shop.example')]


@pytest.fixture
async def ai(stand: Stand, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[AiTasks]:  # noqa: F811
    """Скрипт, подключённый к приложению с четырьмя профилями и двумя нейросетями."""
    monkeypatch.setattr('antidetect.ai.service.Agent', PricingAgent)
    monkeypatch.setattr(PricingAgent, 'questions', [])
    monkeypatch.setattr(PricingAgent, 'answers', [])
    for source in stand.service.manager.store.settings.ai_sources:
        source.model = f'{source.name.lower()}-1'
    app = FastAPI()
    warm_up = WarmUpService(stand.service.manager)
    LocalApi(manager=stand.service.manager, ai=stand.service, warm_up=warm_up).register(app=app, token=None)
    async with serve(app) as port, AiTasks(f'http://127.0.0.1:{port}') as tasks:
        yield tasks


async def refuse(work) -> AiTaskError:
    """Ждёт отказа приложения и возвращает его."""
    with pytest.raises(AiTaskError) as caught:
        await work

    return caught.value


async def test_script_gets_result(ai: AiTasks, stand: Stand):  # noqa: F811
    """Одна команда запускает задачу, ждёт конца и отдаёт найденное. Нейросеть берётся первая подключённая."""
    run = await ai.run(profile='ann 1', prompt=PROMPT, values=LAMP)
    assert (run.status, run.result, run.profile) == (RunState.SUCCESS, {'price': '24.90 €'}, 'ann 1')
    assert (run.ai, run.model, run.question) == ('Venice', 'venice-1', None)
    assert run.made_up == [MadeUpAnswer(field='Colour', text='Pink', site='shop.example', maybe_given=False)]
    assert stand.opened_ids == ['p1']
    assert await ai.read_values(run) == LAMP
    kept: AiRun = stand.service.run_by_id[run.run_id]
    assert (kept.is_from_script, kept.is_headless, kept.after_run) == (True, False, AfterRun.CLOSE)


async def test_same_text_is_one_task(ai: AiTasks, stand: Stand):  # noqa: F811
    """Скрипт в цикле не заваливает окно задачами: текст тот же, меняются значения. Нейросеть остаётся та же."""
    first = await ai.run(profile='ann 1', prompt=PROMPT, values=LAMP, ai='openrouter')
    second = await ai.run(profile='ann 2', prompt=f'{PROMPT}\n', values={'product': 'chair'})
    other = await ai.run(profile='ann 2', prompt='Tell the weather')
    assert first.task_id == second.task_id != other.task_id
    assert sorted(task.prompt for task in await ai.list_tasks()) == [PROMPT, 'Tell the weather']
    assert {run.ai for run in await ai.list_runs()} == {'OpenRouter'}
    assert await ai.read_values(second) == {'product': 'chair'}


async def test_values_of_each_profile(ai: AiTasks, stand: Stand):  # noqa: F811
    """Профили можно назвать один раз, вместе с их значениями. Общие значения дополняют их."""
    runs = await ai.start(
        prompt='Send {product} to {city}',
        values={'city': 'Berlin', 'product': 'lamp'},
        values_by_profile={'ann 2': {'product': 'chair'}, 'p3': {}},
        parallel=1,
        after_run='keep',
    )
    assert [run.profile for run in runs] == ['ann 2', 'ann 3']
    assert len({run.batch_id for run in runs}) == 1
    ended = await asyncio.gather(*(ai.wait(run) for run in runs))
    assert [await ai.read_values(run) for run in ended] == [
        {'product': 'chair', 'city': 'Berlin'},
        {'product': 'lamp', 'city': 'Berlin'},
    ]
    task = stand.service.list_tasks()[0]
    assert (task.parallel, task.after_run) == (1, AfterRun.KEEP)


async def test_script_leaves_task_of_person_alone(ai: AiTasks, stand: Stand):  # noqa: F811
    """Скрипт запустил задачу из окна по-своему: выбор человека, его расписание и пропущенный запуск на месте."""
    task = AiTask(
        name='Prices',
        prompt=PROMPT,
        source_id='s2',
        model='m',
        profile_ids=['p1', 'p2'],
        source_by_name={'product': ValueSource(kind=ValueKind.LIST, list_name='goods')},
        plan=StartPlan(week_days=[0], clock_times=[time(hour=9)]),
    )
    stand.service.save_form(task)
    saved = stand.service.task_by_id[task.task_id]
    saved.planned = PlannedStart(next_at=saved.planned.next_at, missed_at=utc_now())
    before = saved.model_dump(exclude=LEARNED_FIELDS)
    run = await ai.run(profile='ann 3', task='Prices', values=LAMP, headless=True, model='big')
    assert (run.status, run.profile, run.ai, run.model) == (RunState.SUCCESS, 'ann 3', 'OpenRouter', 'big')
    assert stand.service.run_by_id[run.run_id].is_headless
    assert stand.service.task_by_id[task.task_id].model_dump(exclude=LEARNED_FIELDS) == before
    assert stand.service.task_by_id[task.task_id].path.run_id == run.run_id


async def test_script_answers_questions(ai: AiTasks, monkeypatch: pytest.MonkeyPatch):
    """Вопросы идут в функцию скрипта, каждый один раз, её слова доходят до прогона."""
    monkeypatch.setattr(PricingAgent, 'questions', [('Which colour?', ()), ('Rent a number for $0.20?', ('Yes, rent it', 'No'))])
    asked: list[tuple[str, list[str]]] = []

    async def on_question(run: TaskRun) -> str:
        asked.append((run.question.text, run.question.answers))

        return 'Blue' if len(asked) == 1 else 'No'

    run = await ai.run(profile='ann 1', prompt='Buy a lamp', on_question=on_question)
    assert run.status is RunState.SUCCESS
    assert asked == [('Which colour?', []), ('Rent a number for $0.20?', ['Yes, rent it', 'No'])]
    assert PricingAgent.answers == ['Blue', 'No']


async def test_late_answer_is_refused(ai: AiTasks, monkeypatch: pytest.MonkeyPatch):
    """Человек ответил в окне раньше скрипта: ответ скрипта не уходит ни в следующий вопрос, ни в работу."""
    monkeypatch.setattr(PricingAgent, 'questions', [('Which colour?', ()), ('Pay $20?', ('Yes', 'No'))])
    first = await ai.run(profile='ann 1', prompt='Buy a lamp')
    assert (first.status, first.question.text) == (RunState.ASKING, 'Which colour?')
    await ai.answer(run=first, text='Blue')
    second = await ai.wait(first)
    assert (await refuse(ai.answer(run=first, text='Yes'))).code == 'run_not_asking'
    assert (await ai.wait(first)).question == second.question
    await ai.answer(run=second, text='No')
    ended = await ai.wait(second)
    assert (await refuse(ai.answer(run=second, text='Yes'))).code == 'run_not_asking'
    assert (ended.status, PricingAgent.answers) == (RunState.SUCCESS, ['Blue', 'No'])


async def test_script_hears_about_deleted_profile(ai: AiTasks, monkeypatch: pytest.MonkeyPatch):
    """Профиль удалён через API, пока задача в нём спрашивает: скрипт сразу видит, что она кончилась и почему."""
    monkeypatch.setattr(PricingAgent, 'questions', [('Which colour?', ())])
    run = await ai.run(profile='ann 1', prompt='Buy a lamp')
    assert run.status is RunState.ASKING
    await ai._request(method='DELETE', path='/profiles/p1')
    run = await ai.wait(run)
    assert (run.status, run.reason, run.question) == (RunState.STOPPED, 'The profile was deleted', None)


async def test_script_hears_about_money(ai: AiTasks, stand: Stand):  # noqa: F811
    """У нейросети кончились деньги: скрипт не ждёт вечно. Деньги пришли, тот же прогон доходит до конца."""
    stand.fail = lambda key, text: NO_MONEY
    run = await ai.run(profile='ann 1', prompt='Tell the price')
    reason = 'Venice has no money left. Add money and press Go on.'
    assert (run.status, run.reason) == (RunState.PAUSED, reason)
    assert [source.problem for source in await ai.list_ais()] == [reason, None]
    stand.fail = lambda key, text: None
    assert (await ai.wait(await ai.go_on(run))).status is RunState.SUCCESS


@pytest.mark.parametrize(('trouble', 'state'), [(None, RunState.SUCCESS), (NO_MONEY, RunState.PAUSED)])
async def test_go_on_waits_for_slow_ai(
    ai: AiTasks,
    stand: Stand,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    trouble: Trouble | None,
    state: RunState,
):
    """Нейросеть отвечает не сразу: wait ждёт её ответа, а не повторяет старую причину. Go on для второго прогона не ошибка."""
    has_answered = asyncio.Event()
    try_model = stand.service.pauses.try_model

    async def try_slowly(pause: SourcePause):
        await has_answered.wait()
        await try_model(pause)

    monkeypatch.setattr(stand.service.pauses, 'try_model', try_slowly)
    stand.fail = lambda key, text: NO_MONEY
    runs = await ai.start(profiles=['ann 1', 'ann 2'], prompt='Tell the price')
    assert [(await ai.wait(run)).status for run in runs] == [RunState.PAUSED] * 2
    stand.fail = lambda key, text: trouble
    assert [(await ai.go_on(run)).status for run in runs] == [RunState.WAITING] * 2
    ended = asyncio.gather(*(ai.wait(run) for run in runs))
    await asyncio.sleep(0.05)
    assert not ended.done()
    has_answered.set()
    assert [run.status for run in await ended] == [state] * 2


async def test_ended_run_gets_next_words(ai: AiTasks, stand: Stand, monkeypatch: pytest.MonkeyPatch):  # noqa: F811
    """Конченный прогон идёт дальше с новыми словами и тоже без окна. Работающему слова не нужны."""
    run = await ai.run(profile='ann 1', prompt='Log in', headless=True)
    monkeypatch.setattr(PricingAgent, 'questions', [('Which order?', ())])
    asking = await ai.wait(await ai.go_on(run=run, text='Open the last order'))
    refusal = await refuse(ai.go_on(run))
    assert (refusal.code, str(refusal)) == ('run_not_ended', f'The run {run.run_id} has not ended: it is asking')
    await ai.stop(asking)
    kept = stand.service.run_by_id[run.run_id]
    said = [entry.text for entry in kept.entries if entry.kind is EntryKind.PERSON]
    assert (said, kept.is_headless) == (['Log in', 'Open the last order'], True)


@pytest.mark.parametrize(('request_fields', 'code', 'text'), [
    ({'profiles': ['ann 9'], 'values': LAMP}, 'profile_not_found', 'No profile ann 9'),
    ({'profiles': ['ann 1']}, 'task_not_ready', '{product} has no value'),
    ({'profiles': ['ann 1'], 'values': {'prodct': 'lamp'}}, 'invalid_request', 'no {prodct}. It has {product}'),
    (
        {'profiles': ['ann 1'], 'values': LAMP, 'values_by_profile': {'ann 2': LAMP}},
        'invalid_request',
        'values_by_profile.ann 2: This profile does not do the task',
    ),
    ({'profiles': ['ann 1'], 'values': LAMP, 'ai': 'Venise'}, 'task_not_ready', 'No AI Venise'),
    ({'prompt': '', 'task': 'Prices'}, 'task_not_found', 'No task Prices'),
])
async def test_refused_start_has_reason(
    ai: AiTasks,
    stand: Stand,  # noqa: F811
    request_fields: dict,
    code: str,
    text: str,
):
    """Отказ говорит, что исправить в скрипте, и не оставляет в окне ни задачи, ни прогона."""
    refusal = await refuse(ai.start(**{'prompt': PROMPT} | request_fields))
    assert refusal.code == code
    assert text in str(refusal)
    assert not stand.service.task_by_id
    assert not stand.service.run_by_id


@pytest.mark.parametrize(('body', 'text'), [
    ({'prompt': PROMPT, 'task': 'Prices'}, 'Send prompt with what to do, or task'),
    ({'prompt': PROMPT}, 'Send profiles'),
    ({'profile': 'ann 1'}, 'Unknown name. Known: after_run, ai'),
])
async def test_wrong_body_is_explained(ai: AiTasks, body: dict, text: str):
    """Тело без профиля или с двумя задачами: 422 словами, а не ошибкой сервера."""
    refusal = await refuse(ai._request(method='POST', path='/runs', body=body))
    assert refusal.code == 'invalid_request'
    assert text in str(refusal)


async def test_number_is_value_too(ai: AiTasks):
    """Число в values уходит текстом: скрипту не нужен str()."""
    [raw_run] = await ai._request(
        method='POST',
        path='/runs',
        body={'prompt': 'Take {count} lamps', 'profiles': ['ann 1'], 'values': {'count': 3}},
    )
    assert await ai.read_values(TaskRun.model_validate(raw_run)) == {'count': '3'}


async def test_long_run_outlives_wait(ai: AiTasks, monkeypatch: pytest.MonkeyPatch):
    """Прогон дольше одного запроса: клиент спрашивает снова, скрипт этого не видит."""
    is_free = asyncio.Event()

    async def work(agent: PricingAgent):
        agent.run.status = RunStatus.RUNNING
        await is_free.wait()
        agent.run.status = RunStatus.DONE

    monkeypatch.setattr(PricingAgent, 'work', work)
    ai.wait_s = 0.01
    waiting = asyncio.create_task(ai.run(profile='ann 1', prompt='Wait'))
    await asyncio.sleep(0.6)
    [run] = await ai.list_runs(status=[RunState.RUNNING])
    assert not waiting.done()
    assert await ai.list_runs(status=[RunState.SUCCESS]) == []
    is_free.set()
    assert (await waiting).run_id == run.run_id


async def test_run_ends_with_its_browser(ai: AiTasks, stand: Stand, monkeypatch: pytest.MonkeyPatch):  # noqa: F811
    """Браузер ещё закрывается: прогон не кончился, иначе скрипт открыл бы тот же профиль слишком рано."""
    is_closed = asyncio.Event()
    monkeypatch.setattr(stand.service, '_is_browser_closed', lambda run: True)
    monkeypatch.setattr(stand.service.manager, 'stop', lambda profile_id: is_closed.wait())
    [run] = await ai.start(prompt='Tell the price', profiles=['ann 1'])
    await wait_until(lambda: stand.service.run_by_id[run.run_id].verdict, 'прогон не дошёл до проверки')
    assert (await ai.list_runs())[0].status is RunState.RUNNING
    is_closed.set()
    assert (await ai.wait(run)).status is RunState.SUCCESS


async def test_file_of_run_is_no_page(ai: AiTasks, stand: Stand, tmp_path: Path):  # noqa: F811
    """Скачанный файл отдаётся вложением: страница чужого сайта не исполняется на адресе приложения."""
    run = await ai.run(profile='ann 1', prompt='Download the invoice')
    folder = stand.service.get_files_folder(stand.service.run_by_id[run.run_id])
    folder.mkdir(parents=True)
    (folder / 'счёт 1.html').write_text('<script>1</script>', encoding='utf-8')
    (folder / 'other.txt').write_text('not of this run', encoding='utf-8')
    stand.service.run_by_id[run.run_id].files.append('счёт 1.html')
    path = await ai.save_file(run=run, name='счёт 1.html', folder=tmp_path / 'счета')
    assert path == tmp_path / 'счета' / 'счёт 1.html'
    assert path.read_text(encoding='utf-8') == '<script>1</script>'
    async with ai.session.get(f'{ai.address}/api/runs/{run.run_id}/files/счёт 1.html') as answer:
        assert answer.headers['Content-Disposition'].startswith('attachment')
        assert (answer.content_type, answer.headers['X-Content-Type-Options']) == ('application/octet-stream', 'nosniff')
    for name, code in (('other.txt', 'file_not_found'), ('../run.json', 'path_not_found')):
        assert (await refuse(ai.save_file(run=run, name=name, folder=tmp_path))).code == code


async def test_steps_say_what_went_wrong(ai: AiTasks, stand: Stand):  # noqa: F811
    """Шаги прогона идут по порядку, у шага с картинкой есть её адрес."""
    run = await ai.run(profile='ann 1', prompt='Log in')
    step = RunEntry(kind=EntryKind.STEP, text='Click “Sign in”', outcome='done', picture='004.jpg')
    stand.service.run_by_id[run.run_id].entries.append(step)
    steps = await ai.list_steps(run)
    assert [entry.text for entry in steps] == ['Log in', 'Done', 'Click “Sign in”']
    assert (steps[2].outcome, steps[2].screenshot) == ('done', f'/run-pictures/{run.run_id}/004.jpg')
    assert steps[0].screenshot is None


async def test_deleted_run_and_task_are_gone(ai: AiTasks, stand: Stand):  # noqa: F811
    """Скрипт убирает за собой прогон, потом и задачу, её остальные прогоны уходят с ней."""
    first = await ai.run(profile='ann 1', prompt='Log in')
    second = await ai.run(profile='ann 2', prompt='Log in')
    await ai.delete(first)
    assert [trashed.run_count for trashed in stand.service.trash.list_deleted()] == [1]
    assert (await refuse(ai.wait(first))).code == 'run_not_found'
    assert await ai.list_runs(task=second.task_id) == [second]
    await ai.delete_task(second.task_id, forever=True)
    assert len(stand.service.trash.list_deleted()) == 1
    assert await ai.list_tasks() == []
    assert (await refuse(ai.stop(second))).code == 'run_not_found'
    assert (await refuse(ai.list_runs(task=second.task_id))).code == 'task_not_found'


async def test_app_that_does_not_run():
    """Приложение не запущено: ошибка говорит, как его запустить."""
    async with AiTasks('http://127.0.0.1:1') as tasks:
        assert 'Start it: antidetect gui --no-show' in str(await refuse(tasks.list_ais()))


@pytest.mark.parametrize(('answer', 'status'), [
    (JSONResponse({'detail': 'Not Found'}, status_code=404), 404),
    (HTMLResponse('<title>Pictures</title>'), 200),
])
async def test_port_of_other_program(answer: Response, status: int):
    """На порту 8188 другая программа, ComfyUI берёт его же: ошибка говорит об этом, а не о разборе JSON."""
    app = FastAPI()
    app.add_api_route('/api/ai', lambda: answer)
    async with serve(app) as port, AiTasks(f'http://127.0.0.1:{port}') as tasks:
        assert str(await refuse(tasks.list_ais())) == f'http://127.0.0.1:{port} is not the app: it answers {status}'


async def test_app_with_token(stand: Stand, monkeypatch: pytest.MonkeyPatch):  # noqa: F811
    """Токен берётся из ANTIDETECT_TOKEN или из параметра, без него приложение отказывает."""
    app = FastAPI()
    warm_up = WarmUpService(stand.service.manager)
    LocalApi(manager=stand.service.manager, ai=stand.service, warm_up=warm_up).register(app=app, token='secret')
    async with serve(app) as port:
        address = f'http://127.0.0.1:{port}'
        async with AiTasks(address) as tasks:
            assert (await refuse(tasks.list_ais())).code == 'token_required'
        async with AiTasks(address, token='secret') as tasks:
            assert [source.name for source in await tasks.list_ais()] == ['Venice', 'OpenRouter']
        monkeypatch.setenv('ANTIDETECT_TOKEN', 'secret')
        async with AiTasks(address) as tasks:
            assert await tasks.list_tasks() == []
