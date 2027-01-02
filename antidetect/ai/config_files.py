import asyncio
import codecs
import time
from base64 import b64encode
from collections.abc import Collection
from io import BytesIO
from itertools import count
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from pydantic import ValidationError

import antidetect
from antidetect.ai.constants import (
    LEARNED_TASK_FIELDS,
    MOVED_TASK_FIELDS,
    TASK_ID_PATTERN,
)
from antidetect.ai.service import AiService
from antidetect.ai.structures import (
    AiTask,
    ConfigExport,
    ConfigExtension,
    ConfigFile,
    FileHead,
    MovedIds,
    MovedKind,
    PlannedStart,
)
from antidetect.ai.value_lists import ValueListError, ValueLists
from antidetect.constants import BACKUPS_DIR, LOCAL_SETTINGS_FIELDS
from antidetect.extension_files import (
    ExtensionFormatError,
    ExtensionPackage,
    ExtensionReader,
)
from antidetect.extensions import ExtensionCatalog
from antidetect.sealed_file import SealedFileError
from antidetect.store import Store
from antidetect.structures import (
    AiSource,
    Extension,
    Settings,
    generate_short_id,
    utc_now,
)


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

    @staticmethod
    def narrow(config: ConfigFile, kinds: Collection[MovedKind]) -> ConfigFile:
        """
        Return the chosen parts of a file, the AIs go with the tasks that ask them.
        """
        changes: dict[str, object] = {}
        if MovedKind.PROXIES not in kinds:
            changes['proxies'] = []
        if MovedKind.TASKS not in kinds:
            changes |= {'tasks': [], 'lines_by_list': {}, 'site_notes': []}
        if MovedKind.SETTINGS not in kinds:
            sources: list[AiSource] = config.settings.ai_sources
            changes |= {
                'settings': Settings(
                    ai_sources=sources if MovedKind.TASKS in kinds else [],
                ),
                'extensions': [],
            }

        return config.model_copy(update=changes)

    def _generate_text(
        self,
        extensions: list[ConfigExtension],
        kinds: Collection[MovedKind] = frozenset(MovedKind),
    ) -> str:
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
        if MovedKind.SETTINGS not in kinds:
            left_out_fields = set(Settings.model_fields) - {'ai_sources'}

        return self.narrow(config=config, kinds=kinds).model_dump_json(
            exclude={'settings': left_out_fields},
            indent=2,
        )

    async def export(
        self,
        kinds: Collection[MovedKind] = frozenset(MovedKind),
    ) -> ConfigExport:
        """
        Return what goes to another computer.
        """
        extensions: list[ConfigExtension] = []
        problems: list[str] = []
        if MovedKind.SETTINGS in kinds:
            extensions, problems = await asyncio.to_thread(
                self._pack_extensions,
            )
        lists: ValueLists = self.service.lists
        if MovedKind.TASKS in kinds:
            problems += [
                problem
                for list_name in lists.list_names()
                if (problem := lists.find_problem(list_name))
            ]

        return ConfigExport(
            text=self._generate_text(extensions=extensions, kinds=kinds),
            problems=problems,
        )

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

    def _take_sources(self, sources: list[AiSource]) -> dict[str, str]:
        """
        Add the AIs that are not here yet and return the id that each has here.
        """
        id_by_access: dict[tuple[str, str], str] = {
            (source.url, source.key): source.source_id
            for source in self.store.settings.ai_sources
        }
        id_by_id: dict[str, str] = {}
        for source in sources:
            access: tuple[str, str] = (source.url, source.key)
            known_id: str | None = id_by_access.get(access)
            if not known_id:
                # The same AI can have a newer key here.
                known_id = (
                    generate_short_id()
                    if source.source_id in id_by_access.values()
                    else source.source_id
                )
                id_by_access[access] = known_id
                self.service.save_source(
                    source.model_copy(update={'source_id': known_id}),
                )
            id_by_id[source.source_id] = known_id

        return id_by_id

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

    async def take_settings(
        self,
        config: ConfigFile,
        ids: MovedIds,
    ) -> list[str]:
        """
        Add the proxies, AIs and extensions of a file, its filled settings replace those here.
        """
        ids.proxy_id_by_id |= self.store.take_proxies(config.proxies)
        changes: dict[str, object] = {
            name: getattr(config.settings, name)
            for name in (
                config.settings.model_fields_set
                - LOCAL_SETTINGS_FIELDS
                - {'ai_sources'}
            )
            if getattr(config.settings, name) not in ('', [])
        }
        self.store.update_settings(changes)
        ids.source_id_by_id |= self._take_sources(config.settings.ai_sources)
        problems: list[str] = await asyncio.to_thread(
            self._take_extensions,
            config.extensions,
        )
        self.service.mark_changed()

        return problems

    @staticmethod
    def _move_task(task: AiTask, ids: MovedIds) -> AiTask:
        """
        Return a task with the ids of this computer.
        """
        moved: AiTask = task.model_copy(deep=True)
        moved.profile_ids = [
            ids.profile_id_by_id.get(profile_id, profile_id)
            for profile_id in task.profile_ids
        ]
        moved.text_by_name_by_profile = {
            ids.profile_id_by_id.get(profile_id, profile_id): text_by_name
            for profile_id, text_by_name in task.text_by_name_by_profile.items()
        }
        for source in moved.source_by_name.values():
            source.login_ids = [
                ids.login_id_by_id.get(login_id, login_id)
                for login_id in source.login_ids
            ]
        proxy_id: str = task.new_profiles.proxy
        moved.new_profiles.proxy = ids.proxy_id_by_id.get(proxy_id, proxy_id)
        moved.source_id = ids.source_id_by_id.get(
            task.source_id,
            task.source_id,
        )

        return moved

    @staticmethod
    def _is_same_form(known: AiTask, moved: AiTask, task: AiTask) -> bool:
        """
        Check if a person has changed nothing in a task since it came here.
        """
        left_out: set[str] = {*LEARNED_TASK_FIELDS, *MOVED_TASK_FIELDS}

        return (
            known.profile_ids in (moved.profile_ids, task.profile_ids)
            and known.text_by_name_by_profile in (
                moved.text_by_name_by_profile,
                task.text_by_name_by_profile,
            )
            and (
                known.model_dump(exclude=left_out)
                == moved.model_dump(exclude=left_out)
            )
        )

    def _generate_task_name(self, task: AiTask) -> str:
        """
        Generate a free name of a task: 'Read the mail' -> 'Read the mail 2'.
        """
        names: set[str] = {
            other.name
            for other in self.service.task_by_id.values()
        }
        base: str = task.name or ' '.join(task.prompt.split())[:60]

        return next(
            name
            for number in count(2)
            if (name := f'{base} {number}') not in names
        )

    def _take_task(
        self,
        task: AiTask,
        ids: MovedIds,
        keeps_plan: bool,
    ) -> AiTask | None:
        """
        Add a task of a file beside those here, return None for one that is here already.
        """
        moved: AiTask = self._move_task(task=task, ids=ids)
        known: AiTask | None = self.service.task_by_id.get(task.task_id)
        if known and self._is_same_form(known=known, moved=moved, task=task):
            if moved.used_at > known.used_at:
                learned: dict[str, object] = {
                    name: getattr(moved, name)
                    for name in LEARNED_TASK_FIELDS - {'planned'}
                }
                self.service.save_task(known.model_copy(update=learned))
            if keeps_plan and task.plan.is_on and not known.plan.is_on:
                self.service.switch_plan(task_id=known.task_id, is_on=True)

            return None

        if known:
            moved.task_id = generate_short_id()
        has_taken_name: bool = bool(task.name) and any(
            other.name == task.name
            for other in self.service.task_by_id.values()
        )
        if known or has_taken_name:
            moved.name = self._generate_task_name(task)
        if not keeps_plan:
            moved.plan = task.plan.switch(is_on=False)
        # The next start is counted by the clock of this computer.
        moved.planned = PlannedStart(next_at=moved.plan.find_next(utc_now()))
        self.service.save_task(moved)
        ids.task_id_by_id[task.task_id] = moved.task_id

        return moved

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

    def write_backup(self) -> Path:
        """
        Write what is here before an import and return the file.
        """
        moment: str = time.strftime('%Y-%m-%d-%H%M%S')
        backup_path: Path = (
            self.store.data_path / BACKUPS_DIR / f'before-import-{moment}.json'
        )
        self.store.write_atomic(path=backup_path, text=self._generate_text([]))

        return backup_path

    def take_tasks(
        self,
        config: ConfigFile,
        ids: MovedIds,
        keeps_plans: bool,
    ) -> tuple[list[AiTask], list[str]]:
        """
        Add the tasks of a file with their lists and notes, return them and what stays out.
        """
        tasks: list[AiTask] = [
            moved
            for task in config.tasks
            if (moved := self._take_task(
                task=task,
                ids=ids,
                keeps_plan=keeps_plans,
            ))
        ]
        problems: list[str] = self._take_lists(config.lines_by_list)
        self.service.sites.take(config.site_notes)
        self.service.mark_changed()

        return tasks, problems
