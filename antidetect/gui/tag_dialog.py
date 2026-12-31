from collections import Counter
from functools import partial

from nicegui import ui
from nicegui.events import ValueChangeEventArguments

from antidetect.gui.constants import TAGS_CHANGED_TEXT
from antidetect.gui.language import say
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Buttons, PropertySheet, Toast
from antidetect.store import Store
from antidetect.structures import Profile


class TagDialog:
    """
    Dialog with the tags of selected profiles that adds and removes them.
    """

    def __init__(self, state: GuiState, profiles: list[Profile]):
        self.state: GuiState = state
        self.store: Store = state.manager.store
        self.profiles: list[Profile] = profiles
        self.wish_by_tag: dict[str, bool] = {}
        self.dialog: ui.dialog | None = None
        self.tag_input: ui.input | None = None

    def _generate_tags(self, profile: Profile) -> list[str]:
        """
        Generate the tags of a profile after the changes, the new ones come last.
        """
        tags: list[str] = [
            tag
            for tag in profile.tags
            if self.wish_by_tag.get(tag, True)
        ]
        added_tags: list[str] = [
            tag
            for tag, is_wished in self.wish_by_tag.items()
            if is_wished and tag not in tags
        ]

        return tags + added_tags

    def _set_tags(self, tags_by_id: dict[str, list[str]]):
        """
        Save the tags of the profiles that are still there.
        """
        for profile_id, tags in tags_by_id.items():
            if profile_id in self.store.profile_by_id:
                self.store.update_profile(
                    profile_id=profile_id,
                    changes={'tags': tags},
                )
        self.state.mark_changed()

    def _save(self):
        """
        Add and remove the tags, the notice about it takes the change back.
        """
        typed_tag: str = (self.tag_input.value or '').strip()
        if typed_tag:
            self.wish_by_tag[typed_tag] = True
        self.dialog.close()
        old_tags_by_id: dict[str, list[str]] = {}
        new_tags_by_id: dict[str, list[str]] = {}
        for profile in self.profiles:
            tags: list[str] = self._generate_tags(profile)
            if tags != profile.tags:
                old_tags_by_id[profile.profile_id] = profile.tags
                new_tags_by_id[profile.profile_id] = tags
        if not new_tags_by_id:
            return

        self._set_tags(new_tags_by_id)
        Toast.show_undo(
            text=say(TAGS_CHANGED_TEXT, count=len(new_tags_by_id)),
            on_undo=partial(self._set_tags, old_tags_by_id),
        )

    def _pick(self, tag: str, event: ValueChangeEventArguments):
        """
        Take the wish for a tag, a dash leaves it to the profiles that have it.
        """
        if event.value is None:
            self.wish_by_tag.pop(tag, None)
        else:
            self.wish_by_tag[tag] = event.value

    def _add_pick(self, tag: str, tag_count: int):
        """
        Add the checkbox of a tag, a dash means that only a part of the profiles has it.
        """
        count: int = len(self.profiles)
        is_everywhere: bool = tag_count == count
        with ui.element('div').classes('pick'):
            checkbox: ui.checkbox = ui.checkbox(
                tag,
                value=True if is_everywhere else None,
                on_change=partial(self._pick, tag),
            )
            checkbox.props('dense')
            if not is_everywhere:
                checkbox.props('toggle-indeterminate')
                ui.label(
                    say(
                        '{done_count} of {count} profiles',
                        done_count=tag_count,
                        count=count,
                    ),
                ).classes('hint')

    def show(self):
        """
        Ask which tags the profiles get and lose.
        """
        count_by_tag: Counter[str] = Counter(
            tag
            for profile in self.profiles
            for tag in profile.tags
        )
        known_tags: set[str] = {
            tag
            for profile in self.store.list_profiles()
            for tag in profile.tags
        }
        with (
            ui.dialog() as self.dialog,
            ui.card().props('flat').classes('dialog'),
        ):
            title: str = say('Tag {count} profiles', count=len(self.profiles))
            ui.label(title).classes('dialog-title')
            if count_by_tag:
                with ui.element('div').classes('picks'):
                    for tag in sorted(count_by_tag, key=str.lower):
                        self._add_pick(tag=tag, tag_count=count_by_tag[tag])
            self.tag_input = ui.input(
                placeholder=say('New tag'),
                autocomplete=sorted(known_tags),
            )
            self.tag_input.props('autofocus').classes('w-full')
            PropertySheet.name_control(control=self.tag_input, title=say('New tag'))
            self.tag_input.on('keydown.enter', self._save)
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Cancel'), on_click=self.dialog.close)
                Buttons.primary(say('Save'), on_click=self._save)
        self.dialog.on('hide', self.dialog.delete)
        self.dialog.open()
