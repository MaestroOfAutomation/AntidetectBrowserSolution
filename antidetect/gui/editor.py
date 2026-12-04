import zoneinfo
from collections.abc import Awaitable, Callable

from nicegui import ui

from antidetect.browser import ChromeSetup
from antidetect.constants import LANGUAGE_BY_COUNTRY
from antidetect.geo import GeoLocator
from antidetect.gui.constants import (
    BROWSER_HINT_BY_KIND,
    BROWSER_TITLE_BY_KIND,
    PROXY_FORMATS_HINT,
    WEBRTC_TITLE_BY_POLICY,
)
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
            custom_window=bool(profile.window_width and profile.window_height),
            window_width=profile.window_width or 1440,
            window_height=profile.window_height or 900,
            extensions=profile.extensions,
            cdp=profile.cdp,
        )

    def _generate_changes(self) -> dict:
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
            'window_width': int(form.window_width) if form.custom_window else None,
            'window_height': int(form.window_height) if form.custom_window else None,
            'extensions': form.extensions,
            'cdp': form.cdp,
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

    def _generate_browser_options(self) -> dict[BrowserKind, str]:
        """
        Generate the browser picker with the browsers that are missing marked.
        """
        setup: ChromeSetup = ChromeSetup(self.store.settings)
        options: dict[BrowserKind, str] = {}
        for kind, title in BROWSER_TITLE_BY_KIND.items():
            missing: str | None = setup.check_browser(kind)
            options[kind] = title if not missing else f'{title} (not installed)'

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

        changes: dict = self._generate_changes()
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

    def _add_browser_section(self):
        """
        Add the browser picker and the window size.
        """
        self._add_section_title('Browser')
        browser_select: ui.select = ui.select(
            self._generate_browser_options(),
            label='Browser',
        )
        browser_select.bind_value(self.form, 'browser')
        browser_select.props('outlined').classes('w-full')
        hint = ui.label().classes('text-caption text-grey-7')
        hint.bind_text_from(self.form, 'browser', backward=lambda kind: BROWSER_HINT_BY_KIND[kind])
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
        )
        if profile_id:
            self.profile = self.store.get_profile(profile_id)
            self.form = self._fill_form(self.profile)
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
