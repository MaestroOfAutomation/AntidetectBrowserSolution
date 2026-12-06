import sys

from nicegui import ui
from pydantic import JsonValue

from antidetect.constants import (
    DEVICE_KEYS,
    DEVICE_MEMORY_CHOICES,
    DEVICE_PRESETS_BY_PLATFORM,
    FINGERPRINT_PLATFORM_BY_SYSTEM,
    HARDWARE_CONCURRENCY_CHOICES,
)
from antidetect.device import DeviceCatalog
from antidetect.gui.constants import HOST_DEVICE_HINT
from antidetect.gui.structures import ProfileForm
from antidetect.structures import DevicePreset, FingerprintPlatform, Profile


class DeviceFields:
    """
    Fields of the device that the identity of abs claims for another OS.
    """

    def __init__(self, form: ProfileForm):
        self.form: ProfileForm = form
        self.catalog: DeviceCatalog = DeviceCatalog()
        self.device_select: ui.select | None = None
        self.gpu_select: ui.select | None = None
        self.screen_select: ui.select | None = None
        self.shown: tuple[str, str, int] = self._determine_shown()

    def _determine_shown(self) -> tuple[str, str, int]:
        """
        Return the OS, the device and the seed that the fields show now.
        """
        return self.form.fingerprint_platform, self.form.device, int(self.form.seed or 0)

    @staticmethod
    def _generate_screen_text(width: int, height: int) -> str:
        """
        Generate the text of a screen: 1920, 1080 -> '1920 × 1080'.
        """
        return f'{width} × {height}'

    @staticmethod
    def _parse_screen(text: str | None) -> tuple[int, int] | None:
        """
        Parse a screen: '1920 × 1080' or '1920x1080' -> (1920, 1080), None when it is not one.
        """
        if not text:
            return None

        parts: list[str] = text.replace('×', 'x').lower().split('x')
        if len(parts) != 2 or not all(part.strip().isdigit() for part in parts):
            return None

        return int(parts[0]), int(parts[1])

    @staticmethod
    def _generate_number_options(choices: tuple[int, ...], value: int | None) -> list[int]:
        """
        Generate the choices of a number picker with the value of the profile among them.
        """
        if value is None or value in choices:
            return list(choices)

        return sorted({*choices, value})

    @staticmethod
    def is_other_platform(name: str) -> bool:
        """
        Check if the OS of the form is another one than the OS of this computer.
        """
        if not name:
            return False

        return FingerprintPlatform(name) is not FINGERPRINT_PLATFORM_BY_SYSTEM.get(sys.platform)

    def determine_platform(self) -> FingerprintPlatform | None:
        """
        Return the other OS of the form, None for the OS of this computer.
        """
        if not self.is_other_platform(self.form.fingerprint_platform):
            return None

        return FingerprintPlatform(self.form.fingerprint_platform)

    def determine_preset(self, platform: FingerprintPlatform) -> DevicePreset:
        """
        Return the device of the form: the chosen one, else the one its seed draws.
        """
        if self.form.device:
            preset: DevicePreset | None = self.catalog.find_device(
                platform=platform,
                name=self.form.device,
            )
            if preset:
                return preset

        return self.catalog.determine_auto_device(
            platform=platform,
            seed=int(self.form.seed or 0),
            table=self.form.device_table,
        )

    def _generate_device_options(self, platform: FingerprintPlatform) -> dict[str, str]:
        """
        Generate the device picker with Auto, the devices that Auto still draws and the one of the
        form.
        """
        auto: DevicePreset = self.catalog.determine_auto_device(
            platform=platform,
            seed=int(self.form.seed or 0),
            table=self.form.device_table,
        )
        options: dict[str, str] = {'': f'Auto: {auto.label}'}
        for preset in DEVICE_PRESETS_BY_PLATFORM[platform]:
            if preset.weight or preset.name == self.form.device:
                options[preset.name] = preset.label

        return options

    def _generate_gpu_options(self, platform: FingerprintPlatform) -> dict[str, str]:
        """
        Generate the GPU picker: the GPUs of the devices of an OS and the one of the form.
        """
        renderers: list[str] = [
            preset.gpu_renderer
            for preset in DEVICE_PRESETS_BY_PLATFORM[platform]
            if preset.weight
        ]
        if self.form.gpu_renderer:
            renderers.append(self.form.gpu_renderer)

        return {
            renderer: self.catalog.generate_gpu_label(renderer)
            for renderer in renderers
        }

    def _generate_screen_options(self, platform: FingerprintPlatform) -> list[str]:
        """
        Generate the screen picker: the screens of the devices of an OS and the one of the form.
        """
        sizes: set[tuple[int, int]] = {
            (preset.screen_width, preset.screen_height)
            for preset in DEVICE_PRESETS_BY_PLATFORM[platform]
            if preset.weight
        }
        texts: list[str] = [self._generate_screen_text(*size) for size in sorted(sizes)]
        if self.form.screen and self.form.screen not in texts:
            texts.append(self.form.screen)

        return texts

    def _update_options(self, platform: FingerprintPlatform):
        """
        Put the devices, GPUs and screens of an OS into the pickers with the values of the form.
        """
        # ui.select turns a value missing from its options into None and writes it to the form,
        # and the form reaches the pickers only on the next binding refresh.
        self.device_select.set_options(
            self._generate_device_options(platform),
            value=self.form.device,
        )
        self.gpu_select.set_options(
            self._generate_gpu_options(platform),
            value=self.form.gpu_renderer,
        )
        self.screen_select.set_options(
            self._generate_screen_options(platform),
            value=self.form.screen,
        )

    def _fill_from_preset(self, platform: FingerprintPlatform):
        """
        Fill the GPU, cores, memory and screen of the form from its device.
        """
        preset: DevicePreset = self.determine_preset(platform)
        self.form.gpu_renderer = preset.gpu_renderer
        self.form.hardware_concurrency = preset.hardware_concurrency
        self.form.device_memory = preset.device_memory
        self.form.screen = self._generate_screen_text(preset.screen_width, preset.screen_height)

    def refresh(self):
        """
        Refill the device fields after a change of the OS, the device or the seed.
        """
        shown: tuple[str, str, int] = self._determine_shown()
        if shown == self.shown:
            return

        is_seed_change: bool = shown[:2] == self.shown[:2]
        self.shown = shown
        platform: FingerprintPlatform | None = self.determine_platform()
        if not platform:
            return

        chosen: DevicePreset | None = self.catalog.find_device(
            platform=platform,
            name=self.form.device,
        )
        if not chosen:
            self.form.device = ''
        # A new seed redraws only the Auto device: the edits of a chosen device stay.
        if not (is_seed_change and chosen):
            self._fill_from_preset(platform)
        self._update_options(platform)
        self.shown = self._determine_shown()

    def load(self, profile: Profile) -> dict[str, JsonValue]:
        """
        Fill the device fields from a profile and return its identity keys without them.
        """
        self.form.device = profile.device or ''
        platform: FingerprintPlatform | None = self.determine_platform()
        if not platform:
            return dict(profile.fingerprint_config)

        keys: dict[str, JsonValue] = self.catalog.generate_device_keys(
            profile=profile,
            platform=platform,
        )
        self.form.gpu_renderer = keys['gpu_renderer']
        self.form.hardware_concurrency = keys['hardware_concurrency']
        self.form.device_memory = keys['device_memory']
        self.form.screen = self._generate_screen_text(keys['screen_width'], keys['screen_height'])
        self.shown = self._determine_shown()

        return {
            key: value
            for key, value in profile.fingerprint_config.items()
            if key not in DEVICE_KEYS
        }

    def generate_device_name(self) -> str | None:
        """
        Return the device that the profile keeps: None for Auto and for the OS of this computer.
        """
        if not self.determine_platform():
            return None

        return self.form.device or None

    def generate_config(self, fingerprint_config: dict[str, JsonValue]) -> dict[str, JsonValue]:
        """
        Add the device fields that differ from the device to the other identity keys of the form.
        """
        platform: FingerprintPlatform | None = self.determine_platform()
        if not platform:
            return fingerprint_config

        preset: DevicePreset = self.determine_preset(platform)
        screen: tuple[int, int] | None = self._parse_screen(self.form.screen)
        field_values: dict[str, JsonValue] = {
            'gpu_renderer': self.form.gpu_renderer,
            'hardware_concurrency': self.form.hardware_concurrency,
            'device_memory': self.form.device_memory,
            'screen_width': screen[0] if screen else None,
            'screen_height': screen[1] if screen else None,
        }
        preset_values: dict[str, int | str] = preset._asdict()
        config: dict[str, JsonValue] = {
            key: value
            for key, value in fingerprint_config.items()
            if key not in DEVICE_KEYS
        }
        for key, value in field_values.items():
            if value is not None and value != preset_values[key]:
                config[key] = value

        return config

    def add(self):
        """
        Add the device picker and the GPU, cores, memory and screen of the device.
        """
        platform: FingerprintPlatform | None = self.determine_platform()
        device_options: dict[str, str] = {'': 'Auto'}
        gpu_options: dict[str, str] = {}
        screen_options: list[str] = []
        if platform:
            device_options = self._generate_device_options(platform)
            gpu_options = self._generate_gpu_options(platform)
            screen_options = self._generate_screen_options(platform)
        with ui.column().classes('w-full gap-3') as device_box:
            self.device_select = ui.select(device_options, label='Device')
            self.device_select.bind_value(self.form, 'device')
            self.device_select.on_value_change(self.refresh)
            self.device_select.props('outlined').classes('w-full')
            self.gpu_select = ui.select(
                gpu_options,
                label='Graphics card',
                new_value_mode='add-unique',
            )
            self.gpu_select.bind_value(self.form, 'gpu_renderer')
            self.gpu_select.props('outlined hint="Pick one or paste a WebGL renderer"')
            self.gpu_select.classes('w-full')
            with ui.row().classes('w-full no-wrap'):
                cores_select: ui.select = ui.select(
                    self._generate_number_options(
                        choices=HARDWARE_CONCURRENCY_CHOICES,
                        value=self.form.hardware_concurrency,
                    ),
                    label='CPU cores',
                )
                cores_select.bind_value(self.form, 'hardware_concurrency')
                cores_select.props('outlined').classes('col')
                memory_choices: list[int] = self._generate_number_options(
                    choices=DEVICE_MEMORY_CHOICES,
                    value=self.form.device_memory,
                )
                memory_options: dict[int, str] = {
                    memory: f'{memory} GB'
                    for memory in memory_choices
                }
                memory_select: ui.select = ui.select(memory_options, label='Memory')
                memory_select.bind_value(self.form, 'device_memory')
                memory_select.props('outlined').classes('col')
                self.screen_select = ui.select(
                    screen_options,
                    label='Screen',
                    new_value_mode='add-unique',
                )
                self.screen_select.bind_value(self.form, 'screen')
                self.screen_select.props('outlined').classes('col')
        device_box.bind_visibility_from(
            self.form,
            'fingerprint_platform',
            backward=self.is_other_platform,
        )
        host_hint: ui.label = ui.label(HOST_DEVICE_HINT).classes('text-caption text-grey-7')
        host_hint.bind_visibility_from(
            self.form,
            'fingerprint_platform',
            backward=lambda name: not self.is_other_platform(name),
        )
