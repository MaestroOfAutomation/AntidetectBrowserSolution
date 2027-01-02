import asyncio
import time
from collections.abc import Callable, Iterable
from pathlib import Path

import aiohttp
from loguru import logger

from antidetect import __version__
from antidetect.abs_install import AbsInstallation, AbsInstallError
from antidetect.agents.structures import AgentWork
from antidetect.ai.agent import Agent
from antidetect.ai.page_drivers import PageDrivers
from antidetect.ai.service import AiService
from antidetect.ai.start_planner import StartPlanner
from antidetect.ai.structures import AiRun
from antidetect.browser import BrowserUnavailableError, ChromeSetup
from antidetect.constants import (
    HEADLESS_TRACE_WARNING,
    LOGS_DIR,
    OLD_GUI_LOGS,
    UPDATE_LOG_FILE,
)
from antidetect.gui.autosave import Autosave, TypedSaves
from antidetect.gui.changelog import Changelog
from antidetect.gui.constants import (
    BROWSER_TITLE_BY_KIND,
    LOG_LINES_LIMIT,
    SILENT_FAILURES,
    WINDOWLESS_PROFILES_TEXT,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.page_screens import PageScreens
from antidetect.gui.table_columns import ColumnBook
from antidetect.gui.tunnel_setup import TunnelSetup
from antidetect.install import Installation
from antidetect.launcher import BrowserSession
from antidetect.manager import ProfileEvent, ProfileManager, RuntimeState
from antidetect.proxy_family import ProxyFamilies
from antidetect.structures import (
    AbsBuild,
    AbsProgress,
    AbsRelease,
    BrowserKind,
    ExitReport,
    ExitState,
    Profile,
    ProfileStatus,
    ProxyEntry,
)
from antidetect.warm_up.planner import WarmUpPlanner
from antidetect.warm_up.service import WarmUpService
from antidetect.warm_up.structures import WarmUpRun, WarmUpStatus

DOWNLOAD_ERRORS: tuple[type[Exception], ...] = (
    AbsInstallError,
    BrowserUnavailableError,
    OSError,
)


class GuiState:
    """
    State shared by every open GUI tab.
    """

    def __init__(self, manager: ProfileManager):
        self.manager: ProfileManager = manager
        manager.passkeys.translate = say
        self.families: ProxyFamilies = ProxyFamilies(manager)
        self.ai: AiService = AiService(manager)
        self.screens: PageScreens = PageScreens(self.ai.drivers)
        self.planner: StartPlanner = StartPlanner(self.ai)
        self.warm_up: WarmUpService = WarmUpService(
            manager=manager,
            has_task=self.ai.has_run,
        )
        self.warm_up_planner: WarmUpPlanner = WarmUpPlanner(self.warm_up)
        self.version: int = 0
        self.is_local: bool = True
        self.log_lines: list[str] = []
        self.log_count: int = 0
        self.checking_proxy_ids: set[str] = set()
        self.proxy_checks: list[asyncio.Task[list[ProxyEntry | None]]] = []
        self.proxy_check_total: int = 0
        self.checking_profile_ids: set[str] = set()
        self.child_check_by_proxy: dict[str, asyncio.Task[None]] = {}
        self.queued_profile_ids: set[str] = set()
        self.waiting_profile_ids: set[str] = set()
        self.restarting_profile_ids: set[str] = set()
        self.renewing_profile_ids: set[str] = set()
        self.problem_by_profile: dict[str, str] = {}
        self.settled_run_ids: set[str] = set()
        self.draft_by_run: dict[str, str] = {}
        self.draft_by_profile: dict[str, Profile] = {}
        self.autosaves: list[Autosave] = []
        self.task_saves: list[Callable[[], None]] = []
        self.typed_saves: TypedSaves = TypedSaves()
        self.installation: Installation = Installation()
        self.latest_version: str | None = None
        self.changelog: Changelog = Changelog(manager.store.data_path)
        self.column_book: ColumnBook = ColumnBook(manager.store.data_path)
        self.changelog_load: asyncio.Task[None] | None = None
        self.updated_to: str | None = None
        self.newer_version: str | None = None
        self.reopen_ids: list[str] = []
        self.abs_installation: AbsInstallation = AbsInstallation()
        self.abs_target: str | None = self.abs_installation.determine_target()
        self.abs_release: AbsRelease | None = None
        self.abs_checked_at: float | None = None
        self.google_parts_at: float | None = None
        self.abs_update_version: str | None = None
        self.is_abs_installing: bool = False
        self.tunnel: TunnelSetup = TunnelSetup(
            store=manager.store,
            on_changed=self.mark_changed,
        )
        self.download_by_browser: dict[BrowserKind, asyncio.Task[None]] = {}
        self.download_error_by_browser: dict[BrowserKind, str] = {}
        manager.subscribe(self.on_profile_event)
        logger.add(
            self.write_log,
            level='INFO',
            format='{time:HH:mm:ss} {level:<7} {message} {extra}',
            diagnose=False,
        )

    @property
    def update_log_path(self) -> Path:
        """
        Return the log of the last update that the app ran by itself.
        """
        return self.manager.store.data_path / LOGS_DIR / UPDATE_LOG_FILE

    @property
    def newest_version(self) -> str:
        """
        Return the newest version of the app that is known to be out.
        """
        return self.latest_version or __version__

    @property
    def is_changelog_loading(self) -> bool:
        """
        Check if GitHub is asked for the changes of the versions now.
        """
        load: asyncio.Task[None] | None = self.changelog_load

        return load is not None and not load.done()

    def list_old_logs(self) -> list[Path]:
        """
        Return the logs of versions before 3.0.2.
        """
        logs_path: Path = self.manager.store.data_path / LOGS_DIR

        return list(logs_path.glob(OLD_GUI_LOGS))

    def mark_changed(self):
        """
        Make every open tab redraw its tables.
        """
        self.version += 1

    def remember_abs_release(self, release: AbsRelease | None):
        """
        Keep the newest release of abs and offer it when it is newer than the downloaded build.
        """
        self.abs_release = release
        self.abs_checked_at = time.time()
        self.abs_update_version = None
        # 'abs_path' can lead to an older build in the folder of ABS: an update deletes such.
        if self.manager.store.settings.abs_path:
            return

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

    async def _find_latest_version(self):
        """
        Remember the version on PyPI when it is newer than the running one.
        """
        version: str = await self.installation.fetch_latest_version()
        if self.installation.is_newer(version):
            self.latest_version = version

    async def _load_changelog(self):
        """
        Load the changes from GitHub, a version that only they name can be on PyPI now.
        """
        await self.changelog.fetch()
        if self.changelog.list_releases(after=self.newest_version):
            try:
                await self._find_latest_version()

            except (aiohttp.ClientError, TimeoutError) as error:
                logger.warning('Failed to check for a new version', error=str(error))

    def load_changelog(self):
        """
        Load the changes from GitHub unless that goes on already.
        """
        if not self.is_changelog_loading:
            self.changelog_load = asyncio.create_task(self._load_changelog())

    def refresh_changelog(self):
        """
        Load the changes from GitHub when they are old or do not name the newest version.
        """
        if self.changelog.is_due(self.newest_version):
            self.load_changelog()

    async def check_version(self):
        """
        Remember the version on PyPI when it is newer than the running one, with its changes.
        """
        await self._find_latest_version()
        if not self.changelog.names(self.newest_version):
            self.refresh_changelog()

    async def install_latest_abs(self) -> AbsBuild:
        """
        Download the newest release of abs and ask GitHub for it when no check has found it yet.
        """
        if not self.abs_release:
            release: AbsRelease | None = await self.abs_installation.fetch_latest_release()
            self.remember_abs_release(release)

        if not self.abs_release:
            raise AbsInstallError('GitHub has no build of ABS for this computer yet')

        return await self.install_abs_release(self.abs_release)

    def is_abs_available(self) -> bool:
        """
        Check if GitHub has a build of abs for this computer or the user has an own one.
        """
        return bool(self.abs_target or self.manager.store.settings.abs_path)

    def list_windowless_browsers(self) -> frozenset[BrowserKind]:
        """
        Return the browsers in use that hide from sites that they run without a window.
        """
        setup: ChromeSetup = ChromeSetup(self.manager.store.settings)

        return frozenset(
            browser
            for browser in BrowserKind
            if setup.is_headless_hidden(Profile(name='', browser=browser))
        )

    def describe_windowless(self, profiles: list[Profile]) -> str:
        """
        Describe which browsers sites would recognize without a window, empty when none.
        """
        setup: ChromeSetup = ChromeSetup(self.manager.store.settings)
        names: list[str] = [
            profile.name
            for profile in profiles
            if not setup.is_headless_hidden(profile)
        ]
        if not names:
            return ''

        if len(names) == len(profiles):
            return say(HEADLESS_TRACE_WARNING)

        return say(WINDOWLESS_PROFILES_TEXT, names=Formatter.names(names))

    def determine_default_browser(self) -> BrowserKind:
        """
        Return the browser of new profiles, also abs that downloads at their first start.
        """
        setup: ChromeSetup = ChromeSetup(self.manager.store.settings)

        return setup.determine_default_browser(can_download=True)

    def can_download(self, browser: BrowserKind) -> bool:
        """
        Check if the app can download a browser that is missing.
        """
        if browser is BrowserKind.CHROMIUM:
            return True

        if browser is not BrowserKind.ABS or self.manager.store.settings.abs_path:
            return False

        return bool(self.abs_target)

    def is_download_needed(self, browser: BrowserKind) -> bool:
        """
        Check if a browser is missing and the app can download it.
        """
        if not self.can_download(browser):
            return False

        return bool(
            ChromeSetup(self.manager.store.settings).check_browser(browser),
        )

    def is_downloading(self, browser: BrowserKind) -> bool:
        """
        Check if a browser downloads now, for a profile or by the daily update.
        """
        if browser is BrowserKind.ABS:
            return self.is_abs_installing or browser in self.download_by_browser

        return browser in self.download_by_browser

    def generate_download_text(self, browser: BrowserKind) -> str:
        """
        Generate the state of a download: 'Downloading abs, 45 of 151 MB', 'Unpacking'.
        """
        progress: AbsProgress = self.abs_installation.progress
        title: str = BROWSER_TITLE_BY_KIND[browser]
        if browser is not BrowserKind.ABS:
            return say('Downloading {title}', title=title)

        if not progress.total_bytes:
            return say_finished(progress.stage) or say('Downloading {title}', title=title)

        done_mb: float = progress.done_bytes / 1_000_000
        total_mb: float = progress.total_bytes / 1_000_000

        return say(
            'Downloading {title}, {done_mb} of {total_mb} MB',
            title=title,
            done_mb=f'{done_mb:.0f}',
            total_mb=f'{total_mb:.0f}',
        )

    def generate_wait_text(self, profile: Profile) -> str:
        """
        Generate the download that a start waits for: 'Downloading Mihomo, 12 of 23 MB'.
        """
        if (
            self.tunnel.download
            and self.tunnel.is_missing(profile.proxy_id)
            and not self.is_download_needed(profile.browser)
        ):
            return self.tunnel.generate_progress_text()

        return self.generate_download_text(profile.browser)

    async def _download_browser(self, browser: BrowserKind):
        """
        Download a browser, redraw every tab before and after and keep why it did not work.
        """
        self.download_error_by_browser.pop(browser, None)
        self.mark_changed()
        try:
            if browser is BrowserKind.ABS:
                await self.install_latest_abs()
            else:
                await self.manager.install_chromium()

        except DOWNLOAD_ERRORS as error:
            reason: str = Formatter.error_text(error)
            self.download_error_by_browser[browser] = f'{reason}. Try again.'
            raise

        finally:
            self.download_by_browser.pop(browser, None)
            self.mark_changed()

    async def ensure_browser(self, browser: BrowserKind):
        """
        Download a missing browser, or wait for its download that runs already.
        """
        if not self.is_download_needed(browser):
            return

        download: asyncio.Task[None] | None = self.download_by_browser.get(
            browser,
        )
        if download and download.cancelling():
            # Trap: a stopped 'asyncio.to_thread()' unpacks ABS to its end, and then the browser is
            # there.
            await asyncio.wait([download])
            await self.ensure_browser(browser)
            return

        if not download:
            download = asyncio.create_task(self._download_browser(browser))
            self.download_by_browser[browser] = download
        await asyncio.wait([download])
        if download.cancelled():
            title: str = BROWSER_TITLE_BY_KIND[browser]
            raise BrowserUnavailableError(f'The download of {title} was stopped')

        download.result()

    def cancel_download(self, browser: BrowserKind):
        """
        Stop the running download of a browser.
        """
        download: asyncio.Task[None] | None = self.download_by_browser.get(
            browser,
        )
        if download:
            download.cancel()

    def _list_pending_ids(self) -> tuple[set[str], ...]:
        """
        Return the profiles that start after others, after a download or after their own stop.
        """
        return (
            self.queued_profile_ids,
            self.waiting_profile_ids,
            self.restarting_profile_ids,
        )

    def cancel_starts(self, profile_ids: Iterable[str]):
        """
        Forget the starts of profiles that have no browser yet.
        """
        for pending_ids in self._list_pending_ids():
            pending_ids.difference_update(profile_ids)
        self.mark_changed()

    def is_closing(self, profile_id: str) -> bool:
        """
        Check if the browser of a profile is asked to close and still runs.
        """
        runtime: RuntimeState = self.manager.determine_state(profile_id)
        if runtime.launch:
            return runtime.launch.cancelling() > 0

        if runtime.session:
            return runtime.session.closed.is_set()

        # Chrome writes its cookies after its last window is gone, up to 15 s.
        is_exiting: bool = bool(runtime.tracker) and not runtime.tracker.done()

        return is_exiting

    def _is_pending(self, profile_id: str) -> bool:
        """
        Check if a profile waits for its start.
        """
        return any(
            profile_id in profile_ids
            for profile_ids in self._list_pending_ids()
        )

    def is_stopping(self, profile_id: str) -> bool:
        """
        Check if the browser of a profile closes now and no start follows.
        """
        return (
            not self._is_pending(profile_id)
            and self.is_closing(profile_id)
        )

    def list_stopping_ids(self) -> list[str]:
        """
        Return the profiles whose browsers close now.
        """
        return list(filter(self.is_stopping, self.manager.store.profile_by_id))

    def is_busy(self, profile_id: str) -> bool:
        """
        Check if a profile starts now, restarts or waits for its turn or its browser.
        """
        if self._is_pending(profile_id):
            return True

        return (
            self.manager.determine_status(profile_id) is ProfileStatus.STARTING
            and not self.is_closing(profile_id)
        )

    def count_open_browsers(self) -> int:
        """
        Return how many browsers run, start or close now.
        """
        return sum(
            self.manager.determine_status(profile_id)
            in (ProfileStatus.STARTING, ProfileStatus.RUNNING)
            for profile_id in self.manager.store.profile_by_id
        )

    def list_dead_proxies(self) -> list[str]:
        """
        Return the silent proxies of open profiles, without those that refused the login.
        """
        used_ids: set[str | None] = {
            profile.proxy_id
            for profile_id, profile in self.manager.store.profile_by_id.items()
            if self.manager.is_running(profile_id)
        }

        return [
            proxy_id
            for proxy_id, entry in self.manager.store.proxy_by_id.items()
            if proxy_id in used_ids
            and entry.check
            and not entry.check.is_ok
            and entry.check.failure in SILENT_FAILURES
        ]

    def _is_cause_over(self, profile_id: str, error: str) -> bool:
        """
        Check if Settings refused the own IP or Mihomo was missing, and that is over.
        """
        if self.tunnel.is_need_over(error):
            return True

        profile: Profile | None = self.manager.store.profile_by_id.get(
            profile_id,
        )

        return bool(profile) and self.manager.own_ip.is_refusal_over(
            profile=profile,
            error=error,
        )

    def find_problem(self, profile_id: str) -> str:
        """
        Return why the last start of a profile failed, empty when it did not.
        """
        if self.is_busy(profile_id):
            return ''

        problem: str = (
            self.problem_by_profile.get(profile_id)
            or self.manager.determine_state(
                profile_id,
            ).error
        )
        if self._is_cause_over(profile_id=profile_id, error=problem):
            return ''

        return problem

    def find_exit_news(self, profile: Profile) -> ExitReport | None:
        """
        Return the exit of a running profile that keeps one IP after it changed or went silent.
        """
        profile_id: str = profile.profile_id
        is_own: bool = profile.sticky_session or bool(profile.proxy_port)
        if (
            not is_own
            or not self.manager.is_running(profile_id)
            or self.is_closing(profile_id)
        ):
            return None

        report: ExitReport | None = self.manager.sticky.describe(
            profile,
        ).current_exit
        if not report or report.state is ExitState.SAME:
            return None

        return report

    async def give_page_back(self, profile_id: str) -> bool:
        """
        Give a page back after the typing that waits, with the note that the person has left.
        """
        drivers: PageDrivers = self.ai.drivers
        is_whole: bool = await drivers.leave(profile_id)
        agent: Agent | None = drivers.find_agent(profile_id)
        note: str = ''
        if agent and drivers.is_given_to_person(profile_id):
            note = self.draft_by_run.pop(agent.run.run_id, '').strip()
        await drivers.give_back(profile_id=profile_id, text=note)

        return is_whole

    def find_working_run(self, profile_id: str) -> AiRun | None:
        """
        Return the run of the AI that works in a profile now.
        """
        for run in self.ai.list_working_runs():
            if run.profile_id == profile_id:
                return run

        return None

    def find_agent_text(self, profile_id: str) -> str:
        """
        Return which AI agent works in a running profile: 'Claude Code works here'.
        """
        session: BrowserSession | None = self.manager.get_session(profile_id)
        work: AgentWork | None = None
        if session:
            work = self.ai.agents.find_work(
                profile_id=profile_id,
                started_at=session.started_at,
            )

        return say('{agent} works here', agent=work.title) if work else ''

    def find_warm_up(self, profile_id: str) -> WarmUpRun | None:
        """
        Return the warm-up of a profile that goes on or is the last thing that it has done.
        """
        run: WarmUpRun | None = self.warm_up.run_by_profile.get(profile_id)
        if not run or self.warm_up.is_busy(profile_id):
            return run

        runtime: RuntimeState = self.manager.determine_state(profile_id)
        is_started_since: bool = (
            runtime.changed_at is not None
            and runtime.changed_at > run.ended_at
        )
        is_settled: bool = (
            run.status is WarmUpStatus.STOPPED
            or run.run_id in self.settled_run_ids
            or self._is_cause_over(profile_id=profile_id, error=run.reason)
        )

        return None if is_started_since or is_settled else run

    def is_tunnel_awaited(self, profile: Profile) -> bool:
        """
        Check if a profile did not start or warm up as its server link needs Mihomo.
        """
        if not self.tunnel.is_supported:
            return False

        warm_up: WarmUpRun | None = self.find_warm_up(profile.profile_id)
        reasons: tuple[str, ...] = (
            self.find_problem(profile.profile_id),
            warm_up.reason if warm_up else '',
        )

        return (
            self.tunnel.missing_text in reasons
            and self.tunnel.is_missing(profile.proxy_id)
        )

    def forget_problem(self, profile_id: str):
        """
        Forget why the last start or the last warm-up of a changed profile failed.
        """
        run: WarmUpRun | None = self.find_warm_up(profile_id)
        if run and run.status is WarmUpStatus.FAILED:
            self.settled_run_ids.add(run.run_id)
        self.problem_by_profile.pop(profile_id, None)
        runtime: RuntimeState = self.manager.determine_state(profile_id)
        if runtime.status is ProfileStatus.FAILED:
            runtime.status = ProfileStatus.STOPPED
            runtime.error = ''

    def forget_form(self, autosave: Autosave):
        """
        Save the last edits of a form whose tab was closed and forget it.
        """
        if autosave in self.autosaves:
            autosave.finish()
            self.autosaves.remove(autosave)

    @staticmethod
    def _save_task(save_task: Callable[[], None]):
        """
        Save the last edits of an AI task, a full disk stops nothing else.
        """
        try:
            save_task()

        except OSError as error:
            logger.error('AI task not saved', error=str(error))

    def forget_task_form(self, save_task: Callable[[], None]):
        """
        Forget the form of an AI task whose tab was closed and save its last edits.
        """
        self.task_saves.remove(save_task)
        self._save_task(save_task)

    def save_forms(self):
        """
        Save the last edits of every open form before the app quits.
        """
        self.typed_saves.flush()
        for autosave in list(self.autosaves):
            autosave.finish()
        for save_task in self.task_saves:
            self._save_task(save_task)

    def on_profile_event(self, event: ProfileEvent):
        """
        Redraw tabs when a profile starts, stops or fails.
        """
        self.mark_changed()
        if event.status is ProfileStatus.STARTING:
            self.problem_by_profile.pop(event.profile_id, None)
        if event.message and event.status is ProfileStatus.STOPPED:
            self.problem_by_profile[event.profile_id] = event.message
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
