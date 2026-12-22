import asyncio
from collections.abc import Awaitable, Callable

from nicegui import ui

from antidetect.gui.constants import RENEWING_IP_TEXT
from antidetect.gui.proxy_field import (
    ProxyActions,
    ProxyEditDialog,
    ProxyStateLine,
)
from antidetect.gui.state import GuiState
from antidetect.gui.structures import ProfileForm
from antidetect.gui.widgets import Buttons, Toast
from antidetect.sticky import StickySessionError, StickySessions
from antidetect.store import ProfileNotFoundError, ProxyNotFoundError, Store
from antidetect.structures import (
    ExitReport,
    Profile,
    Proxy,
    ProxyCheck,
    ProxyEntry,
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

    @staticmethod
    def describe_new_ip(status: StickyStatus) -> str:
        """
        Return the exit IP after a renewal and when it starts to work.
        """
        # 'current_exit' of a running browser stays the old one until the restart.
        report: ExitReport = status.next_exit or status.current_exit
        text: str = f'New IP {report.ip} ({report.country_code})'
        if status.is_pending:
            return f'{text} is ready, it applies after a restart.'

        return f'{text}.'

    async def renew(self, profile_id: str) -> StickyStatus | None:
        """
        Take a new exit IP for a profile, None when it keeps the old one.
        """
        self.state.renewing_profile_ids.add(profile_id)
        self.state.mark_changed()
        try:
            return await self.state.manager.renew_exit(profile_id)

        except (
            StickySessionError,
            ProfileNotFoundError,
            ProxyNotFoundError,
        ) as error:
            Toast.error(str(error))
            return None

        finally:
            self.state.renewing_profile_ids.discard(profile_id)
            self.state.mark_changed()

    async def renew_many(self, profiles: list[Profile]):
        """
        Take new exit IPs for profiles and report them.
        """
        statuses: list[StickyStatus | None] = await asyncio.gather(*(
            self.renew(profile.profile_id)
            for profile in profiles
        ))
        if len(profiles) > 1:
            renewed_count: int = sum(map(bool, statuses))
            Toast.show(f'{renewed_count} of {len(profiles)} profiles have a new IP.')
        elif statuses[0]:
            Toast.show(f'{profiles[0].name}: {self.describe_new_ip(statuses[0])}')


class SessionStateLine(ProxyStateLine):
    """
    Last check of a proxy through the login that a profile starts with.
    """

    def __init__(
        self,
        state: GuiState,
        get_profile: Callable[[], Profile],
        on_draft_exit: Callable[[str, StickyExit], None],
    ):
        super().__init__(state=state, get_proxy_id=lambda: get_profile().proxy_id or '')
        self.sticky: StickySessions = state.manager.sticky
        self.get_profile: Callable[[], Profile] = get_profile
        self.on_draft_exit: Callable[[str, StickyExit], None] = on_draft_exit
        self.checking_login: Proxy | None = None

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
            self.on_draft_exit(profile.profile_id, draft_exit)
        self.state.mark_changed()
        self.show()


class StickyField:
    """
    Experimental switch that keeps one exit IP for a profile, with its state and the new IP.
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
        self.proxy_actions: ProxyActions = ProxyActions(state)
        self.box: ui.element | None = None
        self.text_label: ui.label | None = None
        self.renew_button: ui.button | None = None
        self.template_button: ui.button | None = None
        self.news_line: ui.element | None = None
        self.news_label: ui.label | None = None
        self.restart_button: ui.button | None = None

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

        return ' '.join([report.text, *report.warnings]), report.needs_restart

    def refresh(self):
        """
        Show the state of the session and the news about the exit IP.
        """
        profile: Profile = self.state_line.get_profile()
        self.box.set_visibility(bool(self.store.proxy_by_id.get(self.form.proxy_id or '')))
        status: StickyStatus = self.sticky.describe(profile)
        is_active: bool = status.state is StickyState.ACTIVE
        is_unknown: bool = status.state in (
            StickyState.UNKNOWN,
            StickyState.NO_LOGIN,
        )
        is_renewing: bool = (
            profile.profile_id in self.state.renewing_profile_ids
        )
        is_saved: bool = profile.profile_id in self.store.profile_by_id
        self.text_label.set_text(
            RENEWING_IP_TEXT if is_renewing else status.text,
        )
        self.text_label.classes(replace='hint warn' if is_unknown else 'hint')
        self.renew_button.set_visibility(
            is_active and is_saved and not is_renewing,
        )
        self.template_button.set_visibility(status.state is StickyState.UNKNOWN)
        news, is_restart_offered = self._generate_news(status)
        self.news_line.set_visibility(bool(news) and not is_renewing)
        self.news_label.set_text(news)
        self.restart_button.set_visibility(is_restart_offered)

    async def _check_session(self):
        """
        Check the exit IP of a session right after the switch goes on.
        """
        self.refresh()
        self.state_line.show()
        status: StickyStatus = self.sticky.describe(
            self.state_line.get_profile(),
        )
        if status.state is StickyState.ACTIVE and not status.current_exit:
            await self.state_line.check()

    async def renew(self):
        """
        Take a new exit IP for the profile and say when it applies.
        """
        await self.actions.renew(self.state_line.get_profile().profile_id)
        self.refresh()

    def _open_template(self):
        """
        Open the dialog of the proxy at its session template.
        """
        ProxyEditDialog(state=self.state, on_changed=self.refresh).show(
            proxy_id=self.form.proxy_id,
            is_template_open=True,
        )

    def render(self):
        """
        Add the switch with its state to a control cell.
        """
        with ui.element('div').classes('sub-control') as self.box:
            with ui.element('div').classes('sheet-line'):
                sticky_switch: ui.switch = ui.switch('Keep one IP').props('dense')
                sticky_switch.bind_value(self.form, 'sticky_session')
                ui.label('Experimental').classes('hint')
            with ui.element('div').classes('text-line'):
                self.text_label = ui.label()
                self.renew_button = Buttons.link('New IP', on_click=self.renew)
                self.template_button = Buttons.link(
                    'Session template…',
                    on_click=self._open_template,
                )
            with ui.element('div').classes('text-line') as self.news_line:
                self.news_label = ui.label().classes('hint warn').props('role=status')
                self.restart_button = Buttons.link('Restart', on_click=self.on_restart)
        sticky_switch.on_value_change(self._check_session)
        self.refresh()
