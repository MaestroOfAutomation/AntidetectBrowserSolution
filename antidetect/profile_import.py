import asyncio
import json
import sys
from contextlib import closing
from pathlib import Path
from time import time
from typing import BinaryIO

from loguru import logger
from pydantic import JsonValue

from antidetect.browser import ChromeSetup, FingerprintConfigError
from antidetect.constants import (
    BROWSER_DIR,
    BROWSER_SHORT_TITLE_BY_KIND,
    CLOSED_LOGINS_TEXT,
    NEWER_BROWSER_TEXT,
    NEWER_FILE_TEXT,
    PREVIOUS_KINDS_BY_KIND,
    SEALED_FILE_FORMAT,
    SETTINGS_FILE_TEXT,
    SHORT_ID_PATTERN,
)
from antidetect.extension_files import (
    ExtensionFormatError,
    ExtensionPackage,
    ExtensionReader,
)
from antidetect.extensions import ExtensionCatalog, ExtensionInUseError
from antidetect.import_folders import ImportFolders
from antidetect.launcher import LAUNCH_ERRORS
from antidetect.leftovers import finish
from antidetect.manager import ProfileManager
from antidetect.profile_parts import (
    MovedFiles,
    PartReader,
    TransferError,
    TransferProgress,
)
from antidetect.proxy import ProxyFormatError
from antidetect.sealed_file import NewerFileError, SealedFileError, SealedReader
from antidetect.shown_identity import MovedIdentity
from antidetect.store import Store
from antidetect.structures import (
    CookieFormat,
    Extension,
    PackedContents,
    PackedPart,
    PackedProfile,
    ParsedCookies,
    PartKind,
    Profile,
    ProxyEntry,
    SavedCookies,
    SealedFileHead,
    SiteCookie,
    TakenLogins,
    TransferredProfile,
    generate_short_id,
)

EXTENSION_ERRORS: tuple[type[Exception], ...] = (
    ExtensionFormatError,
    ExtensionInUseError,
    OSError,
)


class ProfileImport:
    """
    Profiles of a file from another computer, they come beside those that are here.
    """

    def __init__(self, manager: ProfileManager):
        self.manager: ProfileManager = manager
        self.store: Store = manager.store
        self.catalog: ExtensionCatalog = ExtensionCatalog(self.store)
        self.folders: ImportFolders = ImportFolders(self.store)
        self.id_by_id: dict[str, str] = {}
        self.taken_logins: TakenLogins = TakenLogins(
            added_count=0,
            united_count=0,
            id_by_id={},
        )

    def read_format(self, sealed: SealedReader) -> int:
        """
        Return the format of a file, raise for one of a newer version with fields unknown here.
        """
        head: SealedFileHead = sealed.read_head()
        if self.store.is_newer(head.version):
            raise NewerFileError(NEWER_FILE_TEXT.format(version=head.version))

        return head.format_number

    def _read_profile(
        self,
        reader: PartReader,
        part: PackedPart,
    ) -> PackedProfile:
        """
        Read the fields of a profile, refuse those that no app has written.
        """
        packed: PackedProfile = reader.read_model(
            part=part,
            model=PackedProfile,
        )
        keys: dict[str, JsonValue] = dict(packed.profile.fingerprint_config)
        if packed.identity:
            keys |= packed.identity.keys
        try:
            ChromeSetup.parse_fingerprint_config(keys)
            if packed.proxy:
                self.store.parse_proxy(packed.proxy)

        except (FingerprintConfigError, ProxyFormatError):
            raise reader.sealed.generate_damage() from None

        return packed

    def _check_parts(
        self,
        reader: PartReader,
        progress: TransferProgress,
    ) -> PackedContents:
        """
        Read a whole file and write nothing, a damaged one raises an error.
        """
        contents: PackedContents = reader.read_contents()
        previous_kind: PartKind = PartKind.CONTENTS
        profile_count: int = 0
        file_names: set[str] = set()
        while part := reader.read_head():
            if previous_kind not in PREVIOUS_KINDS_BY_KIND[part.kind]:
                raise reader.sealed.generate_damage()

            previous_kind = part.kind
            if part.kind is PartKind.PROFILE:
                self._read_profile(reader=reader, part=part)
                profile_count += 1
            else:
                reader.skip(part)
            if part.kind in (PartKind.PROFILE, PartKind.RUN):
                file_names.clear()
            elif part.kind in (PartKind.FILE, PartKind.RUN_FILE):
                # Windows and macOS take 'Default/current' for the file 'Default/CURRENT'.
                file_name: str = part.name.casefold()
                if file_name in file_names:
                    raise reader.sealed.generate_damage()

                file_names.add(file_name)
            progress.show(reader.sealed.passed_share * 0.3)
        if profile_count != len(contents.titles):
            raise reader.sealed.generate_damage()

        return contents

    async def check_file(
        self,
        reader: PartReader,
        progress: TransferProgress,
    ) -> PackedContents:
        """
        Read a whole file before anything is written and return its first record.
        """
        return await progress.finish(
            asyncio.to_thread(
                self._check_parts,
                reader=reader,
                progress=progress,
            ),
        )

    def _check_browsers(self, contents: PackedContents):
        """
        Raise when this computer has no browser for a profile, or an older one.
        """
        setup: ChromeSetup = ChromeSetup(self.store.settings)
        for title in contents.titles:
            problem: str | None = setup.check_browser(title.browser)
            if problem:
                raise TransferError(f'{title.name}: {problem}')

            version_here: str = setup.find_browser_version(title.browser) or ''
            major_here: str = version_here.partition('.')[0]
            major_version: str = title.browser_version.partition('.')[0]
            is_known: bool = major_here.isdigit() and major_version.isdigit()
            # Chrome cannot read the IndexedDB of a newer Chrome and deletes it.
            if is_known and int(major_version) > int(major_here):
                raise NewerFileError(
                    NEWER_BROWSER_TEXT.format(
                        profile=title.name,
                        browser=BROWSER_SHORT_TITLE_BY_KIND[title.browser],
                        version=major_version,
                        version_here=major_here,
                    ),
                )

    def _generate_profile(self, profile: Profile) -> Profile:
        """
        Generate a moved profile with a free id and a free name.
        """
        profile_id: str = profile.profile_id
        is_taken: bool = (
            not SHORT_ID_PATTERN.fullmatch(profile_id)
            or profile_id in self.store.profile_by_id
            or (self.store.profiles_path / profile_id).exists()
        )
        if is_taken:
            profile_id = generate_short_id()
        name: str = profile.name.strip()[:200] or 'Profile'
        if self.store.find_profile(name):
            name = self.store.generate_name(base=name, first_index=2)

        return profile.model_copy(update={
            'profile_id': profile_id,
            'name': name,
            'proxy_id': None,
            'data_dir': None,
            'legacy': None,
            'throwaway': False,
        })

    def _take_files(
        self,
        reader: PartReader,
        folder: Path,
        progress: TransferProgress,
    ) -> tuple[list[tuple[str, bytes]], PackedPart | None]:
        """
        Write the files of a profile, return its extensions and the head of what follows it.
        """
        archives: list[tuple[str, bytes]] = []
        while part := reader.read_head():
            if part.kind in (PartKind.PROFILE, PartKind.RUN):
                return archives, part

            if part.kind is PartKind.EXTENSION:
                archives.append((part.name, reader.read_content(part)))
            else:
                reader.copy_to(part=part, folder=folder)
            progress.show(0.3 + reader.sealed.passed_share * 0.7)

        return archives, None

    def _take_extensions(
        self,
        profile: Profile,
        archives: list[tuple[str, bytes]],
    ) -> tuple[dict[str, object], list[str]]:
        """
        Add the extensions of a profile that the app does not have, return its fields for them.
        """
        names: list[str] = []
        problems: list[str] = []
        for title, archive in archives:
            try:
                package: ExtensionPackage = ExtensionReader().read_archive(
                    archive,
                )
                extension: Extension | None = self.catalog.find_twin(package)
                if not extension:
                    extension = self.catalog.install(
                        package=package,
                        is_shared=False,
                    )
                    self.catalog.change_record(
                        name=extension.name,
                        changes={'updates_itself': extension.is_from_store},
                    )
                names.append(extension.name)

            except EXTENSION_ERRORS as error:
                problems.append(f'The extension {title} is left out: {error}')
        if not profile.extensions:
            return {}, problems

        is_exact: bool = (
            profile.extension_names is not None
            and profile.extensions_left_out is None
        )
        if is_exact:
            return self.catalog.generate_changes(names), problems

        changes: dict[str, object] = self.catalog.generate_choice(
            names=set(names),
            profile=profile,
            extensions=self.catalog.list_extensions(),
        )

        return changes, problems

    async def _take_cookies(
        self,
        profile: Profile,
        cookies: list[SiteCookie],
    ) -> list[str]:
        """
        Give cookies to the browser of a new profile, return why some of them are not there.
        """
        living_cookies: list[SiteCookie] = [
            cookie
            for cookie in cookies
            if cookie.expires <= 0 or cookie.expires > time()
        ]
        if not living_cookies:
            return []

        saved: SavedCookies = await self.manager.cookie_jar.save(
            profile=profile,
            session=None,
            parsed=ParsedCookies(
                cookie_format=CookieFormat.JSON,
                cookies=living_cookies,
                skipped=[],
                item_by_key={
                    cookie.key: number
                    for number, cookie in enumerate(living_cookies, 1)
                },
            ),
            replace=False,
        )
        if not saved.skipped:
            return []

        domains: set[str] = {skipped.domain for skipped in saved.skipped}
        shown_domains: str = ', '.join(sorted(domains)[:5])

        return [
            f'The browser here does not take {len(saved.skipped)} of the cookies: {shown_domains}',
        ]

    async def _give_data(
        self,
        profile: Profile,
        packed: PackedProfile,
        folder: Path,
    ) -> list[str]:
        """
        Save the site settings and cookies of a new profile, return what is not there.
        """
        preferences: dict[str, JsonValue] = MovedFiles.narrow_preferences(
            packed.preferences,
        )
        # Without this file the first start of ABS writes {"block_external_extensions": true}.
        if preferences:
            self.store.write_atomic(
                path=folder / BROWSER_DIR / 'Default' / 'Preferences',
                text=json.dumps(preferences),
            )

        return await self._take_cookies(
            profile=profile,
            cookies=packed.cookies,
        )

    def _take_proxy(self, entry: ProxyEntry) -> str:
        """
        Save a proxy that is not here yet and return its id.
        """
        entry = entry.model_copy(update={'throwaway': False})
        id_by_id: dict[str, str] = self.store.take_proxies([entry])

        return id_by_id[entry.proxy_id]

    async def _take_profile(
        self,
        reader: PartReader,
        head: PackedPart,
        progress: TransferProgress,
    ) -> tuple[TransferredProfile, PackedPart | None]:
        """
        Save a profile of a file under a free name, return the head of the next one.
        """
        packed: PackedProfile = await finish(
            asyncio.to_thread(self._read_profile, reader=reader, part=head),
        )
        profile: Profile = self._generate_profile(packed.profile)
        notes: list[str] = []
        taken_name: str = ''
        if self.store.find_profile(packed.profile.name):
            taken_name = packed.profile.name
        if packed.identity:
            profile = MovedIdentity(self.store.settings).keep(
                profile=profile,
                identity=packed.identity,
            )
        else:
            notes.append('The profile shows sites this computer itself')
        folder: Path = self.store.determine_profile_path(profile)
        mark_file: BinaryIO = self.folders.create(folder)
        try:
            archives, next_head = await progress.finish(
                asyncio.to_thread(
                    self._take_files,
                    reader=reader,
                    folder=folder,
                    progress=progress,
                ),
            )
            notes += await self._give_data(
                profile=profile,
                packed=packed,
                folder=folder,
            )
            changes, problems = await finish(
                asyncio.to_thread(
                    self._take_extensions,
                    profile=profile,
                    archives=archives,
                ),
            )
            notes += problems
            if packed.proxy:
                changes['proxy_id'] = self._take_proxy(packed.proxy)
            profile = self.store.save_profile(
                profile.model_copy(update=changes),
            )

        except BaseException:
            await finish(
                asyncio.to_thread(
                    self.folders.drop,
                    folder=folder,
                    mark_file=mark_file,
                ),
            )
            raise

        self.folders.release(folder=folder, mark_file=mark_file)
        self.id_by_id[packed.profile.profile_id] = profile.profile_id
        transferred: TransferredProfile = TransferredProfile(
            name=profile.name,
            notes=notes,
            profile_id=profile.profile_id,
            taken_name=taken_name,
        )

        return transferred, next_head

    async def _take_next(
        self,
        reader: PartReader,
        head: PackedPart,
        progress: TransferProgress,
        transferred: list[TransferredProfile],
    ) -> tuple[TransferredProfile, PackedPart | None]:
        """
        Save the next profile, an error names those that are here already.
        """
        try:
            return await self._take_profile(
                reader=reader,
                head=head,
                progress=progress,
            )

        except LAUNCH_ERRORS as error:
            if not transferred:
                raise

            names: str = ', '.join(profile.name for profile in transferred)
            raise TransferError(
                f'The import stopped after {names}: {error}',
            ) from error

    def check_place(self, contents: PackedContents):
        """
        Raise when the profiles or the logins of a file have no place on this computer.
        """
        self._check_browsers(contents)
        if not contents.logins:
            return

        problem: str = self.manager.logins.vault.determine_state().problem
        if problem:
            raise TransferError(CLOSED_LOGINS_TEXT.format(problem=problem))

    async def take_profiles(
        self,
        reader: PartReader,
        head: PackedPart | None,
        contents: PackedContents,
        progress: TransferProgress,
    ) -> tuple[list[TransferredProfile], PackedPart | None]:
        """
        Add the profiles of a checked file with their logins, return the head of what follows them.
        """
        transferred: list[TransferredProfile] = []
        is_other_system: bool = contents.system not in ('', sys.platform)
        try:
            while head and head.kind is PartKind.PROFILE:
                profile, head = await self._take_next(
                    reader=reader,
                    head=head,
                    progress=progress,
                    transferred=transferred,
                )
                transferred.append(
                    profile._replace(is_from_other_system=is_other_system),
                )

        finally:
            if contents.logins and (transferred or not contents.titles):
                self.taken_logins = self.manager.logins.take(
                    logins=contents.logins,
                    id_by_id=self.id_by_id,
                )
        logger.info('Profiles imported with logins', count=len(transferred))

        return transferred, head

    async def take(
        self,
        path: Path,
        password: str,
        progress: TransferProgress,
    ) -> list[TransferredProfile]:
        """
        Add the profiles of a file to those of this computer, no old one is changed.
        """
        with self.manager.hold_job(), closing(SealedReader(path)) as sealed:
            await finish(asyncio.to_thread(self.folders.delete_cut))
            if self.read_format(sealed) != SEALED_FILE_FORMAT:
                raise SealedFileError(SETTINGS_FILE_TEXT)

            await finish(asyncio.to_thread(sealed.unlock, password))
            reader: PartReader = PartReader(sealed)
            contents: PackedContents = await self.check_file(
                reader=reader,
                progress=progress,
            )
            self.check_place(contents)
            reader.check_space(folder=self.store.data_path, size=sealed.size)
            sealed.rewind()
            reader.skip(reader.read_head())
            transferred, _ = await self.take_profiles(
                reader=reader,
                head=reader.read_head(),
                contents=contents,
                progress=progress,
            )

        return transferred
