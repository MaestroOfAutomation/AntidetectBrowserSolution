from collections.abc import Callable
from functools import partial

from antidetect.gui.constants import WARM_UP_NEW_ONES_TEXT, WARM_UP_NEW_TEXT
from antidetect.gui.language import say
from antidetect.gui.launch import ProfileStarter
from antidetect.gui.state import GuiState
from antidetect.gui.warm_up_dialog import WarmUpDialog
from antidetect.gui.widgets import Toast
from antidetect.store import Store
from antidetect.structures import Profile


class WarmUpHint:
    """
    Notice about warm-ups for a person who makes new profiles and has never warmed one up.
    """

    def __init__(
        self,
        state: GuiState,
        starter: ProfileStarter,
        open_profiles: Callable[[], None] | None = None,
    ):
        self.state: GuiState = state
        self.store: Store = state.manager.store
        self.starter: ProfileStarter = starter
        self.open_profiles: Callable[[], None] | None = open_profiles

    def _open(self, profile_ids: list[str]):
        """
        Ask for the wishes for a warm-up of the new profiles that are still there.
        """
        profiles: list[Profile] = [
            self.store.profile_by_id[profile_id]
            for profile_id in profile_ids
            if profile_id in self.store.profile_by_id
        ]
        if not profiles:
            return

        if self.open_profiles:
            self.open_profiles()
        WarmUpDialog(
            state=self.state,
            starter=self.starter,
            profiles=profiles,
        ).show()

    def show(self, profile_ids: list[str]) -> bool:
        """
        Offer a warm-up of new profiles, return False when nobody needs the offer.
        """
        if not profile_ids or self.store.settings.is_warm_up_known:
            return False

        text: str = say(WARM_UP_NEW_ONES_TEXT, count=len(profile_ids))
        if len(profile_ids) == 1:
            profile: Profile = self.store.get_profile(profile_ids[0])
            text = say(WARM_UP_NEW_TEXT, profile=profile.name)
        Toast.show_button(
            text=text,
            button_title=say('Warm up…'),
            on_click=partial(self._open, profile_ids),
            timeout_ms=15000,
        )

        return True
