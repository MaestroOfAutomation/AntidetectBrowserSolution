import json
import re
from json.decoder import scanstring
from typing import NamedTuple

from pydantic import JsonValue

from antidetect.agents.constants import JSON_EXTRA_PATTERN


class JsonMember(NamedTuple):
    """
    Place of a name and its value in the text.
    """
    start: int
    value_start: int
    end: int


class CommentedJson:
    """
    Settings in JSON that may have comments and a comma after the last value.
    """

    def __init__(self, text: str):
        self.text: str = text if text.strip() else '{}\n'
        # The second time finds a comma that had a comment behind it: '1, // one\n}'.
        self.plain_text: str = self._hide_extra(self._hide_extra(self.text))
        indent: re.Match[str] | None = re.search(r'\n([ \t]+)\S', self.plain_text)
        self.indent: str = indent.group(1) if indent else '  '

    @staticmethod
    def _hide_extra(text: str) -> str:
        """
        Put spaces over the comments and the last commas, every other character keeps its place.
        """
        return JSON_EXTRA_PATTERN.sub(
            lambda found: found.group(1) or re.sub(r'\S', ' ', found.group()),
            text,
        )

    def read(self) -> JsonValue:
        """
        Return the settings.
        """
        return json.loads(self.plain_text)

    def _list_members(self, start: int) -> dict[str, JsonMember]:
        """
        Find the values of the object that starts here.
        """
        member_by_name: dict[str, JsonMember] = {}
        position: int = start + 1
        while name_place := re.compile(r'[\s,]*"').match(self.plain_text, position):
            name, name_end = scanstring(self.plain_text, name_place.end())
            value_start: int = re.compile(r'\s*:\s*').match(self.plain_text, name_end).end()
            _, position = json.JSONDecoder().raw_decode(self.plain_text, value_start)
            member_by_name[name] = JsonMember(
                start=name_place.end() - 1,
                value_start=value_start,
                end=position,
            )

        return member_by_name

    def _dump(self, value: JsonValue, depth: int) -> str:
        """
        Generate a value with the indent of the settings.
        """
        text: str = json.dumps(value, ensure_ascii=False, indent=self.indent)

        return text.replace('\n', f'\n{self.indent * depth}')

    def _insert(
        self,
        start: int,
        name: str,
        value: JsonValue,
        depth: int,
    ) -> str:
        """
        Put a new value first into the object that starts here.
        """
        end: str = ',' if self._list_members(start) else f'\n{self.indent * (depth - 1)}'
        line: str = f'\n{self.indent * depth}"{name}": {self._dump(value=value, depth=depth)}{end}'

        return f'{self.text[:start + 1]}{line}{self.text[start + 1:]}'

    def _cut(self, member: JsonMember) -> str:
        """
        Take a value out together with one comma.
        """
        before: str = self.text[:member.start]
        after: str = self.text[member.end:]
        comma: re.Match[str] | None = re.match(r'\s*,', self.plain_text[member.end:])
        if comma:
            after = after[comma.end():]
        elif self.plain_text[:member.start].rstrip().endswith(','):
            comma_at: int = self.plain_text.rindex(',', 0, member.start)
            before = f'{before[:comma_at]}{before[comma_at + 1:]}'
        line_end: re.Match[str] | None = re.match(r'[ \t]*\n', after)
        if line_end and not before.rpartition('\n')[2].strip():
            return before.rstrip(' \t') + after[line_end.end():]

        return before + after

    def change(self, section: str, name: str, value: JsonValue) -> str:
        """
        Return the text with this value in a section, or without it for None.
        """
        root: int = self.plain_text.index('{')
        section_place: JsonMember | None = self._list_members(root).get(section)
        if not section_place:
            return self._insert(
                start=root,
                name=section,
                value={name: value},
                depth=1,
            )

        members: dict[str, JsonMember] = self._list_members(section_place.value_start)
        member: JsonMember | None = members.get(name)
        if not member:
            return self._insert(
                start=section_place.value_start,
                name=name,
                value=value,
                depth=2,
            )

        if value is None:
            return self._cut(member)

        dumped: str = self._dump(value=value, depth=2)

        return f'{self.text[:member.value_start]}{dumped}{self.text[member.end:]}'
