import sys

from pydantic import JsonValue

from antidetect.browser import ChromeSetup
from antidetect.constants import (
    DEVICE_BOUND_KEYS,
    DEVICE_TABLE,
    EMPTIED_PROFILE_FIELDS,
    FINGERPRINT_PLATFORM_BY_SYSTEM,
    GIVEN_PROFILE_FIELDS,
    HIDDEN_PASSWORD_TEXT,
    ONLY_ABS_FINGERPRINT_TEXT,
    PROXY_FORMATS_HINT,
)
from antidetect.device import DeviceCatalog
from antidetect.extensions import ExtensionCatalog
from antidetect.profile_templates import ProfileTemplates
from antidetect.proxy import ProxyFormatError
from antidetect.store import Store
from antidetect.structures import (
    BrowserKind,
    FingerprintPlatform,
    PastedProxy,
    Profile,
    ProfileFields,
    ProfileTemplate,
    ProxyEntry,
)


class IdentityConflictError(ValueError):
    """
    Browser, OS and device of a profile that contradict each other.
    """


class ProfileNameError(ValueError):
    """
    Name that a profile cannot have.
    """


class ProfileWriter:
    """
    Profiles made and changed by a program, with the rules of the editor.
    """

    def __init__(self, store: Store):
        self.store: Store = store
        self.extensions: ExtensionCatalog = ExtensionCatalog(store)
        self.templates: ProfileTemplates = ProfileTemplates(store)

    @staticmethod
    def _parse_name(name: str) -> str:
        """
        Return a name without spaces around it, refuse an empty and a long one.
        """
        stripped: str = name.strip()
        if not stripped:
            raise ProfileNameError('Give the profile a name')

        if len(stripped) > 200:
            raise ProfileNameError('The name of a profile has at most 200 characters')

        return stripped

    @staticmethod
    def _determine_browser(fields: ProfileFields) -> BrowserKind | None:
        """
        Return the given browser, or abs for the fields that only abs has.
        """
        is_identity_given: bool = any((
            fields.os,
            fields.device,
            fields.seed,
            fields.fingerprint_config,
        ))
        if not is_identity_given:
            return fields.browser

        if fields.browser not in (None, BrowserKind.ABS):
            raise IdentityConflictError(
                'Only ABS takes os, device, seed and fingerprint_config, '
                f'not {fields.browser.value}',
            )

        return BrowserKind.ABS

    @staticmethod
    def _determine_platform(
        fields: ProfileFields,
    ) -> FingerprintPlatform | None:
        """
        Return the OS of the given device, which another given OS contradicts, else the given OS.
        """
        if not fields.device:
            return fields.os

        platform: FingerprintPlatform | None = DeviceCatalog.find_platform(
            fields.device,
        )
        if not platform:
            raise IdentityConflictError(
                f'ABS has no device "{fields.device}": GET /api/devices lists them',
            )

        if fields.os not in (None, platform):
            raise IdentityConflictError(
                f'{fields.device} is a {platform.value} device, not {fields.os.value}',
            )

        return platform

    def _generate_identity(
        self,
        fields: ProfileFields,
        profile: Profile,
    ) -> dict[str, object]:
        """
        Generate the OS, device, seed and own keys of a profile, without those of its old device.
        """
        given_names: set[str] = fields.model_fields_set
        own_platform: FingerprintPlatform | None = (
            FINGERPRINT_PLATFORM_BY_SYSTEM.get(sys.platform)
        )
        platform: FingerprintPlatform | None = profile.fingerprint_platform
        if 'os' in given_names or fields.device:
            platform = self._determine_platform(fields)
        device: str | None = profile.device
        if 'device' in given_names:
            device = fields.device
        shown_platform: FingerprintPlatform | None = platform or own_platform
        if device and DeviceCatalog.find_platform(device) is not shown_platform:
            device = None
        is_seed_new: bool = fields.seed not in (None, profile.seed)
        catalog: DeviceCatalog = self.store.catalog
        if is_seed_new and 'device' not in given_names and catalog.is_pc_drawn(profile):
            device = None
        changes: dict[str, object] = {
            'fingerprint_platform': platform,
            'device': device,
        }
        old_platform: FingerprintPlatform | None = (
            profile.fingerprint_platform or own_platform
        )
        is_device_new: bool = (
            (shown_platform, device) != (old_platform, profile.device)
            or (is_seed_new and not device)
        )
        if is_device_new:
            changes['device_table'] = DEVICE_TABLE
        if fields.seed is not None:
            changes['seed'] = fields.seed
        if is_device_new and not device:
            changes['device'] = catalog.find_drawn_pc(
                profile.model_copy(update=changes),
            )
        config: dict[str, JsonValue] = profile.fingerprint_config
        if fields.fingerprint_config is not None:
            config = ChromeSetup.parse_fingerprint_config(
                fields.fingerprint_config,
            )
        elif is_device_new:
            config = {
                key: value
                for key, value in config.items()
                if key not in DEVICE_BOUND_KEYS
            }
        changes['fingerprint_config'] = config

        return changes

    def _generate_changes(
        self,
        fields: ProfileFields,
        profile: Profile,
    ) -> dict[str, object]:
        """
        Generate the changed fields of a profile except its browser, name and proxy.
        """
        changes: dict[str, object] = fields.model_dump(
            include=GIVEN_PROFILE_FIELDS,
            exclude_none=True,
        )
        changes |= fields.model_dump(
            include=EMPTIED_PROFILE_FIELDS,
            exclude_unset=True,
        )
        if 'extension_names' in fields.model_fields_set:
            changes = self.extensions.choose(fields.extension_names) | changes
        elif (
                fields.extensions
                and profile.extension_names == []
                and profile.extensions_left_out is None
        ):
            # A script for the API of 3.0.1 has only the switch: it loads the shared ones again.
            changes['extension_names'] = None
        if 'window' in fields.model_fields_set:
            changes['window_width'] = fields.window.width if fields.window else None
            changes['window_height'] = fields.window.height if fields.window else None
        changes |= self._generate_identity(fields=fields, profile=profile)

        return {
            name: value
            for name, value in changes.items()
            if value != getattr(profile, name)
            or name == 'seed'
        }

    def parse_proxy(self, text: str) -> PastedProxy:
        """
        Parse the address of a proxy, refuse one with the password that an answer has hidden.
        """
        try:
            pasted: PastedProxy = self.store.parser.parse_line(text)

        except ProxyFormatError as error:
            raise ProxyFormatError(f'{error}. {PROXY_FORMATS_HINT}') from error

        if pasted.proxy.password == '***':
            raise ProxyFormatError(HIDDEN_PASSWORD_TEXT)

        return pasted

    def _take_proxy(self, text: str | None, is_throwaway: bool) -> str | None:
        """
        Return the id of a saved proxy by this id or by its address, saving a new address.
        """
        stripped: str = (text or '').strip()
        if not stripped or stripped in self.store.proxy_by_id:
            return stripped or None

        entries: list[ProxyEntry] = self.store.add_pasted(
            pasted=[self.parse_proxy(stripped)],
            tags=[],
            is_throwaway=is_throwaway,
        )

        return entries[0].proxy_id

    def draw_seed(self, profile: Profile) -> int:
        """
        Draw the seed of a new fingerprint of a profile, only abs has one.
        """
        if profile.browser is not BrowserKind.ABS:
            raise IdentityConflictError(
                ONLY_ABS_FINGERPRINT_TEXT.format(
                    profile=profile.name,
                    browser=profile.browser.value,
                ),
            )

        return self.store.draw_seed(profile)

    def clone_profile(
        self,
        profile: Profile,
        name: str | None = None,
    ) -> Profile:
        """
        Copy a profile without its browser data and tabs, under a given name or the next number.
        """
        if name is not None:
            name = self._parse_name(name)
            self.store.check_name(name=name, profile_id='')
        clone: Profile = self.store.clone_profile(profile.profile_id)
        if not name:
            return clone

        return self.store.update_profile(
            profile_id=clone.profile_id,
            changes={'name': name},
        )

    def generate_profile(
        self,
        name: str | None,
        fields: ProfileFields,
        is_throwaway: bool = False,
        template: ProfileTemplate | None = None,
        moved_from: str = '',
        needs_proxy: bool = False,
    ) -> Profile:
        """
        Generate a new profile and save only its proxy, one without a name is called by its id.
        """
        browser: BrowserKind | None = self._determine_browser(fields)
        settings: dict[str, object] = {}
        if template:
            settings = self.templates.generate_settings(template)
            browser = browser or template.browser
        setup: ChromeSetup = ChromeSetup(self.store.settings)
        draft: Profile = Profile.model_validate(
            settings | {
                'name': '' if name is None else self._parse_name(name),
                'browser': browser or setup.determine_default_browser(),
                'throwaway': is_throwaway,
                'moved_from': moved_from,
                'needs_proxy': needs_proxy,
            },
        )
        if not draft.name:
            draft.name = f'Throwaway {draft.profile_id}'
        changes: dict[str, object] = self._generate_changes(
            fields=fields,
            profile=draft,
        )
        self.store.check_name(name=draft.name, profile_id=draft.profile_id)
        changes['proxy_id'] = self._take_proxy(
            text=fields.proxy,
            is_throwaway=is_throwaway,
        )
        given_fields: dict[str, object] = draft.model_dump(exclude_unset=True)
        given_fields['profile_id'] = draft.profile_id

        return Profile.model_validate(given_fields | changes)

    def create_profile(
        self,
        name: str | None,
        fields: ProfileFields,
        is_throwaway: bool = False,
    ) -> Profile:
        """
        Save a new profile with its proxy.
        """
        return self.store.save_profile(
            self.generate_profile(
                name=name,
                fields=fields,
                is_throwaway=is_throwaway,
            ),
        )

    def change_profile(
        self,
        profile: Profile,
        fields: ProfileFields,
        name: str | None = None,
        is_kept: bool = False,
    ) -> Profile:
        """
        Save the given fields of a profile, an open browser takes them at its next start.
        """
        changes: dict[str, object] = self._generate_changes(
            fields=fields,
            profile=profile,
        )
        browser: BrowserKind | None = self._determine_browser(fields)
        if browser:
            changes['browser'] = browser
        if name is not None:
            changes['name'] = self._parse_name(name)
            self.store.check_name(
                name=changes['name'],
                profile_id=profile.profile_id,
            )
        if profile.throwaway and is_kept:
            changes['throwaway'] = False
        if 'proxy' in fields.model_fields_set:
            changes['proxy_id'] = self._take_proxy(
                text=fields.proxy,
                is_throwaway=profile.throwaway,
            )
        if not changes:
            return profile

        return self.store.update_profile(
            profile_id=profile.profile_id,
            changes=changes,
        )
