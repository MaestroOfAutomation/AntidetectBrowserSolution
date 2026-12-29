import pickle
from pathlib import Path

from loguru import logger

from antidetect.constants import (
    LEGACY_PICKLE_FILE,
    LEGACY_STATE_FILE,
    LEGACY_TAG,
    UNCONVERTED_PROXY_ID,
)
from antidetect.legacy.unpickler import LegacyObject, LegacyUnpickler
from antidetect.proxy import ProxyFormatError
from antidetect.store import Store
from antidetect.structures import (
    LegacyInfo,
    LegacyState,
    Profile,
    Proxy,
    ProxyEntry,
)

# One wrong byte in profiles.pkl: UnicodeDecodeError 'invalid start byte', TypeError 'list indices
# must be integers or slices, not str'.
PICKLE_ERRORS: tuple[type[Exception], ...] = (
    pickle.UnpicklingError,
    AttributeError,
    EOFError,
    MemoryError,
    OverflowError,
    TypeError,
    ValueError,
)


class LegacyConverter:
    """
    Converter of 1.x profiles into 2.0 profiles that leaves the 1.x files untouched.
    """

    def __init__(self, store: Store):
        self.store: Store = store
        self.pickle_path: Path = store.data_path / LEGACY_PICKLE_FILE
        self.state_path: Path = store.data_path / LEGACY_STATE_FILE

    @staticmethod
    def _extract_fields(legacy_object: object) -> dict:
        """
        Extract the fields of a 1.x object, empty for None.
        """
        if isinstance(legacy_object, LegacyObject):
            return vars(legacy_object)

        return {}

    @staticmethod
    def _generate_server(proxy_fields: dict) -> str | None:
        """
        Generate the address of the 1.x Proxy(server='socks5://1.2.3.4', port=1080, ...).
        """
        if not proxy_fields.get('server'):
            return None

        scheme, _, host = proxy_fields['server'].rpartition('://')

        return f'{scheme or "http"}://{host}:{proxy_fields["port"]}'

    def _save_proxy(self, server: str, proxy_fields: dict) -> str:
        """
        Save a 1.x proxy into the pool and return its id.
        """
        # 1.x split 'socks5:host:port:user:pass' on ':': a password may hold '@', '/', '#' or '%'.
        proxy: Proxy = self.store.parser.parse(server)._replace(
            username=proxy_fields['username'],
            password=proxy_fields['password'],
        )
        proxy_entries: list[ProxyEntry] = self.store.add_proxies(
            proxies=[proxy],
            tags=[LEGACY_TAG],
        )

        return proxy_entries[0].proxy_id

    def _parse_identity(self, raw_fingerprint: object) -> LegacyInfo:
        """
        Parse the browserforge fingerprint a 1.x profile pretended to have.
        """
        fingerprint_fields: dict = self._extract_fields(raw_fingerprint)
        navigator_fields: dict = self._extract_fields(fingerprint_fields.get('navigator'))
        screen_fields: dict = self._extract_fields(fingerprint_fields.get('screen'))

        return LegacyInfo(
            user_agent=navigator_fields.get('userAgent', ''),
            platform=navigator_fields.get('platform', ''),
            screen_width=screen_fields.get('width'),
            screen_height=screen_fields.get('height'),
        )

    def _load_state(self) -> LegacyState:
        """
        Load the names converted on earlier starts, none from a broken file.
        """
        try:
            return LegacyState.model_validate_json(self.state_path.read_bytes())

        except (FileNotFoundError, ValueError):
            return LegacyState()

    def _load_legacy_profiles(self) -> dict[str, object]:
        """
        Load profiles.pkl of 1.x: profile name -> profile_manager.structures.Profile.
        """
        with self.pickle_path.open('rb') as pickle_file:
            return LegacyUnpickler(pickle_file).load()

    def _convert_profile(self, name: str, legacy_profile: object) -> Profile:
        """
        Create a 2.0 profile with the proxy, tabs and browser data of a 1.x profile.
        """
        profile_fields: dict = self._extract_fields(legacy_profile)
        proxy_fields: dict = self._extract_fields(profile_fields.get('proxy'))
        server: str | None = self._generate_server(proxy_fields)
        proxy_id: str | None = None
        notes: str = ''
        if server:
            try:
                proxy_id = self._save_proxy(
                    server=server,
                    proxy_fields=proxy_fields,
                )

            except ProxyFormatError as error:
                logger.warning(
                    'Skipping a 1.x proxy',
                    profile=name,
                    error=str(error),
                )
                proxy_id = UNCONVERTED_PROXY_ID
                notes = f'1.x proxy {server} is not converted: {error}'

        browser_path: Path = self.store.data_path / name
        if self.store.find_profile(name):
            name = self.store.generate_name(name)
        profile: Profile = Profile(
            name=name,
            proxy_id=proxy_id,
            tags=[LEGACY_TAG],
            notes=notes,
            tabs=list(profile_fields.get('page_urls', [])),
            data_dir=str(browser_path) if browser_path.is_dir() else None,
            legacy=self._parse_identity(profile_fields.get('fingerprint')),
        )

        return self.store.save_profile(profile)

    def _find_converted_profiles(self) -> dict[str, Profile]:
        """
        Find the profiles made of 1.x ones by their old names, '.../user_data/work' -> 'work'.
        """
        return {
            Path(profile.data_dir or profile.name).name: profile
            for profile in self.store.profile_by_id.values()
            if profile.legacy
        }

    def _convert_missing(
        self,
        legacy_by_name: dict[str, object],
    ) -> list[Profile]:
        """
        Convert the 1.x profiles that no start has converted and return the new profiles.
        """
        state: LegacyState = self._load_state()
        profile_by_old_name: dict[
            str,
            Profile,
        ] = self._find_converted_profiles()
        converted: list[Profile] = []
        for name, legacy_profile in legacy_by_name.items():
            if name in state.profile_id_by_name:
                continue

            profile: Profile | None = profile_by_old_name.get(name)
            try:
                if not profile:
                    profile = self._convert_profile(
                        name=name,
                        legacy_profile=legacy_profile,
                    )

            except Exception:
                logger.exception('Failed to convert a 1.x profile', profile=name)
                continue

            state.profile_id_by_name[name] = profile.profile_id
            converted.append(profile)

        if not converted:
            return []

        self.store.write_atomic(
            path=self.state_path,
            text=state.model_dump_json(indent=2),
        )
        legacy_converted: int = self.store.settings.legacy_converted + len(
            converted,
        )
        self.store.update_settings({'legacy_converted': legacy_converted})
        logger.info('Converted 1.x profiles', count=len(converted), path=str(self.pickle_path))

        return converted

    def convert(self) -> list[Profile]:
        """
        Convert the 1.x profiles not converted yet and return the new profiles.
        """
        if not self.pickle_path.exists():
            return []

        # 1.x saved with pickle.dump(profiles, open('profiles.pkl', 'wb')): a crash cut the file.
        try:
            legacy_by_name: dict[str, object] = self._load_legacy_profiles()

        except PICKLE_ERRORS as error:
            logger.error(
                'Skipping unreadable 1.x profiles',
                path=str(self.pickle_path),
                error=str(error),
            )
            return []

        with self.store.lock_folder():
            return self._convert_missing(legacy_by_name)
