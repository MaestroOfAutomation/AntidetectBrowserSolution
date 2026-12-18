import ctypes
import functools
import os
import subprocess
import sys
from bisect import bisect_right
from itertools import accumulate
from platform import machine

from pydantic import JsonValue

from antidetect.constants import (
    DEVICE_KEYS,
    DEVICE_MEMORY_CHOICES,
    DEVICE_PRESETS_BY_PLATFORM,
    DEVICE_SALT,
)
from antidetect.structures import DevicePreset, FingerprintPlatform, Profile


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
        if sys.platform != 'darwin' or machine() != 'arm64':
            return None

        completed: subprocess.CompletedProcess[str] = subprocess.run(
            ['sysctl', '-n', 'machdep.cpu.brand_string'],
            capture_output=True,
            text=True,
            check=False,
        )
        chip: str = completed.stdout.strip()

        return chip if chip.startswith('Apple ') else None


class DeviceCatalog:
    """
    Devices that the identity of abs claims for an OS other than the one of this computer.
    """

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

    def determine_auto_device(
        self,
        platform: FingerprintPlatform,
        seed: int,
        table: int,
    ) -> DevicePreset:
        """
        Return the device that a seed draws for an OS from the devices of a table and older ones.
        """
        presets: list[DevicePreset] = [
            preset
            for preset in DEVICE_PRESETS_BY_PLATFORM[platform]
            if preset.table <= table
        ]
        mixed: int = self._mix(seed=seed, salt=DEVICE_SALT)
        if all(preset.table == 1 for preset in presets):
            return presets[mixed % len(presets)]

        bounds: list[int] = list(
            accumulate(preset.weight for preset in presets),
        )
        point: int = mixed % bounds[-1]
        index: int = bisect_right(bounds, point)

        return presets[index]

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
        Find the OS of a device by its name: 'windows-rtx-3060' -> windows.
        """
        for platform, presets in DEVICE_PRESETS_BY_PLATFORM.items():
            if any(preset.name == name for preset in presets):
                return platform

        return None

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

    def generate_device_keys(
        self,
        profile: Profile,
        platform: FingerprintPlatform,
    ) -> dict[str, JsonValue]:
        """
        Generate the identity keys of the device of a profile under its own changes of them.
        """
        preset: DevicePreset = self.determine_device(profile=profile, platform=platform)
        preset_values: dict[str, int | str] = preset._asdict()
        keys: dict[str, JsonValue] = {
            key: preset_values[key]
            for key in DEVICE_KEYS
        }
        for key in DEVICE_KEYS:
            if key in profile.fingerprint_config:
                keys[key] = profile.fingerprint_config[key]

        return keys
