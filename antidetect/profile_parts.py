import asyncio
import os
import secrets
import shutil
from collections.abc import AsyncIterator, Coroutine, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Self, TypeVar

from pydantic import BaseModel, JsonValue, ValidationError

import antidetect
from antidetect.constants import (
    BROWSER_DIR,
    CACHE_FOLDER_NAMES,
    HISTORY_FILE,
    LEVELDB_SERVICE_FILES,
    MOVED_BROWSER_FILES,
    MOVED_BROWSER_FOLDERS,
    MOVED_NAME_PATTERN,
    MOVED_PREFERENCES,
    SQLITE_FILE_SUFFIXES,
)
from antidetect.leftovers import finish
from antidetect.sealed_file import SealedReader, SealedWriter
from antidetect.structures import PackedContents, PackedPart, PartKind

Outcome = TypeVar('Outcome')
Packed = TypeVar('Packed', bound=BaseModel)


class TransferError(ValueError):
    """
    Password that is too short, or a browser that this computer does not have.
    """


class TransferProgress:
    """
    Share of the work that is done, from 0 to 1.
    """

    def __init__(self):
        self.share: float = 0.0
        self.is_stopped: bool = False

    def show(self, share: float):
        """
        Show a new share, the thread of a stopped work ends here.
        """
        if self.is_stopped:
            raise TransferError('Stopped.')

        self.share = min(share, 1.0)

    async def finish(self, work: Coroutine[None, None, Outcome]) -> Outcome:
        """
        Wait for the thread of a work, a cancelled one stops at its next file.
        """
        task: asyncio.Task[Outcome] = asyncio.create_task(work)
        try:
            return await asyncio.shield(task)

        except asyncio.CancelledError:
            self.is_stopped = True
            await finish(asyncio.wait([task]))
            # Without a look asyncio writes 'Task exception was never retrieved'.
            task.exception()
            raise


class MovedFiles:
    """
    Files of a profile that go to another computer, without caches and what is bound to this one.
    """

    @staticmethod
    def is_moved(name: str) -> bool:
        """
        Check if a file of a profile goes to another computer: 'browser/Default/History' does.
        """
        if name == HISTORY_FILE:
            return True

        folder, _, browser_name = name.partition('/')
        parts: list[str] = browser_name.split('/')
        is_name_good: bool = all(map(MOVED_NAME_PATTERN.fullmatch, parts))
        if folder != BROWSER_DIR or not is_name_good:
            return False

        if any(
            browser_name == f'{file_name}{suffix}'
            for file_name in MOVED_BROWSER_FILES
            for suffix in SQLITE_FILE_SUFFIXES
        ):
            return True

        if not browser_name.startswith(
            tuple(f'{folder_name}/' for folder_name in MOVED_BROWSER_FOLDERS),
        ):
            return False

        return (
            CACHE_FOLDER_NAMES.isdisjoint(parts)
            and parts[-1] not in LEVELDB_SERVICE_FILES
        )

    @staticmethod
    def is_run_file(name: str) -> bool:
        """
        Check if a name is good in the folder of a run: '004.jpg', 'files/report.pdf'.
        """
        parts: list[str] = name.split('/')

        return len(parts) <= 2 and all(map(MOVED_NAME_PATTERN.fullmatch, parts))

    @staticmethod
    def narrow_preferences(
        preferences: dict[str, JsonValue],
    ) -> dict[str, JsonValue]:
        """
        Return the settings of sites, nothing of the computer, of extensions or of an account.
        """
        moved: dict[str, JsonValue] = {}
        for keys in MOVED_PREFERENCES:
            value: JsonValue = preferences
            for key in keys:
                value = value.get(key) if isinstance(value, dict) else None
            if value is None:
                continue

            folder: dict[str, JsonValue] = moved
            for key in keys[:-1]:
                folder = folder.setdefault(key, {})
            folder[keys[-1]] = value

        return moved

    def list_paths(
        self,
        profile_path: Path,
        browser_path: Path,
    ) -> dict[str, Path]:
        """
        Return the files that go to another computer by their names in a profile.
        """
        paths: list[Path] = [
            browser_path / f'{file_name}{suffix}'
            for file_name in MOVED_BROWSER_FILES
            for suffix in SQLITE_FILE_SUFFIXES
        ]
        for folder_name in MOVED_BROWSER_FOLDERS:
            paths += sorted((browser_path / folder_name).rglob('*'))
        path_by_name: dict[str, Path] = {
            f'{BROWSER_DIR}/{path.relative_to(browser_path).as_posix()}': path
            for path in paths
        }
        path_by_name[HISTORY_FILE] = profile_path / HISTORY_FILE

        return {
            name: path
            for name, path in path_by_name.items()
            if self.is_moved(name)
            and path.is_file()
            and not path.is_symlink()
        }


class PartWriter:
    """
    Writer of the records of a file with profiles, each has a head and its bytes.
    """

    def __init__(self, sealed: SealedWriter):
        self.sealed: SealedWriter = sealed
        self.piece_size: int = 1 << 20
        self.written_size: int = 0

    def _write_head(self, part: PackedPart):
        """
        Write the head of a record with its length in front.
        """
        head: bytes = part.model_dump_json().encode()
        self.sealed.write(len(head).to_bytes(4, 'big') + head)

    def write_content(self, kind: PartKind, content: bytes, name: str = ''):
        """
        Write a record whose bytes are in memory.
        """
        self._write_head(PackedPart(kind=kind, size=len(content), name=name))
        self.sealed.write(content)
        self.written_size += len(content)

    def write_model(self, kind: PartKind, model: BaseModel):
        """
        Write a record with fields.
        """
        self.write_content(
            kind=kind,
            content=model.model_dump_json().encode(),
        )

    def write_file(
        self,
        name: str,
        path: Path,
        kind: PartKind = PartKind.FILE,
    ):
        """
        Write a file of a profile or of a run piece by piece.
        """
        with path.open('rb') as file:
            left_size: int = path.stat().st_size
            self._write_head(
                PackedPart(kind=kind, size=left_size, name=name),
            )
            while left_size:
                piece: bytes = file.read(min(left_size, self.piece_size))
                if not piece:
                    raise OSError(
                        f'The file {path.name} changed during the export: export again.',
                    )

                self.sealed.write(piece)
                self.written_size += len(piece)
                left_size -= len(piece)

    @classmethod
    @asynccontextmanager
    async def create(
        cls,
        path: Path,
        password: str,
        format_number: int,
    ) -> AsyncIterator[Self]:
        """
        Create a file under a password, it gets its name once everything is in it.
        """
        part_path: Path = path.with_name(
            f'{path.name}.{secrets.token_hex(4)}.part',
        )
        sealed: SealedWriter | None = None
        try:
            sealed = await finish(
                asyncio.to_thread(
                    SealedWriter,
                    path=part_path,
                    password=password,
                    version=antidetect.__version__,
                    format_number=format_number,
                ),
            )
            yield cls(sealed)
            await finish(asyncio.to_thread(sealed.finish))
            os.replace(part_path, path)

        except BaseException:
            if sealed:
                sealed.drop()
            part_path.unlink(missing_ok=True)
            raise


class PartReader:
    """
    Reader of the records of a file with profiles, it trusts no size and no name in it.
    """

    def __init__(self, sealed: SealedReader):
        self.sealed: SealedReader = sealed
        self.piece_size: int = 1 << 20
        self.head_limit: int = 1 << 16
        self.content_limit: int = 400 * 1024 * 1024

    def read_head(self) -> PackedPart | None:
        """
        Read the head of the next record, None at the end of the file.
        """
        if self.sealed.is_at_end():
            return None

        head_size: int = int.from_bytes(self.sealed.read_exact(4), 'big')
        if head_size > self.head_limit:
            raise self.sealed.generate_damage()

        try:
            part: PackedPart = PackedPart.model_validate_json(
                self.sealed.read_exact(head_size),
            )

        except ValidationError:
            raise self.sealed.generate_damage() from None

        is_name_wrong: bool = (
            part.kind is PartKind.FILE
            and not MovedFiles.is_moved(part.name)
        ) or (
            part.kind is PartKind.RUN_FILE
            and not MovedFiles.is_run_file(part.name)
        )
        if part.size > self.sealed.size or is_name_wrong:
            raise self.sealed.generate_damage()

        return part

    def read_content(self, part: PackedPart) -> bytes:
        """
        Read the bytes of a record.
        """
        if part.size > self.content_limit:
            raise self.sealed.generate_damage()

        return self.sealed.read_exact(part.size)

    def read_model(self, part: PackedPart, model: type[Packed]) -> Packed:
        """
        Read a record with fields.
        """
        try:
            return model.model_validate_json(self.read_content(part))

        except ValidationError:
            # The error of pydantic has the cookies: 'input_value={"name": "sid", "value": ...'.
            raise self.sealed.generate_damage() from None

    def read_contents(self) -> PackedContents:
        """
        Read the first record of a file.
        """
        head: PackedPart | None = self.read_head()
        if not head or head.kind is not PartKind.CONTENTS:
            raise self.sealed.generate_damage()

        return self.read_model(part=head, model=PackedContents)

    def _read_pieces(self, part: PackedPart) -> Iterator[bytes]:
        """
        Read the bytes of a record piece by piece.
        """
        left_size: int = part.size
        while left_size:
            piece: bytes = self.sealed.read_exact(
                min(left_size, self.piece_size),
            )
            left_size -= len(piece)
            yield piece

    def skip(self, part: PackedPart):
        """
        Go to the end of a record.
        """
        for _ in self._read_pieces(part):
            pass

    def copy_to(self, part: PackedPart, folder: Path):
        """
        Write a record into the folder of a profile, a file that is there already stays.
        """
        path: Path = folder / part.name
        try:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with path.open('xb') as file:
                path.chmod(0o600)
                for piece in self._read_pieces(part):
                    file.write(piece)

        except (FileExistsError, NotADirectoryError):
            raise self.sealed.generate_damage() from None

    @staticmethod
    def check_space(folder: Path, size: int):
        """
        Raise when a disk has no place for the files of profiles.
        """
        # Chrome stops saving cookies on a full disk: some place stays free.
        lacking_gb: float = (size + 500_000_000 - shutil.disk_usage(folder).free) / 1e9
        if lacking_gb > 0.0:
            raise OSError(
                f'There is too little space on the disk: free up {lacking_gb:.1f} GB.',
            )
