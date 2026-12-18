import sys
from collections.abc import Callable
from functools import partial
from pathlib import Path

from nicegui import ui
from nicegui.events import ValueChangeEventArguments
from pydantic import JsonValue

from antidetect.abs_install import AbsInstallation
from antidetect.browser import ChromeSetup
from antidetect.constants import (
    DEVICE_BOUND_KEYS,
    FINGERPRINT_PLATFORM_BY_SYSTEM,
    SEED_OFF_VALUES,
)
from antidetect.device import DeviceCatalog, HostDevice
from antidetect.gui.constants import (
    BROWSER_TITLE_BY_KIND,
    CHROMIUM_NOTE,
    DEAD_PROXY_NOTE,
    FAILED_PROXY_NOTE,
    FINGERPRINT_PLATFORM_TITLE_BY_NAME,
    FOREIGN_NOISE_TEXT,
    HOST_GPU_TEXT,
    HOST_NOISE_NOTE,
    HOST_NOISE_TEXT,
    KEPT_FINGERPRINT_WARNING,
    LEGACY_FOLDER_TEXT,
    LINKED_DATA_WARNING,
    LINKED_PROFILES_NOTE,
    NO_GPU_NOTE,
    NO_PROXY_NOTE,
    NOTE_LOOK_BY_TONE,
    REAL_DEVICE_TEXT,
    RESET_DATA_TEXT,
    SEED_OFF_NOTE,
    SEED_OFF_TEXT,
    UNCHECKED_PROXY_NOTE,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.state import GuiState
from antidetect.gui.structures import (
    FingerprintSummary,
    SummaryLine,
    SummaryNote,
)
from antidetect.manager import ProfileAlreadyRunningError
from antidetect.store import Store
from antidetect.structures import (
    AbsBuild,
    BrowserKind,
    DevicePreset,
    FingerprintPlatform,
    GeoInfo,
    LaunchPlan,
    Profile,
    Proxy,
    ProxyEntry,
    WebRtcPolicy,
    generate_seed,
)


class FingerprintSummarizer:
    """
    Device and place of a profile from the same launch plan and identity file as its start.
    """

    def __init__(self, store: Store):
        self.store: Store = store
        self.catalog: DeviceCatalog = DeviceCatalog()
        self.formatter: Formatter = Formatter()

    @staticmethod
    def _generate_size_text(size: tuple[int, int]) -> str:
        """
        Generate the text of a size: (1920, 1080) -> '1920 × 1080'.
        """
        return f'{size[0]} × {size[1]}'

    def _generate_browser_title(self, profile: Profile) -> str:
        """
        Generate the browser that sites see: abs shows Google Chrome of its own version.
        """
        if profile.browser is not BrowserKind.ABS:
            return BROWSER_TITLE_BY_KIND[profile.browser]

        build: AbsBuild | None = None
        if not self.store.settings.abs_path:
            build = AbsInstallation().find_newest_build()
        if not build:
            return 'Google Chrome'

        major: str = build.version.split('.', 1)[0]

        return f'Google Chrome {major}'

    @staticmethod
    def _generate_host_title(profile: Profile) -> str:
        """
        Generate the device line of the real hardware: 'This Mac · Apple M2 Pro'.
        """
        if profile.browser is not BrowserKind.ABS:
            return 'This computer, as it is'

        computer: str = 'This Mac' if sys.platform == 'darwin' else 'This computer'
        chip: str | None = HostDevice.find_apple_chip()

        return f'{computer} · {chip}' if chip else computer

    def generate_device_title(self, profile: Profile) -> str:
        """
        Generate the device line of a profile: 'Laptop · Intel Iris Xe Graphics · Core i7-1255U'.
        """
        platform: FingerprintPlatform | None = None
        if ChromeSetup.is_identity_enabled(profile):
            platform = ChromeSetup.determine_foreign_platform(profile)
        if not platform:
            return self._generate_host_title(profile)

        renderer: JsonValue = profile.fingerprint_config.get('gpu_renderer')
        if isinstance(renderer, str):
            gpu_label: str = self.catalog.generate_gpu_label(renderer)

            return f'Changed device · {gpu_label}'

        preset: DevicePreset = self.catalog.determine_device(
            profile=profile,
            platform=platform,
        )

        return preset.label

    def _generate_system_title(self, profile: Profile, is_real: bool) -> str:
        """
        Generate the OS and the browser line: 'Windows · Google Chrome 159'.
        """
        platform: FingerprintPlatform = FINGERPRINT_PLATFORM_BY_SYSTEM.get(
            sys.platform,
            FingerprintPlatform.WINDOWS,
        )
        if ChromeSetup.is_identity_enabled(profile):
            platform = ChromeSetup.determine_platform(profile)
        parts: list[str] = [
            FINGERPRINT_PLATFORM_TITLE_BY_NAME[platform],
            self._generate_browser_title(profile),
        ]
        if is_real:
            parts.append('real hardware')

        return ' · '.join(parts)

    @staticmethod
    def _determine_source(profile: Profile, key: str) -> str:
        """
        Return the source caption of an identity key: 'changed' when the profile sets it.
        """
        return 'changed' if key in profile.fingerprint_config else ''

    def _generate_hardware_lines(
        self,
        profile: Profile,
        fingerprint: dict[str, JsonValue],
    ) -> list[SummaryLine]:
        """
        Generate the graphics card, CPU and memory lines of the identity file or this computer.
        """
        renderer: JsonValue = fingerprint.get('gpu_renderer')
        gpu_line: SummaryLine = SummaryLine(
            title='Graphics card',
            value=HostDevice.find_apple_chip() or HOST_GPU_TEXT,
            source='real',
        )
        if isinstance(renderer, str):
            gpu_line = SummaryLine(
                title='Graphics card',
                value=self.catalog.generate_gpu_label(renderer),
                source=self._determine_source(profile=profile, key='gpu_renderer'),
            )
        cores: JsonValue = fingerprint.get('hardware_concurrency')
        cores_line: SummaryLine = SummaryLine(
            title='CPU',
            value=f'{HostDevice.determine_cores()} cores',
            source='real',
        )
        if isinstance(cores, int):
            cores_line = SummaryLine(
                title='CPU',
                value=f'{cores} cores',
                source=self._determine_source(
                    profile=profile,
                    key='hardware_concurrency',
                ),
            )
        memory_mb: int = HostDevice.determine_memory_mb()
        memory_gb: int = HostDevice.round_device_memory(memory_mb)
        memory_line: SummaryLine = SummaryLine(
            title='Memory',
            value=f'{memory_gb} GB',
            source='real',
        )
        memory: JsonValue = fingerprint.get('device_memory')
        if isinstance(memory, int):
            memory_line = SummaryLine(
                title='Memory',
                value=f'{memory} GB',
                source=self._determine_source(profile=profile, key='device_memory'),
            )

        return [gpu_line, cores_line, memory_line]

    def _generate_screen_lines(
        self,
        plan: LaunchPlan,
        is_identity: bool,
    ) -> list[SummaryLine]:
        """
        Generate the screen and window lines.
        """
        profile: Profile = plan.profile
        screen_line: SummaryLine = SummaryLine(
            title='Screen',
            value='The screen of this computer',
            source='real',
        )
        if plan.screen and is_identity:
            screen_line = SummaryLine(
                title='Screen',
                value=self._generate_size_text(plan.screen),
                source=self._determine_source(profile=profile, key='screen_width'),
            )
        window_line: SummaryLine = SummaryLine(title='Window', value='As you left it')
        if profile.window_width and profile.window_height:
            window_line = SummaryLine(
                title='Window',
                value=self._generate_size_text(
                    (profile.window_width, profile.window_height),
                ),
                source='set by you',
            )
        elif plan.window and plan.screen:
            window_line = SummaryLine(
                title='Window',
                value=self._generate_size_text(plan.window),
            )
        elif plan.window:
            window_text: str = self._generate_size_text(plan.window)
            window_line = SummaryLine(
                title='Window',
                value=f'{window_text} at the first start',
            )

        return [screen_line, window_line]

    def _generate_device_notes(self, profile: Profile) -> list[SummaryNote]:
        """
        Generate the warnings and footnotes of the device part.
        """
        notes: list[SummaryNote] = []
        is_identity: bool = ChromeSetup.is_identity_enabled(profile)
        is_foreign: bool = bool(ChromeSetup.determine_foreign_platform(profile))
        if profile.browser is BrowserKind.ABS and not is_identity:
            notes.append(SummaryNote(text=SEED_OFF_NOTE, tone='warning'))
        elif is_identity and not is_foreign:
            notes.append(SummaryNote(text=HOST_NOISE_NOTE))
        if not is_foreign and sys.platform == 'linux':
            notes.append(SummaryNote(text=NO_GPU_NOTE))
        if profile.browser is not BrowserKind.ABS:
            browser_title: str = BROWSER_TITLE_BY_KIND[profile.browser]
            notes.append(SummaryNote(
                text=LINKED_PROFILES_NOTE.format(browser=browser_title),
                tone='warning',
            ))
        if profile.browser is BrowserKind.CHROMIUM:
            notes.append(SummaryNote(text=CHROMIUM_NOTE, tone='warning'))

        return notes

    def _generate_webrtc_line(
        self,
        plan: LaunchPlan,
        geo: GeoInfo | None,
    ) -> SummaryLine:
        """
        Generate the WebRTC line: abs shows the exit IP, other browsers behind a proxy none.
        """
        policy: WebRtcPolicy = plan.profile.webrtc
        if policy is WebRtcPolicy.DISABLED:
            return SummaryLine(title='WebRTC', value='Off: sites see no WebRTC addresses')

        if not plan.proxy:
            return SummaryLine(title='WebRTC', value='As on this computer')

        if policy is WebRtcPolicy.REAL:
            return SummaryLine(title='WebRTC', value='Can show your real IP', tone='negative')

        if plan.profile.browser is not BrowserKind.ABS:
            return SummaryLine(
                title='WebRTC',
                value='No addresses: WebRTC stays behind the proxy',
            )

        exit_ip: str = geo.ip if geo else 'the exit IP of the proxy'

        return SummaryLine(title='WebRTC', value=f'Shows only {exit_ip}')

    def _generate_place_lines(
        self,
        plan: LaunchPlan,
        geo: GeoInfo | None,
        source: str,
    ) -> list[SummaryLine]:
        """
        Generate the IP, timezone, languages and geolocation lines.
        """
        profile: Profile = plan.profile
        lines: list[SummaryLine] = []
        if geo:
            place: str = f'{geo.ip} · {self.formatter.place(geo)}'
            lines.append(SummaryLine(title='IP', value=place, source=source))
        if plan.timezone:
            lines.append(SummaryLine(
                title='Timezone',
                value=plan.timezone,
                source='set by you' if profile.timezone else source,
            ))
        if plan.languages:
            lines.append(SummaryLine(
                title='Languages',
                value=', '.join(plan.languages),
                source='set by you' if profile.language else source,
            ))
        if plan.geolocation and geo:
            lines.append(SummaryLine(
                title='Geolocation',
                value=self.formatter.place(geo),
                source=source,
            ))
        elif not profile.geolocation:
            lines.append(SummaryLine(
                title='Geolocation',
                value='Of this computer, if you allow a site',
                tone='warning',
            ))

        return lines

    @staticmethod
    def _generate_unchecked_lines(plan: LaunchPlan) -> list[SummaryLine]:
        """
        Generate the place lines of a proxy that was never checked, with the values set by you.
        """
        profile: Profile = plan.profile
        unknown_text: str = 'Known after the check'
        lines: list[SummaryLine] = [SummaryLine(title='IP', value=unknown_text)]
        timezone_line: SummaryLine = SummaryLine(title='Timezone', value=unknown_text)
        if profile.timezone:
            timezone_line = SummaryLine(
                title='Timezone',
                value=profile.timezone,
                source='set by you',
            )
        languages_line: SummaryLine = SummaryLine(title='Languages', value=unknown_text)
        if profile.language and plan.languages:
            languages_line = SummaryLine(
                title='Languages',
                value=', '.join(plan.languages),
                source='set by you',
            )
        geolocation_line: SummaryLine = SummaryLine(
            title='Geolocation',
            value='Of this computer, if you allow a site',
            tone='warning',
        )
        if profile.geolocation:
            geolocation_line = SummaryLine(title='Geolocation', value=unknown_text)
        lines.extend([timezone_line, languages_line, geolocation_line])

        return lines

    def _generate_location(
        self,
        plan: LaunchPlan,
        entry: ProxyEntry | None,
    ) -> tuple[list[SummaryLine], list[SummaryNote]]:
        """
        Generate the place part from the last check of the proxy.
        """
        if not entry:
            lines: list[SummaryLine] = self._generate_place_lines(plan=plan, geo=None, source='')

            return [*lines, self._generate_webrtc_line(plan=plan, geo=None)], [
                SummaryNote(text=NO_PROXY_NOTE, tone='warning'),
            ]

        if not entry.check:
            unknown_lines: list[SummaryLine] = [
                *self._generate_unchecked_lines(plan),
                self._generate_webrtc_line(plan=plan, geo=None),
            ]

            return unknown_lines, [SummaryNote(text=UNCHECKED_PROXY_NOTE)]

        geo: GeoInfo | None = entry.check.geo
        notes: list[SummaryNote] = []
        source: str = 'from the proxy'
        if not geo:
            dead_note: str = DEAD_PROXY_NOTE.format(error=entry.check.error)

            return [], [SummaryNote(text=dead_note, tone='negative')]

        if not entry.check.is_ok:
            source = 'last known'
            failed_note: str = FAILED_PROXY_NOTE.format(error=entry.check.error)
            notes.append(SummaryNote(text=failed_note, tone='warning'))
        if plan.profile.timezone and plan.profile.timezone != geo.timezone:
            differs_note: str = f'The timezone differs from the proxy: {geo.timezone}'
            notes.append(SummaryNote(text=differs_note, tone='warning'))
        lines = self._generate_place_lines(plan=plan, geo=geo, source=source)

        return [*lines, self._generate_webrtc_line(plan=plan, geo=geo)], notes

    def summarize(
        self,
        profile: Profile,
        browser_path: Path,
    ) -> FingerprintSummary:
        """
        Summarize what sites see of a profile with the last check of its proxy.
        """
        entry: ProxyEntry | None = self.store.proxy_by_id.get(profile.proxy_id or '')
        proxy: Proxy | None = self.store.parse_proxy(entry) if entry else None
        geo: GeoInfo | None = entry.check.geo if entry and entry.check else None
        setup: ChromeSetup = ChromeSetup(self.store.settings)
        plan: LaunchPlan = setup.generate_plan(
            profile=profile,
            user_data_dir=browser_path,
            proxy=proxy,
            browser_proxy=proxy.server if proxy else None,
            geo=geo,
            headless=False,
            cdp=False,
            extension_paths=[],
        )
        is_identity: bool = setup.is_identity_enabled(profile)
        fingerprint: dict[str, JsonValue] = {}
        if is_identity:
            fingerprint = setup.generate_fingerprint(plan)
        is_foreign: bool = bool(setup.determine_foreign_platform(profile))
        is_foreign = is_foreign and is_identity
        noise: str = 'Noise of its own'
        if not is_identity:
            browser_title: str = BROWSER_TITLE_BY_KIND[profile.browser]
            noise = f'Real: the same in every {browser_title} profile here'
        hardware_lines: list[SummaryLine] = self._generate_hardware_lines(
            profile=profile,
            fingerprint=fingerprint,
        )
        device_lines: list[SummaryLine] = [
            *hardware_lines,
            *self._generate_screen_lines(plan=plan, is_identity=is_identity),
            SummaryLine(title='Canvas, audio, WebGL', value=noise),
        ]
        location_lines, location_notes = self._generate_location(
            plan=plan,
            entry=entry,
        )

        return FingerprintSummary(
            device_title=self.generate_device_title(profile),
            system_title=self._generate_system_title(
                profile=profile,
                is_real=not is_foreign,
            ),
            device_lines=device_lines,
            device_notes=self._generate_device_notes(profile),
            location_lines=location_lines,
            location_notes=location_notes,
            is_renewable=profile.browser is BrowserKind.ABS,
        )


class FingerprintCard:
    """
    Card of the editor with what sites see of the profile.
    """

    def __init__(self):
        self.header_box: ui.column | None = None
        self.renew_button: ui.button | None = None
        self.device_box: ui.column | None = None
        self.location_box: ui.column | None = None

    @staticmethod
    def add_note(note: SummaryNote):
        """
        Add a warning or a footnote with the icon of its tone.
        """
        icon, color = NOTE_LOOK_BY_TONE[note.tone]
        with ui.row().classes('w-full items-start no-wrap gap-2'):
            ui.icon(icon, size='18px').classes(color)
            note_label: ui.label = ui.label(note.text).classes('text-body2 col')
            if note.tone == 'negative':
                note_label.classes('text-negative')

    @staticmethod
    def _add_lines(lines: list[SummaryLine]):
        """
        Add the lines of a part of the card in three columns.
        """
        grid: ui.grid = ui.grid(columns='136px minmax(0, 1fr) auto')
        with grid.classes('w-full gap-x-3 gap-y-1 items-baseline'):
            for line in lines:
                ui.label(line.title).classes('text-caption text-grey-7')
                value_label: ui.label = ui.label(line.value)
                value_label.classes('text-body2 summary-value')
                if line.tone:
                    value_label.classes(f'text-{line.tone}')
                ui.label(line.source).classes('text-caption text-grey-6 text-right')

    def add_header(self, on_renew: Callable[[], None]):
        """
        Add the device line, the OS line and the New fingerprint button.
        """
        with ui.row().classes('w-full items-start no-wrap'):
            self.header_box = ui.column().classes('col gap-0')
            self.renew_button = ui.button('New fingerprint', icon='casino', on_click=on_renew)
            self.renew_button.props('outline dense no-caps').classes('q-px-sm')

    def add_device(self):
        """
        Add the box of the device lines.
        """
        self.device_box = ui.column().classes('w-full gap-2')

    def add_location(self):
        """
        Add the box of the place lines.
        """
        self.location_box = ui.column().classes('w-full gap-2')

    def show(self, summary: FingerprintSummary):
        """
        Show a summary in the boxes of the card.
        """
        self.header_box.clear()
        with self.header_box:
            ui.label(summary.device_title).classes('text-subtitle1 text-weight-medium')
            ui.label(summary.system_title).classes('text-caption text-grey-7')
        self.renew_button.set_visibility(summary.is_renewable)
        self.device_box.clear()
        with self.device_box:
            self._add_lines(summary.device_lines)
            for note in summary.device_notes:
                self.add_note(note)
        self.location_box.clear()
        with self.location_box:
            for note in summary.location_notes:
                self.add_note(note)
            self._add_lines(summary.location_lines)


class FreshStartDialog:
    """
    Dialog that gives profiles a new fingerprint, deletes their browser data, or both.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state
        self.store: Store = state.manager.store
        self.summarizer: FingerprintSummarizer = FingerprintSummarizer(
            self.store,
        )
        self.profiles: list[Profile] = []
        self.seed: int = generate_seed()
        self.is_renewed: bool = True
        self.is_reset: bool = False
        self.title_label: ui.label | None = None
        self.renew_box: ui.column | None = None
        self.draw_button: ui.button | None = None
        self.notes_box: ui.column | None = None
        self.apply_button: ui.button | None = None
        self.on_done: Callable[[], None] | None = None

    def _list_abs_profiles(self) -> list[Profile]:
        """
        Return the profiles on abs, the only browser that takes a fingerprint.
        """
        return [
            profile
            for profile in self.profiles
            if profile.browser is BrowserKind.ABS
        ]

    def _list_running_names(self) -> list[str]:
        """
        Return the names of the profiles with an open browser.
        """
        return [
            profile.name
            for profile in self.profiles
            if self.state.manager.is_running(profile.profile_id)
        ]

    def _generate_subject(self) -> str:
        """
        Generate who the dialog changes: 'Shop DE' or '3 profiles'.
        """
        if len(self.profiles) == 1:
            return self.profiles[0].name

        return f'{len(self.profiles)} profiles'

    def _generate_other_browsers(self) -> str:
        """
        Generate the browsers that show the real device: 'Google Chrome and Chromium'.
        """
        titles: set[str] = {
            BROWSER_TITLE_BY_KIND[profile.browser]
            for profile in self.profiles
            if profile.browser is not BrowserKind.ABS
        }

        return ' and '.join(sorted(titles))

    def _add_preview(self, profile: Profile):
        """
        Add the device that a profile has now and the one that it gets.
        """
        changes: dict[str, JsonValue] = self.store.generate_fingerprint_changes(
            fingerprint_config=profile.fingerprint_config,
            seed=self.seed,
        )
        renewed: Profile = profile.model_copy(update=changes)
        if not ChromeSetup.determine_foreign_platform(renewed):
            ui.label(HOST_NOISE_TEXT).classes('text-caption text-grey-7')
            return

        ui.label(FOREIGN_NOISE_TEXT).classes('text-caption text-grey-7')
        now_title: str = self.summarizer.generate_device_title(profile)
        new_title: str = self.summarizer.generate_device_title(renewed)
        ui.label(f'Now: {now_title}').classes('text-body2 text-grey-7')
        ui.label(f'New: {new_title}').classes('text-body2 text-weight-medium')
        self.draw_button.set_visibility(True)

    def _add_dropped_keys(self):
        """
        Add the own identity keys of the profiles that the new fingerprint drops.
        """
        keys: set[str] = {
            key
            for profile in self._list_abs_profiles()
            for key in profile.fingerprint_config
            if key in DEVICE_BOUND_KEYS
        }
        seed_values: list[str] = [
            str(profile.fingerprint_config['seed']).lower()
            for profile in self._list_abs_profiles()
            if 'seed' in profile.fingerprint_config
        ]
        if any(value in SEED_OFF_VALUES for value in seed_values):
            ui.label(SEED_OFF_TEXT).classes('text-caption text-warning')
        keys.discard('seed')
        if keys:
            key_names: str = ', '.join(sorted(keys))
            ui.label(f'Your keys go away: {key_names}').classes('text-caption text-grey-7')

    def _show_renew(self):
        """
        Show what the new fingerprint changes.
        """
        self.renew_box.clear()
        self.draw_button.set_visibility(False)
        abs_profiles: list[Profile] = self._list_abs_profiles()
        other_count: int = len(self.profiles) - len(abs_profiles)
        with self.renew_box:
            if not abs_profiles:
                real_text: str = REAL_DEVICE_TEXT.format(
                    browser=self._generate_other_browsers(),
                )
                ui.label(real_text).classes('text-caption text-grey-7')
                return

            if len(self.profiles) == 1:
                self._add_preview(abs_profiles[0])
            else:
                bulk_text: str = f'For {len(abs_profiles)} profiles on abs.'
                other_browsers: str = self._generate_other_browsers()
                if other_count:
                    bulk_text += f' {other_count} on {other_browsers} keep the real device.'
                ui.label(bulk_text).classes('text-caption text-grey-7')
            self._add_dropped_keys()

    def _show_notes(self):
        """
        Show the warnings of the chosen actions.
        """
        self.notes_box.clear()
        has_data: bool = any(
            self.store.has_browser_data(profile)
            for profile in self.profiles
        )
        running_names: list[str] = self._list_running_names()
        notes: list[SummaryNote] = []
        if self.is_renewed and not self.is_reset and has_data:
            notes.append(SummaryNote(text=LINKED_DATA_WARNING, tone='warning'))
        if self.is_reset and not self.is_renewed and self._list_abs_profiles():
            notes.append(SummaryNote(text=KEPT_FINGERPRINT_WARNING, tone='warning'))
        running_text: str = f'{len(running_names)} of them are running'
        if len(self.profiles) == 1:
            running_text = f'{self.profiles[0].name} is running'
        closing_text: str = 'it closes first'
        if len(running_names) > 1:
            closing_text = 'they close first'
        if running_names and self.is_reset:
            notes.append(SummaryNote(text=f'{running_text}: {closing_text}.'))
        elif running_names and self.is_renewed:
            notes.append(SummaryNote(
                text=f'{running_text}: the new fingerprint applies on the next start.',
            ))
        with self.notes_box:
            for note in notes:
                FingerprintCard.add_note(note)

    def _show_state(self):
        """
        Show the title, the texts and the main button of the chosen actions.
        """
        subject: str = self._generate_subject()
        title: str = f'New fingerprint for {subject}?'
        button_title: str = 'New fingerprint'
        if self.is_renewed and self.is_reset:
            title = f'Fresh start for {subject}?'
            button_title = 'Fresh start'
        elif self.is_reset:
            title = f'Reset browser data of {subject}?'
            button_title = 'Reset data'
        self.title_label.set_text(title)
        self.apply_button.set_text(button_title)
        color: str = 'negative' if self.is_reset else 'primary'
        self.apply_button.props(f'color={color}')
        self.apply_button.set_enabled(self.is_renewed or self.is_reset)
        self._show_renew()
        self._show_notes()

    def _draw_another(self):
        """
        Draw another seed for the new fingerprint.
        """
        self.seed = generate_seed()
        self._show_state()

    def _toggle_renew(self, event: ValueChangeEventArguments):
        """
        Turn the new fingerprint on or off.
        """
        self.is_renewed = event.value
        self._show_state()

    def _toggle_reset(self, event: ValueChangeEventArguments):
        """
        Turn the reset of the browser data on or off.
        """
        self.is_reset = event.value
        self._show_state()

    async def reset(self, profile: Profile, seed: int | None = None) -> bool:
        """
        Delete the browser data of a profile, renew the fingerprint by a seed, return success.
        """
        try:
            await self.state.manager.reset_browser_data(
                profile_id=profile.profile_id,
                seed=seed,
            )

        except ProfileAlreadyRunningError as error:
            ui.notify(str(error), type='negative', multi_line=True, timeout=15000)
            return False

        except OSError as error:
            ui.notify(
                f'Browser data of {profile.name} was not deleted: {error}. Close its windows '
                'and try again.',
                type='negative',
                multi_line=True,
                timeout=15000,
            )
            return False

        return True

    def _generate_done_text(self, done_profiles: list[Profile]) -> str:
        """
        Generate the notice of what the dialog did: '3 profiles start fresh'.
        """
        if len(self.profiles) > 1:
            text: str = f'{len(done_profiles)} profiles got a new fingerprint'
            if self.is_reset:
                text = f'Browser data of {len(done_profiles)} profiles deleted'
            if self.is_reset and self.is_renewed:
                text = f'{len(done_profiles)} profiles start fresh'
            abs_count: int = len(self._list_abs_profiles())
            other_count: int = len(self.profiles) - abs_count
            other_browsers: str = self._generate_other_browsers()
            if self.is_renewed and other_count:
                text += f' · {other_count} on {other_browsers} keep the real device'

            return text

        profile: Profile = done_profiles[0]
        is_fresh: bool = self.is_renewed and profile.browser is BrowserKind.ABS
        if self.is_reset and is_fresh:
            return f'{profile.name} starts fresh: new fingerprint, no browser data'

        if self.is_reset:
            return f'Browser data of {profile.name} deleted'

        if self.state.manager.is_running(profile.profile_id):
            return f'{profile.name} gets the new fingerprint on the next start'

        if not ChromeSetup.determine_foreign_platform(profile):
            return f'{profile.name} has a new fingerprint: new noise of the real device'

        renewed: Profile = self.store.get_profile(profile.profile_id)
        device_title: str = self.summarizer.generate_device_title(renewed)

        return f'{profile.name} has a new fingerprint: {device_title}'

    async def _apply(self, dialog: ui.dialog):
        """
        Delete the browser data first, then give the abs profiles a new fingerprint.
        """
        dialog.close()
        done_profiles: list[Profile] = []
        for profile in self.profiles:
            is_abs: bool = profile.browser is BrowserKind.ABS
            is_renewed: bool = self.is_renewed and is_abs
            seed: int = self.seed
            if len(self.profiles) > 1:
                seed = generate_seed()
            if self.is_reset:
                is_done: bool = await self.reset(
                    profile=profile,
                    seed=seed if is_renewed else None,
                )
                if is_done:
                    done_profiles.append(profile)
                continue

            if is_renewed:
                self.store.renew_fingerprint(
                    profile_id=profile.profile_id,
                    seed=seed,
                )
                done_profiles.append(profile)
        self.state.mark_changed()
        if self.on_done:
            self.on_done()
        if done_profiles:
            ui.notify(self._generate_done_text(done_profiles), type='positive')

    def show(
        self,
        profile_ids: list[str],
        is_reset: bool,
        on_done: Callable[[], None] | None = None,
    ):
        """
        Show the dialog with a new fingerprint or the reset of the data chosen.
        """
        self.on_done = on_done
        self.profiles = [
            self.store.get_profile(profile_id)
            for profile_id in profile_ids
        ]
        self.seed = generate_seed()
        has_abs: bool = bool(self._list_abs_profiles())
        has_data: bool = any(
            self.store.has_browser_data(profile)
            for profile in self.profiles
        )
        self.is_renewed = has_abs and not is_reset
        self.is_reset = is_reset and has_data
        legacy_folders: list[str] = [
            profile.data_dir
            for profile in self.profiles
            if profile.data_dir
        ]
        card_classes: str = 'w-[520px] max-w-[95vw] gap-2'
        with ui.dialog() as dialog, ui.card().classes(card_classes):
            self.title_label = ui.label().classes('text-h6')
            renew_checkbox: ui.checkbox = ui.checkbox(
                'New fingerprint',
                value=self.is_renewed,
                on_change=self._toggle_renew,
            )
            renew_checkbox.set_enabled(has_abs)
            with ui.row().classes('w-full items-end no-wrap q-pl-xl'):
                self.renew_box = ui.column().classes('col gap-1')
                self.draw_button = ui.button(icon='casino', on_click=self._draw_another)
                self.draw_button.props('flat round dense').tooltip('Draw another')
            reset_checkbox: ui.checkbox = ui.checkbox(
                'Reset browser data',
                value=self.is_reset,
                on_change=self._toggle_reset,
            )
            reset_checkbox.set_enabled(has_data)
            with ui.column().classes('w-full gap-1 q-pl-xl'):
                reset_text: str = RESET_DATA_TEXT
                if not has_data:
                    reset_text = 'No browser data yet: the profile never started.'
                ui.label(reset_text).classes('text-caption text-grey-7')
                if legacy_folders:
                    ui.label(LEGACY_FOLDER_TEXT).classes('text-caption text-grey-7')
                if len(legacy_folders) == 1:
                    ui.label(legacy_folders[0]).classes('text-caption text-grey-7 text-mono')
            self.notes_box = ui.column().classes('w-full gap-2')
            with ui.row().classes('w-full justify-end'):
                ui.button('Cancel', on_click=dialog.close).props('flat no-caps')
                self.apply_button = ui.button(
                    on_click=partial(self._apply, dialog),
                )
                self.apply_button.props('unelevated no-caps')
        self._show_state()
        dialog.open()
