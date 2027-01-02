import dataclasses
import zoneinfo
from collections.abc import Awaitable, Callable

from nicegui import ui

from antidetect.browser import ChromeSetup, FingerprintConfigError
from antidetect.constants import (
    DEVICE_PRESETS_BY_PLATFORM,
    DEVICE_TABLE,
    LANGUAGE_BY_COUNTRY,
)
from antidetect.gui.autosave import Autosave
from antidetect.gui.browser_field import BrowserField
from antidetect.gui.color_field import ColorField
from antidetect.gui.constants import (
    ALLOWS_OWN_IP_TITLE,
    FINGERPRINT_CONFIG_HINT,
    FINGERPRINT_CONFIG_PLACEHOLDER,
    FINGERPRINT_PLATFORM_TITLE_BY_NAME,
    IDENTITY_FIELDS,
    LANGUAGE_FORMAT_ERROR,
    LEAN_HINT,
    SEED_DEVICE_HINT,
    SEED_HINT,
    SYSTEM_HINT,
    TIMEZONE_FORMAT_ERROR,
    TYPED_PROFILE_FIELDS,
    WEBRTC_TITLE_BY_POLICY,
)
from antidetect.gui.device import DeviceFields
from antidetect.gui.extensions import ExtensionField
from antidetect.gui.fingerprint import FingerprintSummarizer
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_titles
from antidetect.gui.launch import ProfileStarter
from antidetect.gui.profile_form import ProfileFormMapper
from antidetect.gui.proxy_field import ProxyField
from antidetect.gui.state import GuiState
from antidetect.gui.sticky_field import SessionStateLine, StickyField
from antidetect.gui.structures import FormValues, ProfileForm
from antidetect.gui.widgets import (
    PropertySheet,
    SaveStatus,
    TagsField,
    TypedPicker,
)
from antidetect.store import Store
from antidetect.structures import (
    BrowserKind,
    DevicePreset,
    FingerprintPlatform,
    Profile,
    parse_language,
)


class ProfileFields:
    """
    Form of a profile with its fields, a saved profile takes the changes by itself.
    """

    def __init__(self, state: GuiState, starter: ProfileStarter):
        self.state: GuiState = state
        self.store: Store = state.manager.store
        self.starter: ProfileStarter = starter
        self.formatter: Formatter = Formatter()
        self.summarizer: FingerprintSummarizer = FingerprintSummarizer(
            state.manager,
        )
        self.typed_pickers: list[TypedPicker] = []
        self._open_form(Profile(name=''))

    def _write(self, changes: dict[str, object]) -> dict[str, object]:
        """
        Save changed fields of the profile and return the values before.
        """
        stored: Profile = self.store.get_profile(self.profile.profile_id)
        old_values: dict[str, object] = {
            name: getattr(stored, name)
            for name in changes
        }
        self.profile = self.store.update_profile(
            profile_id=stored.profile_id,
            changes=changes,
        )
        if self.store.has_browser_data(stored):
            if not self.old_identity:
                self.old_login = (stored.sticky_key, stored.proxy_port)
            for name in IDENTITY_FIELDS & old_values.keys():
                self.old_identity.setdefault(name, old_values[name])
        self.state.forget_problem(stored.profile_id)
        self.state.mark_changed()

        return old_values

    def _list_timezones(self) -> list[str]:
        """
        Return the time zones to pick from with the one of the form.
        """
        timezones: list[str] = sorted(zoneinfo.available_timezones())
        # Trap: ui.select turns a value missing from its options, 'US/Pacific-New', into None.
        if self.form.timezone and self.form.timezone not in timezones:
            timezones.append(self.form.timezone)

        return timezones

    def _list_languages(self) -> list[str]:
        """
        Return the languages to pick from with the one of the form: 'fr-CA'.
        """
        languages: set[str] = set(LANGUAGE_BY_COUNTRY.values())
        if self.form.language:
            languages.add(self.form.language)

        return sorted(languages)

    def _add_language(self, text: str) -> bool:
        """
        Put a typed language into the form and the picker: 'fr_ca' -> 'fr-CA', False for a word.
        """
        language: str | None = parse_language(text)
        if not language:
            return False

        self.form.language = language
        self.language_select.set_options(
            self._list_languages(),
            value=self.form.language,
        )

        return True

    def _load(self, names: set[str]):
        """
        Put saved fields of the profile into the form and its pickers.
        """
        self.mapper.load(profile=self.profile, names=names)
        self.timezone_select.set_options(
            self._list_timezones(),
            value=self.form.timezone,
        )
        self.language_select.set_options(
            self._list_languages(),
            value=self.form.language,
        )
        self.proxy_field.refresh()
        self.browser_field.refresh()
        self.color_field.refresh()

    def _determine_place(self) -> tuple[object, ...]:
        """
        Return the OS and the exit of the form, a device is free or taken there.
        """
        return (
            self.form.fingerprint_platform,
            self.form.proxy_id or None,
            self.form.sticky_session,
        )

    def _take_picked(self):
        """
        Take the texts that are typed into the pickers of the device and the location.
        """
        self.mapper.device_fields.take_typed()
        for picker in self.typed_pickers:
            picker.take_typed()

    def _take_typed(self) -> bool:
        """
        Take a tag, a choice and a proxy without Enter, False when the text is not a proxy.
        """
        self.tags_field.take_typed()
        self._take_picked()

        return self.proxy_field.take_typed()

    def _open_form(self, profile: Profile):
        """
        Make the form of a profile with its own autosave.
        """
        self.profile: Profile = profile
        self.is_draft: bool = profile.profile_id not in self.store.profile_by_id
        self.form: ProfileForm = ProfileForm()
        self.mapper: ProfileFormMapper = ProfileFormMapper(
            store=self.store,
            form=self.form,
        )
        self.mapper.profile_id = profile.profile_id
        self.mapper.load(profile)
        self.autosave: Autosave = Autosave(
            read=self.mapper.read,
            write=self._write,
            load=self._load,
            typed_fields=TYPED_PROFILE_FIELDS,
            take_typed=self._take_typed,
        )
        self.autosave.accept()
        self.save_status: SaveStatus = SaveStatus(self.autosave)
        self.tags_field: TagsField = TagsField(self.form)
        self.old_identity: dict[str, object] = {}
        self.old_login: tuple[str, int | None] = ('', None)
        self.opened_form: tuple[object, ...] = dataclasses.astuple(self.form)
        self.shown_key: tuple[object, ...] | None = None
        self.seed_by_place: dict[tuple[object, ...], int] = {}
        self.drawn_seed: int | None = profile.seed if self.is_draft else None
        if self.is_draft:
            self.seed_by_place[self._determine_place()] = profile.seed

    def _generate_form_profile(self) -> Profile:
        """
        Generate the profile that the form describes now.
        """
        return self.mapper.generate_profile(self.profile)

    def _take_session(self, profile_id: str, changes: dict[str, object]):
        """
        Take what a check found about the session of a profile, a saved one has it already.
        """
        if self.is_draft and self.profile.profile_id == profile_id:
            self.profile = self.profile.model_copy(update=changes)
            self._load({'sticky_session', 'replaces_session'} & changes.keys())

    def _merge_outside_changes(self):
        """
        Take the fields that another tab, a script or a start changed, except the edited ones.
        """
        stored: Profile = self.store.get_profile(self.profile.profile_id)
        if stored is self.profile:
            return

        self.profile = stored
        form_values: FormValues = self.mapper.read()
        changed_names: set[str] = {
            name
            for name, value in self.autosave.saved.items()
            if self.mapper.get_kept_value(profile=stored, name=name) != value
            and form_values.values.get(name) == value
        }
        if changed_names:
            self._load(changed_names)
            self.autosave.accept(changed_names)

    def _show_problems(self):
        """
        Show the reasons under the fields that are not saved.
        """
        problems: dict[str, str] = self.mapper.read().problems
        self.name_input.error = problems.get('name')
        self.seed_input.error = problems.get('seed')
        self.window_label.set_text(problems.get('window', ''))
        self.config_input.error = problems.get('fingerprint_config')

    def _can_choose_own(self) -> bool:
        """
        Check if the abs in use can show another Mac or PC than this one for the profile.
        """
        if self.mapper.device_fields.is_own_linux():
            return ChromeSetup(self.store.settings).is_identity_native(
                self._generate_form_profile(),
            )

        if self.mapper.device_fields.is_own_pc():
            return ChromeSetup(self.store.settings).is_pc_replaceable(
                self._generate_form_profile(),
            )

        if not self.mapper.device_fields.is_own_mac():
            return False

        mac: DevicePreset = DEVICE_PRESETS_BY_PLATFORM[
            FingerprintPlatform.MACOS
        ][0]
        profile: Profile = self._generate_form_profile().model_copy(
            update={'device': mac.name, 'device_table': DEVICE_TABLE},
        )

        return ChromeSetup(self.store.settings).is_other_mac(profile)

    def _draw_free_device(self):
        """
        Draw the device of a new profile for another OS or exit, a chosen one stays.
        """
        place: tuple[object, ...] = self._determine_place()
        if (
            self.form.seed != self.drawn_seed
            or self.form.seed == self.seed_by_place.get(place)
        ):
            return

        profile: Profile = self._generate_form_profile()
        is_chosen: bool = (
            bool(profile.device)
            and not self.store.catalog.is_pc_drawn(profile)
        )
        if is_chosen or profile.fingerprint_config:
            return

        if place not in self.seed_by_place:
            self.seed_by_place[place] = self.store.draw_seed(
                profile.model_copy(update={'device': None}),
            )
        self.drawn_seed = self.form.seed = self.seed_by_place[place]
        self.mapper.device_fields.refresh()

    def _save(self):
        """
        Save the last edits now.
        """
        if (
            self.is_draft
            or self.profile.profile_id not in self.store.profile_by_id
        ):
            return

        self.autosave.flush()

    def _draw_fingerprint(self):
        """
        Draw a new seed with its device and drop the device keys of the form.
        """
        try:
            config = self.mapper.parse_config_text(self.form.fingerprint_config)

        except FingerprintConfigError:
            # The field keeps the text with the mistake: '{"fonts"'.
            config = None
        profile: Profile = self._generate_form_profile()
        changes: dict[str, object] = self.store.generate_fingerprint_changes(
            profile=profile.model_copy(
                update={'fingerprint_config': config or {}},
            ),
            seed=self.store.draw_seed(profile),
        )
        if config is not None:
            self.form.fingerprint_config = self.mapper.generate_config_text(
                changes['fingerprint_config'],
            )
        self.form.seed = changes['seed']
        self.form.device_table = changes['device_table']
        self.form.device = changes['device'] or ''
        self.mapper.device_fields.refresh()
        if self.is_draft:
            self.seed_by_place = {self._determine_place(): self.form.seed}
            self.drawn_seed = self.form.seed

    def _save_all(self) -> bool:
        """
        Save the last edits with the typed texts, False when one of them is not a proxy.
        """
        is_typed_taken: bool = self._take_typed()
        self._save()

        return is_typed_taken

    def _add_name_field(self):
        """
        Add the field of the name.
        """
        self.name_input = ui.input().bind_value(self.form, 'name')
        PropertySheet.name_control(control=self.name_input, title=say('Name'))
        self.name_input.on('blur', self._save)
        self.name_input.on('keydown.enter', self._save)

    def _add_color_field(self):
        """
        Add the colors to pick from.
        """
        self.color_field = ColorField(form=self.form, profile=self.profile)
        self.color_field.render()

    def _add_notes_field(self):
        """
        Add the field of the notes.
        """
        self.notes_input = ui.textarea().bind_value(self.form, 'notes')
        self.notes_input.props('autogrow rows=1').on('blur', self._save)
        PropertySheet.name_control(control=self.notes_input, title=say('Notes'))

    def _is_own_ip_asked(self, proxy_id: str) -> bool:
        """
        Check if the profile stays closed until the person allows it the IP of the computer.
        """
        return self.store.settings.never_own_ip and not proxy_id

    def _add_proxy_field(self, on_restart: Callable[[], Awaitable[None]]):
        """
        Add the proxy with the paste field, its last check and the switch that keeps one IP.
        """
        self.proxy_field = ProxyField(state=self.state, form=self.form)
        state_line: SessionStateLine = SessionStateLine(
            state=self.state,
            get_profile=self._generate_form_profile,
            on_try=self._save,
            on_change=self._take_session,
        )
        self.proxy_field.state_line = state_line
        self.proxy_field.render()
        self.sticky_field = StickyField(
            state=self.state,
            form=self.form,
            state_line=state_line,
            on_restart=on_restart,
        )
        self.sticky_field.render()
        own_ip_switch: ui.switch = ui.switch(say(ALLOWS_OWN_IP_TITLE))
        own_ip_switch.bind_value(self.form, 'allows_own_ip').props('dense')
        own_ip_switch.bind_visibility_from(
            target_object=self.form,
            target_name='proxy_id',
            backward=self._is_own_ip_asked,
        )

    def _add_browser_rows(self):
        """
        Add the browser and the system that abs shows.
        """
        with PropertySheet.add_row(say('Browser')):
            self.browser_field = BrowserField(
                state=self.state,
                form=self.form,
            )
            self.browser_field.render()
        with PropertySheet.add_row(say('System')) as self.platform_row:
            platform_select: ui.select = ui.select(
                DeviceFields.list_system_titles(
                    titles=say_titles(FINGERPRINT_PLATFORM_TITLE_BY_NAME),
                    current=self.form.fingerprint_platform,
                ),
            )
            platform_select.bind_value(self.form, 'fingerprint_platform')
            platform_select.on_value_change(
                self.mapper.device_fields.refresh,
            )
            PropertySheet.name_control(control=platform_select, title=say('System'))
            self.platform_hint = ui.label(say(SYSTEM_HINT)).classes('hint')

    def _add_device_rows(self):
        """
        Add the parts of the device that abs shows.
        """
        with ui.element('div').classes('sheet') as self.device_sheet:
            self.mapper.device_fields.add()

    def _add_clock_rows(self):
        """
        Add the time zone and the language, both follow the proxy without a choice.
        """
        with PropertySheet.add_row(say('Time zone')):
            self.timezone_select = ui.select(
                self._list_timezones(),
                with_input=True,
                clearable=True,
            )
            self.timezone_select.bind_value(self.form, 'timezone')
            self.timezone_select.props['placeholder'] = say('From the proxy')
            PropertySheet.name_control(control=self.timezone_select, title=say('Time zone'))
        with PropertySheet.add_row(say('Language')):
            self.language_select = ui.select(
                self._list_languages(),
                with_input=True,
                clearable=True,
            )
            self.language_select.bind_value(self.form, 'language')
            self.language_select.props['placeholder'] = say('From the proxy')
            PropertySheet.name_control(control=self.language_select, title=say('Language'))
        self.typed_pickers = [
            TypedPicker(
                select=self.timezone_select,
                form=self.form,
                field_name='timezone',
                wrong_text=say(TIMEZONE_FORMAT_ERROR),
            ),
            TypedPicker(
                select=self.language_select,
                form=self.form,
                field_name='language',
                wrong_text=say(LANGUAGE_FORMAT_ERROR),
                add_value=self._add_language,
            ),
        ]

    def _add_place_rows(self):
        """
        Add the geolocation and WebRTC.
        """
        with PropertySheet.add_row(say('Geolocation')):
            geolocation_switch: ui.switch = ui.switch(say('Follows the proxy')).props(
                'dense',
            )
            geolocation_switch.bind_value(self.form, 'geolocation')
        with PropertySheet.add_row('WebRTC'):
            webrtc_select: ui.select = ui.select(
                say_titles(WEBRTC_TITLE_BY_POLICY),
            )
            webrtc_select.bind_value(self.form, 'webrtc')
            PropertySheet.name_control(control=webrtc_select, title='WebRTC')

    def _add_start_pages(self):
        """
        Add the field of the start pages.
        """
        start_pages: ui.textarea = ui.textarea(placeholder='https://example.com')
        start_pages.bind_value(self.form, 'start_urls')
        start_pages.props('autogrow rows=1').on('blur', self._save)
        PropertySheet.name_control(control=start_pages, title=say('Start pages'))
        ui.label(
            say('One per line, opened when there are no saved tabs.'),
        ).classes('hint')

    def _add_window_fields(self, title: str):
        """
        Add the switch for a fixed window with its size.
        """
        ui.switch(title).bind_value(self.form, 'custom_window').props('dense')
        with ui.element('div').classes('sheet-line') as size_line:
            width_input: ui.number = ui.number(format='%d').classes('w-24')
            width_input.bind_value(self.form, 'window_width')
            PropertySheet.name_control(control=width_input, title=say('Window width'))
            ui.label('×').classes('muted')
            height_input: ui.number = ui.number(format='%d').classes('w-24')
            height_input.bind_value(self.form, 'window_height')
            PropertySheet.name_control(control=height_input, title=say('Window height'))
        size_line.bind_visibility_from(self.form, 'custom_window')
        self.window_label = ui.label().classes('hint bad')

    def _add_extension_field(self):
        """
        Add the extensions to pick from.
        """
        self.extension_field = ExtensionField(
            state=self.state,
            form=self.form,
            generate_profile=self._generate_form_profile,
        )
        self.extension_field.render()

    def _add_port_switch(self):
        """
        Add the switch of the CDP port.
        """
        ui.switch(say('Open a CDP port for Playwright and Puppeteer')).bind_value(
            self.form,
            'cdp',
        ).props('dense')

    def _add_memory_switch(self):
        """
        Add the switch that saves memory.
        """
        ui.switch(say('Save memory')).bind_value(self.form, 'lean').props('dense')
        ui.label(say(LEAN_HINT)).classes('hint')

    def _add_fingerprint_rows(self):
        """
        Add the number and the keys of the fingerprint.
        """
        with PropertySheet.add_row(say('Fingerprint number')) as self.seed_row:
            self.seed_input = ui.number(format='%d').bind_value(self.form, 'seed')
            self.seed_input.on_value_change(self.mapper.device_fields.refresh)
            self.seed_input.on('blur', self._save)
            PropertySheet.name_control(
                control=self.seed_input,
                title=say('Fingerprint number'),
            )
            self.seed_label = ui.label().classes('hint')
        with PropertySheet.add_row(say('Fingerprint keys')) as self.config_row:
            self.config_input = ui.textarea(
                placeholder=FINGERPRINT_CONFIG_PLACEHOLDER,
            )
            self.config_input.bind_value(self.form, 'fingerprint_config')
            self.config_input.props('autogrow rows=1').classes('mono')
            self.config_input.on('blur', self._save)
            PropertySheet.name_control(
                control=self.config_input,
                title=say('Fingerprint keys'),
            )
            ui.label(say(FINGERPRINT_CONFIG_HINT)).classes('hint')

    def _refresh_fields(self) -> bool:
        """
        Show the fields that fit the browser of the form, return if it can show another device.
        """
        profile: Profile = self._generate_form_profile()
        is_abs: bool = self.form.browser is BrowserKind.ABS
        is_other: bool = DeviceFields.is_other_platform(
            self.form.fingerprint_platform,
        )
        self.platform_row.set_visibility(is_abs)
        self.platform_hint.set_visibility(is_other)
        self.seed_row.set_visibility(is_abs)
        self.config_row.set_visibility(is_abs)
        setup: ChromeSetup = ChromeSetup(self.store.settings)
        has_noise: bool = setup.has_canvas_noise(profile)
        self.seed_label.set_text(
            say(SEED_HINT) if has_noise else say(SEED_DEVICE_HINT),
        )
        self.proxy_field.refresh()
        self.sticky_field.refresh()
        self.browser_field.refresh()
        self.extension_field.refresh()

        return is_abs and (is_other or self._can_choose_own())
