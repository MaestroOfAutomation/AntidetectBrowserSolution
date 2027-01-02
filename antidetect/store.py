import errno
import json
import os
import re
import shutil
import sys
import tempfile
import time
from collections.abc import Iterator, Sequence, Set
from contextlib import contextmanager
from itertools import chain
from pathlib import Path
from typing import BinaryIO

from loguru import logger
from pydantic import JsonValue, ValidationError

import antidetect
from antidetect.constants import (
    AGENT_FILES_DIR,
    APP_LOCK_FILE,
    BACKUP_PATTERNS,
    BACKUP_README,
    BACKUP_README_FILE,
    BACKUPS_DIR,
    BROKEN_PROXY_URL,
    BROWSER_DIR,
    CHECKOUT_DATA_PATH,
    CHECKOUT_EXTENSIONS_PATH,
    CLONED_PROFILE_FIELDS,
    COOKIE_FILES,
    DATA_PATH_ENV,
    DELETED_PROXY_URL,
    DEVICE_BOUND_KEYS,
    DEVICE_TABLE,
    EXTENSIONS_DIR,
    EXTENSIONS_FILE,
    EXTENSIONS_LOCK_FILE,
    EXTRA_FILE_SUFFIX,
    FIELDS_LOST_IN_2_10,
    FIELDS_OF_2_10_BY_FILE,
    FINGERPRINT_FIELDS,
    FOLDER_LOCK_FILE,
    HOME_DATA_DIR,
    LINK_PROXY_URL,
    LOGINS_LOCK_FILE,
    MANIFEST_FILE,
    NEW_EXTENSION_PREFIX,
    OLD_BROWSER_DIR_PREFIX,
    PICKED_EXTENSIONS_DIR,
    PROFILE_FILE,
    PROFILES_DIR,
    PROFILES_LOCK_FILE,
    PROXIES_FILE,
    PROXIES_LOCK_FILE,
    ROOT_PATH,
    SAVED_PORT_RANGE_PATTERN,
    SCHEDULE_LOCK_FILE,
    SETTINGS_FILE,
    SETTINGS_LOCK_FILE,
    TEMPLATES_LOCK_FILE,
    TRASH_DIR,
    VERSION_FILE,
    VISITS_FILE,
)
from antidetect.device import DeviceCatalog
from antidetect.links import LinkParser
from antidetect.metal_cache import MetalCache
from antidetect.profile_color import ProfileColors
from antidetect.proxy import ProxyFormatError, ProxyParser
from antidetect.structures import (
    ExtensionRecord,
    FileStamp,
    FolderVersion,
    OldFingerprint,
    PastedProxy,
    Profile,
    Proxy,
    ProxyCheck,
    ProxyEntry,
    Settings,
    StoredModel,
    SubscriptionChange,
    generate_short_id,
    replace_half_emoji,
    utc_now,
)

if os.name == 'nt':
    import msvcrt
else:
    import fcntl


class ProfileNotFoundError(LookupError):
    """
    No profile with this id or name.
    """


class ProxyNotFoundError(LookupError):
    """
    No saved proxy with this id.
    """


class ProxyPortsTakenError(LookupError):
    """
    Every port of a saved proxy has a profile.
    """


class DuplicateNameError(ValueError):
    """
    Another profile has this name.
    """


class DuplicateProxyError(ValueError):
    """
    Another saved proxy has this address.
    """


class FreePorts:
    """
    Ports of a saved proxy that no profile has, valid while the proxies are locked.
    """

    def __init__(
        self,
        entry: ProxyEntry,
        ports: range,
        port_by_profile: dict[str, int],
    ):
        self.entry: ProxyEntry = entry
        self.ports: range = ports
        self.port_by_profile: dict[str, int] = port_by_profile

    def is_free(self, port: int, profile_id: str) -> bool:
        """
        Check that no other profile has a port.
        """
        return all(
            other_port != port or other_id == profile_id
            for other_id, other_port in self.port_by_profile.items()
        )

    def find_next(self, spent_ports: set[int]) -> int | None:
        """
        Find a free port that is not spent, the ports after the one given last come first.
        """
        next_port: int = self.ports.start
        if self.entry.given_port in self.ports:
            next_port = self.entry.given_port + 1
        used_ports: set[int] = spent_ports | set(self.port_by_profile.values())
        ports: chain[int] = chain(
            range(next_port, self.ports.stop),
            range(self.ports.start, next_port),
        )

        return next((port for port in ports if port not in used_ports), None)

    def draw(self, spent_ports: set[int]) -> int | None:
        """
        Take the next free port, the next draw starts after it.
        """
        port: int | None = self.find_next(spent_ports)
        if port:
            self.entry.given_port = port

        return port


class Store:
    """
    Profiles, proxies and settings saved as JSON files in the data folder.
    """

    def __init__(self, data_path: Path):
        self.data_path: Path = data_path
        self.profiles_path: Path = data_path / PROFILES_DIR
        self.proxies_path: Path = data_path / PROXIES_FILE
        self.settings_path: Path = data_path / SETTINGS_FILE
        self.version_path: Path = data_path / VERSION_FILE
        self.profile_by_id: dict[str, Profile] = {}
        self.proxy_by_id: dict[str, ProxyEntry] = {}
        self.broken_paths: set[Path] = set()
        self.stamp_by_path: dict[Path, FileStamp] = {}
        self.has_outside_changes: bool = False
        self.app_lock: BinaryIO | None = None
        self.settings: Settings = Settings()
        self.parser: ProxyParser = ProxyParser()
        self.catalog: DeviceCatalog = DeviceCatalog()

    @property
    def extensions_path(self) -> Path:
        """
        Return the folder of unpacked extensions that every profile loads.
        """
        if self.data_path == CHECKOUT_DATA_PATH:
            return CHECKOUT_EXTENSIONS_PATH

        return self.data_path / EXTENSIONS_DIR

    @property
    def agent_files_path(self) -> Path:
        """
        Return the folder with files that AI agents give to sites and get from them.
        """
        return self.data_path / AGENT_FILES_DIR

    @property
    def picked_extensions_path(self) -> Path:
        """
        Return the folder of unpacked extensions that only the profiles that chose them load.
        """
        return self.data_path / PICKED_EXTENSIONS_DIR

    @staticmethod
    def _list_manifest_folders(path: Path) -> list[Path]:
        """
        Return the folders with a manifest.json in a folder.
        """
        if not path.is_dir():
            return []

        return [
            folder
            for folder in sorted(path.iterdir())
            if (folder / MANIFEST_FILE).exists()
            and not folder.name.startswith(NEW_EXTENSION_PREFIX)
        ]

    def list_extension_folders(self) -> list[Path]:
        """
        Return the folders of unpacked extensions, one of each name.
        """
        folder_by_name: dict[str, Path] = {}
        for path in (self.extensions_path, self.picked_extensions_path):
            for folder in self._list_manifest_folders(path):
                folder_by_name[folder.name] = folder

        return list(folder_by_name.values())

    @staticmethod
    def determine_usual_path() -> Path:
        """
        Return user_data of a source checkout or ~/.antidetect-browser-solution.
        """
        if (ROOT_PATH / 'main.py').exists():
            return CHECKOUT_DATA_PATH

        return Path.home() / HOME_DATA_DIR

    @staticmethod
    def determine_data_path() -> Path:
        """
        Return $ANTIDETECT_HOME or the usual data folder.
        """
        env_path: str | None = os.environ.get(DATA_PATH_ENV)
        if env_path:
            return Path(env_path).expanduser().resolve()

        return Store.determine_usual_path()

    @staticmethod
    def _replace_file(source_path: Path, target_path: Path):
        """
        Put a file in place of another one.
        """
        # Windows answers 'Access is denied' while another program has the old file open to read it.
        for _ in range(20 if sys.platform == 'win32' else 0):
            try:
                os.replace(source_path, target_path)
                return

            except PermissionError:
                time.sleep(0.05)

        os.replace(source_path, target_path)

    @staticmethod
    def rename_folder(path: Path, new_path: Path):
        """
        Rename a folder, on Windows wait until its files are free.
        """
        # Windows answers 'Access is denied' while a virus scanner reads one of them.
        for _ in range(20 if sys.platform == 'win32' else 0):
            try:
                path.rename(new_path)
                return

            except PermissionError:
                time.sleep(0.05)

        path.rename(new_path)

    @staticmethod
    def write_atomic(path: Path, text: str):
        """
        Write a file through a temporary neighbour so a crash never leaves half of it.
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temp_name = tempfile.mkstemp(dir=path.parent, prefix='.tmp-')
        try:
            with os.fdopen(descriptor, 'w', encoding='utf-8') as temp_file:
                temp_file.write(text)
                temp_file.flush()
                # Trap: after a power cut NTFS has the new name and only '\0' in the file.
                os.fsync(temp_file.fileno())
            Store._replace_file(
                source_path=Path(temp_name),
                target_path=path,
            )

        except OSError:
            Path(temp_name).unlink(missing_ok=True)
            raise

    @staticmethod
    def _determine_extra_path(path: Path) -> Path:
        """
        Return the file with the fields that 2.10 drops: proxies.json -> proxies-extra.json.
        """
        return path.with_name(f'{path.stem}{EXTRA_FILE_SUFFIX}')

    @staticmethod
    def _read_json(path: Path) -> JsonValue:
        """
        Read a saved file, one that the user has changed too.
        """
        # PowerShell 5.1 and an old Notepad start a file in UTF-8 with '\ufeff'.
        return replace_half_emoji(json.loads(path.read_text(encoding='utf-8-sig')))

    def set_aside(self, path: Path):
        """
        Rename a file that does not parse: proxies.json -> proxies.json.broken-1a2b3c4d.
        """
        broken_path: Path = path.with_name(f'{path.name}.broken-{generate_short_id()}')
        path.rename(broken_path)
        self.broken_paths.add(broken_path)
        logger.error('Broken file set aside', path=str(broken_path))

    def load_extension_records(self) -> dict[str, ExtensionRecord]:
        """
        Load where the extensions load and their updates, set a broken file aside.
        """
        path: Path = self.data_path / EXTENSIONS_FILE
        try:
            return {
                name: ExtensionRecord.model_validate(record)
                for name, record in self._read_json(path).items()
            }

        except FileNotFoundError:
            return {}

        except (AttributeError, ValueError):
            self.set_aside(path)
            return {}

    def read_extension_records(self) -> dict[str, ExtensionRecord]:
        """
        Read where the extensions load, an empty list while the disk does not give it.
        """
        try:
            return self.load_extension_records()

        except OSError as error:
            logger.warning('List of the extensions not read', error=str(error))
            return {}

    def save_extension_records(
        self,
        record_by_name: dict[str, ExtensionRecord],
    ):
        """
        Save where the extensions load and their updates, for a holder of lock_extensions().
        """
        records: dict[str, JsonValue] = {
            name: record.model_dump(mode='json')
            for name, record in sorted(record_by_name.items())
        }
        self.write_atomic(
            path=self.data_path / EXTENSIONS_FILE,
            text=json.dumps(records, indent=2),
        )

    def _list_own_folders(self, profile: Profile) -> list[Path]:
        """
        Return the folders that load in a profile by themselves, for all and for its tags.
        """
        record_by_name: dict[str, ExtensionRecord] = (
            self.read_extension_records()
        )
        folder_by_name: dict[str, Path] = {}
        for path in (self.extensions_path, self.picked_extensions_path):
            is_every_profile: bool = path == self.extensions_path
            for folder in self._list_manifest_folders(path):
                record: ExtensionRecord = record_by_name.get(
                    folder.name,
                    ExtensionRecord(),
                )
                is_own: bool = record.every_profile is True or (
                    record.every_profile is None
                    and is_every_profile
                )
                if is_own or not set(record.tags).isdisjoint(profile.tags):
                    folder_by_name.setdefault(folder.name, folder)

        return list(folder_by_name.values())

    def list_loaded_folders(self, profile: Profile) -> list[Path]:
        """
        Return the folders of the unpacked extensions that a profile loads when it loads any.
        """
        folders: list[Path] = self._list_own_folders(profile)
        if profile.extension_names is not None:
            names: list[str] = list(profile.extension_names)
            if profile.extensions_left_out is not None:
                names += [
                    folder.name
                    for folder in folders
                    if folder.name not in {*names, *profile.extensions_left_out}
                ]
            folder_by_name: dict[str, Path] = {
                folder.name: folder
                for folder in self.list_extension_folders()
            }
            # Chrome names a folder that is gone in the warning of the start.
            folders = [
                folder_by_name.get(name, self.picked_extensions_path / name)
                for name in names
            ]

        return folders

    def list_extension_paths(self, profile: Profile) -> list[str]:
        """
        Return the paths that the browser of a profile gets for its extensions.
        """
        return [
            str(folder.resolve())
            for folder in self.list_loaded_folders(profile)
        ]

    def _read_extra(self, path: Path) -> dict[str, JsonValue]:
        """
        Read the fields of a file that version 2.10 drops, empty when it has none.
        """
        try:
            return self._read_json(self._determine_extra_path(path))

        except (OSError, ValueError):
            return {}

    def _save_extra(self, path: Path, extra: dict[str, JsonValue]):
        """
        Write the fields of a file that version 2.10 drops when they changed.
        """
        if extra == self._read_extra(path):
            return

        self.write_atomic(
            path=self._determine_extra_path(path),
            text=json.dumps(extra, indent=2),
        )

    @staticmethod
    def _extract_extra(file_name: str, raw_record: dict) -> dict:
        """
        Extract the fields of a record that version 2.10 drops and 3.0 gives back.
        """
        left_out: frozenset[str] = (
            FIELDS_OF_2_10_BY_FILE[file_name]
            | FIELDS_LOST_IN_2_10
        )

        return {
            field_name: value
            for field_name, value in raw_record.items()
            if field_name not in left_out
        }

    @staticmethod
    def _restore_fields(file_name: str, raw_record: dict, extra: dict) -> dict:
        """
        Return a record that version 2.10 wrote last with the fields it dropped, others as they are.
        """
        if raw_record.keys() <= FIELDS_OF_2_10_BY_FILE[file_name]:
            return extra | raw_record

        return raw_record

    def _read_raw_profile(self, profile_path: Path) -> JsonValue:
        """
        Read a profile.json.
        """
        raw_profile: JsonValue = self._read_json(profile_path)
        if not isinstance(raw_profile, dict):
            return raw_profile

        raw_profile.setdefault('device_table', 1)

        return self._restore_fields(
            file_name=PROFILE_FILE,
            raw_record=raw_profile,
            extra=self._read_extra(profile_path),
        )

    @staticmethod
    def _take_over_from_2_10(profile: Profile, extra: dict[str, JsonValue]):
        """
        Correct what sites saw last after version 2.10 has started a profile or changed its device.
        """
        before: Profile = Profile.model_validate(
            profile.model_dump(mode='json') | extra,
        )
        if before.last_started_at != profile.last_started_at:
            profile.last_started_headless = False
            profile.claims_screen = False
        is_renewed: bool = any(
            getattr(before, field_name) != getattr(profile, field_name)
            for field_name in FINGERPRINT_FIELDS
        )
        if is_renewed:
            profile.old_fingerprint = OldFingerprint(
                **before.model_dump(include=FINGERPRINT_FIELDS),
                claims_screen=before.claims_screen,
                replaced_at=before.last_started_at,
            )

    def _read_profile(self, profile_path: Path) -> Profile:
        """
        Read a profile.json into a profile.
        """
        profile: Profile = Profile.model_validate(
            self._read_raw_profile(profile_path),
        )
        extra: dict[str, JsonValue] = self._read_extra(profile_path)
        if extra.get('last_started_at') and self.is_from_2_10(profile):
            self._take_over_from_2_10(profile=profile, extra=extra)
        # Trap: a 'profile.json' of 4.2 has no 'claims_screen', its last start tells the screen.
        if profile.claims_screen is None and self.is_fingerprint_seen(profile):
            profile.claims_screen = profile.last_started_headless

        return profile

    def _skip_broken(self, path: Path):
        """
        Remember a file that does not load and log it once.
        """
        if path not in self.broken_paths:
            logger.exception('Skipping a broken file', path=str(path))
            self.broken_paths.add(path)

    def determine_profile_path(self, profile: Profile) -> Path:
        """
        Return profiles/<id>, the folder with profile.json.
        """
        return self.profiles_path / profile.profile_id

    def _take_profile(self, profile_path: Path):
        """
        Load a profile.json that is new or changed, skip a broken one.
        """
        try:
            profile: Profile = self._read_profile(profile_path)

        except ValueError:
            self._skip_broken(profile_path)
            return

        self.broken_paths.discard(profile_path)
        own_path: Path = self.determine_profile_path(profile) / PROFILE_FILE
        # The user has copied 'profiles/1a2b3c4d' to 'profiles/1a2b3c4d copy' with the same id.
        if own_path != profile_path and own_path.exists():
            logger.warning('Copy of a profile folder left out', path=str(profile_path))
            return

        if self.profile_by_id.get(profile.profile_id) != profile:
            self.profile_by_id[profile.profile_id] = profile
            self.has_outside_changes = True

    @staticmethod
    def _find_stamp(path: Path) -> FileStamp | None:
        """
        Return the time and the size of a file, None for a missing one.
        """
        try:
            status: os.stat_result = path.stat()

        except (FileNotFoundError, NotADirectoryError):
            # 'profiles/.DS_Store' of Finder is a file.
            return None

        return FileStamp(
            written_at_ns=status.st_mtime_ns,
            size_bytes=status.st_size,
        )

    @staticmethod
    def _parse_record(
        model: type[StoredModel],
        raw_record: JsonValue,
    ) -> StoredModel:
        """
        Parse a record, a field with a value that only a newer version knows gets its default.
        """
        try:
            return model.model_validate(raw_record)

        except ValidationError as error:
            field_names: set[str | int] = {
                item['loc'][0]
                for item in error.errors()
                if item['loc']
            }
            if not field_names:
                raise

            logger.warning('Unknown values left out', record=model.__name__, fields=field_names)

        return model.model_validate({
            field_name: value
            for field_name, value in raw_record.items()
            if field_name not in field_names
        })

    def _parse_entry(self, raw_entry: dict, extra: dict) -> ProxyEntry:
        """
        Parse a saved proxy with the last port of its range or with the link of its server.
        """
        # In 2.10 the user may have given the proxy another address, the range was of the old one.
        if extra.get('url') != raw_entry['url']:
            extra = {}
        raw_entry = self._restore_fields(
            file_name=PROXIES_FILE,
            raw_record=raw_entry,
            extra=extra,
        )
        last_port: int | None = raw_entry.pop('last_port', None)
        link: str | None = raw_entry.pop('link', None)
        entry: ProxyEntry = self._parse_record(
            model=ProxyEntry,
            raw_record=raw_entry,
        )
        if last_port:
            entry.url = f'{entry.url}-{last_port}'
        elif link:
            entry.url = link

        return entry

    @staticmethod
    def _generate_raw_entry(entry: ProxyEntry) -> dict:
        """
        Generate the saved form of a proxy: 'http://1.2.3.4:10000-10099' -> its first port in the
        address and 'last_port': 10099, 'vless://…' -> an address that leads nowhere and 'link'.
        """
        raw_entry: dict = entry.model_dump(mode='json')
        # Workaround: version 2.10.0 opens no page of its GUI with a range of ports in an address.
        port_range: re.Match[str] | None = re.fullmatch(
            pattern=SAVED_PORT_RANGE_PATTERN,
            string=entry.url,
        )
        if port_range:
            raw_entry['url'] = port_range[1]
            raw_entry['last_port'] = int(port_range[2])
        elif LinkParser.find_scheme(entry.url):
            raw_entry['url'] = LINK_PROXY_URL
            raw_entry['link'] = entry.url

        return raw_entry

    def _read_proxies(self) -> dict[str, ProxyEntry]:
        """
        Read the proxies of proxies.json without the deleted ones.
        """
        raw_entries: list[dict] = self._read_json(self.proxies_path)
        extra_by_id: dict[str, dict] = self._read_extra(self.proxies_path)
        entries: list[ProxyEntry] = [
            self._parse_entry(
                raw_entry=raw_entry,
                extra=extra_by_id.get(raw_entry['proxy_id'], {}),
            )
            for raw_entry in raw_entries
        ]

        return {
            entry.proxy_id: entry
            for entry in entries
            if entry.url != DELETED_PROXY_URL
        }

    def _load_proxies(self):
        """
        Load proxies.json, keeping the loaded proxies when the file is missing or broken.
        """
        stamp: FileStamp | None = self._find_stamp(self.proxies_path)
        if not stamp:
            return

        try:
            self.proxy_by_id = self._read_proxies()

        except (ValueError, TypeError, KeyError):
            self.set_aside(self.proxies_path)
            return

        self.stamp_by_path[self.proxies_path] = stamp

    def _take_proxies(self):
        """
        Load proxies.json after another program has written it, a broken one changes nothing.
        """
        try:
            proxy_by_id: dict[str, ProxyEntry] = self._read_proxies()

        except (ValueError, TypeError, KeyError) as error:
            logger.warning('File of proxies not read', error=type(error).__name__)
            return

        self.broken_paths.discard(self.proxies_path)
        if proxy_by_id != self.proxy_by_id:
            self.proxy_by_id = proxy_by_id
            self.has_outside_changes = True

    def read_stamps(self) -> dict[Path, FileStamp]:
        """
        Return the time and the size of proxies.json and of each profile.json.
        """
        paths: list[Path] = [
            self.profiles_path / folder_name / PROFILE_FILE
            for folder_name in os.listdir(self.profiles_path)
        ]
        stamp_by_path: dict[Path, FileStamp] = {}
        for path in [self.proxies_path, *paths]:
            try:
                stamp: FileStamp | None = self._find_stamp(path)

            except OSError:
                # '[Errno 13] Permission denied' of a folder that root has made tells of no change.
                stamp = self.stamp_by_path.get(path)

            if stamp:
                stamp_by_path[path] = stamp

        return stamp_by_path

    def _forget_deleted(
        self,
        stamp_by_path: dict[Path, FileStamp],
        open_ids: Set[str],
    ):
        """
        Forget the profiles whose files are gone, those with an open browser stay until it closes.
        """
        # A network drive that has gone answers 'No such file' for every profile.
        if not self.profiles_path.exists():
            return

        for path in self.stamp_by_path.keys() - stamp_by_path.keys():
            profile_id: str = path.parent.name
            if path.exists() or profile_id in open_ids:
                continue

            del self.stamp_by_path[path]
            self.profile_by_id.pop(profile_id, None)
            self.has_outside_changes = True

    def take_outside_changes(
        self,
        stamp_by_path: dict[Path, FileStamp],
        open_ids: Set[str],
    ):
        """
        Take what another program has changed in the profiles and the proxies since the last look.
        """
        self._forget_deleted(stamp_by_path=stamp_by_path, open_ids=open_ids)
        for path, stamp in sorted(stamp_by_path.items()):
            if self.stamp_by_path.get(path) == stamp:
                continue

            try:
                if path == self.proxies_path:
                    self._take_proxies()
                else:
                    self._take_profile(path)

            except FileNotFoundError:
                continue

            except OSError:
                # '[Errno 13] Permission denied' on Windows: an antivirus holds a new file for a
                # moment. The next look reads it again.
                self._skip_broken(path)
                continue

            self.stamp_by_path[path] = stamp

    def _load_new_profiles(self):
        """
        Load the profiles that another program has made since the last look.
        """
        try:
            folder_names: list[str] = os.listdir(self.profiles_path)

        except OSError:
            return

        if set(folder_names) - self.profile_by_id.keys() - {TRASH_DIR}:
            self.take_outside_changes(
                stamp_by_path=self.read_stamps(),
                open_ids=self.profile_by_id.keys(),
            )

    def load_settings(self):
        """
        Load settings.json, keeping the defaults when the file is missing or broken.
        """
        if not self.settings_path.exists():
            return

        try:
            raw_settings: dict = self._restore_fields(
                file_name=SETTINGS_FILE,
                raw_record=self._read_json(self.settings_path),
                extra=self._read_extra(self.settings_path),
            )
            self.settings = self._parse_record(
                model=Settings,
                raw_record=raw_settings,
            )

        except (ValueError, AttributeError):
            self.set_aside(self.settings_path)

    @staticmethod
    def parse_version(version: str) -> tuple[int, ...]:
        """
        Parse '3.1.0rc1' -> (3, 1, 0).
        """
        return tuple(int(number) for number in re.findall(r'\d+', version)[:3])

    def _load_version(self) -> FolderVersion:
        """
        Load the newest version that has opened the folder, '2.10.0' before 3.0.
        """
        try:
            return FolderVersion.model_validate_json(
                self.version_path.read_text(encoding='utf-8'),
            )

        except (OSError, ValueError):
            return FolderVersion()

    def _save_version(self, is_announced: bool, old_version: str | None):
        """
        Mark the folder with the running version.
        """
        folder_version: FolderVersion = FolderVersion(
            version=antidetect.__version__,
            is_announced=is_announced,
            old_version=old_version,
        )
        self.write_atomic(
            path=self.version_path,
            text=folder_version.model_dump_json(),
        )

    def _back_up(self, records: list[Path], old_version: str):
        """
        Copy the JSON files into backups/before-3.0.0 with a note how to return them.
        """
        backup_path: Path = self.data_path / BACKUPS_DIR / f'before-{antidetect.__version__}'
        for path in records:
            copy_path: Path = backup_path / path.relative_to(self.data_path)
            copy_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, copy_path)
        readme: str = BACKUP_README.format(
            version=antidetect.__version__,
            old_version=old_version,
            data_path=self.data_path,
        )
        (backup_path / BACKUP_README_FILE).write_text(readme, encoding='utf-8')
        logger.info('Profiles copied before the update', path=str(backup_path))

    @staticmethod
    def _determine_old_version(saved: FolderVersion) -> str | None:
        """
        Return the last version that the user knows of, None after 2.10 that left no mark.
        """
        if saved == FolderVersion():
            return None

        return saved.version if saved.is_announced else saved.old_version

    def _start_version(self):
        """
        Mark the folder with a newer version, copy the JSON files first.
        """
        current: tuple[int, ...] = self.parse_version(antidetect.__version__)
        if current <= self.parse_version(self._load_version().version):
            return

        with self._lock(PROFILES_LOCK_FILE):
            saved: FolderVersion = self._load_version()
            if current <= self.parse_version(saved.version):
                return

            records: list[Path] = [
                path
                for pattern in BACKUP_PATTERNS
                for path in self.data_path.glob(pattern)
            ]
            if records:
                self._back_up(records=records, old_version=saved.version)
            self._save_version(
                is_announced=not records,
                old_version=self._determine_old_version(saved),
            )

    @classmethod
    def is_newer(cls, version: str) -> bool:
        """
        Check if a version of the app is newer than the running one.
        """
        current: tuple[int, ...] = cls.parse_version(antidetect.__version__)

        return cls.parse_version(version) > current

    def find_newer_version(self) -> str | None:
        """
        Return the version that has opened the folder when it is newer than the running one.
        """
        version: str = self._load_version().version

        return version if self.is_newer(version) else None

    def is_updated(self) -> bool:
        """
        Check if the folder has got the running version and the user does not know it yet.
        """
        if self.find_newer_version():
            return False

        return not self._load_version().is_announced

    def find_old_version(self) -> str | None:
        """
        Return the version that the user had before the running one, None when it is not known.
        """
        folder_version: FolderVersion = self._load_version()
        if folder_version.version != antidetect.__version__:
            return None

        return folder_version.old_version

    def forget_update(self):
        """
        Remember that the user knows about the update.
        """
        if not self.find_newer_version():
            self._save_version(
                is_announced=True,
                old_version=self.find_old_version(),
            )

    def load(self):
        """
        Load settings, profiles and proxies from the data folder.
        """
        self.profiles_path.mkdir(parents=True, exist_ok=True)
        try:
            self._start_version()

        except OSError as error:
            logger.warning('Profiles not copied before the update', error=str(error))
        self.load_settings()
        self._load_proxies()
        self.take_outside_changes(
            stamp_by_path=self.read_stamps(),
            open_ids=frozenset(),
        )

    def save_settings(self, settings: Settings) -> Settings:
        """
        Save the shared settings.
        """
        self.settings = settings
        extra: dict = self._extract_extra(
            file_name=SETTINGS_FILE,
            raw_record=settings.model_dump(mode='json', exclude_defaults=True),
        )
        self._save_extra(path=self.settings_path, extra=extra)
        self.write_atomic(
            path=self.settings_path,
            text=settings.model_dump_json(indent=2),
        )

        return settings

    def list_profiles(self) -> list[Profile]:
        """
        Return profiles from the oldest to the newest.
        """
        return sorted(
            self.profile_by_id.values(),
            key=lambda profile: profile.created_at,
        )

    def _find_loaded(self, name: str) -> Profile | None:
        """
        Return the loaded profile with this name in any case.
        """
        folded_name: str = name.strip().casefold()
        for profile in self.profile_by_id.values():
            if profile.name.casefold() == folded_name:
                return profile

        return None

    def find_profile(self, name: str) -> Profile | None:
        """
        Return the profile with this name, also one that another program has just made.
        """
        profile: Profile | None = self._find_loaded(name)
        if not profile:
            self._load_new_profiles()
            profile = self._find_loaded(name)

        return profile

    def get_profile(self, reference: str) -> Profile:
        """
        Return a profile by its id or name.
        """
        profile: Profile | None = self.profile_by_id.get(reference)
        if not profile:
            profile = self.find_profile(reference)
        if not profile:
            raise ProfileNotFoundError(f'No profile {reference}')

        return profile

    def generate_name(self, base: str, first_index: int | None = None) -> str:
        """
        Generate a free profile name: 'Profile' -> 'Profile 3'.
        """
        index: int = first_index or len(self.profile_by_id) + 1
        while self.find_profile(f'{base} {index}'):
            index += 1

        return f'{base} {index}'

    def determine_browser_path(self, profile: Profile) -> Path:
        """
        Return the Chrome user data folder of a profile.
        """
        if not profile.data_dir:
            return self.determine_profile_path(profile) / BROWSER_DIR

        # Trap: a 1.x profile has the whole path '/home/ann/app/user_data/work', and the user can
        # move the data folder.
        moved_path: Path = self.data_path / Path(profile.data_dir).name

        # A 1.x profile can have the name of a folder of the app: 'logs', 'profiles'.
        is_moved: bool = (moved_path / 'Default').is_dir()

        return moved_path if is_moved else Path(profile.data_dir)

    @staticmethod
    def is_browser_started(user_data_dir: Path) -> bool:
        """
        Check if a browser has run in the folder of a profile.
        """
        # Chrome writes this file at every start. 'Local State' and 'Preferences' are there before
        # the first one: the app writes both, imported cookies bring a 'Local State' too.
        return (user_data_dir / 'Last Version').exists()

    def has_browser_data(self, profile: Profile) -> bool:
        """
        Check if the browser of a profile has run.
        """
        return self.is_browser_started(self.determine_browser_path(profile))

    def has_saved_data(self, profile: Profile) -> bool:
        """
        Check if a profile has data to delete, an import without a start is data too.
        """
        browser_path: Path = self.determine_browser_path(profile)

        return self.is_browser_started(browser_path) or any(
            (browser_path / name).exists()
            for name in (*COOKIE_FILES, VISITS_FILE)
        )

    def is_fingerprint_seen(self, profile: Profile) -> bool:
        """
        Check if a profile started with its fingerprint, after the last new one too.
        """
        if not profile.last_started_at or not self.has_browser_data(profile):
            return False

        old: OldFingerprint | None = profile.old_fingerprint

        return not old or profile.last_started_at > old.replaced_at

    def _is_fingerprint_kept(self, profile: Profile) -> bool:
        """
        Check if sites have seen the fingerprint of a profile or a person has chosen it.
        """
        if self.is_fingerprint_seen(profile):
            return True

        has_own_keys: bool = not DEVICE_BOUND_KEYS.isdisjoint(
            profile.fingerprint_config,
        )
        if not profile.old_fingerprint:
            return has_own_keys or bool(profile.device)

        return has_own_keys and not profile.last_started_at

    def draw_seed(
        self,
        profile: Profile,
        drafts: Sequence[Profile] = (),
    ) -> int:
        """
        Draw a seed that shows sites a device of its own among the saved profiles and the drafts.
        """
        return self.catalog.draw_seed(
            profile=profile,
            others=[*self.list_profiles(), *drafts],
        )

    def _extract_profile_extra(self, profile: Profile) -> dict:
        """
        Extract what version 2.10 drops from a profile, empty when the profile has only defaults.
        """
        # Trap: 'exclude_defaults' looks into 'old_fingerprint' and 'sticky_exit' too and drops a
        # time that equals utc_now(). Python 3.11 and 3.12 on Windows have a clock of 15.6 ms steps.
        changed_names: set[str] = set(profile.model_dump(exclude_defaults=True))
        extra: dict = self._extract_extra(
            file_name=PROFILE_FILE,
            raw_record=profile.model_dump(mode='json', include=changed_names),
        )
        if self.is_fingerprint_seen(profile):
            extra |= profile.model_dump(mode='json', include=FINGERPRINT_FIELDS)
        if profile.last_started_at and self.has_browser_data(profile):
            extra['last_started_at'] = profile.last_started_at.isoformat()

        return (
            extra
            # Every profile has a 'sticky_key', it has no use before the first session, and a color.
            if extra.keys() - {'sticky_key', 'color'}
            else {}
        )

    def is_from_2_10(self, profile: Profile) -> bool:
        """
        Check if version 2.10 or older wrote a saved profile last.
        """
        profile_file: Path = self.determine_profile_path(profile) / PROFILE_FILE
        raw_profile: dict = self._read_json(profile_file)

        return raw_profile.keys() <= FIELDS_OF_2_10_BY_FILE[PROFILE_FILE]

    def check_name(self, name: str, profile_id: str):
        """
        Raise when another profile has a name.
        """
        namesake: Profile | None = self.find_profile(name)
        if namesake and namesake.profile_id != profile_id:
            raise DuplicateNameError(f'Profile {name} exists already')

    def complete_fingerprint(
        self,
        profile: Profile,
        drafts: Sequence[Profile] = (),
    ) -> Profile:
        """
        Give a new profile the seed, and on Windows the PC, that it does not have yet.
        """
        if 'seed' not in profile.model_fields_set:
            seed: int = self.draw_seed(profile=profile, drafts=drafts)
            profile = profile.model_copy(update={'seed': seed})
        drawn_pc: str | None = None
        if 'device' not in profile.model_fields_set:
            drawn_pc = self.catalog.find_drawn_pc(profile)
        if not drawn_pc:
            return profile

        return profile.model_copy(update={'device': drawn_pc})

    def draw_color(self) -> str:
        """
        Draw the color of a new profile.
        """
        return ProfileColors().draw(self.profile_by_id.values())

    def save_profile(self, profile: Profile) -> Profile:
        """
        Save a new or changed profile, a new one without a device gets a free one.
        """
        self.check_name(name=profile.name, profile_id=profile.profile_id)
        if profile.profile_id not in self.profile_by_id:
            profile = self.complete_fingerprint(profile)
            if not profile.color:
                profile = profile.model_copy(update={'color': self.draw_color()})
        profile_file: Path = self.determine_profile_path(profile) / PROFILE_FILE
        self._save_extra(
            path=profile_file,
            extra=self._extract_profile_extra(profile),
        )
        self.write_atomic(
            path=profile_file,
            text=profile.model_dump_json(indent=2),
        )
        self.profile_by_id[profile.profile_id] = profile

        return profile

    @staticmethod
    def _lock_posix(lock_file: BinaryIO):
        """
        Lock a file, go on without a lock in a folder that has none.
        """
        # A network folder can have no locks: `flock()` fails with ENOTSUP there.
        try:
            fcntl.flock(lock_file, fcntl.LOCK_EX)

        except OSError as error:
            logger.debug('No file locks in the data folder', error=str(error))

    @staticmethod
    def _lock_windows(lock_file: BinaryIO):
        """
        Lock a file, however long another process has it.
        """
        while True:
            try:
                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_LOCK, 1)
                return

            except OSError as error:
                # Trap: LK_LOCK gives up after ten seconds: '[Errno 36] Resource deadlock avoided'.
                if error.errno != errno.EDEADLK:
                    raise

    @contextmanager
    def _lock(self, file_name: str) -> Iterator[None]:
        """
        Hold a lock file of the data folder that every process and Store of the folder takes.
        """
        with open(self.data_path / file_name, 'a+b') as lock_file:
            if os.name == 'nt':
                self._lock_windows(lock_file)
            else:
                self._lock_posix(lock_file)
            try:
                yield

            finally:
                if os.name == 'nt':
                    lock_file.seek(0)
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)

    def is_first_app(self) -> bool:
        """
        Check that no other app works with the folder, this one holds it until its process ends.
        """
        if self.app_lock:
            return True

        self.data_path.mkdir(parents=True, exist_ok=True)
        app_lock: BinaryIO = open(self.data_path / APP_LOCK_FILE, 'a+b')  # noqa: SIM115
        try:
            if os.name == 'nt':
                msvcrt.locking(app_lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(app_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

        except (BlockingIOError, PermissionError):
            app_lock.close()
            return False

        except OSError as error:
            # A network folder can have no locks: `flock()` fails with ENOTSUP there.
            logger.debug('No file locks in the data folder', error=str(error))

        self.app_lock = app_lock

        return True

    @contextmanager
    def lock_schedule(self) -> Iterator[None]:
        """
        Hold the planned starts of all tasks for this process.
        """
        with self._lock(SCHEDULE_LOCK_FILE):
            yield

    @contextmanager
    def lock_folder(self) -> Iterator[None]:
        """
        Hold the whole folder for this process and read what the one before has written.
        """
        with self._lock(FOLDER_LOCK_FILE):
            self.load()
            yield

    @contextmanager
    def lock_profiles(self) -> Iterator[None]:
        """
        Hold the files of all profiles for this process.
        """
        # `flock()` is not reentrant: update_profile() inside waits forever.
        with self._lock(PROFILES_LOCK_FILE):
            yield

    @contextmanager
    def lock_extensions(self) -> Iterator[None]:
        """
        Hold the unpacked extensions of the app for this process.
        """
        self.data_path.mkdir(parents=True, exist_ok=True)
        with self._lock(EXTENSIONS_LOCK_FILE):
            yield

    @contextmanager
    def lock_logins(self) -> Iterator[None]:
        """
        Hold the vault with the logins for this process.
        """
        self.data_path.mkdir(parents=True, exist_ok=True)
        with self._lock(LOGINS_LOCK_FILE):
            yield

    @contextmanager
    def lock_templates(self) -> Iterator[None]:
        """
        Hold the templates of profiles for this process.
        """
        with self._lock(TEMPLATES_LOCK_FILE):
            yield

    @contextmanager
    def lock_settings(self) -> Iterator[Settings]:
        """
        Hold the settings for this process and read what another one has written.
        """
        with self._lock(SETTINGS_LOCK_FILE):
            self.load_settings()
            yield self.settings

    def update_settings(self, changes: dict) -> Settings:
        """
        Change fields of the settings as they are on the disk.
        """
        with self.lock_settings() as settings:
            return self.save_settings(
                Settings.model_validate(settings.model_dump() | changes),
            )

    def update_profile(self, profile_id: str, changes: dict) -> Profile:
        """
        Change fields of a profile as it is on the disk, a new name keeps a throwaway one.
        """
        profile: Profile = self.get_profile(profile_id)
        profile_file: Path = self.determine_profile_path(profile) / PROFILE_FILE
        fields: dict[str, object] = profile.model_dump()
        with self._lock(PROFILES_LOCK_FILE):
            try:
                saved_profile: Profile = self._read_profile(profile_file)
                fields |= saved_profile.model_dump(exclude_unset=True)

            except FileNotFoundError as error:
                self.profile_by_id.pop(profile.profile_id)
                raise ProfileNotFoundError(
                    f'No profile {profile.name}: another program deleted it',
                ) from error

            except (OSError, ValueError) as error:
                logger.warning(
                    'Profile file not read, it is written again',
                    path=str(profile_file),
                    error=type(error).__name__,
                )
            if changes.get('proxy_id', fields['proxy_id']) != fields['proxy_id']:
                changes = {'proxy_port': None} | changes
            if changes.get('name', fields['name']) != fields['name']:
                changes = {'throwaway': False} | changes
            changed: Profile = Profile.model_validate(fields | changes)

            return self.save_profile(changed)

    def reload_profile(self, profile_id: str) -> Profile:
        """
        Return a profile as it is on the disk, with the proxy that another program gave it.
        """
        profile: Profile = self.update_profile(
            profile_id=profile_id,
            changes={},
        )
        if profile.proxy_id and profile.proxy_id not in self.proxy_by_id:
            self._load_proxies()

        return profile

    def mark_started(
        self,
        profile_id: str,
        device_table: int,
        headless: bool,
        has_proxy: bool,
    ) -> Profile:
        """
        Save what sites saw at the last start and the device table that the start has settled.
        """
        changes: dict[str, object] = {
            'last_started_at': utc_now(),
            'last_started_headless': headless,
        }
        profile: Profile = self.get_profile(profile_id)
        if device_table != profile.device_table:
            changes['device_table'] = device_table
        if profile.claims_screen is None:
            changes['claims_screen'] = headless
        if has_proxy != profile.needs_proxy:
            changes['needs_proxy'] = has_proxy
        if not has_proxy:
            changes['sticky_exit'] = None

        return self.update_profile(profile_id=profile_id, changes=changes)

    def clone_profile(self, profile_id: str) -> Profile:
        """
        Copy a profile without its browser data and tabs.
        """
        source: Profile = self.get_profile(profile_id)
        cloned_fields: dict = source.model_dump(include=CLONED_PROFILE_FIELDS)
        clone: Profile = Profile.model_validate(
            cloned_fields | {'name': self.generate_name(base=source.name, first_index=2)},
        )

        return self.save_profile(clone)

    def generate_fingerprint_changes(
        self,
        profile: Profile,
        seed: int,
    ) -> dict[str, JsonValue]:
        """
        Generate the fields of a new fingerprint with the PC of the seed on Windows, else with the
        Auto device of the newest table.
        """
        kept_config: dict[str, JsonValue] = {
            key: value
            for key, value in profile.fingerprint_config.items()
            if key not in DEVICE_BOUND_KEYS
        }
        renewed: Profile = profile.model_copy(update={'seed': seed})

        return {
            'seed': seed,
            'device': self.catalog.find_drawn_pc(renewed),
            'device_table': DEVICE_TABLE,
            'fingerprint_config': kept_config,
            'claims_screen': None,
        }

    def renew_fingerprint(self, profile_id: str, seed: int) -> Profile:
        """
        Give a profile a new seed and the device that it draws, keep the old one.
        """
        profile: Profile = self.get_profile(profile_id)
        changes: dict[str, object] = self.generate_fingerprint_changes(
            profile=profile,
            seed=seed,
        )
        if self._is_fingerprint_kept(profile):
            changes['old_fingerprint'] = OldFingerprint(
                seed=profile.seed,
                device=profile.device,
                device_table=profile.device_table,
                fingerprint_config=profile.fingerprint_config,
                claims_screen=profile.claims_screen,
            )

        return self.update_profile(profile_id=profile_id, changes=changes)

    def bring_fingerprint_back(self, profile_id: str) -> Profile:
        """
        Give a profile the fingerprint that it had before the new one.
        """
        old: OldFingerprint = self.get_profile(profile_id).old_fingerprint
        changes: dict[str, object] = old.model_dump(exclude={'replaced_at'})

        return self.update_profile(
            profile_id=profile_id,
            changes=changes | {'old_fingerprint': None},
        )

    def detach_browser_data(
        self,
        profile_id: str,
        changes: dict,
    ) -> Path | None:
        """
        Move the own browser folder of a profile aside, save changes and forget what it belonged to.
        """
        profile: Profile = self.get_profile(profile_id)
        browser_path: Path = self.determine_profile_path(profile) / BROWSER_DIR
        old_path: Path | None = None
        if browser_path.exists():
            old_path = browser_path.with_name(
                f'{OLD_BROWSER_DIR_PREFIX}{generate_short_id()}',
            )
            browser_path.rename(old_path)
        try:
            self.update_profile(
                profile_id=profile_id,
                changes=changes | {
                    'data_dir': None,
                    'needs_proxy': False,
                    'tabs': [],
                    'claims_screen': None,
                    'old_fingerprint': None,
                },
            )

        except OSError:
            if old_path:
                old_path.rename(browser_path)
            raise

        return old_path

    def forget_profile(self, profile_id: str):
        """
        Delete profile.json of a profile and leave its other files.
        """
        profile: Profile = self.get_profile(profile_id)
        profile_file: Path = self.determine_profile_path(profile) / PROFILE_FILE
        with self.lock_profiles():
            profile_file.unlink(missing_ok=True)
            self._determine_extra_path(profile_file).unlink(missing_ok=True)
        self.profile_by_id.pop(profile.profile_id)

    def delete_profile(self, profile_id: str):
        """
        Delete a profile with its folder and keep browser data outside it.
        """
        profile: Profile = self.get_profile(profile_id)
        profile_path: Path = self.determine_profile_path(profile)
        MetalCache(profile_path / BROWSER_DIR).delete()
        self.forget_profile(profile.profile_id)
        shutil.rmtree(profile_path, ignore_errors=True)

    def move_profile_out(self, profile_id: str, new_path: Path):
        """
        Move the folder of a profile to another place and forget the profile.
        """
        profile: Profile = self.get_profile(profile_id)
        profile_path: Path = self.determine_profile_path(profile)
        is_gone: bool = False
        with self.lock_profiles():
            try:
                profile_path.rename(new_path)

            except FileNotFoundError:
                is_gone = True
        self.stamp_by_path.pop(profile_path / PROFILE_FILE, None)
        self.profile_by_id.pop(profile.profile_id)
        if is_gone:
            raise ProfileNotFoundError(f'No profile {profile.name}')

    def _change_record(self, path: Path, changes: dict[str, object]):
        """
        Change the fields that a saved file has already, skip a missing or a broken file.
        """
        try:
            raw_record: dict[str, JsonValue] = self._read_json(path)

        except (OSError, ValueError):
            return

        known_changes: dict[str, object] = {
            field_name: value
            for field_name, value in changes.items()
            if field_name in raw_record
        }
        if known_changes:
            self.write_atomic(
                path=path,
                text=json.dumps(raw_record | known_changes, indent=2),
            )

    def move_profile_in(
        self,
        path: Path,
        profile_id: str,
        changes: dict[str, object],
    ) -> Profile:
        """
        Take the folder of a profile back with other values of some fields.
        """
        profile_path: Path = self.profiles_path / profile_id
        with self.lock_profiles():
            # Trap: after 2.10 the port and the extensions are only in 'profile-extra.json'.
            for record_path in (
                path / PROFILE_FILE,
                self._determine_extra_path(path / PROFILE_FILE),
            ):
                self._change_record(path=record_path, changes=changes)
            path.rename(profile_path)
        self._take_profile(profile_path / PROFILE_FILE)

        return self.get_profile(profile_id)

    @contextmanager
    def _change_proxies(self) -> Iterator[None]:
        """
        Read proxies.json again before a change and write it after.
        """
        with self._lock(PROXIES_LOCK_FILE):
            self._load_proxies()
            yield
            self._save_proxies()

    def find_raw_profile(
        self,
        profile_path: Path,
    ) -> dict[str, JsonValue] | None:
        """
        Return the fields of a profile.json, None for one that does not load.
        """
        try:
            raw_profile: JsonValue = self._read_raw_profile(profile_path)

        except (OSError, ValueError):
            return None

        return raw_profile if isinstance(raw_profile, dict) else None

    def _read_raw_profiles(self) -> list[dict[str, JsonValue]]:
        """
        Read the profile files of the data folder, those of another process too.
        """
        return [
            raw_profile
            for profile_path in self.profiles_path.glob(f'*/{PROFILE_FILE}')
            if (raw_profile := self.find_raw_profile(profile_path))
        ]

    def _read_ports(self, proxy_id: str) -> dict[str, int]:
        """
        Read the ports that the profiles of a proxy have, those that another process gave too.
        """
        return {
            raw_profile['profile_id']: raw_profile['proxy_port']
            for raw_profile in self._read_raw_profiles()
            if raw_profile.get('proxy_id') == proxy_id
            and raw_profile.get('proxy_port')
        }

    @contextmanager
    def lock_ports(self, proxy_id: str) -> Iterator[FreePorts]:
        """
        Hold the ports of a proxy for this process until the caller has saved its profile.
        """
        with self._change_proxies():
            entry: ProxyEntry = self.get_proxy(proxy_id)
            yield FreePorts(
                entry=entry,
                ports=self.parse_proxy(entry).ports,
                port_by_profile=self._read_ports(proxy_id),
            )

    def _generate_deleted_entries(self) -> list[ProxyEntry]:
        """
        Generate the entries of deleted proxies that profiles still have.
        """
        deleted_ids: set[str] = {
            profile.proxy_id
            for profile in self.profile_by_id.values()
            if profile.proxy_id and profile.proxy_id not in self.proxy_by_id
        }

        return [
            ProxyEntry(proxy_id=proxy_id, url=DELETED_PROXY_URL, label='Deleted')
            for proxy_id in sorted(deleted_ids)
        ]

    def _save_proxies(self):
        """
        Write proxies.json.
        """
        # Workaround: version 2.10.0 opens no page of its GUI with a profile whose proxy is gone.
        raw_entries: list[dict] = [
            self._generate_raw_entry(entry)
            for entry in [
                *self.proxy_by_id.values(),
                *self._generate_deleted_entries(),
            ]
        ]
        extra_by_id: dict[str, dict] = {}
        for raw_entry in raw_entries:
            extra: dict = self._extract_extra(
                file_name=PROXIES_FILE,
                raw_record=raw_entry,
            )
            if any(extra.values()):
                extra_by_id[raw_entry['proxy_id']] = extra | {'url': raw_entry['url']}
        self._save_extra(path=self.proxies_path, extra=extra_by_id)
        self.write_atomic(
            path=self.proxies_path,
            text=json.dumps(raw_entries, indent=2),
        )

    def list_proxies(self) -> list[ProxyEntry]:
        """
        Return saved proxies from the oldest to the newest.
        """
        return sorted(
            self.proxy_by_id.values(),
            key=lambda entry: entry.created_at,
        )

    def get_proxy(self, proxy_id: str) -> ProxyEntry:
        """
        Return a saved proxy by its id.
        """
        entry: ProxyEntry | None = self.proxy_by_id.get(proxy_id)
        if not entry:
            raise ProxyNotFoundError(
                f'The saved proxy {proxy_id} is gone: pick another proxy for the profile',
            )

        return entry

    def parse_proxy(self, entry: ProxyEntry) -> Proxy:
        """
        Parse the address of a saved proxy, one that is no address leads nowhere.
        """
        try:
            return self.parser.parse(entry.url)

        except ProxyFormatError:
            # Versions before 5.0 saved ':8080', '2001:db8::1' and 'shop.example/list:80' too.
            return self.parser.parse(BROKEN_PROXY_URL)

    def add_pasted(
        self,
        pasted: list[PastedProxy],
        tags: list[str],
        is_throwaway: bool = False,
    ) -> list[ProxyEntry]:
        """
        Save pasted proxies with the links that change their IP, return the entries of all lines.
        """
        entries: list[ProxyEntry] = []
        with self._change_proxies():
            entry_by_proxy: dict[Proxy, ProxyEntry] = {
                self.parse_proxy(entry): entry
                for entry in self.proxy_by_id.values()
            }
            for proxy, rotate_url, label in pasted:
                entry: ProxyEntry | None = entry_by_proxy.get(proxy)
                if not entry:
                    entry = ProxyEntry(
                        url=proxy.url,
                        label=label,
                        tags=tags,
                        throwaway=is_throwaway,
                    )
                    self.proxy_by_id[entry.proxy_id] = entry
                    entry_by_proxy[proxy] = entry
                entry.throwaway = entry.throwaway and is_throwaway
                entry.label = entry.label or label
                if rotate_url:
                    entry.rotate_url = rotate_url
                entries.append(entry)

        return entries

    def add_proxies(
        self,
        proxies: list[Proxy],
        tags: list[str],
    ) -> list[ProxyEntry]:
        """
        Save new proxies and return the entries of all given ones, old ones included.
        """
        return self.add_pasted(
            pasted=[PastedProxy(proxy) for proxy in proxies],
            tags=tags,
        )

    def take_proxies(self, entries: list[ProxyEntry]) -> dict[str, str]:
        """
        Save the proxies of another computer and return the id that each has here.
        """
        id_by_id: dict[str, str] = {}
        with self._change_proxies():
            id_by_proxy: dict[Proxy, str] = {
                self.parse_proxy(entry): entry.proxy_id
                for entry in self.proxy_by_id.values()
            }
            for entry in entries:
                proxy: Proxy = self.parse_proxy(entry)
                known_id: str | None = id_by_proxy.get(proxy)
                if known_id:
                    id_by_id[entry.proxy_id] = known_id
                    self.proxy_by_id[known_id].throwaway = False
                    continue

                # The proxy with this id can have a newer password here.
                proxy_id: str = (
                    generate_short_id()
                    if entry.proxy_id in self.proxy_by_id
                    else entry.proxy_id
                )
                id_by_id[entry.proxy_id] = proxy_id
                id_by_proxy[proxy] = proxy_id
                self.proxy_by_id[proxy_id] = entry.model_copy(
                    update={'proxy_id': proxy_id},
                )

        return id_by_id

    def update_proxy(self, proxy_id: str, changes: dict) -> ProxyEntry:
        """
        Apply field changes to a saved proxy, without the check of its old address.
        """
        with self._change_proxies():
            entry: ProxyEntry = self.get_proxy(proxy_id)
            changed: ProxyEntry = ProxyEntry.model_validate(
                entry.model_dump() | changes,
            )
            proxy: Proxy = self.parse_proxy(changed)
            if proxy != self.parse_proxy(entry):
                other_proxies: list[Proxy] = [
                    self.parse_proxy(other)
                    for other in self.proxy_by_id.values()
                    if other.proxy_id != proxy_id
                ]
                if proxy in other_proxies:
                    raise DuplicateProxyError(f'Proxy {proxy.masked} is saved already')

                changed = changed.model_copy(update={'check': None, 'given_port': None})
            self.proxy_by_id[proxy_id] = changed

        return changed

    def save_proxy_check(self, proxy_id: str, check: ProxyCheck) -> ProxyEntry:
        """
        Save the result of a proxy check, keeping what only the last one could find.
        """
        entry: ProxyEntry = self.get_proxy(proxy_id)
        if not check.is_ok and entry.check and entry.check.geo:
            check = check.model_copy(update={'geo': entry.check.geo})
        # Workaround: a start asks a proxy for the exit IP once and cannot see that it changes.
        if check.ip_changes is None and entry.check:
            check = check.model_copy(update={'ip_changes': entry.check.ip_changes})

        return self.update_proxy(proxy_id=proxy_id, changes={'check': check})

    def delete_proxies(self, proxy_ids: list[str]):
        """
        Delete saved proxies, their profiles do not start without another one.
        """
        with self._change_proxies():
            for proxy_id in proxy_ids:
                self.proxy_by_id.pop(proxy_id, None)

    def delete_throwaway_proxies(self):
        """
        Delete the proxies of throwaway profiles that nobody has, keep one of a saved profile.
        """
        if not any(entry.throwaway for entry in self.proxy_by_id.values()):
            return

        with self._change_proxies():
            raw_profiles: list[dict[str, JsonValue]] = self._read_raw_profiles()
            used_ids: set[JsonValue] = {
                raw_profile.get('proxy_id')
                for raw_profile in raw_profiles
            }
            kept_ids: set[JsonValue] = {
                raw_profile.get('proxy_id')
                for raw_profile in raw_profiles
                if not raw_profile.get('throwaway')
            }
            for entry in list(self.proxy_by_id.values()):
                entry.throwaway = (
                    entry.throwaway
                    and entry.proxy_id not in kept_ids
                )
                if entry.throwaway and entry.proxy_id not in used_ids:
                    del self.proxy_by_id[entry.proxy_id]

    def group_profiles_by_proxy(self) -> dict[str, list[Profile]]:
        """
        Return the profiles of each saved proxy.
        """
        profiles_by_proxy: dict[str, list[Profile]] = {}
        for profile in self.list_profiles():
            if profile.proxy_id:
                profiles_by_proxy.setdefault(profile.proxy_id, []).append(
                    profile,
                )

        return profiles_by_proxy

    def take_subscription(
        self,
        url: str,
        servers: list[PastedProxy],
        tags: list[str],
        kept_ids: Set[str] = frozenset(),
    ) -> SubscriptionChange:
        """
        Save the servers of a subscription, one with a known name takes the place of the old one.
        """
        added_ids: list[str] = []
        changed_ids: list[str] = []
        with self._change_proxies():
            entry_by_proxy: dict[Proxy, ProxyEntry] = {
                self.parse_proxy(entry): entry
                for entry in self.proxy_by_id.values()
            }
            new_proxies: set[Proxy] = {server.proxy for server in servers}
            gone_entries: list[ProxyEntry] = [
                entry
                for proxy, entry in entry_by_proxy.items()
                if entry.subscription_url == url and proxy not in new_proxies
            ]
            for server in servers:
                if server.proxy in entry_by_proxy:
                    continue

                namesake: ProxyEntry | None = next(
                    (
                        entry
                        for entry in gone_entries
                        if entry.label and entry.label == server.label
                    ),
                    None,
                )
                if namesake:
                    gone_entries.remove(namesake)
                    changed_ids.append(namesake.proxy_id)
                    entry: ProxyEntry = namesake.model_copy(
                        update={'url': server.proxy.url, 'check': None},
                    )
                else:
                    entry = ProxyEntry(
                        url=server.proxy.url,
                        label=server.label,
                        tags=tags,
                        subscription_url=url,
                    )
                    added_ids.append(entry.proxy_id)
                self.proxy_by_id[entry.proxy_id] = entry
                entry_by_proxy[server.proxy] = entry
            used_ids: set[str] = kept_ids | set(self.group_profiles_by_proxy())
            left_ids: list[str] = [
                entry.proxy_id
                for entry in gone_entries
                if entry.proxy_id in used_ids
            ]
            for entry in gone_entries:
                if entry.proxy_id not in used_ids:
                    del self.proxy_by_id[entry.proxy_id]

        return SubscriptionChange(
            added_ids=added_ids,
            changed_ids=changed_ids,
            removed_count=len(gone_entries) - len(left_ids),
            left_ids=left_ids,
        )
