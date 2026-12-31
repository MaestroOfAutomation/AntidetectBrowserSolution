import asyncio
import os
import re
import shutil
import stat
import sys
from asyncio.subprocess import PIPE, STDOUT, Process
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from pathlib import Path
from time import monotonic
from typing import NamedTuple, TypeVar

import aiohttp
from loguru import logger
from patchright._impl._driver import get_driver_env
from patchright.async_api import Error as PlaywrightError

from antidetect.abs_features import AbsFeatures
from antidetect.abs_install import AbsInstallation
from antidetect.browser import (
    BrowserUnavailableError,
    ChromeProcess,
    ChromeSetup,
    OpenOnComputerError,
)
from antidetect.browsing_history import BrowsingHistory, VisitsLockedError
from antidetect.constants import (
    BROWSER_CRASHED_TEXT,
    BROWSER_DIR,
    DRIVER_ERROR_PATTERN,
    EXIT_TEXT_BY_FAILURE,
    EXTENSIONS_STAY_FEATURE,
    OFFLINE_ERROR_PATTERN,
    OPEN_ELSEWHERE_TEXT,
    OPEN_PROFILE_EXPORT_TEXT,
    OPEN_PROFILE_VISITS_TEXT,
    RESTART_FIELDS,
    SESSION_LOGIN_REFUSED,
    SINGLE_EXIT_TEXT,
    TRASHED_FOLDER_BUSY_TEXT,
)
from antidetect.cookie_files import CookieFileParser
from antidetect.cookie_jar import CookieJar, CookiesLockedError, SiteFilter
from antidetect.display import VirtualDisplay
from antidetect.exit_renewal import ExitRenewal
from antidetect.extension_updates import ExtensionUpdater
from antidetect.geo import GeoLocator, GeoLookupError
from antidetect.history import ProfileHistory
from antidetect.install_pages import InstallPageGuard
from antidetect.launcher import BrowserSession, ExitMovedError, Launcher
from antidetect.leftovers import Leftovers
from antidetect.legacy import LegacyConverter
from antidetect.login_trash import LoginTrash
from antidetect.login_vault import VAULT_ERRORS
from antidetect.logins import LoginBook
from antidetect.metal_cache import MetalCache
from antidetect.own_ip import OwnIpGuard
from antidetect.passkey_link import PasskeyDesk
from antidetect.profile_check import ProfileChecker
from antidetect.profile_writer import ProfileWriter
from antidetect.saved_passwords import SavedPasswordDesk
from antidetect.shared_bookmarks import SharedFolder
from antidetect.sleep_guard import SleepGuard
from antidetect.sticky import (
    ExitUnavailableError,
    ExitWatcher,
    StickySessionError,
    StickySessions,
)
from antidetect.store import ProfileNotFoundError, ProxyNotFoundError, Store
from antidetect.structures import (
    BrowserKind,
    ExitChange,
    ExitFailure,
    ExitReport,
    ExitState,
    FamilyKind,
    FileStamp,
    GeoInfo,
    HeadlessMode,
    ParsedCookies,
    ParsedVisits,
    Profile,
    ProfileCheck,
    ProfileCookies,
    ProfileStatus,
    Proxy,
    ProxyCheck,
    ProxyEntry,
    RestoredProfile,
    SavedCookies,
    SavedVisits,
    Settings,
    StickyLogin,
    StickyState,
    StickyStatus,
    TrashedProfile,
    utc_now,
)
from antidetect.trash import Trash
from antidetect.tunnel import TunnelPool

Moved = TypeVar('Moved')


class ProfileAlreadyRunningError(RuntimeError):
    """
    Profile has a browser open already.
    """


class ProfileOpenError(ProfileAlreadyRunningError):
    """
    Work that needs a closed profile, and its browser is open.
    """


class ProfileOpenElsewhereError(ProfileAlreadyRunningError):
    """
    Another program has the browser of a profile open.
    """


class ProfileStartCancelledError(RuntimeError):
    """
    Profile was stopped or deleted before its browser opened.
    """


class ProfileEvent(NamedTuple):
    """
    Change of the state of a profile for the GUI.
    """
    profile_id: str
    status: ProfileStatus
    message: str


class OpenedSession(NamedTuple):
    """
    Running browser of a profile, new when the call that returns it has started it.
    """
    session: BrowserSession
    is_new: bool


@dataclass(slots=True)
class RuntimeState:
    """
    Running browser and status of one profile.
    """
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    status: ProfileStatus = ProfileStatus.STOPPED
    launch: asyncio.Task | None = None
    session: BrowserSession | None = None
    error: str = ''
    tracker: asyncio.Task | None = None
    stop_count: int = 0
    is_restarting: bool = False
    is_deleting: bool = False
    is_opened_by_person: bool = False
    changed_at: datetime | None = None


class ProfileManager:
    """
    Profiles with their running browsers, shared by the GUI, the CLI and the local API.
    """

    def __init__(self, data_path: Path | None = None):
        self.store: Store = Store(data_path or Store.determine_data_path())
        self.store.load()
        if not self.store.settings_path.exists():
            self._choose_default_browser()
        self._mark_automatic_browser()
        converter: LegacyConverter = LegacyConverter(self.store)
        self.converted_profiles: list[Profile] = converter.convert()
        self.locator: GeoLocator = GeoLocator()
        self.sticky: StickySessions = StickySessions(
            store=self.store,
            locator=self.locator,
        )
        self.exit_renewal: ExitRenewal = ExitRenewal(self.sticky)
        self.own_ip: OwnIpGuard = OwnIpGuard(self.store)
        self.checker: ProfileChecker = ProfileChecker(
            store=self.store,
            sticky=self.sticky,
        )
        self.cookie_jar: CookieJar = CookieJar(self.store)
        self.browsing_history: BrowsingHistory = BrowsingHistory(self.store)
        self.writer: ProfileWriter = ProfileWriter(self.store)
        self.leftovers: Leftovers = Leftovers(self.store)
        self.extension_updater: ExtensionUpdater = ExtensionUpdater(self.store)
        self.trash: Trash = Trash(self.store)
        self.jobs: set[asyncio.Task[object]] = set()
        self.importing_ids: list[str] = []
        self.move_lock: asyncio.Lock = asyncio.Lock()
        self.warm_up_stop_by_id: dict[str, Callable[[], Awaitable[None]]] = {}
        self.history: ProfileHistory = ProfileHistory(self.store)
        self.logins: LoginBook = LoginBook(self.store)
        self.login_trash: LoginTrash = LoginTrash(self.logins)
        self.passkeys: PasskeyDesk = PasskeyDesk(self.logins)
        self.saved_passwords: SavedPasswordDesk = SavedPasswordDesk(self.logins)
        self.shared_folder: SharedFolder = SharedFolder(self.store)
        self.sleep_guard: SleepGuard = SleepGuard()
        self.state_by_id: dict[str, RuntimeState] = {}
        self.listeners: list[Callable[[ProfileEvent], None]] = []
        self.deletion_listeners: list[Callable[[], None]] = []
        self.tab_interval_s: float = 1.0
        self.tab_settle_s: float = 0.3
        self.check_concurrency: int = 20
        self.rotate_interval_s: float = 3.0
        self.rotate_wait_s: float = 30.0
        self.rotate_limit: int = 3
        self.rotation_lock_by_proxy: dict[str, asyncio.Lock] = {}
        self.hides_files: bool = False
        self.throwaway_idle_s: float = 600.0
        self.throwaway_interval_s: float = 60.0
        self.trash_interval_s: float = 3600.0
        self.folder_wait_s: float = 0.2

    def _choose_default_browser(self):
        """
        Save Chromium as the default browser on the first start without Google Chrome and abs.
        """
        setup: ChromeSetup = ChromeSetup(self.store.settings)
        browser: BrowserKind = setup.determine_installed_browser()
        has_abs_build: bool = AbsInstallation().determine_target() is not None
        if browser is BrowserKind.CHROME or has_abs_build:
            return

        self.store.update_settings({'default_browser': browser})

    def _mark_automatic_browser(self):
        """
        Remember that the app has picked Chromium by itself, before Google Chrome comes.
        """
        settings: Settings = self.store.settings
        if (
                settings.default_browser is not BrowserKind.CHROMIUM
                or settings.is_browser_chosen
                or settings.is_chromium_automatic
                or ChromeSetup(settings).find_chrome_path()
        ):
            return

        try:
            self.store.update_settings({'is_chromium_automatic': True})

        except OSError as error:
            logger.warning('Automatic choice of Chromium not saved', error=str(error))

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
        state.changed_at = utc_now()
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

    def _tell_deleted(self):
        """
        Call the listeners after a profile is gone.
        """
        for listener in self.deletion_listeners:
            try:
                listener()

            except Exception:
                logger.exception('Deletion listener failed')
                continue

    def is_deleted(self, profile_id: str) -> bool:
        """
        Check if a profile is gone, or its browser closes to delete it.
        """
        if profile_id not in self.store.profile_by_id:
            return True

        return self.determine_state(profile_id).is_deleting

    def determine_status(self, profile_id: str) -> ProfileStatus:
        """
        Return the status of a profile.
        """
        return self.determine_state(profile_id).status

    async def wait_status(
        self,
        profile_id: str,
        statuses: set[ProfileStatus],
        timeout_s: float,
    ) -> bool:
        """
        Wait until a profile gets into one of the states, False when it did not in time.
        """
        events: asyncio.Queue[ProfileEvent] = asyncio.Queue()
        self.subscribe(events.put_nowait)
        try:
            async with asyncio.timeout(timeout_s):
                while self.determine_status(profile_id) not in statuses:
                    await events.get()

        except TimeoutError:
            return False

        finally:
            self.unsubscribe(events.put_nowait)

        return True

    def is_running(self, profile_id: str) -> bool:
        """
        Check if the browser of a profile is running.
        """
        return self.determine_status(profile_id) is ProfileStatus.RUNNING

    def is_open(self, profile_id: str) -> bool:
        """
        Check if the browser of a profile runs or starts.
        """
        status: ProfileStatus = self.determine_status(profile_id)

        return status in (ProfileStatus.STARTING, ProfileStatus.RUNNING)

    def list_open_profiles(
        self,
        proxy_id: str,
        except_id: str | None = None,
    ) -> list[Profile]:
        """
        Return the profiles of a proxy with an open browser, in this program or another one.
        """
        profiles: list[Profile] = [
            profile
            for profile in self.store.list_profiles()
            if profile.proxy_id == proxy_id
            and profile.profile_id != except_id
        ]

        return [
            profile
            for profile in profiles
            if self.is_open(profile.profile_id)
            or ChromeProcess(
                self.store.determine_browser_path(profile),
            ).is_running()
        ]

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
        return self.sticky.determine_proxy(profile)

    def is_exit_used(self, profile: Profile) -> bool:
        """
        Check if an open browser has the exit of a profile.
        """
        if not profile.proxy_id:
            return False

        open_ids: set[str] = {
            open_profile.profile_id
            for open_profile in self.list_open_profiles(profile.proxy_id)
        }
        if self.sticky.determine_login(profile).state is StickyState.ACTIVE:
            return profile.profile_id in open_ids

        return bool(open_ids)

    @contextmanager
    def hold_job(self) -> Iterator[None]:
        """
        Let a quit of the app cancel the current task and wait for its cleanup.
        """
        job: asyncio.Task[object] = asyncio.current_task()
        self.jobs.add(job)
        try:
            yield

        finally:
            self.jobs.discard(job)

    async def check_profile(self, profile_id: str) -> ProfileCheck:
        """
        Check what a page sees of a profile, on a copy of it without a window.
        """
        profile: Profile = self.store.get_profile(profile_id)
        with self.hold_job():
            return await self.checker.check(
                profile=profile,
                # A mobile proxy or one with a single connection can change the exit of an open
                # browser.
                is_exit_used=self.is_exit_used(profile),
            )

    def is_proxy_changed(self, profile: Profile) -> bool:
        """
        Check if the running browser of a profile goes out through another proxy than the saved one.
        """
        session: BrowserSession | None = self.get_session(profile.profile_id)
        if not session:
            return False

        try:
            return self.determine_proxy(profile)[0] != session.plan.proxy

        except ProxyNotFoundError:
            return False

    def is_restart_needed(self, profile: Profile) -> bool:
        """
        Check if the running browser of a profile started with other settings than it has now.
        """
        session: BrowserSession | None = self.get_session(profile.profile_id)
        if not session or session.closed.is_set():
            return False

        started: Profile = session.profile
        # A start on abs older than '159.0.8154.113-1' lowers the device table by itself.
        if profile.device_table > started.device_table:
            return True

        if any(
            getattr(started, name) != getattr(profile, name)
            for name in RESTART_FIELDS
        ):
            return True

        return self.is_proxy_changed(profile)

    async def check_proxy(
        self,
        proxy_id: str,
        is_watched: bool = True,
    ) -> ProxyEntry:
        """
        Check a saved proxy, a watched one also for an IP that changes by itself, and save it.
        """
        entry: ProxyEntry = self.store.get_proxy(proxy_id)
        proxy: Proxy = self.store.parse_proxy(entry)
        login: Proxy = proxy.take_port(proxy.port)
        check: ProxyCheck = await (
            self.locator.watch_proxy(login)
            if is_watched
            else self.locator.check_proxy(login)
        )
        current_entry: ProxyEntry = self.store.get_proxy(proxy_id)
        # Workaround: an edit of the address during the check, the result is of the old proxy.
        if self.store.parse_proxy(current_entry) != proxy:
            return current_entry

        if check.failure is ExitFailure.NO_TUNNEL:
            return current_entry.model_copy(update={'check': check})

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
        reason: str = ''
        async for raw_line in process.stdout:
            # The driver draws a bar of 80 characters: '|■■■■■■■■            |  10% of 168.4 MiB'.
            line: str = raw_line.decode(errors='replace').rpartition('|')[2].strip()
            if not line:
                continue

            error_line: re.Match[str] | None = re.match(
                pattern=DRIVER_ERROR_PATTERN,
                string=line,
            )
            if error_line:
                reason = error_line[1]
            logger.info('Chromium download', line=line)
        if await process.wait():
            if re.search(pattern=OFFLINE_ERROR_PATTERN, string=reason):
                reason = 'The site of Chromium is not reachable, check the internet'

            raise BrowserUnavailableError(reason or 'The download failed, see the log')

        logger.info('Chromium downloaded')

    def _raise_if_open(self, entry: ProxyEntry, profile_id: str | None):
        """
        Raise when a new IP of a proxy would change it in other open profiles.
        """
        open_profiles: list[Profile] = self.list_open_profiles(
            proxy_id=entry.proxy_id,
            except_id=profile_id,
        )
        if open_profiles:
            raise ExitUnavailableError(
                EXIT_TEXT_BY_FAILURE[ExitFailure.BUSY].format(
                    proxy=self.sticky.describe_proxy(entry),
                    users=self.exit_renewal.join_names(open_profiles),
                ),
                failure=ExitFailure.BUSY,
            )

    async def _open_rotation_link(self, entry: ProxyEntry) -> float | None:
        """
        Open the link that changes the IP of a proxy, return how long it asks to wait before that.
        """
        timeout: aiohttp.ClientTimeout = aiohttp.ClientTimeout(total=30.0)
        reason: str = 'does not answer'
        try:
            async with aiohttp.ClientSession(timeout=timeout) as client:
                async with client.get(entry.rotate_url) as answer:
                    # Coronium: one change a minute, 'Retry-After: 42' before that.
                    raw_wait_s: str = answer.headers.get('Retry-After', '')
                    if answer.status == 429 and raw_wait_s.isdigit():
                        return min(float(raw_wait_s), 120.0)

                    if answer.status == 429:
                        return 60.0

                    if answer.ok:
                        return None

                    reason = f'answered {answer.status}'

        except (aiohttp.ClientError, TimeoutError) as error:
            # InvalidUrlClientError: 'http://modem.example:x/change?key=token - host or port'.
            logger.warning('Rotation link failed', error=type(error).__name__)

        raise ExitUnavailableError(
            f'The link that changes the IP of {self.sticky.describe_proxy(entry)} {reason}.',
            failure=ExitFailure.NOT_CHANGED,
        )

    async def _change_ip(
        self,
        entry: ProxyEntry,
        profile_id: str | None,
        with_open_profiles: bool,
    ):
        """
        Open the rotation link of a proxy, again after the time that it asks for.
        """
        for attempt in range(self.rotate_limit):
            if not with_open_profiles:
                self._raise_if_open(entry=entry, profile_id=profile_id)
            wait_s: float | None = await self._open_rotation_link(entry)
            if wait_s is None:
                return

            if attempt + 1 < self.rotate_limit:
                await asyncio.sleep(wait_s)

        raise ExitUnavailableError(
            f'The link that changes the IP of {self.sticky.describe_proxy(entry)} takes no more '
            'changes now. Try again later.',
            failure=ExitFailure.NOT_CHANGED,
        )

    async def _wait_new_ip(
        self,
        proxy_id: str,
        old_ip: str | None,
    ) -> ProxyEntry:
        """
        Check a proxy until its exit IP is another one.
        """
        # The modem of a proxy answers the link first, then drops its connection for some seconds.
        started_at: float = monotonic()
        while True:
            entry: ProxyEntry = await self.check_proxy(
                proxy_id=proxy_id,
                is_watched=False,
            )
            check: ProxyCheck = entry.check or ProxyCheck(
                is_ok=False,
                error='its address changed',
            )
            if check.is_ok and check.geo.ip != old_ip:
                return entry

            if monotonic() - started_at > self.rotate_wait_s:
                break

            await asyncio.sleep(self.rotate_interval_s)

        failure: ExitFailure = ExitFailure.DEAD
        if check.is_ok:
            failure = ExitFailure.NOT_CHANGED
        text: str = EXIT_TEXT_BY_FAILURE[failure].format(
            proxy=self.sticky.describe_proxy(entry),
            reason=check.error,
            ip=old_ip,
        )

        raise ExitUnavailableError(text, failure=failure)

    async def rotate_proxy(
        self,
        proxy_id: str,
        profile_id: str | None = None,
        with_open_profiles: bool = False,
    ) -> ProxyEntry:
        """
        Open the rotation link of a mobile proxy, then check it until the exit IP changes.
        """
        entry: ProxyEntry = self.store.get_proxy(proxy_id)
        if not entry.rotate_url:
            raise StickySessionError(
                SINGLE_EXIT_TEXT.format(
                    proxy=self.sticky.describe_proxy(entry),
                ),
            )

        if not with_open_profiles:
            self._raise_if_open(entry=entry, profile_id=profile_id)
        lock: asyncio.Lock = self.rotation_lock_by_proxy.setdefault(
            proxy_id,
            asyncio.Lock(),
        )
        async with lock:
            entry = await self.check_proxy(
                proxy_id=proxy_id,
                is_watched=False,
            )
            old_ip: str | None = None
            if entry.check and entry.check.geo:
                old_ip = entry.check.geo.ip
            await self._change_ip(
                entry=entry,
                profile_id=profile_id,
                with_open_profiles=with_open_profiles,
            )

            entry = await self._wait_new_ip(proxy_id=proxy_id, old_ip=old_ip)
            for profile in self.list_open_profiles(proxy_id):
                if not self.is_proxy_changed(profile):
                    self.history.add_exit(
                        profile_id=profile.profile_id,
                        geo=entry.check.geo,
                    )

            return entry

    async def _renew_shared_exit(
        self,
        profile: Profile,
        with_open_profiles: bool,
    ) -> StickyStatus:
        """
        Change the IP of the modem of a profile and return it as the exit of the profile.
        """
        entry: ProxyEntry = await self.rotate_proxy(
            proxy_id=profile.proxy_id,
            profile_id=profile.profile_id,
            with_open_profiles=with_open_profiles,
        )
        self.sticky.save_check(
            profile_id=profile.profile_id,
            proxy=self.store.parse_proxy(entry),
            check=entry.check,
        )
        status: StickyStatus = self.sticky.describe(
            self.store.get_profile(profile.profile_id),
        )

        return status.model_copy(
            update={'current_exit': ExitWatcher.describe_exit(entry.check.geo)},
        )

    def _emit_exit_news(self, profile_id: str, text: str):
        """
        Emit news about the exit IP of a running profile.
        """
        report: ExitReport = self.sticky.watcher_by_id[profile_id].report
        if report.state is ExitState.CHANGED and not report.pages_stopped:
            self.history.add_exit(
                profile_id=profile_id,
                geo=self.sticky.watcher_by_id[profile_id].geo,
            )
        self._emit(
            profile_id=profile_id,
            status=ProfileStatus.RUNNING,
            message=text,
        )

    async def accept_exit(self, profile_id: str):
        """
        Let the stopped pages of a running profile go on with its new exit IP.
        """
        await self.sticky.accept_exit(
            profile_id=profile_id,
            on_news=self._emit_exit_news,
        )

    async def renew_exit(
        self,
        profile_id: str,
        with_open_profiles: bool = False,
        keep_one_ip: bool = False,
    ) -> StickyStatus:
        """
        Give a profile a new exit IP, a running browser keeps its old one unless it is of a modem.
        """
        profile: Profile = self.store.get_profile(profile_id)
        entry: ProxyEntry | None = self.store.proxy_by_id.get(
            profile.proxy_id or '',
        )
        kind: FamilyKind | None = None
        if entry:
            kind = self.sticky.determine_kind(entry)
        if kind is FamilyKind.ROTATION:
            return await self._renew_shared_exit(
                profile=profile,
                with_open_profiles=with_open_profiles,
            )

        if kind is FamilyKind.SESSION and keep_one_ip:
            changes: dict[str, bool] = {
                'sticky_session': True,
                'replaces_session': not self.sticky.takes_session(entry),
            }
            profile = profile.model_copy(update=changes)
        await self.exit_renewal.renew(profile)

        return self.sticky.describe(self.store.get_profile(profile.profile_id))

    def _save_session_facts(self, session: BrowserSession):
        """
        Save the proxy check and the start time of a session.
        """
        profile_id: str = session.profile.profile_id
        if session.proxy_check:
            self.sticky.save_check(
                profile_id=profile_id,
                proxy=session.plan.proxy,
                check=session.proxy_check,
            )
        setup: ChromeSetup = ChromeSetup(self.store.settings)
        self.store.mark_started(
            profile_id=profile_id,
            device_table=setup.determine_device_table(
                self.store.get_profile(profile_id),
            ),
            headless=session.plan.headless,
            has_proxy=bool(session.plan.proxy),
        )
        self.history.add_start(
            plan=session.plan,
            proxy_check=session.proxy_check,
            browser_version=session.browser_version,
            started_at=session.started_at,
        )

    async def turn_passkeys(self, has_passkeys: bool | None):
        """
        Turn the passkeys of the vault on or off, in the open profiles too.
        """
        self.store.update_settings({'has_passkeys': has_passkeys})
        for state in list(self.state_by_id.values()):
            if not state.session:
                continue

            is_on: bool = await asyncio.to_thread(
                self.passkeys.is_on,
                state.session.profile.browser,
            )
            if is_on:
                await self.passkeys.attach(state.session)
            else:
                await self.passkeys.detach(state.session)

    async def turn_saved_passwords(self, takes_passwords: bool):
        """
        Take the passwords that people save in abs or leave them there, in the open profiles too.
        """
        self.store.update_settings({'takes_saved_passwords': takes_passwords})
        for state in list(self.state_by_id.values()):
            if not state.session:
                continue

            if takes_passwords:
                await self.saved_passwords.attach(state.session)
            else:
                await self.saved_passwords.detach(state.session)

    async def _close_unused(self, session: BrowserSession):
        """
        Close a browser whose start did not come to its end.
        """
        self.passkeys.forget(session)
        self.saved_passwords.forget(session)
        try:
            await Launcher.close(session)

        finally:
            self.history.add_stop(
                profile_id=session.profile.profile_id,
                started_at=session.started_at,
            )

    def _has_lasting_extensions(self, profile: Profile) -> bool:
        """
        Check if the browser of a profile installs its extensions only once.
        """
        features: AbsFeatures = AbsFeatures(self.store.settings)

        return (
            profile.browser is BrowserKind.ABS
            and EXTENSIONS_STAY_FEATURE in features.list_names()
        )

    async def _open_tabs(
        self,
        session: BrowserSession,
        launcher: Launcher,
        restore_tabs: bool,
        opens_pages: bool,
    ):
        """
        Save the start of a browser and open its tabs or its start pages.
        """
        profile: Profile = session.profile
        for warning in session.warnings:
            logger.warning(
                'Sites can notice the browser',
                profile=profile.name,
                warning=warning,
            )
        if not await asyncio.to_thread(self._has_lasting_extensions, profile):
            InstallPageGuard(
                context=session.context,
                user_data_dir=session.plan.user_data_dir,
                extension_paths=session.plan.extension_paths,
            ).attach()
        tabs: list[str] = []
        if restore_tabs and self.store.settings.restore_tabs:
            tabs = profile.tabs
        urls: list[str] = tabs or profile.start_urls
        if not opens_pages:
            session.left_tabs = profile.tabs
            urls = []
        self._save_session_facts(session)
        await launcher.keep_session_cookies(session)
        await self.passkeys.attach(session)
        await self.saved_passwords.attach(session)
        await launcher.open_pages(session=session, urls=urls)

    async def _launch(
        self,
        profile: Profile,
        headless: HeadlessMode,
        cdp: bool,
        restore_tabs: bool,
        opens_pages: bool,
        known_geo: GeoInfo | None,
        allow_own_ip: bool,
        muted: bool,
        allow_older_browser: bool,
        is_task: bool,
    ) -> BrowserSession:
        """
        Start the browser of a profile and open its tabs or its start pages.
        """
        profile = self.store.reload_profile(profile.profile_id)
        profile = await self.sticky.claim_steady_session(profile)
        # Trap: the claim looks for a home for seconds, a person can take the proxy away meanwhile.
        self.own_ip.check(profile=profile, allow_own_ip=allow_own_ip)
        proxy, last_geo = self.determine_proxy(profile)
        launcher: Launcher = Launcher(self.store.settings)
        headless = VirtualDisplay.determine_mode(headless)
        browser_path: Path = self.store.determine_browser_path(profile)
        await asyncio.to_thread(self.leftovers.delete_cookies_copy, profile)
        await asyncio.to_thread(self.shared_folder.apply, profile)
        await asyncio.to_thread(self.extension_updater.install_ready, profile)
        await asyncio.to_thread(
            self.extension_updater.catalog.renew_workers,
            profile,
        )
        extension_paths: list[str] = []
        if profile.extensions:
            extension_paths = self.store.list_extension_paths(profile)
        launch: Callable[..., Awaitable[BrowserSession]] = partial(
            launcher.launch,
            profile=profile,
            user_data_dir=browser_path,
            proxy=proxy,
            last_geo=last_geo,
            headless=headless,
            cdp=cdp,
            extension_paths=extension_paths,
            waits_for_person=headless is False,
            known_geo=known_geo,
            keeps_ip=self.sticky.keeps_ip(profile),
            muted=muted,
            allow_older_browser=allow_older_browser,
        )
        is_setting_needed: bool = (
            self.hides_files
            and not profile.throwaway
            and ChromeSetup.is_startup_setting_needed(browser_path)
        )
        try:
            if is_setting_needed:
                # Workaround: the setting for cookies without a date is on a page of chrome://,
                # and a server for others closes them. A profile gets it before its first client.
                first_session: BrowserSession = await launch()
                try:
                    await launcher.keep_session_cookies(first_session)

                finally:
                    await Launcher.close(first_session)
            session: BrowserSession = await launch(
                hides_files=self.hides_files,
                native_downloads=not self.hides_files,
                asks_for_files=headless is False and not is_task,
            )

        except GeoLookupError as error:
            login: StickyLogin = self.sticky.determine_login(profile)
            is_session: bool = (
                login.state is StickyState.ACTIVE
                and login.port is None
            )
            if not is_session or error.failure is not ExitFailure.BAD_LOGIN:
                raise

            provider: str = login.provider or proxy.host
            raise GeoLookupError(
                f'{error}. {provider}{SESSION_LOGIN_REFUSED}',
                failure=error.failure,
            ) from error

        except OpenOnComputerError as error:
            raise ProfileOpenElsewhereError(str(error)) from error

        except PlaywrightError as error:
            # A second Chrome of a folder opens a window in the first one and quits.
            if ChromeProcess(browser_path).is_running():
                raise ProfileOpenElsewhereError(
                    OPEN_ELSEWHERE_TEXT.format(profile=profile.name),
                ) from error

            raise

        # Trap: 'Stop' cancels this task at any await, and a browser that is open by then belongs
        # to nobody: the next start says 'Shop runs in another program'.
        try:
            is_old_back: bool = await asyncio.to_thread(
                self.extension_updater.settle,
                paths=extension_paths,
                opened_paths=session.plan.extension_paths,
            )
            if not is_old_back:
                await self._open_tabs(
                    session=session,
                    launcher=launcher,
                    restore_tabs=restore_tabs,
                    opens_pages=opens_pages,
                )
                return session

        except BaseException:
            await self._close_unused(session)
            raise

        # Google Chrome keeps an extension of DevTools off beside those of its switch.
        await Launcher.close(session)

        return await self._launch(
            profile=profile,
            headless=headless,
            cdp=cdp,
            restore_tabs=restore_tabs,
            opens_pages=opens_pages,
            known_geo=known_geo,
            allow_own_ip=allow_own_ip,
            muted=muted,
            allow_older_browser=allow_older_browser,
            is_task=is_task,
        )

    @staticmethod
    def _find_tabs(session: BrowserSession) -> list[str] | None:
        """
        Return the tabs for the next start, None for a closed window.
        """
        tabs: list[str] = session.list_tabs()
        if session.left_tabs is None:
            return tabs or None

        # The tab of a task stays when the person closes the last one of their own.
        if not session.context.pages:
            return None

        return session.left_tabs + [url for url in tabs if url not in session.left_tabs]

    async def _save_tabs(
        self,
        session: BrowserSession,
        saved_tabs: list[str],
    ) -> list[str]:
        """
        Save open tabs when they changed and return them.
        """
        tabs: list[str] | None = self._find_tabs(session)
        # Chrome closes a window tab by tab: 25 tabs are gone after 0.1 s.
        while tabs is not None and len(tabs) < len(saved_tabs):
            await asyncio.sleep(self.tab_settle_s)
            settled_tabs: list[str] | None = self._find_tabs(session)
            if settled_tabs == tabs:
                break

            tabs = settled_tabs
        if tabs is None or tabs == saved_tabs:
            return saved_tabs

        self.store.update_profile(profile_id=session.profile.profile_id, changes={'tabs': tabs})

        return tabs

    async def _move_folder(self, name: str, move: Callable[[], Moved]) -> Moved:
        """
        Move the folder of a profile, on Windows wait until other programs let its files go.
        """
        if sys.platform != 'win32':
            return move()

        # Windows answers 'Access is denied' while Chrome ends or a virus scanner reads a file.
        for _ in range(50):
            try:
                return move()

            except PermissionError:
                await asyncio.sleep(self.folder_wait_s)

        raise ProfileOpenElsewhereError(
            TRASHED_FOLDER_BUSY_TEXT.format(profile=name),
        )

    async def _move_to_trash(self, profile: Profile) -> str:
        """
        Move a profile whose browser is closed into the trash, delete its caches there.
        """
        profile_path: Path = self.store.determine_profile_path(profile)
        # Trap: the name of this folder comes from the path of the profile, gone after the move.
        await asyncio.to_thread(MetalCache(profile_path / BROWSER_DIR).delete)
        trash_id: str = await self._move_folder(
            name=profile.name,
            move=partial(self.trash.put, profile),
        )
        self._tell_deleted()
        await asyncio.to_thread(self.trash.shrink, trash_id)
        self.state_by_id.pop(profile.profile_id, None)

        return trash_id

    def _take_out(self, profile: Profile, is_cleanup: bool) -> Path | None:
        """
        Take a profile away for good, a cleanup leaves one that a person has kept meanwhile.
        """
        if is_cleanup:
            saved_profile: Profile = self.store.reload_profile(
                profile.profile_id,
            )
            if not saved_profile.throwaway:
                return None

        return self.trash.take_out(profile)

    async def _delete_files(self, profile: Profile, is_cleanup: bool):
        """
        Delete a profile whose browser is closed, with its folder and the proxy of a throwaway one.
        """
        profile_path: Path = self.store.determine_profile_path(profile)
        await asyncio.to_thread(MetalCache(profile_path / BROWSER_DIR).delete)
        deleted_path: Path | None = await self._move_folder(
            name=profile.name,
            move=partial(
                self._take_out,
                profile=profile,
                is_cleanup=is_cleanup,
            ),
        )
        if not deleted_path:
            return

        self._tell_deleted()
        self.store.delete_throwaway_proxies()
        # Chrome leaves thousands of files, deleting them here would stop every relay.
        await asyncio.to_thread(self.trash.remove, deleted_path)
        self.state_by_id.pop(profile.profile_id, None)

    async def _delete_throwaway(self, profile: Profile):
        """
        Delete a throwaway profile whose browser has closed, `throwaway_worker()` tries it again.
        """
        self.determine_state(profile.profile_id).is_opened_by_person = False
        try:
            await self._delete_files(profile=profile, is_cleanup=True)

        except (
            OSError,
            ProfileNotFoundError,
            ProfileOpenElsewhereError,
        ) as error:
            logger.warning('Throwaway profile not deleted', error=str(error))

    async def _finish_throwaway(
        self,
        session: BrowserSession,
        is_stopped: bool,
    ):
        """
        Delete a throwaway profile, a crash leaves the one of a person.
        """
        profile: Profile = session.profile
        state: RuntimeState = self.determine_state(profile.profile_id)
        if (
            is_stopped
            or not state.is_opened_by_person
            or not session.process.has_crashed()
        ):
            await self._delete_throwaway(profile)
            return

        state.is_opened_by_person = False
        logger.warning('Browser has crashed', profile=profile.name)
        self._emit(
            profile_id=profile.profile_id,
            status=ProfileStatus.STOPPED,
            message=BROWSER_CRASHED_TEXT,
        )

    async def _track_worker(
        self,
        session: BrowserSession,
        restore_tabs: bool,
        stop_count: int,
    ):
        """
        Save open tabs while the browser runs, then clean up after it closes.
        """
        profile_id: str = session.profile.profile_id
        saved_tabs: list[str] = session.profile.tabs
        was_windowless: bool = False
        while True:
            try:
                if restore_tabs:
                    saved_tabs = await self._save_tabs(
                        session=session,
                        saved_tabs=saved_tabs,
                    )

            except ProfileNotFoundError as error:
                logger.warning('Tabs are no longer saved', error=str(error))
                restore_tabs = False

            except Exception:
                logger.exception('Failed to save tabs', profile_id=profile_id)

            if session.closed.is_set():
                break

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
        self.sticky.stop_watch(profile_id)
        self.passkeys.forget(session)
        self.saved_passwords.forget(session)
        try:
            await Launcher.close(session)

        finally:
            self._emit(profile_id=profile_id, status=ProfileStatus.STOPPED, message='')
            self.history.add_stop(
                profile_id=profile_id,
                started_at=session.started_at,
            )
            if session.profile.throwaway and not state.is_restarting:
                await self._finish_throwaway(
                    session=session,
                    is_stopped=state.stop_count != stop_count,
                )

    def _raise_if_stopped(self, profile: Profile, stop_count: int):
        """
        Raise when a profile was stopped while its start waited.
        """
        if self.determine_state(profile.profile_id).stop_count != stop_count:
            raise ProfileStartCancelledError(
                f'Profile {profile.name} was stopped before it started',
            )

    async def end_warm_up(self, profile_id: str):
        """
        End the warm-up of a profile and close its browser for somebody else.
        """
        stop_warm_up: Callable[[], Awaitable[None]] | None = (
            self.warm_up_stop_by_id.get(profile_id)
        )
        if stop_warm_up:
            await stop_warm_up()

    async def start(
        self,
        profile_id: str,
        headless: HeadlessMode = False,
        cdp: bool = False,
        restore_tabs: bool = True,
        opens_pages: bool = True,
        known_geo: GeoInfo | None = None,
        allow_own_ip: bool = False,
        is_warm_up: bool = False,
        allow_older_browser: bool = False,
        is_task: bool = False,
    ) -> BrowserSession:
        """
        Start the browser of a profile, with its tabs or without, in the country of `known_geo`.
        """
        profile: Profile = self.store.get_profile(profile_id)
        if not is_warm_up:
            await self.end_warm_up(profile.profile_id)
        state: RuntimeState = self.determine_state(profile.profile_id)
        stop_count: int = state.stop_count
        async with state.lock:
            self._raise_if_stopped(
                profile=profile,
                stop_count=stop_count,
            )
            if state.session and not state.session.closed.is_set():
                raise ProfileAlreadyRunningError(
                    f'Profile {profile.name} is running already',
                )

            if state.tracker:
                await asyncio.shield(state.tracker)
            self._raise_if_stopped(
                profile=profile,
                stop_count=stop_count,
            )
            # Workaround: a reset of the data changes the profile while this start waits here, and
            # a throwaway one is gone together with its last browser.
            profile = self.store.get_profile(profile.profile_id)
            self._emit(
                profile_id=profile.profile_id,
                status=ProfileStatus.STARTING,
                message='',
            )
            state.launch = asyncio.create_task(
                self._launch(
                    profile=profile,
                    headless=headless,
                    cdp=cdp,
                    restore_tabs=restore_tabs,
                    opens_pages=opens_pages,
                    known_geo=known_geo,
                    allow_own_ip=allow_own_ip,
                    muted=is_warm_up,
                    allow_older_browser=allow_older_browser,
                    is_task=is_task,
                ),
            )
            try:
                session: BrowserSession = await state.launch

            except asyncio.CancelledError:
                launch: asyncio.Task[BrowserSession] = state.launch
                try:
                    # Trap: 'Task.cancel()' does not reach a launch that has just ended, its open
                    # browser belongs to nobody then.
                    if not launch.cancelled() and not launch.exception():
                        await self._close_unused(launch.result())

                finally:
                    self._emit(
                        profile_id=profile.profile_id,
                        status=ProfileStatus.STOPPED,
                        message='',
                    )
                if asyncio.current_task().cancelling():
                    raise

                raise ProfileStartCancelledError(
                    f'Profile {profile.name} was stopped while it started',
                ) from None

            except ExitMovedError:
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

            finally:
                state.launch = None

            state.session = session
            state.tracker = asyncio.create_task(
                self._track_worker(
                    session=session,
                    restore_tabs=restore_tabs,
                    stop_count=stop_count,
                ),
            )
            self.sticky.start_watch(
                session=session,
                on_news=self._emit_exit_news,
            )
            self._emit(
                profile_id=profile.profile_id,
                status=ProfileStatus.RUNNING,
                message=session.cdp_url or '',
            )

        return session

    async def open_session(
        self,
        profile_id: str,
        headless: HeadlessMode,
        restore_tabs: bool,
        allow_own_ip: bool = False,
        allow_older_browser: bool = False,
    ) -> OpenedSession:
        """
        Return the running browser of a profile, starting it with a CDP port when it is closed.
        """
        try:
            session: BrowserSession = await self.start(
                profile_id=profile_id,
                headless=headless,
                cdp=True,
                restore_tabs=restore_tabs,
                allow_own_ip=allow_own_ip,
                allow_older_browser=allow_older_browser,
            )

        except ProfileOpenElsewhereError:
            raise

        except ProfileAlreadyRunningError:
            return OpenedSession(
                session=self.get_session(profile_id),
                is_new=False,
            )

        return OpenedSession(session=session, is_new=True)

    @staticmethod
    async def _close(state: RuntimeState):
        """
        Close the browser of a profile, one that still starts too, and wait for the cleanup.
        """
        if state.launch:
            state.launch.cancel()
            await asyncio.wait([state.launch])
        if state.session:
            state.session.closed.set()
        if state.tracker:
            await asyncio.shield(state.tracker)

    async def stop(self, profile_id: str, is_restarting: bool = False):
        """
        Close the browser of a profile and cancel the starts that wait for it.
        """
        state: RuntimeState = self.determine_state(profile_id)
        state.stop_count += 1
        state.is_restarting = is_restarting
        try:
            await self._close(state)

        finally:
            state.is_restarting = False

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

    async def _wait_browser_exit(
        self,
        profile: Profile,
        browser_path: Path,
        was_open: bool,
    ):
        """
        Wait until no browser runs in a folder, close one that has started meanwhile.
        """
        state: RuntimeState = self.determine_state(profile.profile_id)
        if state.session:
            was_open = True
            await self._close(state)
        # Chrome takes its lock away a moment after the window of a stopped profile closes.
        for _ in range(30 if was_open else 1):
            if not ChromeProcess(browser_path).is_running():
                return

            await asyncio.sleep(0.1)

        raise ProfileOpenElsewhereError(
            OPEN_ELSEWHERE_TEXT.format(profile=profile.name),
        )

    @asynccontextmanager
    async def _hold_browser(
        self,
        profile_id: str,
    ) -> AsyncIterator[BrowserSession | None]:
        """
        Let nothing start, reset or delete a profile and return its open browser.
        """
        state: RuntimeState = self.determine_state(profile_id)
        with self.hold_job():
            async with state.lock:
                if state.session and not state.session.closed.is_set():
                    yield state.session
                    return

                if state.tracker:
                    await asyncio.shield(state.tracker)
                profile: Profile = self.store.get_profile(profile_id)
                await self._wait_browser_exit(
                    profile=profile,
                    browser_path=self.store.determine_browser_path(profile),
                    was_open=state.tracker is not None,
                )
                try:
                    yield None

                except (CookiesLockedError, VisitsLockedError) as error:
                    raise ProfileOpenElsewhereError(str(error)) from error

    @asynccontextmanager
    async def hold_closed(self, profile_id: str) -> AsyncIterator[Profile]:
        """
        Keep a closed profile closed while its files leave for another computer.
        """
        async with self._hold_browser(profile_id) as session:
            profile: Profile = self.store.get_profile(profile_id)
            if session:
                raise ProfileOpenError(
                    OPEN_PROFILE_EXPORT_TEXT.format(profile=profile.name),
                )

            yield profile

    async def read_cookies(
        self,
        profile_id: str,
        site: str | None = None,
    ) -> ProfileCookies:
        """
        Read the cookies of a profile or only those of a site, a closed profile stays closed.
        """
        profile: Profile = self.store.get_profile(profile_id)
        site_filter: SiteFilter | None = None
        if site:
            site_filter = SiteFilter({CookieFileParser().parse_site(site)})
        async with self._hold_browser(profile.profile_id) as session:
            read_cookies: ProfileCookies = await self.cookie_jar.read(
                profile=self.store.get_profile(profile.profile_id),
                session=session,
            )
        logger.info(
            'Cookies read',
            profile=profile.name,
            count=len(read_cookies.cookies),
        )
        if site_filter:
            return site_filter.narrow(read_cookies)

        return read_cookies

    async def save_cookies(
        self,
        profile_id: str,
        parsed: ParsedCookies,
        replace: bool = False,
    ) -> SavedCookies:
        """
        Save the cookies of a file in a profile, `replace` deletes the old ones of their sites.
        """
        profile: Profile = self.store.get_profile(profile_id)
        if not parsed.cookies:
            return SavedCookies(saved=0, skipped=parsed.skipped)

        self.importing_ids.append(profile.profile_id)
        try:
            async with self._hold_browser(profile.profile_id) as session:
                saved: SavedCookies = await self.cookie_jar.save(
                    profile=self.store.get_profile(profile.profile_id),
                    session=session,
                    parsed=parsed,
                    replace=replace,
                )

        finally:
            self.importing_ids.remove(profile.profile_id)
        logger.info(
            'Cookies saved',
            profile=profile.name,
            count=saved.saved,
            skipped=len(saved.skipped),
        )
        if saved.saved:
            self.history.add_cookies(
                profile_id=profile.profile_id,
                cookie_count=saved.saved,
            )

        return saved

    async def save_visits(
        self,
        profile_id: str,
        parsed: ParsedVisits,
    ) -> SavedVisits:
        """
        Add the browsing history of another browser to a closed profile.
        """
        profile: Profile = self.store.get_profile(profile_id)
        saved_count: int = 0
        self.importing_ids.append(profile.profile_id)
        try:
            async with self._hold_browser(profile.profile_id) as session:
                if session:
                    raise ProfileOpenError(
                        OPEN_PROFILE_VISITS_TEXT.format(profile=profile.name),
                    )

                if parsed.visits:
                    saved_count = await self.browsing_history.save(
                        profile=self.store.get_profile(profile.profile_id),
                        visits=parsed.visits,
                    )

        finally:
            self.importing_ids.remove(profile.profile_id)
        logger.info(
            'Browsing history saved',
            profile=profile.name,
            count=saved_count,
        )
        if saved_count:
            self.history.add_visits(
                profile_id=profile.profile_id,
                visit_count=saved_count,
            )

        return SavedVisits(
            saved=saved_count,
            known=len(parsed.visits) - saved_count,
            old=parsed.old_count,
            wrong=parsed.wrong_count,
        )

    async def reset_browser_data(
        self,
        profile_id: str,
        seed: int | None = None,
        keep_exit: bool = False,
    ) -> ExitChange:
        """
        Close the browser of a profile, delete its data and tabs, take a new exit and a new seed.
        """
        profile: Profile = self.store.get_profile(profile_id)
        state: RuntimeState = self.determine_state(profile.profile_id)
        profile_path: Path = self.store.determine_profile_path(profile)
        browser_path: Path = profile_path / BROWSER_DIR
        was_open: bool = bool(state.session or state.launch)
        # Workaround: a start holds the lock for up to 45 s while a slow proxy is checked.
        await self.stop(profile.profile_id)
        async with state.lock:
            await self._wait_browser_exit(
                profile=profile,
                browser_path=browser_path,
                was_open=was_open,
            )
            await asyncio.to_thread(MetalCache(browser_path).delete)
            await asyncio.to_thread(self.leftovers.delete_cookies_copy, profile)
            profile = self.store.get_profile(profile.profile_id)
            changes: dict[str, object] = {}
            if seed is not None:
                changes = self.store.generate_fingerprint_changes(
                    profile=profile,
                    seed=seed,
                )
            with self.exit_renewal.hold_change(
                profile=profile,
                keep_exit=keep_exit,
            ) as (exit_change, exit_changes):
                old_path: Path | None = self.store.detach_browser_data(
                    profile_id=profile.profile_id,
                    changes=changes | exit_changes,
                )
            self.history.add_reset(profile.profile_id)
        if old_path:
            await asyncio.to_thread(self._delete_folder, old_path)

        return exit_change

    async def _close_and_delete(
        self,
        profile: Profile,
        state: RuntimeState,
        is_cleanup: bool,
        is_forever: bool,
    ) -> str | None:
        """
        Close the browser of a profile and take it out of the list.
        """
        was_open: bool = bool(state.session or state.launch)
        await self.stop(profile.profile_id)
        async with state.lock:
            await self._wait_browser_exit(
                profile=profile,
                browser_path=self.store.determine_browser_path(profile),
                was_open=was_open,
            )
            if profile.profile_id not in self.store.profile_by_id:
                return None

            if is_cleanup:
                profile = self.store.reload_profile(profile.profile_id)
            if is_cleanup and not profile.throwaway:
                return None

            if not profile.throwaway and not is_forever:
                return await self._move_to_trash(profile)

            await self._delete_files(profile=profile, is_cleanup=is_cleanup)

            return None

    async def delete_profile(
        self,
        profile_id: str,
        is_cleanup: bool = False,
        is_forever: bool = False,
    ) -> str | None:
        """
        Close the browser of a profile and move it into the trash, None when it is gone for good.
        """
        profile: Profile = self.store.get_profile(profile_id)
        state: RuntimeState = self.determine_state(profile.profile_id)
        state.is_deleting = True
        try:
            return await self._close_and_delete(
                profile=profile,
                state=state,
                is_cleanup=is_cleanup,
                is_forever=is_forever,
            )

        finally:
            state.is_deleting = False

    async def restore_profile(self, reference: str) -> RestoredProfile:
        """
        Take a deleted profile back from the trash.
        """
        trashed: TrashedProfile = self.trash.get_profile(reference)
        async with self.determine_state(trashed.trash_id).lock:
            return await self._move_folder(
                name=trashed.name,
                move=partial(self.trash.restore, trashed.trash_id),
            )

    def _is_idle(self, profile: Profile) -> bool:
        """
        Check if a profile has had no browser for a time, another program can have made it just now.
        """
        state: RuntimeState = self.determine_state(profile.profile_id)
        used_at: datetime = (
            state.changed_at
            or profile.last_started_at
            or profile.created_at
        )
        idle_s: float = (utc_now() - used_at).total_seconds()

        return idle_s >= self.throwaway_idle_s and not self.is_open(
            profile.profile_id,
        )

    async def _delete_idle_throwaways(self):
        """
        Delete the throwaway profiles without a browser, also those that a crash has left.
        """
        for profile in self.store.list_profiles():
            if not profile.throwaway or not self._is_idle(profile):
                continue

            state: RuntimeState = self.determine_state(profile.profile_id)
            if state.is_opened_by_person and profile.last_started_at:
                continue

            try:
                await self.delete_profile(
                    profile_id=profile.profile_id,
                    is_cleanup=True,
                )

            except (
                OSError,
                ProfileNotFoundError,
                ProfileOpenElsewhereError,
            ) as error:
                logger.warning('Throwaway profile not deleted', error=str(error))
                continue

        self.store.delete_throwaway_proxies()

    async def take_outside_changes(self) -> bool:
        """
        Take what a script or a command has changed in the data folder, False when it is nothing.
        """
        stamp_by_path: dict[Path, FileStamp] = await asyncio.to_thread(
            self.store.read_stamps,
        )
        self.store.take_outside_changes(
            stamp_by_path=stamp_by_path,
            open_ids=set(filter(self.is_open, self.state_by_id)),
        )
        is_changed: bool = self.store.has_outside_changes
        self.store.has_outside_changes = False

        return is_changed

    async def throwaway_worker(self):
        """
        Delete the throwaway profiles that nobody opens.
        """
        while True:
            try:
                await self._delete_idle_throwaways()

            except Exception:
                logger.exception('Failed to delete throwaway profiles')

            await asyncio.sleep(self.throwaway_interval_s)

    async def trash_worker(self):
        """
        Delete the profiles for good whose days in the trash are over.
        """
        while True:
            try:
                count: int = await asyncio.to_thread(self.trash.clean)
                if count:
                    logger.info('Old deleted profiles are gone for good', count=count)

            except Exception:
                logger.exception('Failed to clean the trash')

            try:
                await asyncio.to_thread(self.login_trash.clean)

            except VAULT_ERRORS as error:
                logger.debug('Deleted logins stay until the logins open', error=str(error))

            await asyncio.sleep(self.trash_interval_s)

    async def stop_all(self):
        """
        Close every running browser and end the jobs that have a browser of their own.
        """
        jobs: list[asyncio.Task[object]] = list(self.jobs)
        for job in jobs:
            job.cancel()
        running_ids: list[str] = [
            profile_id
            for profile_id, state in self.state_by_id.items()
            if state.tracker or state.launch
        ]
        await asyncio.gather(
            *(self.stop(profile_id) for profile_id in running_ids),
        )
        if jobs:
            await asyncio.wait(jobs)
        await TunnelPool.close_all()
