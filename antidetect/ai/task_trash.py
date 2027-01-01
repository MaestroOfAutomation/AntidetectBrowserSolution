import shutil
import time
from datetime import timedelta
from pathlib import Path

from loguru import logger
from pydantic import ValidationError

from antidetect.ai.constants import AI_DIR, TASK_FILE, TRASHED_TASK_DIR
from antidetect.ai.structures import AiRun, AiTask, TrashedTask
from antidetect.constants import (
    TRASH_DAYS,
    TRASH_DIR,
    TRASH_FILE,
    TRASHED_FOLDER_BUSY_TEXT,
)
from antidetect.store import Store
from antidetect.structures import utc_now
from antidetect.trash import NotInTrashError, Trash, TrashBusyError


class TaskTrash:
    """
    Deleted tasks with their runs and runs deleted alone, each one can come back for some days.
    """

    def __init__(self, store: Store):
        self.store: Store = store
        self.tasks_path: Path = store.data_path / AI_DIR
        self.path: Path = self.tasks_path / TRASH_DIR
        self.keep_time: timedelta = timedelta(days=TRASH_DAYS)
        self.left_age_s: float = 3600.0

    def _save_mark(self, trashed: TrashedTask):
        """
        Save what a folder of the trash holds.
        """
        self.store.write_atomic(
            path=self.path / trashed.trash_id / TRASH_FILE,
            text=trashed.model_dump_json(indent=2),
        )

    def _move_runs(
        self,
        runs: list[AiRun],
        source_path: Path,
        target_path: Path,
    ):
        """
        Move the folders of runs, all of them stay when one cannot go.
        """
        moved_ids: list[str] = []
        for run in runs:
            try:
                self.store.rename_folder(
                    path=source_path / run.run_id,
                    new_path=target_path / run.run_id,
                )

            except FileNotFoundError:
                continue

            except OSError:
                for run_id in moved_ids:
                    (target_path / run_id).rename(source_path / run_id)
                raise

            moved_ids.append(run.run_id)

    def _move_in(self, runs: list[AiRun], trashed: TrashedTask):
        """
        Move a task or some of its runs into a folder of the trash.
        """
        task_path: Path = self.tasks_path / trashed.task_id
        trashed_path: Path = self.path / trashed.trash_id / TRASHED_TASK_DIR
        if trashed.has_task:
            self.store.rename_folder(path=task_path, new_path=trashed_path)
            return

        trashed_path.mkdir(mode=0o700)
        shutil.copy2(task_path / TASK_FILE, trashed_path / TASK_FILE)
        self._move_runs(
            runs=runs,
            source_path=task_path,
            target_path=trashed_path,
        )

    def remove(self, trash_id: str):
        """
        Delete a folder of the trash for good, `clean()` ends what Windows holds now.
        """
        path: Path = self.path / trash_id
        # Trap: a killed deletion leaves half of a task, nobody may take it back.
        (path / TRASH_FILE).unlink(missing_ok=True)
        shutil.rmtree(path, ignore_errors=True)

    def put(self, task: AiTask, runs: list[AiRun], has_task: bool) -> str:
        """
        Move a task with its runs or only the runs into the trash and return their id there.
        """
        task_path: Path = self.tasks_path / task.task_id
        paths: list[Path] = (
            [task_path]
            if has_task
            else [task_path / run.run_id for run in runs]
        )
        trashed: TrashedTask = TrashedTask(
            task_id=task.task_id,
            name=task.title,
            has_task=has_task,
            run_count=len(runs),
            size_bytes=sum(map(Trash.count_bytes, paths)),
        )
        self._save_mark(trashed)
        try:
            self._move_in(runs=runs, trashed=trashed)

        except OSError as error:
            self.remove(trashed.trash_id)
            if not isinstance(error, PermissionError):
                raise

            raise TrashBusyError(
                TRASHED_FOLDER_BUSY_TEXT.format(profile=task.title),
            ) from error

        return trashed.trash_id

    def list_deleted(self) -> list[TrashedTask]:
        """
        Return the deleted tasks and runs, the last one first.
        """
        deleted: list[TrashedTask] = []
        for path in self.path.glob(f'*/{TRASH_FILE}'):
            try:
                trashed: TrashedTask = TrashedTask.model_validate_json(
                    path.read_bytes(),
                )

            except (OSError, ValidationError) as error:
                logger.warning(
                    'Deleted task not read',
                    path=str(path),
                    error=str(error),
                )
                continue

            deleted.append(trashed)

        return sorted(
            deleted,
            key=lambda trashed: trashed.deleted_at,
            reverse=True,
        )

    def get(self, trash_id: str) -> TrashedTask:
        """
        Return a deleted task or deleted runs by their id.
        """
        for trashed in self.list_deleted():
            if trashed.trash_id == trash_id:
                return trashed

        raise NotInTrashError(f'No deleted task {trash_id}')

    def find_task(self, task_id: str) -> TrashedTask | None:
        """
        Return the deleted task that some deleted runs belong to.
        """
        return next(
            (
                trashed
                for trashed in self.list_deleted()
                if trashed.has_task and trashed.task_id == task_id
            ),
            None,
        )

    def restore(self, trash_id: str) -> TrashedTask:
        """
        Move a deleted task or deleted runs back, what is there already stays as it is.
        """
        trashed: TrashedTask = self.get(trash_id)
        trashed_path: Path = self.path / trash_id / TRASHED_TASK_DIR
        task_path: Path = self.tasks_path / trashed.task_id
        try:
            if task_path.exists():
                for path in trashed_path.iterdir():
                    if not (task_path / path.name).exists():
                        self.store.rename_folder(
                            path=path,
                            new_path=task_path / path.name,
                        )
            else:
                self.store.rename_folder(path=trashed_path, new_path=task_path)

        except FileNotFoundError as error:
            raise NotInTrashError(f'No deleted task {trashed.name}') from error

        except PermissionError as error:
            raise TrashBusyError(
                TRASHED_FOLDER_BUSY_TEXT.format(profile=trashed.name),
            ) from error

        self.remove(trash_id)

        return trashed

    def delete_all(self):
        """
        Delete every task and run of the trash for good.
        """
        for trashed in self.list_deleted():
            self.remove(trashed.trash_id)

    def clean(self) -> int:
        """
        Delete what has waited long enough and the rest of killed deletions.
        """
        for path in self.path.glob('*/'):
            is_old: bool = time.time() - path.stat().st_mtime > self.left_age_s
            if is_old and not (path / TRASH_FILE).exists():
                self.remove(path.name)
        deleted_count: int = 0
        for trashed in self.list_deleted():
            if trashed.deleted_at + self.keep_time <= utc_now():
                self.remove(trashed.trash_id)
                deleted_count += 1

        return deleted_count
