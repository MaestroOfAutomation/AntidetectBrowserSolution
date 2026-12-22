from collections.abc import Coroutine, Iterator
from pathlib import Path

from antidetect.library import LoopThread
from antidetect.manager import ProfileManager
from antidetect.profile_writer import ProfileWriter
from antidetect.store import ProfileNotFoundError, Store
from antidetect.structures import (
    ExitChange,
    HistoryEvent,
    Profile,
    ProfileFields,
)


class Profiles:
    """
    Saved profiles of the app for a script, iterating gives them one by one.
    """

    def __init__(self, data_path: str | Path | None = None):
        self.manager: ProfileManager = ProfileManager(
            Path(data_path) if data_path else None,
        )
        self.store: Store = self.manager.store
        self.writer: ProfileWriter = self.manager.writer

    def __iter__(self) -> Iterator[Profile]:
        return iter(self.store.list_profiles())

    @staticmethod
    def _run(coroutine: Coroutine) -> object:
        """
        Run a coroutine of the manager in a loop of its own, an async script has one already.
        """
        loop_thread: LoopThread = LoopThread()
        loop_thread.start()
        try:
            return loop_thread.run(coroutine)

        finally:
            loop_thread.stop()

    def find(self, reference: str) -> Profile | None:
        """
        Return the profile with this name or id, None without one.
        """
        try:
            return self.store.get_profile(reference)

        except ProfileNotFoundError:
            return None

    def save(self, name: str, **fields: object) -> Profile:
        """
        Create a profile or change the given fields of an existing one.
        """
        given_fields: ProfileFields = ProfileFields.model_validate(fields)
        profile: Profile | None = self.find(name)
        if not profile:
            return self.writer.create_profile(name=name, fields=given_fields)

        return self.writer.change_profile(profile=profile, fields=given_fields)

    def clone(self, reference: str, name: str | None = None) -> Profile:
        """
        Copy the settings of a profile without its cookies, the copy shows another device.
        """
        return self.writer.clone_profile(
            profile=self.store.get_profile(reference),
            name=name,
        )

    def renew_fingerprint(self, reference: str) -> Profile:
        """
        Give a profile another device and keep its cookies, only on abs.
        """
        profile: Profile = self.store.get_profile(reference)

        return self.store.renew_fingerprint(
            profile_id=profile.profile_id,
            seed=self.writer.draw_seed(profile),
        )

    def reset(
        self,
        reference: str,
        new_fingerprint: bool = False,
        keep_exit: bool = False,
    ) -> ExitChange:
        """
        Delete the cookies, logins and tabs of a profile and take another exit of its proxy.
        """
        profile: Profile = self.store.get_profile(reference)
        seed: int | None = None
        if new_fingerprint:
            seed = self.writer.draw_seed(profile)

        return self._run(
            self.manager.reset_browser_data(
                profile_id=profile.profile_id,
                seed=seed,
                keep_exit=keep_exit,
            ),
        )

    def history(self, reference: str) -> list[HistoryEvent]:
        """
        Return the starts and resets of a profile with what sites saw, newest first.
        """
        profile: Profile = self.store.get_profile(reference)

        return self.manager.history.list_events(profile.profile_id)

    def delete(self, reference: str):
        """
        Delete a profile with its cookies and logins.
        """
        self._run(self.manager.delete_profile(reference))
