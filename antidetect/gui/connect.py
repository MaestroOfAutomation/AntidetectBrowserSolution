from nicegui import ui

from antidetect.browser import ChromeSetup
from antidetect.gui.constants import (
    API_GUIDE_URL,
    CONNECT_HIDDEN_TEXT,
    CONNECT_START_TEXT,
    CONNECT_STOP_TEXT,
    CONNECT_TOKEN_TEXT,
    EXAMPLE_BY_CLIENT,
    EXAMPLE_HEADLESS_TEXTS,
    EXAMPLE_HOST,
    EXAMPLE_PROFILE,
    EXAMPLES_URL,
    NO_WINDOW_TEXT,
)
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Buttons, CodeBlock, Segments
from antidetect.launcher import BrowserSession
from antidetect.structures import Profile


class ConnectDialog:
    """
    Script that starts a profile and drives it, for each client.
    """

    def __init__(self, state: GuiState, has_token: bool):
        self.state: GuiState = state
        self.has_token: bool = has_token
        self.client: str = next(iter(EXAMPLE_BY_CLIENT))
        self.is_headless: bool = False
        self.host: str = ''
        self.profile_id: str = ''
        self.code_box: ui.element | None = None
        self.address_notes: ui.element | None = None

    def _generate_code(self) -> str:
        """
        Generate the script of the picked client for the profile.
        """
        code: str = EXAMPLE_BY_CLIENT[self.client].code
        if not self.is_headless:
            for headless_text in EXAMPLE_HEADLESS_TEXTS:
                code = code.replace(headless_text, '')

        return code.replace(EXAMPLE_HOST, self.host).replace(
            EXAMPLE_PROFILE,
            self.profile_id,
        )

    def _show_code(self):
        """
        Show the script, and the notes about its address when it connects to the browser.
        """
        code: str = self._generate_code()
        self.code_box.clear()
        with self.code_box:
            CodeBlock.add(
                code,
                language=EXAMPLE_BY_CLIENT[self.client].language,
            )
        self.address_notes.set_visibility('/cdp/' in code)

    def _pick_client(self, client: str):
        """
        Show the script of another client.
        """
        self.client = client
        self._show_code()

    def _add_headless_switch(self, profile: Profile):
        """
        Add the start without a window for a browser that hides it from sites.
        """
        setup: ChromeSetup = ChromeSetup(self.state.manager.store.settings)
        if not setup.is_headless_hidden(profile):
            return

        headless_switch: ui.switch = ui.switch('Start without a window')
        headless_switch.bind_value(self, 'is_headless').props('dense')
        headless_switch.on_value_change(self._show_code)
        if setup.determine_headless_screen(profile):
            ui.label(NO_WINDOW_TEXT).classes('hint')

    def show(self, profile_id: str):
        """
        Show the script for a profile.
        """
        profile: Profile = self.state.manager.store.get_profile(profile_id)
        session: BrowserSession | None = self.state.manager.get_session(
            profile_id,
        )
        self.profile_id = profile_id
        self.host = ui.context.client.request.headers['host']
        self.is_headless = False
        with ui.dialog() as dialog, ui.card().props('flat').classes('dialog connect'):
            ui.label(f'Connect a script to {profile.name}').classes('dialog-title')
            Segments(
                titles={client: client for client in EXAMPLE_BY_CLIENT},
                on_pick=self._pick_client,
                label='Client',
            ).render(self.client)
            self.code_box = ui.element('div').classes('w-full')
            self._add_headless_switch(profile)
            if self.has_token:
                ui.label(CONNECT_TOKEN_TEXT)
            with ui.element('div').classes('sheet') as self.address_notes:
                is_closed: bool = not session or bool(session.cdp_url)
                ui.label(CONNECT_START_TEXT if is_closed else CONNECT_STOP_TEXT)
                ui.label(CONNECT_HIDDEN_TEXT).classes('hint')
            with ui.element('div').classes('dialog-buttons'):
                with ui.element('div').classes('sheet-line toggles'):
                    ui.link('API guide', API_GUIDE_URL, new_tab=True)
                    ui.link('More examples', EXAMPLES_URL, new_tab=True)
                ui.element('div').classes('space')
                Buttons.primary('Close', on_click=dialog.close)
        self._show_code()
        dialog.open()
