from collections.abc import Awaitable, Callable

from nicegui import ui

from antidetect.abs_install import AbsInstallError
from antidetect.browser import BrowserUnavailableError, ChromeSetup
from antidetect.gui.abs_card import AbsProgressBar
from antidetect.gui.constants import (
    ABS_UNSUPPORTED_HINT,
    BROWSER_HINT_BY_KIND,
    BROWSER_TITLE_BY_KIND,
    CHROME_DOWNLOAD_URL,
    INSTALLING_FLAG_BY_BROWSER,
)
from antidetect.gui.state import GuiState
from antidetect.structures import AbsRelease, BrowserKind


class BrowserDownload:
    """
    Button and progress of the download of a missing browser.
    """

    def __init__(
        self,
        state: GuiState,
        browser: BrowserKind,
        on_done: Callable[[], Awaitable[None]],
    ):
        self.state: GuiState = state
        self.browser: BrowserKind = browser
        self.on_done: Callable[[], Awaitable[None]] = on_done
        self.flag_name: str = INSTALLING_FLAG_BY_BROWSER[browser]

    def generate_title(self) -> str:
        """
        Generate the text of the download button: 'Download abs · 111 MB'.
        """
        title: str = f'Download {BROWSER_TITLE_BY_KIND[self.browser]}'
        release: AbsRelease | None = self.state.abs_release
        if self.browser is not BrowserKind.ABS or not release:
            return title

        return f'{title} · {AbsProgressBar.generate_size_text(release.size_bytes)}'

    async def _install(self):
        """
        Download the browser into the folder of the app.
        """
        if self.browser is BrowserKind.ABS:
            await self.state.install_latest_abs()
            return

        await self.state.install_chromium()

    async def download(self):
        """
        Download the browser unless it is ready or downloads already, then call on_done.
        """
        if getattr(self.state, self.flag_name):
            return

        title: str = BROWSER_TITLE_BY_KIND[self.browser]
        if ChromeSetup(self.state.manager.store.settings).check_browser(self.browser):
            try:
                await self._install()

            except (AbsInstallError, BrowserUnavailableError, OSError) as error:
                ui.notify(f'{title} did not download: {error}', type='negative', multi_line=True)
                return

            ui.notify(f'{title} is ready', type='positive')
        await self.on_done()

    def add_button(self):
        """
        Add the button that starts the download, hidden while the browser downloads.
        """
        button: ui.button = ui.button(
            self.generate_title(),
            icon='download',
            on_click=self.download,
        )
        button.props('outline no-caps')
        button.bind_visibility_from(
            self.state,
            self.flag_name,
            backward=lambda is_installing: not is_installing,
        )

    def add_progress(self):
        """
        Add the progress of the download, shown while the browser downloads.
        """
        if self.browser is BrowserKind.ABS:
            AbsProgressBar(self.state).render()
            return

        progress_column: ui.column = ui.column().classes('w-full gap-1')
        progress_column.bind_visibility_from(self.state, self.flag_name)
        with progress_column:
            ui.label('Downloading Chromium').classes('text-body2')
            busy_bar: ui.linear_progress = ui.linear_progress(show_value=False)
            busy_bar.props('rounded size=8px indeterminate').classes('w-full')


class BrowserPicker:
    """
    Browser select with the hint of the chosen browser and the download of a missing one.
    """

    def __init__(
        self,
        state: GuiState,
        label: str,
        on_downloaded: Callable[[], None] | None = None,
    ):
        self.state: GuiState = state
        self.label: str = label
        self.on_downloaded: Callable[[], None] | None = on_downloaded
        self.select: ui.select | None = None
        self.hint_box: ui.column | None = None

    def _generate_options(self) -> dict[BrowserKind, str]:
        """
        Generate the browser options with the browsers that are missing marked.
        """
        setup: ChromeSetup = ChromeSetup(self.state.manager.store.settings)
        options: dict[BrowserKind, str] = {}
        for kind, title in BROWSER_TITLE_BY_KIND.items():
            missing: str | None = setup.check_browser(kind)
            options[kind] = title if not missing else f'{title} (not installed)'

        return options

    def _generate_missing_text(self, browser: BrowserKind, missing: str) -> str:
        """
        Generate why the chosen browser cannot start: 'abs is not downloaded yet'.
        """
        if self.state.can_download(browser):
            return f'{BROWSER_TITLE_BY_KIND[browser]} is not downloaded yet'

        if browser is BrowserKind.ABS and not self.state.manager.store.settings.abs_path:
            return ABS_UNSUPPORTED_HINT

        return missing

    def _add_missing(self, browser: BrowserKind, missing: str):
        """
        Add why the chosen browser cannot start and the way to get it.
        """
        download: BrowserDownload = BrowserDownload(
            state=self.state,
            browser=browser,
            on_done=self._finish_download,
        )
        can_download: bool = self.state.can_download(browser)
        with ui.row().classes('w-full items-center no-wrap'):
            ui.icon('warning').classes('text-warning')
            ui.label(self._generate_missing_text(browser, missing)).classes('text-caption col')
            if can_download:
                download.add_button()
            elif browser is BrowserKind.CHROME:
                ui.button(
                    'Get Google Chrome',
                    icon='open_in_new',
                    on_click=lambda: ui.navigate.to(CHROME_DOWNLOAD_URL, new_tab=True),
                ).props('flat no-caps')
        if can_download:
            download.add_progress()

    def show_hint(self):
        """
        Show what the chosen browser is, or why it cannot start.
        """
        browser: BrowserKind = self.select.value
        missing: str | None = ChromeSetup(self.state.manager.store.settings).check_browser(browser)
        self.hint_box.clear()
        with self.hint_box:
            if not missing:
                ui.label(BROWSER_HINT_BY_KIND[browser]).classes('text-caption text-grey-7')
                return

            self._add_missing(browser=browser, missing=missing)

    def refresh(self):
        """
        Show the options and the hint again after a browser was downloaded.
        """
        self.select.set_options(self._generate_options(), value=self.select.value)
        self.show_hint()

    async def _finish_download(self):
        """
        Show the downloaded browser as ready here and on the page.
        """
        self.refresh()
        if self.on_downloaded:
            self.on_downloaded()

    def render(self, model: object, attribute: str):
        """
        Add the select bound to an attribute of a model and the hint under it.
        """
        self.select = ui.select(self._generate_options(), label=self.label)
        self.select.bind_value(model, attribute)
        self.select.props('outlined').classes('w-full')
        self.hint_box = ui.column().classes('w-full gap-2')
        self.show_hint()
        self.select.on_value_change(self.show_hint)
