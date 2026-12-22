import sys
from collections import defaultdict

from antidetect.abs_install import AbsInstallation
from antidetect.browser import ChromeSetup
from antidetect.constants import DEVICE_KEYS
from antidetect.sticky import StickySessions
from antidetect.store import ProxyNotFoundError, Store
from antidetect.structures import (
    AlikeProfiles,
    BrowserKind,
    DeviceTraits,
    FingerprintPlatform,
    GeoInfo,
    Profile,
    ShownTraits,
)


class AlikeFinder:
    """
    Search for saved profiles that show sites the same device.
    """

    def __init__(self, store: Store, sticky: StickySessions):
        self.store: Store = store
        self.sticky: StickySessions = sticky
        self.auto_devices_by_platform: dict[
            FingerprintPlatform,
            set[DeviceTraits],
        ] = {}

    def _has_abs(self) -> bool:
        """
        Check if this computer runs abs: Chrome shows the real device in every profile.
        """
        return bool(
            AbsInstallation().determine_target()
            or self.store.settings.abs_path,
        )

    def _is_mac_replaced(self) -> bool:
        """
        Check if the abs in use shows another Mac than this one.
        """
        draft: Profile = Profile(name='', browser=BrowserKind.ABS)

        return ChromeSetup(self.store.settings).is_identity_native(draft)

    def _determine_claimed_device(self, profile: Profile) -> DeviceTraits:
        """
        Return the device that abs claims for a profile, empty for this computer.
        """
        traits: ShownTraits | tuple[()] = self.store.catalog.determine_traits(
            profile,
        )
        if not traits:
            return ()

        hardware, device, _ = traits
        platform: FingerprintPlatform = ChromeSetup.determine_platform(profile)
        # Fingerprint Pro gives Macs with one chip, cores and memory one 'visitor_id' on every
        # resolution of the screen.
        shown: DeviceTraits = (
            hardware
            if platform is FingerprintPlatform.MACOS
            else device
        )

        return tuple(
            str(profile.fingerprint_config.get(key, value))
            for key, value in zip(DEVICE_KEYS, shown, strict=False)
        )

    def _determine_device(
        self,
        profile: Profile,
        is_mac_replaced: bool,
    ) -> DeviceTraits:
        """
        Return the device that a profile shows, empty for this computer.
        """
        platform: FingerprintPlatform = ChromeSetup.determine_platform(profile)
        is_own_mac: bool = platform is FingerprintPlatform.MACOS and sys.platform == 'darwin'
        is_real: bool = is_own_mac and not is_mac_replaced
        if is_real or not ChromeSetup.is_identity_enabled(profile):
            return ()

        return self._determine_claimed_device(profile)

    def _list_auto_devices(
        self,
        platform: FingerprintPlatform,
    ) -> set[DeviceTraits]:
        """
        List the devices of a system that Auto draws on this computer.
        """
        if platform not in self.auto_devices_by_platform:
            drafts: list[Profile] = [
                Profile(name='', fingerprint_platform=platform, seed=seed)
                for seed in range(1, 200)
            ]
            self.auto_devices_by_platform[platform] = {
                self._determine_claimed_device(draft)
                for draft in drafts
            }

        return self.auto_devices_by_platform[platform]

    def _find_exit_ip(self, profile: Profile) -> str | None:
        """
        Find the last exit IP of a profile, '' for the own one of this computer.
        """
        if not profile.proxy_id:
            return ''

        try:
            geo: GeoInfo | None = self.sticky.determine_proxy(profile)[1]

        except ProxyNotFoundError:
            return None

        return geo.ip if geo else None

    def _count_free_devices(
        self,
        profiles: list[Profile],
        taken_devices: set[DeviceTraits],
        is_mac_replaced: bool,
    ) -> dict[FingerprintPlatform, int]:
        """
        Count the devices that nobody shows yet for each system of the profiles.
        """
        free_count_by_platform: dict[FingerprintPlatform, int] = {}
        for platform in set(map(ChromeSetup.determine_platform, profiles)):
            is_own_mac: bool = platform is FingerprintPlatform.MACOS and sys.platform == 'darwin'
            free_devices: set[DeviceTraits] = set()
            if is_mac_replaced or not is_own_mac:
                free_devices = (
                    self._list_auto_devices(platform)
                    - taken_devices
                    - {()}
                )
            free_count_by_platform[platform] = len(free_devices)

        return free_count_by_platform

    def _describe_group(
        self,
        profiles: list[Profile],
        is_real: bool,
        free_count_by_platform: dict[FingerprintPlatform, int],
    ) -> dict[str, AlikeProfiles]:
        """
        Describe the neighbours of the profiles of one device by the ids of the profiles.
        """
        profiles_by_ip: dict[str | None, list[Profile]] = defaultdict(list)
        for profile in profiles:
            profiles_by_ip[self._find_exit_ip(profile)].append(profile)
        # Chrome cannot leave the device of this computer, a profile on abs can.
        kept: Profile = next(
            (
                profile
                for profile in profiles
                if profile.browser is not BrowserKind.ABS
            ),
            profiles[0],
        )
        is_other_exit: bool | None = None if None in profiles_by_ip else False
        alike_by_id: dict[str, AlikeProfiles] = {}
        for exit_ip, neighbours in profiles_by_ip.items():
            is_exit_shared: bool = exit_ip is not None and len(neighbours) > 1
            is_group_narrowed: bool = is_exit_shared and not is_real
            group: list[Profile] = neighbours if is_group_narrowed else profiles
            for profile in neighbours:
                platform: FingerprintPlatform = ChromeSetup.determine_platform(
                    profile,
                )
                alike_by_id[profile.profile_id] = AlikeProfiles(
                    oldest=group[1] if profile is group[0] else group[0],
                    count=len(group) - 1,
                    free_count=free_count_by_platform[platform],
                    is_real=is_real,
                    is_exit_shared=is_exit_shared or is_other_exit,
                    is_kept=profile is kept,
                )

        return alike_by_id

    def find_all(self) -> dict[str, AlikeProfiles]:
        """
        Find the profiles that share their device with another one, by their ids.
        """
        profiles: list[Profile] = sorted(
            self.store.list_profiles(),
            key=lambda profile: profile.created_at,
        )
        is_mac_replaced: bool = self._is_mac_replaced()
        profiles_by_device: dict[DeviceTraits, list[Profile]] = defaultdict(
            list,
        )
        for profile in profiles:
            device: DeviceTraits = self._determine_device(
                profile=profile,
                is_mac_replaced=is_mac_replaced,
            )
            profiles_by_device[device].append(profile)
        groups: dict[DeviceTraits, list[Profile]] = {
            device: group
            for device, group in profiles_by_device.items()
            if len(group) > 1
        }
        if not self._has_abs():
            groups.pop((), None)
        free_count_by_platform: dict[
            FingerprintPlatform,
            int,
        ] = self._count_free_devices(
            profiles=[
                profile
                for group in groups.values()
                for profile in group
            ],
            taken_devices=set(profiles_by_device),
            is_mac_replaced=is_mac_replaced,
        )
        alike_by_id: dict[str, AlikeProfiles] = {}
        for device, group in groups.items():
            alike_by_id |= self._describe_group(
                profiles=group,
                is_real=not device,
                free_count_by_platform=free_count_by_platform,
            )

        return alike_by_id

    def find_seed(self, profile: Profile) -> int | None:
        """
        Find a seed whose device no other profile shows, None when this computer has no more.
        """
        is_mac_replaced: bool = self._is_mac_replaced()
        device_by_id: dict[str, DeviceTraits] = {
            other.profile_id: self._determine_device(
                profile=other,
                is_mac_replaced=is_mac_replaced,
            )
            for other in self.store.list_profiles()
            if other.profile_id != profile.profile_id
        }
        # A profile on Chrome has a seed too, but nobody sees its device.
        seed: int = self.store.catalog.draw_seed(
            profile=profile,
            others=[
                self.store.get_profile(profile_id)
                for profile_id, device in device_by_id.items()
                if device
            ],
        )
        draft: Profile = profile.model_copy(
            update=self.store.generate_fingerprint_changes(
                fingerprint_config=profile.fingerprint_config,
                seed=seed,
            ),
        )
        device: DeviceTraits = self._determine_device(
            profile=draft,
            is_mac_replaced=is_mac_replaced,
        )

        return seed if device and device not in device_by_id.values() else None
