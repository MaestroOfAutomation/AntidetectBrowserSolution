import json
import re
import unicodedata

from antidetect.constants import (
    DOUBTFUL_TITLES,
    IMPORT_TITLES_PATH,
    LETTER_BY_ODD_LETTER,
    PROXY_PART_FIELDS,
)


class ImportTitles:
    """
    Titles of the columns of a table in the languages of the window and of other programs.
    """

    def __init__(self):
        words: dict[str, dict[str, dict[str, list[str]]]] = json.loads(
            IMPORT_TITLES_PATH.read_text(encoding='utf-8'),
        )
        self.field_by_title: dict[str, str] = self._generate_map(words['titles'])
        self.part_by_title: dict[str, str] = self._generate_map(words['titles_beside_port'])

    @staticmethod
    def fold(title: str) -> str:
        """
        Return a title without its case, signs and accents: 'Acc_ID' -> 'accid', 'Tên' -> 'ten'.
        """
        # A file from a Mac can have 'й' as two signs, NFKD makes two of it everywhere.
        plain: str = unicodedata.normalize('NFKD', title.casefold())

        return re.sub(r'[\W_]+', '', plain).translate(LETTER_BY_ODD_LETTER)

    def _generate_map(
        self,
        titles_by_language: dict[str, dict[str, list[str]]],
    ) -> dict[str, str]:
        """
        Generate the field of each title of all languages.
        """
        return {
            self.fold(title): field_name
            for titles_by_field in titles_by_language.values()
            for field_name, titles in titles_by_field.items()
            for title in titles
        }

    def find_field(self, title: str) -> str | None:
        """
        Find the field of a profile that a title means: 'Remark' -> 'notes'.
        """
        return self.field_by_title.get(self.fold(title))

    def has_titles(self, cells: list[str]) -> bool:
        """
        Check if a line has titles, 'Ad' alone can be a profile and the Turkish word for a name.
        """
        titles: list[str] = [cell for cell in cells if self.find_field(cell)]

        return len(titles) > 1 or any(
            title.strip().casefold() not in DOUBTFUL_TITLES
            for title in titles
        )

    def _find_named_parts(self, parts: list[str]) -> dict[int, str]:
        """
        Find the columns of one proxy around its port: 'Type', 'IP', 'Port', 'Login', 'Password'.
        """
        port: int = parts.index('proxy_port')
        part_by_column: dict[int, str] = {port: 'proxy_port'}
        if 'proxy_host' in parts:
            host: int = parts.index('proxy_host')
            if port and parts[port - 1] == 'proxy_host':
                host = port - 1
            part_by_column[host] = 'proxy_host'

        before: int = min(part_by_column) - 1
        if before >= 0 and parts[before] == 'proxy_type':
            part_by_column[before] = 'proxy_type'
        for column in range(port + 1, len(parts)):
            part: str = parts[column]
            if part not in PROXY_PART_FIELDS or part in part_by_column.values():
                break

            part_by_column[column] = part

        return part_by_column

    def name_proxy_parts(self, titles: list[str]) -> list[str]:
        """
        Name the columns that are a proxy together: 'IP' beside 'Port' -> 'proxy_host'.
        """
        fields: list[str] = [self.find_field(title) or '' for title in titles]
        if 'proxy_port' not in fields:
            return titles

        parts: list[str] = [
            field_name or self.part_by_title.get(self.fold(title), '')
            for field_name, title in zip(fields, titles, strict=True)
        ]
        part_by_column: dict[int, str] = self._find_named_parts(parts)
        # 'Password' alone behind 'Port' is of the account, 'Login' beside 'Proxy login' is too.
        taken: set[str] = set(fields)
        login: set[str] = {'proxy_username', 'proxy_password'}
        if not login <= set(part_by_column.values()):
            taken |= login
        named: list[str] = list(titles)
        for column, part in part_by_column.items():
            if part not in taken:
                named[column] = part

        return named
