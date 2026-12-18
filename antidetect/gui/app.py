import asyncio
import os
import socket
import webbrowser
from pathlib import Path

import aiohttp
from loguru import logger
from nicegui import app, ui
from nicegui.events import GenericEventArguments

from antidetect import __version__
from antidetect.abs_install import AbsInstallError
from antidetect.constants import APP_TITLE, LOCAL_HOSTS, UPDATED_TO_ENV
from antidetect.gui.api import LocalApi
from antidetect.gui.constants import (
    COMMUNITY_URL,
    COPY_SCRIPT,
    GLOBAL_CSS,
    HEADER_STYLE,
    NATIVE_WINDOW_SIZE,
    PRIMARY_COLOR,
    RELEASES_URL,
    REPOSITORY_URL,
    SHORTCUTS_SCRIPT,
)
from antidetect.gui.profiles import ProfilesPage
from antidetect.gui.proxies import ProxiesPage
from antidetect.gui.settings import LogsPage, SettingsPage
from antidetect.gui.state import GuiState
from antidetect.manager import ProfileManager
from antidetect.structures import AbsBuild, AbsRelease


class GuiShell:
    """
    Layout of one open GUI tab with the header, the navigation and the pages.
    """

    def __init__(
        self,
        state: GuiState,
        api_port: int,
        api_token: str | None,
        can_quit: bool,
    ):
        self.state: GuiState = state
        self.api_port: int = api_port
        self.api_token: str | None = api_token
        self.can_quit: bool = can_quit
        self.tabs: ui.tabs | None = None

    @staticmethod
    def _confirm_quit():
        """
        Ask before the app stops every profile and quits.
        """
        with ui.dialog() as dialog, ui.card():
            ui.label('Quit AntidetectBrowserSolution?').classes('text-h6')
            ui.label('Every running profile closes.').classes('text-body2')
            with ui.row().classes('w-full justify-end'):
                ui.button('Cancel', on_click=dialog.close).props('flat no-caps')
                ui.button(
                    'Quit',
                    icon='power_settings_new',
                    on_click=app.shutdown,
                ).props('unelevated no-caps color=negative')
        dialog.open()

    @staticmethod
    def _generate_update_title(version: str | None) -> str:
        """
        Generate the text of the header button about a new version: '2.2.0' -> 'Update to 2.2.0'.
        """
        return f'Update to {version}'

    @staticmethod
    def _generate_abs_update_title(is_installing: bool) -> str:
        """
        Generate the text of the header button about a new build of abs.
        """
        return 'Downloading abs' if is_installing else 'Update abs'

    def _update_and_restart(self, update_argv: list[str]):
        """
        Quit the app so that the updater installs the new version and starts the app again.
        """
        try:
            self.state.installation.start_update(
                update_argv=update_argv,
                version=self.state.latest_version,
                log_path=self.state.update_log_path,
            )

        except OSError as error:
            ui.notify(f'The update did not start: {error}', type='negative')
            return

        ui.notify('Updating: the app opens again by itself', type='ongoing')
        ui.timer(1.0, app.shutdown, once=True)

    def _show_update(self):
        """
        Show the new version with its changes and the command that installs it.
        """
        version: str = self.state.latest_version
        update_argv: list[str] | None = self.state.installation.determine_update_argv()
        can_update: bool = self.can_quit and update_argv is not None
        has_running: bool = any(
            self.state.manager.is_running(profile.profile_id)
            for profile in self.state.manager.store.list_profiles()
        )
        with ui.dialog() as dialog, ui.card().classes('q-pa-lg').style('min-width: 420px'):
            ui.label(f'Version {version} is out').classes('text-h6')
            if can_update:
                ui.label(
                    f'You have {__version__}. The app quits, runs this command and opens again:',
                ).classes('text-body2')
            else:
                ui.label(f'You have {__version__}. Quit the app, then run:').classes('text-body2')
            ui.code(self.state.installation.update_command, language='bash').classes('w-full')
            if can_update and has_running:
                ui.label('Running profiles close.').classes('text-body2 text-warning')
            with ui.row().classes('w-full items-center'):
                ui.link("What's new", f'{RELEASES_URL}/tag/v{version}', new_tab=True)
                ui.space()
                ui.button('Close', on_click=dialog.close).props('flat no-caps')
                if can_update:
                    ui.button(
                        'Update and restart',
                        icon='restart_alt',
                        on_click=lambda: self._update_and_restart(update_argv),
                    ).props('unelevated no-caps')
        dialog.open()

    def _show_update_result(self):
        """
        Say once whether the update that restarted the app installed.
        """
        version: str = self.state.updated_to
        self.state.updated_to = None
        if self.state.installation.is_newer(version):
            ui.notify(
                f'Version {version} did not install, see {self.state.update_log_path}',
                type='negative',
                multi_line=True,
                close_button=True,
                timeout=0,
            )
            return

        ui.notify(f'Updated to {__version__}', type='positive')

    def _add_header(self):
        """
        Add the top bar with the name, the version and the theme switch.
        """
        dark: ui.dark_mode = ui.dark_mode(None)
        with ui.header().classes('items-center q-px-lg q-py-sm').style(HEADER_STYLE):
            ui.icon('fingerprint', size='28px').classes('text-white')
            ui.label(APP_TITLE).classes('text-subtitle1 text-weight-bold text-white')
            ui.badge(f'v{__version__}', color='grey-8').props('rounded')
            ui.space()
            update_button: ui.button = ui.button(icon='upgrade', on_click=self._show_update)
            update_button.props('flat no-caps color=white').tooltip('A new version is out')
            update_button.bind_text_from(
                self.state,
                'latest_version',
                backward=self._generate_update_title,
            )
            update_button.bind_visibility_from(self.state, 'latest_version', backward=bool)
            abs_button: ui.button = ui.button(
                'Update abs',
                icon='system_update_alt',
                on_click=lambda: self.tabs.set_value('settings'),
            )
            abs_button.props('flat no-caps color=white').tooltip('A new build of abs is out')
            abs_button.bind_text_from(
                self.state,
                'is_abs_installing',
                backward=self._generate_abs_update_title,
            )
            abs_button.bind_visibility_from(self.state, 'abs_update_version', backward=bool)
            ui.button(
                icon='contrast',
                on_click=lambda: dark.set_value(not dark.value),
            ).props('flat round color=white').tooltip('Light or dark')
            ui.button(
                icon='forum',
                on_click=lambda: ui.navigate.to(COMMUNITY_URL, new_tab=True),
            ).props('flat round color=white').tooltip('Community on Telegram')
            ui.button(
                icon='code',
                on_click=lambda: ui.navigate.to(REPOSITORY_URL, new_tab=True),
            ).props('flat round color=white').tooltip('Source code and docs')
            if self.can_quit:
                ui.button(
                    icon='power_settings_new',
                    on_click=self._confirm_quit,
                ).props('flat round color=white').tooltip('Quit')

    def _add_navigation(self):
        """
        Add the side navigation.
        """
        drawer: ui.left_drawer = ui.left_drawer(
            value=True,
            fixed=True,
            bordered=True,
        )
        drawer.props('width=210 breakpoint=760').classes('q-pa-sm')
        with drawer:
            self.tabs = ui.tabs().classes('w-full nav-tabs')
            self.tabs.props('vertical inline-label no-caps indicator-color=transparent')
            with self.tabs:
                ui.tab('profiles', label='Profiles', icon='badge')
                ui.tab('proxies', label='Proxies', icon='public')
                ui.tab('settings', label='Settings', icon='tune')
                ui.tab('logs', label='Logs', icon='receipt_long')

    def _add_pages(self):
        """
        Add the pages, one shown at a time.
        """
        panels: ui.tab_panels = ui.tab_panels(self.tabs, value='profiles', animated=False)
        with panels.classes('w-full bg-transparent'):
            with ui.tab_panel('profiles').classes('q-pa-lg'):
                ProfilesPage(self.state).render(
                    open_proxies=lambda: self.tabs.set_value('proxies'),
                )
            with ui.tab_panel('proxies').classes('q-pa-lg'):
                ProxiesPage(self.state).render()
            with ui.tab_panel('settings').classes('q-pa-lg'):
                SettingsPage(
                    state=self.state,
                    api_port=self.api_port,
                    api_token=self.api_token,
                    is_local=self.can_quit,
                ).render()
            with ui.tab_panel('logs').classes('q-pa-lg'):
                LogsPage(self.state).render()

    @staticmethod
    def _report_copy(event: GenericEventArguments):
        """
        Show whether the copy script of the page put the text on the clipboard.
        """
        if not event.args['ok']:
            ui.notify('Copy failed: select the text and press Ctrl+C', type='warning')
            return

        ui.notify(event.args['note'], type='info')

    def render(self):
        """
        Add the whole layout to the page.
        """
        ui.colors(primary=PRIMARY_COLOR)
        ui.page_title(APP_TITLE)
        ui.on('clipboard', self._report_copy)
        self._add_header()
        self._add_navigation()
        self._add_pages()
        if self.state.updated_to:
            self._show_update_result()


class GuiServer:
    """
    NiceGUI app with the local API on one port.
    """

    def __init__(self, manager: ProfileManager):
        self.manager: ProfileManager = manager
        self.state: GuiState = GuiState(manager)
        self.api_port: int = manager.store.settings.gui_port
        self.api_token: str | None = None
        self.can_quit: bool = False
        self.update_interval_s: float = 60 * 60 * 24  # 1 day

    def _render_index(self):
        """
        Render the GUI for a new browser tab.
        """
        GuiShell(
            state=self.state,
            api_port=self.api_port,
            api_token=self.api_token,
            can_quit=self.can_quit,
        ).render()

    async def _check_version(self):
        """
        Remember the version on PyPI when it is newer than the running one.
        """
        version: str = await self.state.installation.fetch_latest_version()
        if self.state.installation.is_newer(version):
            self.state.latest_version = version

    async def _update_abs(self):
        """
        Remember the newest release of abs and download it when it replaces a downloaded build.
        """
        release: AbsRelease | None = await self.state.abs_installation.fetch_latest_release()
        self.state.remember_abs_release(release)
        if not self.state.abs_update_version or self.state.is_abs_installing:
            return

        build: AbsBuild = await self.state.install_abs_release(release)
        logger.info('New build of abs installed', version=build.version)

    async def update_worker(self):
        """
        Ask PyPI and GitHub once a day for a new version of the app and download a new build of abs.
        """
        while True:
            if self.manager.store.settings.check_updates:
                try:
                    await self._check_version()

                except (aiohttp.ClientError, TimeoutError) as error:
                    logger.warning('Failed to check for a new version', error=str(error))

                try:
                    await self._update_abs()

                except (AbsInstallError, OSError) as error:
                    logger.warning('Failed to update abs', error=str(error))

            await asyncio.sleep(self.update_interval_s)

    def is_port_busy(self) -> bool:
        """
        Check if a program on this computer listens on the port of the GUI already.
        """
        with socket.socket() as probe:
            probe.settimeout(1.0)

            return probe.connect_ex(('127.0.0.1', self.api_port)) == 0

    def run(
        self,
        host: str,
        port: int | None,
        native: bool,
        show: bool,
        token: str | None,
    ):
        """
        Serve the GUI and the API until stopped.
        """
        self.api_token = token
        self.api_port = port or self.api_port
        self.can_quit = host in LOCAL_HOSTS
        # The tab that started the update reloads by itself once the app is back.
        self.state.updated_to = os.environ.pop(UPDATED_TO_ENV, None)
        show = show and not self.state.updated_to
        address: str = f'http://{host}:{self.api_port}'
        if self.is_port_busy():
            logger.error(
                'Port is busy: the app runs there already, or start it with --port',
                address=address,
            )
            if show or native:
                webbrowser.open(f'http://127.0.0.1:{self.api_port}')
            raise SystemExit(1)

        LocalApi(self.manager).register(app=app, token=token)
        app.on_shutdown(self.manager.stop_all)
        app.on_startup(self.update_worker)
        ui.add_css(GLOBAL_CSS, shared=True)
        ui.add_body_html(SHORTCUTS_SCRIPT, shared=True)
        ui.add_body_html(COPY_SCRIPT, shared=True)
        ui.page('/')(self._render_index)
        logger.info(
            'GUI started',
            address=address,
            data_path=str(self.manager.store.data_path),
        )
        ui.run(
            host=host,
            port=self.api_port,
            title=APP_TITLE,
            favicon=Path(__file__).with_name('favicon.svg'),
            native=native,
            window_size=NATIVE_WINDOW_SIZE if native else None,
            show=show,
            reload=False,
            dark=None,
            show_welcome_message=True,
        )
