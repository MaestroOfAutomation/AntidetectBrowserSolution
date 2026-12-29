import sys
from collections.abc import Callable
from typing import Protocol

from nicegui import ui

from antidetect.browser import ChromeSetup
from antidetect.constants import (
    APP_CONTROL_WARNING,
    BROWSER_SHORT_TITLE_BY_KIND,
)
from antidetect.gui.constants import (
    ABS_UNSUPPORTED_ERROR,
    ABS_UNSUPPORTED_HINT,
    BROWSER_TITLE_BY_KIND,
    CHROME_DOWNLOAD_URL,
    SYSTEM_TITLE_BY_PLATFORM,
)
from antidetect.gui.device import DeviceFields
from antidetect.gui.language import say, say_finished
from antidetect.gui.state import DOWNLOAD_ERRORS, GuiState
from antidetect.gui.widgets import Buttons, Segments
from antidetect.structures import AbsProgress, BrowserKind


class BrowserForm(Protocol):
    """
    Form of the editor or of the first run with a browser.
    """
    browser: BrowserKind


class BrowserDownload:
    """
    Button that downloads a missing browser and its progress in the same place.
    """

    def __init__(
        self,
        state: GuiState,
        browser: BrowserKind,
        on_done: Callable[[], None] | None = None,
    ):
        self.state: GuiState = state
        self.browser: BrowserKind = browser
        self.on_done: Callable[[], None] | None = on_done
        self.progress: AbsProgress = state.abs_installation.progress
        self.button: ui.button | None = None
        self.progress_box: ui.element | None = None
        self.bar: ui.linear_progress | None = None
        self.progress_label: ui.label | None = None
        self.error_label: ui.label | None = None

    @staticmethod
    def generate_size_text(size_bytes: int) -> str:
        """
        Generate a size in megabytes: 151234567 -> '151 MB'.
        """
        return say('{size} MB', size=f'{size_bytes / 1_000_000:.0f}')

    def _generate_button_title(self) -> str:
        """
        Generate the text of the button: 'Download, 151 MB'.
        """
        if self.browser is not BrowserKind.ABS or not self.state.abs_release:
            return say('Download')

        return say(
            'Download, {size}',
            size=self.generate_size_text(self.state.abs_release.size_bytes),
        )

    def refresh(self):
        """
        Show the button, or the progress of the running download.
        """
        is_running: bool = self.state.is_downloading(self.browser)
        self.button.set_visibility(not is_running)
        self.button.set_text(self._generate_button_title())
        self.progress_box.set_visibility(is_running)
        self.error_label.set_text(
            say_finished(self.state.download_error_by_browser.get(self.browser, '')),
        )
        if not is_running:
            return

        self.progress_label.set_text(
            self.state.generate_download_text(self.browser),
        )
        is_measured: bool = self.browser is BrowserKind.ABS and bool(
            self.progress.total_bytes,
        )
        self.bar.props(remove='indeterminate') if is_measured else self.bar.props('indeterminate')
        if is_measured:
            self.bar.set_value(
                self.progress.done_bytes / self.progress.total_bytes,
            )

    async def download(self):
        """
        Download the browser, the state keeps why it did not work for every tab.
        """
        try:
            await self.state.ensure_browser(self.browser)

        except DOWNLOAD_ERRORS:
            return

        if self.on_done:
            self.on_done()

    def render(self):
        """
        Add the button and the progress to the current container.
        """
        self.button = Buttons.default(say('Download'), on_click=self.download)
        with ui.element('div').classes('download') as self.progress_box:
            self.bar = ui.linear_progress(show_value=False, size='4px')
            with ui.element('div').classes('sheet-line'):
                self.progress_label = ui.label().classes('hint').props('role=status')
                Buttons.link(
                    say('Stop'),
                    on_click=lambda: self.state.cancel_download(self.browser),
                )
        self.error_label = ui.label().classes('hint bad')
        self.refresh()
        ui.timer(0.5, self.refresh)


class BrowserField:
    """
    Browser of a profile with its hint, or what to do when it is missing.
    """

    def __init__(
        self,
        state: GuiState,
        form: BrowserForm,
        on_pick: Callable[[], None] | None = None,
    ):
        self.state: GuiState = state
        self.form: BrowserForm = form
        self.on_pick: Callable[[], None] | None = on_pick
        self.segments: Segments | None = None
        self.hint_box: ui.element | None = None
        self.shown: tuple[BrowserKind, str | None] | None = None

    def _generate_titles(self) -> dict[str, str]:
        """
        Generate the browsers to pick from, abs only where it runs or is picked already.
        """
        is_abs_shown: bool = (
            self.state.is_abs_available()
            or self.form.browser is BrowserKind.ABS
        )

        return {
            kind.value: title
            for kind, title in BROWSER_SHORT_TITLE_BY_KIND.items()
            if kind is not BrowserKind.ABS or is_abs_shown
        }

    def _add_missing(self, browser: BrowserKind, missing: str):
        """
        Add why the browser cannot start and the way to get it.
        """
        if self.state.can_download(browser):
            ui.label(DeviceFields.generate_browser_hint(browser)).classes('hint')
            is_abs: bool = browser is BrowserKind.ABS
            if is_abs and self.state.abs_installation.is_app_control_on():
                ui.label(say(APP_CONTROL_WARNING)).classes('hint warn')
            with ui.element('div').classes('sheet-line'):
                ui.label(
                    say(
                        '{title} is not downloaded.',
                        title=BROWSER_TITLE_BY_KIND[browser],
                    ),
                )
                BrowserDownload(
                    state=self.state,
                    browser=browser,
                    on_done=self.refresh,
                ).render()
            return

        if browser is BrowserKind.CHROME:
            with ui.element('div').classes('sheet-line'):
                ui.label(say('Google Chrome is not installed.'))
                ui.link(say('Get Chrome'), CHROME_DOWNLOAD_URL, new_tab=True)
            return

        text: str = missing
        if browser is BrowserKind.ABS and not self.state.is_abs_available():
            text = ABS_UNSUPPORTED_ERROR
        ui.label(say_finished(text)).classes('hint bad')

    def refresh(self):
        """
        Show the hint of the picked browser again when the pick or its state changed.
        """
        browser: BrowserKind = self.form.browser
        missing: str | None = ChromeSetup(
            self.state.manager.store.settings,
        ).check_browser(browser)
        self.segments.press(browser.value)
        if self.shown == (browser, missing):
            return

        self.shown = (browser, missing)
        self.hint_box.clear()
        with self.hint_box:
            if missing:
                self._add_missing(browser=browser, missing=missing)
                return

            ui.label(DeviceFields.generate_browser_hint(browser)).classes('hint')

    def _pick(self, value: str):
        """
        Take the browser of the pressed button.
        """
        self.form.browser = BrowserKind(value)
        self.refresh()
        if self.on_pick:
            self.on_pick()

    def add_unsupported_hint(self):
        """
        Add the sentence about a computer without a build of abs.
        """
        if self.state.is_abs_available():
            return

        browser: BrowserKind = self.state.determine_default_browser()
        ui.label(
            say(
                ABS_UNSUPPORTED_HINT,
                system=SYSTEM_TITLE_BY_PLATFORM.get(sys.platform, say('this computer')),
                browser=BROWSER_TITLE_BY_KIND[browser],
            ),
        ).classes('hint')

    def render(self):
        """
        Add the buttons and the hint to a control cell.
        """
        self.segments = Segments(
            titles=self._generate_titles(),
            on_pick=self._pick,
            label=say('Browser'),
        )
        self.segments.render(self.form.browser.value)
        self.hint_box = ui.element('div').classes('w-full')
        self.refresh()
