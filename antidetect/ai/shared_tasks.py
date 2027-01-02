import binascii
import zlib
from base64 import b64decode, b64encode
from collections.abc import Callable, Iterable

from pydantic import ValidationError

import antidetect
from antidetect.ai.config_files import ConfigFormatError
from antidetect.ai.constants import (
    AI_PROVIDER_BY_NAME,
    SHARED_PROXY_ID,
    SHARED_TASK_FIELDS,
    SHARED_TASK_PREFIX,
)
from antidetect.ai.service import AiService
from antidetect.ai.site_book import SiteBook
from antidetect.ai.structures import (
    AiRun,
    AiTask,
    FileHead,
    NewProfiles,
    NumberChoice,
    PathAction,
    ResultNames,
    SharedTask,
    SiteNotes,
    TaskPath,
    ValueKind,
    ValueSource,
)
from antidetect.ai.value_book import ValueBook
from antidetect.ai.value_lists import ValueLists
from antidetect.constants import NEW_PROFILE_ID
from antidetect.sealed_file import SealedReader
from antidetect.structures import AiSource


class TaskSharing:
    """
    Tasks that go to another person with their experience, without keys, proxies and profiles.
    """

    def __init__(self, service: AiService):
        self.service: AiService = service
        self.lists: ValueLists = service.lists
        self.sites: SiteBook = service.sites
        self.size_limit: int = 20_000_000
        self.shown_line_count: int = 5

    @staticmethod
    def _copy(task: AiTask) -> AiTask:
        """
        Copy the fields of a task that mean the same to another person.
        """
        copy: AiTask = task.model_copy(deep=True)
        value_by_name: dict[str, object] = {
            name: getattr(copy, name)
            for name in SHARED_TASK_FIELDS
        }

        return AiTask(**value_by_name)

    @staticmethod
    def _clear_unused(task: AiTask):
        """
        Clear what earlier texts and choices have left in a task, a form does not show it.
        """
        names: list[str] = ValueBook.list_names(task.prompt)
        task.source_by_name = {
            name: source.model_copy(update={
                'list_name': source.list_name if source.kind is ValueKind.LIST else '',
                'wish': source.wish if source.kind is ValueKind.MADE else '',
                'login_ids': [],
            })
            for name, source in task.source_by_name.items()
            if name in names
        }
        kinds: set[ValueKind] = {
            source.kind
            for source in task.source_by_name.values()
        }
        if ValueKind.NUMBER not in kinds:
            task.number = NumberChoice()
        if not task.uses_new_profiles:
            task.new_profiles = NewProfiles(browser=task.new_profiles.browser)
        if task.path.prompt != task.run_prompt:
            task.path = TaskPath()
        if task.result_names.prompt != task.run_prompt:
            task.result_names = ResultNames()

    @staticmethod
    def _hide_values(text: str, runs: Iterable[AiRun]) -> str:
        """
        Put the names in place of the values of runs: 'ann@mail.example' -> '{email}'.
        """
        for run in runs:
            for name, value in run.text_by_name.items():
                if len(value) > 3:
                    text = text.replace(value, f'{{{name}}}')

        return text

    def _list_site_notes(self, task: AiTask) -> list[SiteNotes]:
        """
        Return the notes about the sites that a task names or its runs have visited.
        """
        shared: list[SiteNotes] = []
        for host in self.service.list_hosts(task):
            notes: SiteNotes | None = self.sites.notes_by_host.get(host)
            if not notes:
                continue

            runs: list[AiRun] = [
                run
                for run in self.service.run_by_id.values()
                if host in run.hosts
            ]
            text: str = self._hide_values(text=notes.text, runs=runs)
            shared.append(notes.model_copy(update={'text': text}))

        return shared

    @staticmethod
    def list_list_names(task: AiTask) -> list[str]:
        """
        Return the lists that a task takes lines from.
        """
        list_names: list[str] = []
        for name in ValueBook.list_names(task.prompt):
            source: ValueSource = task.source_by_name.get(name, ValueSource())
            if source.kind is ValueKind.LIST and source.list_name:
                list_names.append(source.list_name)

        return [
            list_name
            for list_name in dict.fromkeys(list_names)
            if list_name not in task.two_factor_lists
        ]

    @staticmethod
    def _get_new_rows(task: AiTask) -> dict[str, dict[str, str]]:
        """
        Return the typed values of the new profiles, those of a saved one mean nothing elsewhere.
        """
        if not task.uses_new_profiles:
            return {}

        typed_names: list[str] = [
            name
            for name in ValueBook.list_names(task.prompt)
            if name not in task.source_by_name
            or task.source_by_name[name].kind is ValueKind.OWN
        ]
        rows: dict[str, dict[str, str]] = {}
        for row_id in (NEW_PROFILE_ID, *task.row_ids):
            text_by_name: dict[str, str] = task.text_by_name_by_profile.get(
                row_id,
                {},
            )
            for name in typed_names:
                if text_by_name.get(name):
                    rows.setdefault(row_id, {})[name] = text_by_name[name]

        return rows

    def has_values(self, task: AiTask) -> bool:
        """
        Check if a task has lists or typed values that can go with it.
        """
        return bool(self.list_list_names(task) or self._get_new_rows(task))

    def share(
        self,
        task: AiTask,
        has_experience: bool,
        has_values: bool,
    ) -> SharedTask:
        """
        Return a task as another person gets it.
        """
        copy: AiTask = self._copy(task)
        self._clear_unused(copy)
        copy.number.operator = ''
        copy.number.max_price = 0.0
        if copy.new_profiles.proxy:
            copy.new_profiles.proxy = SHARED_PROXY_ID
        source: AiSource | None = self.service.find_source(task.source_id)
        known_urls: set[str] = {
            provider.url
            for provider in AI_PROVIDER_BY_NAME.values()
        }
        shared: SharedTask = SharedTask(
            version=antidetect.__version__,
            task=copy,
            ai_url=source.url if source and source.url in known_urls else '',
        )
        if has_experience:
            runs: list[AiRun] = self.service.list_runs(task.task_id)
            copy.notes = self._hide_values(text=task.notes, runs=runs)
            # Trap: everybody can look up the hash of 'qwerty'.
            copy.path.hash_by_name = dict.fromkeys(copy.path.hash_by_name, '')
            copy.path.run_id = ''
            copy.path.rules_hash = ''
            shared.rules = self.service.manager.store.settings.ai_rules.strip()
            shared.site_notes = self._list_site_notes(task)
        else:
            copy.notes = ''
            copy.path = TaskPath()
        if has_values:
            copy.text_by_name_by_profile = self._get_new_rows(task)
            shared.lines_by_list = {
                list_name: self.lists.read(list_name)
                for list_name in self.list_list_names(task)
            }

        return shared

    def generate_file(self, shared: SharedTask, indent: int | None = 2) -> str:
        """
        Generate the text of a file with a task.
        """
        shown_fields: set[str] = {*SHARED_TASK_FIELDS, 'text_by_name_by_profile'}
        hidden_fields: set[str] = AiTask.model_fields.keys() - shown_fields

        return shared.model_dump_json(exclude={'task': hidden_fields}, indent=indent)

    def generate_code(self, shared: SharedTask) -> str:
        """
        Generate a short text for a messenger: 'abs-automation:eJyVVk1v...'.
        """
        content: bytes = self.generate_file(shared=shared, indent=None).encode()

        return f'{SHARED_TASK_PREFIX}{b64encode(zlib.compress(content, 9)).decode()}'

    @staticmethod
    def _describe_action(action: PathAction) -> str:
        """
        Generate the line of a step: 'type {email} textbox "Email" (Sign up)'.
        """
        parts: list[str] = [action.do.value, action.text, action.role]
        if action.name:
            parts.append(f'"{action.name}"')
        if action.nearby:
            parts.append(f'({action.nearby})')

        return ' '.join(part for part in parts if part)

    def _describe_lines(
        self,
        lines: list[str],
        translate: Callable[[str], str],
    ) -> str:
        """
        Generate the first lines of a list.
        """
        shown: list[str] = lines[:self.shown_line_count]
        if len(lines) > self.shown_line_count:
            shown.append(translate(f'… and {len(lines) - self.shown_line_count} more'))

        return '\n'.join(shown)

    @staticmethod
    def _describe_sources(task: AiTask, translate: Callable[[str], str]) -> str:
        """
        Generate the lines of the values that a run does not get from a person.
        """
        number: NumberChoice = task.number
        lines: list[str] = []
        for name, source in task.source_by_name.items():
            part_title: str = source.login_part.value
            text_by_kind: dict[ValueKind, str] = {
                ValueKind.LIST: f'a line of the list {source.list_name}',
                ValueKind.MADE: f'made up by the AI, {source.wish}',
                ValueKind.NUMBER: f'{number.service_title}, {number.country_title}, at 5sim',
                ValueKind.TWO_FACTOR: 'a 2FA code',
                ValueKind.LOGIN: f'the {part_title} of an account',
                ValueKind.FOUND: 'found by the AI',
            }
            if source.kind in text_by_kind:
                lines.append(f'{name}: {translate(text_by_kind[source.kind].strip(", "))}')

        return '\n'.join(lines)

    def describe(
        self,
        shared: SharedTask,
        translate: Callable[[str], str] = str,
    ) -> str:
        """
        Generate all texts of a shared task for the eyes of a person, titles in their language.
        """
        task: AiTask = shared.task
        text_by_title: dict[str, str] = {
            'NAME': task.name,
            'TASK': task.prompt,
            'NEW PROFILES': task.new_profiles.name if task.uses_new_profiles else '',
            'VALUES': self._describe_sources(task=task, translate=translate),
            'WHAT IT WRITES DOWN': ', '.join(task.result_names.names),
            'WHAT PHOTOS HAVE TO SHOW': ', '.join(task.result_names.looks or []),
            'COLUMNS OF THE EXPORT': ', '.join(task.result_choice.columns),
            'RULES FOR ALL TASKS': shared.rules,
            'WHAT THE AI REMEMBERS': task.notes,
        }
        for notes in shared.site_notes:
            text_by_title[f'ABOUT {notes.host}'] = notes.text
        text_by_title['STEPS OF THE LAST GOOD RUN'] = '\n'.join(
            self._describe_action(action)
            for turn in task.path.turns
            for action in turn.actions
        )
        for row_id, text_by_name in task.text_by_name_by_profile.items():
            # 'new' is all new profiles, 'new-2' the second one.
            number: str = row_id.removeprefix(NEW_PROFILE_ID).lstrip('-')
            title: str = f'TYPED FOR PROFILE {number}' if number else 'TYPED FOR ALL PROFILES'
            text_by_title[title] = '\n'.join(
                f'{name}: {text}'
                for name, text in text_by_name.items()
            )
        for list_name, lines in shared.lines_by_list.items():
            text_by_title[f'LIST {list_name}'] = self._describe_lines(
                lines=lines,
                translate=translate,
            )

        return '\n\n'.join(
            f'{translate(title)}\n{text}'
            for title, text in text_by_title.items()
            if text.strip()
        )

    def _describe_missing_value(self, name: str, shared: SharedTask) -> str:
        """
        Describe what a person has to choose for a value, '' when it comes with the task.
        """
        task: AiTask = shared.task
        source: ValueSource = task.source_by_name.get(name, ValueSource())
        if source.kind is ValueKind.NUMBER:
            return f'a number of 5sim for {{{name}}}'

        if source.kind is ValueKind.TWO_FACTOR:
            return f'the 2FA key for {{{name}}}'

        if source.kind is ValueKind.LOGIN:
            return f'the account for {{{name}}}'

        has_list: bool = source.list_name in shared.lines_by_list
        if source.kind is ValueKind.LIST and not has_list:
            return f'a list for {{{name}}}'

        is_typed: bool = any(
            text_by_name.get(name)
            for text_by_name in task.text_by_name_by_profile.values()
        )
        if source.kind is ValueKind.OWN and not is_typed:
            return f'the text of {{{name}}}'

        return ''

    def list_missing(self, shared: SharedTask) -> list[str]:
        """
        Return what the other person chooses before a start: 'the profiles', 'a list for {email}'.
        """
        task: AiTask = shared.task
        missing: list[str] = []
        if not task.uses_new_profiles:
            missing.append('the profiles')
        elif task.new_profiles.proxy:
            missing.append('a proxy for the new profiles')
        for name in ValueBook.list_names(task.prompt):
            text: str = self._describe_missing_value(name=name, shared=shared)
            if text:
                missing.append(text)
        if task.plan.week_days:
            missing.append('when it starts by itself')

        return missing

    def _unpack(self, code: str) -> bytes:
        """
        Return the file that a code from a messenger stands for.
        """
        content: bytes = b''
        decompressor = zlib.decompressobj()
        try:
            packed: bytes = b64decode(code, validate=True)
            content = decompressor.decompress(packed, self.size_limit)

        except (binascii.Error, zlib.error):
            pass

        if not decompressor.eof:
            raise ConfigFormatError('This code is cut off: copy all of it or ask for the file.')

        return content

    def parse(self, text: str) -> SharedTask:
        """
        Parse a code or the text of a file.
        """
        content: str | bytes = text
        # A messenger breaks a long line and puts a code between these marks: '`abs-auto…`'.
        code: str = ''.join(text.split()).strip('`')
        if code.startswith(SHARED_TASK_PREFIX):
            content = self._unpack(code.removeprefix(SHARED_TASK_PREFIX))
        try:
            head: FileHead = FileHead.model_validate_json(content)

        except ValidationError:
            head = FileHead(kind='', version='')

        is_sealed_config: bool = SealedReader.has_settings(
            text[:100].encode(errors='replace'),
        )
        if head.kind == 'abs-config' or is_sealed_config:
            raise ConfigFormatError(
                'This file has the settings of a computer: import it in Settings.',
            )

        if head.kind != 'abs-automation':
            raise ConfigFormatError(
                f'This is no automation: its text starts with “{SHARED_TASK_PREFIX}”.',
            )

        try:
            return SharedTask.model_validate_json(content)

        except ValidationError:
            if self.service.manager.store.is_newer(head.version):
                raise ConfigFormatError(
                    f'The automation is from version {head.version}: update the app first.',
                ) from None

            raise ConfigFormatError('The automation is damaged: ask for it again.') from None

    def _find_source(self, shared: SharedTask) -> AiSource | None:
        """
        Return the AI of this computer that has the model of a shared task.
        """
        for source in self.service.manager.store.settings.ai_sources:
            if source.url == shared.ai_url:
                return source

        return None

    def _take_list(self, list_name: str, lines: list[str]) -> str:
        """
        Save a list and return its name here: 'emails' -> 'emails 2' beside other emails.
        """
        name: str = list_name
        number: int = 2
        while self.lists.find_name(name) and self.lists.read(name) != lines:
            name = f'{list_name} {number}'
            number += 1
        self.lists.save(list_name=name, lines=lines)

        return name

    def take(self, shared: SharedTask) -> AiTask:
        """
        Add a shared task to the tasks of this computer, it does not start by itself.
        """
        task: AiTask = self._copy(shared.task)
        source: AiSource | None = self._find_source(shared)
        task.source_id = source.source_id if source else ''
        task.model = task.model if source else ''
        task.number.operator = ''
        task.number.max_price = 0.0
        task.plan = task.plan.switch(is_on=False)
        own_rules: str = self.service.manager.store.settings.ai_rules.strip()
        if shared.rules and shared.rules != own_rules:
            task.notes = f'{shared.rules}\n{task.notes}'.strip()
        task.text_by_name_by_profile = self._get_new_rows(shared.task)
        name_by_name: dict[str, str] = {
            list_name: self._take_list(list_name=list_name, lines=lines)
            for list_name, lines in shared.lines_by_list.items()
        }
        for value_source in task.source_by_name.values():
            value_source.list_name = name_by_name.get(
                value_source.list_name,
                value_source.list_name,
            )
        self.sites.take([
            notes
            for notes in shared.site_notes
            if not self.sites.find_text(notes.host)
        ])
        self.service.save_form(task)

        return self.service.task_by_id[task.task_id]
