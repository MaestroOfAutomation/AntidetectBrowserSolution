import ctypes
import functools
import locale
import os
import re
import subprocess
import sys
from bisect import bisect_right
from collections import Counter
from itertools import accumulate
from pathlib import Path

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
    DISCRETE_GPU_PATTERN,
    DISPLAY_SALT,
    DOCK_SALT,
    FINGERPRINT_PLATFORM_BY_SYSTEM,
    FULL_HEAP_MEMORY_MB,
    GPU_GENERATIONS_BY_VENDOR,
    GPU_VENDOR_BY_ID,
    HOST_DEVICE,
    LINUX_PANEL_TABLE,
    MAC_BASES,
    MAC_DOCK_WEIGHTS,
    MAC_EXTERNAL_DISPLAYS,
    MAC_GPU_FAMILIES,
    MAC_GPU_RENDERER,
    MAC_MEDIA_TABLE,
    MAC_MENU_BARS_BY_VERSION,
    MAC_PANEL_LABEL,
    MAC_RELEASE_LAG_WEIGHTS,
    MAC_RELEASES_BY_VERSION,
    MEDIA_NAMES_BY_FORM,
    MEMORY_SALT,
    PC_CODEC_WARNING,
    PC_FORM_WARNING,
    PC_PARTS_TABLE,
    PC_UNKNOWN_WARNING,
    PC_VENDOR_WARNING,
    SEED_OFF_VALUES,
    TASKBAR_HEIGHT_BY_PLATFORM,
    VERSION_SALT,
)
from antidetect.structures import (
    BrowserKind,
    CpuShare,
    DeviceBase,
    DevicePreset,
    DeviceTraits,
    DisplayCard,
    DisplayShare,
    DrawnMac,
    FingerprintPlatform,
    HostDisplay,
    MacBase,
    MediaNames,
    Profile,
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


class DisplayAdapter(ctypes.Structure):
    """
    DISPLAY_DEVICEW of EnumDisplayDevicesW on Windows.
    """
    _fields_ = [
        ('cb', ctypes.c_uint32),
        ('DeviceName', ctypes.c_wchar * 32),
        ('DeviceString', ctypes.c_wchar * 128),
        ('StateFlags', ctypes.c_uint32),
        ('DeviceID', ctypes.c_wchar * 128),
        ('DeviceKey', ctypes.c_wchar * 128),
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
    def has_gpu() -> bool:
        """
        Check if Linux has a graphics card: '/dev/dri/renderD128', '/dev/nvidia0' in a container.
        """
        if sys.platform != 'linux':
            return True

        devices: Path = Path('/dev')

        return any(devices.glob('dri/renderD*')) or any(devices.glob('nvidia[0-9]*'))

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
    def _list_display_cards(flag: int) -> list[DisplayCard]:
        """
        List the graphics cards of the displays with a flag of EnumDisplayDevicesW on Windows.
        """
        if sys.platform != 'win32':
            return []

        cards: list[DisplayCard] = []
        adapter: DisplayAdapter = DisplayAdapter()
        adapter.cb = ctypes.sizeof(DisplayAdapter)
        index: int = 0
        while ctypes.windll.user32.EnumDisplayDevicesW(
            None,
            index,
            ctypes.byref(adapter),
            0,
        ):
            # 'PCI\VEN_10DE&DEV_2882&SUBSYS_...'
            device_id: str = adapter.DeviceID.upper()
            vendor_id: str = device_id.partition('VEN_')[2][:4]
            if adapter.StateFlags & flag and vendor_id in GPU_VENDOR_BY_ID:
                cards.append(DisplayCard(
                    vendor=GPU_VENDOR_BY_ID[vendor_id],
                    card_id=device_id.partition('DEV_')[2][:4],
                    name=adapter.DeviceString,
                ))
            index += 1

        return cards

    @staticmethod
    @functools.cache
    def find_display_cards() -> frozenset[tuple[str, str]]:
        """
        Find the vendor and the PCI number of the graphics cards with a display on Windows:
        {('NVIDIA', '2882')}.
        """
        # Windows API: DISPLAY_DEVICE_ATTACHED_TO_DESKTOP is 1.
        return frozenset(
            (card.vendor, card.card_id)
            for card in HostDevice._list_display_cards(1)
        )

    @staticmethod
    @functools.cache
    def find_main_card() -> DisplayCard | None:
        """
        Find the graphics card of the main display on Windows, which draws the pages of Chrome.
        """
        # Windows API: DISPLAY_DEVICE_PRIMARY_DEVICE is 4.
        return next(iter(HostDevice._list_display_cards(4)), None)

    @staticmethod
    @functools.cache
    def is_laptop() -> bool:
        """
        Check if this Windows PC is a laptop or a tablet.
        """
        # Windows API: POWER_PLATFORM_ROLE_V2 is 2, PlatformRoleMobile is 2 and PlatformRoleSlate
        # is 8.
        return ctypes.windll.powrprof.PowerDeterminePlatformRoleEx(2) in {2, 8}

    @staticmethod
    @functools.cache
    def determine_display_language() -> str:
        """
        Return the display language of Windows, which names its sound devices: 'ru-RU'.
        """
        language_id: int = ctypes.windll.kernel32.GetUserDefaultUILanguage()

        return locale.windows_locale.get(language_id, 'en_US').replace('_', '-')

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
    def find_host_display() -> HostDisplay | None:
        """
        Find the display with the menu bar of this Mac as Chrome shows it to a page.
        """
        if sys.platform != 'darwin':
            return None

        core_graphics: ctypes.CDLL = ctypes.CDLL(
            '/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics',
        )
        core_graphics.CGDisplayBounds.restype = DisplayRect
        core_graphics.CGDisplayCopyDisplayMode.restype = ctypes.c_void_p
        core_graphics.CGDisplayCopyColorSpace.restype = ctypes.c_void_p
        core_graphics.CGDisplayModeGetWidth.restype = ctypes.c_size_t
        core_graphics.CGDisplayModeGetPixelWidth.restype = ctypes.c_size_t
        core_graphics.CGDisplayModeGetRefreshRate.restype = ctypes.c_double
        core_graphics.CGColorSpaceIsWideGamutRGB.restype = ctypes.c_bool
        display_id: int = core_graphics.CGMainDisplayID()
        rect: DisplayRect = core_graphics.CGDisplayBounds(display_id)
        mode: ctypes.c_void_p = ctypes.c_void_p(
            core_graphics.CGDisplayCopyDisplayMode(display_id),
        )
        # Trap: a process without a screen of its own, over ssh on a server, gets NULL.
        if not mode.value:
            return None

        color_space: ctypes.c_void_p = ctypes.c_void_p(
            core_graphics.CGDisplayCopyColorSpace(display_id),
        )
        width: int = core_graphics.CGDisplayModeGetWidth(mode)
        pixel_width: int = core_graphics.CGDisplayModeGetPixelWidth(mode)
        # Workaround: macOS says 0 Hz for the panels of some MacBooks, abs takes 1 and more.
        refresh_rate: float = (
            core_graphics.CGDisplayModeGetRefreshRate(mode)
            or 60.0
        )

        return HostDisplay(
            width=round(rect.width),
            height=round(rect.height),
            scale=pixel_width / width,
            refresh_rate=round(refresh_rate),
            is_built_in=bool(core_graphics.CGDisplayIsBuiltin(display_id)),
            is_wide_gamut=core_graphics.CGColorSpaceIsWideGamutRGB(color_space),
        )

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
        self.host_macs: tuple[MacBase, ...] | None = None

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
    def _generate_hardware(
        renderer: JsonValue,
        cores: JsonValue,
        memory: JsonValue,
    ) -> DeviceTraits:
        """
        Generate the hardware of a device: abs takes 14 cores and '14' of an own key alike.
        """
        return str(renderer), str(cores), str(memory)

    @staticmethod
    def _is_own_mac(platform: FingerprintPlatform) -> bool:
        """
        Check if a device is a Mac claimed on a Mac.
        """
        return platform is FingerprintPlatform.MACOS and sys.platform == 'darwin'

    @staticmethod
    def is_own_pc(platform: FingerprintPlatform) -> bool:
        """
        Check if a device is a Windows PC claimed on Windows.
        """
        return platform is FingerprintPlatform.WINDOWS and sys.platform == 'win32'

    @staticmethod
    def is_own_linux(platform: FingerprintPlatform | None) -> bool:
        """
        Check if a device is a Linux PC claimed on Linux.
        """
        return platform is FingerprintPlatform.LINUX and sys.platform == 'linux'

    @staticmethod
    def determine_generation(vendor: str, card_id: str) -> int | None:
        """
        Return the place of a graphics card among the generations of its vendor, None for an
        unknown one: 'NVIDIA', '2882' -> 5.
        """
        generations: dict[str, tuple[str, ...]] = (
            GPU_GENERATIONS_BY_VENDOR.get(vendor, {})
        )
        starts: list[tuple[int, int]] = [
            (len(start), generation)
            for generation, group in enumerate(generations.values())
            for start in group
            if card_id.upper().startswith(start)
        ]

        return max(starts)[1] if starts else None

    def determine_host_generation(self) -> int | None:
        """
        Return the generation of the graphics card of this Windows PC, None for an unknown one.
        """
        card: DisplayCard | None = HostDevice.find_main_card()
        if not card:
            return None

        return self.determine_generation(
            vendor=card.vendor,
            card_id=card.card_id,
        )

    @staticmethod
    def generate_pc_label(device: DevicePreset) -> str:
        """
        Generate the name of a PC without its screen: 'Desktop · NVIDIA GeForce RTX 3060 · 16 cores,
        32 GB'.
        """
        parts: list[str] = device.label.split(' · ')
        if ' × ' in parts[-1]:
            parts[-1] = f'{device.hardware_concurrency} cores, {device.device_memory} GB'

        return ' · '.join(parts)

    def find_pc_problem(self, device: DevicePreset) -> str:
        """
        Return what a site can notice when this Windows PC shows another one, '' for nothing.
        """
        card: DisplayCard | None = HostDevice.find_main_card()
        generation: int | None = self.determine_host_generation()
        claimed: re.Match[str] | None = re.match(
            pattern=r'ANGLE \((\w+), .+ \(0x0000([0-9A-Fa-f]{4})\)',
            string=device.gpu_renderer,
        )
        claimed_generation: int | None = None
        if claimed:
            claimed_generation = self.determine_generation(
                vendor=claimed[1],
                card_id=claimed[2],
            )
        text: str = ''
        if card and claimed and claimed[1] != card.vendor:
            text = PC_VENDOR_WARNING
        elif generation is None or claimed_generation is None:
            text = PC_UNKNOWN_WARNING
        elif claimed_generation > generation:
            text = PC_CODEC_WARNING
        elif device.is_laptop != HostDevice.is_laptop():
            text = PC_FORM_WARNING

        return text.format(
            device=self.generate_pc_label(device),
            card=card.name if card else '',
        )

    def list_other_pcs(self) -> list[DevicePreset]:
        """
        List the PCs of the form of this Windows PC with a graphics card of its vendor that is not
        newer.
        """
        if sys.platform != 'win32':
            return []

        platform: FingerprintPlatform = FingerprintPlatform.WINDOWS

        return [
            preset
            for preset in DEVICE_PRESETS_BY_PLATFORM[platform]
            if preset.weight and not self.find_pc_problem(preset)
        ]

    def _draw_pc(self, pcs: list[DevicePreset], seed: int) -> DevicePreset:
        """
        Return the PC that a seed draws from a list.
        """
        pc_index: int = self._draw_index(
            weights=[pc.weight for pc in pcs],
            seed=seed,
            salt=DEVICE_SALT,
        )

        return pcs[pc_index]

    @staticmethod
    def _list_own_pc_memory(base: DeviceBase) -> dict[int, int]:
        """
        List the memory sizes in GB of PCs like this one with their weights.
        """
        host_mb: int = HostDevice.determine_memory_mb()
        host_gb: int = HostDevice.round_device_memory(host_mb)
        if host_mb < FULL_HEAP_MEMORY_MB:
            return {host_gb: 1}

        return {
            memory_gb: weight
            for memory_gb, weight in base.memory_weights.items()
            if memory_gb * 1024 > FULL_HEAP_MEMORY_MB
            and HostDevice.round_device_memory(memory_gb * 1024) <= host_gb
        } or {host_gb: 1}

    def list_own_pcs(self) -> tuple[DeviceBase, ...]:
        """
        List PCs with the graphics card of this one, else those of its form, with no more cores and
        memory than it has.
        """
        host_cores: int = HostDevice.determine_cores()
        bases: tuple[DeviceBase, ...] = DEVICE_BASES_BY_PLATFORM[
            FingerprintPlatform.WINDOWS
        ]
        same_card: list[DeviceBase] = [
            base
            for base in bases
            for vendor, card_id in HostDevice.find_display_cards()
            if f'ANGLE ({vendor},' in base.gpu_renderer
            and f'(0x0000{card_id})' in base.gpu_renderer.upper().replace('0X', '0x')
        ]
        form: str = 'laptop' if HostDevice.is_laptop() else 'desktop'
        same_form: list[DeviceBase] = [
            base
            for base in bases
            if base.form == form
        ]
        for group in (same_card, same_form):
            own_pcs: list[DeviceBase] = []
            for base in group:
                cpus: tuple[CpuShare, ...] = tuple(
                    cpu
                    for cpu in base.cpus
                    if cpu.threads <= host_cores
                )
                if cpus:
                    own_pcs.append(base._replace(
                        cpus=cpus,
                        memory_weights=self._list_own_pc_memory(base),
                    ))
            if own_pcs:
                return tuple(own_pcs)

        return ()

    def _draw_own_pc(self, seed: int) -> DevicePreset:
        """
        Draw the cores and the memory of a PC, with the fields of the graphics card and the screen
        empty.
        """
        own_pcs: tuple[DeviceBase, ...] = self.list_own_pcs()
        form: str = 'laptop' if HostDevice.is_laptop() else 'desktop'
        cpu: CpuShare = CpuShare(
            name='this processor',
            threads=HostDevice.determine_cores(),
            weight=1,
        )
        memory_gb: int = HostDevice.round_device_memory(
            HostDevice.determine_memory_mb(),
        )
        if own_pcs:
            base_index: int = self._draw_index(
                weights=[base.weight for base in own_pcs],
                seed=seed,
                salt=DEVICE_SALT,
            )
            base: DeviceBase = own_pcs[base_index]
            cpu_index: int = self._draw_index(
                weights=[share.weight for share in base.cpus],
                seed=seed,
                salt=CPU_SALT,
            )
            cpu = base.cpus[cpu_index]
            memory_index: int = self._draw_index(
                weights=list(base.memory_weights.values()),
                seed=seed,
                salt=MEMORY_SALT,
            )
            memory_gb = list(base.memory_weights)[memory_index]

        return DevicePreset(
            name='',
            label=f'{form.title()} · {cpu.name}',
            gpu_renderer='',
            hardware_concurrency=cpu.threads,
            device_memory=HostDevice.round_device_memory(memory_gb * 1024),
            screen_width=0,
            screen_height=0,
            weight=1,
            table=PC_PARTS_TABLE,
        )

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

    def _generate_host_macs(self) -> tuple[MacBase, ...]:
        """
        Generate the Macs with the GPU family, the own display and about the cores of this Mac.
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

    def list_host_macs(self) -> tuple[MacBase, ...]:
        """
        List the Macs that a profile can show on this Mac.
        """
        if self.host_macs is None:
            self.host_macs = self._generate_host_macs()

        return self.host_macs

    def _list_memory(self, base: MacBase, cores: int) -> dict[int, int]:
        """
        List the memory sizes of a Mac that is not this one.
        """
        gpu_label: str = self.generate_gpu_label(base.gpu_renderer)
        is_own_chip: bool = gpu_label == HostDevice.find_apple_chip()
        if is_own_chip and cores == HostDevice.determine_cores():
            return self._list_other_memory(base)

        return base.memory_weights

    @staticmethod
    def _is_mac_sold(mac: DrawnMac, macos_version: tuple[int, ...]) -> bool:
        """
        Check if Apple sold a Mac with this memory and with this version of macOS or an older one.
        """
        unsold_sizes: list[int] = mac.base.unsold_memory.get(mac.cores, [])

        return (
            mac.memory_gb not in unsold_sizes
            and macos_version >= mac.base.first_macos
        )

    def _list_new_macs(self) -> list[DrawnMac]:
        """
        List the Macs that a new profile can show on this Mac.
        """
        macs: list[DrawnMac] = [
            DrawnMac(base=base, cores=cores, memory_gb=memory_gb)
            for base in self.list_host_macs()
            for cores in base.core_weights
            for memory_gb in self._list_memory(base=base, cores=cores)
        ]
        macos_version: tuple[int, ...] = HostDevice.determine_macos_version()
        sold_macs: list[DrawnMac] = [
            mac
            for mac in macs
            if self._is_mac_sold(mac=mac, macos_version=macos_version)
        ]

        return sold_macs or macs

    def _list_auto_devices(
        self,
        platform: FingerprintPlatform,
    ) -> set[tuple[str, int, int]]:
        """
        List the graphics cards, cores and memory in GB that new profiles get for an OS.
        """
        if self._is_own_mac(platform):
            return {
                (mac.base.gpu_renderer, mac.cores, mac.memory_gb)
                for mac in self._list_new_macs()
            }

        if self.is_own_pc(platform) and DEVICE_TABLE >= PC_PARTS_TABLE:
            return {
                ('', cpu.threads, memory_gb)
                for base in self.list_own_pcs()
                for cpu in base.cpus
                for memory_gb in base.memory_weights
            }

        if self.is_own_pc(platform):
            return {
                (pc.gpu_renderer, pc.hardware_concurrency, pc.device_memory)
                for pc in self.list_other_pcs()
            }

        if platform in DEVICE_BASES_BY_PLATFORM:
            return {
                (base.gpu_renderer, cpu.threads, memory_gb)
                for base in DEVICE_BASES_BY_PLATFORM[platform]
                for cpu in base.cpus
                for memory_gb in base.memory_weights
            }

        return {
            (
                preset.gpu_renderer,
                preset.hardware_concurrency,
                preset.device_memory,
            )
            for preset in DEVICE_PRESETS_BY_PLATFORM[platform]
            if preset.weight
        }

    def list_hardware(
        self,
        platform: FingerprintPlatform,
    ) -> set[DeviceTraits]:
        """
        List the hardware that Auto shows sites for an OS, none when that is this computer.
        """
        return {
            self._generate_hardware(
                renderer=renderer,
                cores=cores,
                memory=HostDevice.round_device_memory(memory_gb * 1024),
            )
            for renderer, cores, memory_gb in self._list_auto_devices(platform)
        }

    def _draw_mac_parts(self, seed: int) -> DrawnMac:
        """
        Draw the model, cores and memory of a Mac like this one.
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
        memory_weights: dict[int, int] = self._list_memory(
            base=base,
            cores=cores,
        )
        memory_index: int = self._draw_index(
            weights=list(memory_weights.values()),
            seed=seed,
            salt=MEMORY_SALT,
        )
        memory_gb: int = list(memory_weights)[memory_index]

        return DrawnMac(base=base, cores=cores, memory_gb=memory_gb)

    def _draw_mac(self, seed: int) -> DevicePreset:
        """
        Draw a Mac like this one with its display.
        """
        base, cores, memory_gb = self._draw_mac_parts(seed)
        displays: tuple[DisplayShare, ...] = base.panel_displays
        if not base.model.startswith('iMac'):
            displays += MAC_EXTERNAL_DISPLAYS
        display_index: int = self._draw_index(
            weights=[display.weight for display in displays],
            seed=seed,
            salt=DISPLAY_SALT,
        )
        display: DisplayShare = displays[display_index]
        gpu_label: str = self.generate_gpu_label(base.gpu_renderer)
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

        if table >= PC_PARTS_TABLE and self.is_own_pc(platform):
            return self._draw_own_pc(seed)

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

    def find_drawn_pc(self, profile: Profile) -> str | None:
        """
        Find the PC that the seed of a new profile draws on Windows: 'windows-rtx-3060'.
        """
        platform: FingerprintPlatform = self.determine_platform(profile)
        pcs: list[DevicePreset] = self.list_other_pcs()
        if not pcs or not self.is_own_pc(platform):
            return None

        return self._draw_pc(pcs=pcs, seed=profile.seed).name

    def is_pc_drawn(self, profile: Profile) -> bool:
        """
        Check if the PC of a profile is the one that its seed draws.
        """
        if not profile.device:
            return False

        return profile.device == self.find_drawn_pc(profile)

    def is_pc_varied(self, profile: Profile) -> bool:
        """
        Check if Auto shows this Windows PC with other cores, memory and device names.
        """
        is_off: bool = profile.device_table < PC_PARTS_TABLE
        if is_off or profile.device == HOST_DEVICE:
            return False

        platform: FingerprintPlatform = self.determine_platform(profile)
        is_own_pc: bool = self.is_own_pc(platform)
        if not is_own_pc or not self.is_identity_enabled(profile):
            return False

        return not self.find_device(platform=platform, name=profile.device or '')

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

    def _draw_macos_release(self, seed: int) -> tuple[int, ...]:
        """
        Draw a release of the macOS version of this Mac, never a newer one: 27.0.1 on 27.2.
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

        return releases[-1 - min(lag, len(releases) - 1)]

    def _draw_macos_version(self, seed: int) -> str:
        """
        Draw the macOS version that sites see: '27.0.1'.
        """
        return '.'.join(map(str, self._draw_macos_release(seed)))

    def _is_seed_unsold(self, platform: FingerprintPlatform, seed: int) -> bool:
        """
        Check if a seed draws a Mac that Apple did not sell or one newer than its macOS.
        """
        if not self._is_own_mac(platform) or not self.list_host_macs():
            return False

        return not self._is_mac_sold(
            mac=self._draw_mac_parts(seed),
            macos_version=self._draw_macos_release(seed),
        )

    def _draw_dock_height(self, seed: int) -> int:
        """
        Draw the height of the Dock in points, 0 for a hidden one.
        """
        dock_index: int = self._draw_index(
            weights=list(MAC_DOCK_WEIGHTS.values()),
            seed=seed,
            salt=DOCK_SALT,
        )

        return list(MAC_DOCK_WEIGHTS)[dock_index]

    def determine_host_hardware(self) -> DeviceTraits:
        """
        Return the graphics card, cores and memory of this computer, no card of a PC.
        """
        chip: str | None = HostDevice.find_apple_chip()
        memory_mb: int = HostDevice.determine_memory_mb()

        return self._generate_hardware(
            renderer=MAC_GPU_RENDERER.format(chip=chip) if chip else '',
            cores=HostDevice.determine_cores(),
            memory=HostDevice.round_device_memory(memory_mb),
        )

    def _is_host_shown(
        self,
        profile: Profile,
        platform: FingerprintPlatform,
    ) -> bool:
        """
        Check if sites see this computer in a profile.
        """
        if not self.is_identity_enabled(profile):
            return True

        if self.is_own_pc(platform):
            device: DevicePreset | None = self.find_device(
                platform=platform,
                name=profile.device or '',
            )

            return not (device or self.is_pc_varied(profile))

        if self.is_own_linux(platform):
            return profile.device == HOST_DEVICE

        if not self._is_own_mac(platform):
            return False

        if profile.device_table < AXES_TABLE or profile.device == HOST_DEVICE:
            return True

        mac: DevicePreset | None = None
        if profile.device:
            mac = self.find_device(platform=platform, name=profile.device)

        return not (mac or self.list_host_macs())

    @staticmethod
    def _generate_visitor(
        profile: Profile,
        platform: FingerprintPlatform,
        cores: str,
    ) -> DeviceTraits:
        """
        Generate what the profiles of one 'visitor_id' have in common, the exit IP first.
        """
        session: str | None = None
        if profile.sticky_session:
            session = profile.sticky_key
        # On one IP a site with Fingerprint Pro takes Macs with 12, 14 and 16 cores for three
        # visitors and Macs with 11 and 12 for one. PCs with 8 and 12 threads are two visitors.
        core_pair: str = cores
        if cores.isdigit():
            core_pair = str((int(cores) + 1) // 2)

        return (
            profile.proxy_id,
            profile.proxy_port,
            session,
            platform,
            core_pair,
        )

    def _generate_claimed_traits(
        self,
        profile: Profile,
        platform: FingerprintPlatform,
    ) -> ShownTraits:
        """
        Generate the traits of the device that abs claims for a profile.
        """
        preset: DevicePreset = self.determine_device(
            profile=profile,
            platform=platform,
        )
        keys: dict[str, JsonValue] = {
            **preset._asdict(),
            **profile.fingerprint_config,
        }
        hardware: DeviceTraits = self._generate_hardware(
            renderer=keys['gpu_renderer'],
            cores=keys['hardware_concurrency'],
            memory=keys['device_memory'],
        )
        look: DeviceTraits = (
            preset.screen_width,
            preset.screen_height,
            preset.screen_scale,
        )
        if self._is_own_mac(platform):
            # A site sees the screen of this computer in a window. FingerprintJS counts the Dock in
            # tens of points.
            look = (
                self._draw_macos_version(profile.seed),
                round(self._draw_dock_height(profile.seed), -1),
            )
        elif self.is_own_pc(platform):
            look = ()

        return ShownTraits(
            hardware=hardware,
            visitor=self._generate_visitor(
                profile=profile,
                platform=platform,
                cores=hardware[1],
            ),
            look=hardware + look,
        )

    def determine_traits(self, profile: Profile) -> ShownTraits:
        """
        Return the hardware that sites see in a profile and what else tells it from others.
        """
        platform: FingerprintPlatform = self.determine_platform(profile)
        if not self._is_host_shown(profile=profile, platform=platform):
            return self._generate_claimed_traits(
                profile=profile,
                platform=platform,
            )

        hardware: DeviceTraits = self.determine_host_hardware()

        return ShownTraits(
            hardware=hardware,
            visitor=self._generate_visitor(
                profile=profile,
                platform=FINGERPRINT_PLATFORM_BY_SYSTEM.get(sys.platform),
                cores=hardware[1],
            ),
            look=(),
        )

    def _rank_pcs(
        self,
        profile: Profile,
        pcs: list[DevicePreset],
        counts: Counter[DeviceTraits],
        old_visitor: DeviceTraits | None,
        needs_free_pc: bool,
    ) -> dict[str, tuple[int, ...]]:
        """
        Rank the PCs that a profile can get, the lowest rank is the best one.
        """
        host_cores: int = HostDevice.determine_cores()
        host_visitor: DeviceTraits | None = None
        if not profile.proxy_id:
            # The usual Chrome of the user shows this PC on the same IP.
            host_visitor = self._generate_visitor(
                profile=profile,
                platform=FingerprintPlatform.WINDOWS,
                cores=str(host_cores),
            )
        rank_by_name: dict[str, tuple[int, ...]] = {}
        for pc in pcs:
            draft: Profile = profile.model_copy(update={
                'browser': BrowserKind.ABS,
                'seed': 1,
                'device': pc.name,
                'fingerprint_config': {},
            })
            traits: ShownTraits = self.determine_traits(draft)
            shown_count: int = counts[traits.hardware]
            rank_by_name[pc.name] = (
                int(pc.name == profile.device),
                int(needs_free_pc and shown_count > 0),
                # 'RTX 4060' and 'RTX 4070' with 16 threads are one visitor of Fingerprint Pro.
                int(traits.visitor == old_visitor),
                counts[traits.visitor] + int(traits.visitor == host_visitor),
                shown_count,
                # A site can measure how many workers run at once.
                int(pc.hardware_concurrency > host_cores),
            )

        return rank_by_name

    def _draw_pc_seed(
        self,
        profile: Profile,
        pcs: list[DevicePreset],
        others: list[Profile],
        needs_free_pc: bool,
    ) -> int:
        """
        Draw a seed of one of the best PCs for a profile, common PCs come more often.
        """
        counts: Counter[DeviceTraits] = Counter()
        old_visitor: DeviceTraits | None = None
        for other in others:
            traits: ShownTraits = self.determine_traits(other)
            counts.update(traits)
            if other.profile_id == profile.profile_id:
                old_visitor = traits.visitor
        rank_by_name: dict[str, tuple[int, ...]] = self._rank_pcs(
            profile=profile,
            pcs=pcs,
            counts=counts,
            old_visitor=old_visitor,
            needs_free_pc=needs_free_pc,
        )
        best_rank: tuple[int, ...] = min(rank_by_name.values())
        seed: int = generate_seed()
        for _ in range(2000):
            drawn: DevicePreset = self._draw_pc(pcs=pcs, seed=seed)
            if rank_by_name[drawn.name] == best_rank:
                break

            seed = generate_seed()

        return seed

    @staticmethod
    def _is_card_slow(hardware: DeviceTraits) -> bool:
        """
        Check if a device claims a discrete card on a server that draws WebGL on the processor.
        """
        # One heavy shader at 1280x720: 0.7 ms on an RTX 4060, 194 ms on four cores of a server.
        is_discrete: bool = bool(DISCRETE_GPU_PATTERN.search(hardware[0]))

        return is_discrete and not HostDevice.has_gpu()

    def draw_seed(
        self,
        profile: Profile,
        others: list[Profile],
        needs_free_pc: bool = False,
    ) -> int:
        """
        Draw a seed whose device the fewest other profiles show, on Windows the threads of a PC go
        before the PC unless a free one is needed.
        """
        platform: FingerprintPlatform = self.determine_platform(profile)
        pcs: list[DevicePreset] = self.list_other_pcs()
        if pcs and self.is_own_pc(platform):
            return self._draw_pc_seed(
                profile=profile,
                pcs=pcs,
                others=others,
                needs_free_pc=needs_free_pc,
            )

        counts: Counter[DeviceTraits] = Counter()
        for other in others:
            counts.update(self.determine_traits(other))
        ranks: list[tuple[bool, int, bool, int, int]] = []
        for hardware in self.list_hardware(platform):
            visitor: DeviceTraits = self._generate_visitor(
                profile=profile,
                platform=platform,
                cores=hardware[1],
            )
            is_slow: bool = self._is_card_slow(hardware)
            ranks.append((False, counts[hardware], is_slow, counts[visitor], 0))
        if not ranks:
            return generate_seed()

        lowest_rank: tuple[bool, int, bool, int, int] = min(ranks)
        best_seed: int = 0
        best_rank: tuple[int, ...] = ()
        # 'NVIDIA GeForce RTX 4060' with 12 threads and 8 GB on Linux comes once in 900 seeds.
        for _ in range(2000):
            seed: int = generate_seed()
            draft: Profile = profile.model_copy(update={
                'browser': BrowserKind.ABS,
                'seed': seed,
                'device': None,
                'device_table': DEVICE_TABLE,
                'fingerprint_config': {},
            })
            traits: ShownTraits = self.determine_traits(draft)
            rank: tuple[bool, int, bool, int, int] = (
                self._is_seed_unsold(platform=platform, seed=seed),
                counts[traits.hardware],
                self._is_card_slow(traits.hardware),
                counts[traits.visitor],
                counts[traits.look],
            )
            if not best_rank or rank < best_rank:
                best_seed, best_rank = seed, rank
            if rank == lowest_rank:
                break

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
            if preset_values[key]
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
        is_laptop: bool,
        platform: FingerprintPlatform,
        seed: int,
    ) -> dict[str, JsonValue]:
        """
        Generate the names of the camera, microphone and speakers of a PC.
        """
        form: str = 'laptop' if is_laptop else 'desktop'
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

    def generate_audio_names(self, seed: int) -> dict[str, JsonValue]:
        """
        Generate the names of a microphone and speakers for this Windows PC, its camera keeps its
        own name.
        """
        names: dict[str, JsonValue] = self._generate_media_names(
            is_laptop=HostDevice.is_laptop(),
            platform=FingerprintPlatform.WINDOWS,
            seed=seed,
        )

        return {kind: names[kind] for kind in ('audioinput', 'audiooutput')}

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

    @staticmethod
    def generate_host_display_keys(
        display: HostDisplay,
    ) -> dict[str, JsonValue]:
        """
        Generate the menu bar, scale, colors and refresh rate of the display of this Mac.
        """
        keys: dict[str, JsonValue] = {
            'menu_bar_height': HostDevice.determine_menu_bar_height(
                f'{display.width}x{display.height}',
            ),
            'force_device_scale_factor': display.scale,
            'screen_refresh_rate': display.refresh_rate,
            'color_depth': 30 if display.is_built_in else 24,
            'color_gamut': 'p3' if display.is_wide_gamut else 'srgb',
            'hdr': display.is_built_in,
        }
        if display.is_built_in:
            keys['screen_label'] = MAC_PANEL_LABEL

        return keys

    @staticmethod
    def is_screen_claimed(profile: Profile, headless: bool) -> bool:
        """
        Check if a profile of another Mac shows the screen of that Mac, its first start settles it.
        """
        if profile.claims_screen is None:
            return headless

        return profile.claims_screen

    def _generate_mac_keys(
        self,
        profile: Profile,
        headless: bool,
    ) -> dict[str, JsonValue]:
        """
        Generate the macOS version, Dock, power, sound, camera and claimed display of a Mac.
        """
        preset: DevicePreset = self.determine_device(
            profile=profile,
            platform=FingerprintPlatform.MACOS,
        )
        keys: dict[str, JsonValue] = {
            'platform_version': self._draw_macos_version(profile.seed),
            'dock_height': self._draw_dock_height(profile.seed),
            'battery': 'desktop',
            'media_devices': self._generate_mac_media_names(preset),
        }
        is_claimed: bool = self.is_screen_claimed(
            profile=profile,
            headless=headless,
        )
        if is_claimed and 'screen_width' not in profile.fingerprint_config:
            keys |= self._generate_mac_display_keys(preset)

        return keys

    def generate_system_keys(
        self,
        profile: Profile,
        platform: FingerprintPlatform,
        headless: bool,
    ) -> dict[str, JsonValue]:
        """
        Generate the OS version, panel, scale, camera, microphone and speakers of the device.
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
                is_laptop=preset.is_laptop,
                platform=platform,
                seed=profile.seed,
            )
        # A server has no devices, and enumerateDevices() of a MacBook is never empty.
        is_mac: bool = platform is FingerprintPlatform.MACOS
        if is_mac and profile.device_table >= MAC_MEDIA_TABLE:
            keys['media_devices'] = self._generate_mac_media_names(preset)
        # A site sees the fonts, the taskbar and the version of this Windows under a claimed PC.
        version: str | None = None
        if not self.is_own_pc(platform):
            version = self.find_version(profile=profile, platform=platform)
        if version:
            keys['platform_version'] = version
        is_linux: bool = platform is FingerprintPlatform.LINUX
        if is_linux and profile.device_table >= LINUX_PANEL_TABLE:
            keys['taskbar_height'] = TASKBAR_HEIGHT_BY_PLATFORM[platform]
        # In a window Chrome draws text for the claimed scale, and the real display blurs it. Xvfb
        # has the scale 1, a laptop with Windows 1536 px wide has 1.25, and a MacBook has 2.
        is_scaled: bool = headless or sys.platform == 'linux'
        is_own_screen: bool = 'screen_width' in profile.fingerprint_config
        scale: float | None = preset.screen_scale
        if preset.has_panel:
            scale = scale or 2.0
        if is_scaled and scale and not is_own_screen:
            keys['force_device_scale_factor'] = scale

        return keys
