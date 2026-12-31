import asyncio
import re
import tempfile
from collections.abc import Callable
from pathlib import Path

from antidetect.constants import (
    SCRIPT_BROWSER_PREFIX,
    WEB_STORE_ID_PATTERN,
    WEB_STORE_PAGE_URL,
)
from antidetect.launcher import BrowserSession, Launcher
from antidetect.leftovers import Leftovers
from antidetect.profile_check import KnownLocation
from antidetect.structures import BrowserKind, Profile, Settings


class WebStoreWindow:
    """
    Browser window with the Chrome Web Store, outside the profiles and their proxies.
    """

    def __init__(self, settings: Settings):
        self.launcher: Launcher = Launcher(settings)
        self.launcher.locator = KnownLocation(None)
        self.watch_interval_s: float = 0.5

    def determine_browser(self) -> BrowserKind:
        """
        Return Google Chrome when it is installed, else the browser that is ready.
        """
        # In ABS and Chromium the store shows the banner 'Switch to Chrome?', its button works.
        if self.launcher.setup.find_chrome_path():
            return BrowserKind.CHROME

        if not self.launcher.setup.check_browser(BrowserKind.ABS):
            return BrowserKind.ABS

        return BrowserKind.CHROMIUM

    @staticmethod
    def _find_added(browser_path: Path) -> str | None:
        """
        Find the id of an extension that the browser has installed.
        """
        # 'Default/Extensions/ddkjiahejlhfcafbddmgiahcphecmpfh/2026.1228.1533_0/manifest.json', a
        # download on its way is in 'Default/Extensions/Temp'.
        for path in (browser_path / 'Default' / 'Extensions').glob('*/*/manifest.json'):
            extension_id: str = path.parent.parent.name
            if re.fullmatch(WEB_STORE_ID_PATTERN, extension_id):
                return extension_id

        return None

    async def _watch(
        self,
        session: BrowserSession,
        is_wanted: Callable[[], bool],
    ) -> str | None:
        """
        Wait until the person adds an extension or closes the window.
        """
        while (
            is_wanted()
            and not session.closed.is_set()
            and not session.is_windowless
        ):
            extension_id: str | None = await asyncio.to_thread(
                self._find_added,
                session.plan.user_data_dir,
            )
            if extension_id:
                return extension_id

            await asyncio.sleep(self.watch_interval_s)

        return None

    async def pick(self, is_wanted: Callable[[], bool]) -> str | None:
        """
        Show the store and return the id of the extension that the person has added there.
        """
        browser_path: Path = Path(
            await asyncio.to_thread(
                tempfile.mkdtemp,
                prefix=SCRIPT_BROWSER_PREFIX,
            ),
        )
        try:
            session: BrowserSession = await self.launcher.launch(
                # Google Chrome adds 'Google Docs Offline' to a new folder unless it is lean.
                profile=Profile(
                    name='Chrome Web Store',
                    browser=self.determine_browser(),
                    lean=True,
                ),
                user_data_dir=browser_path,
                proxy=None,
                last_geo=None,
                headless=False,
                cdp=False,
                extension_paths=[],
                native_downloads=True,
            )
            try:
                await self.launcher.open_pages(
                    session=session,
                    urls=[WEB_STORE_PAGE_URL],
                )

                return await self._watch(session=session, is_wanted=is_wanted)

            finally:
                await Launcher.close(session)

        finally:
            await asyncio.to_thread(Leftovers.delete_copy, browser_path)
