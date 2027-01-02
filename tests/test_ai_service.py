import asyncio
import contextlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from antidetect.ai.constants import MANY_WINDOWS_TEXT
from antidetect.ai.run_queue import RunSlot
from antidetect.ai.service import AiService
from antidetect.ai.structures import (
    AfterRun,
    AiRun,
    AiTask,
    EntryKind,
    RunEntry,
    RunStatus,
    Verdict,
)
from antidetect.manager import (
    ProfileAlreadyRunningError,
    ProfileManager,
    ProfileOpenElsewhereError,
)
from antidetect.structures import Profile


@pytest.fixture
def service(tmp_path) -> AiService:
    """Служба с одной задачей."""
    service = AiService(ProfileManager(tmp_path / 'data'))
    service.save_task(AiTask(task_id='t1', prompt='Log in'))

    return service


def end_run(service: AiService, number: int, **changes) -> tuple[AiRun, RunSlot]:
    """Неудачный прогон, у которого ещё открыт свой браузер, и его место в очереди."""
    entries = [RunEntry(kind=EntryKind.PERSON, text='Log in'), RunEntry(kind=EntryKind.STEP, text='click')]
    fields = {'run_id': f'r{number}', 'profile_id': f'p{number}', 'profile_name': f'ann {number}', 'verdict': Verdict.FAILED, 'status': RunStatus.DONE}
    run = AiRun(task_id='t1', model='m', entries=entries, **(fields | changes))
    service._save_run(run)
    session = SimpleNamespace(run_id=run.run_id, list_tabs=list, plan=SimpleNamespace(headless=run.is_headless))
    service.manager.determine_state(run.profile_id).session = session

    return run, service.queue.join(run=run, limit=1, is_continued=False)


@pytest.mark.parametrize(('changes', 'closed_count', 'has_note'), [
    ({}, 3, True),
    ({'verdict': Verdict.SUCCESS}, 23, False),
    # Человек сам попросил оставить все окна.
    ({'after_run': AfterRun.KEEP}, 0, False),
    ({'is_headless': True}, 23, False),
])
async def test_failed_runs_leave_few_windows(service, monkeypatch, changes: dict, closed_count: int, has_note: bool):
    """Сайт не пустил ни один профиль: двадцать окон остаются посмотреть, следующие закрываются, и прогон говорит почему."""
    closed_ids: list[str] = []
    monkeypatch.setattr(service.manager, 'stop', AsyncMock(side_effect=closed_ids.append))
    for number in range(23):
        run, slot = end_run(service, number=number, **changes)
        service.job_by_run_id = {run.run_id: asyncio.current_task()}
        await service._end_job(run=run, slot=slot)
    assert len(closed_ids) == closed_count
    assert (run.entries[-2].text == MANY_WINDOWS_TEXT) is has_note
    # Последняя строка прогона говорит, чем он кончился: её показывает список.
    assert run.entries[-1].text == 'click'


async def test_full_disk_still_closes_browser(service: AiService, monkeypatch: pytest.MonkeyPatch):
    """Диск полон, пометку о закрытом окне не записать: браузер всё равно закрывается."""
    monkeypatch.setattr(service, 'max_left_windows', 0)
    stop = AsyncMock()
    monkeypatch.setattr(service.manager, 'stop', stop)
    run, slot = end_run(service, number=1)
    monkeypatch.setattr(service.manager.store, 'write_atomic', Mock(side_effect=OSError('No space left on device')))
    with contextlib.suppress(OSError):
        await service._end_job(run=run, slot=slot)
    assert stop.await_count == 1
    assert slot not in service.queue.slots


async def test_second_click_on_delete(service: AiService):
    """Двойной щелчок и вторая вкладка: удалить удалённое не ошибка."""
    run, _ = end_run(service, number=1)
    await asyncio.gather(service.delete_runs([run]), service.delete_runs([run]))
    assert service.run_by_id == {}
    await asyncio.gather(service.delete_task('t1'), service.delete_task('t1'))
    assert service.task_by_id == {}


@pytest.mark.parametrize(('has_steps', 'lines'), [(False, ['ann', 'bob']), (True, ['bob'])])
def test_killed_run_returns_its_line(service: AiService, has_steps: bool, lines: list[str]):
    """Приложение убили, человек нажал «Leave as is»: почта прогона, который ничего не сделал, снова в списке, а введённая на сайте нет."""
    service.lists.save('emails', ['bob'])
    run, _ = end_run(service, number=1, status=RunStatus.RUNNING, line_by_list={'emails': 'ann'}, text_by_name={'email': 'ann'})
    if not has_steps:
        del run.entries[1:]
        service._save_run(run)
    after = AiService(ProfileManager(service.manager.store.data_path))
    broken_runs = after.list_broken_off()
    assert len(broken_runs) == 1
    after.leave(broken_runs)
    assert (after.lists.read('emails'), after.list_broken_off()) == (lines, [])


async def test_full_disk_leaves_no_waiting_run(service: AiService, monkeypatch: pytest.MonkeyPatch):
    """Диск кончился, пока прогон записывался: он не ждёт своей очереди вечно."""
    run, _ = end_run(service, number=1)
    monkeypatch.setattr(service.manager.store, 'write_atomic', Mock(side_effect=OSError('No space left on device')))
    with pytest.raises(OSError, match='No space'):
        service._start_job(run=run, limit=1, is_continued=False, start_delay_s=0.0)
    await asyncio.wait([service.job_by_run_id[run.run_id]])
    assert not service.is_busy(run)
    assert service.queue.slots[1:] == []


async def test_closed_browser_is_news_for_window(service: AiService, monkeypatch: pytest.MonkeyPatch):
    """Остановленный прогон ещё закрывает браузер, и повторить его нельзя. Закрыл: окно узнаёт об этом и даёт «Try again»."""
    service.manager.store.save_profile(Profile(profile_id='p1', name='ann 1'))
    run, _ = end_run(service, number=1, verdict=None)
    is_closed = asyncio.Event()

    async def work(**options):
        await asyncio.Event().wait()

    async def close(**options):
        await is_closed.wait()

    monkeypatch.setattr(service, '_work', work)
    monkeypatch.setattr(service, '_end_job', close)
    service._start_job(run=run, limit=1, is_continued=False, start_delay_s=0.0)
    await asyncio.sleep(0.01)
    stop = asyncio.create_task(service.stop(run))
    await asyncio.sleep(0.01)
    version = service.version
    assert (run.status, service.can_try_again(run)) == (RunStatus.STOPPED, False)
    is_closed.set()
    await stop
    assert service.can_try_again(run)
    assert service.version > version


async def test_run_takes_browser_opened_meanwhile(service: AiService, monkeypatch: pytest.MonkeyPatch):
    """Человек запускал профиль в тот же миг: прогон работает в его браузере и не считает его своим."""
    profile = service.manager.store.save_profile(Profile(profile_id='p1', name='ann'))
    run = AiRun(task_id='t1', profile_id='p1', profile_name='ann', model='m')
    session = SimpleNamespace(profile=profile, run_id=None, context=None, plan=SimpleNamespace(display_language=None, languages=[]))

    async def start(**options):
        service.manager.determine_state('p1').session = session
        raise ProfileAlreadyRunningError('Profile ann is running already')

    monkeypatch.setattr('antidetect.ai.service.attach_humanize', Mock())
    monkeypatch.setattr(service.manager, 'start', start)
    assert await service._open_browser(run, known_geo=None, allow_own_ip=False) is session
    assert session.run_id is None


async def test_run_of_profile_open_in_other_app(service: AiService, monkeypatch: pytest.MonkeyPatch):
    """Профиль открыт в другом приложении: браузера здесь нет, прогон говорит об этом."""
    run = AiRun(task_id='t1', profile_id='p1', profile_name='ann', model='m')
    monkeypatch.setattr(service.manager, 'start', AsyncMock(side_effect=ProfileOpenElsewhereError('Open elsewhere')))
    with pytest.raises(ProfileOpenElsewhereError):
        await service._open_browser(run, known_geo=None, allow_own_ip=False)
