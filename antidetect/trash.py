import os
import re
import shutil
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path

from loguru import logger
from pydantic import JsonValue

from antidetect.browser import ChromeProcess
from antidetect.constants import (
    BROWSER_CACHE_DIRS,
    BROWSER_DIR,
    COOKIES_COPY_DIR,
    DELETED_DIR_PREFIX,
    IMPORT_MARK_FILE,
    OLD_BROWSER_DIR_PREFIX,
    PROFILE_FILE,
    PROFILE_ID_PATTERN,
    RESTORED_EXTENSIONS_TEXT,
    RESTORED_NAME_TEXT,
    RESTORED_PORT_TEXT,
    RESTORED_PROXY_TEXT,
    TRASH_DAYS,
    TRASH_DIR,
    TRASH_FILE,
    TRASHED_FOLDER_BUSY_TEXT,
    UNREADABLE_TRASH_TEXT,
)
from antidetect.extensions import ExtensionCatalog
from antidetect.metal_cache import MetalCache
from antidetect.store import Store
from antidetect.structures import (
    Profile,
    RestoredProfile,
    TrashedProfile,
    TrashMark,
    generate_short_id,
    utc_now,
)


class NotInTrashError(LookupError):
    """
    No deleted profile with this id or name.
    """


class DamagedProfileError(ValueError):
    """
    Deleted profile whose profile.json does not load.
    """


class TrashBusyError(PermissionError):
    """
    Another program holds a file of a deleted profile.
    """


class Trash:
    """
    Deleted profiles of a data folder, each one can come back for some days.
    """

    def __init__(self, store: Store):
        self.store: Store = store
        self.path: Path = store.profiles_path / TRASH_DIR
        self.keep_time: timedelta = timedelta(days=TRASH_DAYS)
        self.left_age_s: float = 3600.0

    def _write_mark(self, path: Path, mark: TrashMark):
        """
        Save when a profile was deleted, a full disk does not stop the deletion.
        """
        # Trap: a write makes the folder of a profile again that has come back meanwhile.
        if not (path / PROFILE_FILE).exists():
            return

        try:
            self.store.write_atomic(
                path=path / TRASH_FILE,
                text=mark.model_dump_json(indent=2),
            )

        except OSError as error:
            logger.warning('Time of the deletion not saved', path=str(path), error=str(error))

    def _read_mark(self, path: Path) -> TrashMark:
        """
        Read when a profile was deleted, its days start now when that is not known.
        """
        try:
            return TrashMark.model_validate_json(
                (path / TRASH_FILE).read_text(encoding='utf-8'),
            )

        except (OSError, ValueError):
            return TrashMark()

    def _list_folders(self) -> list[Path]:
        """
        Return the folders of the deleted profiles.
        """
        return [
            path.parent
            for path in self.path.glob(f'*/{PROFILE_FILE}')
            if not path.parent.name.startswith(DELETED_DIR_PREFIX)
        ]

    def _describe(self, path: Path) -> TrashedProfile:
        """
        Describe the deleted profile of a folder.
        """
        mark: TrashMark = self._read_mark(path)
        raw_profile: dict[str, JsonValue] = (
            self.store.find_raw_profile(path / PROFILE_FILE)
            or {}
        )

        return TrashedProfile(
            trash_id=path.name,
            name=str(raw_profile.get('name', path.name)),
            deleted_at=mark.deleted_at,
            expires_at=mark.deleted_at + self.keep_time,
            size_bytes=mark.size_bytes,
        )

    def list_profiles(self) -> list[TrashedProfile]:
        """
        Return the deleted profiles, the last one first.
        """
        return sorted(
            map(self._describe, self._list_folders()),
            key=lambda trashed: trashed.deleted_at,
            reverse=True,
        )

    def list_proxy_ids(self) -> set[str]:
        """
        Return the saved proxies that deleted profiles need when they come back.
        """
        raw_profiles: list[dict[str, JsonValue] | None] = [
            self.store.find_raw_profile(path / PROFILE_FILE)
            for path in self._list_folders()
        ]

        return {
            str(raw_profile['proxy_id'])
            for raw_profile in raw_profiles
            if raw_profile and raw_profile.get('proxy_id')
        }

    def get_profile(self, reference: str) -> TrashedProfile:
        """
        Return a deleted profile by its id, else the last deleted one with this name.
        """
        trashed_profiles: list[TrashedProfile] = self.list_profiles()
        for trashed in trashed_profiles:
            if trashed.trash_id == reference:
                return trashed

        folded_name: str = reference.strip().casefold()
        for trashed in trashed_profiles:
            if trashed.name.casefold() == folded_name:
                return trashed

        raise NotInTrashError(f'No deleted profile {reference}')

    @staticmethod
    def _count_bytes(path: Path) -> int:
        """
        Count the size of the files in a folder.
        """
        size_bytes: int = 0
        for folder, _, file_names in os.walk(path):
            for file_name in file_names:
                try:
                    file_path: str = os.path.join(folder, file_name)
                    size_bytes += os.lstat(file_path).st_size

                except FileNotFoundError:
                    continue

        return size_bytes

    def shrink(self, trash_id: str):
        """
        Delete the caches of a deleted profile and count what is left.
        """
        path: Path = self.path / trash_id
        browser_path: Path = path / BROWSER_DIR
        cache_paths: list[Path] = [
            path / COOKIES_COPY_DIR,
            *path.glob(f'{OLD_BROWSER_DIR_PREFIX}*'),
        ]
        for name in BROWSER_CACHE_DIRS:
            cache_paths += [browser_path / name, *browser_path.glob(f'*/{name}')]
        for cache_path in cache_paths:
            shutil.rmtree(cache_path, ignore_errors=True)
        mark: TrashMark = self._read_mark(path)
        mark.size_bytes = self._count_bytes(path)
        self._write_mark(path=path, mark=mark)

    def put(self, profile: Profile) -> str:
        """
        Move the folder of a profile whose browser is closed into the trash and return its new name.
        """
        # The proxy of a profile that has got a name is still marked for deletion until this call.
        self.store.delete_throwaway_proxies()
        self.path.mkdir(parents=True, exist_ok=True)
        trash_id: str = profile.profile_id
        # Trap: a folder copied out of the trash by hand has the id of the one that is in it.
        if (self.path / trash_id).exists():
            trash_id = f'{trash_id}-{generate_short_id()}'
        self._write_mark(
            path=self.store.determine_profile_path(profile),
            mark=TrashMark(),
        )
        self.store.move_profile_out(
            profile_id=profile.profile_id,
            new_path=self.path / trash_id,
        )

        return trash_id

    def _generate_changes(
        self,
        profile: Profile,
    ) -> tuple[dict[str, object], list[str]]:
        """
        Generate the fields that a profile cannot keep and the reasons for the person.
        """
        changes: dict[str, object] = {}
        reasons: list[str] = []
        if self.store.find_profile(profile.name):
            changes['name'] = self.store.generate_name(
                base=profile.name,
                first_index=2,
            )
            reasons.append(
                RESTORED_NAME_TEXT.format(
                    name=profile.name,
                    new_name=changes['name'],
                ),
            )
        if profile.proxy_id and profile.proxy_id not in self.store.proxy_by_id:
            reasons.append(RESTORED_PROXY_TEXT)
        names: list[str] = profile.extension_names or []
        known_names: set[str] = {
            path.name
            for path in self.store.list_extension_folders()
        }
        lost_names: list[str] = [
            name
            for name in names
            if name not in known_names
        ]
        if profile.extensions and lost_names:
            changes |= ExtensionCatalog(self.store).generate_rest(
                profile=profile,
                lost_names=set(lost_names),
            )
            reasons.append(
                RESTORED_EXTENSIONS_TEXT.format(names=', '.join(lost_names)),
            )
        # A killed browser or a cloud disk makes the folder again after the profile has left it.
        if (self.store.profiles_path / profile.profile_id).exists():
            changes['profile_id'] = generate_short_id()

        return changes, reasons

    @contextmanager
    def _hold_port(self, profile: Profile) -> Iterator[bool]:
        """
        Hold the port of a deleted profile until it is back, False when another one has it.
        """
        is_saved: bool = profile.proxy_id in self.store.proxy_by_id
        if not profile.proxy_port or not is_saved:
            yield True
            return

        with self.store.lock_ports(profile.proxy_id) as free_ports:
            yield free_ports.is_free(
                port=profile.proxy_port,
                profile_id=profile.profile_id,
            )

    def _take_back(
        self,
        trashed: TrashedProfile,
        profile: Profile,
        changes: dict[str, object],
    ) -> Profile:
        """
        Move the folder of a deleted profile back to the others.
        """
        try:
            restored: Profile = self.store.move_profile_in(
                path=self.path / trashed.trash_id,
                profile_id=str(changes.get('profile_id', profile.profile_id)),
                changes=changes,
            )

        except FileNotFoundError as error:
            raise NotInTrashError(
                f'No deleted profile {trashed.name}',
            ) from error

        mark_path: Path = (
            self.store.determine_profile_path(restored) / TRASH_FILE
        )
        try:
            mark_path.unlink(missing_ok=True)

        except OSError as error:
            # Windows refuses it while a virus scanner reads the file, the profile is back already.
            logger.warning(
                'Time of the deletion not removed',
                path=str(mark_path),
                error=str(error),
            )

        return restored

    def restore(self, reference: str) -> RestoredProfile:
        """
        Take a deleted profile back, what others have taken meanwhile changes in it.
        """
        trashed: TrashedProfile = self.get_profile(reference)
        profile_file: Path = self.path / trashed.trash_id / PROFILE_FILE
        try:
            profile: Profile = Profile.model_validate(
                self.store.find_raw_profile(profile_file),
            )

        except ValueError as error:
            raise DamagedProfileError(
                UNREADABLE_TRASH_TEXT.format(name=trashed.name),
            ) from error

        changes, reasons = self._generate_changes(profile)
        with self._hold_port(profile) as is_port_free:
            if not is_port_free:
                changes['proxy_port'] = None
                reasons.append(RESTORED_PORT_TEXT)
            restored: Profile = self._take_back(
                trashed=trashed,
                profile=profile,
                changes=changes,
            )

        return RestoredProfile(profile=restored, changes=reasons)

    def _generate_deleted_path(self) -> Path:
        """
        Generate the place of a folder that is deleted now, `clean()` ends what a kill has cut.
        """
        return self.path / f'{DELETED_DIR_PREFIX}{generate_short_id()}'

    def take_out(self, profile: Profile) -> Path:
        """
        Take the folder of a profile away from the others for `remove()`.
        """
        self.path.mkdir(parents=True, exist_ok=True)
        deleted_path: Path = self._generate_deleted_path()
        self.store.move_profile_out(
            profile_id=profile.profile_id,
            new_path=deleted_path,
        )

        return deleted_path

    @staticmethod
    def remove(deleted_path: Path):
        """
        Delete a folder that nobody can take back.
        """
        shutil.rmtree(deleted_path, ignore_errors=True)
        # Windows keeps a file that a virus scanner reads: 'WinError 32'.
        if deleted_path.exists():
            logger.warning('Deleted profile is still on the disk', path=str(deleted_path))

    def delete(self, trash_id: str):
        """
        Delete a profile of the trash for good.
        """
        path: Path = self.path / trash_id
        # Trap: a killed deletion leaves half of a profile, nobody may take it back.
        deleted_path: Path = self._generate_deleted_path()
        try:
            self.store.rename_folder(path=path, new_path=deleted_path)

        except FileNotFoundError as error:
            raise NotInTrashError(f'No deleted profile {trash_id}') from error

        except PermissionError as error:
            if sys.platform != 'win32':
                raise

            name: str = self._describe(path).name
            raise TrashBusyError(
                TRASHED_FOLDER_BUSY_TEXT.format(profile=name),
            ) from error

        self.remove(deleted_path)

    def delete_all(self) -> int:
        """
        Delete every profile of the trash for good and return how many there were.
        """
        paths: list[Path] = self._list_folders()
        busy_errors: list[TrashBusyError] = []
        for path in paths:
            try:
                self.delete(path.name)

            except TrashBusyError as error:
                busy_errors.append(error)
                continue

        if busy_errors:
            raise busy_errors[0]

        return len(paths)

    def _is_left(self, path: Path) -> bool:
        """
        Check if a folder is what a cut deletion of 5.4 or a killed browser has left of a profile.
        """
        if not re.fullmatch(PROFILE_ID_PATTERN, path.name):
            return False

        file_names: list[str] = os.listdir(path)
        # Trap: iCloud keeps a file that it has taken off this Mac as '.profile.json.icloud'.
        is_profile: bool = any('profile' in name for name in file_names)
        if is_profile or IMPORT_MARK_FILE in file_names:
            return False

        written_at: float = max(
            folder.stat().st_mtime
            for folder in (path, path / BROWSER_DIR)
            if folder.exists()
        )
        if time.time() - written_at < self.left_age_s:
            return False

        return not any(
            ChromeProcess(path / name).is_running()
            for name in (BROWSER_DIR, COOKIES_COPY_DIR)
        )

    def _take_left(self, path: Path):
        """
        Take what is left of a profile away for `remove()`.
        """
        with self.store.lock_profiles():
            if not self._is_left(path):
                return

            MetalCache(path / BROWSER_DIR).delete()
            self.path.mkdir(exist_ok=True)
            path.rename(self._generate_deleted_path())
        logger.info('Rest of a deleted profile found', path=str(path))

    def _take_all_left(self):
        """
        Take away the folders in 'profiles' that belong to no profile any more.
        """
        for path in self.store.profiles_path.glob('*/'):
            try:
                self._take_left(path)

            except OSError as error:
                # Windows does not move a folder with an open file: 'WinError 5'.
                logger.warning(
                    'Rest of a deleted profile is still on the disk',
                    path=str(path),
                    error=str(error),
                )
                continue

    def clean(self) -> int:
        """
        Delete the profiles whose days are over and finish what a killed process has begun.
        """
        self._take_all_left()
        for path in self.path.glob(f'{DELETED_DIR_PREFIX}*'):
            self.remove(path)
        deleted_count: int = 0
        for trashed in self.list_profiles():
            if trashed.expires_at > utc_now():
                if trashed.size_bytes is None:
                    self.shrink(trashed.trash_id)
                continue

            try:
                self.delete(trashed.trash_id)
                deleted_count += 1

            except (NotInTrashError, OSError) as error:
                logger.warning(
                    'Old deleted profile not removed',
                    profile=trashed.name,
                    error=str(error),
                )
                continue

        return deleted_count
