import re
import secrets
import shutil
import sys
import time
from functools import partial
from pathlib import Path

from antidetect.browser import ChromeProcess
from antidetect.constants import (
    EXTENSION_IN_USE_TEXT,
    MISSING_EXTENSION_TEXT,
    NEW_EXTENSION_PREFIX,
)
from antidetect.extension_files import (
    ExtensionFormatError,
    ExtensionManifest,
    ExtensionPackage,
    ExtensionReader,
)
from antidetect.store import Store
from antidetect.structures import Extension, Profile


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
    Unpacked extensions of the app, those of every profile and those of the chosen ones.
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

    def _describe(self, path: Path) -> Extension:
        """
        Describe the extension in a folder, a broken one with what is wrong with it.
        """
        is_shared: bool = path.parent == self.store.extensions_path
        name: str = ExtensionManifest.generate_name(path)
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
            )

        return manifest.generate_extension(path=path, is_shared=is_shared)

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
    def is_loaded(extension: Extension, profile: Profile) -> bool:
        """
        Check if a profile loads an extension at its start.
        """
        if not profile.extensions:
            return False

        if profile.extension_names is None:
            return extension.is_shared

        return extension.name in profile.extension_names

    def list_users(self, extension: Extension) -> list[Profile]:
        """
        Return the profiles that load an extension.
        """
        return [
            profile
            for profile in self.store.list_profiles()
            if self.is_loaded(extension=extension, profile=profile)
        ]

    def check_closed(self, extension: Extension):
        """
        Raise while a browser has a profile with an extension open.
        """
        open_names: list[str] = [
            profile.name
            for profile in self.list_users(extension)
            if ChromeProcess(
                self.store.determine_browser_path(profile),
            ).is_running()
        ]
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

        return self._describe(path)

    def replace(self, package: ExtensionPackage, old: Extension) -> Extension:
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
        shutil.rmtree(old_path, ignore_errors=True)

        return self._describe(old.path)

    def _share(self, extension: Extension) -> Extension:
        """
        Move an extension to those that every profile loads.
        """
        self.check_closed(extension)
        path: Path = self.store.extensions_path / extension.name
        path.parent.mkdir(parents=True, exist_ok=True)
        self._rename_folder(path=extension.path, new_path=path)

        return self._describe(path)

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
            for profile in self.store.list_profiles():
                names: list[str] = profile.extension_names or []
                if extension.name in names:
                    self.store.update_profile(
                        profile_id=profile.profile_id,
                        changes=self.generate_changes([
                            name
                            for name in names
                            if name != extension.name
                        ]),
                    )
