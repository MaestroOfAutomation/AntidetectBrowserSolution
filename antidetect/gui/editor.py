import json
import zoneinfo
from collections.abc import Awaitable, Callable

from nicegui import ui
from pydantic import JsonValue

from antidetect.browser import ChromeSetup, FingerprintConfigError
from antidetect.constants import DEVICE_TABLE, LANGUAGE_BY_COUNTRY
from antidetect.geo import GeoLocator
from antidetect.gui.browser_picker import BrowserPicker
from antidetect.gui.constants import (
    FINGERPRINT_CONFIG_HINT,
    FINGERPRINT_CONFIG_PLACEHOLDER,
    FINGERPRINT_PLATFORM_TITLE_BY_NAME,
    LEAN_HINT,
    PROXY_FORMATS_HINT,
    SEED_HINT,
    WEBRTC_TITLE_BY_POLICY,
)
from antidetect.gui.device import DeviceFields
from antidetect.gui.formatter import Formatter
from antidetect.gui.state import GuiState
from antidetect.gui.structures import ProfileForm
from antidetect.proxy import ProxyFormatError
from antidetect.store import DuplicateNameError, Store
from antidetect.structures import (
    BrowserKind,
    GeoInfo,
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
        self.form: ProfileForm = ProfileForm()
        self.device_fields: DeviceFields = DeviceFields(self.form)
        self.profile: Profile | None = None
        self.dialog: ui.dialog | None = None
        self.proxy_select: ui.select | None = None
        self.check_label: ui.label | None = None
        self.check_button: ui.button | None = None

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

    def _parse_fingerprint_config(self) -> dict[str, JsonValue] | None:
        """
        Parse the fingerprint config of the form, None after a warning when it is wrong.
        """
        text: str = self.form.fingerprint_config.strip()
        if not text:
            return {}

        try:
            config: JsonValue = json.loads(text)
            if not isinstance(config, dict):
                raise FingerprintConfigError('it is not a JSON object')

            return ChromeSetup.parse_fingerprint_config(config)

        except ValueError as error:
            ui.notify(f'Fingerprint config: {error}', type='warning')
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

    def _generate_proxy_options(self) -> dict[str, str]:
        """
        Generate the proxy picker with the direct connection first.
        """
        options: dict[str, str] = {'': 'Direct connection, no proxy'}
        for entry in self.store.list_proxies():
            options[entry.proxy_id] = self.formatter.describe_proxy(
                entry=entry,
                proxy=self.store.parse_proxy(entry),
            )

        return options

    def _describe_check(self, entry: ProxyEntry) -> str:
        """
        Return the result of the last check of a proxy with what the profile will get from it.
        """
        if not entry.check:
            return 'Not checked yet: the check runs on every start.'

        if not entry.check.is_ok:
            return f'✖ {entry.check.error}'

        geo: GeoInfo = entry.check.geo
        languages: list[str] = GeoLocator.determine_languages(
            country_code=geo.country_code,
            language=self.form.language,
        )

        parts: list[str] = [
            f'✔ {self.formatter.flag(geo.country_code)} {geo.ip}',
            self.formatter.place(geo),
            self.form.timezone or geo.timezone or '',
            languages[0].replace('-', '\u2011'),
            f'{entry.check.latency_ms}\u00a0ms',
        ]

        return ' · '.join(part for part in parts if part)

    def _show_check(self):
        """
        Show the last check of the picked proxy.
        """
        if not self.form.proxy_id:
            self.check_label.set_text(
                'The browser goes out from this computer with its own location.',
            )
            self.check_button.set_visibility(False)
            return

        self.check_button.set_visibility(True)
        self.check_label.set_text(
            self._describe_check(self.store.get_proxy(self.form.proxy_id)),
        )

    async def _check_proxy(self):
        """
        Check the picked proxy now.
        """
        self.check_button.props('loading')
        try:
            await self.state.manager.check_proxy(self.form.proxy_id)
        finally:
            self.check_button.props(remove='loading')
        self.proxy_select.set_options(
            self._generate_proxy_options(),
            value=self.form.proxy_id,
        )
        self._show_check()
        self.state.mark_changed()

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
        self.proxy_select.set_options(
            self._generate_proxy_options(),
            value=entry.proxy_id,
        )
        await self._check_proxy()

    def _is_running(self) -> bool:
        """
        Check whether the browser of the edited profile runs.
        """
        if not self.profile:
            return False

        return self.state.manager.is_running(self.profile.profile_id)

    def _save(self) -> str | None:
        """
        Validate the form, save the profile and return its id, None when the form is wrong.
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

        if self.state.manager.is_running(saved.profile_id):
            ui.notify('Saved. Changes apply on the next start.', type='info')
        self.dialog.close()
        self.on_saved()

        return saved.profile_id

    async def _save_and_start(self):
        """
        Save the profile and start its browser.
        """
        profile_id: str | None = self._save()
        if profile_id:
            await self.on_start(profile_id)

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
        self._add_section_title('General')
        name_input: ui.input = ui.input('Name').bind_value(self.form, 'name')
        name_input.props('outlined autofocus').classes('w-full')
        tags_input: ui.input_chips = ui.input_chips('Tags', new_value_mode='add-unique')
        tags_input.bind_value(self.form, 'tags')
        tags_input.props('outlined hint="Enter adds a tag"').classes('w-full')
        notes_input: ui.textarea = ui.textarea('Notes').bind_value(self.form, 'notes')
        notes_input.props('outlined autogrow').classes('w-full')

    def _add_proxy_section(self):
        """
        Add the proxy picker, the inline proxy input and the location settings.
        """
        self._add_section_title('Proxy and location')
        self.proxy_select = ui.select(
            self._generate_proxy_options(),
            label='Proxy',
            with_input=True,
        )
        self.proxy_select.bind_value(self.form, 'proxy_id')
        self.proxy_select.props('outlined options-dense').classes('w-full')
        with ui.row().classes('w-full items-start no-wrap'):
            new_proxy_input: ui.input = ui.input(
                'Or paste a new proxy',
                placeholder='user:pass@host:port',
            )
            new_proxy_input.bind_value(self.form, 'new_proxy')
            new_proxy_input.props(f'outlined dense clearable hint="{PROXY_FORMATS_HINT}"')
            new_proxy_input.classes('col')
            new_proxy_input.on('keydown.enter', self._add_proxy)
            add_button: ui.button = ui.button('Add', icon='add', on_click=self._add_proxy)
            add_button.props('outline no-caps').classes('q-mt-xs')
        with ui.row().classes('w-full items-center no-wrap q-mt-sm'):
            self.check_label = ui.label().classes('col text-body2')
            self.check_button = ui.button(
                'Check now',
                icon='travel_explore',
                on_click=self._check_proxy,
            )
            self.check_button.props('flat dense no-caps')
        self.proxy_select.on_value_change(self._show_check)
        timezones: list[str] = sorted(zoneinfo.available_timezones())
        languages: list[str] = sorted(set(LANGUAGE_BY_COUNTRY.values()))
        with ui.grid(columns=2).classes('w-full'):
            timezone_select: ui.select = ui.select(
                timezones,
                label='Timezone',
                with_input=True,
                clearable=True,
            )
            timezone_select.bind_value(self.form, 'timezone')
            timezone_select.props('outlined hint="Empty: from the proxy"')
            language_select: ui.select = ui.select(
                languages,
                label='Language',
                with_input=True,
                clearable=True,
                new_value_mode='add-unique',
            )
            language_select.bind_value(self.form, 'language')
            language_select.props('outlined hint="Empty: from the proxy"')
        ui.switch('Geolocation follows the proxy').bind_value(self.form, 'geolocation')
        ui.label('WebRTC').classes('text-caption text-grey-7')
        webrtc_toggle: ui.toggle = ui.toggle(WEBRTC_TITLE_BY_POLICY)
        webrtc_toggle.bind_value(self.form, 'webrtc').props('no-caps unelevated')
        self._show_check()

    def _change_seed(self):
        """
        Draw a new device for abs.
        """
        self.form.device_table = DEVICE_TABLE
        self.form.seed = generate_seed()

    def _add_fingerprint_fields(self):
        """
        Add the OS and the device of abs, its seed and its other identity keys.
        """
        platform_select: ui.select = ui.select(
            FINGERPRINT_PLATFORM_TITLE_BY_NAME,
            label='Operating system of the device',
        )
        platform_select.bind_value(self.form, 'fingerprint_platform')
        platform_select.on_value_change(self.device_fields.refresh)
        platform_select.props(
            'outlined hint="Another OS than this computer is seen by some sites in the TCP/IP '
            'of the connection"',
        )
        platform_select.classes('w-full')
        self.device_fields.add()
        with ui.row().classes('w-full items-center no-wrap'):
            seed_input: ui.number = ui.number('Device seed', format='%d')
            seed_input.bind_value(self.form, 'seed')
            seed_input.on_value_change(self.device_fields.refresh)
            seed_input.props(f'outlined hint="{SEED_HINT}"').classes('col')
            seed_button: ui.button = ui.button(
                'New device',
                icon='casino',
                on_click=self._change_seed,
            )
            seed_button.props('outline no-caps')
        with ui.expansion('More identity keys', icon='tune').classes('w-full'):
            config_input: ui.textarea = ui.textarea(
                'Identity keys, JSON',
                placeholder=FINGERPRINT_CONFIG_PLACEHOLDER,
            )
            config_input.bind_value(self.form, 'fingerprint_config')
            config_input.props(f'outlined autogrow hint="{FINGERPRINT_CONFIG_HINT}"')
            config_input.classes('w-full text-mono')

    def _add_browser_section(self):
        """
        Add the browser picker, the identity of abs and the window size.
        """
        self._add_section_title('Browser')
        browser_picker: BrowserPicker = BrowserPicker(state=self.state, label='Browser')
        browser_picker.render(model=self.form, attribute='browser')
        with ui.column().classes('w-full gap-3') as fingerprint_box:
            self._add_fingerprint_fields()
        fingerprint_box.bind_visibility_from(self.form, 'browser', value=BrowserKind.ABS)
        ui.switch('Fixed window size').bind_value(self.form, 'custom_window')
        with ui.row().classes('w-full no-wrap') as window_row:
            width_input: ui.number = ui.number('Width', format='%d')
            width_input.bind_value(self.form, 'window_width')
            width_input.props('outlined').classes('col')
            height_input: ui.number = ui.number('Height', format='%d')
            height_input.bind_value(self.form, 'window_height')
            height_input.props('outlined').classes('col')
        window_row.bind_visibility_from(self.form, 'custom_window')

    def _add_advanced_section(self):
        """
        Add start pages, extensions, CDP and the facts of a saved profile.
        """
        self._add_section_title('Advanced')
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
        ui.switch('CDP address for Playwright, Puppeteer or Selenium').bind_value(self.form, 'cdp')
        ui.switch('Save memory').bind_value(self.form, 'lean')
        ui.label(LEAN_HINT).classes('text-caption text-grey-7')
        if not self.profile:
            return

        facts: list[str] = [
            f'Id {self.profile.profile_id}',
            f'Browser data {self.store.determine_browser_path(self.profile)}',
            f'Created {self.profile.created_at.astimezone():%d %b %Y %H:%M}',
        ]
        if self.profile.legacy:
            facts.append(f'Converted from 1.x, which faked: {self.profile.legacy.user_agent}')
        for fact in facts:
            ui.label(fact).classes('text-caption text-grey-7')

    def show(self, profile_id: str | None):
        """
        Show the editor of a profile or of a new one without an id.
        """
        self.profile = None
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
        title: str = f'Edit {self.profile.name}' if self.profile else 'New profile'
        card_classes: str = 'w-[600px] max-w-[100vw] h-full q-pa-none column no-wrap'
        self.dialog = ui.dialog().props('position=right full-height')
        with self.dialog, ui.card().classes(card_classes) as card:
            card.on('keydown.ctrl.s.prevent', self._save)
            card.on('keydown.meta.s.prevent', self._save)
            with ui.row().classes('w-full items-center q-px-lg q-py-md'):
                ui.label(title).classes('text-h6')
                ui.space()
                ui.button(icon='close', on_click=self.dialog.close).props('flat round dense')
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
        self.dialog.open()
