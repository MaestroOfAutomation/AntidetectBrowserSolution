import dataclasses
import json
import zoneinfo
from collections.abc import Awaitable, Callable

from nicegui import binding, ui
from pydantic import JsonValue

from antidetect.browser import ChromeSetup, FingerprintConfigError
from antidetect.constants import LANGUAGE_BY_COUNTRY
from antidetect.gui.browser_picker import BrowserPicker
from antidetect.gui.constants import (
    FINGERPRINT_CONFIG_HINT,
    FINGERPRINT_CONFIG_PLACEHOLDER,
    FINGERPRINT_PLATFORM_TITLE_BY_NAME,
    LEAN_HINT,
    LINKED_DATA_WARNING,
    PROXY_FORMATS_HINT,
    SEED_HINT,
    WEBRTC_TITLE_BY_POLICY,
)
from antidetect.gui.device import DeviceFields
from antidetect.gui.fingerprint import (
    FingerprintCard,
    FingerprintSummarizer,
    FreshStartDialog,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.proxies import ProxyActions
from antidetect.gui.state import GuiState
from antidetect.gui.structures import (
    FingerprintSummary,
    ProfileForm,
    SummaryNote,
)
from antidetect.proxy import ProxyFormatError
from antidetect.store import DuplicateNameError, Store
from antidetect.structures import (
    BrowserKind,
    Profile,
    ProxyEntry,
    generate_seed,
)


class ProfileEditor:
    """
    Side panel that creates or edits one profile.
    """

    def __init__(
        self,
        state: GuiState,
        on_saved: Callable[[], None],
        on_start: Callable[[str], Awaitable[None]],
    ):
        self.state: GuiState = state
        self.store: Store = state.manager.store
        self.on_saved: Callable[[], None] = on_saved
        self.on_start: Callable[[str], Awaitable[None]] = on_start
        self.formatter: Formatter = Formatter()
        self.proxy_actions: ProxyActions = ProxyActions(state)
        self.summarizer: FingerprintSummarizer = FingerprintSummarizer(
            self.store,
        )
        self.fresh_start: FreshStartDialog = FreshStartDialog(state)
        self.form: ProfileForm = ProfileForm()
        self.device_fields: DeviceFields = DeviceFields(self.form)
        self.card: FingerprintCard = FingerprintCard()
        self.profile: Profile | None = None
        self.shown_form: tuple[object, ...] | None = None
        self.is_reset_on_save: bool = False
        self.dialog: ui.dialog | None = None
        self.proxy_select: ui.select | None = None
        self.check_label: ui.label | None = None
        self.check_button: ui.button | None = None
        self.platform_select: ui.select | None = None
        self.customize_expansion: ui.expansion | None = None
        self.reset_box: ui.column | None = None
        self.reset_data_button: ui.button | None = None

    def _fill_form(self, profile: Profile) -> ProfileForm:
        """
        Fill the form from a profile.
        """
        return ProfileForm(
            name=profile.name,
            browser=profile.browser,
            proxy_id=profile.proxy_id or '',
            tags=list(profile.tags),
            notes=profile.notes,
            start_urls='\n'.join(profile.start_urls),
            timezone=profile.timezone,
            language=profile.language,
            geolocation=profile.geolocation,
            webrtc=profile.webrtc,
            seed=profile.seed,
            device_table=profile.device_table,
            fingerprint_platform=profile.fingerprint_platform or '',
            custom_window=bool(profile.window_width and profile.window_height),
            window_width=profile.window_width or 1440,
            window_height=profile.window_height or 900,
            extensions=profile.extensions,
            cdp=profile.cdp,
            lean=profile.lean,
        )

    @staticmethod
    def _generate_config_text(fingerprint_config: dict[str, JsonValue]) -> str:
        """
        Generate the JSON of identity keys, empty without any.
        """
        if not fingerprint_config:
            return ''

        return json.dumps(fingerprint_config, indent=2)

    @staticmethod
    def _parse_config_text(text: str) -> dict[str, JsonValue]:
        """
        Parse the identity keys of the form: '{"fonts": "all"}' -> {'fonts': 'all'}.
        """
        if not text.strip():
            return {}

        config: JsonValue = json.loads(text)
        if not isinstance(config, dict):
            raise FingerprintConfigError('it is not a JSON object')

        return ChromeSetup.parse_fingerprint_config(config)

    def _parse_fingerprint_config(self) -> dict[str, JsonValue] | None:
        """
        Parse the fingerprint config of the form, None after a warning when it is wrong.
        """
        try:
            return self._parse_config_text(self.form.fingerprint_config)

        except ValueError as error:
            ui.notify(f'Fingerprint keys: {error}', type='warning')
            return None

    def _generate_changes(self, fingerprint_config: dict[str, JsonValue]) -> dict:
        """
        Generate profile fields from the form.
        """
        form: ProfileForm = self.form
        start_urls: list[str] = [
            line.strip()
            for line in form.start_urls.splitlines()
            if line.strip()
        ]

        return {
            'name': form.name.strip(),
            'browser': form.browser,
            'proxy_id': form.proxy_id or None,
            'tags': form.tags,
            'notes': form.notes.strip(),
            'start_urls': start_urls,
            'timezone': form.timezone or None,
            'language': form.language or None,
            'geolocation': form.geolocation,
            'webrtc': form.webrtc,
            'seed': int(form.seed) if form.seed else generate_seed(),
            'device_table': form.device_table,
            'fingerprint_platform': form.fingerprint_platform or None,
            'device': self.device_fields.generate_device_name(),
            'fingerprint_config': self.device_fields.generate_config(fingerprint_config),
            'window_width': int(form.window_width) if form.custom_window else None,
            'window_height': int(form.window_height) if form.custom_window else None,
            'extensions': form.extensions,
            'cdp': form.cdp,
            'lean': form.lean,
        }

    def _generate_form_profile(self) -> Profile:
        """
        Generate the profile that the form saves, with the seed of the form as it is.
        """
        fingerprint_config: dict[str, JsonValue] = self._parse_config_text(
            self.form.fingerprint_config,
        )
        changes: dict = self._generate_changes(fingerprint_config)
        changes['seed'] = int(self.form.seed or 0)
        if self.profile:
            changes['profile_id'] = self.profile.profile_id
            changes['data_dir'] = self.profile.data_dir

        return Profile.model_validate(changes)

    def _describe_check(self, entry: ProxyEntry) -> str:
        """
        Return the result of the last check of a proxy: '✔ Working · 180 ms · checked 5 min ago'.
        """
        if not entry.check:
            return 'Not checked yet: the check runs on every start.'

        checked: str = f'checked {self.formatter.ago(entry.check.checked_at)}'
        if not entry.check.is_ok:
            return f'✖ Failed: {entry.check.error} · {checked}'

        return f'✔ Working · {entry.check.latency_ms}\u00a0ms · {checked}'

    def _show_check(self):
        """
        Show the last check of the picked proxy.
        """
        entry: ProxyEntry | None = self.store.proxy_by_id.get(self.form.proxy_id or '')
        self.check_button.set_visibility(bool(entry))
        if not self.form.proxy_id:
            self.check_label.set_text('The browser goes out from this computer.')
            return

        if not entry:
            self.check_label.set_text('The proxy was deleted: pick another one.')
            return

        self.check_label.set_text(self._describe_check(entry))

    def _refresh_proxies(self):
        """
        Show the proxies and the check of the picked one again.
        """
        self.proxy_select.set_options(
            self.proxy_actions.generate_options(),
            value=self.form.proxy_id,
        )
        self._show_check()
        self.shown_form = None
        self.state.mark_changed()

    async def _check_proxy(self):
        """
        Check the picked proxy now.
        """
        self.check_button.props('loading')
        try:
            await self.proxy_actions.check(self.form.proxy_id)
        finally:
            self.check_button.props(remove='loading')
        self._refresh_proxies()

    async def _add_proxy(self):
        """
        Save the pasted proxy to the pool, pick it and check it.
        """
        if not (self.form.new_proxy or '').strip():
            ui.notify('Paste a proxy first', type='warning')
            return

        try:
            proxy = self.store.parser.parse(self.form.new_proxy)

        except ProxyFormatError as error:
            ui.notify(str(error), type='warning')
            return

        entry: ProxyEntry = self.store.add_proxies(proxies=[proxy], tags=[])[0]
        self.form.new_proxy = ''
        self.form.proxy_id = entry.proxy_id
        self._refresh_proxies()
        await self._check_proxy()

    def _is_running(self) -> bool:
        """
        Check whether the browser of the edited profile runs.
        """
        if not self.profile:
            return False

        return self.state.manager.is_running(self.profile.profile_id)

    def _is_fingerprint_changed(self, profile: Profile) -> bool:
        """
        Check if the form gives a saved profile with browser data another device or noise.
        """
        if not self.profile or not self.store.has_browser_data(self.profile):
            return False

        saved: Profile = self.profile
        keys: tuple[str, ...] = ('browser', 'seed', 'fingerprint_platform', 'device')
        is_changed: bool = any(
            getattr(profile, key) != getattr(saved, key)
            for key in keys
        )

        if is_changed:
            return True

        return profile.fingerprint_config != saved.fingerprint_config

    def _refresh_card(self):
        """
        Show what sites see after a change of the form.
        """
        shown_form: tuple[object, ...] = dataclasses.astuple(self.form)
        if shown_form == self.shown_form:
            return

        self.shown_form = shown_form
        is_abs: bool = self.form.browser is BrowserKind.ABS
        is_other: bool = DeviceFields.is_other_platform(
            self.form.fingerprint_platform,
        )
        self.platform_select.set_visibility(is_abs)
        self.customize_expansion.set_visibility(is_abs and is_other)
        try:
            profile: Profile = self._generate_form_profile()

        except (TypeError, ValueError):
            return

        browser_path = self.store.determine_browser_path(profile)
        summary: FingerprintSummary = self.summarizer.summarize(
            profile=profile,
            browser_path=browser_path,
        )
        self.card.show(summary)
        self.reset_box.set_visibility(self._is_fingerprint_changed(profile))

    def _renew_fingerprint(self):
        """
        Draw a new seed with the Auto device of the newest table and drop the device keys.
        """
        config: dict[str, JsonValue] = {}
        try:
            config = self._parse_config_text(self.form.fingerprint_config)

        except ValueError as error:
            ui.notify(f'Fingerprint keys stay as they are: {error}', type='warning')
        changes: dict[str, JsonValue] = self.store.generate_fingerprint_changes(
            fingerprint_config=config,
            seed=generate_seed(),
        )
        if config:
            self.form.fingerprint_config = self._generate_config_text(
                changes['fingerprint_config'],
            )
        self.form.seed = changes['seed']
        self.form.device_table = changes['device_table']
        self.form.device = ''
        self.device_fields.refresh()

    async def _save(self) -> str | None:
        """
        Validate the form, save the profile and return its id, None when it does not start.
        """
        width: int = self.form.window_width
        height: int = self.form.window_height
        if self.form.custom_window and not (width and height):
            ui.notify('Set the width and the height of the window', type='warning')
            return None

        fingerprint_config: dict[str, JsonValue] | None = self._parse_fingerprint_config()
        if fingerprint_config is None:
            return None

        changes: dict = self._generate_changes(fingerprint_config)
        if not changes['name']:
            ui.notify('Give the profile a name', type='warning')
            return None

        proxy_id: str | None = changes['proxy_id']
        if proxy_id and proxy_id not in self.store.proxy_by_id:
            ui.notify('The proxy was deleted: pick another one', type='warning')
            return None

        is_reset: bool = self.reset_box.visible and self.is_reset_on_save
        try:
            if self.profile:
                saved: Profile = self.store.update_profile(
                    profile_id=self.profile.profile_id,
                    changes=changes,
                )
            else:
                saved = self.store.save_profile(Profile.model_validate(changes))

        except DuplicateNameError as error:
            ui.notify(str(error), type='warning')
            return None

        self.dialog.close()
        is_data_kept: bool = False
        if is_reset:
            is_data_kept = not await self.fresh_start.reset(saved)
        if is_reset and not is_data_kept:
            ui.notify(f'Saved. Browser data of {saved.name} deleted.', type='positive')
        elif self.state.manager.is_running(saved.profile_id):
            ui.notify('Saved. Changes apply on the next start.', type='info')
        self.state.mark_changed()
        self.on_saved()
        # Trap: sites link the new fingerprint to the old one by the cookies that stay.
        if is_data_kept:
            return None

        return saved.profile_id

    async def _save_and_start(self):
        """
        Save the profile and start its browser.
        """
        profile_id: str | None = await self._save()
        if profile_id:
            await self.on_start(profile_id)

    def _reload_profile(self):
        """
        Load the profile again after the dialog of a reset, with a new fingerprint when it got one.
        """
        stored: Profile = self.store.get_profile(self.profile.profile_id)
        is_renewed: bool = stored.seed != self.profile.seed
        self.profile = stored
        self.reset_data_button.set_enabled(self.store.has_browser_data(stored))
        self.shown_form = None
        if not is_renewed:
            return

        self.form.seed = stored.seed
        self.form.device_table = stored.device_table
        other_keys: dict[str, JsonValue] = self.device_fields.load(stored)
        self.form.fingerprint_config = self._generate_config_text(other_keys)
        self.device_fields.refresh()

    def _reset_browser_data(self):
        """
        Ask before deleting the browser data of the profile, the editor stays open.
        """
        FreshStartDialog(self.state).show(
            profile_ids=[self.profile.profile_id],
            is_reset=True,
            on_done=self._reload_profile,
        )

    @staticmethod
    def _add_section_title(title: str):
        """
        Add the title of a form section.
        """
        ui.label(title).classes('section-title q-mt-md')

    def _add_general_section(self):
        """
        Add name, tags and notes.
        """
        name_input: ui.input = ui.input('Name').bind_value(self.form, 'name')
        name_input.props('outlined').classes('w-full')
        if not self.profile:
            name_input.props('autofocus')
            name_input.on('focus', js_handler='(event) => event.target.select()')
        with ui.grid(columns=2).classes('w-full'):
            tags_input: ui.input_chips = ui.input_chips('Tags', new_value_mode='add-unique')
            tags_input.bind_value(self.form, 'tags')
            tags_input.props('outlined dense hint="Enter adds a tag"')
            notes_input: ui.textarea = ui.textarea('Notes').bind_value(self.form, 'notes')
            notes_input.props('outlined dense autogrow')

    def _add_proxy_section(self):
        """
        Add the proxy picker with its check and the input of a new proxy.
        """
        self._add_section_title('Proxy')
        with ui.row().classes('w-full items-center no-wrap'):
            self.proxy_select = ui.select(
                self.proxy_actions.generate_options(),
                label='Proxy',
                with_input=True,
            )
            self.proxy_select.bind_value(self.form, 'proxy_id')
            self.proxy_select.props('outlined options-dense').classes('col')
            self.proxy_actions.add_picker_buttons(
                proxy_select=self.proxy_select,
                on_saved=self._refresh_proxies,
            )
        with ui.row().classes('w-full items-center no-wrap'):
            self.check_label = ui.label().classes('col text-body2')
            self.check_button = ui.button(
                'Check now',
                icon='travel_explore',
                on_click=self._check_proxy,
            )
            self.check_button.props('flat dense no-caps')
        self.proxy_select.on_value_change(self._show_check)
        paste_expansion: ui.expansion = ui.expansion('Paste a new proxy', icon='add')
        with paste_expansion.classes('w-full').props('dense'):
            with ui.row().classes('w-full items-start no-wrap'):
                new_proxy_input: ui.input = ui.input(
                    'New proxy',
                    placeholder='user:pass@host:port',
                )
                new_proxy_input.bind_value(self.form, 'new_proxy')
                new_proxy_input.props(f'outlined dense clearable hint="{PROXY_FORMATS_HINT}"')
                new_proxy_input.classes('col')
                new_proxy_input.on('keydown.enter', self._add_proxy)
                add_button: ui.button = ui.button('Add', icon='add', on_click=self._add_proxy)
                add_button.props('outline no-caps').classes('q-mt-xs')
        self._show_check()

    def _add_location_fields(self):
        """
        Add the timezone, the language, the geolocation and WebRTC, collapsed.
        """
        timezones: list[str] = sorted(zoneinfo.available_timezones())
        # ui.select writes None into the form for a value missing from its options: 'fr-CA'.
        if self.form.timezone and self.form.timezone not in timezones:
            timezones.append(self.form.timezone)
        languages: set[str] = set(LANGUAGE_BY_COUNTRY.values())
        if self.form.language:
            languages.add(self.form.language)
        location_expansion: ui.expansion = ui.expansion(
            'Change location and WebRTC',
            icon='place',
        )
        with location_expansion.classes('w-full').props('dense'):
            with ui.grid(columns=2).classes('w-full'):
                timezone_select: ui.select = ui.select(
                    timezones,
                    label='Timezone',
                    with_input=True,
                    clearable=True,
                )
                timezone_select.bind_value(self.form, 'timezone')
                timezone_select.props('outlined dense hint="Empty: from the proxy"')
                language_select: ui.select = ui.select(
                    sorted(languages),
                    label='Language',
                    with_input=True,
                    clearable=True,
                    new_value_mode='add-unique',
                )
                language_select.bind_value(self.form, 'language')
                language_select.props('outlined dense hint="Empty: from the proxy"')
            geolocation_switch: ui.switch = ui.switch('Geolocation follows the proxy')
            geolocation_switch.bind_value(self.form, 'geolocation')
            ui.label('WebRTC').classes('text-caption text-grey-7')
            webrtc_radio: ui.radio = ui.radio(WEBRTC_TITLE_BY_POLICY)
            webrtc_radio.bind_value(self.form, 'webrtc').props('dense')

    def _add_card(self):
        """
        Add the card of what sites see with the device fields and the location fields.
        """
        card: ui.card = ui.card().props('flat bordered')
        with card.classes('w-full q-pa-md gap-3'):
            ui.label('What sites see').classes('section-title')
            with ui.column().classes('w-full gap-1') as self.reset_box:
                FingerprintCard.add_note(SummaryNote(
                    text=LINKED_DATA_WARNING,
                    tone='warning',
                ))
                reset_checkbox: ui.checkbox = ui.checkbox('Also reset browser data on save')
                reset_checkbox.bind_value(self, 'is_reset_on_save')
                if self._is_running():
                    closes_label: ui.label = ui.label('The browser closes on save.')
                    closes_label.classes('text-caption text-grey-7 q-pl-xl')
                    closes_label.bind_visibility_from(self, 'is_reset_on_save')
            self.reset_box.set_visibility(False)
            self.card.add_header(on_renew=self._renew_fingerprint)
            self.card.add_device()
            self.customize_expansion = ui.expansion('Customize device', icon='tune')
            with self.customize_expansion.classes('w-full').props('dense'):
                self.device_fields.add()
            ui.separator()
            self.card.add_location()
            self._add_location_fields()

    def _add_browser_section(self):
        """
        Add the browser picker, the OS of abs and the card of what sites see.
        """
        self._add_section_title('Browser')
        with ui.row().classes('w-full items-start no-wrap'):
            with ui.column().classes('col gap-2'):
                browser_picker: BrowserPicker = BrowserPicker(state=self.state, label='Browser')
                browser_picker.render(model=self.form, attribute='browser')
            self.platform_select = ui.select(
                FINGERPRINT_PLATFORM_TITLE_BY_NAME,
                label='Operating system',
            )
            self.platform_select.bind_value(self.form, 'fingerprint_platform')
            self.platform_select.on_value_change(self.device_fields.refresh)
            self.platform_select.props(
                'outlined hint="Some sites see another OS than this computer in the TCP/IP '
                'of the connection"',
            )
            self.platform_select.classes('col')
        self._add_card()

    def _add_profile_facts(self):
        """
        Add the id, the folder and the date of a saved profile and the reset of its data.
        """
        facts: list[str] = [
            f'Id {self.profile.profile_id}',
            f'Browser data {self.store.determine_browser_path(self.profile)}',
            f'Created {self.profile.created_at.astimezone():%d %b %Y %H:%M}',
        ]
        if self.profile.legacy:
            facts.append(f'Converted from 1.x, which faked: {self.profile.legacy.user_agent}')
        for fact in facts:
            ui.label(fact).classes('text-caption text-grey-7')
        self.reset_data_button = ui.button(
            'Reset browser data…',
            icon='restart_alt',
            on_click=self._reset_browser_data,
        )
        self.reset_data_button.props('outline no-caps color=negative')
        self.reset_data_button.classes('self-start')
        has_browser_data: bool = self.store.has_browser_data(self.profile)
        self.reset_data_button.set_enabled(has_browser_data)

    def _add_advanced_section(self):
        """
        Add the seed, identity keys, window, start pages, extensions, CDP and the profile facts.
        """
        advanced: ui.expansion = ui.expansion(
            'Advanced',
            icon='settings',
            caption='Fingerprint number and keys, window, start pages, automation',
        )
        with advanced.classes('w-full q-mt-md'), ui.column().classes('w-full gap-3'):
            seed_input: ui.number = ui.number('Fingerprint number', format='%d')
            seed_input.bind_value(self.form, 'seed')
            seed_input.on_value_change(self.device_fields.refresh)
            seed_input.props(f'outlined hint="{SEED_HINT}"').classes('w-full')
            seed_input.bind_visibility_from(self.form, 'browser', value=BrowserKind.ABS)
            config_input: ui.textarea = ui.textarea(
                'Fingerprint keys (JSON)',
                placeholder=FINGERPRINT_CONFIG_PLACEHOLDER,
            )
            config_input.bind_value(self.form, 'fingerprint_config')
            config_input.props(f'outlined autogrow hint="{FINGERPRINT_CONFIG_HINT}"')
            config_input.classes('w-full text-mono')
            config_input.bind_visibility_from(self.form, 'browser', value=BrowserKind.ABS)
            ui.switch('Fixed window size').bind_value(self.form, 'custom_window')
            with ui.row().classes('w-full no-wrap') as window_row:
                width_input: ui.number = ui.number('Width', format='%d')
                width_input.bind_value(self.form, 'window_width')
                width_input.props('outlined').classes('col')
                height_input: ui.number = ui.number('Height', format='%d')
                height_input.bind_value(self.form, 'window_height')
                height_input.props('outlined').classes('col')
            window_row.bind_visibility_from(self.form, 'custom_window')
            start_pages: ui.textarea = ui.textarea(
                'Start pages',
                placeholder='https://example.com',
            )
            start_pages.bind_value(self.form, 'start_urls').classes('w-full')
            start_pages.props(
                'outlined autogrow hint="One per line, opened when there are no saved tabs"',
            )
            ui.switch('Load unpacked extensions').bind_value(self.form, 'extensions')
            ui.label(f'From {self.store.extensions_path}').classes('text-caption text-grey-7')
            cdp_switch: ui.switch = ui.switch('Automation port (CDP) for Playwright, Puppeteer')
            cdp_switch.bind_value(self.form, 'cdp')
            ui.switch('Save memory').bind_value(self.form, 'lean')
            ui.label(LEAN_HINT).classes('text-caption text-grey-7')
            if self.profile:
                self._add_profile_facts()

    def _add_title(self, title: str):
        """
        Add the title of the editor with the state of a running profile.
        """
        with ui.row().classes('w-full items-center q-px-lg q-py-md'):
            with ui.column().classes('gap-0'):
                with ui.row().classes('items-center gap-2'):
                    ui.label(title).classes('text-h6')
                    if self._is_running():
                        ui.badge('Running', color='positive').props('outline')
                if self._is_running():
                    ui.label('Changes apply on the next start.').classes(
                        'text-caption text-grey-7',
                    )
            ui.space()
            ui.button(icon='close', on_click=self.dialog.close).props('flat round dense')

    def show(self, profile_id: str | None):
        """
        Show the editor of a profile or of a new one without an id.
        """
        self.profile = None
        self.shown_form = None
        self.is_reset_on_save = False
        self.form = ProfileForm(
            name=self.store.generate_name('Profile'),
            browser=self.store.settings.default_browser,
            seed=generate_seed(),
        )
        self.device_fields = DeviceFields(self.form)
        if profile_id:
            self.profile = self.store.get_profile(profile_id)
            self.form = self._fill_form(self.profile)
            self.device_fields = DeviceFields(self.form)
            other_keys: dict[str, JsonValue] = self.device_fields.load(self.profile)
            self.form.fingerprint_config = self._generate_config_text(other_keys)
        self.card = FingerprintCard()
        title: str = f'Edit {self.profile.name}' if self.profile else 'New profile'
        card_classes: str = 'w-[640px] max-w-[100vw] h-full q-pa-none column no-wrap'
        self.dialog = ui.dialog().props('position=right full-height')
        with self.dialog, ui.card().classes(card_classes) as card:
            card.on('keydown.ctrl.s.prevent', self._save)
            card.on('keydown.meta.s.prevent', self._save)
            self._add_title(title)
            ui.separator()
            body_classes: str = 'w-full q-px-lg q-pb-lg gap-3'
            with ui.scroll_area().classes('col'), ui.column().classes(body_classes):
                self._add_general_section()
                self._add_proxy_section()
                self._add_browser_section()
                self._add_advanced_section()
            ui.separator()
            with ui.row().classes('w-full items-center q-px-lg q-py-md'):
                ui.label('Ctrl+S or ⌘S saves').classes('text-caption text-grey-6')
                ui.space()
                ui.button('Cancel', on_click=self.dialog.close).props('flat no-caps')
                if not self._is_running():
                    ui.button(
                        'Save and start',
                        icon='play_arrow',
                        on_click=self._save_and_start,
                    ).props('outline no-caps')
                ui.button('Save', icon='check', on_click=self._save).props('unelevated no-caps')
            card_timer: ui.timer = ui.timer(0.3, self._refresh_card)
            binding.bind_from(
                self_obj=card_timer,
                self_name='active',
                other_obj=self.dialog,
                other_name='value',
            )
        self._refresh_card()
        self.dialog.open()
