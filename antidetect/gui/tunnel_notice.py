from collections.abc import Awaitable, Callable

from nicegui import ui

from antidetect.constants import ENGINE_UNSUPPORTED_TEXT
from antidetect.gui.constants import (
    TUNNEL_NEEDED_TEXT,
    TUNNEL_SOURCE_TEXT,
    TUNNEL_SOURCE_URL,
)
from antidetect.gui.language import say
from antidetect.gui.state import GuiState
from antidetect.gui.tunnel_setup import TunnelSetup
from antidetect.gui.widgets import Buttons


class TunnelNotice:
    """
    Offer to download the program for the links of VPN servers, with the progress in its place.
    """

    def __init__(
        self,
        state: GuiState,
        is_needed: Callable[[], bool],
        on_done: Callable[[], Awaitable[None]],
    ):
        self.setup: TunnelSetup = state.tunnel
        self.is_needed: Callable[[], bool] = is_needed
        self.on_done: Callable[[], Awaitable[None]] = on_done
        self.box: ui.element | None = None
        self.offer_line: ui.element | None = None
        self.progress_box: ui.element | None = None
        self.bar: ui.linear_progress | None = None
        self.progress_label: ui.label | None = None
        self.error_label: ui.label | None = None

    async def _install(self):
        """
        Download the program and go on with the links that waited for it.
        """
        if await self.setup.install():
            await self.on_done()

    def refresh(self):
        """
        Show the offer, the running download or nothing.
        """
        is_shown: bool = self.is_needed()
        self.box.set_visibility(is_shown)
        if not is_shown or not self.setup.is_supported:
            return

        is_running: bool = bool(self.setup.download)
        self.offer_line.set_visibility(not is_running)
        self.progress_box.set_visibility(is_running)
        self.error_label.set_text(self.setup.error)
        has_failed: bool = bool(self.setup.error) and not is_running
        self.error_label.set_visibility(has_failed)
        if is_running:
            self.progress_label.set_text(self.setup.generate_progress_text())
            size_bytes: int = self.setup.engine.file.size_bytes
            self.bar.set_value(self.setup.progress.done_bytes / size_bytes)

    def _add_download(self):
        """
        Add the button with the size and the progress that takes its place.
        """
        with ui.element('div').classes('tunnel-offer') as self.offer_line:
            with ui.element('div'):
                ui.label(say(TUNNEL_NEEDED_TEXT))
                with ui.element('div').classes('hint'):
                    ui.label(say(TUNNEL_SOURCE_TEXT)).classes('inline')
                    ui.link(
                        say('About Mihomo'),
                        TUNNEL_SOURCE_URL,
                        new_tab=True,
                    )
            Buttons.default(
                say('Download, {megabytes} MB', megabytes=self.setup.megabytes),
                on_click=self._install,
            )
        with ui.element('div').classes('download') as self.progress_box:
            self.bar = ui.linear_progress(show_value=False, size='4px')
            with ui.element('div').classes('sheet-line'):
                self.progress_label = ui.label().classes('hint').props('role=status')
                Buttons.link(say('Stop'), on_click=self.setup.stop)
        self.error_label = ui.label().classes('hint bad')

    def render(self):
        """
        Add the notice to the current container.
        """
        with ui.element('div').classes('notice-bar') as self.box:
            if self.setup.is_supported:
                self._add_download()
            else:
                ui.label(say(ENGINE_UNSUPPORTED_TEXT)).classes('bad')
        self.refresh()
        ui.timer(0.5, self.refresh)
