from collections import Counter
from functools import partial

from nicegui import ui
from nicegui.events import ValueChangeEventArguments

from antidetect.browser import ChromeSetup
from antidetect.gui.constants import (
    CHROME_LEFT_TEXT,
    FEW_DEVICES_TEXT,
    KEEPS_DEVICE_TEXT,
    NEW_DEVICES_TEXT,
    USED_DEVICE_TEXT,
    USED_DEVICES_TEXT,
)
from antidetect.gui.fingerprint import FingerprintActions
from antidetect.gui.language import say
from antidetect.gui.rows import RowGenerator
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Buttons
from antidetect.store import Store
from antidetect.structures import (
    AlikeProfiles,
    BrowserKind,
    FingerprintPlatform,
    Profile,
)


class AlikeDialog:
    """
    Choice of the profiles that get an own device in place of a shared one.
    """

    def __init__(self, state: GuiState, actions: FingerprintActions):
        self.state: GuiState = state
        self.store: Store = state.manager.store
        self.actions: FingerprintActions = actions
        self.picked_ids: list[str] = []
        self.dialog: ui.dialog | None = None
        self.change_button: ui.button | None = None

    def _show_count(self):
        """
        Show how many devices the button changes.
        """
        count: int = len(self.picked_ids)
        self.change_button.set_text(
            say('Change {count} devices', count=count) if count else say('Change devices'),
        )
        self.change_button.set_enabled(bool(count))

    def _pick(self, profile_id: str, event: ValueChangeEventArguments):
        """
        Take a profile into the change or leave it out.
        """
        if event.value:
            self.picked_ids.append(profile_id)
        else:
            self.picked_ids.remove(profile_id)
        self._show_count()

    def _change(self):
        """
        Give the picked profiles new devices.
        """
        self.dialog.close()
        self.actions.renew_devices([
            self.store.get_profile(profile_id)
            for profile_id in self.picked_ids
            if profile_id in self.store.profile_by_id
        ])

    @staticmethod
    def _take_free(
        profiles: list[Profile],
        alike_by_id: dict[str, AlikeProfiles],
    ) -> list[str]:
        """
        Return the first profiles that this computer has new devices for.
        """
        profile_ids: list[str] = []
        count_by_platform: Counter[FingerprintPlatform] = Counter()
        for profile in profiles:
            platform: FingerprintPlatform = ChromeSetup.determine_platform(
                profile,
            )
            if (
                    count_by_platform[platform]
                    < alike_by_id[profile.profile_id].free_count
            ):
                count_by_platform[platform] += 1
                profile_ids.append(profile.profile_id)

        return profile_ids

    def _add_pick(self, profile: Profile, alike: AlikeProfiles):
        """
        Add a profile with whose device it shows.
        """
        text: str = RowGenerator.generate_alike_text(alike)
        if self.store.has_browser_data(profile):
            text += f'. {say(USED_DEVICE_TEXT)}'
        with ui.element('div').classes('pick'):
            checkbox: ui.checkbox = ui.checkbox(
                profile.name,
                value=profile.profile_id in self.picked_ids,
                on_change=partial(self._pick, profile.profile_id),
            )
            checkbox.props('dense')
            ui.label(say(KEEPS_DEVICE_TEXT) if alike.is_kept else text).classes('hint')

    def _generate_hints(
        self,
        movable: list[Profile],
        shared: list[Profile],
        alike_by_id: dict[str, AlikeProfiles],
    ) -> list[str]:
        """
        Generate who is not picked and why and when an open browser shows its new device.
        """
        hints: list[str] = []
        free_count: int = len(
            self._take_free(profiles=shared, alike_by_id=alike_by_id),
        )
        if free_count < len(shared):
            hints.append(say(FEW_DEVICES_TEXT, count=free_count))
        if any(map(self.store.has_browser_data, shared)):
            hints.append(say(USED_DEVICES_TEXT))
        chrome_count: int = len(alike_by_id) - len(movable)
        if chrome_count:
            hints.append(say(CHROME_LEFT_TEXT, count=chrome_count))
        if any(
            self.state.manager.is_running(profile.profile_id)
            for profile in movable
        ):
            hints.append(say('Open browsers show the new device after a restart.'))

        return hints

    def show(self, alike_by_id: dict[str, AlikeProfiles]):
        """
        Ask which of the profiles with a shared device get another one.
        """
        profiles: list[Profile] = [
            self.store.get_profile(profile_id)
            for profile_id in alike_by_id
        ]
        movable: list[Profile] = [
            profile
            for profile in profiles
            if profile.browser is BrowserKind.ABS
        ]
        shared: list[Profile] = [
            profile
            for profile in movable
            if not alike_by_id[profile.profile_id].is_kept
        ]
        self.picked_ids = self._take_free(
            profiles=[
                profile
                for profile in shared
                if not self.store.has_browser_data(profile)
            ],
            alike_by_id=alike_by_id,
        )
        with ui.dialog() as self.dialog, ui.card().props('flat').classes('dialog wide'):
            ui.label(say('Which profiles get a new device?')).classes('dialog-title')
            ui.label(say(NEW_DEVICES_TEXT))
            with ui.element('div').classes('picks'):
                for profile in movable:
                    self._add_pick(
                        profile=profile,
                        alike=alike_by_id[profile.profile_id],
                    )
            hints: list[str] = self._generate_hints(
                movable=movable,
                shared=shared,
                alike_by_id=alike_by_id,
            )
            for hint in hints:
                ui.label(hint).classes('hint')
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Cancel'), on_click=self.dialog.close)
                self.change_button = Buttons.primary('', on_click=self._change)
        self._show_count()
        self.dialog.open()
