import asyncio
from collections.abc import Awaitable, Callable

from nicegui import ui

from antidetect.gui.constants import RENEWING_IP_TEXT
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.proxy_field import ProxyActions, ProxyStateLine
from antidetect.gui.session_text import SessionText
from antidetect.gui.state import GuiState
from antidetect.gui.structures import ExitNotice, ProfileForm, Renewal
from antidetect.gui.widgets import Buttons, Toast
from antidetect.sticky import StickySessionError, StickySessions
from antidetect.store import ProfileNotFoundError, ProxyNotFoundError, Store
from antidetect.structures import (
    ExitReport,
    FamilyKind,
    Profile,
    Proxy,
    ProxyCheck,
    ProxyEntry,
    SessionTrial,
    StickyExit,
    StickyLogin,
    StickyState,
    StickyStatus,
)


class StickyActions:
    """
    New exit IPs of profiles with a sticky session, for the table and the editor.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state
        self.proxy_actions: ProxyActions = ProxyActions(state)

    @staticmethod
    def describe_new_ip(status: StickyStatus) -> str:
        """
        Return the exit IP after a renewal and when it starts to work.
        """
        # 'current_exit' of a running browser stays the old one until the restart.
        report: ExitReport = status.next_exit or status.current_exit

        return say(
            'New IP {ip} ({country_code}) is ready, it applies after a restart.'
            if status.is_pending
            else 'New IP {ip} ({country_code}).',
            ip=report.ip,
            country_code=report.country_code,
        )

    async def _renew(self, profile_id: str, keep_one_ip: bool) -> Renewal:
        """
        Take a new exit IP for a profile, or return why it keeps the old one.
        """
        self.state.renewing_profile_ids.add(profile_id)
        self.state.mark_changed()
        try:
            status: StickyStatus = await self.state.manager.renew_exit(
                profile_id=profile_id,
                keep_one_ip=keep_one_ip,
            )

        except StickySessionError as error:
            return Renewal(refusal=str(error))

        except ProfileNotFoundError:
            return Renewal(refusal=say('This profile is deleted already.'))

        except ProxyNotFoundError:
            return Renewal(refusal=say('This proxy is deleted already.'))

        finally:
            self.state.renewing_profile_ids.discard(profile_id)
            self.state.mark_changed()

        return Renewal(status=status)

    async def renew(
        self,
        profile_id: str,
        keep_one_ip: bool = False,
    ) -> StickyStatus | None:
        """
        Take a new exit IP for a profile, None when it keeps the old one.
        """
        renewal: Renewal = await self._renew(
            profile_id=profile_id,
            keep_one_ip=keep_one_ip,
        )
        if renewal.refusal:
            Toast.error(renewal.refusal)

        return renewal.status

    async def take_new_ip(self, profile: Profile) -> StickyStatus | None:
        """
        Take another session id or port for a profile, or open the rotation link of its proxy.
        """
        entry: ProxyEntry = self.state.manager.store.get_proxy(profile.proxy_id)
        if self.state.families.determine_kind(entry) is FamilyKind.ROTATION:
            await self.proxy_actions.rotate(entry.proxy_id)
            return None

        return await self.renew(
            profile_id=profile.profile_id,
            keep_one_ip=True,
        )

    async def renew_many(self, profiles: list[Profile]):
        """
        Take new exit IPs for profiles and report them.
        """
        if len(profiles) == 1:
            status: StickyStatus | None = await self.renew(
                profiles[0].profile_id,
            )
            if status:
                Toast.show(f'{profiles[0].name}: {self.describe_new_ip(status)}')
            return

        renewals: list[Renewal] = await asyncio.gather(*(
            self._renew(profile_id=profile.profile_id, keep_one_ip=False)
            for profile in profiles
        ))
        reasons: list[str] = [
            renewal.refusal
            for renewal in renewals
            if renewal.refusal
        ]
        count_text: str = say(
            '{renewed_count} of {count} profiles have a new IP.',
            renewed_count=len(profiles) - len(reasons),
            count=len(profiles),
        )
        if not reasons:
            Toast.show(count_text)
            return

        Toast.error(Formatter.sentences([count_text, say_finished(reasons[0])]))


class SessionStateLine(ProxyStateLine):
    """
    Last check of a proxy through the login that a profile starts with.
    """

    def __init__(
        self,
        state: GuiState,
        get_profile: Callable[[], Profile],
        on_try: Callable[[], None],
        on_change: Callable[[str, dict[str, object]], None],
    ):
        super().__init__(state=state, get_proxy_id=lambda: get_profile().proxy_id or '')
        self.sticky: StickySessions = state.manager.sticky
        self.get_profile: Callable[[], Profile] = get_profile
        self.on_try: Callable[[], None] = on_try
        self.on_change: Callable[[str, dict[str, object]], None] = on_change
        self.checking_login: Proxy | None = None
        self.refused_proxy_id: str = ''

    @property
    def profile_id(self) -> str:
        """
        Return the id of the profile that gets the proxy.
        """
        return self.get_profile().profile_id

    @property
    def is_refused(self) -> bool:
        """
        Return if the provider of the picked proxy refused a session id here.
        """
        return self.refused_proxy_id == self.get_proxy_id()

    def is_checking(self) -> bool:
        """
        Check if the login of the profile is checked now.
        """
        login: Proxy | None = self.sticky.determine_login(
            self.get_profile(),
        ).proxy

        return super().is_checking() or bool(
            login and login == self.checking_login,
        )

    def find_check(self, entry: ProxyEntry) -> ProxyCheck | None:
        """
        Return the last check through the session of the profile, or the one of the proxy.
        """
        profile: Profile = self.get_profile()
        status: StickyStatus = self.sticky.describe(profile)
        if status.state is not StickyState.ACTIVE:
            return entry.check

        last_exit: StickyExit | None = self.sticky.find_exit(
            profile=profile,
            login=self.sticky.determine_login(profile),
        )
        if not last_exit:
            return None

        if last_exit.failed_at:
            return ProxyCheck(
                is_ok=False,
                error=last_exit.error,
                checked_at=last_exit.failed_at,
            )

        return ProxyCheck(
            is_ok=True,
            geo=last_exit.geo,
            checked_at=last_exit.geo.checked_at,
        )

    def describe_check(self, check: ProxyCheck | None) -> str:
        """
        Return the last check with the exit: 'Dallas, US · 203.0.113.7 · checked just now'.
        """
        text: str = super().describe_check(check)
        entry: ProxyEntry = self.store.get_proxy(self.get_proxy_id())
        is_place_shown: bool = not self.actions.texts.describe_option(entry)
        if is_place_shown or not check or not check.is_ok or not check.geo:
            return text

        return text.replace(say('Works'), Formatter.exit_place(check.geo), 1)

    async def check(self):
        """
        Check the proxy through the session of the profile, the browser gets the same exit IP.
        """
        profile: Profile = self.get_profile()
        if self.sticky.describe(profile).state is not StickyState.ACTIVE:
            await super().check()
            return

        login: StickyLogin = self.sticky.determine_login(profile)
        self.checking_login = login.proxy
        self.show()
        try:
            check: ProxyCheck = await self.sticky.check(profile)

        finally:
            self.checking_login = None
        if profile.profile_id not in self.store.profile_by_id:
            draft_exit: StickyExit = self.sticky.generate_exit(
                profile=profile,
                login=login,
                check=check,
            )
            self.on_change(profile.profile_id, {'sticky_exit': draft_exit})
        self.state.mark_changed()
        self.show()

    async def try_session(self):
        """
        Check a new session id, the profile goes back to the pasted login when it is refused.
        """
        self.on_try()
        profile: Profile = self.get_profile()
        login: StickyLogin = self.sticky.determine_login(profile)
        self.refused_proxy_id = ''
        if login.state is not StickyState.ACTIVE or login.port:
            await self.check()
            return

        if self.sticky.find_exit(profile=profile, login=login):
            return

        self.checking_login = login.proxy
        self.show()
        try:
            trial: SessionTrial = await self.sticky.try_session(profile)

        finally:
            self.checking_login = None
        if self.get_profile().proxy_id != profile.proxy_id:
            return

        changes: dict[str, object] = trial.changes
        if not changes:
            changes = {
                'sticky_exit': self.sticky.generate_exit(
                    profile=profile,
                    login=login,
                    check=trial.check,
                ),
            }
        if trial.is_refused:
            self.refused_proxy_id = profile.proxy_id
        self.on_change(profile.profile_id, changes)
        self.state.mark_changed()
        self.show()


class SessionLine:
    """
    Words about the exit IP of a profile under its proxy, hidden when there is nothing to say.
    """

    def __init__(self, state: GuiState, state_line: SessionStateLine):
        self.texts: SessionText = SessionText(state)
        self.state_line: SessionStateLine = state_line
        self.label: ui.label | None = None

    def show(self) -> ExitNotice:
        """
        Show what is known about the exit IP and return it.
        """
        notice: ExitNotice = self.texts.describe_profile(
            profile=self.state_line.get_profile(),
            is_refused=self.state_line.is_refused,
        )
        self.label.set_text(notice.text)
        self.label.classes(replace='hint warn' if notice.is_warning else 'hint')
        self.label.set_visibility(bool(notice.text))

        return notice

    def render(self):
        """
        Add the line to the current container.
        """
        self.label = ui.label().props('role=status')
        self.show()


class StickyField:
    """
    Switch that keeps one exit IP for a profile, with its state and the new IP.
    """

    def __init__(
        self,
        state: GuiState,
        form: ProfileForm,
        state_line: SessionStateLine,
        on_restart: Callable[[], Awaitable[None]],
    ):
        self.state: GuiState = state
        self.store: Store = state.manager.store
        self.sticky: StickySessions = state.manager.sticky
        self.form: ProfileForm = form
        self.state_line: SessionStateLine = state_line
        self.on_restart: Callable[[], Awaitable[None]] = on_restart
        self.actions: StickyActions = StickyActions(state)
        self.line: SessionLine = SessionLine(state=state, state_line=state_line)
        self.box: ui.element | None = None
        self.switch: ui.switch | None = None
        self.renew_button: ui.button | None = None
        self.news_line: ui.element | None = None
        self.news_label: ui.label | None = None
        self.restart_button: ui.button | None = None
        self.accept_button: ui.button | None = None

    def _generate_news(self, status: StickyStatus) -> tuple[str, bool]:
        """
        Generate what happened to the exit IP and whether a restart helps.
        """
        if status.next_exit:
            return self.actions.describe_new_ip(status), True

        report: ExitReport | None = self.state.find_exit_news(
            self.state_line.get_profile(),
        )
        if not report:
            return '', False

        news: str = say_finished(' '.join([report.text, *report.warnings]))

        return news, report.needs_restart

    def refresh(self):
        """
        Show the state of the session and the news about the exit IP.
        """
        profile: Profile = self.state_line.get_profile()
        entry: ProxyEntry | None = self.store.proxy_by_id.get(
            profile.proxy_id or '',
        )
        has_choice: bool = bool(entry and self.state.families.has_choice(entry))
        status: StickyStatus = self.sticky.describe(profile)
        is_renewing: bool = (
            profile.profile_id in self.state.renewing_profile_ids
        )
        is_saved: bool = profile.profile_id in self.store.profile_by_id
        self.switch.set_visibility(has_choice)
        notice: ExitNotice = self.line.show()
        if is_renewing:
            self.line.label.set_text(say(RENEWING_IP_TEXT))
            self.line.label.classes(replace='hint')
        self.renew_button.set_visibility(
            notice.has_new_ip and is_saved and not is_renewing,
        )
        news, is_restart_offered = self._generate_news(status)
        self.box.set_visibility(has_choice or bool(notice.text or news))
        self.news_line.set_visibility(bool(news) and not is_renewing)
        self.news_label.set_text(news)
        self.restart_button.set_visibility(is_restart_offered)

    async def _check_session(self):
        """
        Try the session right after the switch goes on.
        """
        if self.form.sticky_session:
            self.state_line.refused_proxy_id = ''
        self.refresh()
        self.state_line.show()
        profile: Profile = self.state_line.get_profile()
        if self.sticky.determine_login(profile).state is StickyState.ACTIVE:
            await self.state_line.try_session()
            self.refresh()

    async def renew(self):
        """
        Take a new exit IP for the profile and say when it applies.
        """
        await self.actions.take_new_ip(self.state_line.get_profile())
        self.refresh()

    def render(self):
        """
        Add the switch with its state to a control cell.
        """
        with ui.element('div').classes('sub-control') as self.box:
            self.switch = ui.switch(say('Keep one IP')).props('dense')
            self.switch.bind_value(self.form, 'sticky_session')
            with ui.element('div').classes('text-line'):
                self.line.render()
                self.renew_button = Buttons.link(say('New IP'), on_click=self.renew)
            with ui.element('div').classes('text-line') as self.news_line:
                self.news_label = ui.label().classes('hint warn').props('role=status')
                self.restart_button = Buttons.link(say('Restart'), on_click=self.on_restart)
        self.switch.on_value_change(self._check_session)
        self.refresh()
