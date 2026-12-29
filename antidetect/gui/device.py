import re
import sys

from nicegui import ui
from pydantic import JsonValue

from antidetect.constants import (
    AXES_TABLE,
    DEVICE_KEYS,
    DEVICE_MEMORY_CHOICES,
    DEVICE_PRESETS_BY_PLATFORM,
    DEVICE_TABLE,
    FINGERPRINT_PLATFORM_BY_SYSTEM,
    HARDWARE_CONCURRENCY_CHOICES,
    HOST_DEVICE,
    MAC_GPU_FAMILIES,
    VISIBLE_PLATFORMS_BY_SYSTEM,
)
from antidetect.device import DeviceCatalog, HostDevice
from antidetect.gui.constants import (
    ABS_OWN_PC_HINT,
    AUTO_MAC_HINT,
    BROWSER_HINT_BY_KIND,
    DEVICE_OPTION_DISABLE,
    GPU_FORMAT_ERROR,
    HOST_MAC_HINT,
    MIXED_PLATFORMS,
    MIXED_SYSTEMS,
    NO_FIT_PC_HINT,
    NO_OTHER_PC_HINT,
    OTHER_CHIP_HINT,
    OTHER_CHIPS_TITLE,
    OTHER_PC_HINT,
    SAME_MAC_HINT,
    SCREEN_FORMAT_ERROR,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished, say_template
from antidetect.gui.slots import DEVICE_OPTION_LABEL, DEVICE_OPTION_SLOT
from antidetect.gui.structures import ProfileForm
from antidetect.gui.widgets import PropertySheet, TypedPicker
from antidetect.structures import (
    BrowserKind,
    DevicePreset,
    DisplayCard,
    FingerprintPlatform,
    Profile,
)


class DeviceFields:
    """
    Fields of the PC, or of the other Mac on a Mac and the other PC on Windows, that the identity
    of abs claims.
    """

    def __init__(self, form: ProfileForm):
        self.form: ProfileForm = form
        self.catalog: DeviceCatalog = DeviceCatalog()
        self.device_select: ui.select | None = None
        self.gpu_select: ui.select | None = None
        self.screen_select: ui.select | None = None
        self.details_box: ui.element | None = None
        self.mac_label: ui.label | None = None
        self.pc_label: ui.label | None = None
        self.typed_pickers: list[TypedPicker] = []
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
        # Workaround: '1920x1080' typed on a Russian keyboard has the Cyrillic letter \u0445.
        size: re.Match[str] | None = re.fullmatch(
            pattern=r'\s*(\d+)\s*[x\u0445×*]\s*(\d+)\s*',
            string=(text or '').casefold(),
        )
        if not size:
            return None

        return int(size[1]), int(size[2])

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

    @staticmethod
    def list_system_titles(titles: dict[str, str], current: str = '') -> dict[str, str]:
        """
        List the systems that sites do not see through on this computer, and the current one.
        """
        visible_platforms: frozenset[FingerprintPlatform] = (
            VISIBLE_PLATFORMS_BY_SYSTEM.get(sys.platform, frozenset())
        )
        hidden_names: set[str] = {
            platform.value
            for platform in visible_platforms
        }
        if hidden_names.intersection(MIXED_PLATFORMS):
            hidden_names.add(MIXED_SYSTEMS)

        return {
            name: title
            for name, title in titles.items()
            if name == current or name not in hidden_names
        }

    def is_own_mac(self) -> bool:
        """
        Check if the form asks for macOS on a Mac.
        """
        is_mac_asked: bool = self.form.fingerprint_platform in ('', FingerprintPlatform.MACOS)

        return sys.platform == 'darwin' and is_mac_asked

    def is_own_pc(self) -> bool:
        """
        Check if the form asks for Windows on Windows.
        """
        is_pc_asked: bool = self.form.fingerprint_platform in ('', FingerprintPlatform.WINDOWS)

        return sys.platform == 'win32' and is_pc_asked

    def is_own_linux(self) -> bool:
        """
        Check if the form asks for Linux on Linux.
        """
        is_linux_asked: bool = self.form.fingerprint_platform in (
            '',
            FingerprintPlatform.LINUX,
        )

        return sys.platform == 'linux' and is_linux_asked

    @classmethod
    def determine_kept_device(cls, profile: Profile) -> str | None:
        """
        Return the device that a profile really shows: 'host' for one older than the drawn Macs.
        """
        is_other: bool = cls.is_other_platform(profile.fingerprint_platform or '')
        is_older: bool = profile.device_table < AXES_TABLE
        if sys.platform == 'darwin' and not is_other and is_older:
            return HOST_DEVICE

        return profile.device

    def determine_platform(self) -> FingerprintPlatform | None:
        """
        Return the OS of a device with a graphics card, cores, memory and screen to edit, None for
        this computer, the Macs on a Mac and the PCs on Windows.
        """
        if self.is_own_linux():
            is_host: bool = self.form.device == HOST_DEVICE

            return None if is_host else FingerprintPlatform.LINUX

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
        options: dict[str, str] = {
            '': say('Auto: {label}', label=Formatter.device(auto.label)),
        }
        if DeviceCatalog.is_own_linux(platform):
            options[HOST_DEVICE] = say('This computer')
        for preset in DEVICE_PRESETS_BY_PLATFORM[platform]:
            if preset.weight or preset.name == self.form.device:
                options[preset.name] = Formatter.device(preset.label)

        return options

    def _is_chip_related(self, renderer: str) -> bool:
        """
        Check if a graphics chip draws like the one of this Mac: 'Apple M3 Pro' on an M4.
        """
        host_generation: str = (HostDevice.find_apple_chip() or 'Apple ?').split(' ')[1]
        generation: str = self.catalog.generate_gpu_label(renderer).split(' ')[1]

        return generation == host_generation or any(
            {generation, host_generation} <= family
            for family in MAC_GPU_FAMILIES
        )

    def _generate_mac_options(self) -> dict[str, str]:
        """
        Generate the picker of Macs: '' -> 'Auto: MacBook Pro 16 · M4 Pro · 24 GB'.
        """
        chip: str | None = HostDevice.find_apple_chip()
        host_title: str = say('This Mac · {chip}', chip=chip) if chip else say('This Mac')
        options: dict[str, str] = {'': say('Auto: this Mac')}
        if self.catalog.list_host_macs():
            auto: DevicePreset = self.catalog.determine_auto_device(
                platform=FingerprintPlatform.MACOS,
                seed=int(self.form.seed or 0),
                table=DEVICE_TABLE,
            )
            auto_label: str = Formatter.mac_label(auto.label)
            options = {
                '': say('Auto: {label}', label=auto_label),
                HOST_DEVICE: host_title,
            }
        other_options: dict[str, str] = {}
        for preset in DEVICE_PRESETS_BY_PLATFORM[FingerprintPlatform.MACOS]:
            if not preset.weight and preset.name != self.form.device:
                continue

            if self._is_chip_related(preset.gpu_renderer):
                options[preset.name] = Formatter.mac_label(preset.label)
            else:
                other_options[preset.name] = Formatter.mac_label(preset.label)
        if other_options:
            options |= {
                OTHER_CHIPS_TITLE: say(OTHER_CHIPS_TITLE),
                **other_options,
            }
        options.setdefault(
            self.form.device,
            host_title if self.form.device == HOST_DEVICE else self.form.device,
        )

        return options

    def _show_mac_hint(self):
        """
        Show what the picked Mac means, with a warning about a chip that draws in another way.
        """
        preset: DevicePreset | None = self.catalog.find_device(
            platform=FingerprintPlatform.MACOS,
            name=self.form.device,
        )
        text: str = ''
        if self.form.device == HOST_DEVICE:
            text = say(HOST_MAC_HINT)
        elif self.form.device:
            text = say(SAME_MAC_HINT)
        elif self.catalog.list_host_macs():
            text = say(AUTO_MAC_HINT)
        is_risky: bool = bool(
            preset and not self._is_chip_related(preset.gpu_renderer),
        )
        if is_risky:
            text = say(
                OTHER_CHIP_HINT,
                chip=HostDevice.find_apple_chip() or say('the chip of this Mac'),
            )
        self.mac_label.set_text(text)
        self.mac_label.classes(replace='hint warn' if is_risky else 'hint')
        self.mac_label.set_visibility(self.is_own_mac())

    def _find_picked_pc(self) -> DevicePreset | None:
        """
        Find the PC of the form.
        """
        return self.catalog.find_device(
            platform=FingerprintPlatform.WINDOWS,
            name=self.form.device,
        )

    def _generate_pc_options(self) -> dict[str, str]:
        """
        Generate the picker of PCs on Windows: '' -> 'This PC · NVIDIA GeForce RTX 4060'.
        """
        card: DisplayCard | None = HostDevice.find_main_card()
        host_title: str = (
            say('This PC · {name}', name=card.name) if card else say('This PC')
        )
        # A saved profile with `"device": null` shows this PC, a new one with it gets another PC.
        host_name: str = HOST_DEVICE if self.form.device else ''
        options: dict[str, str] = {host_name: host_title}
        for preset in self.catalog.list_other_pcs():
            options[preset.name] = Formatter.device(
                self.catalog.generate_pc_label(preset),
            )
        picked: DevicePreset | None = self._find_picked_pc()
        if picked:
            picked_label: str = Formatter.device(
                self.catalog.generate_pc_label(picked),
            )
            options.setdefault(picked.name, picked_label)
        options.setdefault(self.form.device, self.form.device)

        return options

    def _show_pc_hint(self):
        """
        Show what the picked PC means, with a warning about one that this PC cannot show well.
        """
        picked: DevicePreset | None = self._find_picked_pc()
        problem: str = self.catalog.find_pc_problem(picked) if picked else ''
        text: str = say(HOST_MAC_HINT)
        if picked:
            text = say_finished(problem) or say(OTHER_PC_HINT)
        elif self.catalog.determine_host_generation() is None:
            text += f' {say(NO_OTHER_PC_HINT)}'
        elif not self.catalog.list_other_pcs():
            text += f' {say(NO_FIT_PC_HINT)}'
        self.pc_label.set_text(text)
        self.pc_label.classes(replace='hint warn' if problem else 'hint')
        self.pc_label.set_visibility(self.is_own_pc())

    @staticmethod
    def generate_browser_hint(browser: BrowserKind) -> str:
        """
        Generate what a browser is good for, without other devices on a PC that shows only itself.
        """
        is_pc: bool = browser is BrowserKind.ABS and sys.platform == 'win32'
        if is_pc and not DeviceCatalog().list_other_pcs():
            return say(ABS_OWN_PC_HINT)

        return say(BROWSER_HINT_BY_KIND[browser])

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

    def _add_gpu(self, text: str) -> bool:
        """
        Put a pasted WebGL renderer into the form and the picker, False when it is not one.
        """
        renderer: str = ' '.join(text.split())
        if not re.fullmatch(r'ANGLE \(.+, .+\)', renderer):
            return False

        self.form.gpu_renderer = renderer
        self._update_options(self.determine_platform())

        return True

    def _add_screen(self, text: str) -> bool:
        """
        Put a typed screen into the form and the picker, False when it is not one.
        """
        size: tuple[int, int] | None = self._parse_screen(text)
        if not size or min(size) < 200 or max(size) > 10000:
            return False

        self.form.screen = self._generate_screen_text(*size)
        self._update_options(self.determine_platform())

        return True

    def take_typed(self):
        """
        Take the texts that are typed into the pickers of a PC.
        """
        if not self.determine_platform():
            return

        for picker in self.typed_pickers:
            picker.take_typed()

    def _update_macs(self):
        """
        Put the Macs into the picker with the one of the form.
        """
        self.device_select.set_options(
            self._generate_mac_options(),
            value=self.form.device,
        )
        self._show_mac_hint()

    def _update_pcs(self):
        """
        Put the PCs into the picker on Windows with the one of the form.
        """
        self.device_select.set_options(
            self._generate_pc_options(),
            value=self.form.device,
        )
        self._show_pc_hint()

    def _find_drawn_pc(self, seed: int | str) -> str:
        """
        Find the PC that a seed draws on Windows, '' for none.
        """
        draft: Profile = Profile(name='', seed=int(seed or 0))

        return self.catalog.find_drawn_pc(draft) or ''

    def _refresh_own_system(
        self,
        is_system_change: bool,
        is_device_change: bool,
    ):
        """
        Refill the picker of Macs or PCs, a device of another OS goes.
        """
        platform: FingerprintPlatform | None = (
            FINGERPRINT_PLATFORM_BY_SYSTEM.get(sys.platform)
        )
        if (
            is_system_change
            and self.catalog.find_platform(self.form.device) is not platform
        ):
            self.form.device = self._find_drawn_pc(self.form.seed)

        if self.is_own_pc() and self.pc_label:
            self._update_pcs()
        if not self.is_own_mac():
            return

        if is_system_change or is_device_change:
            self.form.device_table = DEVICE_TABLE

        if self.device_select:
            self._update_macs()

    def _fill_from_preset(self, platform: FingerprintPlatform):
        """
        Fill the GPU, cores, memory and screen of the form from its device.
        """
        preset: DevicePreset = self.determine_preset(platform)
        self.form.gpu_renderer = preset.gpu_renderer
        self.form.hardware_concurrency = preset.hardware_concurrency
        self.form.device_memory = preset.device_memory
        self.form.screen = self._generate_screen_text(preset.screen_width, preset.screen_height)

    def _show_details(self):
        """
        Show the parts of a PC for another OS and the hint of the picked Mac or PC.
        """
        if self.details_box:
            self.details_box.set_visibility(bool(self.determine_platform()))
            self.mac_label.set_visibility(self.is_own_mac())
        if self.pc_label:
            self.pc_label.set_visibility(self.is_own_pc())

    def refresh(self):
        """
        Refill the device fields after a change of the OS, the device or the seed.
        """
        shown: tuple[str, str, int] = self._determine_shown()
        if shown == self.shown:
            return

        is_system_change: bool = shown[0] != self.shown[0]
        is_device_change: bool = shown[1] != self.shown[1]
        is_seed_change: bool = not is_system_change and not is_device_change
        old_seed: int = self.shown[2]
        self.shown = shown
        platform: FingerprintPlatform | None = self.determine_platform()
        self._show_details()
        if is_seed_change and self.form.device == self._find_drawn_pc(old_seed):
            self.form.device = self._find_drawn_pc(self.form.seed)
        if not platform:
            self._refresh_own_system(
                is_system_change=is_system_change,
                is_device_change=is_device_change,
            )
            self.shown = self._determine_shown()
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

    def show_loaded(self):
        """
        Show the pickers with the device that was put into the form.
        """
        if not self.device_select:
            self.shown = self._determine_shown()
            return

        self.shown = self._determine_shown()
        self._show_details()
        platform: FingerprintPlatform | None = self.determine_platform()
        if platform:
            self._update_options(platform)
        elif self.is_own_linux():
            self._update_options(FingerprintPlatform.LINUX)
        elif self.is_own_mac():
            self._update_macs()
        elif self.is_own_pc() and self.pc_label:
            self._update_pcs()

    def load(self, profile: Profile) -> dict[str, JsonValue]:
        """
        Fill the device fields from a profile and return its identity keys without them.
        """
        self.form.device = self.determine_kept_device(profile) or ''
        self.shown = self._determine_shown()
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

        return {
            key: value
            for key, value in profile.fingerprint_config.items()
            if key not in DEVICE_KEYS
        }

    def generate_device_name(self) -> str | None:
        """
        Return the device that the profile keeps, None for Auto.
        """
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

    def _add_details(
        self,
        gpu_options: dict[str, str],
        screen_options: list[str],
    ):
        """
        Add the GPU, cores, memory and screen of a PC.
        """
        with PropertySheet.add_row(say('Graphics card')):
            self.gpu_select = ui.select(gpu_options, with_input=True)
            self.gpu_select.bind_value(self.form, 'gpu_renderer')
            PropertySheet.name_control(control=self.gpu_select, title=say('Graphics card'))
            ui.label(say('Pick one, or paste a WebGL renderer.')).classes('hint')
        with PropertySheet.add_row(say('CPU cores')):
            cores_select: ui.select = ui.select(self._generate_number_options(
                choices=HARDWARE_CONCURRENCY_CHOICES,
                value=self.form.hardware_concurrency,
            ))
            cores_select.bind_value(self.form, 'hardware_concurrency')
            PropertySheet.name_control(control=cores_select, title=say('CPU cores'))
        memory_choices: list[int] = self._generate_number_options(
            choices=DEVICE_MEMORY_CHOICES,
            value=self.form.device_memory,
        )
        memory_options: dict[int, str] = {
            memory_gb: say('{memory_gb} GB', memory_gb=memory_gb)
            for memory_gb in memory_choices
        }
        with PropertySheet.add_row(say('Memory')):
            memory_select: ui.select = ui.select(memory_options)
            memory_select.bind_value(self.form, 'device_memory')
            PropertySheet.name_control(control=memory_select, title=say('Memory'))
        with PropertySheet.add_row(say('Screen')):
            self.screen_select = ui.select(screen_options, with_input=True)
            self.screen_select.bind_value(self.form, 'screen')
            PropertySheet.name_control(control=self.screen_select, title=say('Screen'))
        self.typed_pickers = [
            TypedPicker(
                select=self.gpu_select,
                form=self.form,
                field_name='gpu_renderer',
                wrong_text=say(GPU_FORMAT_ERROR),
                add_value=self._add_gpu,
            ),
            TypedPicker(
                select=self.screen_select,
                form=self.form,
                field_name='screen',
                wrong_text=say(SCREEN_FORMAT_ERROR),
                add_value=self._add_screen,
            ),
        ]

    def add(self):
        """
        Add the device picker and the GPU, cores, memory and screen of the device.
        """
        platform: FingerprintPlatform | None = self.determine_platform()
        device_options: dict[str, str] = {'': say('Auto')}
        gpu_options: dict[str, str] = {}
        screen_options: list[str] = []
        if platform:
            device_options = self._generate_device_options(platform)
            gpu_options = self._generate_gpu_options(platform)
            screen_options = self._generate_screen_options(platform)
        elif self.is_own_mac():
            device_options = self._generate_mac_options()
        elif self.is_own_pc():
            device_options = self._generate_pc_options()
        elif self.is_own_linux():
            device_options = self._generate_device_options(
                FingerprintPlatform.LINUX,
            )
        # Trap: ui.select turns a value missing from its options, 'macbook-9', into None.
        device_options.setdefault(self.form.device, self.form.device)
        with PropertySheet.add_row(say('Device')):
            self.device_select = ui.select(device_options, with_input=True)
            self.device_select.props[':option-disable'] = say_template(DEVICE_OPTION_DISABLE)
            self.device_select.props[':option-label'] = say_template(DEVICE_OPTION_LABEL)
            self.device_select.add_slot('option', DEVICE_OPTION_SLOT)
            self.device_select.bind_value(self.form, 'device')
            self.device_select.on_value_change(self.refresh)
            PropertySheet.name_control(control=self.device_select, title=say('Device'))
            self.mac_label = ui.label()
            if sys.platform == 'win32':
                self.pc_label = ui.label()
                self._show_pc_hint()
        self._show_mac_hint()
        with ui.element('div').classes('sheet') as self.details_box:
            self._add_details(
                gpu_options=gpu_options,
                screen_options=screen_options,
            )
        self._show_details()
