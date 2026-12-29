import asyncio
import re
from collections.abc import AsyncIterator
from itertools import pairwise
from pathlib import Path
from typing import BinaryIO

from loguru import logger

from antidetect.account_line import AccountLine, PackedLineError
from antidetect.ai.cells import CellReader
from antidetect.ai.result_files import FORMULA_PATTERN
from antidetect.constants import (
    EMPTY_IMPORT_TEXT,
    IMPORT_BLOCK_KEYS,
    IMPORT_BLOCK_PATTERN,
    IMPORT_COOKIES_TEXT,
    IMPORT_HIDDEN_PASSWORD_TEXT,
    IMPORT_HOST_PATTERN,
    IMPORT_LONG_COOKIES_PATTERN,
    IMPORT_LONG_COOKIES_TEXT,
    IMPORT_LOST_PROXY_TEXT,
    IMPORT_NUMBERED_TEXT,
    IMPORT_PAGE_PATTERN,
    IMPORT_PAGES_TEXT,
    IMPORT_PROFILE_LIMIT,
    IMPORT_SAVED_PROXY_TEXT,
    IMPORT_TAKEN_TEXT,
    LARGE_IMPORT_TEXT,
    NO_PROXY_TYPES,
    PACKED_LINE_TEXT,
    PACKED_REST_TEXT,
    PACKED_WORDS_PATTERN,
    PACKED_WORDS_TEXT,
    PROXY_FORMAT_ERROR,
    PROXY_PART_FIELDS,
    PROXY_TITLE_PATTERN,
    UNREADABLE_LINE_COOKIES_TEXT,
    UNTITLED_PROXY_TEXT,
)
from antidetect.cookie_files import CookieFileParser, CookieFormatError
from antidetect.import_folders import ImportFolders
from antidetect.import_titles import ImportTitles
from antidetect.leftovers import finish
from antidetect.manager import ProfileManager
from antidetect.profile_writer import ProfileWriter
from antidetect.proxy import ProxyFormatError, ProxyParser
from antidetect.spreadsheet import CellFileError, SpreadsheetReader
from antidetect.store import Store
from antidetect.structures import (
    AddedProfile,
    LeftOutProfile,
    ListedProfile,
    PackedAccount,
    ParsedCookies,
    PastedProxy,
    Profile,
    ProfileFields,
    ProfileList,
    ProfileTemplate,
    Proxy,
    SavedCookies,
    TableLine,
)


class ProfileListParser:
    """
    Parser of profiles in a table of Excel, in a CSV text or in the text file of AdsPower.
    """

    def __init__(self, store: Store):
        self.store: Store = store
        self.parser: ProxyParser = store.parser
        self.cookies: CookieFileParser = CookieFileParser()
        self.accounts: AccountLine = AccountLine(self.parser)
        self.titles: ImportTitles = ImportTitles()
        self.max_name_length: int = 200
        self.max_cell_length: int = 2_000
        self.max_shown_length: int = 80

    @staticmethod
    def _has_blocks(text: str) -> bool:
        """
        Check if a text has a line for each field: 'acc_id=7'.
        """
        keys: set[str] = set(re.findall(r'^[ \t]*([a-z_]+)[ \t]*=', text, flags=re.MULTILINE))

        return len(keys & IMPORT_BLOCK_KEYS) > 1

    def _parse_blocks(self, text: str) -> list[TableLine]:
        """
        Parse the text file of AdsPower into the number of the first line and the fields of each.
        """
        blocks: list[TableLine] = []
        text_by_key: dict[str, str] = {}
        last_key: str = ''
        for number, line in enumerate(text.splitlines(), 1):
            found: re.Match[str] | None = IMPORT_BLOCK_PATTERN.match(line)
            if found and found['end']:
                text_by_key = {}
                continue

            key: str = found['key'] if found else ''
            is_field: bool = key in IMPORT_BLOCK_KEYS
            # An export without '*****' between the profiles: 'acc_id=1', 'name=A', 'acc_id=2'.
            if is_field and key == next(iter(text_by_key), None):
                text_by_key = {}
            if is_field and key not in text_by_key:
                if not text_by_key:
                    blocks.append(
                        TableLine(line=number, text_by_title=text_by_key),
                    )
                text_by_key[key] = found['text']
                last_key = key
            elif text_by_key:
                # 'remark=paid', 'until May': a note has several lines.
                text_by_key[last_key] += f'\n{line}'

        return blocks

    def _guess_title(self, cells: list[str], has_name: bool) -> str:
        """
        Return the title of a column of a table without titles by what its cells have.
        """
        sample: list[str] = [cell for cell in cells if cell][:20]
        if not sample:
            return ''

        if all(cell.startswith(('[', '{')) for cell in sample):
            return 'cookies'

        proxy_count: int = sum(map(self.accounts.is_proxy, sample))
        if proxy_count * 2 > len(sample):
            return 'proxy'

        if not has_name:
            return 'name'

        # 'Qwerty.abc' is a password as well as 'shop.example' is a page.
        has_pages: bool = all(
            re.match(r'https?://|www\.', cell)
            for cell in sample
        )

        return 'pages' if has_pages else ''

    def _guess_titles(self, lines: list[list[str]]) -> list[str]:
        """
        Return the titles of the columns of a table that has none.
        """
        width: int = max(map(len, lines))
        titles: list[str] = []
        for column in range(width):
            cells: list[str] = [
                line[column]
                for line in lines
                if len(line) > column
            ]
            title: str = self._guess_title(
                cells=cells,
                has_name='name' in titles,
            )
            is_new: bool = bool(title) and title not in titles
            titles.append(title if is_new else f'column {column + 1}')

        return titles

    def _parse_table(self, lines: list[list[str]]) -> list[TableLine]:
        """
        Parse the lines of a table into the number of each line and its cells by their titles.
        """
        rows: list[tuple[int, list[str]]] = [
            (number, line)
            for number, line in enumerate(lines, 1)
            if any(line)
        ]
        if not rows:
            return []

        titles: list[str] = self.titles.name_proxy_parts(rows[0][1])
        # 'Pasta,1.2.3.4:80' is the first profile, though 'Pasta' is a folder in Portuguese.
        has_titles: bool = self.titles.has_titles(titles) and not any(
            map(self.accounts.is_proxy_like, titles),
        )
        if has_titles:
            rows = rows[1:]
            width: int = max((len(line) for _, line in rows), default=0)
            titles = [
                title.strip() or f'column {column}'
                for column, title in enumerate(
                    titles + [''] * (width - len(titles)),
                    1,
                )
            ]
        else:
            titles = self._guess_titles([line for _, line in rows])

        return [
            TableLine(
                line=number,
                text_by_title={
                    title: text
                    for title, text in zip(titles, line, strict=False)
                    if title and text
                },
                has_titles=has_titles,
            )
            for number, line in rows
        ]

    def _parse_records(self, text: str) -> list[TableLine]:
        """
        Parse a file of AdsPower, copied cells or CSV into records.
        """
        text = text.removeprefix('\ufeff')
        if self._has_blocks(text):
            return self._parse_blocks(text)

        first_line: str = text.partition('\n')[0]
        if '\t' in first_line:
            return self._parse_table(CellReader.parse_pasted(text))

        return self._parse_table(CellReader.parse_csv(text))

    def _extract_fields(
        self,
        text_by_title: dict[str, str],
    ) -> dict[str, str]:
        """
        Extract the known fields of a record, 'acc_id' goes before 'id'.
        """
        text_by_field: dict[str, str] = {}
        for title, text in text_by_title.items():
            field_name: str | None = self.titles.find_field(title)
            cell: str = text.strip()
            # The app writes "'=1+1" into its own table.
            if cell.startswith("'") and FORMULA_PATTERN.match(cell[1:]):
                cell = cell[1:]
            if field_name and cell:
                text_by_field.setdefault(field_name, cell)

        return text_by_field

    @staticmethod
    def _generate_proxy_text(text_by_field: dict[str, str]) -> str:
        """
        Generate the address of a proxy from one column or from several.
        """
        address: str = text_by_field.get('proxy', '')
        parts: list[str] = [
            text_by_field.get(field_name, '')
            for field_name in ('proxy_port', 'proxy_username', 'proxy_password')
        ]
        # '1.2.3.4' in the column 'Proxy' and '8000' in the column 'Port'.
        is_split: bool = bool(parts[0]) and ':' not in address
        host: str = text_by_field.get('proxy_host', address)
        if host and (is_split or not address):
            address = ':'.join([host, *parts]).rstrip(':')
        elif re.fullmatch(r'(?:\w+://)?[\w.-]+:[\d-]+', address):
            address = ':'.join([address, *parts[1:]]).rstrip(':')
        proxy_type: str = text_by_field.get('proxy_type', '').casefold()
        # 'socks5://bob:pw@1.2.3.4:1080' in the column 'Proxy type'.
        if not address and ':' in proxy_type:
            return text_by_field['proxy_type']

        # The type can be a seller too: 'oxylabs'.
        is_scheme: bool = bool(re.fullmatch(r'https?|socks[45]?h?|ssh', proxy_type))
        if address and is_scheme and '://' not in address:
            return f'{proxy_type}://{address}'

        return address

    def _find_saved_proxy(self, shown: str) -> str | None:
        """
        Return the id of the saved proxy that a text without its password means.
        """
        for entry in self.store.proxy_by_id.values():
            if self.store.parse_proxy(entry).masked == shown:
                return entry.proxy_id

        return None

    def _parse_proxy(self, text_by_field: dict[str, str]) -> tuple[str, str]:
        """
        Parse the proxy of a record into the text for the profile and the text for a person.
        """
        proxy_text: str = self._generate_proxy_text(text_by_field)
        proxy_type: str = text_by_field.get('proxy_type', '')
        if self.titles.fold(proxy_type or proxy_text) in NO_PROXY_TYPES:
            return '', ''

        link: str = text_by_field.get('proxy_link', '')
        if not proxy_text and not link:
            if text_by_field.get('saved_proxy', '0') != '0':
                raise ProxyFormatError(IMPORT_SAVED_PROXY_TEXT)

            # AdsPower: 'proxytype=luminati' with an empty 'proxy=' has its proxy in the account.
            if text_by_field.keys() & PROXY_PART_FIELDS:
                raise ProxyFormatError(PROXY_FORMAT_ERROR)

            return '', ''

        if '://***@' in proxy_text:
            server_id: str | None = self._find_saved_proxy(proxy_text)
            if server_id:
                return server_id, proxy_text

        pasted: PastedProxy = self.parser.parse_line(proxy_text or link)
        proxy: Proxy = pasted.proxy
        if proxy.password == '***':
            proxy_id: str | None = self._find_saved_proxy(proxy.masked)
            if not proxy_id:
                raise ProxyFormatError(IMPORT_HIDDEN_PASSWORD_TEXT)

            return proxy_id, proxy.masked

        rotate_url: str | None = pasted.rotate_url
        if proxy_text and re.match(r'https?://', link):
            rotate_url = link
        address: str = f'{proxy.url} {rotate_url}' if rotate_url else proxy.url

        return address, proxy.masked

    @staticmethod
    def _parse_tags(text_by_field: dict[str, str]) -> list[str]:
        """
        Parse the tags and the group of a record, 'Ungrouped' is no group.
        """
        tags: list[str] = re.split(r'[,;|\n]', text_by_field.get('tags', ''))
        group: str = text_by_field.get('group', '')
        if group.casefold() != 'ungrouped':
            tags.append(group)

        return tags

    @staticmethod
    def _parse_pages(
        text_by_field: dict[str, str],
    ) -> tuple[list[str], list[str]]:
        """
        Parse the start pages of a record into addresses and into texts that are none.
        """
        site: str = text_by_field.get('site', '')
        # AdsPower opens the site of 'platform' when 'tab' is empty, others have 'Facebook' there.
        page_text: str = text_by_field.get('pages', '')
        if not page_text and IMPORT_HOST_PATTERN.fullmatch(site):
            page_text = site
        pieces: list[str] = IMPORT_PAGE_PATTERN.split(page_text)
        if '://' not in page_text:
            pieces = re.split(r'[\s|,;]+', page_text)
        pages: list[str] = []
        wrong_pages: list[str] = []
        for piece in filter(None, pieces):
            if not IMPORT_HOST_PATTERN.fullmatch(piece):
                wrong_pages.append(piece)
                continue

            pages.append(piece if '://' in piece else f'https://{piece}')

        return pages, wrong_pages

    def _parse_cookies(self, text: str) -> ParsedCookies | None:
        """
        Parse the cookies of a record, raise when it has some and none can be saved.
        """
        if text in ('', '[]', '{}'):
            return None

        if IMPORT_LONG_COOKIES_PATTERN.search(text[:200]):
            raise CookieFormatError(IMPORT_LONG_COOKIES_TEXT)

        parsed: ParsedCookies = self.cookies.parse_text(text)
        if not parsed.cookies and parsed.skipped:
            raise CookieFormatError(f'The first one: {parsed.skipped[0].reason}')

        return parsed

    def _check_name(self, name: str):
        """
        Raise for a name with a proxy and its password in it.
        """
        found: PackedAccount | None = self.accounts.find_proxy(name)
        if found and self.parser.parse_line(found.proxy).proxy.password:
            raise PackedLineError(PACKED_LINE_TEXT)

    def _unpack(self, record: TableLine) -> TableLine:
        """
        Find the login and the proxy of a line whose columns have no titles.
        """
        text_by_title: dict[str, str] = record.text_by_title
        cells: list[str] = [
            text
            for title, text in text_by_title.items()
            if title not in ('proxy', 'cookies')
        ]
        if record.has_titles:
            cells = [self._extract_fields(text_by_title).get('name', '')]
        # A text of 16 000 letters takes 5 s in the search for a proxy.
        if any(len(cell) > self.max_cell_length for cell in cells):
            raise PackedLineError(PACKED_LINE_TEXT)

        if record.has_titles:
            self._check_name(cells[0])
            return record

        # 'ann|pass|bob:pw@1.2.3.4:80' below '1.2.3.5:80' has the login 'ann|pass|bob' then.
        proxy: str = text_by_title.get('proxy', '')
        is_known: bool = (
            self.titles.fold(proxy) in NO_PROXY_TYPES
            or self.accounts.is_proxy(proxy)
        )
        if proxy and not is_known:
            raise PackedLineError(PACKED_LINE_TEXT)

        # 'ann,pass,1.2.3.4,80,bob,pw' has a column for each part of its proxy.
        has_parts: bool = (
            'proxy' not in text_by_title
            and self.accounts.has_proxy_cells(cells)
        )
        has_parts |= self.accounts.has_cookie_signs('|'.join(cells))
        name: str = text_by_title.get('name', '')
        if not has_parts and (not name or self.accounts.is_login(name)):
            return record

        # 'Shop Berlin' or 'Shop 2' alone in its line.
        if len(text_by_title) == 1 and re.fullmatch(PACKED_WORDS_PATTERN, name):
            raise PackedLineError(PACKED_WORDS_TEXT)

        account: PackedAccount = self.accounts.parse(
            '|'.join(cells) if has_parts else name,
        )
        is_name_unclear: bool = (
            bool(account.name)
            and not self.accounts.is_login(account.name)
        )
        if is_name_unclear or (account.proxy and 'proxy' in text_by_title):
            raise PackedLineError(PACKED_LINE_TEXT)

        taken_cells: dict[str, str] = {
            title: text
            for title, text in text_by_title.items()
            if not has_parts or title in ('proxy', 'cookies')
        }
        taken_cells['name'] = account.name
        if account.proxy:
            taken_cells['proxy'] = account.proxy

        return record._replace(
            text_by_title=taken_cells,
            warnings=(PACKED_REST_TEXT,) if account.has_rest else (),
        )

    def _has_lost_proxy(
        self,
        record: TableLine,
        text_by_field: dict[str, str],
    ) -> bool:
        """
        Check if a record has a proxy in a column that the app does not know, such as 'My proxy'.
        """
        if self.titles.fold(text_by_field.get('proxy_type', '')) in NO_PROXY_TYPES:
            return False

        return any(
            self.titles.fold(text) not in NO_PROXY_TYPES | {'', '0'}
            for title, text in record.text_by_title.items()
            if re.search(PROXY_TITLE_PATTERN, self.titles.fold(title))
        )

    def _find_untitled_proxy(self, record: TableLine) -> str | None:
        """
        Find the column with a proxy whose title the app does not know: 'column 2'.
        """
        text_by_field: dict[str, str] = self._extract_fields(
            record.text_by_title,
        )
        proxy_type: str = self.titles.fold(text_by_field.get('proxy_type', ''))
        if text_by_field.keys() & {'proxy', 'proxy_host'} or proxy_type in NO_PROXY_TYPES:
            return None

        cells: list[tuple[str, str]] = [
            (title, text.strip())
            for title, text in record.text_by_title.items()
            if len(text) <= self.max_cell_length
        ]
        for (title, text), (_, next_text) in pairwise([*cells, ('', '')]):
            if self.titles.find_field(title):
                continue

            if (
                self.accounts.is_proxy_like(text)
                or self.accounts.is_split_proxy(
                    cell=text,
                    next_cell=next_text,
                )
            ):
                return title

        return None

    def _parse_record(
        self,
        record: TableLine,
    ) -> ListedProfile | LeftOutProfile:
        """
        Parse a record into a profile, one with an unknown proxy would show the IP of the person.
        """
        line: int = record.line
        text_by_field: dict[str, str] = self._extract_fields(
            record.text_by_title,
        )
        name: str = text_by_field.get('name') or text_by_field.get('number', '')
        name = ' '.join(name.split())[:self.max_name_length]
        untitled_proxy: str | None = self._find_untitled_proxy(record)
        if untitled_proxy:
            return LeftOutProfile(
                line=line,
                name=name,
                reason=UNTITLED_PROXY_TEXT.format(title=untitled_proxy),
            )

        try:
            proxy_text, shown_proxy = self._parse_proxy(text_by_field)

        except ProxyFormatError as error:
            # Trap: 'kim,pass,1.2.3.4:80' below '1.2.3.4:80,ann,pass' has a password for its name.
            if not record.has_titles:
                raise PackedLineError(PACKED_LINE_TEXT) from error

            return LeftOutProfile(line=line, name=name, reason=str(error))

        warnings: list[str] = list(record.warnings)
        needs_proxy: bool = not proxy_text and self._has_lost_proxy(
            record=record,
            text_by_field=text_by_field,
        )
        if needs_proxy:
            warnings.append(IMPORT_LOST_PROXY_TEXT)
        pages, wrong_pages = self._parse_pages(text_by_field)
        if wrong_pages:
            shown_pages: str = ', '.join(wrong_pages)[:self.max_shown_length]
            warnings.append(IMPORT_PAGES_TEXT.format(pages=shown_pages))
        cookies: ParsedCookies | None = None
        try:
            cookies = self._parse_cookies(text_by_field.get('cookies', ''))

        except CookieFormatError as error:
            if not record.has_titles:
                return LeftOutProfile(
                    line=line,
                    name=name,
                    reason=UNREADABLE_LINE_COOKIES_TEXT.format(reason=error),
                )

            warnings.append(IMPORT_COOKIES_TEXT.format(reason=error))

        return ListedProfile(
            line=line,
            name=name,
            fields=ProfileFields(
                proxy=proxy_text or None,
                start_urls=pages,
                tags=self._parse_tags(text_by_field),
                notes=text_by_field.get('notes', ''),
            ),
            proxy=shown_proxy,
            cookies=cookies,
            warnings=warnings,
            needs_proxy=needs_proxy,
        )

    def _parse_all(self, records: list[TableLine]) -> ProfileList:
        """
        Parse the records of a file or of a pasted text.
        """
        if not records:
            raise CellFileError(EMPTY_IMPORT_TEXT)

        if len(records) > IMPORT_PROFILE_LIMIT:
            raise CellFileError(
                LARGE_IMPORT_TEXT.format(
                    count=len(records),
                    limit=IMPORT_PROFILE_LIMIT,
                ),
            )

        parsed: list[ListedProfile | LeftOutProfile] = []
        titles: list[str] = []
        for record in records:
            try:
                unpacked: TableLine = self._unpack(record)
                parsed.append(self._parse_record(unpacked))

            except PackedLineError as error:
                parsed.append(
                    LeftOutProfile(
                        line=record.line,
                        # A password can be anywhere in such a line: 'pass ann', 'pass#1:ann'.
                        name='',
                        reason=str(error),
                    ),
                )
                continue

            titles += [
                title
                for title, text in unpacked.text_by_title.items()
                if text.strip()
                and not self.titles.find_field(title)
            ]

        return ProfileList(
            profiles=[
                profile
                for profile in parsed
                if isinstance(profile, ListedProfile)
            ],
            left_out=[
                profile
                for profile in parsed
                if isinstance(profile, LeftOutProfile)
            ],
            unknown_columns=list(dict.fromkeys(titles)),
        )

    def parse_text(self, text: str) -> ProfileList:
        """
        Parse copied cells, a CSV text or the text of AdsPower.
        """
        return self._parse_all(self._parse_records(text))

    def parse_file(self, content: bytes) -> ProfileList:
        """
        Parse an .xlsx, a CSV or a text file.
        """
        if SpreadsheetReader.is_spreadsheet(content):
            lines: list[list[str]] = SpreadsheetReader.parse(content)

            return self._parse_all(self._parse_table(lines))

        return self.parse_text(CellReader.decode(content))


class ProfileImporter:
    """
    Import of the profiles of a table.
    """

    def __init__(self, manager: ProfileManager):
        self.parallel_count: int = 3
        self.manager: ProfileManager = manager
        self.store: Store = manager.store
        self.parser: ProfileListParser = ProfileListParser(self.store)
        self.writer: ProfileWriter = ProfileWriter(self.store)
        self.folders: ImportFolders = ImportFolders(self.store)

    @staticmethod
    def _generate_free_name(
        name: str,
        first_number: int,
        used_names: set[str],
    ) -> str:
        """
        Generate a name that no other profile has: 'Shop' -> 'Shop 2'.
        """
        number: int = first_number
        while f'{name} {number}'.casefold() in used_names:
            number += 1

        return f'{name} {number}'

    def plan(
        self,
        profile_list: ProfileList,
        renames_taken: bool = False,
    ) -> ProfileList:
        """
        Give each profile a free name, leave out those of saved profiles or give them a number.
        """
        saved_names: set[str] = {
            profile.name.casefold()
            for profile in self.store.profile_by_id.values()
        }
        # A numbered name does not take the name of a later line: 'Shop', 'Shop', 'Shop 2'.
        used_names: set[str] = saved_names | {
            listed.name.casefold()
            for listed in profile_list.profiles
        }
        taken_names: set[str] = set(saved_names)
        planned: list[ListedProfile] = []
        left_out: list[LeftOutProfile] = list(profile_list.left_out)
        for listed in profile_list.profiles:
            if listed.name.casefold() in saved_names and not renames_taken:
                left_out.append(
                    LeftOutProfile(
                        line=listed.line,
                        name=listed.name,
                        reason=IMPORT_TAKEN_TEXT,
                        has_taken_name=True,
                    ),
                )
                continue

            name: str = listed.name
            warnings: list[str] = list(listed.warnings)
            if not name:
                name = self._generate_free_name(
                    name='Profile',
                    first_number=1,
                    used_names=used_names,
                )
            elif name.casefold() in taken_names:
                name = self._generate_free_name(
                    name=name,
                    first_number=2,
                    used_names=used_names,
                )
                warnings.append(IMPORT_NUMBERED_TEXT.format(name=name))
            taken_names.add(name.casefold())
            used_names.add(name.casefold())
            planned.append(listed._replace(name=name, warnings=warnings))

        return profile_list._replace(
            profiles=planned,
            left_out=sorted(left_out),
        )

    @staticmethod
    def _add_template(
        fields: ProfileFields,
        template: ProfileTemplate | None,
    ) -> ProfileFields:
        """
        Add the tags of a template to those of a line, and its start pages to a line without any.
        """
        if not template:
            return fields

        return fields.model_copy(
            update={
                'tags': list(dict.fromkeys([*template.tags, *(fields.tags or [])])),
                'start_urls': fields.start_urls or template.start_urls,
            },
        )

    def _generate_drafts(
        self,
        group: list[ListedProfile],
        template: ProfileTemplate | None,
    ) -> list[Profile]:
        """
        Generate the profiles of a group, each one with a device that the others do not show.
        """
        drafts: list[Profile] = []
        for listed in group:
            draft: Profile = self.writer.generate_profile(
                name=listed.name,
                fields=self._add_template(
                    fields=listed.fields,
                    template=template,
                ),
                template=template,
                moved_from=listed.moved_from,
                needs_proxy=listed.needs_proxy,
            )
            drafts.append(
                self.store.complete_fingerprint(profile=draft, drafts=drafts),
            )

        return drafts

    async def _save_cookies(
        self,
        listed: ListedProfile,
        draft: Profile,
    ) -> AddedProfile:
        """
        Save the cookies of a profile that has no 'profile.json' yet, it goes on without them.
        """
        added: AddedProfile = AddedProfile(
            line=listed.line,
            profile_id=draft.profile_id,
            name=draft.name,
            warnings=listed.warnings,
        )
        if not listed.cookies:
            return added

        try:
            saved: SavedCookies = await self.manager.cookie_jar.save(
                profile=draft,
                session=None,
                parsed=listed.cookies,
                replace=False,
            )

        except Exception as error:
            logger.exception('Cookies not saved', profile=draft.name)
            warning: str = IMPORT_COOKIES_TEXT.format(
                reason=str(error).partition('\n')[0],
            )

            return added._replace(warnings=[*listed.warnings, warning])

        return added._replace(cookie_count=saved.saved)

    def _save_profile(self, draft: Profile, cookie_count: int):
        """
        Save a profile whose cookies are in its folder already.
        """
        self.store.save_profile(draft)
        if cookie_count:
            self.manager.history.add_cookies(
                profile_id=draft.profile_id,
                cookie_count=cookie_count,
            )

    async def _add_group(
        self,
        group: list[ListedProfile],
        template: ProfileTemplate | None,
    ) -> list[AddedProfile]:
        """
        Add profiles, a killed import leaves none of them without its cookies.
        """
        drafts: list[Profile] = self._generate_drafts(
            group=group,
            template=template,
        )
        mark_by_folder: dict[Path, BinaryIO] = {}
        try:
            for draft in drafts:
                folder: Path = self.store.determine_profile_path(draft)
                mark_by_folder[folder] = self.folders.create(folder)
            added_profiles: list[AddedProfile] = await asyncio.gather(
                *map(self._save_cookies, group, drafts),
            )
            for draft, added in zip(drafts, added_profiles, strict=True):
                self._save_profile(
                    draft=draft,
                    cookie_count=added.cookie_count,
                )
                folder = self.store.determine_profile_path(draft)
                self.folders.release(
                    folder=folder,
                    mark_file=mark_by_folder.pop(folder),
                )

        finally:
            for folder, mark_file in mark_by_folder.items():
                await finish(
                    asyncio.to_thread(
                        self.folders.drop,
                        folder=folder,
                        mark_file=mark_file,
                    ),
                )

        return added_profiles

    async def add(
        self,
        profiles: list[ListedProfile],
        template: ProfileTemplate | None = None,
    ) -> AsyncIterator[list[AddedProfile]]:
        """
        Add planned profiles in groups, browsers without a window save the cookies of a group.
        """
        await finish(asyncio.to_thread(self.folders.delete_cut))
        for index in range(0, len(profiles), self.parallel_count):
            with self.manager.hold_job():
                added_profiles: list[AddedProfile] = await self._add_group(
                    group=profiles[index:index + self.parallel_count],
                    template=template,
                )
            yield added_profiles
            # Trap: without cookies nothing waits here, and the window does not get its turn.
            await asyncio.sleep(0)
