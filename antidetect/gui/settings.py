import os
import subprocess
import sys
from pathlib import Path

from nicegui import ui
from nicegui.events import ValueChangeEventArguments

from antidetect import __version__
from antidetect.browser import BrowserUnavailableError, ChromeSetup
from antidetect.gui.abs_card import AbsCard
from antidetect.gui.browser_picker import BrowserPicker
from antidetect.gui.constants import (
    ABS_MISSING_PATH_HINT,
    ABS_PATH_HINT,
    API_GUIDE_URL,
    BROWSER_HINT_BY_KIND,
    BROWSER_MISSING_HINT_BY_KIND,
    BROWSER_TITLE_BY_KIND,
    CHROME_MISSING_PATH_HINT,
    CHROME_PATH_HINT,
    FOLDER_OPENER_BY_PLATFORM,
    LOG_LINES_LIMIT,
    RELEASES_URL,
)
from antidetect.gui.state import GuiState
from antidetect.store import Store
from antidetect.structures import BrowserKind, Settings


class SettingsPage:
    """
    Browsers, defaults, the local API and the data folder.
    """

    def __init__(
        self,
        state: GuiState,
        api_port: int,
        api_token: str | None,
        is_local: bool,
    ):
        self.state: GuiState = state
        self.store: Store = state.manager.store
        self.api_port: int = api_port
        self.api_token: str | None = api_token
        self.is_local: bool = is_local
        self.settings: Settings = self.store.settings.model_copy()
        self.auto_chrome_path: str | None = None
        self.auto_abs_path: str | None = None
        self.chrome_input: ui.input | None = None
        self.abs_input: ui.input | None = None
        self.browsers_box: ui.column | None = None
        self.download_button: ui.button | None = None
        self.browser_picker: BrowserPicker | None = None

    def _show_browsers(self):
        """
        Show which browsers are ready.
        """
        self.browsers_box.clear()
        setup: ChromeSetup = ChromeSetup(self.store.settings)
        with self.browsers_box:
            for kind in BrowserKind:
                missing: str | None = setup.check_browser(kind)
                with ui.row().classes('items-center no-wrap'):
                    if missing:
                        ui.icon('cancel').classes('text-grey-5')
                    else:
                        ui.icon('check_circle').classes('text-positive')
                    with ui.column().classes('gap-0'):
                        ui.label(BROWSER_TITLE_BY_KIND[kind]).classes('text-weight-medium')
                        hint: str = BROWSER_HINT_BY_KIND[kind]
                        if missing:
                            hint = BROWSER_MISSING_HINT_BY_KIND[kind]
                        ui.label(hint).classes('text-caption text-grey-7')
        self.download_button.set_visibility(not setup.is_chromium_ready())

    def _fill_auto_paths(self):
        """
        Put the browsers found on this computer into the path fields that the user did not change.
        """
        setup: ChromeSetup = ChromeSetup(Settings())
        chrome_path: str | None = setup.find_chrome_path()
        abs_path: str | None = setup.find_abs_path()
        if self.settings.chrome_path in (None, '', self.auto_chrome_path):
            self.settings.chrome_path = chrome_path
        if self.settings.abs_path in (None, '', self.auto_abs_path):
            self.settings.abs_path = abs_path
        self.auto_chrome_path = chrome_path
        self.auto_abs_path = abs_path

    def _show_path_hints(self):
        """
        Say under each path field whether its browser was found on this computer.
        """
        chrome_hint: str = CHROME_PATH_HINT if self.auto_chrome_path else CHROME_MISSING_PATH_HINT
        abs_hint: str = ABS_PATH_HINT if self.auto_abs_path else ABS_MISSING_PATH_HINT
        self.chrome_input.props(f'hint="{chrome_hint}"')
        self.abs_input.props(f'hint="{abs_hint}"')

    def _show_downloaded(self):
        """
        Show the browser states, the paths and the browser of new profiles again after a download.
        """
        self._fill_auto_paths()
        self._show_path_hints()
        self._show_browsers()
        self.browser_picker.refresh()

    async def _download_chromium(self):
        """
        Download Chromium of patchright and redraw the browser states.
        """
        self.download_button.disable()
        self.download_button.props('loading')
        try:
            await self.state.install_chromium()

        except (BrowserUnavailableError, OSError) as error:
            ui.notify(str(error), type='negative', multi_line=True)

        else:
            ui.notify('Chromium downloaded', type='positive')
        self.download_button.props(remove='loading')
        self.download_button.enable()
        self._show_downloaded()

    def _save(self):
        """
        Save the fields of this page over the current settings and redraw the browser states.
        """
        chrome_path: str | None = (self.settings.chrome_path or '').strip() or None
        abs_path: str | None = (self.settings.abs_path or '').strip() or None
        # A path that is the found one stays unset: Chrome and abs are found again on each start.
        changes: dict = {
            'chrome_path': None if chrome_path == self.auto_chrome_path else chrome_path,
            'abs_path': None if abs_path == self.auto_abs_path else abs_path,
            'default_browser': self.settings.default_browser,
            'restore_tabs': self.settings.restore_tabs,
        }
        self.store.save_settings(self.store.settings.model_copy(update=changes))
        self._fill_auto_paths()
        self._show_path_hints()
        self._show_browsers()
        ui.notify('Settings saved', type='positive')

    def _add_browsers_card(self):
        """
        Add the browser paths and their states.
        """
        self._fill_auto_paths()
        with ui.card().classes('w-full q-pa-lg'):
            ui.label('Browsers').classes('section-title')
            self.browsers_box = ui.column().classes('gap-2')
            self.download_button = ui.button(
                'Download Chromium',
                icon='download',
                on_click=self._download_chromium,
            ).props('outline no-caps')
            self._show_browsers()
            self.chrome_input = ui.input('Google Chrome binary')
            self.chrome_input.bind_value(self.settings, 'chrome_path')
            self.chrome_input.props('outlined clearable').classes('w-full')
            self.abs_input = ui.input('Own build of abs')
            self.abs_input.bind_value(self.settings, 'abs_path')
            self.abs_input.props('outlined clearable').classes('w-full')
            self._show_path_hints()
            self.browser_picker = BrowserPicker(
                state=self.state,
                label='Browser of new profiles',
                on_downloaded=self._show_browsers,
            )
            self.browser_picker.render(model=self.settings, attribute='default_browser')
            tabs_switch: ui.switch = ui.switch('Reopen the tabs a profile had when it closed')
            tabs_switch.bind_value(self.settings, 'restore_tabs')
            with ui.row().classes('w-full justify-end'):
                ui.button('Save', icon='check', on_click=self._save).props('unelevated no-caps')

    def _add_api_card(self):
        """
        Add how to drive profiles from code.
        """
        token_note: str = 'open to this computer only'
        if self.api_token:
            token_note = 'X-Token header required'
        with ui.card().classes('w-full q-pa-lg'):
            ui.label('Automation').classes('section-title')
            ui.label(f'Local API on this port, {token_note}.').classes('text-body2')
            token_header: str = ' -H "X-Token: $ANTIDETECT_TOKEN"' if self.api_token else ''
            ui.code(
                f'curl -X POST{token_header} localhost:{self.api_port}/api/profiles/<name>/start\n'
                '# then connect Playwright to the running profile through this port\n'
                f"browser = await chromium.connect_over_cdp('ws://localhost:{self.api_port}/cdp/<name>')",
                language='python',
            ).classes('w-full')
            ui.label('Or run profiles from Python without the GUI:').classes('text-body2')
            ui.code(
                'from antidetect import AsyncAntidetect\n\n'
                "async with AsyncAntidetect(profile='work') as context:\n"
                '    page = await context.new_page()',
                language='python',
            ).classes('w-full')
            with ui.row().classes('items-center gap-4'):
                ui.link('API guide', API_GUIDE_URL, new_tab=True)
                ui.link('OpenAPI document', '/api/openapi.json', new_tab=True)

    @staticmethod
    def _open_folder(path: Path):
        """
        Open a folder in the file manager of this computer.
        """
        path.mkdir(parents=True, exist_ok=True)
        try:
            if sys.platform == 'win32':
                os.startfile(path)
            else:
                opener: str = FOLDER_OPENER_BY_PLATFORM.get(sys.platform, 'xdg-open')
                subprocess.Popen([opener, str(path)])

        except OSError as error:
            ui.notify(f'Cannot open the folder: {error}', type='warning')

    def _add_folder_row(self, title: str, path: Path):
        """
        Add a folder with its path and a button that opens it.
        """
        with ui.row().classes('w-full items-center no-wrap'):
            with ui.column().classes('gap-0 col'):
                ui.label(title).classes('text-body2')
                ui.label(str(path)).classes('text-mono text-grey-7 ellipsis')
            if self.is_local:
                ui.button(
                    'Open',
                    icon='folder_open',
                    on_click=lambda: self._open_folder(path),
                ).props('flat dense no-caps')

    def _add_data_card(self):
        """
        Add where the data lives.
        """
        with ui.card().classes('w-full q-pa-lg'):
            ui.label('Data').classes('section-title')
            self._add_folder_row(
                title='Profiles, proxies and settings',
                path=self.store.data_path,
            )
            self._add_folder_row(
                title='Unpacked extensions, loaded by every profile',
                path=self.store.extensions_path,
            )
            ui.label(
                'Version 1.x profiles found here are converted on start, '
                'the 1.x files stay untouched.',
            ).classes('text-caption text-grey-7')

    def _save_check_updates(self, event: ValueChangeEventArguments):
        """
        Save the switch of the daily update check.
        """
        settings: Settings = self.store.settings.model_copy(update={'check_updates': event.value})
        self.store.save_settings(settings)
        ui.notify('Settings saved', type='positive')

    def _add_updates_card(self):
        """
        Add the version, the command that updates the app and the switch of the update check.
        """
        with ui.card().classes('w-full q-pa-lg'):
            ui.label('Updates').classes('section-title')
            ui.label(f'Version {__version__}. Update it with:').classes('text-body2')
            ui.code(self.state.installation.update_command, language='bash').classes('w-full')
            ui.switch(
                'Check for updates once a day and download new builds of abs',
                value=self.store.settings.check_updates,
                on_change=self._save_check_updates,
            )
            ui.link('All versions and their changes', RELEASES_URL, new_tab=True)

    def render(self):
        """
        Add the page to the current container.
        """
        ui.label('Settings').classes('page-title q-mb-sm')
        with ui.column().classes('w-full gap-4').style('max-width: 860px'):
            self._add_browsers_card()
            AbsCard(
                state=self.state,
                open_folder=self._open_folder if self.is_local else None,
                on_changed=self._show_downloaded,
            ).render()
            self._add_api_card()
            self._add_data_card()
            self._add_updates_card()


class LogsPage:
    """
    Recent log lines of the app.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state
        self.log_view: ui.log | None = None
        self.shown_count: int = 0

    def _pull_lines(self):
        """
        Show the lines logged since the last pull.
        """
        new_count: int = self.state.log_count - self.shown_count
        if not new_count:
            return

        for line in self.state.log_lines[-new_count:]:
            self.log_view.push(line)
        self.shown_count = self.state.log_count

    def render(self):
        """
        Add the page to the current container.
        """
        ui.label('Logs').classes('page-title q-mb-sm')
        self.log_view = ui.log(max_lines=LOG_LINES_LIMIT).classes('w-full text-mono')
        self.log_view.style('height: 70vh')
        self._pull_lines()
        ui.timer(1.0, self._pull_lines)
