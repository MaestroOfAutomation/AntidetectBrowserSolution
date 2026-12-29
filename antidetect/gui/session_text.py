from collections import Counter

from antidetect.gui.constants import (
    ADDRESS_IP_TEXT,
    IP_CHANGES_TEXT,
    IP_STILL_CHANGES_TEXT,
    KEPT_IP_LIFETIME_TEXT,
    KEPT_IP_TEXT,
    LINK_IP_TEXT,
    NO_PORT_TEXT,
    OWN_IP_TEXT,
    PORT_IP_TEXT,
    PROFILE_IP_TEXT,
    PROVIDER_CHANGES_TEXT,
    SAME_IP_NOTICE,
    SESSION_REFUSED_TEXT,
    SHARED_LINK_TEXT,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.state import GuiState
from antidetect.gui.structures import ExitNotice
from antidetect.proxy_family import ProxyFamilies
from antidetect.sticky import StickySessions
from antidetect.store import Store
from antidetect.structures import (
    FamilyKind,
    Profile,
    Proxy,
    ProxyCheck,
    ProxyEntry,
    StickyExit,
    StickyLogin,
    StickyState,
)


class SessionText:
    """
    Words about the exit IPs that profiles get from a proxy, empty when there is no news.
    """

    def __init__(self, state: GuiState):
        self.store: Store = state.manager.store
        self.sticky: StickySessions = state.manager.sticky
        self.families: ProxyFamilies = state.families

    def find_provider(self, entry: ProxyEntry) -> str:
        """
        Return the name of the provider of a proxy, empty for an unknown host.
        """
        return self.sticky.find_provider(entry) or ''

    def name_provider(self, entry: ProxyEntry) -> str:
        """
        Return the name of the provider of a proxy, else its host.
        """
        return self.find_provider(entry) or self.store.parse_proxy(entry).host

    def _describe_change(
        self,
        profile: Profile,
        entry: ProxyEntry,
        login: StickyLogin,
    ) -> ExitNotice | None:
        """
        Describe an exit IP that changes with each request, None when nothing says so.
        """
        last_exit: StickyExit | None = self.sticky.find_exit(
            profile=profile,
            login=login,
        )
        ip_changes: bool | None = None
        if last_exit:
            ip_changes = last_exit.ip_changes
        is_session: bool = login.state is StickyState.ACTIVE
        check: ProxyCheck | None = entry.check
        if check and check.ip_changes is not None and not is_session:
            ip_changes = check.ip_changes
        if not ip_changes:
            return None

        if is_session:
            return ExitNotice(
                text=say(
                    IP_STILL_CHANGES_TEXT,
                    provider=self.name_provider(entry),
                ),
                is_warning=True,
            )

        return ExitNotice(
            text=say(
                IP_CHANGES_TEXT,
                provider=self.find_provider(entry) or say('the provider'),
            ),
            is_warning=True,
        )

    def _find_same_ip(self, profile: Profile, login: StickyLogin) -> str:
        """
        Return the name of another profile of the proxy with the same exit IP.
        """
        last_exit: StickyExit | None = self.sticky.find_exit(
            profile=profile,
            login=login,
        )
        if not last_exit or not last_exit.geo:
            return ''

        holder: Profile | None = self.sticky.find_holder(
            profile=profile,
            exit_ip=last_exit.geo.ip,
        )

        return holder.name if holder else ''

    def _describe_session(
        self,
        profile: Profile,
        entry: ProxyEntry,
        login: StickyLogin,
    ) -> ExitNotice:
        """
        Describe the exit IP of a profile whose login has a session id or a port of its own.
        """
        holder_name: str = self._find_same_ip(profile=profile, login=login)
        if holder_name:
            return ExitNotice(
                text=say(SAME_IP_NOTICE, name=holder_name),
                is_warning=True,
                has_new_ip=True,
            )

        if login.port:
            text: str = say(PORT_IP_TEXT, port=login.port)
        elif login.state is StickyState.OWN:
            text = say(ADDRESS_IP_TEXT)
        elif not self.families.has_choice(entry):
            text = say(PROFILE_IP_TEXT)
        else:
            lifetime: str = self.sticky.builder.describe_lifetime(
                login.lifetime_s,
            )
            text = say(
                KEPT_IP_LIFETIME_TEXT if lifetime else KEPT_IP_TEXT,
                provider=self.name_provider(entry),
                lifetime=say_finished(lifetime),
            )

        return ExitNotice(text=text, has_new_ip=True)

    def can_renew(self, profile: Profile) -> bool:
        """
        Check if a profile keeps an exit IP that the app can change.
        """
        entry: ProxyEntry | None = self.store.proxy_by_id.get(
            profile.proxy_id or '',
        )
        if not entry:
            return False

        state: StickyState = self.sticky.determine_login(profile).state
        if state in {StickyState.ACTIVE, StickyState.OWN}:
            return True

        kind: FamilyKind = self.families.determine_kind(entry)
        if kind is FamilyKind.ROTATION:
            return True

        # 'user-session-abc123' keeps its IP with the switch off too.
        is_given: bool = (
            kind is FamilyKind.SESSION
            and not self.families.has_choice(entry)
        )

        return is_given and state is StickyState.OFF

    def describe_profile(
        self,
        profile: Profile,
        is_refused: bool,
    ) -> ExitNotice:
        """
        Describe the exit IP of a profile: 'ProxyEmpire keeps the IP of this profile.'.
        """
        entry: ProxyEntry | None = self.store.proxy_by_id.get(
            profile.proxy_id or '',
        )
        if not entry:
            return ExitNotice()

        kind: FamilyKind = self.families.determine_kind(entry)
        if kind is FamilyKind.ROTATION:
            return ExitNotice(text=say(LINK_IP_TEXT), has_new_ip=True)

        login: StickyLogin = self.sticky.determine_login(profile)
        if login.state is StickyState.FULL:
            return ExitNotice(text=say(NO_PORT_TEXT), is_warning=True)

        if is_refused and login.state is not StickyState.ACTIVE:
            text: str = say(
                SESSION_REFUSED_TEXT,
                provider=self.name_provider(entry),
            )

            return ExitNotice(text=text, is_warning=True)

        if login.state is StickyState.OFF and self.families.has_choice(entry):
            return ExitNotice(
                text=say(
                    PROVIDER_CHANGES_TEXT,
                    provider=self.name_provider(entry),
                ),
            )

        change: ExitNotice | None = self._describe_change(
            profile=profile,
            entry=entry,
            login=login,
        )
        if change:
            return change

        if kind is FamilyKind.SINGLE:
            return ExitNotice()

        return self._describe_session(
            profile=profile,
            entry=entry,
            login=login._replace(state=StickyState.OWN)
            if login.state is StickyState.OFF
            else login,
        )

    def describe_ports(self, entry: ProxyEntry) -> str:
        """
        Return how many ports of a range are free: '97 of 100 ports'.
        """
        port_count: int = len(self.store.parse_proxy(entry).ports)

        return say(
            '{free_count} of {count} ports',
            free_count=self.families.count_free_exits(entry),
            count=port_count,
        )

    def describe_address(self, entry: ProxyEntry) -> ExitNotice:
        """
        Describe what the profiles of a proxy get: 'ProxyEmpire. Each profile gets its own IP.'.
        """
        kind: FamilyKind = self.families.determine_kind(entry)
        if kind is FamilyKind.PORTS:
            return ExitNotice(
                text=say(
                    'Each profile gets its own IP. {ports} are free.',
                    ports=self.describe_ports(entry),
                ),
            )

        if kind is FamilyKind.ROTATION:
            return ExitNotice(text=say(SHARED_LINK_TEXT))

        if kind is FamilyKind.SESSION:
            provider: str = self.find_provider(entry)
            text: str = say(OWN_IP_TEXT)

            return ExitNotice(text=f'{provider}. {text}' if provider else text)

        if entry.check and entry.check.ip_changes:
            return ExitNotice(
                text=say('The IP changes with each request.'),
                is_warning=True,
            )

        count: int = len(self.families.list_profiles(entry.proxy_id))
        is_shared: bool = bool(count > 1 and entry.check and entry.check.is_ok)

        return ExitNotice(
            text=say('All {count} profiles have the same IP.', count=count)
            if is_shared
            else '',
        )

    def _count_kept(self, entry: ProxyEntry, profiles: list[Profile]) -> str:
        """
        Return how many profiles have an IP of their own: 'own IP for each profile'.
        """
        count: int = len(profiles)
        kept_count: int = sum(profile.sticky_session for profile in profiles)
        if self.families.has_choice(entry):
            if kept_count == count:
                return say('own IP for each profile')

            return say(
                '{count} of {profile_count} profiles keep one IP',
                count=kept_count,
                profile_count=count,
            )

        count_by_login: Counter[Proxy | None] = Counter(
            self.sticky.determine_login(profile).proxy
            for profile in profiles
        )
        shared_count: int = max(count_by_login.values(), default=0)
        if shared_count < 2:
            return say('own IP for each profile')

        return say(
            '{shared_count} of {count} profiles have the same IP',
            shared_count=shared_count,
            count=count,
        )

    def describe_row(
        self,
        entry: ProxyEntry,
        profiles: list[Profile],
        has_same_ip: bool = False,
    ) -> ExitNotice:
        """
        Describe a proxy in the table: 'ProxyEmpire · own IP for each profile'.
        """
        kind: FamilyKind = self.families.determine_kind(entry)
        if kind is FamilyKind.PORTS:
            return ExitNotice(
                text=say(
                    'Own IP for each profile · {ports} free',
                    ports=self.describe_ports(entry),
                ),
            )

        if kind is FamilyKind.ROTATION:
            return ExitNotice(text=say('One IP for all profiles · the link changes it'))

        if kind is FamilyKind.SINGLE:
            is_changing: bool = bool(entry.check and entry.check.ip_changes)

            return ExitNotice(
                text=say('IP changes with each request') if is_changing else '',
                is_warning=is_changing,
            )

        if not self.families.has_choice(entry) and len(profiles) < 2:
            return ExitNotice()

        provider: str = self.find_provider(entry)
        if has_same_ip:
            return ExitNotice(text=provider)

        kept: str = self._count_kept(entry=entry, profiles=profiles)

        return ExitNotice(
            text=f'{provider} · {kept}' if provider else Formatter.upper_start(kept),
        )

    def describe_option(self, entry: ProxyEntry) -> str:
        """
        Describe a proxy with an exit per profile in the picker, empty for one with one exit.
        """
        kind: FamilyKind = self.families.determine_kind(entry)
        if kind is FamilyKind.PORTS:
            return say(
                '{count} ports free',
                count=self.families.count_free_exits(entry),
            )

        if kind is FamilyKind.SESSION:
            return self.find_provider(entry) or say('own IP for each profile')

        return ''
