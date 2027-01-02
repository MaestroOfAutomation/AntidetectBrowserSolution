"""Предел на весь запуск: дошли до него, и новые прогоны ждут слова человека, а начатые доделывают."""

import asyncio
from pathlib import Path

import pytest
from nicegui.testing import user_simulation

from antidetect.ai.run_queue import RunSlot
from antidetect.ai.service import AiService
from antidetect.ai.structures import AiRun, AiTask, RunStatus, Verdict
from antidetect.gui.ai_routes import AiRoutes
from antidetect.gui.run_news import RunNews
from antidetect.gui.state import GuiState
from antidetect.gui.structures import RunNotice
from antidetect.gui.tasks import TasksPage
from antidetect.manager import ProfileManager
from antidetect.structures import AiSource, Profile
from tests.conftest import wait_until
from tests.test_gui_cookies import press_button


@pytest.fixture
def state(tmp_path: Path) -> GuiState:
    """Приложение без окна."""
    return GuiState(ProfileManager(tmp_path))


@pytest.fixture
def service(state: GuiState, monkeypatch: pytest.MonkeyPatch) -> AiService:
    """Служба с пятью профилями, каждый прогон стоит 40 центов и сразу удаётся."""
    service = state.ai
    service.max_start_delay_s = 0.5
    for number in range(5):
        service.manager.store.save_profile(Profile(profile_id=f'p{number}', name=f'shop {number}'))
    service.save_source(AiSource(source_id='s1', name='Venice', url='https://ai.example/v1', key='k', model='cheap'))

    async def work(run: AiRun, slot: RunSlot, is_continued: bool):
        run.cost_usd += 0.4
        run.status = RunStatus.DONE
        run.verdict = Verdict.SUCCESS

    monkeypatch.setattr(service, '_work', work)
    monkeypatch.setattr(service, '_choose_start_delay', lambda is_first: 0.0)
    monkeypatch.setattr('antidetect.ai.service.ChromeSetup.check_browser', lambda setup, browser: None)

    return service


async def start(service: AiService, limit_usd: float | None) -> list[AiRun]:
    """Запуск в пяти профилях по одному, он стоит или закончился."""
    task = AiTask(
        task_id='t1', prompt='Open shop.example', profile_ids=[f'p{number}' for number in range(5)],
        source_id='s1', model='cheap', parallel=1, start_limit_usd=limit_usd, uses_new_profiles=False,
    )
    runs = await service.start(task)
    await wait_still(service, runs)

    return runs


async def wait_still(service: AiService, runs: list[AiRun]):
    """Дождаться, когда никто не работает: остальные стоят у предела или их не осталось."""
    await wait_until(
        lambda: all(service.is_start_stopped(run) or not service.is_busy(run) for run in runs),
        message='The runs still work',
    )


@pytest.mark.parametrize(('limit_usd', 'done_count'), [(None, 5), (0.5, 2), (0.8, 2), (10.0, 5)])
async def test_limit_stops_next_runs(service: AiService, limit_usd: float | None, done_count: int):
    """Предел не задан: идут все. Задан: начатый прогон доделывает и чуть выходит за него, следующий не начинается."""
    runs = await start(service, limit_usd)
    assert sum(run.status is RunStatus.DONE for run in runs) == done_count
    assert [len(waiting) for waiting in service.list_stopped_starts()] == ([5 - done_count] if done_count < 5 else [])
    await service.stop_all()


async def test_person_allows_as_much_again(service: AiService):
    """Слово человека разрешает ещё столько же, а предел, который он с тех пор поменял в задаче, считается новым."""
    runs = await start(service, 0.5)
    service.allow_more(runs[-1])
    await wait_still(service, runs)
    assert service.calculate_start_cost(runs[0]) == pytest.approx(1.6)
    [[left]] = service.list_stopped_starts()
    task = service.task_by_id['t1']
    service.save_task(task.model_copy(update={'start_limit_usd': 5.0}))
    assert service.get_limit_step(left) == 5.0
    service.allow_more(left)
    await wait_still(service, runs)
    assert not service.list_stopped_starts()
    assert all(run.start_limit_usd == pytest.approx(6.6) for run in runs)


async def test_limit_survives_restart(service: AiService, tmp_path: Path):
    """Приложение закрыли у предела: после «Go on» прогоны снова стоят, а не тратят дальше сами."""
    await start(service, 0.5)
    await service.stop_all()
    again = AiService(ProfileManager(tmp_path))
    broken = again.list_broken_off()
    assert [run.start_limit_usd for run in broken] == [0.5] * 3
    assert again.go_on(broken) == []
    await wait_until(again.list_stopped_starts, message='No start has stopped')
    assert len(again.list_stopped_starts()[0]) == 3
    await again.stop_all()


async def test_next_try_counts_into_start(service: AiService):
    """Новая попытка тратит деньги того же запуска: предел у неё тот же, прежняя попытка в сумме."""
    runs = await start(service, 2.0)
    runs[0].verdict = Verdict.FAILED
    service.try_again(runs[0], text_by_name={})
    [again] = [run for run in service.run_by_id.values() if run.first_run_id]
    assert again.start_limit_usd == 2.0
    await wait_until(lambda: service.is_start_stopped(again), message='The next try has not stopped')
    await service.stop_all()


@pytest.mark.parametrize(('button', 'done_count'), [('Allow $0.50 more', 4), ('Stop them', 2)])
async def test_line_asks_about_limit(state: GuiState, service: AiService, button: str, done_count: int):
    """Полоса над задачами: сколько потрачено, сколько прогонов ждут. Разрешить ещё или остановить ждущих."""
    runs = await start(service, 0.5)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        await user.should_see('$0.80 is spent, as much as you allow one start. 3 runs wait.')
        press_button(user, button)
        # Нажатие доходит до страницы на следующем витке цикла.
        await asyncio.sleep(0.1)
        await wait_still(service, runs)
    assert sum(run.status is RunStatus.DONE for run in runs) == done_count
    assert len([run for run in runs if run.status is RunStatus.STOPPED]) == (3 if button == 'Stop them' else 0)
    await service.stop_all()


async def test_limit_is_told_once(state: GuiState, service: AiService):
    """Дошли до предела: одно сообщение на запуск и единица в заголовке окна, до следующего предела тихо."""
    news = RunNews(state)
    runs = await start(service, 0.5)
    text = 'Open shop.example: $0.80 is spent, as much as you allow one start.'
    assert news.take() == [RunNotice(
        title='3 runs wait for you', text=text, tag=f'limit {runs[0].batch_id}', run_id=runs[2].run_id,
    )]
    assert (news.take(), news.count()) == ([], 1)
    await service.stop_all()


async def test_script_hears_about_limit(state: GuiState, service: AiService):
    """Скрипт видит `paused` с причиной, его `continue` разрешает запуску ещё столько же."""
    runs = await start(service, 0.5)
    routes = AiRoutes(service)
    answer = await routes.get_run(runs[-1].run_id)
    assert (answer.status, answer.reason) == ('paused', '$0.80 is spent, as much as you allow one start.')
    await routes.continue_run(runs[-1].run_id)
    await wait_still(service, runs)
    assert sum(run.status is RunStatus.DONE for run in runs) == 4
    await service.stop_all()


def test_old_task_has_no_limit():
    """Задача прежней версии читается без предела."""
    assert AiTask.model_validate({'prompt': 'Open shop.example'}).start_limit_usd is None
