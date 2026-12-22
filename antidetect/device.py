import ctypes
import functools
import os
import re
import subprocess
import sys
from bisect import bisect_right
from collections import Counter
from itertools import accumulate

from pydantic import JsonValue

from antidetect.constants import (
    ABS_VERSION_SALT,
    ABS_WINDOWS_VERSIONS,
    AUDIO_SALT,
    AXES_TABLE,
    CAMERA_SALT,
    CPU_SALT,
    DEVICE_BASES_BY_PLATFORM,
    DEVICE_KEYS,
    DEVICE_MEMORY_CHOICES,
    DEVICE_PRESETS_BY_PLATFORM,
    DEVICE_SALT,
    DEVICE_TABLE,
    DISPLAY_SALT,
    DOCK_SALT,
    FINGERPRINT_PLATFORM_BY_SYSTEM,
    HOST_DEVICE,
    MAC_BASES,
    MAC_DOCK_WEIGHTS,
    MAC_EXTERNAL_DISPLAYS,
    MAC_GPU_FAMILIES,
    MAC_MENU_BARS_BY_VERSION,
    MAC_PANEL_LABEL,
    MAC_RELEASE_LAG_WEIGHTS,
    MAC_RELEASES_BY_VERSION,
    MEDIA_NAMES_BY_FORM,
    MEMORY_SALT,
    SEED_OFF_VALUES,
    VERSION_SALT,
)
from antidetect.structures import (
    BrowserKind,
    CpuShare,
    DeviceBase,
    DevicePreset,
    DeviceTraits,
    DisplayShare,
    FingerprintPlatform,
    MacBase,
    MediaNames,
    Profile,
    ShownDeviceKey,
    ShownTraits,
    generate_seed,
)


class MemoryStatus(ctypes.Structure):
    """
    MEMORYSTATUSEX of GlobalMemoryStatusEx on Windows.
    """
    _fields_ = [
        ('dwLength', ctypes.c_ulong),
        ('dwMemoryLoad', ctypes.c_ulong),
        ('ullTotalPhys', ctypes.c_ulonglong),
        ('ullAvailPhys', ctypes.c_ulonglong),
        ('ullTotalPageFile', ctypes.c_ulonglong),
        ('ullAvailPageFile', ctypes.c_ulonglong),
        ('ullTotalVirtual', ctypes.c_ulonglong),
        ('ullAvailVirtual', ctypes.c_ulonglong),
        ('ullAvailExtendedVirtual', ctypes.c_ulonglong),
    ]


class DisplayRect(ctypes.Structure):
    """
    CGRect of CGDisplayBounds on macOS.
    """
    _fields_ = [
        ('x', ctypes.c_double),
        ('y', ctypes.c_double),
        ('width', ctypes.c_double),
        ('height', ctypes.c_double),
    ]


class HostDevice:
    """
    Hardware of this computer the way Chrome shows it to pages.
    """

    @staticmethod
    @functools.cache
    def determine_cores() -> int:
        """
        Return navigator.hardwareConcurrency: Chrome on Linux counts only the CPUs of the process.
        """
        if sys.platform == 'linux':
            return len(os.sched_getaffinity(0))

        if sys.platform == 'darwin':
            return os.sysconf('SC_NPROCESSORS_CONF')

        return os.cpu_count() or 1

    @staticmethod
    @functools.cache
    def determine_memory_mb() -> int:
        """
        Return the physical memory in MiB, as base::SysInfo::AmountOfTotalPhysicalMemory of Chrome.
        """
        if sys.platform == 'win32':
            status: MemoryStatus = MemoryStatus()
            status.dwLength = ctypes.sizeof(MemoryStatus)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))

            return status.ullTotalPhys // 2 ** 20

        return os.sysconf('SC_PHYS_PAGES') * os.sysconf('SC_PAGE_SIZE') // 2 ** 20

    @staticmethod
    def round_device_memory(memory_mb: int) -> int:
        """
        Return navigator.deviceMemory in GB: 24576 -> 16, 49152 -> 32.
        """
        # Chrome rounds to the nearest power of two, the lower one on a tie, then clamps to 2..32 GB
        # on desktop (approximated_device_memory.cc).
        lower_mb: int = 1 << (memory_mb.bit_length() - 1)
        upper_mb: int = lower_mb * 2
        nearest_mb: int = upper_mb
        if memory_mb - lower_mb <= upper_mb - memory_mb:
            nearest_mb = lower_mb
        lowest_gb: int = DEVICE_MEMORY_CHOICES[0]
        highest_gb: int = DEVICE_MEMORY_CHOICES[-1]

        return min(max(nearest_mb // 1024, lowest_gb), highest_gb)

    @staticmethod
    @functools.cache
    def find_apple_chip() -> str | None:
        """
        Return the chip of a Mac on Apple silicon, the GPU name WebGL shows: 'Apple M2 Pro'.
        """
        if sys.platform != 'darwin':
            return None

        # Trap: platform.machine() of a Python built for Intel says 'x86_64' on Apple silicon too.
        # cron runs scripts with PATH=/usr/bin:/bin, without /usr/sbin.
        completed: subprocess.CompletedProcess[str] = subprocess.run(
            ['/usr/sbin/sysctl', '-n', 'machdep.cpu.brand_string'],
            capture_output=True,
            text=True,
            check=False,
        )
        chip: str = completed.stdout.strip()

        return chip if chip.startswith('Apple ') else None

    @staticmethod
    @functools.cache
    def find_mac_model() -> str | None:
        """
        Find the model of this Mac: 'MacBook Pro (16-inch, Nov 2024)' -> 'MacBook Pro 16'.
        """
        if sys.platform != 'darwin':
            return None

        completed: subprocess.CompletedProcess[str] = subprocess.run(
            ['/usr/sbin/ioreg', '-p', 'IODeviceTree', '-n', 'product', '-r', '-d', '1'],
            capture_output=True,
            text=True,
            check=False,
        )
        # "product-description" = <"MacBook Air (M1, 2020)">: the small MacBooks have no size.
        product: re.Match[str] | None = re.search(
            r'"product-description" = <"([\w ]+?) \((?:(\d+)-inch)?',
            completed.stdout,
        )
        if not product:
            return None

        name, size = product.groups()
        models: set[str] = {base.model for base in MAC_BASES}
        for model in (f'{name} {size}', name, f'{name} 13'):
            if model in models:
                return model

        return None

    @staticmethod
    @functools.cache
    def determine_macos_version() -> tuple[int, int, int]:
        """
        Return the version of macOS: '27.3' -> (27, 3, 0).
        """
        completed: subprocess.CompletedProcess[str] = subprocess.run(
            ['/usr/bin/sw_vers', '-productVersion'],
            capture_output=True,
            text=True,
            check=True,
        )
        numbers: list[int] = [int(number) for number in completed.stdout.strip().split('.')]
        major, minor, bugfix = [*numbers, 0, 0][:3]

        return major, minor, bugfix

    @staticmethod
    def determine_main_display() -> str:
        """
        Return the size of the display with the menu bar in points: '1512x982'.
        """
        core_graphics: ctypes.CDLL = ctypes.CDLL(
            '/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics',
        )
        core_graphics.CGDisplayBounds.restype = DisplayRect
        rect: DisplayRect = core_graphics.CGDisplayBounds(
            core_graphics.CGMainDisplayID(),
        )

        return f'{rect.width:.0f}x{rect.height:.0f}'

    @staticmethod
    def determine_menu_bar_height(display: str) -> int:
        """
        Return the height of the menu bar in this macOS: '1512x982' with a notch -> 33.
        """
        macos_version: int = HostDevice.determine_macos_version()[0]
        bars_version: int = max(
            version
            for version in MAC_MENU_BARS_BY_VERSION
            if version <= macos_version
        )
        height_by_display: dict[str, int] = MAC_MENU_BARS_BY_VERSION[
            bars_version
        ]

        return height_by_display.get(display, height_by_display['default'])


class DeviceCatalog:
    """
    Devices that the identity of abs claims in place of this computer.
    """

    def __init__(self):
        self.traits_by_key: dict[ShownDeviceKey, ShownTraits | None] = {}

    @staticmethod
    def generate_gpu_label(renderer: str) -> str:
        """
        Generate the short name of a GPU: 'ANGLE (Apple, ANGLE Metal Renderer: Apple M2, ...' ->
        'Apple M2'.
        """
        if not renderer.startswith('ANGLE (') or ', ' not in renderer:
            return renderer
        name: str = renderer.removeprefix('ANGLE (').split(', ', 1)[1]
        name = name.removeprefix('ANGLE Metal Renderer: ')
        for end in (' (0x', ', ', '/PCIe'):
            name = name.split(end, 1)[0]

        return name

    @staticmethod
    def _mix(seed: int, salt: int) -> int:
        """
        Mix a seed with a salt the way FingerprintConfig::Mix of abs does.
        """
        mask: int = (1 << 64) - 1
        shifted: int = salt + 0x9E3779B97F4A7C15 + ((seed << 6) & mask) + (seed >> 2)
        mixed: int = seed ^ (shifted & mask)
        mixed = ((mixed ^ (mixed >> 30)) * 0xBF58476D1CE4E5B9) & mask
        mixed = ((mixed ^ (mixed >> 27)) * 0x94D049BB133111EB) & mask

        return mixed ^ (mixed >> 31)

    def _draw_index(self, weights: list[int], seed: int, salt: int) -> int:
        """
        Return the index that a seed draws from weighted choices.
        """
        bounds: list[int] = list(accumulate(weights))
        point: int = self._mix(seed=seed, salt=salt) % bounds[-1]

        return bisect_right(bounds, point)

    @classmethod
    def draw_percent(cls, seed: int, salt: int) -> int:
        """
        Return a number of 0..99 that a seed draws.
        """
        return cls._mix(seed=seed, salt=salt) % 100

    def _draw_version(
        self,
        version_weights: dict[str, int],
        seed: int,
    ) -> str | None:
        """
        Draw a platformVersion: '19.0.0' is Windows 11 24H2 and later.
        """
        if not version_weights:
            return None

        index: int = self._draw_index(
            weights=list(version_weights.values()),
            seed=seed,
            salt=VERSION_SALT,
        )

        return list(version_weights)[index]

    def _draw_device(
        self,
        platform: FingerprintPlatform,
        seed: int,
    ) -> DevicePreset:
        """
        Draw the graphics card, processor, memory, screen and OS version of a PC.
        """
        bases: tuple[DeviceBase, ...] = DEVICE_BASES_BY_PLATFORM[platform]
        base_index: int = self._draw_index(
            weights=[base.weight for base in bases],
            seed=seed,
            salt=DEVICE_SALT,
        )
        base: DeviceBase = bases[base_index]
        cpu_index: int = self._draw_index(
            weights=[cpu.weight for cpu in base.cpus],
            seed=seed,
            salt=CPU_SALT,
        )
        cpu: CpuShare = base.cpus[cpu_index]
        memory_index: int = self._draw_index(
            weights=list(base.memory_weights.values()),
            seed=seed,
            salt=MEMORY_SALT,
        )
        memory_gb: int = list(base.memory_weights)[memory_index]
        display_index: int = self._draw_index(
            weights=[display.weight for display in base.displays],
            seed=seed,
            salt=DISPLAY_SALT,
        )
        display: DisplayShare = base.displays[display_index]
        gpu_label: str = self.generate_gpu_label(base.gpu_renderer)
        gpu_label = gpu_label.replace('(R)', '').replace('(TM)', '')

        return DevicePreset(
            name='',
            label=f'{base.form.title()} · {gpu_label} · {cpu.name}',
            gpu_renderer=base.gpu_renderer,
            hardware_concurrency=cpu.threads,
            device_memory=HostDevice.round_device_memory(memory_gb * 1024),
            screen_width=display.width,
            screen_height=display.height,
            weight=base.weight,
            table=AXES_TABLE,
            screen_scale=display.scale,
            platform_version=self._draw_version(
                version_weights=base.version_weights,
                seed=seed,
            ),
        )

    @staticmethod
    def _parse_chip_generation(gpu_name: str) -> str:
        """
        Parse the generation of a chip: 'Apple M4 Pro' -> 'M4', 'Apple A18 Pro' -> 'A18'.
        """
        return gpu_name.removeprefix('Apple ').split(' ', 1)[0]

    @staticmethod
    def _is_own_mac(platform: FingerprintPlatform) -> bool:
        """
        Check if a device is a Mac claimed on a Mac.
        """
        return platform is FingerprintPlatform.MACOS and sys.platform == 'darwin'

    @staticmethod
    def _list_other_memory(base: MacBase) -> dict[int, int]:
        """
        List the memory sizes that a page can tell from the memory of this Mac.
        """
        host_memory: int = HostDevice.round_device_memory(
            HostDevice.determine_memory_mb(),
        )

        return {
            memory_gb: weight
            for memory_gb, weight in base.memory_weights.items()
            if HostDevice.round_device_memory(memory_gb * 1024) != host_memory
        }

    def list_host_macs(self) -> tuple[MacBase, ...]:
        """
        List the Macs with the GPU family, the own display and about the cores of this Mac.
        """
        chip: str | None = HostDevice.find_apple_chip()
        host_model: str | None = HostDevice.find_mac_model()
        if not chip or not host_model:
            return ()

        host_generation: str = self._parse_chip_generation(chip)
        family: frozenset[str] = next(
            (chips for chips in MAC_GPU_FAMILIES if host_generation in chips),
            frozenset(),
        )
        host_cores: int = HostDevice.determine_cores()
        is_panel_host: bool = any(
            base.panel_displays
            for base in MAC_BASES
            if base.model == host_model
        )
        macs: list[MacBase] = []
        for base in MAC_BASES:
            is_other_model: bool = is_panel_host and base.model != host_model
            gpu_label: str = self.generate_gpu_label(base.gpu_renderer)
            generation: str = self._parse_chip_generation(gpu_label)
            if is_other_model or generation not in family:
                continue

            # A page sees how many workers run at once: on 14 cores the 12th worker of Chrome still
            # adds speed.
            core_weights: dict[int, int] = {
                cores: weight
                for cores, weight in base.core_weights.items()
                if 0.7 * host_cores <= cores <= 1.25 * host_cores
            }
            # Chrome shows deviceMemory 32 for 36, 48 and 64 GB: an M4 Max with the same cores is
            # this Mac.
            if gpu_label == chip and not self._list_other_memory(base):
                core_weights.pop(host_cores, None)
            if not core_weights:
                continue

            is_docked: bool = not is_panel_host and bool(base.panel_displays)
            if is_docked and base.model.startswith('iMac'):
                continue

            mac: MacBase = base._replace(core_weights=core_weights)

            # A Mac mini has an external display only. In the Chrome traffic a fifth of the
            # MacBooks are on one.
            if is_docked:
                mac = mac._replace(weight=base.weight // 5, panel_displays=())
            macs.append(mac)

        return tuple(macs)

    def _draw_mac(self, seed: int) -> DevicePreset:
        """
        Draw the model, cores, memory and display of a Mac like this one.
        """
        macs: tuple[MacBase, ...] = self.list_host_macs()
        base_index: int = self._draw_index(
            weights=[base.weight for base in macs],
            seed=seed,
            salt=DEVICE_SALT,
        )
        base: MacBase = macs[base_index]
        cores_index: int = self._draw_index(
            weights=list(base.core_weights.values()),
            seed=seed,
            salt=CPU_SALT,
        )
        cores: int = list(base.core_weights)[cores_index]
        gpu_label: str = self.generate_gpu_label(base.gpu_renderer)
        memory_weights: dict[int, int] = base.memory_weights
        if (
                gpu_label == HostDevice.find_apple_chip()
                and cores == HostDevice.determine_cores()
        ):
            memory_weights = self._list_other_memory(base)

        memory_index: int = self._draw_index(
            weights=list(memory_weights.values()),
            seed=seed,
            salt=MEMORY_SALT,
        )
        memory_gb: int = list(memory_weights)[memory_index]
        displays: tuple[DisplayShare, ...] = base.panel_displays
        if not base.model.startswith('iMac'):
            displays += MAC_EXTERNAL_DISPLAYS
        display_index: int = self._draw_index(
            weights=[display.weight for display in displays],
            seed=seed,
            salt=DISPLAY_SALT,
        )
        display: DisplayShare = displays[display_index]
        chip: str = gpu_label.removeprefix('Apple ')

        return DevicePreset(
            name='',
            label=f'{base.model} · {chip} · {memory_gb} GB',
            gpu_renderer=base.gpu_renderer,
            hardware_concurrency=cores,
            device_memory=HostDevice.round_device_memory(memory_gb * 1024),
            screen_width=display.width,
            screen_height=display.height,
            weight=base.weight,
            table=AXES_TABLE,
            screen_scale=display.scale,
            has_panel=display_index < len(base.panel_displays),
        )

    def determine_auto_device(
        self,
        platform: FingerprintPlatform,
        seed: int,
        table: int,
    ) -> DevicePreset:
        """
        Return the device that a seed draws for an OS from the devices of a table and older ones.
        """
        is_own_mac: bool = self._is_own_mac(platform)
        if table >= AXES_TABLE and is_own_mac and self.list_host_macs():
            return self._draw_mac(seed)

        if table >= AXES_TABLE and platform in DEVICE_BASES_BY_PLATFORM:
            return self._draw_device(platform=platform, seed=seed)

        presets: list[DevicePreset] = [
            preset
            for preset in DEVICE_PRESETS_BY_PLATFORM[platform]
            if preset.table <= table
        ]
        mixed: int = self._mix(seed=seed, salt=DEVICE_SALT)
        if all(preset.table == 1 for preset in presets):
            return presets[mixed % len(presets)]

        weights: list[int] = [preset.weight for preset in presets]

        index: int = self._draw_index(
            weights=weights,
            seed=seed,
            salt=DEVICE_SALT,
        )

        return presets[index]

    @staticmethod
    def find_device(platform: FingerprintPlatform, name: str) -> DevicePreset | None:
        """
        Find a device of an OS by its name.
        """
        for preset in DEVICE_PRESETS_BY_PLATFORM[platform]:
            if preset.name == name:
                return preset

        return None

    @staticmethod
    def find_platform(name: str) -> FingerprintPlatform | None:
        """
        Find the OS of a device by its name: 'windows-rtx-3060' -> windows, 'host' -> the own one.
        """
        if name == HOST_DEVICE:
            return FINGERPRINT_PLATFORM_BY_SYSTEM.get(sys.platform)

        for platform, presets in DEVICE_PRESETS_BY_PLATFORM.items():
            if any(preset.name == name for preset in presets):
                return platform

        return None

    @staticmethod
    def is_identity_enabled(profile: Profile) -> bool:
        """
        Check if abs takes the identity of a profile, for which it needs a seed.
        """
        if profile.browser is not BrowserKind.ABS:
            return False

        seed: JsonValue = profile.fingerprint_config.get('seed', profile.seed)
        if seed is None:
            return False

        return str(seed).lower() not in SEED_OFF_VALUES

    @staticmethod
    def determine_platform(profile: Profile) -> FingerprintPlatform:
        """
        Return the OS of the identity: the profile's own, else the one of this computer.
        """
        if profile.fingerprint_platform:
            return profile.fingerprint_platform

        return FINGERPRINT_PLATFORM_BY_SYSTEM.get(
            sys.platform,
            FingerprintPlatform.WINDOWS,
        )

    def determine_device(self, profile: Profile, platform: FingerprintPlatform) -> DevicePreset:
        """
        Return the device of a profile: the chosen one, else the one its seed draws.
        """
        if profile.device:
            preset: DevicePreset | None = self.find_device(platform=platform, name=profile.device)
            if preset:
                return preset

        return self.determine_auto_device(
            platform=platform,
            seed=profile.seed,
            table=profile.device_table,
        )

    def _find_shown_traits(
        self,
        profile: Profile,
        platform: FingerprintPlatform,
    ) -> ShownTraits | None:
        """
        Find the hardware of a claimed device, with its screen and with its OS, None for this Mac.
        """
        is_kept: bool = profile.device_table < AXES_TABLE
        is_host_shown: bool = is_kept or profile.device == HOST_DEVICE
        if (
                self._is_own_mac(platform)
                and (is_host_shown or not self.list_host_macs())
        ):
            return None

        preset: DevicePreset = self.determine_device(
            profile=profile,
            platform=platform,
        )
        hardware: DeviceTraits = (
            preset.gpu_renderer,
            preset.hardware_concurrency,
            preset.device_memory,
        )
        screen: DeviceTraits = (
            preset.screen_width,
            preset.screen_height,
            preset.screen_scale,
        )
        system_keys: dict[str, JsonValue] = self.generate_system_keys(
            profile=profile,
            platform=platform,
            headless=False,
        )
        system: DeviceTraits = (
            str(system_keys.get('platform_version')),
            str(system_keys.get('dock_height')),
        )

        return (
            hardware,
            hardware + screen,
            # A site sees the screen of this computer in a window: only the OS tells them apart.
            hardware + system,
        )

    def determine_traits(self, profile: Profile) -> ShownTraits | tuple[()]:
        """
        Return the claimed hardware of a profile from the cache, empty for this Mac.
        """
        platform: FingerprintPlatform = self.determine_platform(profile)
        key: ShownDeviceKey = (
            platform,
            profile.device,
            profile.device_table,
            profile.seed,
        )
        if key not in self.traits_by_key:
            self.traits_by_key[key] = self._find_shown_traits(
                profile=profile,
                platform=platform,
            )

        return self.traits_by_key[key] or ()

    def draw_seed(self, profile: Profile, others: list[Profile]) -> int:
        """
        Draw a seed whose device the fewest other profiles show.
        """
        # A site with Fingerprint Pro takes two profiles with one GPU, cores, memory and color depth
        # on one IP for one visitor, also when canvas, audio and the size of the screen differ.
        counts: Counter[DeviceTraits] = Counter()
        for other in others:
            counts.update(self.determine_traits(other))
        best_seed: int = 0
        best_rank: tuple[int, ...] = ()
        for _ in range(100):
            seed: int = generate_seed()
            draft: Profile = profile.model_copy(update={
                'seed': seed,
                'device': None,
                'device_table': DEVICE_TABLE,
            })
            rank: tuple[int, ...] = tuple(
                counts[traits]
                for traits in self.determine_traits(draft)
            )
            if not any(rank):
                return seed

            if not best_rank or rank < best_rank:
                best_seed, best_rank = seed, rank

        return best_seed

    def find_version(
        self,
        profile: Profile,
        platform: FingerprintPlatform,
    ) -> str | None:
        """
        Find the platformVersion of a profile: '10.0.0' is Windows 10, '19.0.0' Windows 11 24H2.
        """
        version: JsonValue = profile.fingerprint_config.get('platform_version')
        if isinstance(version, str):
            return version

        if platform is not FingerprintPlatform.WINDOWS:
            return None

        if profile.device_table < AXES_TABLE:
            index: int = self._mix(seed=profile.seed, salt=ABS_VERSION_SALT)

            return ABS_WINDOWS_VERSIONS[index % len(ABS_WINDOWS_VERSIONS)]

        preset: DevicePreset = self.determine_device(
            profile=profile,
            platform=platform,
        )
        if preset.platform_version:
            return preset.platform_version

        for base in DEVICE_BASES_BY_PLATFORM.get(platform, ()):
            if base.gpu_renderer == preset.gpu_renderer:
                return self._draw_version(
                    version_weights=base.version_weights,
                    seed=profile.seed,
                )

        return None

    def _draw_macos_version(self, seed: int) -> str:
        """
        Draw a release of the macOS version of this Mac, never a newer one: '27.0.1' on 27.2.
        """
        host_version: tuple[int, ...] = HostDevice.determine_macos_version()
        releases: list[tuple[int, ...]] = [
            release
            for release in MAC_RELEASES_BY_VERSION.get(host_version[0], ())
            if release < host_version
        ]
        releases.append(host_version)
        lag: int = self._draw_index(
            weights=MAC_RELEASE_LAG_WEIGHTS,
            seed=seed,
            salt=VERSION_SALT,
        )

        release: tuple[int, ...] = releases[-1 - min(lag, len(releases) - 1)]

        return '.'.join(str(number) for number in release)

    def generate_device_keys(
        self,
        profile: Profile,
        platform: FingerprintPlatform,
    ) -> dict[str, JsonValue]:
        """
        Generate the identity keys of the device of a profile under its own changes of them.
        """
        preset: DevicePreset = self.determine_device(
            profile=profile,
            platform=platform,
        )
        preset_values: dict[str, int | str] = preset._asdict()
        keys: dict[str, JsonValue] = {
            key: preset_values[key]
            for key in DEVICE_KEYS
        }
        for key in DEVICE_KEYS:
            if key in profile.fingerprint_config:
                keys[key] = profile.fingerprint_config[key]

        return keys

    def determine_cpu_tier(
        self,
        profile: Profile,
        platform: FingerprintPlatform,
    ) -> int:
        """
        Return the navigator.cpuPerformance of Chrome on the processor of a device, 2 to 4.
        """
        keys: dict[str, JsonValue] = self.generate_device_keys(
            profile=profile,
            platform=platform,
        )
        cores: int = int(keys['hardware_concurrency'])
        preset: DevicePreset = self.determine_device(
            profile=profile,
            platform=platform,
        )
        # Chrome 159, cpu_performance.cc: a Core i3-1115G4 with 4 threads is 2, a Ryzen or an N100
        # with 4 is 3, a Core Ultra or an Apple M with 8 is 4, any other processor up to 10 is 3.
        if cores > 10:
            return 4

        is_fast: bool = platform is FingerprintPlatform.MACOS or 'Core Ultra' in preset.label
        if cores >= 8 and is_fast:
            return 4

        if cores > 4 or 'Ryzen' in preset.label or 'Intel N' in preset.label:
            return 3

        return 2

    def _generate_media_names(
        self,
        preset: DevicePreset,
        platform: FingerprintPlatform,
        seed: int,
    ) -> dict[str, JsonValue]:
        """
        Generate the names of the camera, microphone and speakers of a PC.
        """
        form: str = 'laptop' if preset.is_laptop else 'desktop'
        names: MediaNames = MEDIA_NAMES_BY_FORM[platform][form]
        audio_point: int = self._mix(seed=seed, salt=AUDIO_SALT)
        microphone, speakers = names.audio[audio_point % len(names.audio)]
        camera_point: int = self._mix(seed=seed, salt=CAMERA_SALT)
        camera: str = names.cameras[camera_point % len(names.cameras)]

        return {
            'audioinput': [microphone],
            'audiooutput': [speakers],
            'videoinput': [camera],
        }

    def _generate_mac_media_names(
        self,
        preset: DevicePreset,
    ) -> dict[str, JsonValue]:
        """
        Generate the names of the camera, microphone and speakers of a Mac.
        """
        model: str = preset.label.split(' · ', 1)[0]
        name: str = re.sub(r' [\d.″]+$', '', model)
        microphone: str = f'{name} Microphone (Built-in)'
        camera: str = 'FaceTime HD Camera'
        gpu_name: str = self.generate_gpu_label(preset.gpu_renderer)
        generation: str = self._parse_chip_generation(gpu_name)
        # macOS 27 names the camera of a MacBook Pro with an M4 'MacBook Pro Camera'.
        is_renamed: bool = generation not in ('M1', 'M2', 'M3')
        if is_renamed and name in ('MacBook Air', 'MacBook Pro'):
            camera = f'{name} Camera'
        if name in ('Mac mini', 'Mac Studio'):
            microphone = camera = 'HD Pro Webcam C920 (046d:082d)'

        return {
            'audioinput': [microphone],
            'audiooutput': [f'{name} Speakers (Built-in)'],
            'videoinput': [camera],
        }

    def _generate_mac_display_keys(
        self,
        preset: DevicePreset,
    ) -> dict[str, JsonValue]:
        """
        Generate the menu bar, scale, colors and refresh rate of the display of a Mac.
        """
        display: str = 'default'
        if preset.has_panel:
            display = f'{preset.screen_width}x{preset.screen_height}'
        scale: float = 2.0 if preset.has_panel else 1.0
        # Chrome draws at 120 Hz on the own displays of the 14″ and 16″ MacBook Pro.
        is_fast: bool = preset.has_panel and preset.label.startswith(
            ('MacBook Pro 14', 'MacBook Pro 16'),
        )
        keys: dict[str, JsonValue] = {
            'menu_bar_height': HostDevice.determine_menu_bar_height(display),
            'force_device_scale_factor': preset.screen_scale or scale,
            'screen_refresh_rate': 120 if is_fast else 60,
            'color_depth': 30 if preset.has_panel else 24,
            'color_gamut': 'p3' if preset.has_panel else 'srgb',
            'hdr': preset.has_panel,
        }
        if preset.has_panel:
            keys['screen_label'] = MAC_PANEL_LABEL

        return keys

    def _generate_mac_keys(
        self,
        profile: Profile,
        headless: bool,
    ) -> dict[str, JsonValue]:
        """
        Generate the macOS version, Dock, power, sound, camera and headless display of a Mac.
        """
        preset: DevicePreset = self.determine_device(
            profile=profile,
            platform=FingerprintPlatform.MACOS,
        )
        dock_index: int = self._draw_index(
            weights=list(MAC_DOCK_WEIGHTS.values()),
            seed=profile.seed,
            salt=DOCK_SALT,
        )
        keys: dict[str, JsonValue] = {
            'platform_version': self._draw_macos_version(profile.seed),
            'dock_height': list(MAC_DOCK_WEIGHTS)[dock_index],
            'battery': 'desktop',
            'media_devices': self._generate_mac_media_names(preset),
        }
        if headless and 'screen_width' not in profile.fingerprint_config:
            keys |= self._generate_mac_display_keys(preset)

        return keys

    def generate_system_keys(
        self,
        profile: Profile,
        platform: FingerprintPlatform,
        headless: bool,
    ) -> dict[str, JsonValue]:
        """
        Generate the OS version, scale, camera, microphone and speakers of the device.
        """
        if self._is_own_mac(platform):
            return self._generate_mac_keys(profile=profile, headless=headless)

        preset: DevicePreset = self.determine_device(
            profile=profile,
            platform=platform,
        )
        keys: dict[str, JsonValue] = {}
        # Without names abs shows the camera and the microphone of this computer to a page that may
        # use them: 'MacBook Pro Microphone (Built-in)' on a Windows PC.
        if platform in MEDIA_NAMES_BY_FORM:
            keys['media_devices'] = self._generate_media_names(
                preset=preset,
                platform=platform,
                seed=profile.seed,
            )
        version: str | None = self.find_version(
            profile=profile,
            platform=platform,
        )
        if version:
            keys['platform_version'] = version
        # In a window Chrome draws text for the claimed scale, and the real display blurs it.
        is_own_screen: bool = 'screen_width' in profile.fingerprint_config
        if headless and preset.screen_scale and not is_own_screen:
            keys['force_device_scale_factor'] = preset.screen_scale

        return keys
