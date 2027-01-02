import asyncio
import re

from antidetect.ai.structures import (
    AiRun,
    AiTask,
    NewProfiles,
    ValueSource,
)
from antidetect.ai.value_book import PLACEHOLDER_PATTERN, ValueBook
from antidetect.manager import ProfileManager
from antidetect.proxy_family import ProxyFamilies
from antidetect.store import ProfileNotFoundError, Store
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

    @staticmethod
    def fill_name(template: str, text_by_name: dict[str, str]) -> str:
        """
        Put the values that are known into a name: 'Shop {city} {phone}' -> 'Shop Berlin'.
        """
        filled: str = ValueBook(text_by_name).fill(template)
        known: str = PLACEHOLDER_PATTERN.sub('', filled)
        name: str = ' '.join(known.split())
        if known != filled:
            name = name.strip(' -_.,:/|')

        return name[:80].rstrip() or 'Profile'

    @staticmethod
    def list_name_values(task: AiTask) -> list[str]:
        """
        Return the values that the name of a profile can show, passwords and codes stay out of it.
        """
        return [
            name
            for name in ValueBook.list_names(task.prompt)
            if not ValueBook.is_secret_name(name)
            and not task.source_by_name.get(name, ValueSource()).is_hidden
            and f'{{{name}}}' in task.run_prompt
        ]

    def find_name_problem(self, task: AiTask) -> str | None:
        """
        Find a value that the name of the new profiles cannot show.
        """
        shown_names: list[str] = self.list_name_values(task)
        asked_names: list[str] = ValueBook.list_names(task.run_prompt)
        for name in ValueBook.list_names(task.new_profiles.name):
            if name in shown_names:
                continue

            if name in asked_names:
                return (
                    f'{{{name}}} cannot be in the name of a profile: '
                    'passwords and codes stay out of it'
                )

            if name in ValueBook.list_names(task.prompt):
                return (
                    f'{{{name}}} cannot be in the name of a profile: '
                    'the AI finds it only in the run'
                )

            return (
                f'The name of the profiles has {{{name}}}, the text of the '
                'task does not'
            )

        return None

    def rename(self, run: AiRun):
        """
        Name the new profile of a run by its values, a name that the person has given stays.
        """
        if not run.name_template:
            return

        store: Store = self.manager.store
        profile: Profile | None = store.profile_by_id.get(run.profile_id)
        if not profile or profile.name != run.profile_name:
            return

        name: str = self.fill_name(
            template=run.name_template,
            text_by_name=run.text_by_name,
        )
        # 'Shop Berlin 2' is the second one in Berlin.
        if re.fullmatch(rf'{re.escape(name)}( \d+)?', profile.name):
            return

        asked_names: list[str] = ValueBook.list_names(run.name_template)
        if not run.text_by_name.keys() & set(asked_names):
            name = store.generate_name(name)
        elif store.find_profile(name):
            name = store.generate_name(base=name, first_index=2)
        try:
            store.update_profile(profile_id=run.profile_id, changes={'name': name})

        except ProfileNotFoundError:
            return

        run.profile_name = name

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

    async def _make_one(self, plan: NewProfiles, proxy_id: str) -> Profile:
        """
        Create a profile with a device that no other one shows.
        """
        name: str = self.fill_name(template=plan.name, text_by_name={})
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
