"""Корзина задач и результатов AI automation."""
import json
from datetime import timedelta
from pathlib import Path

import pytest

from antidetect.ai.constants import RUN_FILE, TASK_FILE
from antidetect.ai.service import AiService
from antidetect.ai.structures import (
    AiRun,
    AiTask,
    EntryKind,
    RunEntry,
    RunStatus,
    StartPlan,
    Verdict,
)
from antidetect.manager import ProfileManager
from antidetect.structures import utc_now
from antidetect.trash import NotInTrashError, TrashBusyError


def add_run(service: AiService, run_id: str, task_id: str = 't1') -> AiRun:
    """Законченный прогон со снимком и результатом."""
    run = AiRun(
        run_id=run_id,
        task_id=task_id,
        profile_id=f'p-{run_id}',
        profile_name='ann',
        model='m',
        status=RunStatus.DONE,
        verdict=Verdict.SUCCESS,
        values={'email': f'{run_id}@mail.example'},
        entries=[RunEntry(kind=EntryKind.PERSON, text='Log in')],
    )
    service.run_by_id[run_id] = run
    service._save_run(run)
    (service.get_run_folder(run) / '001.jpg').write_bytes(b'picture')

    return run


@pytest.fixture
def service(tmp_path: Path) -> AiService:
    """Задача с расписанием, заметками и тремя прогонами."""
    service = AiService(ProfileManager(tmp_path / 'data'))
    service.save_task(AiTask(
        task_id='t1',
        name='Accounts',
        prompt='Log in',
        notes='Close the cookie window',
        plan=StartPlan(week_days=list(range(7)), start_times=['09:00']),
    ))
    for run_id in ('r1', 'r2', 'r3'):
        add_run(service, run_id=run_id)

    return service


def list_files(service: AiService) -> list[str]:
    """Все файлы задачи на своих местах."""
    folder = service.folder / 't1'

    return sorted(path.relative_to(folder).as_posix() for path in folder.rglob('*') if path.is_file())


async def test_task_comes_back_whole(service):
    """Удалённая задача ждёт в корзине и возвращается с прогонами, результатами, заметками и расписанием."""
    files = list_files(service)
    values = {run_id: run.values for run_id, run in service.run_by_id.items()}
    trash_id = await service.delete_task('t1')
    assert (service.task_by_id, service.run_by_id, list_files(service)) == ({}, {}, [])
    [trashed] = service.trash.list_deleted()
    assert (trashed.name, trashed.has_task, trashed.run_count, trashed.size_bytes > 0) == ('Accounts', True, 3, True)
    await service.restore_deleted(trash_id)
    task = service.task_by_id['t1']
    assert (task.notes, task.plan.start_times) == ('Close the cookie window', ['09:00'])
    assert list_files(service) == files
    assert {run_id: run.values for run_id, run in service.run_by_id.items()} == values
    assert (service.trash.list_deleted(), service.deleted_run_by_id) == ([], {})


async def test_missed_starts_are_not_made_up(service):
    """Пока задача лежала в корзине, её время прошло: вернувшись, она ждёт следующего, а не стартует сразу."""
    service.task_by_id['t1'].planned.next_at = utc_now() - timedelta(days=3)
    service.save_task(service.task_by_id['t1'])
    await service.restore_deleted(await service.delete_task('t1'))
    assert service.task_by_id['t1'].planned.next_at > utc_now()


async def test_deleted_task_stays_deleted_after_start(service):
    """Новый запуск приложения не видит того, что лежит в корзине, и может это вернуть."""
    trash_id = await service.delete_task('t1')
    # Так читают папку и версии до 6.3.
    assert not [*service.folder.glob(f'*/{TASK_FILE}'), *service.folder.glob(f'*/*/{RUN_FILE}')]
    later = AiService(service.manager)
    assert (later.task_by_id, later.run_by_id) == ({}, {})
    await later.restore_deleted(trash_id)
    assert sorted(later.run_by_id) == ['r1', 'r2', 'r3']


async def test_runs_come_back_to_their_task(service):
    """Удалённые прогоны уходят вместе с файлами и возвращаются к своей задаче, которая жила дальше."""
    [trash_id] = await service.delete_runs([service.run_by_id['r1'], service.run_by_id['r2']])
    assert list(service.run_by_id) == ['r3']
    [trashed] = service.trash.list_deleted()
    assert (trashed.has_task, trashed.run_count) == (False, 2)
    service.task_by_id['t1'].notes = 'A new note'
    service.save_task(service.task_by_id['t1'])
    await service.restore_deleted(trash_id)
    assert sorted(service.run_by_id) == ['r1', 'r2', 'r3']
    assert (service.get_run_folder(service.run_by_id['r1']) / '001.jpg').read_bytes() == b'picture'
    task_text = (service.folder / 't1' / TASK_FILE).read_text()
    assert (service.task_by_id['t1'].notes, json.loads(task_text)['notes']) == ('A new note', 'A new note')


@pytest.mark.parametrize('is_gone', [False, True])
async def test_runs_of_deleted_task_come_back(service, is_gone: bool):
    """Задачу удалили позже прогонов: с прогонами возвращается и она, стёртая навсегда — копией без расписания."""
    [runs_id] = await service.delete_runs([service.run_by_id['r1']])
    await service.delete_task('t1', is_forever=is_gone)
    await service.restore_deleted(runs_id)
    assert sorted(service.run_by_id) == (['r1'] if is_gone else ['r1', 'r2', 'r3'])
    assert bool(service.task_by_id['t1'].plan.week_days) is not is_gone
    assert service.trash.list_deleted() == []


async def test_runs_of_two_tasks_lie_apart(service):
    """Из результатов удалены прогоны двух задач: в корзине две строки, каждая со своей задачей."""
    service.save_task(AiTask(task_id='t2', name='Prices', prompt='Compare'))
    other = add_run(service, run_id='r9', task_id='t2')
    trash_ids = await service.delete_runs([service.run_by_id['r1'], other])
    assert len(trash_ids) == 2
    assert {trashed.name for trashed in service.trash.list_deleted()} == {'Accounts', 'Prices'}


async def test_forever_leaves_nothing(service):
    """«Навсегда» не оставляет в папке данных ни задачи, ни прогонов, ни следа в корзине."""
    assert await service.delete_runs(runs=[service.run_by_id['r1']], is_forever=True) == []
    assert await service.delete_task('t1', is_forever=True) is None
    assert not [path for path in service.folder.rglob('*') if path.is_file()]


@pytest.mark.parametrize('has_task', [True, False])
async def test_busy_files_stay_where_they_are(service, monkeypatch, has_task: bool):
    """Windows держит файл второго прогона: ничего не пропало, ни на диске, ни в окне, ошибка называет задачу."""
    files = list_files(service)
    rename_folder = service.manager.store.rename_folder

    def rename(path: Path, new_path: Path):
        if path.name in ('r2', 't1'):
            raise PermissionError(13, 'Access is denied')

        rename_folder(path=path, new_path=new_path)

    monkeypatch.setattr(service.manager.store, 'rename_folder', rename)
    deletion = service.delete_task('t1') if has_task else service.delete_runs(list(service.run_by_id.values()))
    with pytest.raises(TrashBusyError, match='Accounts'):
        await deletion
    assert list_files(service) == files
    assert ('t1' in service.task_by_id, sorted(service.run_by_id)) == (True, ['r1', 'r2', 'r3'])
    assert (service.deleted_run_by_id, service.trash.list_deleted()) == ({}, [])


async def test_trash_empties_itself(service, monkeypatch):
    """Через 30 дней задача стирается сама, за день до этого она ещё на месте."""
    await service.delete_runs([service.run_by_id['r1']])
    await service.delete_task('t1')
    now = utc_now()
    monkeypatch.setattr('antidetect.ai.task_trash.utc_now', lambda: now + timedelta(days=29))
    assert service.trash.clean() == 0
    monkeypatch.setattr('antidetect.ai.task_trash.utc_now', lambda: now + timedelta(days=30, seconds=1))
    assert service.trash.clean() == 2
    assert not [path for path in service.folder.rglob('*') if path.is_file()]


async def test_second_restore_says_it_is_gone(service):
    """Две вкладки вернули одно и то же: вторая узнаёт, что этого в корзине уже нет."""
    trash_id = await service.delete_task('t1')
    await service.restore_deleted(trash_id)
    with pytest.raises(NotInTrashError):
        await service.restore_deleted(trash_id)
    assert sorted(service.run_by_id) == ['r1', 'r2', 'r3']
