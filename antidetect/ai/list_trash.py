import shutil
from datetime import timedelta
from pathlib import Path

from loguru import logger
from pydantic import ValidationError

from antidetect.ai.structures import TrashedList
from antidetect.ai.value_lists import ValueLists
from antidetect.constants import TRASH_DAYS, TRASH_DIR, TRASH_FILE
from antidetect.store import Store
from antidetect.structures import utc_now
from antidetect.trash import NotInTrashError


class ListTrash:
    """
    Deleted lists of values, each one can come back for some days.
    """

    def __init__(self, store: Store, lists: ValueLists):
        self.store: Store = store
        self.lists: ValueLists = lists
        self.path: Path = lists.folder / TRASH_DIR
        self.keep_time: timedelta = timedelta(days=TRASH_DAYS)

    def remove(self, trash_id: str):
        """
        Delete a list of the trash for good.
        """
        shutil.rmtree(self.path / trash_id, ignore_errors=True)

    def put(self, list_name: str) -> str:
        """
        Move the file of a list into the trash and return its id there.
        """
        list_path: Path = self.lists.get_path(list_name)
        trashed: TrashedList = TrashedList(
            name=list_path.stem,
            line_count=len(self.lists.read(list_name)),
            size_bytes=list_path.stat().st_size,
        )
        trashed_path: Path = self.path / trashed.trash_id
        self.store.write_atomic(
            path=trashed_path / TRASH_FILE,
            text=trashed.model_dump_json(indent=2),
        )
        try:
            list_path.rename(trashed_path / list_path.name)

        except OSError:
            self.remove(trashed.trash_id)
            raise

        return trashed.trash_id

    def list_deleted(self) -> list[TrashedList]:
        """
        Return the deleted lists, the last one first.
        """
        deleted: list[TrashedList] = []
        for path in self.path.glob(f'*/{TRASH_FILE}'):
            try:
                trashed: TrashedList = TrashedList.model_validate_json(
                    path.read_bytes(),
                )

            except (OSError, ValidationError) as error:
                logger.warning(
                    'Deleted list not read',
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

    def restore(self, trash_id: str) -> str:
        """
        Move a list back and return its name, a new one when the name is taken: 'emails 2'.
        """
        for trashed in self.list_deleted():
            if trashed.trash_id != trash_id:
                continue

            list_name: str = trashed.name
            if self.lists.find_name(list_name):
                list_name = self.lists.find_free_name(list_name)
            try:
                (self.path / trash_id / f'{trashed.name}.txt').rename(
                    self.lists.folder / f'{list_name}.txt',
                )

            except FileNotFoundError:
                break

            self.remove(trash_id)

            return list_name

        raise NotInTrashError(f'No deleted list {trash_id}')

    def delete_all(self):
        """
        Delete every list of the trash for good.
        """
        for trashed in self.list_deleted():
            self.remove(trashed.trash_id)

    def clean(self) -> int:
        """
        Delete the lists for good that have waited long enough and return their number.
        """
        old_ids: list[str] = [
            trashed.trash_id
            for trashed in self.list_deleted()
            if trashed.deleted_at + self.keep_time <= utc_now()
        ]
        for trash_id in old_ids:
            self.remove(trash_id)

        return len(old_ids)
