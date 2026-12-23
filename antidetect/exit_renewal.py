import asyncio
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager

from loguru import logger

from antidetect.constants import (
    EXIT_KEPT_TEXT,
    EXIT_PAUSED_FAILURES,
    EXIT_TEXT_BY_FAILURE,
    EXIT_TEXT_BY_OUTCOME,
    NO_OTHER_PORT_TEXT,
    SINGLE_EXIT_TEXT,
    SWITCH_OFF_TEXT,
)
from antidetect.sticky import (
    ExitUnavailableError,
    StickySessionError,
    StickySessions,
)
from antidetect.store import Store
from antidetect.structures import (
    ExitChange,
    ExitFailure,
    ExitForecast,
    ExitOutcome,
    FamilyKind,
    Profile,
    ProxyCheck,
    ProxyEntry,
    StickyExit,
    StickyLogin,
    StickyState,
)


class ExitRenewal:
    """
    Another session id or port of the same proxy for a profile.
    """

    def __init__(self, sticky: StickySessions):
        self.sticky: StickySessions = sticky
        self.store: Store = sticky.store
        self.pause_s: float = 5.0
        self.limit_by_failure: dict[ExitFailure, int] = {
            ExitFailure.DOWN: 2,
            ExitFailure.DEAD: 3,
            ExitFailure.TOO_MANY: 5,
            ExitFailure.TAKEN: 10,
            ExitFailure.NOT_CHANGED: 10,
        }

    @staticmethod
    def join_names(profiles: list[Profile]) -> str:
        """
        Return the names of profiles for a message: 'Shop 1, Shop 2, Shop 3 and 7 more'.
        """
        names: str = ', '.join(profile.name for profile in profiles[:3])
        if len(profiles) <= 3:
            return names

        return f'{names} and {len(profiles) - 3} more'

    def _determine_outcome(self, profile: Profile) -> ExitOutcome:
        """
        Return what a reset does to the exit of a profile.
        """
        if not profile.proxy_id:
            return ExitOutcome.NO_PROXY

        entry: ProxyEntry | None = self.store.proxy_by_id.get(profile.proxy_id)
        if not entry:
            return ExitOutcome.PROXY_GONE

        kind: FamilyKind = self.sticky.determine_kind(entry)
        if kind is FamilyKind.PORTS:
            is_free: bool = self.sticky.has_other_port(profile)
            return ExitOutcome.PORT if is_free else ExitOutcome.NO_PORT

        if kind is FamilyKind.ROTATION:
            return ExitOutcome.LINK

        if self.sticky.is_login_given(profile):
            return ExitOutcome.OWN

        if kind is FamilyKind.SESSION:
            is_on: bool = profile.sticky_session
            return ExitOutcome.SESSION if is_on else ExitOutcome.OFF

        return ExitOutcome.SINGLE

    def _generate_change(
        self,
        profile: Profile,
        outcome: ExitOutcome,
    ) -> ExitChange:
        """
        Generate the description of an outcome for a profile.
        """
        entry: ProxyEntry | None = self.store.proxy_by_id.get(
            profile.proxy_id or '',
        )
        proxy_name: str = self.sticky.describe_proxy(entry) if entry else ''

        return ExitChange(
            profile_id=profile.profile_id,
            is_new=outcome in (ExitOutcome.SESSION, ExitOutcome.PORT),
            outcome=outcome,
            text=EXIT_TEXT_BY_OUTCOME[outcome].format(proxy=proxy_name),
        )

    def forecast(self, profile_ids: list[str]) -> ExitForecast:
        """
        Return whose exit IP a reset changes, without a request.
        """
        profiles: list[Profile] = [
            self.store.get_profile(profile_id)
            for profile_id in profile_ids
        ]
        changes: list[ExitChange] = [
            self._generate_change(
                profile=profile,
                outcome=self._determine_outcome(profile),
            )
            for profile in profiles
        ]
        kept_profiles: list[Profile] = [
            profile
            for profile, change in zip(profiles, changes, strict=True)
            if not change.is_new
        ]
        count: int = len(profiles)
        new_count: int = count - len(kept_profiles)
        texts: set[str] = {change.text for change in changes}
        text: str = (
            f'{new_count} of {count} profiles get a new exit IP at their next start. No change '
            f'for {self.join_names(kept_profiles)}.'
        )
        if not kept_profiles:
            text = f'All {count} profiles get a new exit IP at their next start.'
        elif not new_count:
            text = f'No change of the exit IP for all {count} profiles.'
        if count == 1 or (not new_count and len(texts) == 1):
            text = changes[0].text

        return ExitForecast(changes=changes, new_count=new_count, text=text)

    @contextmanager
    def hold_change(
        self,
        profile: Profile,
        keep_exit: bool,
    ) -> Iterator[tuple[ExitChange, dict[str, object]]]:
        """
        Yield what a reset does to the exit with the fields to save, a port is held until then.
        """
        outcome: ExitOutcome = ExitOutcome.KEPT
        if not keep_exit:
            outcome = self._determine_outcome(profile)
        changes: dict[str, object] = {}
        if outcome is not ExitOutcome.PORT:
            if outcome is ExitOutcome.SESSION:
                changes = {
                    'sticky_key': self.sticky.draw_key(profile),
                    'sticky_exit': None,
                }
            yield (
                self._generate_change(profile=profile, outcome=outcome),
                changes,
            )
            return

        with self.store.lock_ports(profile.proxy_id) as free_ports:
            port: int | None = free_ports.draw(
                spent_ports={profile.proxy_port or 0},
            )
            if port:
                changes = {'proxy_port': port, 'sticky_exit': None}
            else:
                outcome = ExitOutcome.NO_PORT
            yield (
                self._generate_change(profile=profile, outcome=outcome),
                changes,
            )

    def _generate_refusal(self, profile: Profile) -> StickySessionError:
        """
        Generate the error of a profile whose proxy has no other exit for it.
        """
        login: StickyLogin = self.sticky.determine_login(profile)
        if login.state is not StickyState.OFF:
            return StickySessionError(self.sticky.builder.describe(login))

        entry: ProxyEntry = self.store.get_proxy(profile.proxy_id)
        text: str = SINGLE_EXIT_TEXT
        if self.sticky.takes_session(entry):
            text = SWITCH_OFF_TEXT

        return StickySessionError(
            text.format(
                proxy=self.sticky.describe_proxy(entry),
                profile=profile.name,
            ),
        )

    def _generate_error(
        self,
        profile: Profile,
        check: ProxyCheck,
        failure: ExitFailure,
    ) -> ExitUnavailableError:
        """
        Generate the error of a proxy that gives no new exit, with the IP that the profile keeps.
        """
        text: str = EXIT_TEXT_BY_FAILURE[failure].format(
            proxy=self.sticky.describe_proxy(
                self.store.get_proxy(profile.proxy_id),
            ),
            reason=check.error,
            ip=check.geo.ip if check.geo else '',
        )
        last_exit: StickyExit | None = self.sticky.find_exit(
            profile=profile,
            login=self.sticky.determine_login(profile),
        )
        is_ip_named: bool = failure is ExitFailure.NOT_CHANGED
        if last_exit and last_exit.geo and not is_ip_named:
            text += EXIT_KEPT_TEXT.format(
                profile=profile.name,
                ip=last_exit.geo.ip,
            )

        return ExitUnavailableError(text, failure=failure)

    def _find_failure(
        self,
        profile: Profile,
        check: ProxyCheck,
        old_ip: str | None,
    ) -> ExitFailure | None:
        """
        Find why a profile cannot take the exit of a check.
        """
        if not check.is_ok:
            return check.failure or ExitFailure.DEAD

        if check.geo.ip == old_ip:
            return ExitFailure.NOT_CHANGED

        if self.sticky.find_holder(profile=profile, exit_ip=check.geo.ip):
            return ExitFailure.TAKEN

        return None

    def _draw(self, profile: Profile, spent_ports: set[int]) -> Profile | None:
        """
        Return a profile with another session key or port, None when every other port is used.
        """
        entry: ProxyEntry = self.store.get_proxy(profile.proxy_id)
        if not self.store.parse_proxy(entry).last_port:
            return profile.model_copy(
                update={'sticky_key': self.sticky.draw_key(profile)},
            )

        with self.store.lock_ports(profile.proxy_id) as free_ports:
            port: int | None = free_ports.draw(spent_ports=spent_ports)
        if port is None:
            return None

        return profile.model_copy(update={'proxy_port': port})

    def _save(
        self,
        draft: Profile,
        login: StickyLogin,
        check: ProxyCheck,
    ) -> bool:
        """
        Save a checked exit to a profile, False when another profile took its port meanwhile.
        """
        saved_profile: Profile = self.store.get_profile(draft.profile_id)
        is_moved: bool = saved_profile.proxy_id != draft.proxy_id
        if is_moved or self.sticky.determine_login(draft).proxy != login.proxy:
            raise StickySessionError(
                f'The proxy of {draft.name} changed meanwhile: take a new IP again.',
            )

        changes: dict[str, object] = {
            'sticky_session': draft.sticky_session,
            'replaces_session': draft.replaces_session,
            'sticky_key': draft.sticky_key,
            'proxy_port': draft.proxy_port,
            'sticky_exit': self.sticky.generate_exit(
                profile=draft,
                login=login,
                check=check,
            ),
        }
        if login.port is None:
            self.store.update_profile(
                profile_id=draft.profile_id,
                changes=changes,
            )
            return True

        with self.store.lock_ports(draft.proxy_id) as free_ports:
            is_free: bool = free_ports.is_free(
                port=login.port,
                profile_id=draft.profile_id,
            )
            if is_free:
                self.store.update_profile(
                    profile_id=draft.profile_id,
                    changes=changes,
                )

        return is_free

    async def renew(self, profile: Profile):
        """
        Find a working exit that no other profile has and save it, until then the old one stays.
        """
        first_login: StickyLogin = self.sticky.determine_login(profile)
        if first_login.state is not StickyState.ACTIVE:
            raise self._generate_refusal(profile)

        saved_profile: Profile = self.store.get_profile(profile.profile_id)
        old_exit: StickyExit | None = self.sticky.find_exit(
            profile=saved_profile,
            login=self.sticky.determine_login(saved_profile),
        )
        old_ip: str | None = None
        if old_exit and old_exit.geo:
            old_ip = old_exit.geo.ip
        spent_ports: set[int] = {profile.proxy_port or 0}
        count_by_failure: Counter[ExitFailure] = Counter()
        error: StickySessionError = StickySessionError(
            NO_OTHER_PORT_TEXT.format(
                proxy=self.sticky.describe_proxy(
                    self.store.get_proxy(profile.proxy_id),
                ),
            ),
        )
        while True:
            draft: Profile | None = self._draw(
                profile=profile,
                spent_ports=spent_ports,
            )
            if not draft:
                raise error

            draft = await self.sticky.find_steady_session(draft)
            login: StickyLogin = self.sticky.determine_login(draft)
            spent_ports.add(login.port or 0)
            check: ProxyCheck = await self.sticky.locator.check_proxy(
                login.proxy,
            )
            failure: ExitFailure | None = self._find_failure(
                profile=profile,
                check=check,
                old_ip=old_ip,
            )
            if not failure and self._save(
                    draft=draft,
                    login=login,
                    check=check,
            ):
                return

            failure = failure or ExitFailure.TAKEN
            count_by_failure[failure] += 1
            logger.warning(
                'New exit does not fit',
                profile=profile.name,
                failure=failure.value,
                error=check.error,
            )
            error = self._generate_error(
                profile=profile,
                check=check,
                failure=failure,
            )
            limit: int = self.limit_by_failure.get(failure, 1)
            if count_by_failure[failure] >= limit:
                raise error

            if failure in EXIT_PAUSED_FAILURES:
                pause_s: float = self.pause_s * count_by_failure[failure]
                await asyncio.sleep(pause_s)
