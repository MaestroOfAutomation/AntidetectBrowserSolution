import asyncio
from collections import Counter
from datetime import datetime

from antidetect.constants import (
    OWN_EXIT_KINDS,
    SAME_IP_TEXT,
    STICKY_TEXT_BY_STATE,
)
from antidetect.manager import ProfileManager
from antidetect.sticky import ExitWatcher, StickySessions
from antidetect.store import (
    ProfileNotFoundError,
    ProxyNotFoundError,
    ProxyPortsTakenError,
    Store,
)
from antidetect.structures import (
    ExitFailure,
    ExitState,
    FamilyKind,
    GeoInfo,
    Profile,
    Proxy,
    ProxyCheck,
    ProxyChild,
    ProxyEntry,
    SessionTrial,
    StickyExit,
    StickyLogin,
    StickyState,
)


class ProxyFamilies:
    """
    Saved proxies with the exits that their profiles have.
    """

    def __init__(self, manager: ProfileManager):
        self.manager: ProfileManager = manager
        self.store: Store = manager.store
        self.sticky: StickySessions = manager.sticky
        self.check_semaphore: asyncio.Semaphore = asyncio.Semaphore(8)
        self.pause_s: float = 5.0
        self.check_limit: int = 5

    def describe_proxy(self, entry: ProxyEntry) -> str:
        """
        Return the label of a proxy, else its address without the login.
        """
        return self.sticky.describe_proxy(entry)

    def determine_kind(self, entry: ProxyEntry) -> FamilyKind:
        """
        Return how a saved proxy gives an exit to each of its profiles.
        """
        return self.sticky.determine_kind(entry)

    def has_choice(self, entry: ProxyEntry) -> bool:
        """
        Check if "Keep one IP" of the profiles of a proxy can be on or off.
        """
        return self.sticky.takes_session(entry)

    def list_profiles(self, proxy_id: str) -> list[Profile]:
        """
        Return the profiles of a proxy from the oldest to the newest.
        """
        return self.store.group_profiles_by_proxy().get(proxy_id, [])

    def count_free_exits(self, entry: ProxyEntry) -> int | None:
        """
        Return how many more profiles get an exit of their own, None without a limit.
        """
        kind: FamilyKind = self.determine_kind(entry)
        if kind in (FamilyKind.SESSION, FamilyKind.ROTATION):
            return None

        exit_count: int = len(self.store.parse_proxy(entry).ports)

        return max(0, exit_count - len(self.list_profiles(entry.proxy_id)))

    def _generate_child(
        self,
        profile: Profile,
        entry: ProxyEntry,
    ) -> ProxyChild:
        """
        Generate what is known about the exit of a profile.
        """
        login: StickyLogin = self.sticky.determine_login(profile)
        last_exit: StickyExit = self.sticky.find_exit(
            profile=profile,
            login=login,
        ) or StickyExit(login_id='')
        kind: FamilyKind = self.determine_kind(entry)
        geo: GeoInfo | None = last_exit.geo
        checked_at: datetime | None = last_exit.failed_at
        error: str = last_exit.error
        if kind not in OWN_EXIT_KINDS and entry.check:
            checked_at = entry.check.checked_at
            error = entry.check.error
        is_exit_shared: bool = kind is FamilyKind.SINGLE or (
            kind is FamilyKind.ROTATION
            and self.manager.is_open(profile.profile_id)
        )
        if is_exit_shared and entry.check:
            geo = entry.check.geo or geo
        if not checked_at and geo:
            checked_at = geo.checked_at
        watcher: ExitWatcher | None = self.sticky.watcher_by_id.get(
            profile.profile_id,
        )
        if watcher and watcher.report.state is ExitState.SILENT:
            error = watcher.report.text
        if login.state is StickyState.FULL:
            error = STICKY_TEXT_BY_STATE[login.state].format(
                host=login.proxy.host,
            )
        is_port_given: bool = login.port == profile.proxy_port

        return ProxyChild(
            profile_id=profile.profile_id,
            profile_name=profile.name,
            session_id='' if login.port else login.session_id,
            port=login.port if is_port_given else None,
            ip=geo.ip if geo else None,
            country_code=geo.country_code if geo else None,
            city=geo.city if geo else None,
            checked_at=checked_at,
            changed_at=last_exit.changed_at,
            is_alive=not error if checked_at else None,
            error=error,
        )

    def list_children(self, proxy_id: str) -> list[ProxyChild]:
        """
        Return the exits of the profiles of a proxy without a request.
        """
        entry: ProxyEntry = self.store.get_proxy(proxy_id)
        children: list[ProxyChild] = [
            self._generate_child(profile=profile, entry=entry)
            for profile in self.list_profiles(proxy_id)
        ]
        if self.determine_kind(entry) not in OWN_EXIT_KINDS:
            return children

        first_child_by_ip: dict[str, ProxyChild] = {}
        for child in children:
            if not child.ip:
                continue

            first_child: ProxyChild = first_child_by_ip.setdefault(
                child.ip,
                child,
            )
            if first_child is not child and not child.error:
                child.error = SAME_IP_TEXT.format(name=first_child.profile_name)

        return children

    def get_child(self, profile_id: str) -> ProxyChild:
        """
        Return the exit of a profile without a request.
        """
        profile: Profile = self.store.get_profile(profile_id)

        return self._generate_child(
            profile=profile,
            entry=self.store.get_proxy(profile.proxy_id),
        )

    def _has_place(self, profile: Profile, entry: ProxyEntry) -> bool:
        """
        Check that a profile has an exit of a proxy already.
        """
        if profile.proxy_id != entry.proxy_id:
            return False

        proxy: Proxy = self.store.parse_proxy(entry)

        return not proxy.last_port or profile.proxy_port in proxy.ports

    def _count_places(
        self,
        entry: ProxyEntry,
        profiles: list[Profile],
    ) -> int | None:
        """
        Return how many ports of a range are left for the profiles without one, None for no limit.
        """
        if self.determine_kind(entry) is not FamilyKind.PORTS:
            return None

        given_ids: set[str] = {profile.profile_id for profile in profiles}
        used_count: int = sum(
            profile.profile_id not in given_ids
            or self._has_place(profile=profile, entry=entry)
            for profile in self.list_profiles(entry.proxy_id)
        )

        return max(0, len(self.store.parse_proxy(entry).ports) - used_count)

    def share(
        self,
        proxy_ids: list[str],
        profiles: list[Profile],
    ) -> dict[str, str]:
        """
        Return the proxy id by profile id, a profile without a free port has none.
        """
        entry_by_id: dict[str, ProxyEntry] = {
            proxy_id: self.store.get_proxy(proxy_id)
            for proxy_id in proxy_ids
        }
        limit_by_proxy: dict[str, int | None] = {
            proxy_id: self._count_places(entry=entry, profiles=profiles)
            for proxy_id, entry in entry_by_id.items()
        }
        count_by_proxy: Counter[str] = Counter()
        proxy_by_profile: dict[str, str] = {}
        for profile in profiles:
            own_entry: ProxyEntry | None = entry_by_id.get(profile.proxy_id or '')
            if own_entry and self._has_place(profile=profile, entry=own_entry):
                proxy_by_profile[profile.profile_id] = own_entry.proxy_id
                continue

            free_ids: list[str] = [
                proxy_id
                for proxy_id, limit in limit_by_proxy.items()
                if limit is None or count_by_proxy[proxy_id] < limit
            ]
            if not free_ids:
                continue

            proxy_id: str = min(free_ids, key=count_by_proxy.__getitem__)
            if profile.proxy_id in free_ids:
                proxy_id = profile.proxy_id
            count_by_proxy[proxy_id] += 1
            proxy_by_profile[profile.profile_id] = proxy_id

        return proxy_by_profile

    def assign(self, proxy_by_profile: dict[str, str], keep_one_ip: bool):
        """
        Give profiles their proxies, each with a port of a range or a session id for itself.
        """
        profiles_by_proxy: dict[str, list[Profile]] = {}
        for profile_id, proxy_id in proxy_by_profile.items():
            profiles_by_proxy.setdefault(proxy_id, []).append(
                self.store.get_profile(profile_id),
            )
        for proxy_id, profiles in profiles_by_proxy.items():
            shared: dict[str, str] = self.share(
                proxy_ids=[proxy_id],
                profiles=profiles,
            )
            if len(shared) < len(profiles):
                proxy: Proxy = self.store.parse_proxy(
                    self.store.get_proxy(proxy_id),
                )
                raise ProxyPortsTakenError(
                    STICKY_TEXT_BY_STATE[StickyState.FULL].format(
                        host=proxy.host,
                    ),
                )

        for proxy_id, profiles in profiles_by_proxy.items():
            kind: FamilyKind = self.determine_kind(
                self.store.get_proxy(proxy_id),
            )
            newcomers: list[Profile] = [
                profile.model_copy(
                    update={'proxy_id': proxy_id, 'proxy_port': None},
                )
                for profile in profiles
                if profile.proxy_id != proxy_id
            ]
            owners: list[Profile] = [
                profile
                for profile in profiles
                if profile.proxy_id == proxy_id
            ]
            if kind is FamilyKind.PORTS and newcomers:
                self.sticky.claim_ports(newcomers)
                newcomers = []
            has_choice: bool = self.has_choice(self.store.get_proxy(proxy_id))
            for profile in owners + newcomers:
                # The first profile keeps the 'mine1234' of 'bob-session-mine1234'.
                if has_choice or profile.proxy_id != self.store.get_profile(
                        profile.profile_id,
                ).proxy_id:
                    profile = profile.model_copy(
                        update=self.sticky.determine_switches(
                            profile=profile,
                            keep_one_ip=keep_one_ip,
                        ),
                    )
                self.sticky.claim_session(profile)

    async def try_sessions(self, profile_ids: list[str]) -> dict[str, int]:
        """
        Try the new sessions of profiles, one per proxy, and count those that a provider refuses.
        """
        profiles_by_proxy: dict[str, list[Profile]] = {}
        for profile_id in profile_ids:
            profile: Profile | None = self.store.profile_by_id.get(profile_id)
            if not profile:
                continue

            login: StickyLogin = self.sticky.determine_login(profile)
            is_new: bool = (
                login.state is StickyState.ACTIVE
                and login.port is None
                and not self.sticky.find_exit(profile=profile, login=login)
            )
            if is_new:
                new_profiles: list[Profile] = profiles_by_proxy.setdefault(
                    profile.proxy_id,
                    [],
                )
                new_profiles.append(profile)
        trials: list[SessionTrial] = await asyncio.gather(*(
            self.sticky.try_session(profiles[0])
            for profiles in profiles_by_proxy.values()
        ))
        count_by_proxy: dict[str, int] = {}
        for (proxy_id, profiles), trial in zip(
                profiles_by_proxy.items(),
                trials,
                strict=True,
        ):
            if not trial.is_refused:
                continue

            count_by_proxy[proxy_id] = len(profiles)
            for profile in profiles[1:]:
                current: Profile | None = self.store.profile_by_id.get(
                    profile.profile_id,
                )
                if current and current.proxy_id == proxy_id:
                    self.store.update_profile(
                        profile_id=current.profile_id,
                        changes={
                            'sticky_session': trial.changes['sticky_session'],
                            'replaces_session': False,
                        },
                    )

        return count_by_proxy

    def clone_profile(self, profile_id: str) -> Profile:
        """
        Copy a profile without its browser data, the copy gets a session id of its own.
        """
        clone: Profile = self.store.clone_profile(profile_id)
        entry: ProxyEntry | None = self.store.proxy_by_id.get(
            clone.proxy_id or '',
        )
        is_given: bool = (
            entry is not None
            and self.determine_kind(entry) is FamilyKind.SESSION
            and not self.sticky.takes_session(entry)
        )
        if not is_given:
            return clone

        return self.sticky.claim_session(
            clone.model_copy(
                update={'sticky_session': True, 'replaces_session': True},
            ),
        )

    def keep_one_ip(self, proxy_id: str):
        """
        Turn on the switch that keeps one IP for every profile of a proxy.
        """
        for profile in self.list_profiles(proxy_id):
            self.sticky.claim_session(
                profile.model_copy(update={'sticky_session': True}),
            )

    async def renew(
        self,
        profile_id: str,
        with_open_profiles: bool = False,
    ) -> ProxyChild:
        """
        Give a profile a new exit IP and turn on the switch that keeps it.
        """
        profile: Profile = self.store.get_profile(profile_id)
        await self.manager.renew_exit(
            profile_id=profile.profile_id,
            with_open_profiles=with_open_profiles,
            keep_one_ip=True,
        )

        return self.get_child(profile.profile_id)

    async def check_child(self, profile_id: str):
        """
        Check the exit of a profile, again while the proxy takes no more connections at once.
        """
        async with self.check_semaphore:
            for _ in range(self.check_limit):
                try:
                    check: ProxyCheck = await self.sticky.check(
                        self.store.get_profile(profile_id),
                    )

                except (ProfileNotFoundError, ProxyNotFoundError):
                    return

                if check.failure is not ExitFailure.TOO_MANY:
                    return

                await asyncio.sleep(self.pause_s)

    async def check_children(self, proxy_id: str) -> list[ProxyChild]:
        """
        Check the exits of the profiles of a proxy a few at a time.
        """
        entry: ProxyEntry = self.store.get_proxy(proxy_id)
        if self.determine_kind(entry) not in OWN_EXIT_KINDS:
            await self.manager.check_proxy(proxy_id)
            return self.list_children(proxy_id)

        await asyncio.gather(*(
            self.check_child(profile.profile_id)
            for profile in self.list_profiles(proxy_id)
        ))

        return self.list_children(proxy_id)
