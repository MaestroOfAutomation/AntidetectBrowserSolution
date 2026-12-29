import sys

from pydantic import JsonValue

from antidetect.browser import ChromeSetup
from antidetect.constants import FINGERPRINT_PLATFORM_BY_SYSTEM, SCREEN_KEYS
from antidetect.device import DeviceCatalog, HostDevice
from antidetect.structures import (
    FingerprintPlatform,
    HostDisplay,
    Profile,
    Settings,
    ShownIdentity,
)


class MovedIdentity:
    """
    Device of an ABS profile that sites go on seeing after a move to another computer.
    """

    def __init__(self, settings: Settings):
        self.setup: ChromeSetup = ChromeSetup(settings)
        self.catalog: DeviceCatalog = DeviceCatalog()

    @staticmethod
    def _generate_real_screen() -> dict[str, JsonValue]:
        """
        Generate the keys of the display of this Mac, nothing when it is not known.
        """
        display: HostDisplay | None = HostDevice.find_host_display()
        if not display:
            return {}

        return {
            'screen_width': display.width,
            'screen_height': display.height,
            **DeviceCatalog.generate_host_display_keys(display),
        }

    def find_identity(self, profile: Profile) -> ShownIdentity | None:
        """
        Find the device that a profile shows sites here, None when they see this computer.
        """
        platform: FingerprintPlatform | None = (
            self.setup.determine_device_platform(profile)
        )
        if not platform or not self.setup.is_identity_enabled(profile):
            return None

        headless: bool = profile.last_started_headless
        keys: dict[str, JsonValue] = self.catalog.generate_device_keys(
            profile=profile,
            platform=platform,
        )
        keys |= self.catalog.generate_system_keys(
            profile=profile,
            platform=platform,
            headless=headless,
        )
        is_real_screen: bool = not self.setup.determine_screen(
            profile=profile,
            headless=headless,
        )
        if is_real_screen:
            keys = {
                key: value
                for key, value in keys.items()
                if key not in SCREEN_KEYS
            }
            keys |= self._generate_real_screen()

        return ShownIdentity(platform=platform, keys=keys)

    def keep(self, profile: Profile, identity: ShownIdentity) -> Profile:
        """
        Give a moved profile own keys where this computer would show sites something else.
        """
        platform_here: FingerprintPlatform | None = (
            FINGERPRINT_PLATFORM_BY_SYSTEM.get(sys.platform)
        )
        is_own_platform: bool = identity.platform is platform_here
        if not is_own_platform:
            profile = profile.model_copy(
                update={'fingerprint_platform': identity.platform},
            )
        here: ShownIdentity | None = self.find_identity(profile)
        keys_here: dict[str, JsonValue] = here.keys if here else {}
        # Chrome with a window on macOS shows the size of the real display in full screen.
        is_real_screen: bool = is_own_platform and not profile.claims_screen
        changed_keys: dict[str, JsonValue] = {
            key: value
            for key, value in identity.keys.items()
            if keys_here.get(key) != value
            and not (is_real_screen and key in SCREEN_KEYS)
        }

        return profile.model_copy(update={
            'fingerprint_config': changed_keys | profile.fingerprint_config,
        })
