import asyncio
import platform
import random
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from time import monotonic
from typing import ClassVar

from loguru import logger
from patchright.sync_api import (
    Browser,
    Error as PlaywrightError,
    Page,
    sync_playwright,
)
from pydantic import JsonValue, TypeAdapter, ValidationError

from antidetect.constants import (
    CLIENT_HINTS_ARGS,
    CLIENT_HINTS_PATH,
    CLIENT_HINTS_SCRIPT,
    CLIENT_HINTS_URL,
    MAC_DOCK_WEIGHTS,
    MAC_EXTERNAL_DISPLAYS,
    MAC_WINDOW_OFFSET,
    PC_DISPLAYS_BY_SYSTEM,
)
from antidetect.device import HostDevice
from antidetect.store import Store
from antidetect.structures import ClientHints, DisplayShare, HeadlessDisplay


class VirtualDisplayError(RuntimeError):
    """
    Xvfb is missing or did not start.
    """


class VirtualDisplay:
    """
    Xvfb screen for a browser window on a Linux machine without a display.
    """

    def __init__(self):
        self.process: subprocess.Popen | None = None
        self.name: str | None = None
        self.start_timeout_s: float = 10.0

    @staticmethod
    def is_free(number: int) -> bool:
        """
        Check if no X server holds the display number.
        """
        lock_path: Path = Path(f'/tmp/.X{number}-lock')
        socket_path: Path = Path(f'/tmp/.X11-unix/X{number}')

        return not lock_path.exists() and not socket_path.exists()

    def stop(self):
        """
        Stop Xvfb.
        """
        if not self.process:
            return

        self.process.terminate()
        try:
            self.process.wait(timeout=5)

        except subprocess.TimeoutExpired:
            self.process.kill()
        self.process = None

    async def start(self) -> str:
        """
        Start Xvfb on a free display number and return its name: ':100'.
        """
        executable: str | None = shutil.which('Xvfb')
        if sys.platform != 'linux' or not executable:
            raise VirtualDisplayError(
                'headless="virtual" needs Linux with Xvfb (apt install xvfb), '
                'use headless=True elsewhere',
            )

        number: int = next(
            number
            for number in range(100, 200)
            if self.is_free(number)
        )
        self.process = subprocess.Popen(
            [executable, f':{number}', '-screen', '0', '1920x1080x24', '-nolisten', 'tcp'],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        socket_path: Path = Path(f'/tmp/.X11-unix/X{number}')
        started_at: float = monotonic()
        while not socket_path.exists():
            is_late: bool = monotonic() - started_at > self.start_timeout_s
            if self.process.poll() is not None or is_late:
                self.stop()
                raise VirtualDisplayError(f'Xvfb did not start on :{number}')

            await asyncio.sleep(0.05)

        self.name = f':{number}'
        logger.info('Virtual display started', display=self.name)

        return self.name


class DisplayPicker:
    """
    Monitors that a computer of this OS can have, with the bars of the system.
    """

    def __init__(self, seed: int | None):
        self.draw: random.Random = random.Random(f'{seed}-display')

    @staticmethod
    def _determine_taskbar_height() -> int:
        """
        Return the height of the taskbar in this Windows.
        """
        # Windows 11 is '10.0.22000' and later. Windows 10 has a lower taskbar.
        return 48 if sys.getwindowsversion().build >= 22000 else 40

    def _draw_bars(self) -> tuple[int, int]:
        """
        Return the heights of the menu bar and of the Dock or the taskbar.
        """
        if sys.platform == 'win32':
            return 0, self._determine_taskbar_height()

        if sys.platform != 'darwin':
            return 0, 0

        dock_height: int = self.draw.choices(
            list(MAC_DOCK_WEIGHTS),
            weights=list(MAC_DOCK_WEIGHTS.values()),
        )[0]

        return HostDevice.determine_menu_bar_height('default'), dock_height

    def pick(self, window: tuple[int, int]) -> HeadlessDisplay:
        """
        Return the display that the seed draws among those with room for the window.
        """
        menu_bar_height, taskbar_height = self._draw_bars()
        shares: tuple[DisplayShare, ...] = MAC_EXTERNAL_DISPLAYS
        if sys.platform != 'darwin':
            shares = PC_DISPLAYS_BY_SYSTEM[sys.platform]
        bars_height: int = menu_bar_height + taskbar_height
        roomy_shares: list[DisplayShare] = [
            share
            for share in shares
            if share.width >= window[0] + MAC_WINDOW_OFFSET
            and share.height >= window[1] + MAC_WINDOW_OFFSET + bars_height
        ]
        if not roomy_shares:
            roomy_shares = [max(shares, key=lambda share: share.width)]
        share: DisplayShare = self.draw.choices(
            roomy_shares,
            weights=[share.weight for share in roomy_shares],
        )[0]

        return HeadlessDisplay(
            width=share.width,
            height=share.height,
            scale=share.scale,
            menu_bar_height=menu_bar_height,
            taskbar_height=taskbar_height,
        )


class ClientHintsReader:
    """
    User-Agent and client hints of an installed browser with a window, read once per version.
    """

    # Profiles that start together would each start Chrome for its hints.
    lock: ClassVar[threading.Lock] = threading.Lock()
    adapter: ClassVar[TypeAdapter] = TypeAdapter(dict[str, ClientHints])

    def __init__(
        self,
        browser_target: dict[str, str],
        version: str,
        screen_info: str,
    ):
        self.browser_target: dict[str, str] = browser_target
        self.version: str = version
        self.screen_info: str = screen_info
        self.key: str = ' '.join(browser_target.values())
        self.system: str = platform.platform()

    def _read_saved(self) -> dict[str, ClientHints]:
        """
        Return the hints of all browsers by path or channel.
        """
        try:
            return self.adapter.validate_json(CLIENT_HINTS_PATH.read_bytes())

        except (OSError, ValidationError):
            return {}

    def _ask_browser(self) -> ClientHints:
        """
        Start the browser with an empty profile and read what a page sees there.
        """
        with sync_playwright() as playwright:
            browser: Browser = playwright.chromium.launch(
                headless=True,
                # Chrome stops at a --screen-info that it does not know.
                args=[*CLIENT_HINTS_ARGS, self.screen_info],
                timeout=20_000,  # 20 seconds
                **self.browser_target,
            )
            page: Page = browser.new_page()
            page.goto(CLIENT_HINTS_URL)
            answer: dict[str, JsonValue] = page.evaluate(CLIENT_HINTS_SCRIPT)
            browser.close()

        metadata: dict[str, JsonValue] = answer['hints']
        # 'uaFullVersion' of a page is 'fullVersion' in Emulation.setUserAgentOverride of Chrome.
        full_version: str = metadata.pop('uaFullVersion')
        metadata['fullVersion'] = full_version

        return ClientHints(
            version=full_version,
            system=self.system,
            # 'HeadlessChrome/159.0.0.0' -> 'Chrome/159.0.0.0'
            user_agent=answer['user_agent'].replace('HeadlessChrome/', 'Chrome/'),
            metadata=metadata,
        )

    def _save(self, hints_by_browser: dict[str, ClientHints]):
        """
        Keep the hints for the next start.
        """
        try:
            Store.write_atomic(
                path=CLIENT_HINTS_PATH,
                text=self.adapter.dump_json(hints_by_browser).decode(),
            )

        except OSError as error:
            logger.warning('Client hints of the browser not saved', error=str(error))

    def find(self) -> ClientHints | None:
        """
        Return the hints of the browser, None when it does not tell them.
        """
        with self.lock:
            hints_by_browser: dict[str, ClientHints] = self._read_saved()
            client_hints: ClientHints | None = hints_by_browser.get(self.key)
            is_same: bool = (
                client_hints is not None
                and client_hints.version == self.version
                and client_hints.system == self.system
            )
            if is_same:
                return client_hints

            try:
                client_hints = self._ask_browser()

            except (PlaywrightError, KeyError) as error:
                logger.warning('Client hints of the browser not read', error=str(error))
                return None

            # Trap: Chrome on Windows waits with an update until it quits, chrome.exe is of the
            # older version then: those hints are of the browser that runs now.
            hints_by_browser[self.key] = client_hints
            self._save(hints_by_browser)

            return client_hints
