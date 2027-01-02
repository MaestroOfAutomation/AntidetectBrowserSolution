from functools import partial

from nicegui import ui

from antidetect.gui.browser_field import BrowserField
from antidetect.gui.constants import BROWSER_CHANGED_TEXT, BROWSER_CHANGES_TEXT
from antidetect.gui.language import say
from antidetect.gui.state import GuiState
from antidetect.gui.structures import ProfileForm
from antidetect.gui.widgets import Buttons, PropertySheet, Toast
from antidetect.store import Store
from antidetect.structures import BrowserKind, Profile


class BrowserDialog:
    """
    Question which browser several profiles get.
    """

    def __init__(self, state: GuiState, profiles: list[Profile]):
        self.state: GuiState = state
        self.store: Store = state.manager.store
        self.profiles: list[Profile] = profiles
        self.form: ProfileForm = ProfileForm(browser=self._determine_browser())
        self.browser_field: BrowserField = BrowserField(
            state=state,
            form=self.form,
            on_pick=self._show_choice,
        )
        self.warning_label: ui.label | None = None
        self.use_button: ui.button | None = None
        self.dialog: ui.dialog | None = None

    def _determine_browser(self) -> BrowserKind:
        """
        Return the browser that all profiles have, the one of new profiles when they differ.
        """
        browsers: set[BrowserKind] = {
            profile.browser
            for profile in self.profiles
        }
        if len(browsers) == 1:
            return browsers.pop()

        return self.state.determine_default_browser()

    def _list_changed(self) -> list[Profile]:
        """
        Return the profiles that have another browser than the picked one.
        """
        return [
            profile
            for profile in self.profiles
            if profile.browser is not self.form.browser
        ]

    def _show_choice(self):
        """
        Show what the picked browser changes and in how many profiles.
        """
        changed_count: int = len(self._list_changed())
        self.warning_label.set_visibility(bool(changed_count))
        self.use_button.set_text(
            say('Use for {count} profiles', count=changed_count or len(self.profiles)),
        )
        self.use_button.set_enabled(bool(changed_count))

    def _set_browsers(self, browser_by_id: dict[str, BrowserKind]):
        """
        Save the browsers of the profiles that are still there.
        """
        for profile_id, browser in browser_by_id.items():
            if profile_id in self.store.profile_by_id:
                self.store.update_profile(
                    profile_id=profile_id,
                    changes={'browser': browser},
                )
                self.state.forget_problem(profile_id)
        self.state.mark_changed()

    def _save(self):
        """
        Give the profiles the picked browser, the notice takes it back.
        """
        changed: list[Profile] = self._list_changed()
        old_browsers: dict[str, BrowserKind] = {
            profile.profile_id: profile.browser
            for profile in changed
        }
        self.dialog.close()
        self._set_browsers(dict.fromkeys(old_browsers, self.form.browser))
        Toast.show_undo(
            text=say(BROWSER_CHANGED_TEXT, count=len(changed)),
            on_undo=partial(self._set_browsers, old_browsers),
        )

    def show(self):
        """
        Ask which browser the profiles get.
        """
        with ui.dialog() as self.dialog, ui.card().props('flat').classes('dialog'):
            title: str = say('Browser for {count} profiles', count=len(self.profiles))
            ui.label(title).classes('dialog-title')
            with ui.element('div').classes('sheet'), PropertySheet.add_row(say('Browser')):
                self.browser_field.render()
            self.warning_label = ui.label(say(BROWSER_CHANGES_TEXT)).props('role=status')
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Cancel'), on_click=self.dialog.close)
                self.use_button = Buttons.primary(say('Use'), on_click=self._save)
        self._show_choice()
        self.dialog.on('hide', self.dialog.delete)
        self.dialog.open()
