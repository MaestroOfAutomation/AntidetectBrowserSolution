import asyncio
import os
import shutil
import socket
import stat
import sys
from asyncio.subprocess import PIPE, STDOUT, Process
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

import aiohttp
from loguru import logger
from patchright._impl._driver import get_driver_env

from antidetect.browser import BrowserUnavailableError, ChromeSetup
from antidetect.constants import BROWSER_DIR, CHROME_LOCK_FILE
from antidetect.geo import GeoLocator
from antidetect.launcher import BrowserSession, Launcher
from antidetect.legacy import LegacyConverter
from antidetect.store import ProxyNotFoundError, Store
from antidetect.structures import (
    BrowserKind,
    GeoInfo,
    HeadlessMode,
    Profile,
    ProfileStatus,
    Proxy,
    ProxyCheck,
    ProxyEntry,
    Settings,
)


class ProfileAlreadyRunningError(RuntimeError):
    """
    Profile has a browser open already.
    """


class ProfileEvent(NamedTuple):
    """
    Change of the state of a profile for the GUI.
    """
    profile_id: str
    status: ProfileStatus
    message: str


@dataclass(slots=True)
class RuntimeState:
    """
    Running browser and status of one profile.
    """
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    status: ProfileStatus = ProfileStatus.STOPPED
    session: BrowserSession | None = None
    error: str = ''
    tracker: asyncio.Task | None = None


class ProfileManager:
    """
    Profiles with their running browsers, shared by the GUI, the CLI and the local API.
    """

    def __init__(self, data_path: Path | None = None):
        self.store: Store = Store(data_path or Store.determine_data_path())
        self.store.load()
        if not self.store.settings_path.exists():
            self._choose_default_browser()
        converter: LegacyConverter = LegacyConverter(self.store)
        self.converted_profiles: list[Profile] = converter.convert()
        self.locator: GeoLocator = GeoLocator()
        self.state_by_id: dict[str, RuntimeState] = {}
        self.listeners: list[Callable[[ProfileEvent], None]] = []
        self.tab_interval_s: float = 1.0
        self.check_concurrency: int = 20

    def _choose_default_browser(self):
        """
        Save Chromium as the default browser on the first start without Google Chrome.
        """
        setup: ChromeSetup = ChromeSetup(self.store.settings)
        browser: BrowserKind = setup.determine_default_browser()
        if browser is BrowserKind.CHROME:
            return

        settings: Settings = self.store.settings.model_copy(
            update={'default_browser': browser},
        )
        self.store.save_settings(settings)

    def subscribe(self, listener: Callable[[ProfileEvent], None]):
        """
        Call the listener on every change of a profile state.
        """
        self.listeners.append(listener)

    def unsubscribe(self, listener: Callable[[ProfileEvent], None]):
        """
        Stop calling the listener.
        """
        if listener in self.listeners:
            self.listeners.remove(listener)

    def determine_state(self, profile_id: str) -> RuntimeState:
        """
        Return the runtime state of a profile, creating it on first use.
        """
        return self.state_by_id.setdefault(profile_id, RuntimeState())

    def _emit(self, profile_id: str, status: ProfileStatus, message: str):
        """
        Save the new status and tell the listeners.
        """
        state: RuntimeState = self.determine_state(profile_id)
        state.status = status
        state.error = message if status is ProfileStatus.FAILED else ''
        event: ProfileEvent = ProfileEvent(
            profile_id=profile_id,
            status=status,
            message=message,
        )
        for listener in list(self.listeners):
            try:
                listener(event)

            except Exception:
                logger.exception('Profile listener failed', profile_id=profile_id)
                continue

    def determine_status(self, profile_id: str) -> ProfileStatus:
        """
        Return the status of a profile.
        """
        return self.determine_state(profile_id).status

    def is_running(self, profile_id: str) -> bool:
        """
        Check if the browser of a profile is running.
        """
        return self.determine_status(profile_id) is ProfileStatus.RUNNING

    def get_session(self, profile_id: str) -> BrowserSession | None:
        """
        Return the running browser of a profile.
        """
        return self.determine_state(profile_id).session

    def determine_proxy(
        self,
        profile: Profile,
    ) -> tuple[Proxy | None, GeoInfo | None]:
        """
        Return the proxy of a profile and its last known location.
        """
        if not profile.proxy_id:
            return None, None

        entry: ProxyEntry = self.store.get_proxy(profile.proxy_id)
        last_geo: GeoInfo | None = entry.check.geo if entry.check else None

        return self.store.parse_proxy(entry), last_geo

    async def check_proxy(self, proxy_id: str) -> ProxyEntry:
        """
        Check a saved proxy and save the result.
        """
        entry: ProxyEntry = self.store.get_proxy(proxy_id)
        proxy: Proxy = self.store.parse_proxy(entry)
        check: ProxyCheck = await self.locator.check_proxy(proxy)
        current_entry: ProxyEntry = self.store.get_proxy(proxy_id)
        # Workaround: an edit of the address during the check, the result is of the old proxy.
        if self.store.parse_proxy(current_entry) != proxy:
            return current_entry

        return self.store.save_proxy_check(proxy_id=proxy_id, check=check)

    async def _check_proxy_limited(
        self,
        semaphore: asyncio.Semaphore,
        proxy_id: str,
    ) -> ProxyEntry | None:
        """
        Check a saved proxy when the semaphore lets it, None when it was deleted meanwhile.
        """
        async with semaphore:
            try:
                return await self.check_proxy(proxy_id)

            except ProxyNotFoundError:
                return None

    async def check_proxies(self, proxy_ids: list[str]) -> list[ProxyEntry]:
        """
        Check saved proxies a few at a time.
        """
        semaphore: asyncio.Semaphore = asyncio.Semaphore(self.check_concurrency)
        checks = [
            self._check_proxy_limited(semaphore=semaphore, proxy_id=proxy_id)
            for proxy_id in proxy_ids
        ]
        entries: list[ProxyEntry | None] = await asyncio.gather(*checks)

        return [entry for entry in entries if entry]

    async def install_chromium(self):
        """
        Download the Chromium of patchright and log what the driver prints.
        """
        logger.info(
            'Chromium download started',
            path=str(ChromeSetup.determine_browsers_path()),
        )
        process: Process = await asyncio.create_subprocess_exec(
            *ChromeSetup.generate_install_command(),
            stdout=PIPE,
            stderr=STDOUT,
            env=get_driver_env(),
        )
        last_line: str = ''
        async for raw_line in process.stdout:
            line: str = raw_line.decode(errors='replace').strip()
            if not line:
                continue

            last_line = line
            logger.info('Chromium download', line=line)
        if await process.wait():
            raise BrowserUnavailableError(f'Chromium download failed: {last_line}')

        logger.info('Chromium downloaded')

    async def rotate_proxy(self, proxy_id: str) -> ProxyEntry:
        """
        Call the rotation link of a mobile proxy, then check the new exit IP.
        """
        entry: ProxyEntry = self.store.get_proxy(proxy_id)
        if entry.rotate_url:
            timeout: aiohttp.ClientTimeout = aiohttp.ClientTimeout(total=30.0)
            async with (
                aiohttp.ClientSession(timeout=timeout) as client,
                client.get(entry.rotate_url) as answer,
            ):
                answer.raise_for_status()

        return await self.check_proxy(proxy_id)

    def _save_session_facts(self, session: BrowserSession):
        """
        Save the proxy check and the start time of a session.
        """
        profile_id: str = session.profile.profile_id
        if session.proxy_check and session.profile.proxy_id:
            self.store.save_proxy_check(
                proxy_id=session.profile.proxy_id,
                check=session.proxy_check,
            )
        self.store.mark_started(profile_id)

    async def _launch(
        self,
        profile: Profile,
        headless: HeadlessMode,
        cdp: bool,
    ) -> BrowserSession:
        """
        Start the browser of a profile and open its tabs.
        """
        proxy, last_geo = self.determine_proxy(profile)
        launcher: Launcher = Launcher(self.store.settings)
        session: BrowserSession = await launcher.launch(
            profile=profile,
            user_data_dir=self.store.determine_browser_path(profile),
            proxy=proxy,
            last_geo=last_geo,
            headless=headless,
            cdp=cdp,
            extension_paths=self.store.list_extension_paths(),
            # Clients of the CDP port drive these tabs, and only the actions of patchright take
            # turns: the tabs stay focused and visible for them.
            real_focus=False,
        )
        tabs: list[str] = []
        if self.store.settings.restore_tabs:
            tabs = profile.tabs
        try:
            self._save_session_facts(session)
            await launcher.open_pages(
                context=session.context,
                urls=tabs or profile.start_urls,
            )

        except BaseException:
            await Launcher.close(session)
            raise

        return session

    def _save_tabs(
        self,
        session: BrowserSession,
        saved_tabs: list[str],
    ) -> list[str]:
        """
        Save open tabs when they changed and return them.
        """
        tabs: list[str] = session.list_tabs()
        if not tabs or tabs == saved_tabs:
            return saved_tabs

        self.store.update_profile(profile_id=session.profile.profile_id, changes={'tabs': tabs})

        return tabs

    async def _track_worker(self, session: BrowserSession):
        """
        Save open tabs while the browser runs, then clean up after it closes.
        """
        profile_id: str = session.profile.profile_id
        saved_tabs: list[str] = session.profile.tabs
        was_windowless: bool = False
        while not session.closed.is_set():
            try:
                saved_tabs = self._save_tabs(
                    session=session,
                    saved_tabs=saved_tabs,
                )

            except Exception:
                logger.exception('Failed to save tabs', profile_id=profile_id)

            # Chrome on macOS keeps running after its last window closes.
            if was_windowless and session.is_windowless:
                break

            was_windowless = session.is_windowless
            try:
                await asyncio.wait_for(
                    session.closed.wait(),
                    self.tab_interval_s,
                )

            except TimeoutError:
                continue

        state: RuntimeState = self.determine_state(profile_id)
        state.session = None
        try:
            await Launcher.close(session)

        finally:
            self._emit(profile_id=profile_id, status=ProfileStatus.STOPPED, message='')

    async def start(
        self,
        profile_id: str,
        headless: HeadlessMode = False,
        cdp: bool = False,
    ) -> BrowserSession:
        """
        Start the browser of a profile.
        """
        profile: Profile = self.store.get_profile(profile_id)
        state: RuntimeState = self.determine_state(profile.profile_id)
        async with state.lock:
            # Workaround: a reset of the data changes the profile while this start waits here.
            profile = self.store.get_profile(profile.profile_id)
            if state.session:
                raise ProfileAlreadyRunningError(
                    f'Profile {profile.name} is running already',
                )

            self._emit(
                profile_id=profile.profile_id,
                status=ProfileStatus.STARTING,
                message='',
            )
            try:
                session: BrowserSession = await self._launch(
                    profile=profile,
                    headless=headless,
                    cdp=cdp,
                )

            except asyncio.CancelledError:
                self._emit(
                    profile_id=profile.profile_id,
                    status=ProfileStatus.STOPPED,
                    message='',
                )
                raise

            except Exception as error:
                self._emit(
                    profile_id=profile.profile_id,
                    status=ProfileStatus.FAILED,
                    message=str(error) or type(error).__name__,
                )
                raise

            state.session = session
            state.tracker = asyncio.create_task(self._track_worker(session))
            self._emit(
                profile_id=profile.profile_id,
                status=ProfileStatus.RUNNING,
                message=session.cdp_url or '',
            )

        return session

    async def stop(self, profile_id: str):
        """
        Close the browser of a profile and wait for the cleanup.
        """
        state: RuntimeState = self.determine_state(profile_id)
        if not state.session:
            return

        session: BrowserSession = state.session
        session.closed.set()
        if state.tracker:
            await state.tracker

    @staticmethod
    def is_locked_by_chrome(browser_path: Path) -> bool:
        """
        Check if a live Chrome of this computer holds a folder: SingletonLock -> 'host-12345'.
        """
        try:
            target: str = os.readlink(browser_path / CHROME_LOCK_FILE)

        except OSError:
            return False

        host, _, raw_pid = target.rpartition('-')
        if host != socket.gethostname() or not raw_pid.isdigit():
            return False

        try:
            os.kill(int(raw_pid), 0)

        except ProcessLookupError:
            return False

        except PermissionError:
            return True

        return True

    @staticmethod
    def _delete_again(
        function: Callable[[str], None],
        path: str,
        _error: object,
    ):
        """
        Delete a read-only file of Chrome again after making it writable, log a file that stays.
        """
        # Python 3.13 reports a folder it cannot read as onexc(os.open, 'Default/Cache', error).
        if function not in (os.remove, os.unlink, os.rmdir):
            logger.warning('Old browser data not deleted', path=path)
            return

        try:
            os.chmod(path, stat.S_IRWXU)
            function(path)

        except OSError:
            logger.exception('Old browser data not deleted', path=path)

    def _delete_folder(self, path: Path):
        """
        Delete a folder with read-only files in it.
        """
        if sys.version_info >= (3, 12):
            shutil.rmtree(path, onexc=self._delete_again)
            return

        shutil.rmtree(path, onerror=self._delete_again)

    async def reset_browser_data(
        self,
        profile_id: str,
        seed: int | None = None,
    ):
        """
        Close the browser of a profile, delete its data and tabs, renew its fingerprint by a seed.
        """
        profile: Profile = self.store.get_profile(profile_id)
        state: RuntimeState = self.determine_state(profile.profile_id)
        profile_path: Path = self.store.determine_profile_path(profile)
        browser_path: Path = profile_path / BROWSER_DIR
        async with state.lock:
            was_running: bool = bool(state.session)
            await self.stop(profile.profile_id)
            # Chrome takes its lock away a moment after the window of a stopped profile closes.
            for _ in range(30 if was_running else 1):
                if not self.is_locked_by_chrome(browser_path):
                    break

                await asyncio.sleep(0.1)
            else:
                raise ProfileAlreadyRunningError(
                    f'{profile.name} runs in another program: close it there first',
                )

            old_path: Path | None = self.store.detach_browser_data(
                profile.profile_id,
            )
            if seed is not None:
                self.store.renew_fingerprint(
                    profile_id=profile.profile_id,
                    seed=seed,
                )
        if old_path:
            await asyncio.to_thread(self._delete_folder, old_path)

    async def stop_all(self):
        """
        Close every running browser.
        """
        running_ids: list[str] = [
            profile_id
            for profile_id, state in self.state_by_id.items()
            if state.session
        ]
        await asyncio.gather(
            *(self.stop(profile_id) for profile_id in running_ids),
        )
