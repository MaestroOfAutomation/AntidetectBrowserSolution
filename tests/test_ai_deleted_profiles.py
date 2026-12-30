"""Профиль удаляют, пока в нём задача AI automation: она кончается с причиной, а расписание живёт дальше."""
import asyncio
from collections.abc import Callable
from datetime import timedelta

import pytest
from patchright._impl._errors import TargetClosedError

from antidetect.ai.service import AiService
from antidetect.ai.start_planner import StartPlanner
from antidetect.ai.structures import AiRun, AiTask, EntryKind, RunEntry, RunStatus, StartPlan
from antidetect.constants import DELETED_PROFILE_TEXT
from antidetect.gui.app import GuiServer
from antidetect.manager import ProfileManager, ProfileOpenElsewhereError
from antidetect.store import Store
from antidetect.structures import utc_now
from tests.conftest import wait_until
from tests.test_ai_pauses import (
    GOOD,
    NO_MONEY,
    Stand,
    StubAgent,
    give_known_exit,
    make_geo,
    stand,  # noqa: F401
    wait_for_question,
)

EVERY_DAY = list(range(7))
GONE_TEXT = 'A profile of this task is deleted: choose the profiles again'


def hold_model(stand: Stand) -> asyncio.Event:  # noqa: F811
    """Модель думает, пока тест не отпустит её."""
    is_let_go = asyncio.Event()
    answer = stand.answer

    async def think(client, body: dict):
        await is_let_go.wait()

        return await answer(client=client, body=body)

    stand.answer = think

    return is_let_go


async def ask_in_run(stand: Stand, monkeypatch: pytest.MonkeyPatch) -> AiRun:  # noqa: F811
    """Прогон, который посреди работы спросил человека."""
    with monkeypatch.context() as patch:
        patch.setattr(StubAgent, 'work', lambda agent: agent.ask_person('Which plan?'))
        [run] = await stand.start(['p1'])
        await wait_for_question(run, count=1)

    return run


async def bring_run(stand: Stand, monkeypatch: pytest.MonkeyPatch, stage: str) -> AiRun:  # noqa: F811
    """Доводит прогон в профиле p1 до нужного места и возвращает его."""
    if stage == 'asks':
        return await ask_in_run(stand, monkeypatch=monkeypatch)

    if stage == 'asks before its browser':
        give_known_exit(stand, monkeypatch=monkeypatch, proxy_id=None)
        [run] = await stand.start(['p1'])
        await wait_for_question(run, count=1)

        return run

    if stage == 'waits for money':
        stand.fail = lambda key, text: NO_MONEY
        [run] = await stand.start(['p1'])
        await stand.wait_for_pause(count=1)

        return run

    hold_model(stand)
    if stage == 'waits for its turn':
        [first, run] = await stand.start(['p2', 'p1'], parallel=1)
        await wait_until(lambda: first.status is RunStatus.RUNNING, 'первый прогон не начался')

        return run

    [run] = await stand.start(['p1'])
    if stage == 'works':
        await wait_until(lambda: run.status is RunStatus.RUNNING, 'прогон не начался')

    return run


@pytest.mark.parametrize('stage', [
    'asks', 'asks before its browser', 'waits for money', 'waits for its turn', 'works', 'has just started',
])
async def test_deleted_profile_ends_run(stand: Stand, monkeypatch: pytest.MonkeyPatch, stage: str):  # noqa: F811
    """Где бы прогон ни стоял, он кончается с причиной и больше ничего не ждёт. Профиль вернули: сам он не оживает."""
    service = stand.service
    run = await bring_run(stand, monkeypatch=monkeypatch, stage=stage)
    await service.manager.delete_profile('p1')
    assert await stand.finish([run]) == [(RunStatus.STOPPED, None)]
    assert (run.verdict_reason, run.entries[-1].text) == (DELETED_PROFILE_TEXT, DELETED_PROFILE_TEXT)
    assert (service.count_asking(), service.has_run('p1')) == (0, False)
    assert run not in [slot.run for slot in service.queue.slots]
    await service.manager.restore_profile('p1')
    service.stop_deleted()
    assert not service.is_busy(run)
    saved = AiService(ProfileManager(service.manager.store.data_path)).run_by_id[run.run_id]
    assert (saved.status, saved.is_broken_off) == (RunStatus.STOPPED, False)


async def test_run_goes_on_in_restored_profile(stand: Stand, monkeypatch: pytest.MonkeyPatch):  # noqa: F811
    """Профиль вернули из корзины: человек сам просит прогон идти дальше, и тот доходит до конца."""
    run = await ask_in_run(stand, monkeypatch=monkeypatch)
    await stand.service.manager.delete_profile('p1')
    await stand.finish([run])
    await stand.service.manager.restore_profile('p1')
    stand.service.say(run=run, text='Go on', source_id='s1', model='m')
    assert await stand.finish([run]) == [GOOD]


async def test_queue_moves_past_deleted_profile(stand: Stand):  # noqa: F811
    """Прогон удалённого профиля отдаёт своё место: соседи по запуску доходят до конца."""
    think = hold_model(stand)
    runs = await stand.start(['p1', 'p2', 'p3'], parallel=1)
    await wait_until(lambda: runs[0].status is RunStatus.RUNNING, 'первый прогон не начался')
    await stand.service.manager.delete_profile('p1')
    think.set()
    assert await stand.finish(runs) == [(RunStatus.STOPPED, None), GOOD, GOOD]


@pytest.mark.parametrize('has_steps', [False, True])
async def test_closing_browser_is_no_reason(stand: Stand, monkeypatch: pytest.MonkeyPatch, has_steps: bool):  # noqa: F811
    """Удаление сначала закрывает браузер, и прогон кончается раньше, чем профиль исчез: причина всё равно удаление."""
    run_by_name: dict[str, AiRun] = {}
    is_closed = asyncio.Event()

    async def lose_page(client, body: dict):
        await is_closed.wait()
        raise TargetClosedError

    async def close_browser(profile_id: str):
        is_closed.set()
        await stand.finish([run_by_name['p1']])

    stand.answer = lose_page
    monkeypatch.setattr(stand.service.manager, 'stop', close_browser)
    [run] = await stand.start(['p1'])
    run_by_name['p1'] = run
    await wait_until(lambda: run.status is RunStatus.RUNNING, 'прогон не начался')
    if has_steps:
        run.entries.append(RunEntry(kind=EntryKind.STEP, text='click button "Buy"'))
    await stand.service.manager.delete_profile('p1')
    assert (run.status, run.verdict_reason) == (RunStatus.STOPPED, DELETED_PROFILE_TEXT)


async def test_refused_deletion_keeps_run(stand: Stand, monkeypatch: pytest.MonkeyPatch):  # noqa: F811
    """Профиль открыт в другой программе и не удалился: вопрос прогона всё ещё ждёт ответа."""
    run = await bring_run(stand, monkeypatch=monkeypatch, stage='asks before its browser')
    monkeypatch.setattr('antidetect.manager.ChromeProcess.is_running', lambda self: True)
    with pytest.raises(ProfileOpenElsewhereError):
        await stand.service.manager.delete_profile('p1')
    stand.service.stop_deleted()
    await asyncio.sleep(0)
    assert run.status is RunStatus.ASKING


async def test_profile_deleted_by_other_program(stand: Stand, monkeypatch: pytest.MonkeyPatch):  # noqa: F811
    """Профиль удалила команда или скрипт: открытое приложение видит это по папке и кончает прогон."""
    run = await ask_in_run(stand, monkeypatch=monkeypatch)
    await stand.service.manager.take_outside_changes()
    server = GuiServer(stand.service.manager)
    server.state.ai = stand.service
    server.folder_interval_s = 0.01
    worker = asyncio.create_task(server.folder_worker())
    await ProfileManager(stand.service.manager.store.data_path).delete_profile('p1')
    assert await stand.finish([run]) == [(RunStatus.STOPPED, None)]
    worker.cancel()
    assert run.verdict_reason == DELETED_PROFILE_TEXT


@pytest.mark.parametrize('is_first_app', [True, False])
async def test_broken_off_run_of_deleted_profile(stand: Stand, monkeypatch: pytest.MonkeyPatch, is_first_app: bool):  # noqa: F811
    """
    Приложение убили, профиль потом удалили: продолжить прогон не предлагают, его почта снова в списке.

    Второму приложению с этой папкой живой прогон первого тоже кажется оборванным, и оно его не трогает.
    """
    service = stand.service
    service.lists.save('emails', ['bob'])
    task = AiTask(prompt='Log in')
    service.save_task(task)
    service._save_run(AiRun(
        task_id=task.task_id,
        profile_id='p1',
        profile_name='ann 1',
        model='m',
        status=RunStatus.RUNNING,
        line_by_list={'emails': 'ann'},
    ))
    monkeypatch.setattr(Store, 'is_first_app', lambda self: is_first_app)
    manager = ProfileManager(service.manager.store.data_path)
    after = AiService(manager)
    assert len(after.list_broken_off()) == 1
    await manager.delete_profile('p1')
    assert len(after.list_broken_off()) == (not is_first_app)
    assert after.lists.read('emails') == (['ann', 'bob'] if is_first_app else ['bob'])


def plan_task(stand: Stand, **plan) -> tuple[AiTask, Callable]:  # noqa: F811
    """Задача по расписанию в профилях p1 и p2 и то, что запускает её: её время пришло минуту назад."""
    fields = {'prompt': 'Log in', 'source_id': 's1', 'model': 'm', 'profile_ids': ['p1', 'p2']}
    stand.service.save_form(AiTask(task_id='t1', plan=StartPlan(week_days=EVERY_DAY, **plan), **fields))
    planner = StartPlanner(stand.service)

    async def start() -> list[str]:
        known_ids = set(stand.service.run_by_id)
        task = stand.service.task_by_id['t1']
        task.planned.next_at = utc_now() - timedelta(minutes=1)
        stand.service.save_task(task)
        await planner.start_due()
        runs = [run for run in stand.service.list_runs('t1') if run.run_id not in known_ids]
        if runs:
            await stand.finish(runs)

        return sorted(run.profile_id for run in runs)

    return planner, start


@pytest.mark.parametrize('plan', [{}, {'interval_min': 30}])
async def test_schedule_goes_on_without_deleted(stand: Stand, plan: dict):  # noqa: F811
    """Одного профиля задачи больше нет: по расписанию идут остальные, без жалоб. Вернули его: идёт и он."""
    planner, start = plan_task(stand, **plan)
    await stand.service.manager.delete_profile('p1')
    assert await start() == ['p2']
    assert (planner.list_missed(), stand.service.task_by_id['t1'].profile_ids) == ([], ['p1', 'p2'])
    await stand.service.manager.restore_profile('p1')
    assert await start() == ['p1', 'p2']


async def test_question_in_deleted_profile_blocks_no_plan(stand: Stand, monkeypatch: pytest.MonkeyPatch):  # noqa: F811
    """Прогон спросил и остался без профиля: раньше задача с перерывом больше не начиналась и молчала об этом."""
    planner, start = plan_task(stand, interval_min=30)
    give_known_exit(stand, monkeypatch=monkeypatch, proxy_id='home')
    stand.exit_geo = make_geo(ip='198.51.100.9', city='Warsaw').model_copy(update={'country_code': 'PL'})
    [run] = await stand.service.start(stand.service.task_by_id['t1'], row_ids=['p1'])
    await wait_for_question(run, count=1)
    assert await start() == []
    await stand.service.manager.delete_profile('p1')
    await stand.finish([run])
    assert await start() == ['p2']


@pytest.mark.parametrize('plan', [{}, {'interval_min': 30}])
async def test_schedule_without_profiles_says_why(stand: Stand, plan: dict):  # noqa: F811
    """Удалили все профили задачи: окно говорит, почему она не началась. Вернули один: «Start now» и расписание снова работают."""
    planner, start = plan_task(stand, **plan)
    for profile_id in ('p1', 'p2'):
        await stand.service.manager.delete_profile(profile_id)
    assert await start() == []
    [task] = planner.list_missed()
    assert task.planned.problem == GONE_TEXT
    assert await planner.start_missed([task]) == [f'Log in: {GONE_TEXT}']
    await stand.service.manager.restore_profile('p2')
    assert await planner.start_missed([task]) == []
    assert planner.list_missed() == []
    await stand.finish(stand.service.list_runs('t1'))
    assert await start() == ['p2']
