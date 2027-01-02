import asyncio
import json
import sqlite3
import sys
from collections.abc import Collection
from contextlib import closing
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_STORED, ZipFile

from loguru import logger
from pydantic import JsonValue

from antidetect.browser import ChromeProcess
from antidetect.constants import (
    DEVTOOLS_EXTENSION_FLAG,
    OPEN_ELSEWHERE_TEXT,
    OPEN_PROFILE_EXPORT_TEXT,
    PASSWORD_COUNT_QUERY,
    PASSWORDS_FILE,
    PERSON_EXTENSION_LOCATIONS,
    SEALED_FILE_FORMAT,
    THROWAWAY_EXPORT_TEXT,
)
from antidetect.cookie_jar import UnreadableCookiesError
from antidetect.extension_files import (
    ExtensionFormatError,
    ExtensionPackage,
    ExtensionReader,
)
from antidetect.extensions import ExtensionCatalog
from antidetect.import_folders import ImportFolders
from antidetect.launcher import LAUNCH_ERRORS
from antidetect.leftovers import finish
from antidetect.login_vault import LoginVaultError
from antidetect.manager import (
    ProfileAlreadyRunningError,
    ProfileManager,
    ProfileOpenElsewhereError,
    ProfileOpenError,
)
from antidetect.own_ip import OwnIpGuard
from antidetect.profile_parts import (
    MovedFiles,
    PartReader,
    PartWriter,
    TransferError,
    TransferProgress,
)
from antidetect.sealed_file import SealedFileError
from antidetect.shown_identity import MovedIdentity
from antidetect.store import ProfileNotFoundError, Store
from antidetect.structures import (
    GeoInfo,
    PackedContents,
    PackedProfile,
    PackedTitle,
    PartKind,
    Profile,
    ProfileCookies,
    ProxyEntry,
    SiteLogin,
    TransferredProfile,
)

TRANSFER_ERRORS: tuple[type[Exception], ...] = (
    *LAUNCH_ERRORS,
    ProfileAlreadyRunningError,
    ProfileNotFoundError,
    SealedFileError,
    LoginVaultError,
    TransferError,
    UnreadableCookiesError,
)


class ProfileExport:
    """
    New file with closed profiles and their logins, under a password.
    """

    def __init__(self, manager: ProfileManager):
        self.manager: ProfileManager = manager
        self.store: Store = manager.store
        self.catalog: ExtensionCatalog = ExtensionCatalog(self.store)
        self.files: MovedFiles = MovedFiles()
        self.password_length: int = 8

    def check_password(self, password: str):
        """
        Raise for the password of a new file that is easy to guess.
        """
        if len(password) < self.password_length:
            raise TransferError(
                f'Take a password of {self.password_length} characters or more.',
            )

    @staticmethod
    def _count_passwords(browser_path: Path) -> int:
        """
        Count the passwords that a person has saved in the browser of a profile.
        """
        path: Path = (browser_path / PASSWORDS_FILE).resolve()
        try:
            with closing(
                sqlite3.connect(f'{path.as_uri()}?mode=ro', uri=True),
            ) as connection:
                return connection.execute(PASSWORD_COUNT_QUERY).fetchone()[0]

        except sqlite3.Error:
            return 0

    @staticmethod
    def _read_preferences(
        browser_path: Path,
        file_name: str,
    ) -> dict[str, JsonValue]:
        """
        Read a settings file of Chrome, a broken one is empty as for Chrome.
        """
        try:
            preferences: JsonValue = json.loads(
                (browser_path / 'Default' / file_name).read_text(encoding='utf-8'),
            )

        except (OSError, ValueError):
            return {}

        return preferences if isinstance(preferences, dict) else {}

    def _list_person_extensions(self, browser_path: Path) -> list[Path]:
        """
        Return the folders of the extensions that a person has added inside the browser.
        """
        folders: list[Path] = []
        # Chrome on Linux keeps them in Preferences, on macOS and Windows in the signed file.
        for file_name in ('Preferences', 'Secure Preferences'):
            preferences: dict[str, JsonValue] = self._read_preferences(
                browser_path=browser_path,
                file_name=file_name,
            )
            extension_preferences: JsonValue = preferences.get('extensions', {})
            # {"location": 1, "path": "abcd.../1.2.3_0", "creation_flags": 9, ...} by id.
            for record in extension_preferences.get('settings', {}).values():
                is_person: bool = (
                    record.get('location') in PERSON_EXTENSION_LOCATIONS
                    and not record.get('creation_flags', 0) & DEVTOOLS_EXTENSION_FLAG
                    and not record.get('was_installed_by_default')
                    and not record.get('disable_reasons')
                )
                if is_person and record.get('path'):
                    folder: Path = browser_path / 'Default' / 'Extensions' / record['path']
                    folders.append(folder)

        return folders

    def _list_extension_folders(
        self,
        profile: Profile,
        browser_path: Path,
    ) -> list[Path]:
        """
        Return the folders of the extensions that a profile loads.
        """
        return [
            *(
                extension.path
                for extension in self.catalog.list_extensions()
                if self.catalog.is_loaded(extension=extension, profile=profile)
            ),
            *self._list_person_extensions(browser_path),
        ]

    @staticmethod
    def _pack_extension(folder: Path) -> tuple[str, bytes]:
        """
        Return the title and the archive of an extension.
        """
        package: ExtensionPackage = ExtensionReader().read_folder(folder)
        title: str = package.manifest.find_title() or folder.name
        if not package.key:
            raise ExtensionFormatError(
                f'{title} has no key, and its data stays here: add it there by hand.',
            )

        content: BytesIO = BytesIO()
        with ZipFile(content, mode='w', compression=ZIP_STORED) as archive:
            for name in sorted(package.list_names()):
                archive.writestr(name, package.read_file(name))

        return title, content.getvalue()

    def _pack_profile(
        self,
        profile: Profile,
        cookies: ProfileCookies,
    ) -> PackedProfile:
        """
        Gather the fields and cookies of a profile.
        """
        browser_path: Path = self.store.determine_browser_path(profile)
        known_geo: GeoInfo | None = OwnIpGuard(self.store).find_known_geo(
            profile,
        )
        proxy: ProxyEntry | None = self.store.proxy_by_id.get(profile.proxy_id)
        is_proxy_gone: bool = bool(profile.proxy_id) and not proxy
        if proxy:
            # The address of a subscription gives all the servers of a person, not the one in use.
            proxy = proxy.model_copy(update={'subscription_url': None})

        moved_identity: MovedIdentity = MovedIdentity(self.store.settings)

        return PackedProfile(
            profile=profile.model_copy(
                update={
                    'data_dir': None,
                    'legacy': None,
                    'needs_proxy': profile.needs_proxy or bool(known_geo) or is_proxy_gone,
                },
            ),
            identity=moved_identity.find_identity(profile),
            proxy=proxy,
            cookies=cookies.cookies,
            preferences=self.files.narrow_preferences(
                self._read_preferences(
                    browser_path=browser_path,
                    file_name='Preferences',
                ),
            ),
        )

    def _describe_export(
        self,
        profile: Profile,
        packed: PackedProfile,
        cookies: ProfileCookies,
    ) -> list[str]:
        """
        Return what of a profile stays on this computer.
        """
        notes: list[str] = []
        if profile.proxy_id and not packed.proxy:
            notes.append('Its proxy was deleted, so it goes without one')
        if cookies.unreadable_count:
            notes.append(
                self.manager.cookie_jar.describe_unreadable(
                    profile=profile,
                    count=cookies.unreadable_count,
                ),
            )
        if cookies.bound_sites:
            sites: str = ', '.join(cookies.bound_sites)
            notes.append(
                f'These sites tie the login to this computer, sign in there again: {sites}',
            )
        password_count: int = self._count_passwords(
            self.store.determine_browser_path(profile),
        )
        if password_count:
            notes.append(
                f'Passwords saved in the browser itself stay here: {password_count}. Export them '
                'on its page chrome://password-manager/settings',
            )
        if not packed.identity:
            notes.append(
                'The profile shows sites this computer itself, there they see the other computer',
            )

        return notes

    def _write_profile(
        self,
        writer: PartWriter,
        profile: Profile,
        cookies: ProfileCookies,
        progress: TransferProgress,
        total_size: int,
    ) -> TransferredProfile:
        """
        Write a closed profile into a file.
        """
        browser_path: Path = self.store.determine_browser_path(profile)
        packed: PackedProfile = self._pack_profile(
            profile=profile,
            cookies=cookies,
        )
        notes: list[str] = self._describe_export(
            profile=profile,
            packed=packed,
            cookies=cookies,
        )
        writer.write_model(kind=PartKind.PROFILE, model=packed)
        extension_folders: list[Path] = self._list_extension_folders(
            profile=profile,
            browser_path=browser_path,
        )
        for folder in extension_folders:
            try:
                title, archive = self._pack_extension(folder)

            except (ExtensionFormatError, OSError) as error:
                notes.append(f'An extension is left out: {error}')
                continue

            writer.write_content(
                kind=PartKind.EXTENSION,
                content=archive,
                name=title,
            )
        path_by_name: dict[str, Path] = self.files.list_paths(
            profile_path=self.store.determine_profile_path(profile),
            browser_path=browser_path,
        )
        for name, path in path_by_name.items():
            writer.write_file(name=name, path=path)
            progress.show(writer.written_size / total_size)
        if ChromeProcess(browser_path).is_running():
            raise ProfileOpenElsewhereError(
                OPEN_ELSEWHERE_TEXT.format(profile=profile.name),
            )

        return TransferredProfile(
            name=profile.name,
            notes=notes,
            profile_id=profile.profile_id,
        )

    async def _export_profile(
        self,
        profile_id: str,
        writer: PartWriter,
        progress: TransferProgress,
        total_size: int,
    ) -> TransferredProfile:
        """
        Read the cookies of a closed profile with its own browser and write it into a file.
        """
        async with self.manager.hold_closed(profile_id) as profile:
            cookies: ProfileCookies = await self.manager.cookie_jar.read(
                profile=profile,
                session=None,
            )

            return await progress.finish(
                asyncio.to_thread(
                    self._write_profile,
                    writer=writer,
                    profile=profile,
                    cookies=cookies,
                    progress=progress,
                    total_size=total_size,
                ),
            )

    async def write_profiles(
        self,
        profile_ids: list[str],
        writer: PartWriter,
        progress: TransferProgress,
        total_size: int,
    ) -> list[TransferredProfile]:
        """
        Write closed profiles into a file.
        """
        transferred: list[TransferredProfile] = [
            await self._export_profile(
                profile_id=profile_id,
                writer=writer,
                progress=progress,
                total_size=total_size or 1,
            )
            for profile_id in profile_ids
        ]
        logger.info('Profiles exported with logins', count=len(transferred))

        return transferred

    def _count_bytes(self, profiles: list[Profile]) -> int:
        """
        Return the size of the files of profiles.
        """
        return sum(
            path.stat().st_size
            for profile in profiles
            for path in self.files.list_paths(
                profile_path=self.store.determine_profile_path(profile),
                browser_path=self.store.determine_browser_path(profile),
            ).values()
        )

    async def measure(self, profiles: list[Profile]) -> int:
        """
        Return the size of the files of profiles, without what a killed import has left.
        """
        await finish(asyncio.to_thread(ImportFolders(self.store).delete_cut))

        return await asyncio.to_thread(self._count_bytes, profiles)

    def list_closed(self, profile_ids: list[str]) -> list[Profile]:
        """
        Return profiles that can go into a file, an open or a vanishing one raises an error.
        """
        profiles: list[Profile] = [
            self.store.get_profile(profile_id)
            for profile_id in profile_ids
        ]
        for profile in profiles:
            if profile.throwaway:
                raise TransferError(
                    THROWAWAY_EXPORT_TEXT.format(profile=profile.name),
                )

            if self.manager.is_open(profile.profile_id):
                raise ProfileOpenError(
                    OPEN_PROFILE_EXPORT_TEXT.format(profile=profile.name),
                )

        return profiles

    def list_logins(
        self,
        profile_ids: Collection[str],
        takes_all: bool,
    ) -> list[SiteLogin]:
        """
        Return the accounts of the page Logins that go with profiles, their own ones or all.
        """
        if takes_all:
            return self.manager.logins.list_logins()

        return self.manager.logins.list_used(profile_ids)

    def generate_contents(
        self,
        profiles: list[Profile],
        logins: list[SiteLogin],
    ) -> PackedContents:
        """
        Generate the first record of a file, an import checks it before it writes anything.
        """
        titles: list[PackedTitle] = []
        for profile in profiles:
            browser_path: Path = self.store.determine_browser_path(profile)
            browser_version: str = ''
            if self.store.is_browser_started(browser_path):
                version_path: Path = browser_path / 'Last Version'
                browser_version = version_path.read_text(encoding='utf-8')
            titles.append(
                PackedTitle(
                    name=profile.name,
                    browser=profile.browser,
                    browser_version=browser_version.strip(),
                ),
            )

        return PackedContents(titles=titles, system=sys.platform, logins=logins)

    async def export(
        self,
        profile_ids: list[str],
        path: Path,
        password: str,
        progress: TransferProgress,
        takes_all_logins: bool = False,
    ) -> list[TransferredProfile]:
        """
        Write closed profiles with their logins into a new file.
        """
        self.check_password(password)
        profiles: list[Profile] = self.list_closed(profile_ids)
        logins: list[SiteLogin] = self.list_logins(
            profile_ids=profile_ids,
            takes_all=takes_all_logins,
        )
        total_size: int = await self.measure(profiles)
        PartReader.check_space(folder=path.parent, size=total_size)
        async with PartWriter.create(
            path=path,
            password=password,
            format_number=SEALED_FILE_FORMAT,
        ) as writer:
            writer.write_model(
                kind=PartKind.CONTENTS,
                model=self.generate_contents(
                    profiles=profiles,
                    logins=logins,
                ),
            )

            return await self.write_profiles(
                profile_ids=profile_ids,
                writer=writer,
                progress=progress,
                total_size=total_size,
            )
