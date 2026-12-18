import json
import os
import shutil
import tempfile
from pathlib import Path

from loguru import logger
from pydantic import JsonValue, ValidationError

from antidetect.constants import (
    BROWSER_DIR,
    CHECKOUT_DATA_PATH,
    CHECKOUT_EXTENSIONS_PATH,
    CLONED_PROFILE_FIELDS,
    DATA_PATH_ENV,
    DEVICE_BOUND_KEYS,
    DEVICE_TABLE,
    EXTENSIONS_DIR,
    HOME_DATA_DIR,
    OLD_BROWSER_DIR_PREFIX,
    PROFILE_FILE,
    PROFILES_DIR,
    PROXIES_FILE,
    ROOT_PATH,
    SETTINGS_FILE,
)
from antidetect.proxy import ProxyParser
from antidetect.structures import (
    Profile,
    Proxy,
    ProxyCheck,
    ProxyEntry,
    Settings,
    generate_short_id,
    utc_now,
)


class ProfileNotFoundError(LookupError):
    """
    No profile with this id or name.
    """


class ProxyNotFoundError(LookupError):
    """
    No saved proxy with this id.
    """


class DuplicateNameError(ValueError):
    """
    Another profile has this name.
    """


class DuplicateProxyError(ValueError):
    """
    Another saved proxy has this address.
    """


class Store:
    """
    Profiles, proxies and settings saved as JSON files in the data folder.
    """

    def __init__(self, data_path: Path):
        self.data_path: Path = data_path
        self.profiles_path: Path = data_path / PROFILES_DIR
        self.proxies_path: Path = data_path / PROXIES_FILE
        self.settings_path: Path = data_path / SETTINGS_FILE
        self.profile_by_id: dict[str, Profile] = {}
        self.proxy_by_id: dict[str, ProxyEntry] = {}
        self.settings: Settings = Settings()
        self.parser: ProxyParser = ProxyParser()

    @property
    def extensions_path(self) -> Path:
        """
        Return the folder of unpacked extensions that every profile loads.
        """
        if self.data_path == CHECKOUT_DATA_PATH:
            return CHECKOUT_EXTENSIONS_PATH

        return self.data_path / EXTENSIONS_DIR

    def list_extension_paths(self) -> list[str]:
        """
        Return the folders with manifest.json in the extensions folder.
        """
        if not self.extensions_path.is_dir():
            return []

        return [
            str(path.resolve())
            for path in sorted(self.extensions_path.iterdir())
            if (path / 'manifest.json').exists()
        ]

    @staticmethod
    def determine_data_path() -> Path:
        """
        Return $ANTIDETECT_HOME, user_data of a source checkout or ~/.antidetect-browser-solution.
        """
        env_path: str | None = os.environ.get(DATA_PATH_ENV)
        if env_path:
            return Path(env_path).expanduser().resolve()

        if (ROOT_PATH / 'main.py').exists():
            return CHECKOUT_DATA_PATH

        return Path.home() / HOME_DATA_DIR

    @staticmethod
    def write_atomic(path: Path, text: str):
        """
        Write a file through a temporary neighbour so a crash never leaves half of it.
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temp_name = tempfile.mkstemp(dir=path.parent, prefix='.tmp-')
        with os.fdopen(descriptor, 'w', encoding='utf-8') as temp_file:
            temp_file.write(text)
        os.replace(temp_name, path)

    def _load_profiles(self):
        """
        Load every profiles/<id>/profile.json, skipping broken files.
        """
        profile_paths: list[Path] = sorted(
            self.profiles_path.glob(f'*/{PROFILE_FILE}'),
        )
        for profile_path in profile_paths:
            try:
                raw_profile: JsonValue = json.loads(profile_path.read_text(encoding='utf-8'))
                if isinstance(raw_profile, dict):
                    raw_profile.setdefault('device_table', 1)
                profile: Profile = Profile.model_validate(raw_profile)

            except (ValueError, ValidationError):
                logger.exception('Skipping a broken profile file', path=str(profile_path))
                continue

            self.profile_by_id[profile.profile_id] = profile

    def _load_proxies(self):
        """
        Load proxies.json.
        """
        if not self.proxies_path.exists():
            return

        raw_entries: list[dict] = json.loads(self.proxies_path.read_text(encoding='utf-8'))
        for raw_entry in raw_entries:
            entry: ProxyEntry = ProxyEntry.model_validate(raw_entry)
            self.proxy_by_id[entry.proxy_id] = entry

    def load(self):
        """
        Load settings, profiles and proxies from the data folder.
        """
        self.profiles_path.mkdir(parents=True, exist_ok=True)
        if self.settings_path.exists():
            self.settings = Settings.model_validate_json(
                self.settings_path.read_text(encoding='utf-8'),
            )
        self._load_profiles()
        self._load_proxies()

    def save_settings(self, settings: Settings) -> Settings:
        """
        Save the shared settings.
        """
        self.settings = settings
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

    def find_profile(self, name: str) -> Profile | None:
        """
        Return the profile with this name in any case.
        """
        folded_name: str = name.strip().casefold()
        for profile in self.profile_by_id.values():
            if profile.name.casefold() == folded_name:
                return profile

        return None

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

    def generate_name(self, base: str) -> str:
        """
        Generate a free profile name: 'Profile' -> 'Profile 3'.
        """
        index: int = len(self.profile_by_id) + 1
        while self.find_profile(f'{base} {index}'):
            index += 1

        return f'{base} {index}'

    def determine_profile_path(self, profile: Profile) -> Path:
        """
        Return profiles/<id>, the folder with profile.json.
        """
        return self.profiles_path / profile.profile_id

    def determine_browser_path(self, profile: Profile) -> Path:
        """
        Return the Chrome user data folder of a profile.
        """
        if profile.data_dir:
            return Path(profile.data_dir)

        return self.determine_profile_path(profile) / BROWSER_DIR

    def has_browser_data(self, profile: Profile) -> bool:
        """
        Check if the browser of a profile started once: Chrome writes 'Local State' first.
        """
        return (self.determine_browser_path(profile) / 'Local State').exists()

    def save_profile(self, profile: Profile) -> Profile:
        """
        Save a new or changed profile.
        """
        namesake: Profile | None = self.find_profile(profile.name)
        if namesake and namesake.profile_id != profile.profile_id:
            raise DuplicateNameError(f'Profile {profile.name} exists already')

        profile_file: Path = self.determine_profile_path(profile) / PROFILE_FILE
        self.write_atomic(
            path=profile_file,
            text=profile.model_dump_json(indent=2),
        )
        self.profile_by_id[profile.profile_id] = profile

        return profile

    def update_profile(self, profile_id: str, changes: dict) -> Profile:
        """
        Apply field changes to a profile and save it.
        """
        profile: Profile = self.get_profile(profile_id)
        changed: Profile = Profile.model_validate(
            profile.model_dump() | changes,
        )

        return self.save_profile(changed)

    def mark_started(self, profile_id: str) -> Profile:
        """
        Save the time of the last start.
        """
        return self.update_profile(profile_id=profile_id, changes={'last_started_at': utc_now()})

    def clone_profile(self, profile_id: str) -> Profile:
        """
        Copy a profile without its browser data and tabs.
        """
        source: Profile = self.get_profile(profile_id)
        cloned_fields: dict = source.model_dump(include=CLONED_PROFILE_FIELDS)
        clone: Profile = Profile.model_validate(
            cloned_fields | {'name': self.generate_name(source.name)},
        )

        return self.save_profile(clone)

    @staticmethod
    def generate_fingerprint_changes(
        fingerprint_config: dict[str, JsonValue],
        seed: int,
    ) -> dict[str, JsonValue]:
        """
        Generate the fields of a new fingerprint with the Auto device of the newest table.
        """
        kept_config: dict[str, JsonValue] = {
            key: value
            for key, value in fingerprint_config.items()
            if key not in DEVICE_BOUND_KEYS
        }

        return {
            'seed': seed,
            'device': None,
            'device_table': DEVICE_TABLE,
            'fingerprint_config': kept_config,
        }

    def renew_fingerprint(self, profile_id: str, seed: int) -> Profile:
        """
        Give a profile a new seed and the Auto device of the newest table.
        """
        profile: Profile = self.get_profile(profile_id)
        changes: dict[str, JsonValue] = self.generate_fingerprint_changes(
            fingerprint_config=profile.fingerprint_config,
            seed=seed,
        )

        return self.update_profile(profile_id=profile_id, changes=changes)

    def detach_browser_data(self, profile_id: str) -> Path | None:
        """
        Move the own browser folder of a profile aside, forget its saved tabs and its 1.x folder.
        """
        profile: Profile = self.get_profile(profile_id)
        browser_path: Path = self.determine_profile_path(profile) / BROWSER_DIR
        old_path: Path | None = None
        if browser_path.exists():
            old_path = browser_path.with_name(f'{OLD_BROWSER_DIR_PREFIX}{generate_short_id()}')
            browser_path.rename(old_path)
        self.update_profile(
            profile_id=profile_id,
            changes={'data_dir': None, 'tabs': []},
        )

        return old_path

    def delete_profile(self, profile_id: str):
        """
        Delete a profile with its folder and keep browser data outside it.
        """
        profile: Profile = self.get_profile(profile_id)
        shutil.rmtree(self.determine_profile_path(profile), ignore_errors=True)
        self.profile_by_id.pop(profile.profile_id)

    def _save_proxies(self):
        """
        Write proxies.json.
        """
        raw_entries: list[dict] = [
            entry.model_dump(mode='json')
            for entry in self.proxy_by_id.values()
        ]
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
            raise ProxyNotFoundError(f'No proxy {proxy_id}')

        return entry

    def parse_proxy(self, entry: ProxyEntry) -> Proxy:
        """
        Parse the address of a saved proxy.
        """
        return self.parser.parse(entry.url)

    def add_proxies(
        self,
        proxies: list[Proxy],
        tags: list[str],
    ) -> list[ProxyEntry]:
        """
        Save new proxies and return the entries of all given ones, old ones included.
        """
        entry_by_proxy: dict[Proxy, ProxyEntry] = {
            self.parse_proxy(entry): entry
            for entry in self.proxy_by_id.values()
        }
        entries: list[ProxyEntry] = []
        for proxy in proxies:
            entry: ProxyEntry | None = entry_by_proxy.get(proxy)
            if not entry:
                entry = ProxyEntry(url=proxy.url, tags=tags)
                self.proxy_by_id[entry.proxy_id] = entry
                entry_by_proxy[proxy] = entry
            entries.append(entry)
        self._save_proxies()

        return entries

    def update_proxy(self, proxy_id: str, changes: dict) -> ProxyEntry:
        """
        Apply field changes to a saved proxy, without the check of its old address.
        """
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

            changed = changed.model_copy(update={'check': None})
        self.proxy_by_id[proxy_id] = changed
        self._save_proxies()

        return changed

    def save_proxy_check(self, proxy_id: str, check: ProxyCheck) -> ProxyEntry:
        """
        Save the result of a proxy check, keeping the last known location of a failed one.
        """
        entry: ProxyEntry = self.get_proxy(proxy_id)
        if not check.is_ok and entry.check and entry.check.geo:
            check = check.model_copy(update={'geo': entry.check.geo})

        return self.update_proxy(proxy_id=proxy_id, changes={'check': check})

    def delete_proxies(self, proxy_ids: list[str]):
        """
        Delete saved proxies and detach them from profiles.
        """
        deleted_ids: set[str] = set(proxy_ids)
        for profile in self.list_profiles():
            if profile.proxy_id in deleted_ids:
                self.update_profile(profile_id=profile.profile_id, changes={'proxy_id': None})
        for proxy_id in deleted_ids:
            self.proxy_by_id.pop(proxy_id, None)
        self._save_proxies()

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
