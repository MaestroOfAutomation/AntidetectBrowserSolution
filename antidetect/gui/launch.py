import asyncio
from collections.abc import Awaitable, Callable, Set
from functools import partial

from nicegui import ui

from antidetect.ai.structures import AiRun
from antidetect.browser import ChromeSetup, OlderBrowserError
from antidetect.constants import BROWSER_SHORT_TITLE_BY_KIND
from antidetect.display import VirtualDisplay
from antidetect.geo import GeoLookupError
from antidetect.gui.browser_repair import BrowserRepairs
from antidetect.gui.constants import (
    ABS_UNSUPPORTED_ERROR,
    BROWSER_NOT_DOWNLOADED_TEXT,
    BROWSER_TITLE_BY_KIND,
    BULK_START_CONCURRENCY,
    CHROME_DOWNLOAD_URL,
    NO_REPAIR_TEXT,
    OLD_PROXY_PLACE,
    OWN_IP_PLACE,
    REPAIR_TEXT_BY_KIND,
    REPAIR_TITLE_BY_KIND,
    RISK_TEXT_BY_NAME,
    RISK_TITLE_BY_NAME,
    START_ANYWAY_TITLE,
    STOP_RUN_TEXT,
    STOP_RUNS_TEXT,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say
from antidetect.gui.start_page import StartPage
from antidetect.gui.state import DOWNLOAD_ERRORS, GuiState
from antidetect.gui.structures import (
    BrowserRepair,
    BrowserRepairKind,
    StartChange,
    StartQuestion,
    StartRisk,
    StartWish,
)
from antidetect.gui.tunnel_setup import TunnelSetup
from antidetect.gui.widgets import ConfirmDialog, Toast
from antidetect.launcher import LAUNCH_ERRORS, BrowserSession, ExitMovedError
from antidetect.manager import (
    ProfileAlreadyRunningError,
    ProfileStartCancelledError,
    RuntimeState,
)
from antidetect.own_ip import OwnIpGuard
from antidetect.store import ProfileNotFoundError, Store
from antidetect.structures import (
    BrowserKind,
    ExitFailure,
    GeoInfo,
    HeadlessMode,
    Profile,
    ProxyCheck,
    StickyLogin,
    StickyState,
)


class ProfileStarter:
    """
    Start, stop and restart of profiles for the table and the editor.
    """

    def __init__(
        self,
        state: GuiState,
        show_failed: Callable[[list[str]], None] | None = None,
    ):
        self.state: GuiState = state
        self.store: Store = state.manager.store
        self.show_failed: Callable[[list[str]], None] | None = show_failed
        self.start_page: StartPage = StartPage(state.manager)
        self.browser_repairs: BrowserRepairs = BrowserRepairs(state)
        self.semaphore: asyncio.Semaphore = asyncio.Semaphore(
            BULK_START_CONCURRENCY,
        )
        self.change_by_profile: dict[str, StartChange] = {}
        self.asked_ids: set[str] = set()
        self.questions: list[StartQuestion] = []
        self.is_asking: bool = False

    def find_change(
        self,
        profile: Profile,
        agreed_risks: Set[StartRisk],
    ) -> StartChange | None:
        """
        Find what sites would see another than at the last start, as far as it is known before it.
        """
        guard: OwnIpGuard = self.state.manager.own_ip
        if StartRisk.OWN_IP in agreed_risks or guard.is_forbidden(profile):
            return None

        if not guard.has_lost_proxy(profile):
            return None

        known_geo: GeoInfo | None = guard.find_known_geo(profile)

        return StartChange(
            risk=StartRisk.OWN_IP,
            now=say(OWN_IP_PLACE),
            before=(
                Formatter.place(known_geo)
                if known_geo
                else say(OLD_PROXY_PLACE)
            ),
        )

    def _keeps_proxy(self, profile: Profile) -> bool:
        """
        Check that nobody has taken the proxy of a profile away while a download went on.
        """
        saved_profile: Profile | None = self.store.profile_by_id.get(
            profile.profile_id,
        )

        return not profile.proxy_id or bool(
            saved_profile and saved_profile.proxy_id,
        )

    async def wait_for_browser(self, profile: Profile) -> bool:
        """
        Download the missing browser of a profile first and return whether the start goes on.
        """
        if not self.state.is_download_needed(profile.browser):
            return True

        self.state.waiting_profile_ids.add(profile.profile_id)
        self.state.mark_changed()
        try:
            await self.state.ensure_browser(profile.browser)

        except DOWNLOAD_ERRORS as error:
            title: str = BROWSER_TITLE_BY_KIND[profile.browser]
            self.state.problem_by_profile[profile.profile_id] = (
                BROWSER_NOT_DOWNLOADED_TEXT.format(
                    title=title,
                    reason=Formatter.error_text(error),
                )
            )
            return False

        finally:
            is_wanted: bool = (
                profile.profile_id in self.state.waiting_profile_ids
            )
            self.state.waiting_profile_ids.discard(profile.profile_id)
            self.state.mark_changed()

        return is_wanted and self._keeps_proxy(profile)

    async def wait_for_tunnel(self, profile: Profile) -> bool:
        """
        Wait for a download of Mihomo that a profile needs and return whether the start goes on.
        """
        tunnel: TunnelSetup = self.state.tunnel
        if not tunnel.download or not tunnel.is_missing(profile.proxy_id):
            return True

        self.state.waiting_profile_ids.add(profile.profile_id)
        self.state.mark_changed()
        try:
            await tunnel.install()

        finally:
            is_wanted: bool = (
                profile.profile_id in self.state.waiting_profile_ids
            )
            self.state.waiting_profile_ids.discard(profile.profile_id)
            self.state.mark_changed()

        return is_wanted and self._keeps_proxy(profile)

    def _save_dead_proxy(self, profile: Profile, error: GeoLookupError):
        """
        Save the failed check of a start, the proxy pages show it too.
        """
        if error.failure is ExitFailure.NO_TUNNEL:
            return

        login: StickyLogin = self.state.manager.sticky.determine_login(profile)
        # A session that ended says nothing about the proxy of the other profiles.
        if login.state in (StickyState.NO_PROXY, StickyState.ACTIVE):
            return

        reason: str = str(error).rsplit(' does not work: ', 1)[-1]
        self.store.save_proxy_check(
            proxy_id=profile.proxy_id,
            check=ProxyCheck(is_ok=False, error=reason, failure=error.failure),
        )
        self.state.mark_changed()

    def _determine_headless(self, profile_id: str) -> HeadlessMode:
        """
        Return the window mode that a restart keeps, a window where sites would notice none.
        """
        session: BrowserSession | None = self.state.manager.get_session(
            profile_id,
        )
        if not session or self.state.warm_up.is_busy(profile_id):
            return False

        if session.display:
            # A window of the server is virtual by itself and keeps the guard of its IP.
            is_server: bool = VirtualDisplay.determine_mode(headless=False) == 'virtual'

            return False if is_server else 'virtual'

        return (
            session.plan.headless
            and ChromeSetup(self.store.settings).is_headless_hidden(
                self.store.get_profile(profile_id),
            )
        )

    async def _launch(
        self,
        profile_id: str,
        headless: HeadlessMode,
        agreed_risks: Set[StartRisk],
    ) -> BrowserSession | None:
        """
        Start the browser of a profile, None with the reason in its row when it does not run.
        """
        profile: Profile = self.store.get_profile(profile_id)
        self.state.problem_by_profile.pop(profile_id, None)
        if (
            not await self.wait_for_browser(profile)
            or not await self.wait_for_tunnel(profile)
        ):
            return None

        if (
            profile.browser is BrowserKind.ABS
            and not self.state.is_abs_available()
        ):
            self.state.problem_by_profile[profile_id] = ABS_UNSUPPORTED_ERROR
            self.state.mark_changed()
            return None

        known_geo: GeoInfo | None = None
        if StartRisk.COUNTRY not in agreed_risks:
            known_geo = self.state.manager.own_ip.find_known_geo(profile)
        state: RuntimeState = self.state.manager.determine_state(profile_id)
        state.is_opened_by_person = True
        try:
            session: BrowserSession = await self.state.manager.start(
                profile_id=profile_id,
                headless=headless,
                known_geo=known_geo,
                allow_own_ip=StartRisk.OWN_IP in agreed_risks,
                allow_older_browser=StartRisk.OLDER_BROWSER in agreed_risks,
            )
            await self.start_page.open_first_tab(session)

            return session

        except (ProfileAlreadyRunningError, ProfileStartCancelledError):
            return self.state.manager.get_session(profile_id)

        except ExitMovedError as error:
            self.change_by_profile[profile_id] = StartChange(
                risk=StartRisk.COUNTRY,
                now=Formatter.place(error.geo),
                before=Formatter.place(error.known_geo),
            )

        except OlderBrowserError as error:
            # The question has the reason.
            self.state.forget_problem(profile_id)
            title: str = BROWSER_TITLE_BY_KIND[profile.browser]
            major_version: int = BrowserRepairs.parse_major(error.version)
            self.change_by_profile[profile_id] = StartChange(
                risk=StartRisk.OLDER_BROWSER,
                now=f'{title} {major_version}',
                before=str(BrowserRepairs.parse_major(error.data_version)),
                repair=self.browser_repairs.find(
                    profile=profile,
                    data_version=error.data_version,
                ),
            )

        except GeoLookupError as error:
            self._save_dead_proxy(profile=profile, error=error)

        except LAUNCH_ERRORS:
            return None

        return None

    def _take_changes(self, profile_ids: list[str]) -> dict[str, StartChange]:
        """
        Return the profiles that did not start, in another country or in an older browser.
        """
        return {
            profile_id: self.change_by_profile.pop(profile_id)
            for profile_id in profile_ids
            if profile_id in self.change_by_profile
        }

    async def _start_agreed(
        self,
        profile_ids: list[str],
        headless: HeadlessMode,
        agreed_risks: Set[StartRisk],
    ):
        """
        Start the profiles of a question.
        """
        if len(profile_ids) == 1:
            await self.start(
                profile_id=profile_ids[0],
                headless=headless,
                agreed_risks=agreed_risks,
            )
            return

        await self.start_many(
            profile_ids=profile_ids,
            headless=headless,
            agreed_risks=agreed_risks,
        )

    def _generate_wish(self, headless: HeadlessMode) -> StartWish:
        """
        Generate the wish of a person who starts profiles.
        """
        return StartWish(
            verb=say('Start'),
            go_on=partial(self._start_agreed, headless=headless),
        )

    async def _go_on(
        self,
        profile_ids: list[str],
        wish: StartWish,
        agreed_risks: Set[StartRisk],
    ):
        """
        Do the wish for the profiles of a question that are still there.
        """
        await wish.go_on(
            profile_ids=[
                profile_id
                for profile_id in profile_ids
                if profile_id in self.store.profile_by_id
            ],
            agreed_risks=agreed_risks,
        )

    async def _update_abs(self, profile_ids: list[str]) -> bool:
        """
        Download the newest ABS for profiles that wait for it and return whether it is here.
        """
        self.state.waiting_profile_ids.update(profile_ids)
        self.state.mark_changed()
        try:
            await self.state.install_latest_abs()

        except DOWNLOAD_ERRORS as error:
            reason: str = Formatter.save_error(error)
            Toast.error(say('ABS was not updated: {reason}.', reason=reason))
            return False

        finally:
            self.state.waiting_profile_ids.difference_update(profile_ids)
            self.state.mark_changed()

        return True

    async def _repair(
        self,
        profile_ids: list[str],
        repair: BrowserRepair,
        wish: StartWish,
        agreed_risks: Set[StartRisk],
    ):
        """
        Give profiles a browser that is not older than their data and start them in it.
        """
        if repair.kind is BrowserRepairKind.GET_CHROME:
            ui.navigate.to(CHROME_DOWNLOAD_URL, new_tab=True)
            return

        is_update: bool = repair.kind is BrowserRepairKind.UPDATE_ABS
        if is_update and not await self._update_abs(profile_ids):
            return

        for profile_id in profile_ids:
            if profile_id in self.store.profile_by_id:
                self.store.update_profile(
                    profile_id=profile_id,
                    changes={'browser': repair.browser},
                )
        self.state.mark_changed()
        await self._go_on(
            profile_ids=profile_ids,
            wish=wish,
            agreed_risks=agreed_risks,
        )

    def _finish_question(self, question: StartQuestion):
        """
        Forget an answered question and show the next one.
        """
        self.asked_ids.difference_update(question.profile_ids)
        self.is_asking = False
        self._show_question()

    def _show_question(self):
        """
        Show the first question unless another one is open.
        """
        if self.is_asking or not self.questions:
            return

        self.is_asking = True
        question: StartQuestion = self.questions.pop(0)
        # Trap: a `ui.dialog` made inside the editor does not show once the editor is closed.
        with ui.context.client:
            dialog: ui.dialog = ConfirmDialog.show(
                title=question.title,
                text=question.text,
                button_title=question.button_title,
                on_confirm=question.on_confirm,
                is_danger=False,
                risky_title=question.risky_title,
                on_risk=question.on_risk,
            )
        dialog.on_value_change(partial(self._finish_question, question))
        # Workaround: the check of a proxy draws the row again, its button with the focus is gone.
        dialog.on(
            'hide',
            js_handler=(
                '() => { if (document.activeElement === document.body)'
                f' document.querySelector(\'[data-profile="{question.profile_ids[0]}"]\')'
                '?.closest("tr").querySelector(\'.start-button\')?.focus(); }'
            ),
        )

    def _add_question(
        self,
        risk: StartRisk,
        change_by_profile: dict[str, StartChange],
        wish: StartWish,
        agreed_risks: Set[StartRisk],
    ):
        """
        Add one question about all profiles with the same risk.
        """
        profile_ids: list[str] = list(change_by_profile)
        subject: str = self.store.get_profile(profile_ids[0]).name
        lines: list[str] = [
            say('{now} now, {before} before.', now=change.now, before=change.before)
            for change in change_by_profile.values()
        ]
        if len(lines) > 1:
            subject = say('{count} profiles', count=len(lines))
            lines = [
                f'{self.store.get_profile(profile_id).name}: {line}'
                for profile_id, line in zip(profile_ids, lines, strict=True)
            ]
        if len(lines) > 3:
            lines[3:] = [say('And {count} more.', count=len(lines) - 3)]
        self.asked_ids.update(profile_ids)
        self.questions.append(
            StartQuestion(
                profile_ids=profile_ids,
                title=say(
                    RISK_TITLE_BY_NAME[risk],
                    verb=wish.verb,
                    subject=subject,
                ),
                text='\n'.join([*lines, say(RISK_TEXT_BY_NAME[risk])]),
                button_title=wish.verb,
                on_confirm=partial(
                    self._go_on,
                    profile_ids=profile_ids,
                    wish=wish,
                    agreed_risks=agreed_risks | {risk},
                ),
            ),
        )

    def _offer_repair(
        self,
        question: StartQuestion,
        repair: BrowserRepair | None,
        wish: StartWish,
        agreed_risks: Set[StartRisk],
    ) -> StartQuestion:
        """
        Return the question about an older browser with the way that keeps the logins first.
        """
        risky: StartQuestion = question._replace(
            risky_title=say(START_ANYWAY_TITLE),
            on_risk=question.on_confirm,
        )
        if not repair:
            return risky._replace(
                text=Formatter.sentences([question.text, say(NO_REPAIR_TEXT)]),
                button_title='',
            )

        browser: str = BROWSER_SHORT_TITLE_BY_KIND[repair.browser]
        repair_text: str = say(
            REPAIR_TEXT_BY_KIND[repair.kind],
            browser=browser,
            version=repair.major_version,
        )

        return risky._replace(
            text=Formatter.sentences([question.text, repair_text]),
            button_title=say(
                REPAIR_TITLE_BY_KIND[repair.kind],
                browser=browser,
            ),
            on_confirm=partial(
                self._repair,
                profile_ids=question.profile_ids,
                repair=repair,
                wish=wish,
                agreed_risks=agreed_risks,
            ),
        )

    def ask(
        self,
        change_by_profile: dict[str, StartChange],
        wish: StartWish,
        agreed_risks: Set[StartRisk],
    ):
        """
        Ask about profiles that sites would see another than before, by the risk and its repair.
        """
        for risk in StartRisk:
            risky: dict[str, StartChange] = {
                profile_id: change
                for profile_id, change in change_by_profile.items()
                if change.risk is risk
                and profile_id not in self.asked_ids
                and profile_id in self.store.profile_by_id
            }
            repairs: list[BrowserRepair | None] = [
                change.repair
                for change in risky.values()
            ]
            for repair in dict.fromkeys(repairs):
                self._add_question(
                    risk=risk,
                    change_by_profile={
                        profile_id: change
                        for profile_id, change in risky.items()
                        if change.repair == repair
                    },
                    wish=wish,
                    agreed_risks=agreed_risks,
                )
                if risk is StartRisk.OLDER_BROWSER:
                    self.questions[-1] = self._offer_repair(
                        question=self.questions[-1],
                        repair=repair,
                        wish=wish,
                        agreed_risks=agreed_risks,
                    )
        self._show_question()

    def _can_start(self, profile_id: str) -> bool:
        """
        Check if a profile has no question and no browser but one that closes or warms up.
        """
        if profile_id in self.asked_ids:
            return False

        is_warming_up: bool = self.state.warm_up.is_busy(profile_id)
        if is_warming_up or self.state.is_stopping(profile_id):
            return True

        return (
            not self.state.manager.is_running(profile_id)
            and not self.state.is_busy(profile_id)
        )

    def _ask_before_start(
        self,
        profile_ids: list[str],
        headless: HeadlessMode,
        agreed_risks: Set[StartRisk],
    ) -> list[str]:
        """
        Ask about the risks that are known before a start and return the profiles without them.
        """
        change_by_profile: dict[str, StartChange] = {}
        for profile_id in profile_ids:
            change: StartChange | None = self.find_change(
                profile=self.store.get_profile(profile_id),
                agreed_risks=agreed_risks,
            )
            if change:
                change_by_profile[profile_id] = change
        self.ask(
            change_by_profile=change_by_profile,
            wish=self._generate_wish(headless),
            agreed_risks=agreed_risks,
        )

        return [
            profile_id
            for profile_id in profile_ids
            if profile_id not in change_by_profile
        ]

    async def start(
        self,
        profile_id: str,
        headless: HeadlessMode = False,
        agreed_risks: Set[StartRisk] = frozenset(),
    ) -> bool:
        """
        Start a profile and return whether it runs.
        """
        if not self._can_start(profile_id):
            return self.state.manager.is_running(profile_id)

        is_ready: bool = bool(self._ask_before_start(
            profile_ids=[profile_id],
            headless=headless,
            agreed_risks=agreed_risks,
        ))
        if not is_ready:
            return False

        name: str = self.store.get_profile(profile_id).name
        try:
            session: BrowserSession | None = await self._launch(
                profile_id=profile_id,
                headless=headless,
                agreed_risks=agreed_risks,
            )

        except ProfileNotFoundError:
            Toast.show(say('{name} was deleted before it opened.', name=name))
            return False

        if not session:
            self.ask(
                change_by_profile=self._take_changes([profile_id]),
                wish=self._generate_wish(headless),
                agreed_risks=agreed_risks,
            )
            return False

        for warning in session.warnings:
            Toast.error(warning)

        return True

    async def _stop_runs(
        self,
        runs: list[AiRun],
        go_on: Callable[[], Awaitable[object]],
    ):
        """
        Stop the work of the AI, then do what the person has wanted.
        """
        await asyncio.gather(*map(self.state.ai.stop, runs))
        await go_on()

    async def _agree_with_runs(
        self,
        profile_ids: list[str],
        button_title: str,
        go_on: Callable[[], Awaitable[object]],
    ):
        """
        Do what closes the browsers of profiles, after a question when the AI works in them.
        """
        runs: list[AiRun] = [
            run
            for run in self.state.ai.list_working_runs()
            if run.profile_id in profile_ids
        ]
        if not runs:
            await go_on()
            return

        is_single: bool = len(runs) == 1
        place: str = runs[0].profile_name
        if not is_single:
            place = say('{count} profiles', count=len(runs))
        ConfirmDialog.show(
            title=say('The AI works in {place}', place=place),
            text=say(STOP_RUN_TEXT) if is_single else say(STOP_RUNS_TEXT),
            button_title=button_title,
            on_confirm=partial(self._stop_runs, runs, go_on),
        )

    async def start_with_tunnel(self, profile_id: str):
        """
        Download Mihomo and start a profile, one that only failed to warm up stays closed.
        """
        is_start_wanted: bool = bool(self.state.find_problem(profile_id))
        self.state.tunnel.begin()
        if is_start_wanted:
            await self.start(profile_id)

    async def _close(self, profile_id: str):
        """
        Close the browser of a profile, or cancel its start.
        """
        self.state.cancel_starts([profile_id])
        await self.state.warm_up.stop(profile_id)
        await self.state.manager.stop(profile_id)

    async def stop(self, profile_id: str):
        """
        Close the browser of a profile, or cancel its start.
        """
        await self._agree_with_runs(
            profile_ids=[profile_id],
            button_title=say('Stop'),
            go_on=partial(self._close, profile_id),
        )

    async def _restart(self, profile_id: str):
        """
        Close the browser of a profile and start it again unless it is stopped meanwhile.
        """
        headless: HeadlessMode = self._determine_headless(profile_id)
        self.state.restarting_profile_ids.add(profile_id)
        self.state.mark_changed()
        try:
            await self.state.manager.stop(
                profile_id=profile_id,
                is_restarting=True,
            )

        finally:
            is_wanted: bool = profile_id in self.state.restarting_profile_ids
            self.state.restarting_profile_ids.discard(profile_id)
        if is_wanted and profile_id in self.store.profile_by_id:
            await self.start(profile_id=profile_id, headless=headless)

    async def restart(self, profile_id: str):
        """
        Close the browser of a profile and start it again.
        """
        await self._agree_with_runs(
            profile_ids=[profile_id],
            button_title=say('Restart'),
            go_on=partial(self._restart, profile_id),
        )

    async def _start_in_line(
        self,
        profile_id: str,
        headless: HeadlessMode,
        agreed_risks: Set[StartRisk],
    ) -> bool:
        """
        Start a profile when fewer than three others start, unless it is stopped meanwhile.
        """
        async with self.semaphore:
            if self.state.is_closing(profile_id):
                await self.state.manager.stop(profile_id)
            if profile_id not in self.state.queued_profile_ids:
                return False

            self.state.queued_profile_ids.discard(profile_id)
            try:
                session: BrowserSession | None = await self._launch(
                    profile_id=profile_id,
                    headless=headless,
                    agreed_risks=agreed_risks,
                )

            except ProfileNotFoundError:
                return False

            return bool(session)

    async def start_many(
        self,
        profile_ids: list[str],
        headless: HeadlessMode = False,
        agreed_risks: Set[StartRisk] = frozenset(),
    ):
        """
        Start profiles a few at a time and report how many run.
        """
        stopped_ids: list[str] = self._ask_before_start(
            profile_ids=list(filter(self._can_start, profile_ids)),
            headless=headless,
            agreed_risks=agreed_risks,
        )
        for profile_id in stopped_ids:
            self.state.forget_problem(profile_id)
        self.state.queued_profile_ids.update(stopped_ids)
        self.state.mark_changed()
        outcomes: list[bool] = await asyncio.gather(
            *(
                self._start_in_line(
                    profile_id=profile_id,
                    headless=headless,
                    agreed_risks=agreed_risks,
                )
                for profile_id in stopped_ids
            ),
        )
        started_count: int = outcomes.count(True)
        failed_ids: list[str] = [
            profile_id
            for profile_id, is_started in zip(
                stopped_ids,
                outcomes,
                strict=True,
            )
            if not is_started and self.state.find_problem(profile_id)
        ]
        change_by_profile: dict[str, StartChange] = self._take_changes(
            stopped_ids,
        )
        count: int = len(stopped_ids) - len(change_by_profile)
        canceled_count: int = count - started_count - len(failed_ids)
        sentences: list[str] = [
            say(
                'Started {started_count} of {count}.',
                started_count=started_count,
                count=count,
            ),
        ]
        if canceled_count:
            sentences.append(say('{count} canceled.', count=canceled_count))
        if failed_ids:
            sentences.append(
                say('{count} profiles did not start.', count=len(failed_ids)),
            )
        if count > 1 and failed_ids and self.show_failed:
            Toast.show_button(
                text=Formatter.sentences(sentences),
                button_title=say('Show'),
                on_click=partial(self.show_failed, failed_ids),
            )
        elif count > 1:
            Toast.show(Formatter.sentences(sentences))
        self.ask(
            change_by_profile=change_by_profile,
            wish=self._generate_wish(headless),
            agreed_risks=agreed_risks,
        )

    async def _close_many(self, profile_ids: list[str]):
        """
        Close the browsers of profiles and report how many are gone.
        """
        running_ids: list[str] = list(
            filter(self.state.manager.is_running, profile_ids),
        )
        await asyncio.gather(
            *map(self._close, profile_ids),
        )
        stopped_count: int = sum(
            not self.state.manager.is_running(profile_id)
            for profile_id in running_ids
        )
        if len(running_ids) > 1:
            Toast.show(
                say(
                    'Stopped {stopped_count} of {count}.',
                    stopped_count=stopped_count,
                    count=len(running_ids),
                ),
            )

    async def stop_many(self, profile_ids: list[str]):
        """
        Close the browsers of profiles, or cancel their starts.
        """
        await self._agree_with_runs(
            profile_ids=profile_ids,
            button_title=say('Stop'),
            go_on=partial(self._close_many, profile_ids),
        )
