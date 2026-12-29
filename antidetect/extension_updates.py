import asyncio
from datetime import timedelta
from pathlib import Path

from loguru import logger

from antidetect.constants import EXTENSION_VISIBLE_RIGHT
from antidetect.extension_files import (
    ExtensionFormatError,
    ExtensionManifest,
    ExtensionPackage,
    ExtensionReader,
)
from antidetect.extension_rights import ExtensionRights
from antidetect.extensions import ExtensionCatalog, ExtensionInUseError
from antidetect.store import Store
from antidetect.structures import (
    Extension,
    ExtensionRecord,
    Profile,
    StoreVersion,
    utc_now,
)
from antidetect.web_store import WebStore


class ExtensionUpdater:
    """
    New versions of the extensions that the Chrome Web Store has given.
    """

    def __init__(self, store: Store):
        self.store: Store = store
        self.catalog: ExtensionCatalog = ExtensionCatalog(store)
        self.web_store: WebStore = WebStore()
        self.check_interval: timedelta = timedelta(days=1)

    def list_updatable(self) -> list[Extension]:
        """
        Return the extensions that the store may have a new version of.
        """
        return [
            extension
            for extension in self.catalog.list_extensions()
            if extension.is_from_store and not extension.path.is_symlink()
        ]

    def is_due(self) -> bool:
        """
        Check if the store has not been asked about an extension for a day.
        """
        return any(
            not record.checked_at
            or utc_now() - record.checked_at >= self.check_interval
            for record in (
                self.catalog.find_record(extension.name)
                for extension in self.list_updatable()
            )
        )

    @staticmethod
    def is_newer(version: str, extension: Extension) -> bool:
        """
        Check if a version is newer than the one of the app.
        """
        return (
            ExtensionManifest.parse_version(version)
            > ExtensionManifest.parse_version(extension.version)
        )

    def _list_rights_to_ask(
        self,
        extension: Extension,
        package: ExtensionPackage,
    ) -> list[str]:
        """
        Return what a new version may do and the old one may not, nothing once it is allowed.
        """
        new: Extension = package.manifest.generate_extension(
            path=extension.path,
            is_shared=extension.is_shared,
        )
        rights: list[str] = ExtensionRights().list_new(old=extension, new=new)
        is_in_many: bool = len(self.catalog.list_users(extension)) > 1
        if new.is_visible and not extension.is_visible and is_in_many:
            rights.append(EXTENSION_VISIBLE_RIGHT)
        allowed_rights: list[str] = (
            self.catalog.find_record(extension.name).allowed_rights
        )

        return [] if set(rights) <= set(allowed_rights) else rights

    async def download(self, extension: Extension):
        """
        Download a new version and note what it may do and the old one may not.
        """
        content: bytes = await self.web_store.fetch(extension.extension_id)
        package: ExtensionPackage = await asyncio.to_thread(
            ExtensionReader().read_archive,
            content,
        )
        version: str = package.manifest.fields['version']
        if not self.is_newer(version=version, extension=extension):
            return

        path: Path = self.catalog.determine_update_file(extension)
        path.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(path.write_bytes, content)
        self.catalog.change_record(
            name=extension.name,
            changes={
                'new_version': version,
                'new_rights': self._list_rights_to_ask(
                    extension=extension,
                    package=package,
                ),
            },
        )

    async def _take_answer(self, extension: Extension, found: StoreVersion):
        """
        Note what the store has said about an extension and download a new version of it.
        """
        record: ExtensionRecord = self.catalog.find_record(extension.name)
        is_new: bool = (
            self.is_newer(version=found.version, extension=extension)
            and found.version != record.refused_version
        )
        changes: dict[str, object] = {
            'checked_at': utc_now(),
            'is_gone': found.is_gone,
        }
        if not is_new:
            changes |= {
                'new_version': '',
                'new_rights': [],
                'allowed_rights': [],
            }
        elif not record.updates_itself:
            changes['new_version'] = found.version
        self.catalog.change_record(name=extension.name, changes=changes)
        is_known: bool = (
            found.version == record.new_version
            and self.catalog.determine_update_file(extension).exists()
        )
        if is_new and record.updates_itself and not is_known:
            await self.download(extension)

    async def check(self):
        """
        Ask the store for new versions and download those that install themselves.
        """
        extensions: list[Extension] = await asyncio.to_thread(
            self.list_updatable,
        )
        version_by_id: dict[str, str] = {
            extension.extension_id: extension.version
            for extension in extensions
        }
        found_by_id: dict[str, StoreVersion] = (
            await self.web_store.find_versions(version_by_id)
        )
        for extension in extensions:
            try:
                await self._take_answer(
                    extension=extension,
                    found=found_by_id.get(
                        extension.extension_id,
                        StoreVersion(),
                    ),
                )

            except (ExtensionFormatError, OSError) as error:
                logger.warning(
                    'New version of an extension not downloaded',
                    extension=extension.title,
                    error=str(error),
                )
                continue

    def _install(self, extension: Extension) -> bool:
        """
        Install the downloaded version of an extension, False when it has to wait.
        """
        path: Path = self.catalog.determine_update_file(extension)
        record: ExtensionRecord = self.catalog.find_record(extension.name)
        if record.new_rights or not path.exists():
            return False

        try:
            content: bytes = path.read_bytes()
            self.web_store.check_id(
                content=content,
                extension_id=extension.extension_id,
            )
            package: ExtensionPackage = ExtensionReader().read_archive(content)
            version: str = package.manifest.fields['version']
            new_rights: list[str] = self._list_rights_to_ask(
                extension=extension,
                package=package,
            )
            if new_rights and self.is_newer(
                version=version,
                extension=extension,
            ):
                self.catalog.change_record(
                    name=extension.name,
                    changes={'new_version': version, 'new_rights': new_rights},
                )
                return False

            is_installed: bool = self.catalog.update(
                package=package,
                old=extension,
            )

        except ExtensionInUseError:
            return False

        except (ExtensionFormatError, OSError) as error:
            logger.warning(
                'New version of an extension not installed',
                extension=extension.title,
                error=str(error),
            )
            is_installed = False

        path.unlink(missing_ok=True)

        return is_installed

    def install_ready(self, profile: Profile | None = None) -> bool:
        """
        Install the downloaded versions that no open profile holds, those of a profile at its start.
        """
        is_changed: bool = False
        for extension in self.list_updatable():
            is_wanted: bool = not profile or self.catalog.is_loaded(
                extension=extension,
                profile=profile,
            )
            if is_wanted and self._install(extension):
                is_changed = True

        return is_changed

    async def update(self, extension: Extension):
        """
        Update an extension now, a version that wants new rights waits for the person.
        """
        await self.download(extension)
        await asyncio.to_thread(self._install, extension)

    async def accept(self, extension: Extension, rights: list[str]):
        """
        Install a new version with the rights that the person has seen, ask again for others.
        """
        self.catalog.change_record(
            name=extension.name,
            changes={'new_rights': [], 'allowed_rights': rights},
        )
        await asyncio.to_thread(self._install, extension)

    def refuse(self, extension: Extension, version: str):
        """
        Stay with the version of the app until the store has another one.
        """
        self.catalog.determine_update_file(extension).unlink(missing_ok=True)
        self.catalog.change_record(
            name=extension.name,
            changes={
                'refused_version': version,
                'new_version': '',
                'new_rights': [],
                'allowed_rights': [],
            },
        )

    def settle(self, paths: list[str], opened_paths: list[str]) -> bool:
        """
        Keep the updates that a browser has opened, put the old version back in place of the others.
        """
        is_changed: bool = False
        for extension in self.catalog.list_extensions():
            path: str = str(extension.path.resolve())
            has_previous: bool = (
                self.catalog.determine_previous_path(extension).exists()
            )
            if path not in paths or not has_previous:
                continue

            if path in opened_paths:
                self.catalog.forget_previous(extension)
                continue

            self.catalog.return_previous(extension)
            self.refuse(extension=extension, version=extension.version)
            logger.warning(
                'New version of an extension did not open, the old one is back',
                extension=extension.title,
                version=extension.version,
            )
            is_changed = True

        return is_changed
