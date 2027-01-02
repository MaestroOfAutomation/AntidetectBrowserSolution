import asyncio
import codecs
import time
from base64 import b64encode
from contextlib import closing
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from pydantic import ValidationError

import antidetect
from antidetect.ai.constants import TASK_ID_PATTERN
from antidetect.ai.service import AiService
from antidetect.ai.structures import (
    AiTask,
    ConfigExport,
    ConfigExtension,
    ConfigFile,
    ConfigImport,
    FileHead,
    PlannedStart,
)
from antidetect.ai.value_lists import ValueListError, ValueLists
from antidetect.constants import (
    BACKUPS_DIR,
    LOCAL_SETTINGS_FIELDS,
    SEALED_CONFIG_FORMAT,
)
from antidetect.extension_files import (
    ExtensionFormatError,
    ExtensionPackage,
    ExtensionReader,
)
from antidetect.extensions import ExtensionCatalog
from antidetect.leftovers import finish
from antidetect.sealed_file import SealedFileError, SealedReader, SealedWriter
from antidetect.store import Store
from antidetect.structures import Extension, Settings, utc_now


class ConfigFormatError(SealedFileError):
    """
    File that is no export of the app, or one of a newer version.
    """


class ConfigFiles:
    """
    Files that take the settings, AIs, proxies and tasks to another computer.
    """

    def __init__(self, service: AiService):
        self.service: AiService = service
        self.store: Store = service.manager.store
        self.catalog: ExtensionCatalog = ExtensionCatalog(self.store)

    def _pack(self, extension: Extension) -> ConfigExtension:
        """
        Pack the files of an extension.
        """
        package: ExtensionPackage = ExtensionReader().read_folder(
            extension.path,
        )
        content: BytesIO = BytesIO()
        with ZipFile(content, mode='w', compression=ZIP_DEFLATED) as archive:
            for name in sorted(package.list_names()):
                archive.writestr(name, package.read_file(name))

        return ConfigExtension(
            title=extension.title,
            is_shared=extension.is_shared,
            tags=list(extension.tags),
            updates_itself=self.catalog.find_record(
                extension.name,
            ).updates_itself,
            archive=b64encode(content.getvalue()),
        )

    def _pack_extensions(self) -> tuple[list[ConfigExtension], list[str]]:
        """
        Pack the extensions and return why some of them cannot be read.
        """
        packed: list[ConfigExtension] = []
        problems: list[str] = []
        for extension in self.catalog.list_extensions():
            try:
                packed.append(self._pack(extension))

            except (ExtensionFormatError, OSError) as error:
                problems.append(f'The extension {extension.title} is left out: {error}')

        return packed, problems

    def _generate_text(self, extensions: list[ConfigExtension]) -> str:
        """
        Generate a file with what the app has, the profiles and the runs stay out of it.
        """
        settings: Settings = self.store.settings
        lists: ValueLists = self.service.lists
        config: ConfigFile = ConfigFile(
            version=antidetect.__version__,
            settings=settings,
            proxies=[
                entry
                for entry in self.store.list_proxies()
                if not entry.throwaway
            ],
            tasks=self.service.list_tasks(),
            lines_by_list={
                list_name: lists.read(list_name)
                for list_name in lists.list_names()
            },
            site_notes=list(self.service.sites.notes_by_host.values()),
            extensions=extensions,
        )
        left_out_fields: set[str] = set(LOCAL_SETTINGS_FIELDS)
        if not settings.is_browser_chosen:
            left_out_fields |= {'default_browser', 'is_browser_chosen'}

        return config.model_dump_json(exclude={'settings': left_out_fields}, indent=2)

    async def export(self) -> ConfigExport:
        """
        Return what goes to another computer.
        """
        extensions, problems = await asyncio.to_thread(self._pack_extensions)
        lists: ValueLists = self.service.lists
        for list_name in lists.list_names():
            problem: str | None = lists.find_problem(list_name)
            if problem:
                problems.append(problem)

        return ConfigExport(
            text=self._generate_text(extensions),
            problems=problems,
        )

    @staticmethod
    def _seal(path: Path, password: str, text: str):
        """
        Write a text into a new file under a password.
        """
        sealed: SealedWriter = SealedWriter(
            path=path,
            password=password,
            version=antidetect.__version__,
            format_number=SEALED_CONFIG_FORMAT,
        )
        try:
            sealed.write(text.encode())
            sealed.finish()

        except BaseException:
            sealed.drop()
            raise

    async def write(self, path: Path, password: str) -> list[str]:
        """
        Write the file for another computer and return what could not go into it.
        """
        exported: ConfigExport = await self.export()
        await finish(
            asyncio.to_thread(
                self._seal,
                path=path,
                password=password,
                text=exported.text,
            ),
        )

        return exported.problems

    def parse(self, content: bytes) -> ConfigFile:
        """
        Parse an exported file, refuse one of a newer version.
        """
        # PowerShell 5.1 and an old Notepad start a file in UTF-8 with '\ufeff'.
        content = content.removeprefix(codecs.BOM_UTF8)
        try:
            head: FileHead = FileHead.model_validate_json(content)

        except ValidationError:
            head = FileHead(kind='', version='')

        if head.kind == 'abs-automation':
            raise ConfigFormatError('This is one automation: import it in AI automation.')

        if head.kind != 'abs-config':
            raise ConfigFormatError('This is not a file of Settings → Another computer → Export.')

        if self.store.is_newer(head.version):
            raise ConfigFormatError(
                f'The file is from version {head.version}: update the app on this computer first.',
            )

        try:
            config: ConfigFile = ConfigFile.model_validate_json(content)

        except ValidationError:
            # The error of pydantic has the values: 'input_value=http://ann:Kq7@203.0.113.7:8080'.
            raise ConfigFormatError('The file is damaged: export it again.') from None

        for task in config.tasks:
            if not TASK_ID_PATTERN.fullmatch(task.task_id):
                raise ConfigFormatError('The file is damaged: export it again.')

        return config

    def _unseal(self, path: Path, password: str) -> ConfigFile:
        """
        Open and parse a file under a password.
        """
        content: bytearray = bytearray()
        with closing(SealedReader(path)) as sealed:
            sealed.unlock(password)
            while part := sealed.read(sealed.sealed_size):
                content += part

        return self.parse(bytes(content))

    async def read(self, path: Path, password: str) -> ConfigFile:
        """
        Return what a file under a password has.
        """
        return await finish(
            asyncio.to_thread(self._unseal, path=path, password=password),
        )

    def _take_settings(self, settings: Settings) -> dict[str, str]:
        """
        Save the filled settings of a file and return the id that each of its AIs has here.
        """
        changes: dict[str, object] = {
            name: getattr(settings, name)
            for name in settings.model_fields_set - LOCAL_SETTINGS_FIELDS - {'ai_sources'}
            if getattr(settings, name) not in ('', [])
        }
        self.store.update_settings(changes)
        id_by_access: dict[tuple[str, str], str] = {
            (source.url, source.key): source.source_id
            for source in self.store.settings.ai_sources
        }
        id_by_id: dict[str, str] = {}
        for source in settings.ai_sources:
            access: tuple[str, str] = (source.url, source.key)
            known_id: str = id_by_access.setdefault(access, source.source_id)
            id_by_id[source.source_id] = known_id
            if known_id == source.source_id:
                self.service.save_source(source)

        return id_by_id

    def _take_task(self, task: AiTask, keeps_plan: bool):
        """
        Save a task of a file, the next start of its plan is counted by the clock of this computer.
        """
        if not keeps_plan:
            task.plan = task.plan.switch(is_on=False)
        task.planned = PlannedStart(next_at=task.plan.find_next(utc_now()))
        self.service.save_task(task)

    def _take_lists(self, lines_by_list: dict[str, list[str]]) -> list[str]:
        """
        Add the new lines of lists and return why some lists cannot be saved.
        """
        lists: ValueLists = self.service.lists
        used_lines: set[str] = {
            line
            for run in self.service.run_by_id.values()
            for line in run.line_by_list.values()
        }
        problems: list[str] = []
        for list_name, new_lines in lines_by_list.items():
            try:
                lines: list[str] = lists.read(list_name)
                known_lines: set[str] = used_lines | set(lines)
                lines += [line for line in new_lines if line not in known_lines]
                lists.save(list_name=list_name, lines=lines)

            except ValueListError as error:
                problems.append(f'The list {list_name} is left out: {error}')

        return problems

    def _take_extensions(self, extensions: list[ConfigExtension]) -> list[str]:
        """
        Add the extensions that the app does not have and return why some cannot be added.
        """
        problems: list[str] = []
        for extension in extensions:
            try:
                package: ExtensionPackage = ExtensionReader().read_archive(
                    extension.archive,
                )
                if self.catalog.find_twin(package):
                    continue

                added: Extension = self.catalog.install(
                    package=package,
                    is_shared=extension.is_shared,
                )
                self.catalog.change_record(
                    name=added.name,
                    changes={
                        'tags': extension.tags,
                        'updates_itself': extension.updates_itself,
                    },
                )

            except (ExtensionFormatError, OSError) as error:
                problems.append(f'The extension {extension.title} is left out: {error}')

        return problems

    async def take(self, config: ConfigFile, keeps_plans: bool) -> ConfigImport:
        """
        Add what a file has to this computer, a copy of what is here goes into the backups first.
        """
        moment: str = time.strftime('%Y-%m-%d-%H%M%S')
        backup_path: Path = (
            self.store.data_path / BACKUPS_DIR / f'before-import-{moment}.json'
        )
        self.store.write_atomic(path=backup_path, text=self._generate_text([]))
        proxy_id_by_id: dict[str, str] = self.store.take_proxies(config.proxies)
        source_id_by_id: dict[str, str] = self._take_settings(config.settings)
        for task in config.tasks:
            proxy_id: str = task.new_profiles.proxy
            task.new_profiles.proxy = proxy_id_by_id.get(proxy_id, proxy_id)
            task.source_id = source_id_by_id.get(task.source_id, task.source_id)
            self._take_task(task=task, keeps_plan=keeps_plans)
        problems: list[str] = self._take_lists(config.lines_by_list)
        self.service.sites.take(config.site_notes)
        problems += await asyncio.to_thread(
            self._take_extensions,
            config.extensions,
        )
        self.service.mark_changed()

        return ConfigImport(problems=problems, backup_path=backup_path)
