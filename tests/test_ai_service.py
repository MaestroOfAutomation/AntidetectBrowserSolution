import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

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
from antidetect.manager import ProfileManager


@pytest.fixture
def service(tmp_path) -> AiService:
    """Служба с одной задачей."""
    service = AiService(ProfileManager(tmp_path / 'data'))
    service.save_task(AiTask(task_id='t1', prompt='Log in'))

    return service


def end_run(service: AiService, number: int, **changes) -> tuple[AiRun, RunSlot]:
    """Неудачный прогон, у которого ещё открыт свой браузер, и его место в очереди."""
    entries = [RunEntry(kind=EntryKind.PERSON, text='Log in'), RunEntry(kind=EntryKind.STEP, text='click')]
    fields = {'run_id': f'r{number}', 'profile_id': f'p{number}', 'profile_name': f'ann {number}', 'verdict': Verdict.FAILED}
    run = AiRun(task_id='t1', model='m', status=RunStatus.DONE, entries=entries, **(fields | changes))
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
    assert (run.entries[-1].text == MANY_WINDOWS_TEXT) is has_note
