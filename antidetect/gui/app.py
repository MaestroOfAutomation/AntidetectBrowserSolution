import socket
import webbrowser
from pathlib import Path

from loguru import logger
from nicegui import app, ui

from antidetect import __version__
from antidetect.constants import APP_TITLE, LOCAL_HOSTS
from antidetect.gui.api import LocalApi
from antidetect.gui.constants import (
    COMMUNITY_URL,
    GLOBAL_CSS,
    HEADER_STYLE,
    NATIVE_WINDOW_SIZE,
    PRIMARY_COLOR,
    REPOSITORY_URL,
    SHORTCUTS_SCRIPT,
)
from antidetect.gui.profiles import ProfilesPage
from antidetect.gui.proxies import ProxiesPage
from antidetect.gui.settings import LogsPage, SettingsPage
from antidetect.gui.state import GuiState
from antidetect.manager import ProfileManager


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

    def render(self):
        """
        Add the whole layout to the page.
        """
        ui.colors(primary=PRIMARY_COLOR)
        ui.page_title(APP_TITLE)
        self._add_header()
        self._add_navigation()
        self._add_pages()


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
        ui.add_css(GLOBAL_CSS, shared=True)
        ui.add_body_html(SHORTCUTS_SCRIPT, shared=True)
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
