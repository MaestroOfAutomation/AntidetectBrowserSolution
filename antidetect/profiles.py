from collections.abc import Coroutine, Iterator
from pathlib import Path

from pydantic import JsonValue

from antidetect.cookie_files import CookieFileParser, CookieFileWriter
from antidetect.extension_files import ExtensionPackage, ExtensionReader
from antidetect.extensions import ExtensionCatalog
from antidetect.library import LoopThread
from antidetect.manager import ProfileManager
from antidetect.profile_writer import ProfileWriter
from antidetect.store import ProfileNotFoundError, Store
from antidetect.structures import (
    ExitChange,
    Extension,
    HistoryEvent,
    ParsedCookies,
    ParsedVisits,
    Profile,
    ProfileCookies,
    ProfileFields,
    RestoredProfile,
    SavedCookies,
    SavedVisits,
    StorageState,
    TrashedProfile,
)
from antidetect.visit_files import VisitFileParser
from antidetect.warm_up.service import WarmUpService
from antidetect.warm_up.structures import WarmUpRequest, WarmUpRun
from antidetect.web_store import WebStore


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

    def read_cookies(
        self,
        reference: str,
        site: str | None = None,
    ) -> dict[str, JsonValue]:
        """
        Return the cookies of a profile as storage_state of Playwright.
        """
        read_cookies: ProfileCookies = self._run(
            self.manager.read_cookies(profile_id=reference, site=site),
        )
        state: StorageState = CookieFileWriter().generate_state(read_cookies)

        return state.model_dump(by_alias=True, exclude_none=True)

    def save_cookies(
        self,
        reference: str,
        cookies: str | Path | list[JsonValue] | dict[str, JsonValue],
        replace: bool = False,
    ) -> SavedCookies:
        """
        Save the cookies of a file, a text, a list or a storage_state in a profile.
        """
        parsed: ParsedCookies = CookieFileParser().parse_source(cookies)

        return self._run(
            self.manager.save_cookies(
                profile_id=reference,
                parsed=parsed,
                replace=replace,
            ),
        )

    def import_browsing_history(
        self,
        reference: str,
        path: str | Path,
    ) -> SavedVisits:
        """
        Add the browsing history of another browser from its file to a closed profile.
        """
        parsed: ParsedVisits = VisitFileParser().parse_file(Path(path))

        return self._run(
            self.manager.save_visits(profile_id=reference, parsed=parsed),
        )

    def warm_up(self, *references: str, **options: object) -> list[WarmUpRun]:
        """
        Let closed profiles search, read sites and watch videos, and wait for the end.
        """
        request: WarmUpRequest = WarmUpRequest.model_validate(options)
        profile_ids: list[str] = [
            self.store.get_profile(reference).profile_id
            for reference in references
        ]
        service: WarmUpService = WarmUpService(self.manager)
        loop_thread: LoopThread = LoopThread()
        loop_thread.start()
        try:
            return loop_thread.run(
                service.run(profile_ids=profile_ids, request=request),
            )

        finally:
            # Trap: Ctrl+C ends only the wait here, Chrome and its driver would go on.
            loop_thread.run(service.stop_all())
            loop_thread.stop()

    def list_extensions(self) -> list[Extension]:
        """
        Return the unpacked extensions of the app.
        """
        return ExtensionCatalog(self.store).list_extensions()

    def add_extension(
        self,
        source: str | Path,
        every_profile: bool = False,
    ) -> Extension:
        """
        Add an extension from a folder, a .zip, a .crx or a link of the Chrome Web Store.
        """
        reader: ExtensionReader = ExtensionReader()
        extension_id: str | None = WebStore.find_extension_id(str(source))
        package: ExtensionPackage | None = None
        if extension_id:
            package = reader.read_archive(
                self._run(WebStore().fetch(extension_id)),
            )

        return ExtensionCatalog(self.store).install(
            package=package or reader.read(source),
            is_shared=every_profile,
        )

    def delete(self, reference: str, forever: bool = False):
        """
        Move a profile into the trash, or delete it at once with its cookies and logins.
        """
        self._run(
            self.manager.delete_profile(
                profile_id=reference,
                is_forever=forever,
            ),
        )
        self.manager.trash.clean()

    def list_deleted(self) -> list[TrashedProfile]:
        """
        Return the profiles of the trash, the last deleted one first.
        """
        self.manager.trash.clean()

        return self.manager.trash.list_profiles()

    def restore(self, reference: str) -> RestoredProfile:
        """
        Take a deleted profile back, the answer tells what it could not keep.
        """
        return self._run(self.manager.restore_profile(reference))
