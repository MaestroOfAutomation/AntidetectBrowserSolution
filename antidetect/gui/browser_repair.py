from antidetect.browser import ChromeSetup
from antidetect.constants import BROWSER_SHORT_TITLE_BY_KIND
from antidetect.gui.state import GuiState
from antidetect.gui.structures import BrowserRepair, BrowserRepairKind
from antidetect.history import ProfileHistory
from antidetect.structures import BrowserKind, HistoryEvent, Profile


class BrowserRepairs:
    """
    Ways to open a profile that a newer browser has written, without a loss of its data.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state
        self.history: ProfileHistory = state.manager.history

    @staticmethod
    def parse_major(version: str) -> int:
        """
        Parse the first number of a version: '159.0.8154.113-5' -> 159, 0 for an unknown one.
        """
        major: str = version.partition('.')[0]

        return int(major) if major.isdigit() else 0

    def _find_repair(self, browser: BrowserKind) -> BrowserRepair | None:
        """
        Return the switch to a browser that is here or that the app can download.
        """
        setup: ChromeSetup = ChromeSetup(self.state.manager.store.settings)
        is_missing: bool = bool(setup.check_browser(browser))
        if is_missing and not self.state.can_download(browser):
            return None

        version: str = setup.find_browser_version(browser) or ''
        if is_missing and browser is BrowserKind.ABS and self.state.abs_release:
            version = self.state.abs_release.version

        return BrowserRepair(
            kind=BrowserRepairKind.DOWNLOAD if is_missing else BrowserRepairKind.SWITCH,
            browser=browser,
            major_version=self.parse_major(version),
        )

    def _find_last_browser(
        self,
        profile: Profile,
        major_version: int,
    ) -> BrowserKind | None:
        """
        Return the browser of the last start when it can be the one that has written the data.
        """
        last_start: HistoryEvent | None = self.history.find_last_start(
            self.history.list_events(profile.profile_id),
        )
        if not last_start or not last_start.browser_version:
            return None

        is_writer: bool = (
            self.parse_major(last_start.browser_version) >= major_version
        )

        return last_start.browser if is_writer else None

    def find(
        self,
        profile: Profile,
        data_version: str,
    ) -> BrowserRepair | None:
        """
        Return the best way to open the data of a newer browser, None without one.
        """
        major_version: int = self.parse_major(data_version)
        last_browser: BrowserKind | None = self._find_last_browser(
            profile=profile,
            major_version=major_version,
        )
        browsers: list[BrowserKind] = [
            browser
            for browser in BROWSER_SHORT_TITLE_BY_KIND
            if browser is not profile.browser
        ]
        # Only ABS shows sites the device of the profile.
        if profile.browser is BrowserKind.ABS:
            browsers = [browser for browser in browsers if browser is last_browser]
        browsers.sort(key=lambda browser: browser is not last_browser)
        for browser in browsers:
            repair: BrowserRepair | None = self._find_repair(browser)
            if repair and repair.major_version >= major_version:
                return repair

        if profile.browser is BrowserKind.CHROME:
            return BrowserRepair(
                kind=BrowserRepairKind.GET_CHROME,
                browser=BrowserKind.CHROME,
                major_version=major_version,
            )

        new_major: int = self.parse_major(self.state.abs_update_version or '')
        if profile.browser is BrowserKind.ABS and new_major >= major_version:
            return BrowserRepair(
                kind=BrowserRepairKind.UPDATE_ABS,
                browser=BrowserKind.ABS,
                major_version=new_major,
            )

        return None
