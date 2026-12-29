import asyncio
from collections.abc import Callable, Set
from functools import partial

from antidetect.browser import BrowserUnavailableError
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.launch import ProfileStarter
from antidetect.gui.state import GuiState
from antidetect.gui.structures import StartChange, StartRisk, StartWish
from antidetect.gui.widgets import Toast
from antidetect.manager import ProfileManager, ProfileOpenError
from antidetect.own_ip import OwnIpForbiddenError
from antidetect.store import ProfileNotFoundError, ProxyNotFoundError, Store
from antidetect.structures import GeoInfo, Profile, Proxy, ProxyCheck
from antidetect.warm_up.service import (
    NewExitError,
    ProfileBusyError,
    WarmUpService,
)
from antidetect.warm_up.structures import WarmUpRequest


class WarmUpStarter:
    """
    Start of warm-ups with the questions and the downloads of a usual start.
    """

    def __init__(self, state: GuiState, starter: ProfileStarter):
        self.manager: ProfileManager = state.manager
        self.store: Store = state.manager.store
        self.service: WarmUpService = state.warm_up
        self.starter: ProfileStarter = starter
        self.check_slots: asyncio.Semaphore = asyncio.Semaphore(
            self.manager.check_concurrency,
        )
        self.check_wait_s: float = 10.0

    def _find_proxy(self, profile: Profile) -> Proxy | None:
        """
        Return the proxy of a profile, None without one.
        """
        try:
            return self.manager.determine_proxy(profile)[0]

        except ProxyNotFoundError:
            return None

    async def _find_move(
        self,
        proxy: Proxy,
        known_geo: GeoInfo,
    ) -> StartChange | None:
        """
        Check a proxy and find if its exit is in another country than before.
        """
        try:
            async with self.check_slots, asyncio.timeout(self.check_wait_s):
                check: ProxyCheck = (
                    await self.manager.locator.check_proxy(proxy)
                )

        except TimeoutError:
            return None

        if not check.geo or not check.geo.is_moved_from(known_geo):
            return None

        return StartChange(
            risk=StartRisk.COUNTRY,
            now=Formatter.place(check.geo),
            before=Formatter.place(known_geo),
        )

    async def _find_moves(
        self,
        profiles: list[Profile],
        show_progress: Callable[[int, int], None],
    ) -> dict[str, StartChange]:
        """
        Find the profiles whose proxy is in another country now.
        """
        checks: dict[str, asyncio.Task[StartChange | None]] = {}
        for profile in profiles:
            known_geo: GeoInfo | None = self.manager.own_ip.find_known_geo(
                profile,
            )
            proxy: Proxy | None = self._find_proxy(profile)
            if known_geo and proxy:
                checks[profile.profile_id] = asyncio.create_task(
                    self._find_move(proxy=proxy, known_geo=known_geo),
                )
        for checked_count, check in enumerate(
            asyncio.as_completed(checks.values()),
        ):
            show_progress(checked_count, len(checks))
            await check

        return {
            profile_id: check.result()
            for profile_id, check in checks.items()
            if check.result()
        }

    async def find_changes(
        self,
        profiles: list[Profile],
        show_progress: Callable[[int, int], None],
    ) -> dict[str, StartChange]:
        """
        Find the profiles that sites would see with their own IP or in another country.
        """
        move_by_profile: dict[str, StartChange] = await self._find_moves(
            profiles=profiles,
            show_progress=show_progress,
        )
        change_by_profile: dict[str, StartChange] = {}
        for profile in profiles:
            change: StartChange | None = move_by_profile.get(
                profile.profile_id,
            ) or self.starter.find_change(
                profile=profile,
                agreed_risks=frozenset(),
            )
            if change:
                change_by_profile[profile.profile_id] = change

        return change_by_profile

    async def _start_one(self, profile_id: str, request: WarmUpRequest) -> str:
        """
        Put a profile into the queue once its browser is there, the answer is why it cannot.
        """
        try:
            profile: Profile = self.store.get_profile(profile_id)
            if (
                await self.starter.wait_for_browser(profile)
                and await self.starter.wait_for_tunnel(profile)
            ):
                self.service.start(profile_id=profile_id, request=request)

        except ProfileNotFoundError:
            return ''

        except (
            BrowserUnavailableError,
            NewExitError,
            OwnIpForbiddenError,
            ProfileBusyError,
            ProfileOpenError,
        ) as error:
            return say_finished(str(error))

        return ''

    async def _start_all(self, profile_ids: list[str], request: WarmUpRequest):
        """
        Put profiles into the queue and say which of them it does not take.
        """
        answers: list[str] = await asyncio.gather(*(
            self._start_one(profile_id=profile_id, request=request)
            for profile_id in profile_ids
        ))
        reasons: list[str] = [answer for answer in answers if answer]
        if not reasons:
            return

        count_text: str = ''
        if len(profile_ids) > 1:
            count_text = say(
                '{count} of {profile_count} did not start.',
                count=len(reasons),
                profile_count=len(profile_ids),
            )
        Toast.error(Formatter.sentences([count_text, Formatter.sentence(reasons[0])]))

    async def _start_agreed(
        self,
        request: WarmUpRequest,
        profile_ids: list[str],
        agreed_risks: Set[StartRisk],
    ):
        """
        Warm up the profiles of a question, sites see them with another exit than before.
        """
        await self._start_all(
            profile_ids=profile_ids,
            request=request.model_copy(
                update={'allow_new_exit': bool(agreed_risks)},
            ),
        )

    async def start(
        self,
        profile_ids: list[str],
        request: WarmUpRequest,
        change_by_profile: dict[str, StartChange],
    ):
        """
        Warm up the profiles without changes and ask about the others.
        """
        self.starter.ask(
            change_by_profile=change_by_profile,
            wish=StartWish(
                verb=say('Warm up'),
                go_on=partial(self._start_agreed, request),
            ),
            agreed_risks=frozenset(),
        )
        await self._start_all(
            profile_ids=[
                profile_id
                for profile_id in profile_ids
                if profile_id not in change_by_profile
            ],
            request=request,
        )
