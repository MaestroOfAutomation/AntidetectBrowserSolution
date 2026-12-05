import time
from pathlib import Path

from loguru import logger

from antidetect.abs_install import AbsInstallation, AbsInstallError
from antidetect.browser import ChromeSetup
from antidetect.constants import LOGS_DIR, UPDATE_LOG_FILE
from antidetect.gui.constants import LOG_LINES_LIMIT
from antidetect.install import Installation
from antidetect.manager import ProfileEvent, ProfileManager
from antidetect.structures import AbsBuild, AbsRelease, BrowserKind, ProfileStatus


class GuiState:
    """
    State shared by every open GUI tab.
    """

    def __init__(self, manager: ProfileManager):
        self.manager: ProfileManager = manager
        self.version: int = 0
        self.log_lines: list[str] = []
        self.log_count: int = 0
        self.checking_proxy_ids: set[str] = set()
        self.installation: Installation = Installation()
        self.latest_version: str | None = None
        self.updated_to: str | None = None
        self.abs_installation: AbsInstallation = AbsInstallation()
        self.abs_release: AbsRelease | None = None
        self.abs_checked_at: float | None = None
        self.abs_update_version: str | None = None
        self.is_abs_installing: bool = False
        self.is_chromium_installing: bool = False
        manager.subscribe(self.on_profile_event)
        logger.add(
            self.write_log,
            level='INFO',
            format='{time:HH:mm:ss} {level:<7} {message} {extra}',
        )

    @property
    def update_log_path(self) -> Path:
        """
        Return the log of the last update that the app ran by itself.
        """
        return self.manager.store.data_path / LOGS_DIR / UPDATE_LOG_FILE

    def mark_changed(self):
        """
        Make every open tab redraw its tables.
        """
        self.version += 1

    def remember_abs_release(self, release: AbsRelease | None):
        """
        Keep the newest release of abs and offer it in the header when it is newer than the build.
        """
        self.abs_release = release
        self.abs_checked_at = time.time()
        self.abs_update_version = None
        if not release or not self.abs_installation.find_newest_build():
            return

        if self.abs_installation.is_newer(release):
            self.abs_update_version = release.version

    async def install_abs_release(self, release: AbsRelease) -> AbsBuild:
        """
        Download a release of abs, unpack it and keep it as the newest build.
        """
        chrome_path: str | None = ChromeSetup(self.manager.store.settings).find_chrome_path()
        self.is_abs_installing = True
        try:
            build: AbsBuild = await self.abs_installation.install_release(
                release=release,
                chrome_path=chrome_path,
            )

        finally:
            self.is_abs_installing = False

        self.remember_abs_release(release)

        return build

    async def install_latest_abs(self) -> AbsBuild:
        """
        Download the newest release of abs and ask GitHub for it when no check has found it yet.
        """
        if not self.abs_release:
            release: AbsRelease | None = await self.abs_installation.fetch_latest_release()
            self.remember_abs_release(release)

        if not self.abs_release:
            raise AbsInstallError('GitHub has no build of abs for this computer yet')

        return await self.install_abs_release(self.abs_release)

    async def install_chromium(self):
        """
        Download the Chromium of patchright.
        """
        self.is_chromium_installing = True
        try:
            await self.manager.install_chromium()

        finally:
            self.is_chromium_installing = False

    def can_download(self, browser: BrowserKind) -> bool:
        """
        Check if the app can download a browser that is missing.
        """
        if browser is BrowserKind.CHROMIUM:
            return True

        if browser is not BrowserKind.ABS or self.manager.store.settings.abs_path:
            return False

        return bool(self.abs_installation.determine_target())

    def on_profile_event(self, event: ProfileEvent):
        """
        Redraw tabs when a profile starts, stops or fails.
        """
        self.mark_changed()
        if event.message and event.status is ProfileStatus.FAILED:
            logger.warning(
                'Profile failed to start',
                profile_id=event.profile_id,
                error=event.message,
            )

    def write_log(self, message: str):
        """
        Keep a log line for the Logs page.
        """
        self.log_lines.append(message.rstrip())
        self.log_count += 1
        del self.log_lines[:-LOG_LINES_LIMIT]
