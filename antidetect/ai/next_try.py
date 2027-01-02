from datetime import timedelta

from antidetect.ai.structures import (
    AiRun,
    AiTask,
    EntryKind,
    RunEntry,
    TryValue,
    ValueKind,
    ValueSource,
)
from antidetect.ai.value_book import ValueBook
from antidetect.structures import AiSource, Profile, utc_now


class NextTry:
    """
    Another try of an ended run in its place of the start, with the values that it has left.
    """

    def __init__(self, run: AiRun, task: AiTask, profile: Profile):
        self.run: AiRun = run
        self.task: AiTask = self._fit_found_values(run=run, task=task)
        self.profile: Profile = profile
        self.origin: AiRun | AiTask = self.task
        self.prompt: str = self.task.run_prompt
        if run.is_from_script:
            self.origin = run
            self.prompt = run.entries[0].text
        self.row_id: str = run.profile_id
        if task.uses_new_profiles:
            self.row_id = run.row_id
        self.value_by_name: dict[str, TryValue] = {
            name: self._find_value(name)
            for name in ValueBook.list_names(self.prompt)
        }

    @staticmethod
    def _fit_found_values(run: AiRun, task: AiTask) -> AiTask:
        """
        Return the task with the values that a run finds itself, an old one asks for them.
        """
        found_source: ValueSource = ValueSource(kind=ValueKind.FOUND)
        source_by_name: dict[str, ValueSource] = {
            name: found_source
            for name in ValueBook.list_old_found(task)
            if name not in run.text_by_name
        }

        return task.model_copy(
            update={'source_by_name': task.source_by_name | source_by_name},
        )

    def _find_usual_source(self, name: str) -> ValueSource:
        """
        Return where a start takes a value from.
        """
        return self.origin.source_by_name.get(name, ValueSource())

    def _has_line(self, source: ValueSource) -> bool:
        """
        Check if the run has still got the line of a value, the person can put it back.
        """
        return source.has_list and source.list_name in self.run.line_by_list

    def _is_number_closed(self, phone: str) -> bool:
        """
        Check if 5sim has taken a number back, one without a message goes to somebody else.
        """
        return any(
            number.phone == phone and not number.has_message
            for number in self.run.numbers
        )

    def _find_value(self, name: str) -> TryValue:
        """
        Return a value as the person has typed it in the task, or as the run has left it.
        """
        usual: ValueSource = self._find_usual_source(name)
        if usual.kind is ValueKind.OWN and not self.run.is_from_script:
            typed_text: str = self.task.get_typed_text(
                row_id=self.row_id,
                name=name,
            )
            if typed_text:
                return TryValue(source=usual, text=typed_text)

        source: ValueSource = self.run.source_by_name.get(name, usual)
        text: str = self.run.text_by_name.get(name, '')
        if self._has_line(source):
            return TryValue(source=source, text=text)

        if source.kind in (ValueKind.LIST, ValueKind.LOGIN):
            return TryValue(source=usual, text='')

        if source.kind is ValueKind.NUMBER and self._is_number_closed(text):
            return TryValue(source=usual, text='')

        if not text:
            return TryValue(source=usual, text='')

        return TryValue(source=source, text=text)

    def _change(self, text_by_name: dict[str, str]) -> dict[str, TryValue]:
        """
        Return the values with the changes of the person, an empty text takes a value anew.
        """
        # Another email comes with its own password, 'ann@mail.example:pw1' is one line.
        left_lists: set[str] = {
            self.value_by_name[name].source.list_name
            for name, text in text_by_name.items()
            if not text and self._has_line(self.value_by_name[name].source)
        }
        changed: dict[str, TryValue] = {}
        for name, value in self.value_by_name.items():
            has_left_line: bool = (
                value.source.has_list
                and value.source.list_name in left_lists
            )
            if text_by_name.get(name):
                value = TryValue(
                    source=ValueSource(),
                    text=text_by_name[name],
                )
            elif name in text_by_name or has_left_line:
                value = TryValue(
                    source=self._find_usual_source(name),
                    text='',
                )
            changed[name] = value

        return changed

    def _list_kept_names(self, value_by_name: dict[str, TryValue]) -> list[str]:
        """
        Return the values that neither the person nor the start gives to the next run.
        """
        return [
            name
            for name, value in value_by_name.items()
            if value is self.value_by_name[name]
            and value.source.kind is not ValueKind.OWN
            and (value.text or self._has_line(value.source))
        ]

    def _list_secret_names(self) -> list[str]:
        """
        Return the values that stay hidden, also once the person has typed them.
        """
        return [
            name
            for name in self.value_by_name
            if name in self.run.secret_names
            or self._find_usual_source(name).is_hidden
        ]

    def generate(
        self,
        ai_source: AiSource,
        text_by_name: dict[str, str],
    ) -> AiRun:
        """
        Generate the run of this try with the texts that the person has changed.
        """
        value_by_name: dict[str, TryValue] = self._change(text_by_name)
        source_by_name: dict[str, ValueSource] = {
            name: value.source
            for name, value in value_by_name.items()
        }
        kept_names: list[str] = self._list_kept_names(value_by_name)
        kept_lists: set[str] = {
            source_by_name[name].list_name
            for name in kept_names
            if source_by_name[name].has_list
        }
        has_number: bool = any(
            source_by_name[name].kind is ValueKind.NUMBER
            for name in kept_names
        )
        name_template: str = ''
        if self.profile.name == self.run.profile_name:
            name_template = self.run.name_template

        return AiRun(
            task_id=self.run.task_id,
            profile_id=self.run.profile_id,
            profile_name=self.profile.name,
            name_template=name_template,
            row_id=self.run.row_id,
            batch_id=self.run.batch_id,
            first_run_id=self.run.place_id,
            kept_names=kept_names,
            waiting_row_ids=self.run.waiting_row_ids,
            start_limit_usd=self.run.start_limit_usd,
            is_from_script=self.run.is_from_script,
            is_headless=self.origin.is_headless,
            after_run=self.origin.after_run,
            source_id=ai_source.source_id,
            source_name=ai_source.name,
            model=self.origin.model,
            source_by_name=source_by_name,
            number=self.run.number if has_number else self.origin.number,
            text_by_name={
                name: value.text
                for name, value in value_by_name.items()
                if value.text
            },
            secret_names=self._list_secret_names(),
            line_by_list={
                list_name: line
                for list_name, line in self.run.line_by_list.items()
                if list_name in kept_lists
            },
            entries=[RunEntry(kind=EntryKind.PERSON, text=self.prompt)],
            # Workaround: the clock of Windows stands still for 16 ms.
            created_at=max(
                utc_now(),
                self.run.created_at + timedelta(microseconds=1),
            ),
        )
