import asyncio

from antidetect.ai.structures import NewProfiles
from antidetect.browser import ChromeSetup
from antidetect.manager import ProfileManager
from antidetect.proxy_family import ProxyFamilies
from antidetect.structures import BrowserKind, Profile, ProxyEntry


class NewProfilesError(RuntimeError):
    """
    The profiles that a task asks for cannot be created.
    """


class ProfileMaker:
    """
    Maker of the profiles that a task asks for, each with a device and an exit of its own.
    """

    def __init__(self, manager: ProfileManager):
        self.manager: ProfileManager = manager
        self.families: ProxyFamilies = ProxyFamilies(manager)

    def pick_proxies(self, plan: NewProfiles) -> list[str]:
        """
        Return a proxy for each new profile, no proxy is an empty text.
        """
        if not plan.proxy:
            return [''] * plan.count

        entry: ProxyEntry | None = self.manager.store.proxy_by_id.get(plan.proxy)
        if not entry:
            raise NewProfilesError('The proxy for the new profiles is deleted: choose another one')

        # A proxy with one exit gives it to every profile, a range of ports ends.
        left_count: int | None = self.families.count_free_exits(entry)
        if left_count is not None and len(self.manager.store.parse_proxy(entry).ports) > 1:
            if left_count < plan.count:
                raise NewProfilesError(
                    f'This proxy has {left_count} free ports for {plan.count} profiles',
                )

        return [entry.proxy_id] * plan.count

    def check(self, plan: NewProfiles):
        """
        Check that the profiles can be created and started.
        """
        self.pick_proxies(plan)
        setup: ChromeSetup = ChromeSetup(self.manager.store.settings)
        problem: str | None = setup.check_browser(plan.browser)
        if problem:
            raise NewProfilesError(problem)

    async def _make_one(self, plan: NewProfiles, proxy_id: str) -> Profile:
        """
        Create a profile with a device that no other one shows.
        """
        name: str = plan.name.strip() or 'Profile'
        draft: Profile = Profile(
            name=name,
            browser=plan.browser,
            fingerprint_platform=plan.platform if plan.browser is BrowserKind.ABS else None,
            proxy_id=proxy_id or None,
        )
        if proxy_id:
            switches: dict[str, bool] = self.manager.sticky.determine_switches(
                profile=draft,
                keep_one_ip=True,
            )
            draft = draft.model_copy(update=switches)
        seed: int = await asyncio.to_thread(self.manager.store.draw_seed, draft)

        return self.manager.store.save_profile(
            draft.model_copy(
                update={'name': self.manager.store.generate_name(name), 'seed': seed},
            ),
        )

    async def make(self, plan: NewProfiles) -> list[str]:
        """
        Create the profiles and return their ids.
        """
        proxy_by_profile: dict[str, str] = {}
        for proxy_id in self.pick_proxies(plan):
            profile: Profile = await self._make_one(plan=plan, proxy_id=proxy_id)
            proxy_by_profile[profile.profile_id] = proxy_id
        if plan.proxy:
            self.families.assign(proxy_by_profile=proxy_by_profile, keep_one_ip=True)

        return list(proxy_by_profile)
