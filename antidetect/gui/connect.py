from collections.abc import Awaitable, Callable
from functools import partial

from nicegui import ui

from antidetect.browser import ChromeSetup
from antidetect.gui.constants import (
    API_GUIDE_URL,
    CDP_ADDRESS,
    CDP_ADDRESS_HINT,
    CONNECT_STOP_TEXT,
    CONNECT_TOKEN_TEXT,
    EXAMPLE_BY_CLIENT,
    EXAMPLE_HEADLESS_TEXTS,
    EXAMPLE_HOST,
    EXAMPLE_PROFILE,
    EXAMPLES_URL,
    NO_WINDOW_TEXT,
)
from antidetect.gui.language import say
from antidetect.gui.launch import ProfileStarter
from antidetect.gui.state import GuiState
from antidetect.gui.structures import ScriptExample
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
        self.address_label: ui.label | None = None
        self.copy_button: ui.button | None = None
        self.stop_line: ui.element | None = None
        self.code_box: ui.element | None = None

    def _fill_example(self, example: str) -> str:
        """
        Put the address of the app and the profile into an example.
        """
        if not self.is_headless:
            for headless_text in EXAMPLE_HEADLESS_TEXTS:
                example = example.replace(headless_text, '')

        return example.replace(EXAMPLE_HOST, self.host).replace(
            EXAMPLE_PROFILE,
            self.profile_id,
        )

    def _show_code(self):
        """
        Show the CDP address and the script of the picked client.
        """
        address: str = self._fill_example(CDP_ADDRESS)
        self.address_label.set_text(address)
        self.copy_button.props['data-copy'] = address
        self.copy_button.update()
        example: ScriptExample = EXAMPLE_BY_CLIENT[self.client]
        self.code_box.clear()
        with self.code_box:
            CodeBlock.add(
                self._fill_example(example.code),
                language=example.language,
            )

    def _pick_client(self, client: str):
        """
        Show the script of another client.
        """
        self.client = client
        self._show_code()

    def _show_stop(self):
        """
        Show that no script can connect while the profile is open without a CDP port.
        """
        session: BrowserSession | None = self.state.manager.get_session(
            self.profile_id,
        )
        self.stop_line.set_visibility(bool(session and not session.cdp_url))

    def _add_address(self, profile_id: str):
        """
        Add the CDP address with a button that copies it.
        """
        with ui.element('div').classes('copy-line'):
            ui.label(say('CDP address')).classes('muted')
            self.address_label = ui.label().classes('mono path grow')
            self.copy_button = Buttons.icon(
                icon='content_copy',
                label=say('Copy the CDP address'),
            )
            self.copy_button.props['data-copy-note'] = say('Copied the CDP address')
        ui.label(say(CDP_ADDRESS_HINT)).classes('hint')
        with ui.element('div').classes('sheet-line') as self.stop_line:
            ui.label(say(CONNECT_STOP_TEXT)).classes('hint warn')
            stop: Callable[[], Awaitable[None]] = partial(
                ProfileStarter(self.state).stop,
                profile_id,
            )
            Buttons.link(say('Stop it'), on_click=stop)
        self._show_stop()
        ui.timer(0.5, self._show_stop)

    def _add_headless_switch(self, profile: Profile):
        """
        Add the start without a window for a browser that hides it from sites.
        """
        setup: ChromeSetup = ChromeSetup(self.state.manager.store.settings)
        if not setup.is_headless_hidden(profile):
            return

        headless_switch: ui.switch = ui.switch(say('Start without a window'))
        headless_switch.bind_value(self, 'is_headless').props('dense')
        headless_switch.on_value_change(self._show_code)
        if setup.determine_headless_screen(profile):
            ui.label(say(NO_WINDOW_TEXT)).classes('hint')

    def show(self, profile_id: str):
        """
        Show the script for a profile.
        """
        profile: Profile = self.state.manager.store.get_profile(profile_id)
        self.profile_id = profile_id
        self.host = ui.context.client.request.headers['host']
        self.is_headless = False
        with ui.dialog() as dialog, ui.card().props('flat').classes('dialog connect'):
            ui.label(say('Connect a script to {name}', name=profile.name)).classes(
                'dialog-title',
            )
            with ui.element('div').classes('sheet'):
                self._add_address(profile_id)
            Segments(
                titles={client: client for client in EXAMPLE_BY_CLIENT},
                on_pick=self._pick_client,
                label=say('Client'),
            ).render(self.client)
            self.code_box = ui.element('div').classes('w-full')
            self._add_headless_switch(profile)
            if self.has_token:
                ui.label(say(CONNECT_TOKEN_TEXT))
            with ui.element('div').classes('dialog-buttons'):
                with ui.element('div').classes('sheet-line toggles'):
                    ui.link(say('API guide'), API_GUIDE_URL, new_tab=True)
                    ui.link(say('More examples'), EXAMPLES_URL, new_tab=True)
                ui.element('div').classes('space')
                Buttons.primary(say('Close'), on_click=dialog.close)
        dialog.on('hide', dialog.delete)
        self._show_code()
        dialog.open()
