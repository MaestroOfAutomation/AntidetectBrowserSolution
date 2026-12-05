import asyncio
import sys
import time
from collections.abc import Callable
from pathlib import Path

from nicegui import ui

from antidetect.abs_install import AbsInstallation, AbsInstallError
from antidetect.browser import ChromeSetup
from antidetect.constants import ABS_APP_DIR
from antidetect.gui.constants import ABS_GOOGLE_PARTS_HINT, ABS_PITCH, ABS_UNSUPPORTED_HINT
from antidetect.gui.state import GuiState
from antidetect.structures import AbsBuild, AbsProgress, AbsRelease, GoogleParts


class AbsProgressBar:
    """
    Stage and progress bar of the running download of abs.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state
        self.progress: AbsProgress = state.abs_installation.progress

    @staticmethod
    def generate_size_text(size_bytes: int) -> str:
        """
        Generate a size in megabytes: 151234567 -> '151 MB'.
        """
        return f'{size_bytes / 1_000_000:.0f} MB'

    def _generate_bytes_text(self, done_bytes: int) -> str:
        """
        Generate the downloaded part: '45 of 151 MB', empty while nothing downloads.
        """
        total_bytes: int = self.progress.total_bytes
        if not total_bytes:
            return ''

        return f'{done_bytes / 1_000_000:.0f} of {self.generate_size_text(total_bytes)}'

    def _determine_fraction(self, done_bytes: int) -> float:
        """
        Return the downloaded share of the archive.
        """
        total_bytes: int = self.progress.total_bytes

        return done_bytes / total_bytes if total_bytes else 0.0

    def render(self):
        """
        Add the stage and the progress bar, shown while abs downloads.
        """
        progress_column: ui.column = ui.column().classes('w-full gap-1')
        progress_column.bind_visibility_from(self.state, 'is_abs_installing')
        with progress_column:
            stage_label: ui.label = ui.label().classes('text-body2')
            stage_label.bind_text_from(
                self.progress,
                'stage',
                backward=lambda stage: stage or 'Starting',
            )
            bar: ui.linear_progress = ui.linear_progress(show_value=False)
            bar.props('rounded size=8px').classes('w-full')
            bar.bind_value_from(self.progress, 'done_bytes', backward=self._determine_fraction)
            bar.bind_visibility_from(self.progress, 'total_bytes', backward=bool)
            busy_bar: ui.linear_progress = ui.linear_progress(show_value=False)
            busy_bar.props('rounded size=8px indeterminate').classes('w-full')
            busy_bar.bind_visibility_from(
                self.progress,
                'total_bytes',
                backward=lambda total_bytes: not total_bytes,
            )
            bytes_label: ui.label = ui.label().classes('text-caption text-grey-7')
            bytes_label.bind_text_from(
                self.progress,
                'done_bytes',
                backward=self._generate_bytes_text,
            )


class AbsCard:
    """
    Card of abs with its downloaded build, its updates and the parts it takes from Google Chrome.
    """

    def __init__(
        self,
        state: GuiState,
        open_folder: Callable[[Path], None] | None,
        on_changed: Callable[[], None],
    ):
        self.state: GuiState = state
        self.installation: AbsInstallation = state.abs_installation
        self.open_folder: Callable[[Path], None] | None = open_folder
        self.on_changed: Callable[[], None] = on_changed
        self.status_box: ui.column | None = None
        self.was_installing: bool = state.is_abs_installing

    @property
    def chrome_path(self) -> str | None:
        """
        Return the Google Chrome that abs takes Widevine from.
        """
        return ChromeSetup(self.state.manager.store.settings).find_chrome_path()

    def _generate_check_text(self) -> str:
        """
        Generate the result of the last check for a new build.
        """
        if self.state.abs_checked_at is None:
            return 'Updates not checked yet'

        if not self.state.abs_release:
            return 'GitHub has no build of abs for this computer yet'

        checked_at: str = time.strftime('%H:%M', time.localtime(self.state.abs_checked_at))

        return f'Up to date · checked at {checked_at}'

    def _add_build_row(self, build: AbsBuild | None):
        """
        Add the downloaded build or the offer to download one.
        """
        with ui.row().classes('w-full items-center no-wrap'):
            if build:
                ui.icon('check_circle').classes('text-positive')
            else:
                ui.icon('cancel').classes('text-grey-5')
            with ui.column().classes('gap-0 col'):
                title: str = f'abs {build.version}' if build else 'Not downloaded yet'
                ui.label(title).classes('text-weight-medium')
                ui.label(ABS_PITCH).classes('text-caption text-grey-7')
            if build and self.open_folder:
                folder_button: ui.button = ui.button(
                    icon='folder_open',
                    on_click=lambda: self.open_folder(self.installation.path),
                )
                folder_button.props('flat round').tooltip('Open the folder of abs')

    def _add_google_parts_row(self, build: AbsBuild):
        """
        Add which parts of Google Chrome the build has and a button that adds the missing ones.
        """
        parts: GoogleParts = self.installation.determine_google_parts(build.path / ABS_APP_DIR)
        missing: list[str] = []
        if not parts.widevine_version:
            missing.append('Widevine')
        if not parts.has_model_library:
            major: str = build.version.split('.', maxsplit=1)[0]
            missing.append(f'the on-device AI library of Google Chrome {major}')
        with ui.row().classes('w-full items-center no-wrap'):
            if missing:
                ui.icon('warning').classes('text-warning')
            else:
                ui.icon('check_circle').classes('text-positive')
            with ui.column().classes('gap-0 col'):
                title: str = f'Widevine {parts.widevine_version} and the on-device AI library'
                if missing:
                    title = f'No {" and no ".join(missing)}'
                ui.label(title).classes('text-weight-medium')
                hint: str = ABS_GOOGLE_PARTS_HINT if missing else 'Taken from your Google Chrome'
                ui.label(hint).classes('text-caption text-grey-7')
            if missing and self.chrome_path:
                ui.button(
                    'Add from Google Chrome',
                    icon='add',
                    on_click=self._add_google_parts,
                ).props('outline no-caps')

    def _add_release_row(self, build: AbsBuild | None):
        """
        Add the download of the newest release, its progress or the result of the last check.
        """
        release: AbsRelease | None = self.state.abs_release
        AbsProgressBar(self.state).render()
        release_row: ui.row = ui.row().classes('w-full items-center')
        release_row.bind_visibility_from(
            self.state,
            'is_abs_installing',
            backward=lambda is_installing: not is_installing,
        )
        with release_row:
            if release and self.installation.is_newer(release):
                title: str = f'Update to {release.version}' if build else 'Download abs'
                size_text: str = AbsProgressBar.generate_size_text(release.size_bytes)
                ui.button(
                    f'{title} · {size_text}',
                    icon='download',
                    on_click=self._install,
                ).props('unelevated no-caps')
                ui.link("What's new", release.page_url, new_tab=True).classes('text-body2')
            else:
                ui.label(self._generate_check_text()).classes('text-body2 text-grey-7')
            ui.space()
            ui.button(
                'Check for updates',
                icon='refresh',
                on_click=self._check,
            ).props('flat no-caps')

    def _show_status(self):
        """
        Show the downloaded build, the newest release and the parts of Google Chrome.
        """
        self.status_box.clear()
        build: AbsBuild | None = self.installation.find_newest_build()
        with self.status_box:
            if not self.installation.determine_target():
                ui.label(ABS_UNSUPPORTED_HINT).classes('text-body2 text-grey-7')
                return

            self._add_build_row(build)
            if build and sys.platform == 'darwin':
                self._add_google_parts_row(build)
            self._add_release_row(build)

    async def _check(self):
        """
        Ask GitHub for the newest build and redraw the card.
        """
        try:
            release: AbsRelease | None = await self.installation.fetch_latest_release()

        except AbsInstallError as error:
            ui.notify(str(error), type='warning')
            return

        self.state.remember_abs_release(release)
        self._show_status()

    async def _install(self):
        """
        Download the newest build and report the outcome.
        """
        release: AbsRelease | None = self.state.abs_release
        if self.state.is_abs_installing or not release:
            return

        try:
            build: AbsBuild = await self.state.install_abs_release(release)

        except (AbsInstallError, OSError) as error:
            ui.notify(f'abs did not install: {error}', type='negative', multi_line=True)
            return

        ui.notify(f'abs {build.version} is ready', type='positive')

    def _show_status_if_installed(self):
        """
        Redraw the card and the browsers when a download of abs ends in any tab or in the worker.
        """
        was_installing: bool = self.was_installing
        self.was_installing = self.state.is_abs_installing
        if not was_installing or self.state.is_abs_installing:
            return

        self._show_status()
        self.on_changed()

    async def _add_google_parts(self):
        """
        Copy the parts of Google Chrome into the downloaded build and redraw the card.
        """
        build: AbsBuild | None = self.installation.find_newest_build()
        chrome_path: str | None = self.chrome_path
        if not build or not chrome_path:
            return

        try:
            await asyncio.to_thread(
                self.installation.add_google_parts,
                app_path=build.path / ABS_APP_DIR,
                chrome_path=chrome_path,
            )

        except (AbsInstallError, OSError) as error:
            ui.notify(f'Google Chrome parts were not added: {error}', type='negative')
            return

        self._show_status()

    def render(self):
        """
        Add the card to the current container.
        """
        with ui.card().classes('w-full q-pa-lg'):
            ui.label('abs').classes('section-title')
            self.status_box = ui.column().classes('w-full gap-3')
            self._show_status()
        ui.timer(1.0, self._show_status_if_installed)
