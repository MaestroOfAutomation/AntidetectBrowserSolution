import json
import re
import secrets
import shutil
import sys
import time
from functools import partial
from pathlib import Path

from loguru import logger
from pydantic import JsonValue

from antidetect.browser import ChromeProcess
from antidetect.constants import (
    EXTENSION_IN_USE_TEXT,
    EXTENSION_UPDATES_DIR,
    MANIFEST_FILE,
    MISSING_EXTENSION_TEXT,
    NEW_EXTENSION_PREFIX,
    PREVIOUS_EXTENSION_PREFIX,
)
from antidetect.extension_files import (
    ExtensionFormatError,
    ExtensionManifest,
    ExtensionPackage,
    ExtensionReader,
)
from antidetect.store import Store
from antidetect.structures import (
    Extension,
    ExtensionPlace,
    ExtensionRecord,
    Profile,
)


class ExtensionNotFoundError(ValueError):
    """
    Name of an extension that the app does not have.
    """


class ExtensionInUseError(RuntimeError):
    """
    Extension that an open profile uses.
    """


class ExtensionCatalog:
    """
    Library of the unpacked extensions that profiles share.
    """

    def __init__(self, store: Store):
        self.store: Store = store

    @staticmethod
    def _rename_folder(path: Path, new_path: Path):
        """
        Rename a folder, on Windows wait until its files are free.
        """
        # Windows answers 'Access is denied' while a virus scanner reads the new files.
        for _ in range(20 if sys.platform == 'win32' else 0):
            try:
                path.rename(new_path)
                return

            except PermissionError:
                time.sleep(0.05)

        path.rename(new_path)

    @staticmethod
    def _delete_folder(path: Path):
        """
        Delete a folder, of a link only the link.
        """
        if path.is_symlink():
            path.unlink()
        else:
            shutil.rmtree(path)

    def find_record(self, name: str) -> ExtensionRecord:
        """
        Return what the app keeps about an extension, an empty record for a new one.
        """
        return self.store.read_extension_records().get(name, ExtensionRecord())

    def _change_record(self, name: str, changes: dict[str, object]):
        """
        Change what the app keeps about an extension, under the lock of the extensions.
        """
        record_by_name: dict[str, ExtensionRecord] = (
            self.store.load_extension_records()
        )
        record_by_name[name] = record_by_name.get(
            name,
            ExtensionRecord(),
        ).model_copy(update=changes)
        self.store.save_extension_records(record_by_name)

    def _forget_record(self, name: str):
        """
        Drop what the app keeps about an extension that is gone.
        """
        record_by_name: dict[str, ExtensionRecord] = (
            self.store.load_extension_records()
        )
        if record_by_name.pop(name, None):
            self.store.save_extension_records(record_by_name)

    def change_record(self, name: str, changes: dict[str, object]):
        """
        Change what the app keeps about an extension.
        """
        with self.store.lock_extensions():
            self._change_record(name=name, changes=changes)

    def _describe(self, path: Path) -> Extension:
        """
        Describe the extension in a folder, a broken one with what is wrong with it.
        """
        name: str = ExtensionManifest.generate_name(path)
        record: ExtensionRecord = self.find_record(name)
        is_shared: bool = path.parent == self.store.extensions_path
        if record.every_profile is not None:
            is_shared = record.every_profile
        try:
            manifest: ExtensionManifest = ExtensionManifest(
                partial(ExtensionReader.read_file, path),
            )

        except (ExtensionFormatError, OSError) as error:
            return Extension(
                name=name,
                title=name,
                extension_id='',
                path=path,
                is_shared=is_shared,
                problem=str(error),
                tags=tuple(record.tags),
            )

        return manifest.generate_extension(
            path=path,
            is_shared=is_shared,
        )._replace(tags=tuple(record.tags))

    def list_extensions(self) -> list[Extension]:
        """
        Return the extensions that the app has, sorted by title.
        """
        extensions: list[Extension] = [
            self._describe(path)
            for path in self.store.list_extension_folders()
        ]

        return sorted(
            extensions,
            key=lambda extension: (extension.title.lower(), extension.name),
        )

    @staticmethod
    def generate_changes(names: list[str] | None) -> dict[str, object]:
        """
        Generate the fields of a profile that loads these extensions, None loads the shared ones.
        """
        # Workaround: 3.0.1 drops 'extension_names', only the switch keeps extensions out of it.
        return {
            'extension_names': None if names is None else sorted(set(names)),
            'extensions': names is None or bool(names),
            'extensions_left_out': None,
        }

    def choose(self, names: list[str] | None) -> dict[str, object]:
        """
        Generate the fields of a profile that loads these extensions, refuse an unknown name.
        """
        known_names: list[str] = [
            ExtensionManifest.generate_name(path)
            for path in self.store.list_extension_folders()
        ]
        for name in names or []:
            if name not in known_names:
                raise ExtensionNotFoundError(
                    MISSING_EXTENSION_TEXT.format(
                        name=name,
                        known_names=', '.join(known_names) or 'none yet',
                    ),
                )

        return self.generate_changes(names)

    @staticmethod
    def is_own(extension: Extension, profile: Profile) -> bool:
        """
        Check if an extension loads in a profile without a choice of the person.
        """
        return extension.is_shared or not (
            set(extension.tags).isdisjoint(profile.tags)
        )

    def is_loaded(self, extension: Extension, profile: Profile) -> bool:
        """
        Check if a profile loads an extension at its start.
        """
        if not profile.extensions:
            return False

        is_own: bool = self.is_own(extension=extension, profile=profile)
        if profile.extension_names is None:
            return is_own

        if extension.name in profile.extension_names:
            return True

        return (
            is_own
            and profile.extensions_left_out is not None
            and extension.name not in profile.extensions_left_out
        )

    def list_names(
        self,
        profile: Profile,
        extensions: list[Extension],
    ) -> set[str]:
        """
        Return the names of the extensions that a profile loads, with those whose folder is gone.
        """
        known_names: set[str] = {extension.name for extension in extensions}
        names: set[str] = {
            extension.name
            for extension in extensions
            if self.is_loaded(extension=extension, profile=profile)
        }
        if profile.extensions:
            names |= set(profile.extension_names or []) - known_names

        return names

    def generate_choice(
        self,
        names: set[str],
        profile: Profile,
        extensions: list[Extension],
    ) -> dict[str, object]:
        """
        Generate the fields of a profile that loads these extensions and takes later ones too.
        """
        own_names: set[str] = {
            extension.name
            for extension in extensions
            if self.is_own(extension=extension, profile=profile)
        }
        if names == own_names:
            return self.generate_changes(None)

        names_of_tags: set[str] = {
            extension.name
            for extension in extensions
            if extension.name in own_names and not extension.is_shared
        }

        return {
            'extension_names': sorted(names - names_of_tags),
            'extensions': bool(names),
            'extensions_left_out': sorted(own_names - names),
        }

    def generate_rest(
        self,
        profile: Profile,
        lost_names: set[str],
    ) -> dict[str, object]:
        """
        Generate the fields of a profile whose choice has extensions that are gone.
        """
        names: list[str] = [
            name
            for name in profile.extension_names or []
            if name not in lost_names
        ]
        if not profile.extensions:
            return {'extension_names': names}

        if profile.extensions_left_out is None:
            return self.generate_changes(names)

        extensions: list[Extension] = self.list_extensions()

        return self.generate_choice(
            names=self.list_names(
                profile=profile,
                extensions=extensions,
            ) - lost_names,
            profile=profile,
            extensions=extensions,
        )

    def list_users(self, extension: Extension) -> list[Profile]:
        """
        Return the profiles that load an extension.
        """
        return [
            profile
            for profile in self.store.list_profiles()
            if self.is_loaded(extension=extension, profile=profile)
        ]

    def list_open_names(self, extension: Extension) -> list[str]:
        """
        Return the names of the profiles that have an extension open in a browser.
        """
        return [
            profile.name
            for profile in self.list_users(extension)
            if ChromeProcess(
                self.store.determine_browser_path(profile),
            ).is_running()
        ]

    def check_closed(self, extension: Extension):
        """
        Raise while a browser has a profile with an extension open.
        """
        open_names: list[str] = self.list_open_names(extension)
        if open_names:
            raise ExtensionInUseError(
                EXTENSION_IN_USE_TEXT.format(
                    names=', '.join(open_names),
                    title=extension.title,
                ),
            )

    def find_twin(self, package: ExtensionPackage) -> Extension | None:
        """
        Find the version of an extension that the app has already.
        """
        title: str = package.manifest.find_title()
        for extension in self.list_extensions():
            # Chrome takes the id from the target of a link, a copy in its place loses the id.
            if extension.problem or extension.path.is_symlink():
                continue

            is_twin: bool = bool(title) and extension.title == title
            if package.key:
                package_id: str = ExtensionManifest.generate_id(package.key)
                is_twin = extension.extension_id == package_id
            if is_twin:
                return extension

        return None

    @staticmethod
    def is_same(package: ExtensionPackage, extension: Extension) -> bool:
        """
        Check if an extension of the app has the files of a package already.
        """
        try:
            return package.is_same(
                ExtensionReader().read_folder(extension.path),
            )

        except (ExtensionFormatError, OSError):
            # Another process replaces the folder now: "No such file or directory: 'wallet/a.js'".
            return False

    def _generate_name(self, title: str) -> str:
        """
        Generate the name of a new folder: 'Sample Wallet' -> 'sample-wallet', 'sample-wallet-2'.
        """
        slug: str = re.sub(r'[^a-z0-9]+', '-', title.lower())[:40].strip('-')
        name: str = slug or 'extension'
        folders: tuple[Path, ...] = (
            self.store.extensions_path,
            self.store.picked_extensions_path,
        )
        number: int = 2
        while any((folder / name).exists() for folder in folders):
            name = f'{slug or "extension"}-{number}'
            number += 1

        return name

    def add(self, package: ExtensionPackage, is_shared: bool) -> Extension:
        """
        Copy an extension into the app, for every profile or for those that choose it.
        """
        folder: Path = self.store.picked_extensions_path
        if is_shared:
            folder = self.store.extensions_path
        path: Path = folder / self._generate_name(package.manifest.find_title())
        new_path: Path = folder / f'{NEW_EXTENSION_PREFIX}{secrets.token_hex(4)}'
        try:
            package.write_to(
                folder=new_path,
                # Chrome takes any bytes for a key, and without one the id follows the folder.
                key=package.key or secrets.token_bytes(294),
            )
            self._rename_folder(path=new_path, new_path=path)

        finally:
            shutil.rmtree(new_path, ignore_errors=True)

        self._forget_record(path.name)

        return self._describe(path)

    def determine_update_file(self, extension: Extension) -> Path:
        """
        Return where the file of a new version waits for its installation.
        """
        folder: Path = self.store.data_path / EXTENSION_UPDATES_DIR

        return folder / f'{extension.name}.crx'

    @staticmethod
    def determine_previous_path(extension: Extension) -> Path:
        """
        Return where the version before an update waits until the new one has opened.
        """
        return extension.path.with_name(
            f'{PREVIOUS_EXTENSION_PREFIX}{extension.path.name}',
        )

    def replace(
        self,
        package: ExtensionPackage,
        old: Extension,
        keeps_old: bool = False,
    ) -> Extension:
        """
        Put a new version in place of an extension, its id and its data in the profiles stay.
        """
        if self.is_same(package=package, extension=old):
            return old

        self.check_closed(old)
        old_manifest: ExtensionManifest = ExtensionManifest(
            partial(ExtensionReader.read_file, old.path),
        )
        new_path: Path = old.path.with_name(f'{NEW_EXTENSION_PREFIX}{secrets.token_hex(4)}')
        old_path: Path = new_path.with_name(f'{new_path.name}-old')
        previous_path: Path = self.determine_previous_path(old)
        if keeps_old and not previous_path.exists():
            old_path = previous_path
        try:
            package.write_to(folder=new_path, key=old_manifest.key)
            self._rename_folder(path=old.path, new_path=old_path)
            try:
                self._rename_folder(path=new_path, new_path=old.path)

            except OSError:
                self._rename_folder(path=old_path, new_path=old.path)
                raise

        finally:
            shutil.rmtree(new_path, ignore_errors=True)

        # Trap: until now the old folder had the only copy of the key that Chrome finds the data by.
        if old_path != previous_path:
            shutil.rmtree(old_path, ignore_errors=True)

        return self._describe(old.path)

    def update(self, package: ExtensionPackage, old: Extension) -> bool:
        """
        Install a newer version of an extension and keep the old one until the new one has opened.
        """
        with self.store.lock_extensions():
            current: Extension = self._describe(old.path)
            new_version: tuple[int, ...] = ExtensionManifest.parse_version(
                package.manifest.fields['version'],
            )
            if new_version <= ExtensionManifest.parse_version(current.version):
                return False

            self.replace(package=package, old=current, keeps_old=True)
            self._change_record(
                name=old.name,
                changes={
                    'new_version': '',
                    'new_rights': [],
                    'allowed_rights': [],
                },
            )

        return True

    def return_previous(self, extension: Extension):
        """
        Put the version before an update back.
        """
        new_path: Path = extension.path.with_name(
            f'{NEW_EXTENSION_PREFIX}{secrets.token_hex(4)}',
        )
        with self.store.lock_extensions():
            self._rename_folder(path=extension.path, new_path=new_path)
            self._rename_folder(
                path=self.determine_previous_path(extension),
                new_path=extension.path,
            )
        shutil.rmtree(new_path, ignore_errors=True)

    def return_lost(self):
        """
        Put back the old versions of the updates that a power cut has stopped halfway.
        """
        with self.store.lock_extensions():
            for folder in (
                self.store.extensions_path,
                self.store.picked_extensions_path,
            ):
                for previous_path in folder.glob(f'{PREVIOUS_EXTENSION_PREFIX}*'):
                    name: str = previous_path.name.removeprefix(
                        PREVIOUS_EXTENSION_PREFIX,
                    )
                    if not (folder / name).exists():
                        self._rename_folder(
                            path=previous_path,
                            new_path=folder / name,
                        )

    def _renew_worker(self, extension: Extension):
        """
        Add the loader of the service worker to an extension that has none.
        """
        package: ExtensionPackage = ExtensionReader().read_folder(
            extension.path,
        )
        # Trap: a folder that a person has put there has no 'key', its files stay as they are.
        if package.has_loader or not package.key:
            return

        if self.list_open_names(extension):
            return

        fields: dict[str, JsonValue] = package.write_loader(extension.path)
        if fields != package.manifest.fields:
            self.store.write_atomic(
                path=extension.path / MANIFEST_FILE,
                text=json.dumps(fields, ensure_ascii=False, indent=2),
            )

    def renew_workers(self, profile: Profile):
        """
        Make a browser read the service workers that older versions of the app have replaced.
        """
        for extension in self.list_extensions():
            if extension.problem or extension.path.is_symlink():
                continue

            if not self.is_loaded(extension=extension, profile=profile):
                continue

            try:
                with self.store.lock_extensions():
                    self._renew_worker(extension)

            except (ExtensionFormatError, OSError) as error:
                logger.warning(
                    'Service worker not renewed',
                    extension=extension.name,
                    error=str(error),
                )

    def forget_previous(self, extension: Extension):
        """
        Delete the version before an update once the new one has opened.
        """
        previous_path: Path = self.determine_previous_path(extension)
        shutil.rmtree(previous_path, ignore_errors=True)

    def _share(self, extension: Extension) -> Extension:
        """
        Move an extension to those that every profile loads.
        """
        path: Path = self.store.extensions_path / extension.name
        if path != extension.path:
            self.check_closed(extension)
            path.parent.mkdir(parents=True, exist_ok=True)
            self._rename_folder(path=extension.path, new_path=path)
        self._change_record(
            name=extension.name,
            changes={'every_profile': None, 'tags': []},
        )

        return self._describe(path)

    def _change_choices(self, names_by_id: dict[str, set[str]]):
        """
        Write the choice of the profiles that would load other extensions than these.
        """
        extensions: list[Extension] = self.list_extensions()
        for profile_id, names in names_by_id.items():
            profile: Profile = self.store.get_profile(profile_id)
            if names != self.list_names(profile=profile, extensions=extensions):
                self.store.update_profile(
                    profile_id=profile_id,
                    changes=self.generate_choice(
                        names=names,
                        profile=profile,
                        extensions=extensions,
                    ),
                )

    def list_place(self, place: ExtensionPlace) -> list[Profile]:
        """
        Return the profiles that would load an extension of a place.
        """
        return [
            profile
            for profile in self.store.list_profiles()
            if profile.profile_id in place.profile_ids
            or (
                profile.extensions
                and (
                    place.every_profile
                    or not set(place.tags).isdisjoint(profile.tags)
                )
            )
        ]

    def place(self, extension: Extension, place: ExtensionPlace):
        """
        Load an extension in the profiles of a place and in no other ones, from their next start.
        """
        with self.store.lock_extensions():
            extensions: list[Extension] = self.list_extensions()
            placed_ids: set[str] = {
                profile.profile_id
                for profile in self.list_place(place)
            }
            names_by_id: dict[str, set[str]] = {}
            for profile in self.store.list_profiles():
                names: set[str] = self.list_names(
                    profile=profile,
                    extensions=extensions,
                )
                if profile.profile_id in placed_ids:
                    names_by_id[profile.profile_id] = names | {extension.name}
                elif profile.extensions:
                    names_by_id[profile.profile_id] = names - {extension.name}
            self._change_record(
                name=extension.name,
                changes={
                    'every_profile': place.every_profile,
                    'tags': sorted(place.tags),
                },
            )
            self._change_choices(names_by_id)

    def find_place(self, extension: Extension) -> ExtensionPlace:
        """
        Return the place of an extension with the profiles that load it by their own choice.
        """
        return ExtensionPlace(
            every_profile=extension.is_shared,
            tags=extension.tags,
            profile_ids=tuple(
                profile.profile_id
                for profile in self.list_users(extension)
                if not self.is_own(extension=extension, profile=profile)
            ),
        )

    def install(self, package: ExtensionPackage, is_shared: bool) -> Extension:
        """
        Add an extension or its new version, the files that the app has already need no lock.
        """
        old: Extension | None = self.find_twin(package)
        if (
            old
            and (old.is_shared or not is_shared)
            and self.is_same(package=package, extension=old)
        ):
            return old

        with self.store.lock_extensions():
            old = self.find_twin(package)
            if not old:
                return self.add(package=package, is_shared=is_shared)

            extension: Extension = self.replace(package=package, old=old)
            if is_shared and not extension.is_shared:
                return self._share(extension)

            return extension

    def delete(self, extension: Extension):
        """
        Delete an extension and take it out of the profiles that chose it.
        """
        with self.store.lock_extensions():
            self.check_closed(extension)
            self._delete_folder(extension.path)
            self.forget_previous(extension)
            self.determine_update_file(extension).unlink(missing_ok=True)
            self._forget_record(extension.name)
            for profile in self.store.list_profiles():
                names: list[str] = [
                    *(profile.extension_names or []),
                    *(profile.extensions_left_out or []),
                ]
                if extension.name in names:
                    self.store.update_profile(
                        profile_id=profile.profile_id,
                        changes=self.generate_rest(
                            profile=profile,
                            lost_names={extension.name},
                        ),
                    )
