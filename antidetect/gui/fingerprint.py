import sys
import time
from collections.abc import Callable
from functools import partial

from nicegui import ui
from pydantic import JsonValue

from antidetect.browser import ChromeSetup
from antidetect.constants import (
    BROWSER_SHORT_TITLE_BY_KIND,
    DEVICE_MEMORY_CHOICES,
)
from antidetect.device import DeviceCatalog, HostDevice
from antidetect.gui.constants import (
    CANVAS_HOST_TEXT,
    CANVAS_MAC_TEXT,
    CANVAS_NOISE_TEXT,
    LEGACY_FOLDER_TEXT,
    MEMORY_LIMIT_NOTE,
    NO_GPU_NOTE,
    OLD_FINGERPRINT_TEXT,
    OTHER_PC_NOTE,
    OWN_PLACE_TEXT,
    REAL_HARDWARE_NOTE,
    RENEW_DELETED_TEXT,
    RENEW_MAC_TEXT,
    RENEW_NOISE_TEXT,
    RENEW_NOTHING_TEXT,
    RENEW_OWN_VALUES_TEXT,
    RENEW_PC_TEXT,
    RENEW_RUNNING_TEXT,
    RENEW_TEXT,
    RENEW_USED_TEXT,
    RENEWED_KEYS_BY_TITLE,
    RESET_TEXT,
    SEED_OFF_NOTE,
    SERVER_CLOCK_NAMES,
    SERVER_CLOCK_NOTE,
    TIMEZONE_DIFFERS_NOTE,
    UNCHECKED_PLACE_NOTE,
    UNCHECKED_WEBRTC_TEXT,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.state import GuiState
from antidetect.gui.sticky_field import StickyActions
from antidetect.gui.structures import (
    FingerprintSummary,
    PlannedLaunch,
    SummaryLine,
    SummaryNote,
)
from antidetect.gui.widgets import Buttons, Toast
from antidetect.manager import ProfileAlreadyRunningError, ProfileManager
from antidetect.store import ProfileNotFoundError, ProxyNotFoundError, Store
from antidetect.structures import (
    BrowserKind,
    ExitChange,
    ExitForecast,
    GeoInfo,
    LaunchPlan,
    Profile,
    Proxy,
    Settings,
    WebRtcPolicy,
    generate_seed,
)


class FingerprintSummarizer:
    """
    Device and place of a profile from the same launch plan and identity file as its start.
    """

    def __init__(self, manager: ProfileManager):
        self.manager: ProfileManager = manager
        self.store: Store = manager.store
        self.catalog: DeviceCatalog = DeviceCatalog()

    def _generate_canvas_text(self, profile: Profile) -> str:
        """
        Generate where the pictures of canvas and WebGL come from.
        """
        setup: ChromeSetup = ChromeSetup(self.store.settings)
        if setup.has_canvas_noise(profile):
            return say(CANVAS_NOISE_TEXT)

        if setup.is_other_mac(profile):
            return say(CANVAS_MAC_TEXT)

        return say(CANVAS_HOST_TEXT)

    @staticmethod
    def determine_hardware(
        fingerprint: dict[str, JsonValue],
    ) -> tuple[int, int]:
        """
        Return the processor cores and the gigabytes of memory that sites see.
        """
        # abs goes on without a wrong value: {"device_memory": "much"} shows the real memory.
        cores: JsonValue = fingerprint.get('hardware_concurrency')
        if not str(cores).isdigit():
            cores = HostDevice.determine_cores()
        memory_gb: JsonValue = fingerprint.get('device_memory')
        if not str(memory_gb).isdigit():
            memory_gb = HostDevice.round_device_memory(
                HostDevice.determine_memory_mb(),
            )

        return int(cores), int(memory_gb)

    def generate_device_lines(
        self,
        plan: LaunchPlan,
        fingerprint: dict[str, JsonValue],
    ) -> list[SummaryLine]:
        """
        Generate the device, graphics, processor and screen lines of an identity.
        """
        renderer: JsonValue = fingerprint.get('gpu_renderer')
        graphics: str = HostDevice.find_apple_chip() or say(
            'The graphics card of this computer',
        )
        if isinstance(renderer, str):
            graphics = self.catalog.generate_gpu_label(renderer)
        cores, memory_gb = self.determine_hardware(fingerprint)
        processor: str = say(
            '{count} cores, {memory_gb} GB memory',
            count=cores,
            memory_gb=memory_gb,
        )
        if memory_gb == DEVICE_MEMORY_CHOICES[-1]:
            processor += say(MEMORY_LIMIT_NOTE)
        screen: str = say('The screen of this computer')
        if plan.screen:
            screen = f'{plan.screen[0]} × {plan.screen[1]}'
        setup: ChromeSetup = ChromeSetup(self.store.settings)

        return [
            SummaryLine(
                title=say('Device'),
                value=Formatter.device(
                    setup.generate_device_title(plan.profile),
                ),
            ),
            SummaryLine(title=say('Graphics'), value=graphics),
            SummaryLine(title=say('Processor'), value=processor),
            SummaryLine(title=say('Screen'), value=screen),
            SummaryLine(
                title='Canvas, WebGL',
                value=self._generate_canvas_text(plan.profile),
            ),
        ]

    def generate_device_notes(self, profile: Profile) -> list[SummaryNote]:
        """
        Generate the sentences about real hardware and missing noise.
        """
        notes: list[SummaryNote] = []
        setup: ChromeSetup = ChromeSetup(self.store.settings)
        is_claimed: bool = bool(setup.determine_device_platform(profile))
        is_abs: bool = profile.browser is BrowserKind.ABS
        if is_abs and not ChromeSetup.is_identity_enabled(profile):
            notes.append(SummaryNote(
                title=say('Your real device'),
                text=say(SEED_OFF_NOTE),
                tone='warn',
            ))
        elif not is_claimed:
            browser: str = BROWSER_SHORT_TITLE_BY_KIND[profile.browser]
            has_warning: bool = is_abs and not setup.has_canvas_noise(profile)
            text: str = say(REAL_HARDWARE_NOTE, browser=browser)
            is_replaceable: bool = setup.is_pc_replaceable(profile)
            if is_replaceable and self.catalog.list_other_pcs():
                text += f' {say(OTHER_PC_NOTE)}'
            notes.append(SummaryNote(
                title=say('Your real device'),
                text=text,
                tone='warn' if has_warning else 'hint',
            ))

        return notes

    @staticmethod
    def generate_webrtc_line(
        plan: LaunchPlan,
        geo: GeoInfo | None,
    ) -> SummaryLine:
        """
        Generate the WebRTC line: only a proxy with UDP and an old abs show the exit IP.
        """
        policy: WebRtcPolicy = plan.profile.webrtc
        if policy is WebRtcPolicy.DISABLED:
            return SummaryLine(title='WebRTC', value=say('state|Off'))

        if not plan.proxy:
            return SummaryLine(title='WebRTC', value=say('As on this computer'))

        if policy is WebRtcPolicy.REAL:
            return SummaryLine(
                title='WebRTC',
                value=say('Can show your real IP'),
                tone='bad',
            )

        setup: ChromeSetup = ChromeSetup(plan.settings)
        browser: BrowserKind = plan.profile.browser
        is_ip_claimed: bool = (
            browser is BrowserKind.ABS
            and not setup.has_home_webrtc(browser)
        )
        if is_ip_claimed or plan.proxied_udp:
            exit_text: str = geo.ip if geo else say('The exit IP of the proxy')
            return SummaryLine(title='WebRTC', value=exit_text)

        is_unchecked: bool = (
            plan.proxied_udp is None
            and setup.is_proxy_native(browser=browser, proxy=plan.proxy)
        )
        if is_unchecked:
            return SummaryLine(title='WebRTC', value=say(UNCHECKED_WEBRTC_TEXT))

        return SummaryLine(title='WebRTC', value=say('Shows no IP'))

    def _generate_place_lines(
        self,
        plan: LaunchPlan,
        geo: GeoInfo | None,
    ) -> list[SummaryLine]:
        """
        Generate the place, time zone and language lines, only the known ones behind a proxy.
        """
        place: str = say('Your own IP and location')
        if geo:
            place = '  '.join(part for part in (geo.country_code, geo.city, geo.ip) if part)
        lines: list[SummaryLine] = []
        if geo or not plan.proxy:
            lines.append(SummaryLine(title=say('Location'), value=place))
        if plan.timezone or not plan.proxy:
            timezone: str = plan.timezone or say('As on this computer')
            lines.append(SummaryLine(title=say('Time zone'), value=timezone))
        if plan.languages or not plan.proxy:
            languages: str = ', '.join(plan.languages) or say('As on this computer')
            lines.append(SummaryLine(title=say('Language'), value=languages))

        return lines

    @staticmethod
    def generate_place_notes(
        plan: LaunchPlan,
        geo: GeoInfo | None,
    ) -> list[SummaryNote]:
        """
        Generate the sentences about an unknown place, a wrong time zone and the real location.
        """
        profile: Profile = plan.profile
        notes: list[SummaryNote] = []
        if plan.proxy and not geo:
            notes.append(SummaryNote(text=say(UNCHECKED_PLACE_NOTE)))
        if geo and profile.timezone and profile.timezone != geo.timezone:
            text: str = say(
                TIMEZONE_DIFFERS_NOTE,
                timezone=profile.timezone,
                proxy_timezone=geo.timezone,
            )
            notes.append(SummaryNote(
                title=say('The time zone does not fit the IP'),
                text=text,
                tone='warn',
            ))
        is_computer_clock: bool = not (plan.proxy or plan.timezone)
        if is_computer_clock and time.tzname[0] in SERVER_CLOCK_NAMES:
            notes.append(SummaryNote(
                title=say('The clock of a server'),
                text=say(SERVER_CLOCK_NOTE),
                tone='warn',
            ))
        if plan.proxy and not profile.geolocation:
            notes.append(
                SummaryNote(
                    title=say('Your real position'),
                    text=say(
                        'A site that you allow to see your location gets the one of this computer.',
                    ),
                    tone='warn',
                ),
            )

        return notes

    def plan_launch(self, profile: Profile) -> PlannedLaunch:
        """
        Plan the next start of a profile with the last check of its proxy.
        """
        proxy: Proxy | None = None
        geo: GeoInfo | None = None
        has_place: bool = not self.manager.own_ip.is_forbidden(profile)
        try:
            proxy, geo = self.manager.determine_proxy(profile)

        except ProxyNotFoundError:
            has_place = False

        plan: LaunchPlan = ChromeSetup(self.store.settings).generate_plan(
            profile=profile,
            user_data_dir=self.store.determine_browser_path(profile),
            proxy=proxy,
            browser_proxy=proxy.server if proxy else None,
            geo=geo,
            headless=False,
            cdp=False,
            extension_paths=[],
        )

        return PlannedLaunch(plan=plan, geo=geo, has_place=has_place)

    def summarize(self, profile: Profile) -> FingerprintSummary:
        """
        Summarize what sites see of a profile with the last check of its proxy.
        """
        plan, geo, has_place = self.plan_launch(profile)
        setup: ChromeSetup = ChromeSetup(self.store.settings)
        lines: list[SummaryLine] = []
        if setup.is_identity_enabled(profile):
            lines = self.generate_device_lines(
                plan=plan,
                fingerprint=setup.generate_fingerprint(plan),
            )
        notes: list[SummaryNote] = self.generate_device_notes(profile)
        is_claimed: bool = bool(setup.determine_device_platform(profile))
        if not is_claimed and sys.platform == 'linux':
            notes.append(SummaryNote(text=say(NO_GPU_NOTE), tone='warn'))
        if not has_place:
            return FingerprintSummary(lines=lines, notes=notes)

        is_own_place: bool = not (plan.proxy or plan.timezone or plan.languages)
        if is_own_place and profile.webrtc is not WebRtcPolicy.DISABLED:
            lines.append(SummaryLine(title=say('Location'), value=say(OWN_PLACE_TEXT)))
        else:
            lines += self._generate_place_lines(plan=plan, geo=geo)
            lines.append(self.generate_webrtc_line(plan=plan, geo=geo))
        notes += self.generate_place_notes(plan=plan, geo=geo)

        return FingerprintSummary(lines=lines, notes=notes)


class FingerprintActions:
    """
    Dialogs that give profiles a new fingerprint or delete their browser data.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state
        self.store: Store = state.manager.store
        self.sticky_actions: StickyActions = StickyActions(state)

    @staticmethod
    def _generate_subject(profiles: list[Profile]) -> str:
        """
        Generate who a dialog changes: 'Shop DE' or '3 profiles'.
        """
        if len(profiles) == 1:
            return profiles[0].name

        return say('{count} profiles', count=len(profiles))

    async def _reset(
        self,
        profile: Profile,
        seed: int | None,
        keep_exit: bool,
    ) -> ExitChange | None:
        """
        Delete the browser data of a profile, return its exit after that, None after an error.
        """
        try:
            return await self.state.manager.reset_browser_data(
                profile_id=profile.profile_id,
                seed=seed,
                keep_exit=keep_exit,
            )

        except (
            ProfileAlreadyRunningError,
            ProfileNotFoundError,
            OSError,
        ) as error:
            reason: str = Formatter.save_error(error)
            Toast.error(
                say(
                    'The browser data of {name} was not deleted: {reason}.',
                    name=profile.name,
                    reason=reason,
                ),
            )
            return None

    async def _reset_many(
        self,
        profiles: list[Profile],
        is_renewed: bool,
        keep_exit: bool,
        on_done: Callable[[], None] | None,
    ):
        """
        Delete the browser data of profiles, with a new fingerprint when it is asked.
        """
        changes: list[ExitChange] = []
        for profile in profiles:
            change: ExitChange | None = await self._reset(
                profile=profile,
                seed=self.store.draw_seed(profile) if is_renewed else None,
                keep_exit=keep_exit,
            )
            if change:
                changes.append(change)
        self.state.mark_changed()
        if on_done:
            on_done()
        if not changes:
            return

        subject: str = profiles[0].name
        if len(profiles) > 1:
            subject = say(
                '{done_count} of {count} profiles',
                done_count=len(changes),
                count=len(profiles),
            )
        text: str = say('The browser data of {subject} is deleted.', subject=subject)
        new_count: int = sum(change.is_new for change in changes)
        if new_count and len(profiles) == 1:
            text += f' {say_finished(changes[0].text)}'
        elif new_count:
            exits_text: str = say('New exit IP at the next start: {count}.', count=new_count)
            text += f' {exits_text}'
        Toast.show(text)

    def _restore(self, old_values_by_id: dict[str, dict[str, object]]):
        """
        Bring the fingerprints before a renewal back.
        """
        for profile_id, old_values in old_values_by_id.items():
            if profile_id in self.store.profile_by_id:
                self.store.update_profile(
                    profile_id=profile_id,
                    changes=old_values,
                )
        self.state.mark_changed()

    @staticmethod
    def _extract_fingerprint(profile: Profile) -> dict[str, object]:
        """
        Extract the fields that a new fingerprint changes.
        """
        return {
            'seed': profile.seed,
            'device_table': profile.device_table,
            'device': profile.device,
            'fingerprint_config': profile.fingerprint_config,
            'claims_screen': profile.claims_screen,
            'old_fingerprint': profile.old_fingerprint,
        }

    def _renew(self, profile: Profile, seed: int) -> dict[str, object]:
        """
        Give a profile a new fingerprint and return the fields of the old one.
        """
        self.store.renew_fingerprint(profile_id=profile.profile_id, seed=seed)

        return self._extract_fingerprint(profile)

    def _bring_back(self, profile: Profile, dialog: ui.dialog):
        """
        Give a profile its old fingerprint and offer to undo it.
        """
        dialog.close()
        self.store.bring_fingerprint_back(profile.profile_id)
        self.state.mark_changed()
        old_values: dict[str, object] = self._extract_fingerprint(profile)
        Toast.show_undo(
            text=say('{name} has its old fingerprint again.', name=profile.name),
            on_undo=lambda: self._restore({profile.profile_id: old_values}),
        )

    def renew_devices(self, profiles: list[Profile]):
        """
        Give profiles a device each that no other profile shows and offer to undo it.
        """
        old_values_by_id: dict[str, dict[str, object]] = {}
        left_names: list[str] = []
        for profile in profiles:
            seed: int | None = self.state.manager.checker.alike.find_seed(
                profile,
            )
            if seed is None:
                left_names.append(profile.name)
                continue

            old_values_by_id[profile.profile_id] = self._renew(
                profile=profile,
                seed=seed,
            )
        self.state.mark_changed()
        changed: list[Profile] = [
            profile
            for profile in profiles
            if profile.profile_id in old_values_by_id
        ]
        sentences: list[str] = []
        if changed:
            sentences.append(
                say('New device for {subject}.', subject=self._generate_subject(changed)),
            )
        if left_names:
            sentences.append(
                say(
                    'No free device is left for {names}.',
                    names=Formatter.names(left_names),
                ),
            )
        Toast.show_undo(
            text=Formatter.sentences(sentences),
            on_undo=lambda: self._restore(old_values_by_id),
        )

    def _renew_many(self, profiles: list[Profile], has_new_ip: bool):
        """
        Give profiles on abs a new fingerprint each and offer to undo it.
        """
        old_values_by_id: dict[str, dict[str, object]] = {
            profile.profile_id: self._renew(
                profile=profile,
                seed=self.store.draw_seed(profile),
            )
            for profile in profiles
        }
        self.state.mark_changed()
        text: str = say(
            'New fingerprint for {subject}.',
            subject=self._generate_subject(profiles),
        )
        if has_new_ip:
            text += f' {say("Undo does not bring the old IP back.")}'
        Toast.show_undo(
            text=text,
            on_undo=lambda: self._restore(old_values_by_id),
        )

    def _forecast_exits(self, profiles: list[Profile]) -> ExitForecast:
        """
        Return which of the profiles can get a new exit IP.
        """
        return self.state.manager.exit_renewal.forecast(
            [profile.profile_id for profile in profiles],
        )

    async def _apply_renew(
        self,
        profiles: list[Profile],
        dialog: ui.dialog,
        switch_by_field: dict[str, ui.switch],
        on_done: Callable[[], None] | None,
    ):
        """
        Renew the fingerprints of the dialog, together with the browser data when it is asked.
        """
        dialog.close()
        choice: dict[str, bool] = {
            field_name: switch.value
            for field_name, switch in switch_by_field.items()
        }
        self.store.update_settings(choice)
        profiles = [
            profile
            for profile in profiles
            if profile.profile_id in self.store.profile_by_id
        ]
        if not profiles:
            Toast.error(say('This profile is deleted already.'))
            return

        is_ip_renewed: bool = choice.get('renew_takes_ip', False)
        if choice.get('renew_deletes_data'):
            await self._reset_many(
                profiles=profiles,
                is_renewed=True,
                keep_exit=not is_ip_renewed,
                on_done=on_done,
            )
            return

        moved_profiles: list[Profile] = []
        if is_ip_renewed:
            changes: list[ExitChange] = self._forecast_exits(profiles).changes
            moved_profiles = [
                profile
                for profile, change in zip(profiles, changes, strict=True)
                if change.is_new
            ]
        self._renew_many(profiles=profiles, has_new_ip=bool(moved_profiles))
        if on_done:
            on_done()
        if moved_profiles:
            await self.sticky_actions.renew_many(moved_profiles)

    def _generate_renew_text(
        self,
        profiles: list[Profile],
        other_count: int,
    ) -> str:
        """
        Generate what a new fingerprint changes for the profiles.
        """
        setup: ChromeSetup = ChromeSetup(self.store.settings)
        renewed_profiles: list[Profile] = [
            profile.model_copy(update=self.store.generate_fingerprint_changes(
                profile=profile,
                seed=generate_seed(),
            ))
            for profile in profiles
        ]
        text: str = say(RENEW_NOTHING_TEXT)
        if any(map(setup.is_other_mac, renewed_profiles)):
            text = say(RENEW_MAC_TEXT)
        elif any(map(setup.find_other_pc, renewed_profiles)):
            text = say(RENEW_PC_TEXT)
        elif any(map(setup.determine_device_platform, renewed_profiles)):
            text = say(RENEW_TEXT)
        elif any(map(setup.has_canvas_noise, renewed_profiles)):
            text = say(RENEW_NOISE_TEXT)
        if not other_count:
            return text

        others_text: str = say(
            '{count} selected on Chrome or Chromium keep the real device.',
            count=other_count,
        )

        return Formatter.sentences([text, others_text])

    @staticmethod
    def _list_lost_values(profiles: list[Profile]) -> list[str]:
        """
        Return what a new fingerprint takes from profiles: ['screen', 'battery'].
        """
        own_keys: set[str] = {
            key
            for profile in profiles
            for key in profile.fingerprint_config
        }

        return [
            say(title)
            for title, keys in RENEWED_KEYS_BY_TITLE.items()
            if not keys.isdisjoint(own_keys)
        ]

    def show_renew(
        self,
        profile_ids: list[str],
        on_done: Callable[[], None] | None = None,
    ):
        """
        Ask before giving profiles on abs a new fingerprint.
        """
        chosen: list[Profile] = [
            self.store.get_profile(profile_id)
            for profile_id in profile_ids
        ]
        profiles: list[Profile] = [
            profile
            for profile in chosen
            if profile.browser is BrowserKind.ABS
        ]
        if not profiles:
            Toast.show(
                say(
                    'Chrome and Chromium show the real device. Only ABS has a fingerprint.',
                ),
            )
            return

        is_used: bool = any(map(self.store.has_browser_data, profiles))
        saved_profiles: list[Profile] = [
            profile
            for profile in profiles
            if self.store.has_saved_data(profile)
        ]
        is_running: bool = any(
            self.state.manager.is_running(profile.profile_id)
            for profile in saved_profiles
        )
        forecast: ExitForecast = self._forecast_exits(profiles)
        settings: Settings = self.store.settings
        switch_by_field: dict[str, ui.switch] = {}
        text: str = self._generate_renew_text(
            profiles=profiles,
            other_count=len(chosen) - len(profiles),
        )
        with ui.dialog() as dialog, ui.card().props('flat').classes('dialog'):
            subject: str = self._generate_subject(profiles)
            ui.label(say('New fingerprint for {subject}?', subject=subject)).classes(
                'dialog-title',
            )
            is_moved: bool = text.startswith(
                (say(RENEW_TEXT), say(RENEW_MAC_TEXT), say(RENEW_PC_TEXT)),
            )
            if is_used and is_moved:
                ui.label(say(RENEW_USED_TEXT))
            ui.label(text)
            lost_values: list[str] = self._list_lost_values(profiles)
            if lost_values:
                ui.label(say(RENEW_OWN_VALUES_TEXT, names=', '.join(lost_values)))
            if len(profiles) == 1 and profiles[0].old_fingerprint:
                with ui.element('div').classes('sheet-line hint'):
                    ui.label(say(OLD_FINGERPRINT_TEXT))
                    Buttons.link(
                        say('Bring it back'),
                        on_click=partial(self._bring_back, profiles[0], dialog),
                    )
            if saved_profiles:
                title: str = say('Also delete cookies and logins')
                if len(profiles) > 1:
                    title = say(
                        'Also delete cookies and logins of {subject}',
                        subject=self._generate_subject(saved_profiles),
                    )
                switch_by_field['renew_deletes_data'] = ui.switch(
                    title,
                    value=settings.renew_deletes_data,
                ).props('dense')
            if forecast.new_count:
                switch_by_field['renew_takes_ip'] = ui.switch(
                    say('Also take a new IP'),
                    value=settings.renew_takes_ip,
                ).props('dense')
            if saved_profiles:
                deleted_text: str = say(RENEW_DELETED_TEXT)
                if is_running:
                    deleted_text += f' {say(RENEW_RUNNING_TEXT)}'
                ui.label(deleted_text).classes('hint')
            if forecast.new_count < len(profiles):
                ui.label(say_finished(forecast.text)).classes('hint')
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Cancel'), on_click=dialog.close)
                Buttons.primary(
                    say('Change fingerprint'),
                    on_click=lambda: self._apply_renew(
                        profiles=profiles,
                        dialog=dialog,
                        switch_by_field=switch_by_field,
                        on_done=on_done,
                    ),
                )
        dialog.open()

    async def _apply_reset(
        self,
        profiles: list[Profile],
        dialog: ui.dialog,
        on_done: Callable[[], None] | None,
    ):
        """
        Delete the browser data of the profiles of the dialog.
        """
        dialog.close()
        await self._reset_many(
            profiles=profiles,
            is_renewed=False,
            keep_exit=False,
            on_done=on_done,
        )

    def show_reset(
        self,
        profile_ids: list[str],
        on_done: Callable[[], None] | None = None,
    ):
        """
        Ask before deleting the browser data of profiles.
        """
        profiles: list[Profile] = [
            profile
            for profile in map(self.store.get_profile, profile_ids)
            if self.store.has_saved_data(profile)
        ]
        if not profiles:
            Toast.show(say('No browser data yet: these profiles never started.'))
            return

        running_count: int = sum(
            self.state.manager.is_running(profile.profile_id)
            for profile in profiles
        )
        with ui.dialog() as dialog, ui.card().props('flat').classes('dialog'):
            subject: str = self._generate_subject(profiles)
            ui.label(
                say('Delete the browser data of {subject}?', subject=subject),
            ).classes('dialog-title')
            ui.label(say(RESET_TEXT))
            ui.label(say_finished(self._forecast_exits(profiles).text))
            if running_count:
                ui.label(say('A running browser closes first.'))
            if any(profile.data_dir for profile in profiles):
                ui.label(say(LEGACY_FOLDER_TEXT)).classes('hint')
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Cancel'), on_click=dialog.close)
                Buttons.danger(
                    say('Delete data'),
                    on_click=lambda: self._apply_reset(
                        profiles=profiles,
                        dialog=dialog,
                        on_done=on_done,
                    ),
                )
        dialog.open()
