import asyncio

from loguru import logger

from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.rows import RowGenerator
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Toast
from antidetect.proxy_family import ProxyFamilies
from antidetect.sticky import StickySessionError
from antidetect.store import ProfileNotFoundError, ProxyNotFoundError, Store
from antidetect.structures import ProxyChild


class ChildActions:
    """
    Checks and new IPs of the profiles of one proxy.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state
        self.store: Store = state.manager.store
        self.families: ProxyFamilies = state.families

    async def _check(self, profile_id: str):
        """
        Check the exit of a profile and take its line out of the busy ones.
        """
        try:
            await self.families.check_child(profile_id)

        except Exception:
            logger.exception('Exit check failed', profile_id=profile_id)

        finally:
            self.state.checking_profile_ids.discard(profile_id)
            self.state.mark_changed()

    async def check(self, profile_id: str):
        """
        Check the exit of one profile.
        """
        if profile_id in self.state.checking_profile_ids:
            return

        self.state.checking_profile_ids.add(profile_id)
        self.state.mark_changed()
        await self._check(profile_id)

    async def _check_many(self, profile_ids: list[str]):
        """
        Check the exits of profiles, the families keep the limit of checks at once.
        """
        await asyncio.gather(*map(self._check, profile_ids))

    async def check_all(self, proxy_id: str):
        """
        Check the exits of every profile of a proxy and report how many work.
        """
        profile_ids: list[str] = [
            profile.profile_id
            for profile in self.families.list_profiles(proxy_id)
            if profile.profile_id not in self.state.checking_profile_ids
        ]
        if not profile_ids or proxy_id in self.state.child_check_by_proxy:
            return

        self.state.checking_profile_ids.update(profile_ids)
        check: asyncio.Task[None] = asyncio.create_task(
            self._check_many(profile_ids),
        )
        self.state.child_check_by_proxy[proxy_id] = check
        self.state.mark_changed()
        await asyncio.wait([check])
        self.state.child_check_by_proxy.pop(proxy_id)
        self.state.checking_profile_ids.difference_update(profile_ids)
        self.state.mark_changed()
        if check.cancelled() or proxy_id not in self.store.proxy_by_id:
            return

        checked: list[ProxyChild] = [
            child
            for child in self.families.list_children(proxy_id)
            if child.profile_id in profile_ids
        ]
        states: str = RowGenerator.describe_counts(
            RowGenerator.count_children(checked),
        )
        Toast.show(
            say(
                'Checked {count} profiles: {states}.',
                count=len(checked),
                states=states,
            ),
        )

    def stop(self, proxy_id: str):
        """
        Stop the check of the profiles of a proxy, finished checks stay.
        """
        check: asyncio.Task[None] | None = (
            self.state.child_check_by_proxy.get(proxy_id)
        )
        if check:
            check.cancel()

    async def _renew(
        self,
        semaphore: asyncio.Semaphore,
        profile_id: str,
    ) -> str:
        """
        Take a new IP for a profile, the answer is the reason when it has none.
        """
        try:
            async with semaphore:
                await self.families.renew(profile_id)

        except (
                StickySessionError,
                ProfileNotFoundError,
                ProxyNotFoundError,
        ) as error:
            return str(error)

        finally:
            self.state.renewing_profile_ids.discard(profile_id)
            self.state.mark_changed()

        return ''

    async def renew(self, profile_ids: list[str]):
        """
        Take new IPs for profiles a few at a time and report them.
        """
        free_ids: list[str] = [
            profile_id
            for profile_id in profile_ids
            if profile_id not in self.state.renewing_profile_ids
        ]
        if not free_ids:
            return

        self.state.renewing_profile_ids.update(free_ids)
        self.state.mark_changed()
        semaphore: asyncio.Semaphore = asyncio.Semaphore(8)
        problems: list[str] = await asyncio.gather(*(
            self._renew(semaphore=semaphore, profile_id=profile_id)
            for profile_id in free_ids
        ))
        reasons: list[str] = [problem for problem in problems if problem]
        if reasons:
            text: str = say_finished(reasons[0])
            if len(free_ids) > 1:
                count_text: str = say(
                    '{failed_count} of {count} profiles have no new IP.',
                    failed_count=len(reasons),
                    count=len(free_ids),
                )
                text = Formatter.sentences([count_text, text])
            Toast.error(text)
            return

        if len(free_ids) > 1:
            Toast.show(say('{count} profiles have a new IP.', count=len(free_ids)))
            return

        child: ProxyChild = self.families.get_child(free_ids[0])
        Toast.show(
            say(
                '{name}: new IP {ip} ({country_code}), it works after a restart.'
                if self.state.manager.is_open(child.profile_id)
                else '{name}: new IP {ip} ({country_code}).',
                name=child.profile_name,
                ip=child.ip,
                country_code=child.country_code,
            ),
        )
