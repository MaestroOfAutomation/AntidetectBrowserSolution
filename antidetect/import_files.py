from pathlib import Path

from antidetect.constants import (
    BAD_COOKIES_FILE_TEXT,
    BARE_LIST_TEXT,
    IMPORT_PROFILE_LIMIT,
    LARGE_IMPORT_TEXT,
    SEALED_FILE_TEXT,
    SETTINGS_FILE_TEXT,
    UNKNOWN_FILE_TEXT,
)
from antidetect.cookie_files import CookieFileParser, CookieFormatError
from antidetect.profile_list import ProfileListParser
from antidetect.sealed_file import SealedReader
from antidetect.spreadsheet import CellFileError
from antidetect.structures import (
    ImportFile,
    LeftOutProfile,
    ListedProfile,
    ParsedCookies,
    ProfileFields,
    ProfileList,
)


class ImportFileReader:
    """
    Reader of files with profiles, their content and not their name says what they are.
    """

    def __init__(self, parser: ProfileListParser):
        self.parser: ProfileListParser = parser
        self.cookies: CookieFileParser = CookieFileParser()

    def _find_jar(self, file: ImportFile) -> ListedProfile | None:
        """
        Find the profile of a file with cookies, 'Shop 7.json' -> Shop 7.
        """
        try:
            cookies: ParsedCookies = self.cookies.parse_file(file.content)

        except CookieFormatError:
            return None

        if not cookies.cookies:
            raise CellFileError(
                BAD_COOKIES_FILE_TEXT.format(reason=cookies.skipped[0].reason),
            )

        return ListedProfile(
            line=0,
            name=Path(file.name).stem,
            fields=ProfileFields(),
            proxy='',
            cookies=cookies,
            warnings=[],
        )

    def _read_file(self, file: ImportFile) -> ProfileList:
        """
        Read a table, a text of AdsPower or a file with the cookies of one profile.
        """
        if SealedReader.is_sealed(file.content):
            raise CellFileError(SEALED_FILE_TEXT)

        jar: ListedProfile | None = self._find_jar(file)
        if jar:
            return ProfileList(
                profiles=[jar],
                left_out=[],
                unknown_columns=[],
                has_lines=False,
            )

        if file.content.lstrip().startswith((b'{', b'[')):
            has_settings: bool = b'"abs-config"' in file.content[:100]
            raise CellFileError(
                SETTINGS_FILE_TEXT
                if has_settings
                else UNKNOWN_FILE_TEXT,
            )

        return self.parser.parse_file(file.content)

    def _read_neighbour(self, file: ImportFile) -> ProfileList:
        """
        Read a file of a folder, 'notes.txt' beside the tables is no list of names.
        """
        reason: str = BARE_LIST_TEXT
        try:
            found: ProfileList = self._read_file(file)
            is_known: bool = any(
                listed.proxy or listed.cookies
                for listed in found.profiles
            ) or any(left_out.name for left_out in found.left_out)
            if is_known:
                return found._replace(
                    left_out=[
                        left_out._replace(
                            name=left_out.name or f'{file.name}:{left_out.line}',
                        )
                        for left_out in found.left_out
                    ],
                )

        except CellFileError as error:
            reason = str(error)

        return ProfileList(
            profiles=[],
            left_out=[
                LeftOutProfile(
                    line=0,
                    name=file.name,
                    reason=reason,
                ),
            ],
            unknown_columns=[],
        )

    @staticmethod
    def _join_jars(found_profiles: list[ListedProfile]) -> list[ListedProfile]:
        """
        Give the profiles of tables the cookies of the files that are called like them.
        """
        jars: list[ListedProfile] = [
            listed
            for listed in found_profiles
            if not listed.line
        ]
        joined: list[ListedProfile] = []
        for listed in found_profiles:
            if not listed.line:
                continue

            jar: ListedProfile | None = next(
                (jar for jar in jars if jar.name == listed.name),
                None,
            )
            if jar and not listed.cookies:
                jars.remove(jar)
                listed = listed._replace(cookies=jar.cookies)
            joined.append(listed)

        return joined + jars

    def _join(self, lists: list[ProfileList]) -> ProfileList:
        """
        Join the profiles of files under new numbers.
        """
        profiles: list[ListedProfile] = self._join_jars([
            listed
            for profile_list in lists
            for listed in profile_list.profiles
        ])
        left_out: list[LeftOutProfile] = [
            left_out
            for profile_list in lists
            for left_out in profile_list.left_out
        ]

        return ProfileList(
            profiles=[
                listed._replace(line=line)
                for line, listed in enumerate(profiles, start=1)
            ],
            left_out=[
                left_out._replace(line=line)
                for line, left_out in enumerate(
                    left_out,
                    start=len(profiles) + 1,
                )
            ],
            unknown_columns=sorted({
                column
                for profile_list in lists
                for column in profile_list.unknown_columns
            }),
            has_lines=False,
        )

    def read(self, files: list[ImportFile]) -> ProfileList:
        """
        Read the profiles of one file or of the files of a folder.
        """
        if len(files) == 1:
            return self._read_file(files[0])

        joined: ProfileList = self._join([
            self._read_neighbour(file)
            for file in files
        ])
        if len(joined.profiles) > IMPORT_PROFILE_LIMIT:
            raise CellFileError(
                LARGE_IMPORT_TEXT.format(
                    count=len(joined.profiles),
                    limit=IMPORT_PROFILE_LIMIT,
                ),
            )

        return joined
