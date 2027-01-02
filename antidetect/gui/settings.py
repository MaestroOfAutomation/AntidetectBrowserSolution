import asyncio
import sys
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path

import aiohttp
from nicegui import Client, ui
from nicegui.events import ValueChangeEventArguments

from antidetect import __version__
from antidetect.abs_install import AbsInstallation, AbsInstallError
from antidetect.browser import ChromeSetup
from antidetect.constants import APP_CONTROL_WARNING
from antidetect.gui.agent_settings import AgentSettings
from antidetect.gui.ai_settings import AiSettings
from antidetect.gui.autosave import Autosave
from antidetect.gui.browser_field import BrowserDownload
from antidetect.gui.changelog_view import ChangelogDialog
from antidetect.gui.config_files import ConfigSection
from antidetect.gui.constants import (
    ABS_UNSUPPORTED_HINT,
    API_GUIDE_URL,
    API_LOCAL_TEXT,
    API_TOKEN_TEXT,
    BROWSER_PATH_FIELDS,
    BROWSER_TITLE_BY_KIND,
    CHANGELOG_BUTTON_TITLE,
    CHROME_DOWNLOAD_URL,
    DELETE_LOGS_TITLE,
    DEVELOPER_PARTS,
    EXTENSIONS_FOLDER_HINT,
    LOG_LINES_LIMIT,
    MODEL_MISSING_TEXT,
    NEVER_OWN_IP_HINT,
    NEVER_OWN_IP_TITLE,
    OLD_LOGS_CONFIRM_TEXT,
    OLD_LOGS_TEXT,
    START_PAGE_HINT_BY_KIND,
    START_PAGE_ORDER_HINT,
    START_PAGE_TITLE_BY_KIND,
    SYSTEM_TITLE_BY_PLATFORM,
    THEME_TITLE_BY_NAME,
    TYPED_SETTINGS_FIELDS,
    WIDEVINE_MISSING_TEXT,
)
from antidetect.gui.device import DeviceFields
from antidetect.gui.folded_row import FoldedRow
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import LANGUAGE, say, say_finished, say_titles
from antidetect.gui.run_webhook import WebhookField
from antidetect.gui.state import GuiState
from antidetect.gui.structures import FormValues, SettingsForm
from antidetect.gui.widgets import (
    Buttons,
    CodeBlock,
    ConfirmDialog,
    FolderOpener,
    PageParts,
    PropertySheet,
    SaveStatus,
    Segments,
    Toast,
)
from antidetect.store import Store
from antidetect.structures import (
    AbsBuild,
    AbsRelease,
    BrowserKind,
    GoogleParts,
    GuiTheme,
    Settings,
    StartPageKind,
)


class SettingsPage:
    """
    Browsers, behaviour, automation, folders and the version, saved as they change.
    """

    def __init__(
        self,
        state: GuiState,
        api_port: int,
        api_token: str | None,
        choose_theme: Callable[[GuiTheme], None],
    ):
        self.state: GuiState = state
        self.ai_settings: AiSettings = AiSettings(state)
        self.webhook_field: WebhookField = WebhookField(state)
        self.agent_settings: AgentSettings = AgentSettings(state)
        self.config_section: ConfigSection = ConfigSection(state)
        self.changelog_dialog: ChangelogDialog = ChangelogDialog(state)
        self.store: Store = state.manager.store
        self.installation: AbsInstallation = state.abs_installation
        self.api_port: int = api_port
        self.api_token: str | None = api_token
        self.form: SettingsForm = SettingsForm()
        self.autosave: Autosave = Autosave(
            read=self._read,
            write=self._write,
            load=self._load,
            typed_fields=TYPED_SETTINGS_FIELDS,
        )
        self.save_status: SaveStatus = SaveStatus(self.autosave)
        self.row_by_part: dict[str, FoldedRow] = {
            'ai': self.ai_settings.ai_row,
            'phone-numbers': self.ai_settings.sim_row,
            'webhook': self.webhook_field.row,
        }
        self.shown_key: tuple[object, ...] | None = None
        self.browsers_box: ui.element | None = None
        self.developer_expansion: ui.expansion | None = None
        self.path_problem_by_name: dict[str, str] = {}
        self.chrome_input: ui.input | None = None
        self.abs_input: ui.input | None = None
        self.theme_segments: Segments = Segments(
            titles=say_titles(THEME_TITLE_BY_NAME),
            on_pick=choose_theme,
            label=say('Theme'),
        )
        self.start_segments: Segments = Segments(
            titles=say_titles(START_PAGE_TITLE_BY_KIND),
            on_pick=self._pick_start_page,
            label=say('A new window opens'),
        )
        self.shown_start_page: StartPageKind | None = None
        self.start_hint: ui.label | None = None
        self.start_urls_input: ui.textarea | None = None

    def _find_binary(self, name: str, path_text: str) -> Path | None:
        """
        Find the program that a path of a browser means: 'Google Chrome.app' is a folder of it.
        """
        path: Path = Path(path_text).expanduser()
        if name == 'abs_path':
            return path if self.installation.find_binary(path) else None

        if path.suffix == '.app':
            path = path / 'Contents' / 'MacOS' / path.stem

        return path if path.is_file() else None

    def _find_path_problem(self, name: str, path_text: str) -> str:
        """
        Return why no browser starts from a path.
        """
        if not path_text or self._find_binary(name=name, path_text=path_text):
            return ''

        if Path(path_text).expanduser().is_dir():
            return say('This folder has no browser that starts on this computer.')

        return say('There is no such file.')

    def _read(self) -> FormValues:
        """
        Read the valid settings of the form and the reasons why the others are not.
        """
        values: dict[str, object] = {
            'default_browser': self.form.default_browser,
            'restore_tabs': self.form.restore_tabs,
            'start_page': self.form.start_page,
            'start_urls': [
                line.strip()
                for line in self.form.start_urls.splitlines()
                if line.strip()
            ],
            'never_own_ip': self.form.never_own_ip,
            'check_updates': self.form.check_updates,
        }
        problems: dict[str, str] = {}
        for name in BROWSER_PATH_FIELDS:
            path_text: str = (getattr(self.form, name) or '').strip()
            saved_path: str | None = getattr(self.store.settings, name)
            problem: str = self._find_path_problem(
                name=name,
                path_text=path_text,
            )
            self.path_problem_by_name[name] = problem
            if path_text == (saved_path or ''):
                values[name] = saved_path
            elif problem:
                problems[name] = problem
            else:
                values[name] = str(
                    self._find_binary(name=name, path_text=path_text),
                )
            if not path_text:
                values[name] = None

        return FormValues(values=values, problems=problems)

    def _write(self, changes: dict[str, object]) -> dict[str, object]:
        """
        Save changed settings and return the values before.
        """
        settings: Settings = self.store.settings
        old_values: dict[str, object] = {
            name: getattr(settings, name)
            for name in changes
        }
        if 'default_browser' in changes:
            old_values['default_browser'] = self.autosave.saved['default_browser']
            changes = changes | {'is_browser_chosen': True}
        self.store.update_settings(changes)
        self.state.mark_changed()

        return old_values

    def _load(self, names: set[str]):
        """
        Put saved settings into the form.
        """
        settings: Settings = self.store.settings
        for name in names:
            setattr(self.form, name, getattr(settings, name))
        if 'default_browser' in names:
            self.form.default_browser = self.state.determine_default_browser()
        if 'start_urls' in names:
            self.form.start_urls = '\n'.join(settings.start_urls)
        for name in names & BROWSER_PATH_FIELDS:
            setattr(self.form, name, getattr(settings, name) or '')

    def _generate_abs_title(self, build: AbsBuild | None) -> str:
        """
        Generate the name of abs with its version: 'abs 159.0.8154.59-7'.
        """
        if self.store.settings.abs_path:
            return say('ABS, own build')

        return f'ABS {build.version}' if build else 'ABS'

    async def _check_abs(self):
        """
        Ask GitHub for the newest build of abs.
        """
        try:
            release: (
                AbsRelease | None
            ) = await self.installation.fetch_latest_release()

        except AbsInstallError as error:
            Toast.error(Formatter.sentence(say_finished(str(error))))
            return

        self.state.remember_abs_release(release)
        self.state.mark_changed()

    async def _update_abs(self):
        """
        Download the newest build of abs in place of the older one.
        """
        if self.state.is_abs_installing:
            return

        try:
            await self.state.install_abs_release(self.state.abs_release)

        except (AbsInstallError, OSError) as error:
            Toast.error(
                say(
                    'ABS was not updated: {reason}.',
                    reason=Formatter.save_error(error),
                ),
            )

        self.state.mark_changed()

    def _add_abs_action(self, build: AbsBuild | None):
        """
        Add the download of abs, its update or the check for one.
        """
        if self.store.settings.abs_path:
            return

        if not build:
            BrowserDownload(state=self.state, browser=BrowserKind.ABS).render()
            return

        release: AbsRelease | None = self.state.abs_release
        if release and self.installation.is_newer(release):
            size_text: str = BrowserDownload.generate_size_text(
                release.size_bytes,
            )
            update_button: ui.button = Buttons.default(
                say('Update, {size}', size=size_text),
                on_click=self._update_abs,
            )
            update_button.bind_enabled_from(
                self.state,
                'is_abs_installing',
                backward=lambda is_installing: not is_installing,
            )
            return

        if self.state.abs_checked_at:
            checked_at: str = time.strftime('%H:%M', time.localtime(self.state.abs_checked_at))
            ui.label(
                say('Newest, checked at {time}', time=checked_at),
            ).classes('hint')
        Buttons.default(say('Check for updates'), on_click=self._check_abs)

    async def _add_google_parts(self, build: AbsBuild, chrome_path: str):
        """
        Copy the missing parts of Google Chrome into the build of abs.
        """
        try:
            await asyncio.to_thread(
                self.installation.add_google_parts,
                app_path=self.installation.determine_app_path(build.path),
                chrome_path=chrome_path,
            )

        except (AbsInstallError, OSError) as error:
            reason: str = Formatter.save_error(error)
            Toast.error(
                say(
                    'The parts of Google Chrome were not added: {reason}.',
                    reason=reason,
                ),
            )

        self.state.google_parts_at = time.time()

    def _add_missing_parts(self, build: AbsBuild):
        """
        Add what abs misses without the parts of Google Chrome.
        """
        parts: GoogleParts = self.installation.determine_google_parts(
            self.installation.determine_app_path(build.path),
        )
        texts: list[str] = []
        if not parts.widevine_version:
            texts.append(say(WIDEVINE_MISSING_TEXT))
        # The model library of Google Chrome fits abs on macOS only.
        if not parts.has_model_library and sys.platform == 'darwin':
            major: str = build.version.split('.', maxsplit=1)[0]
            texts.append(say(MODEL_MISSING_TEXT, major=major))
        if not texts:
            return

        chrome_path: str | None = ChromeSetup(
            self.store.settings,
        ).find_chrome_path()
        with ui.element('div').classes('sheet-line'):
            ui.label(Formatter.sentences(texts)).classes('hint warn')
            if chrome_path:
                Buttons.link(
                    say('Add from Google Chrome'),
                    on_click=partial(
                        self._add_google_parts,
                        build,
                        chrome_path,
                    ),
                )

    def _pick_browser(self, browser: BrowserKind):
        """
        Take the browser of new profiles and save it.
        """
        self.form.default_browser = browser
        self.autosave.flush()

    def _add_browser_row(self, browser: BrowserKind):
        """
        Add a browser with its state, its action and the choice for new profiles.
        """
        setup: ChromeSetup = ChromeSetup(self.store.settings)
        missing: str | None = setup.check_browser(browser)
        is_abs: bool = browser is BrowserKind.ABS
        build: AbsBuild | None = (
            self.installation.find_newest_build() if is_abs else None
        )
        title: str = (
            self._generate_abs_title(build)
            if is_abs
            else BROWSER_TITLE_BY_KIND[browser]
        )
        with ui.element('div').classes('browser-row'):
            # Trap: ui.radio turns a value missing from its options, 'abs', into None.
            choice: ui.element = ui.element('q-radio').props(f'dense val={browser.value}')
            choice.props['label'] = title
            choice.props['model-value'] = self.form.default_browser.value
            choice.on('update:model-value', partial(self._pick_browser, browser))
            with ui.element('div').classes('sheet-line'):
                if not missing:
                    ui.label(say('Ready')).classes('ok')
                elif browser is BrowserKind.CHROME:
                    ui.label(say('Not installed')).classes('muted')
                    ui.link(say('Get Chrome'), CHROME_DOWNLOAD_URL, new_tab=True)
                elif not self.state.can_download(browser):
                    ui.label(say('Not found')).classes('bad')
                if is_abs:
                    self._add_abs_action(build)
                elif missing and browser is BrowserKind.CHROMIUM:
                    BrowserDownload(state=self.state, browser=browser).render()
            hint: str = DeviceFields.generate_browser_hint(browser)
            ui.label(hint).classes('hint browser-hint')
            if is_abs and self.installation.is_app_control_on():
                ui.label(say(APP_CONTROL_WARNING)).classes('hint warn browser-hint')
            if build and sys.platform == 'darwin' and not self.store.settings.abs_path:
                with ui.element('div').classes('browser-hint'):
                    self._add_missing_parts(build)

    def _show_browsers(self):
        """
        Show the browsers again when a download, a path or a release changed them.
        """
        setup: ChromeSetup = ChromeSetup(self.store.settings)
        shown_key: tuple[object, ...] = (
            *(setup.check_browser(kind) for kind in BrowserKind),
            self.store.settings.abs_path,
            self.installation.find_newest_build(),
            self.installation.is_app_control_on(),
            self.state.abs_release,
            self.state.abs_checked_at,
            self.state.google_parts_at,
            self.form.default_browser,
        )
        if shown_key == self.shown_key:
            return

        self.shown_key = shown_key
        self.browsers_box.clear()
        with self.browsers_box:
            if not self.state.is_abs_available():
                system: str = SYSTEM_TITLE_BY_PLATFORM.get(
                    sys.platform,
                    say('this computer'),
                )
                browser: BrowserKind = self.state.determine_default_browser()
                ui.label(
                    say(
                        ABS_UNSUPPORTED_HINT,
                        system=system,
                        browser=BROWSER_TITLE_BY_KIND[browser],
                    ),
                )
            else:
                self._add_browser_row(BrowserKind.ABS)
            self._add_browser_row(BrowserKind.CHROME)
            self._add_browser_row(BrowserKind.CHROMIUM)

    def _show_path_problems(self):
        """
        Show why a path does not work, open the closed section for it.
        """
        chrome_problem: str = self.path_problem_by_name['chrome_path']
        abs_problem: str = self.path_problem_by_name['abs_path']
        is_new: bool = bool(
            (chrome_problem and not self.chrome_input.error)
            or (abs_problem and not self.abs_input.error),
        )
        self.chrome_input.error = chrome_problem or None
        self.abs_input.error = abs_problem or None
        if is_new:
            self.developer_expansion.open()

    def _refresh(self):
        """
        Save what is due, take settings that another tab changed and show the browsers.
        """
        settings: Settings = self.store.settings
        form_values: FormValues = self._read()
        changed_names: set[str] = {
            name
            for name, value in self.autosave.saved.items()
            if name != 'default_browser'
            and getattr(settings, name) != value
            and form_values.values.get(name) == value
        }
        shown_browser: BrowserKind = self.autosave.saved['default_browser']
        if (
                self.form.default_browser is shown_browser
                and self.state.determine_default_browser() is not shown_browser
        ):
            changed_names.add('default_browser')
        if changed_names:
            self._load(changed_names)
            self.autosave.accept(changed_names)
        self.autosave.save_if_due()
        self._show_path_problems()
        self.save_status.show()
        self._show_browsers()
        if self.theme_segments.value != settings.theme:
            self.theme_segments.press(settings.theme)
        if self.shown_start_page is not self.form.start_page:
            self._show_start_page()

    def show_part(self, name: str):
        """
        Scroll the page to one of its parts and open it: 'webhook', 'api'.
        """
        if name in DEVELOPER_PARTS:
            self.developer_expansion.open()
        if name in self.row_by_part:
            self.row_by_part[name].open_fields()
        ui.run_javascript(
            f'document.querySelector(\'[data-part="{name}"]\')'
            '.scrollIntoView({block: "center"})',
        )

    def _pick_language(self, event: ValueChangeEventArguments):
        """
        Speak another language and load every open tab again, each keeps its place.
        """
        self.state.save_forms()
        self.store.update_settings({'language': event.value})
        for client in list(Client.instances.values()):
            client.run_javascript('location.reload()')

    def _add_look_section(self):
        """
        Add the language of the window, its English name is there in every language, and the theme.
        """
        title: str = say('Language')
        chosen: str = self.store.settings.language
        if LANGUAGE.catalog.code != 'en':
            title = f'{title} · Language'
        with ui.element('div').classes('settings-section'):
            with PropertySheet.add_row(title):
                language_select: ui.select = ui.select(
                    {'': say('As on this computer'), **LANGUAGE.title_by_code},
                    value=chosen if chosen in LANGUAGE.title_by_code else '',
                    on_change=self._pick_language,
                )
                language_select.classes('language')
                PropertySheet.name_control(control=language_select, title=title)
            with PropertySheet.add_row(say('Theme')):
                self.theme_segments.render(self.store.settings.theme)

    def _add_paths_section(self):
        """
        Add the paths of other builds of the browsers.
        """
        setup: ChromeSetup = ChromeSetup(Settings())
        chrome_path: str = setup.find_chrome_path() or say('Not found')
        abs_path: str = setup.find_abs_path() or say('Not found')
        with PropertySheet.add_section(title=say('Use another binary'), part='paths'):
            with PropertySheet.add_row('Google Chrome'):
                self.chrome_input = ui.input(placeholder=chrome_path)
                self.chrome_input.bind_value(self.form, 'chrome_path').classes('mono')
                self.chrome_input.on('blur', self.autosave.flush)
                PropertySheet.name_control(
                    control=self.chrome_input,
                    title=say('Path of Google Chrome'),
                )
            with PropertySheet.add_row('ABS'):
                self.abs_input = ui.input(placeholder=abs_path)
                self.abs_input.bind_value(self.form, 'abs_path').classes('mono')
                self.abs_input.on('blur', self.autosave.flush)
                PropertySheet.name_control(control=self.abs_input, title=say('Path of ABS'))

    def _pick_start_page(self, kind: str):
        """
        Take what a new window opens and save it.
        """
        self.form.start_page = StartPageKind(kind)
        self.autosave.flush()

    def _show_start_page(self):
        """
        Show what a new window opens, with the field for own addresses.
        """
        kind: StartPageKind = self.form.start_page
        self.shown_start_page = kind
        self.start_segments.press(kind)
        self.start_hint.set_text(
            Formatter.sentences([
                say(START_PAGE_HINT_BY_KIND[kind]),
                say(START_PAGE_ORDER_HINT),
            ]),
        )
        self.start_urls_input.set_visibility(kind is StartPageKind.ADDRESSES)

    def _add_start_page_row(self):
        """
        Add the choice of what a new window opens.
        """
        with PropertySheet.add_row(say('New window')):
            self.start_segments.render(self.form.start_page)
            self.start_urls_input = ui.textarea(placeholder='https://example.com')
            self.start_urls_input.bind_value(self.form, 'start_urls')
            self.start_urls_input.props('autogrow rows=1').on('blur', self.autosave.flush)
            PropertySheet.name_control(
                control=self.start_urls_input,
                title=say('Pages of a new window'),
            )
            self.start_hint = ui.label().classes('hint')

    async def _check_version(self):
        """
        Ask PyPI for a new version of the app now.
        """
        try:
            await self.state.check_version()

        except (aiohttp.ClientError, TimeoutError) as error:
            Toast.error(
                say('PyPI does not answer: {reason}.', reason=type(error).__name__),
            )
            return

        version: str | None = self.state.latest_version
        if version:
            Toast.show(
                say(
                    '{version} is out: press “Update to {version}” in the menu on the left.',
                    version=version,
                ),
            )
            return

        Toast.show(say('{version} is the newest version.', version=__version__))

    def _add_behaviour_section(self):
        """
        Add the switches of the app.
        """
        with PropertySheet.add_section(say('Behaviour')):
            self._add_start_page_row()
            tabs_switch: ui.switch = ui.switch(say('Reopen the tabs of the last session'))
            tabs_switch.bind_value(self.form, 'restore_tabs').props('dense')
            own_ip_switch: ui.switch = ui.switch(say(NEVER_OWN_IP_TITLE))
            own_ip_switch.bind_value(self.form, 'never_own_ip')
            own_ip_switch.props('dense data-part=own-ip')
            ui.label(say(NEVER_OWN_IP_HINT)).classes('hint')
            with ui.element('div').classes('sheet-line'):
                updates_switch: ui.switch = ui.switch(
                    say('Check for updates and download new builds of ABS'),
                )
                updates_switch.bind_value(self.form, 'check_updates').props('dense')
                Buttons.link(say('Check now'), on_click=self._check_version)

    def _add_api_section(self):
        """
        Add how to drive profiles from code.
        """
        access_text: str = API_LOCAL_TEXT
        token_header: str = ''
        if self.api_token:
            access_text = API_TOKEN_TEXT
            token_header = ' -H "X-Token: $ANTIDETECT_TOKEN"'
        address: str = f'localhost:{self.api_port}'
        with PropertySheet.add_section(title=say('Scripts and API'), part='api'):
            ui.label(say(access_text, port=self.api_port))
            ui.label(
                say(
                    'For a ready script pick Connect a script… in the menu of a profile.',
                ),
            )
            CodeBlock.add(
                f'curl -X POST{token_header} {address}/api/profiles/<name>/start\n'
                '# then connect Playwright to the running profile through this port\n'
                f"browser = await chromium.connect_over_cdp('ws://{address}/cdp/<name>')",
                language='python',
            )
            ui.label(say('Or run profiles from Python without this app.'))
            CodeBlock.add(
                'from antidetect import AsyncAntidetect\n\n'
                "async with AsyncAntidetect(profile='work') as context:\n"
                '    page = await context.new_page()',
                language='python',
            )
            with ui.element('div').classes('sheet-line links'):
                ui.link(say('API guide'), API_GUIDE_URL, new_tab=True)
                ui.link(say('OpenAPI document'), '/api/openapi.json', new_tab=True)

    def _add_folders_section(self):
        """
        Add where the data lives.
        """
        folders: list[tuple[str, Path, str]] = [
            (say('Data'), self.store.data_path, ''),
            (
                say('Extensions'),
                self.store.extensions_path,
                say(EXTENSIONS_FOLDER_HINT),
            ),
        ]
        with PropertySheet.add_section(title=say('Folders'), part='folders'):
            for title, path, hint in folders:
                with PropertySheet.add_row(title):
                    with ui.element('div').classes('sheet-line value-line'):
                        ui.label(str(path)).classes('mono path')
                        if self.state.is_local:
                            Buttons.link(
                                say('Open'),
                                on_click=partial(
                                    FolderOpener.open_folder,
                                    path,
                                ),
                            )
                    if hint:
                        ui.label(hint).classes('hint')

    def _add_developer_section(self):
        """
        Add what a person without scripts does not need, collapsed.
        """
        self.developer_expansion = ui.expansion(say('For developers'))
        self.developer_expansion.classes('settings-section').props(
            'dense expand-icon=sym_o_expand_more header-class=section-title',
        )
        with self.developer_expansion:
            self._add_api_section()
            self.agent_settings.render()
            self._add_folders_section()
            self._add_paths_section()

    def _add_about_section(self):
        """
        Add the version and the command that updates the app.
        """
        with PropertySheet.add_section(say('About')):
            ui.label(
                say(
                    'Version {version}. Update it with this command.',
                    version=__version__,
                ),
            )
            CodeBlock.add(self.state.installation.update_command, language='bash')
            with ui.element('div').classes('sheet-line'):
                Buttons.link(
                    say(CHANGELOG_BUTTON_TITLE),
                    on_click=self.changelog_dialog.show,
                )

    def render(self):
        """
        Add the page to the current container.
        """
        self._load(
            set(Settings.model_fields) & set(SettingsForm.__dataclass_fields__),
        )
        self.autosave.accept()
        self.state.autosaves.append(self.autosave)
        ui.context.client.on_delete(
            lambda: self.state.forget_form(self.autosave),
        )
        with PageParts.add_header(say('Settings')):
            with ui.element('div').classes('sheet-line hint'):
                self.save_status.render()
        with ui.element('div').classes('page-body'), ui.element('div').classes('settings'):
            self._add_look_section()
            with PropertySheet.add_section(title=say('Browser of new profiles'), part='browsers'):
                self.browsers_box = ui.element('div').classes('w-full')
            self._add_behaviour_section()
            with PropertySheet.add_section(say('AI automation')):
                self.ai_settings.render()
                self.webhook_field.render()
            with ui.element('div').classes('settings-section'):
                self.config_section.render()
            self._add_developer_section()
            self._add_about_section()
        self._refresh()
        ui.timer(0.25, self._refresh)


class LogsPage:
    """
    Recent log lines of the app.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state
        self.log_view: ui.log | None = None
        self.empty_label: ui.label | None = None
        self.old_logs_bar: ui.element | None = None
        self.shown_count: int = 0

    def _delete_old_logs(self):
        """
        Delete the logs of versions before 3.0.2.
        """
        try:
            for path in self.state.list_old_logs():
                path.unlink(missing_ok=True)

        except OSError as error:
            Toast.error(
                say(
                    'The old logs are not deleted: {reason}',
                    reason=Formatter.save_error(error),
                ),
            )
            return

        self.old_logs_bar.set_visibility(False)
        Toast.show(say('Old logs deleted.'))

    def ask_delete(self):
        """
        Ask before deleting the old logs.
        """
        ConfirmDialog.show(
            title=say('Delete the old logs?'),
            text=say(OLD_LOGS_CONFIRM_TEXT),
            button_title=say('Delete'),
            on_confirm=self._delete_old_logs,
        )

    def _pull_lines(self):
        """
        Show the lines logged since the last pull.
        """
        new_count: int = self.state.log_count - self.shown_count
        self.log_view.set_visibility(bool(self.state.log_count))
        self.empty_label.set_visibility(not self.state.log_count)
        if not new_count:
            return

        for line in self.state.log_lines[-new_count:]:
            self.log_view.push(line)
        self.shown_count = self.state.log_count

    def render(self):
        """
        Add the page to the current container.
        """
        PageParts.add_header(say('Logs'))
        with ui.element('div').classes('notice-bar') as self.old_logs_bar:
            ui.label(say(OLD_LOGS_TEXT))
            Buttons.link(say(DELETE_LOGS_TITLE), on_click=self.ask_delete)
        self.old_logs_bar.set_visibility(bool(self.state.list_old_logs()))
        self.empty_label = ui.label(say('Nothing logged yet.')).classes('muted page-text')
        self.log_view = ui.log(max_lines=LOG_LINES_LIMIT).classes('mono')
        self._pull_lines()
        ui.timer(1.0, self._pull_lines)
