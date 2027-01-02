import asyncio
import shutil
from collections.abc import Collection
from contextlib import closing
from pathlib import Path

from loguru import logger
from pydantic import ValidationError

from antidetect.ai.config_files import ConfigFiles
from antidetect.ai.constants import ACTIVE_STATUSES, RUN_FILE, TASK_ID_PATTERN
from antidetect.ai.service import AiService
from antidetect.ai.structures import (
    AiRun,
    ComputerExported,
    ComputerImported,
    ConfigExport,
    ConfigFile,
    MovedIds,
    MovedKind,
    OpenedFile,
)
from antidetect.constants import (
    LOST_RUNS_TEXT,
    SEALED_COMPUTER_FORMAT,
    SEALED_CONFIG_FORMAT,
)
from antidetect.leftovers import finish
from antidetect.profile_export import ProfileExport
from antidetect.profile_import import ProfileImport
from antidetect.profile_parts import (
    MovedFiles,
    PartReader,
    PartWriter,
    TransferProgress,
)
from antidetect.sealed_file import SealedReader
from antidetect.structures import (
    PackedContents,
    PackedPart,
    PartKind,
    Profile,
    SiteLogin,
    TransferredProfile,
)


class ComputerExport:
    """
    New file with all that the app has for another computer, under one password.
    """

    def __init__(self, service: AiService):
        self.service: AiService = service
        self.configs: ConfigFiles = ConfigFiles(service)
        self.profiles: ProfileExport = ProfileExport(service.manager)

    def list_runs(self) -> list[AiRun]:
        """
        Return the runs that have ended, the others stay here.
        """
        return [
            run
            for run in self.service.run_by_id.values()
            if run.status not in ACTIVE_STATUSES
        ]

    def _write_run(self, writer: PartWriter, run: AiRun):
        """
        Write a run with its screenshots and files.
        """
        folder: Path = self.service.get_run_folder(run)
        writer.write_model(kind=PartKind.RUN, model=run)
        for path in sorted(folder.rglob('*')):
            name: str = path.relative_to(folder).as_posix()
            is_moved: bool = (
                name != RUN_FILE
                and MovedFiles.is_run_file(name)
                and path.is_file()
                and not path.is_symlink()
            )
            if is_moved:
                writer.write_file(
                    name=name,
                    path=path,
                    kind=PartKind.RUN_FILE,
                )

    def _write_runs(
        self,
        writer: PartWriter,
        runs: list[AiRun],
        progress: TransferProgress,
        total_size: int,
    ):
        """
        Write runs into a file.
        """
        for run in runs:
            self._write_run(writer=writer, run=run)
            progress.show(writer.written_size / total_size)

    async def export(
        self,
        kinds: Collection[MovedKind],
        profile_ids: list[str],
        path: Path,
        password: str,
        progress: TransferProgress,
    ) -> ComputerExported:
        """
        Write the chosen parts of the app into a new file.
        """
        self.profiles.check_password(password)
        profiles: list[Profile] = []
        logins: list[SiteLogin] = []
        if MovedKind.PROFILES in kinds:
            profiles = self.profiles.list_closed(profile_ids)
            logins = self.profiles.list_logins(
                profile_ids=profile_ids,
                takes_all=True,
            )
        runs: list[AiRun] = []
        if MovedKind.RESULTS in kinds:
            runs = self.list_runs()
        exported: ConfigExport = await self.configs.export(kinds)
        total_size: int = await self.profiles.measure(profiles)
        total_size += await asyncio.to_thread(self.service.measure_runs, runs)
        PartReader.check_space(folder=path.parent, size=total_size)
        async with PartWriter.create(
            path=path,
            password=password,
            format_number=SEALED_COMPUTER_FORMAT,
        ) as writer:
            contents: PackedContents = self.profiles.generate_contents(
                profiles=profiles,
                logins=logins,
            )
            contents.run_count = len(runs)
            writer.write_model(kind=PartKind.CONTENTS, model=contents)
            writer.write_content(
                kind=PartKind.CONFIG,
                content=exported.text.encode(),
            )
            transferred: list[TransferredProfile] = (
                await self.profiles.write_profiles(
                    profile_ids=[profile.profile_id for profile in profiles],
                    writer=writer,
                    progress=progress,
                    total_size=total_size,
                )
            )
            await progress.finish(
                asyncio.to_thread(
                    self._write_runs,
                    writer=writer,
                    runs=runs,
                    progress=progress,
                    total_size=total_size or 1,
                ),
            )
        logger.info('Computer exported', profiles=len(profiles), runs=len(runs))

        return ComputerExported(
            profiles=transferred,
            problems=exported.problems,
        )


class ComputerImport:
    """
    Import of files from another computer, nothing here is lost.
    """

    def __init__(self, service: AiService):
        self.service: AiService = service
        self.configs: ConfigFiles = ConfigFiles(service)
        self.profiles: ProfileImport = ProfileImport(service.manager)
        self.ids: MovedIds = MovedIds(profile_id_by_id=self.profiles.id_by_id)
        self.imported: ComputerImported = ComputerImported()
        self.lost_run_count: int = 0

    @staticmethod
    def is_sealed(path: Path) -> bool:
        """
        Check if a file has a password.
        """
        with path.open('rb') as file:
            return SealedReader.is_sealed(file.read(100))

    def _open_parts(
        self,
        sealed: SealedReader,
    ) -> tuple[PackedContents, ConfigFile | None]:
        """
        Read what a file with profiles or a whole computer has.
        """
        reader: PartReader = PartReader(sealed)
        contents: PackedContents = reader.read_contents()
        part: PackedPart | None = reader.read_head()
        if not part or part.kind is not PartKind.CONFIG:
            return contents, None

        return contents, self.configs.parse(reader.read_content(part))

    def _open(self, path: Path, password: str) -> OpenedFile:
        """
        Check the password of a file and read what it has, nothing is written.
        """
        # A file of 6.1 and older has no password, and a copy from the backups has none.
        if not self.is_sealed(path):
            return OpenedFile(
                path=path,
                config=self.configs.parse(path.read_bytes()),
            )

        with closing(SealedReader(path)) as sealed:
            format_number: int = self.profiles.read_format(sealed)
            sealed.unlock(password)
            contents: PackedContents | None = None
            if format_number == SEALED_CONFIG_FORMAT:
                content: bytearray = bytearray()
                while piece := sealed.read(sealed.sealed_size):
                    content += piece
                config: ConfigFile | None = self.configs.parse(bytes(content))
            else:
                contents, config = self._open_parts(sealed)

        return OpenedFile(
            path=path,
            password=password,
            contents=contents,
            config=config,
        )

    async def open_file(self, path: Path, password: str = '') -> OpenedFile:
        """
        Return what a file from another computer has.
        """
        return await finish(
            asyncio.to_thread(self._open, path=path, password=password),
        )

    @staticmethod
    def _parse_run(content: bytes) -> AiRun | None:
        """
        Parse a run, None for one whose ids or file names could lead out of its folder.
        """
        try:
            run: AiRun = AiRun.model_validate_json(content)

        except ValidationError:
            return None

        names: list[str] = [*run.files]
        for entry in run.entries:
            names += [name for name in (entry.picture, entry.close_up) if name]
        is_good: bool = (
            bool(TASK_ID_PATTERN.fullmatch(run.task_id))
            and bool(TASK_ID_PATTERN.fullmatch(run.run_id))
            and all('/' not in name and MovedFiles.is_run_file(name) for name in names)
        )

        return run if is_good else None

    def _move_run(self, run: AiRun) -> AiRun:
        """
        Return a run with the ids of this computer.
        """
        id_by_id: dict[str, str] = self.ids.profile_id_by_id

        return run.model_copy(update={
            'task_id': self.ids.task_id_by_id.get(run.task_id, run.task_id),
            'profile_id': id_by_id.get(run.profile_id, run.profile_id),
            'row_id': id_by_id.get(run.row_id, run.row_id),
            'waiting_row_ids': [
                id_by_id.get(row_id, row_id)
                for row_id in run.waiting_row_ids
            ],
            'source_id': self.ids.source_id_by_id.get(run.source_id, run.source_id),
            'login_id_by_name': {
                name: self.ids.login_id_by_id.get(login_id, login_id)
                for name, login_id in run.login_id_by_name.items()
            },
        })

    def _take_run(
        self,
        reader: PartReader,
        head: PackedPart,
        progress: TransferProgress,
    ) -> tuple[AiRun | None, PackedPart | None]:
        """
        Write the files of a run that is not here yet, return it and the head of the next one.
        """
        run: AiRun | None = self._parse_run(reader.read_content(head))
        if run:
            run = self._move_run(run)
        folder: Path | None = None
        if run and self.service.can_take(run):
            folder = self.service.get_run_folder(run)
            # A killed import leaves the files of a run without its 'run.json'.
            shutil.rmtree(folder, ignore_errors=True)
        try:
            while (
                (part := reader.read_head())
                and part.kind is PartKind.RUN_FILE
            ):
                if folder:
                    reader.copy_to(part=part, folder=folder)
                else:
                    reader.skip(part)
                progress.show(0.3 + reader.sealed.passed_share * 0.7)

        except BaseException:
            if folder:
                shutil.rmtree(folder, ignore_errors=True)
            raise

        if folder:
            return run, part

        is_here: bool = bool(run) and run.run_id in self.service.run_by_id
        self.lost_run_count += not is_here

        return None, part

    @staticmethod
    def _skip_profiles(
        reader: PartReader,
        head: PackedPart | None,
        progress: TransferProgress,
    ) -> PackedPart | None:
        """
        Go past the profiles of a file and return the head of the first run.
        """
        while head and head.kind is not PartKind.RUN:
            reader.skip(head)
            progress.show(0.3 + reader.sealed.passed_share * 0.7)
            head = reader.read_head()

        return head

    def _take_tasks(
        self,
        config: ConfigFile | None,
        kinds: Collection[MovedKind],
        keeps_plans: bool,
    ):
        """
        Add the tasks of a file, their profiles are here already.
        """
        if not config or MovedKind.TASKS not in kinds:
            return

        tasks, problems = self.configs.take_tasks(
            config=config,
            ids=self.ids,
            keeps_plans=keeps_plans,
        )
        self.imported.tasks += tasks
        self.imported.problems += problems

    async def _take_profiles(
        self,
        reader: PartReader,
        head: PackedPart | None,
        contents: PackedContents,
        progress: TransferProgress,
    ) -> PackedPart | None:
        """
        Add the profiles of a file with their logins, return the head of the first run.
        """
        profiles, run_head = await self.profiles.take_profiles(
            reader=reader,
            head=head,
            contents=contents,
            progress=progress,
        )
        self.imported.profiles += profiles
        if contents.logins:
            self.ids.login_id_by_id |= self.profiles.taken_logins.id_by_id
            self.imported.login_count += self.profiles.taken_logins.added_count

        return run_head

    async def _take_file(
        self,
        opened: OpenedFile,
        kinds: Collection[MovedKind],
        keeps_plans: bool,
        progress: TransferProgress,
    ):
        """
        Add the profiles of a file, then the tasks that use them and the runs.
        """
        if not opened.contents:
            self._take_tasks(
                config=opened.config,
                kinds=kinds,
                keeps_plans=keeps_plans,
            )
            return

        with closing(SealedReader(opened.path)) as sealed:
            await finish(asyncio.to_thread(sealed.unlock, opened.password))
            reader: PartReader = PartReader(sealed)
            reader.read_contents()
            head: PackedPart | None = reader.read_head()
            if head and head.kind is PartKind.CONFIG:
                reader.skip(head)
                head = reader.read_head()
            if MovedKind.PROFILES in kinds:
                head = await self._take_profiles(
                    reader=reader,
                    head=head,
                    contents=opened.contents,
                    progress=progress,
                )
            else:
                head = await progress.finish(
                    asyncio.to_thread(
                        self._skip_profiles,
                        reader=reader,
                        head=head,
                        progress=progress,
                    ),
                )
            self._take_tasks(
                config=opened.config,
                kinds=kinds,
                keeps_plans=keeps_plans,
            )
            while head and MovedKind.RESULTS in kinds:
                run, head = await progress.finish(
                    asyncio.to_thread(
                        self._take_run,
                        reader=reader,
                        head=head,
                        progress=progress,
                    ),
                )
                if run:
                    self.service.take_run(run)
                    self.imported.run_count += 1

    async def _check(
        self,
        opened: OpenedFile,
        kinds: Collection[MovedKind],
        progress: TransferProgress,
    ):
        """
        Read a whole file with profiles and raise before anything is written.
        """
        if not opened.contents:
            return

        if MovedKind.PROFILES in kinds:
            self.profiles.check_place(opened.contents)
        with closing(SealedReader(opened.path)) as sealed:
            PartReader.check_space(
                folder=self.service.manager.store.data_path,
                size=sealed.size,
            )
            await finish(asyncio.to_thread(sealed.unlock, opened.password))
            await self.profiles.check_file(
                reader=PartReader(sealed),
                progress=progress,
            )

    async def take(
        self,
        files: list[OpenedFile],
        kinds: Collection[MovedKind],
        keeps_plans: bool,
        progress: TransferProgress,
    ) -> ComputerImported:
        """
        Add the chosen parts of files to this computer, the settings come before the profiles.
        """
        configs: list[ConfigFile] = [
            self.configs.narrow(config=opened.config, kinds=kinds)
            for opened in files
            if opened.config
        ]
        known_proxy_ids: set[str] = set(self.service.manager.store.proxy_by_id)
        with self.service.manager.hold_job():
            await finish(asyncio.to_thread(self.profiles.folders.delete_cut))
            for opened in files:
                await self._check(
                    opened=opened,
                    kinds=kinds,
                    progress=progress,
                )
            if configs:
                self.imported.backup_path = self.configs.write_backup()
            for config in configs:
                self.imported.problems += await self.configs.take_settings(
                    config=config,
                    ids=self.ids,
                )
            # The tasks of a file with settings can use the profiles of another file.
            for opened in sorted(files, key=lambda opened: not opened.contents):
                await self._take_file(
                    opened=opened,
                    kinds=kinds,
                    keeps_plans=keeps_plans,
                    progress=progress,
                )
        self.imported.proxy_count = len(
            self.service.manager.store.proxy_by_id.keys() - known_proxy_ids,
        )
        if self.lost_run_count:
            self.imported.problems.append(
                LOST_RUNS_TEXT.format(count=self.lost_run_count),
            )
        logger.info(
            'Computer imported',
            profiles=len(self.imported.profiles),
            tasks=len(self.imported.tasks),
            runs=self.imported.run_count,
        )

        return self.imported
