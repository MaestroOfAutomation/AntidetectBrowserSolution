from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from antidetect.constants import CHECK_PROXY
from antidetect.launcher import BrowserSession, Launcher
from antidetect.leftovers import finish
from antidetect.profile_check import KnownLocation
from antidetect.store import Store
from antidetect.structures import Profile


class CopyBrowser:
    """
    Browser of a profile that works in another folder without a window and a network.
    """

    def __init__(self, store: Store):
        self.store: Store = store

    @asynccontextmanager
    async def open_copy(
        self,
        profile: Profile,
        copy_path: Path,
    ) -> AsyncIterator[BrowserSession]:
        """
        Start the browser of a profile in a folder, then close it.
        """
        launcher: Launcher = Launcher(self.store.settings)
        launcher.locator = KnownLocation(None)
        session: BrowserSession = await launcher.launch(
            profile=profile.model_copy(update={'cdp': False}),
            user_data_dir=copy_path,
            proxy=CHECK_PROXY,
            last_geo=None,
            headless=True,
            cdp=False,
            extension_paths=[],
        )
        try:
            yield session

        finally:
            await finish(launcher.close(session))
