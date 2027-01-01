import asyncio
from collections import Counter
from functools import partial

from nicegui import ui
from nicegui.events import ValueChangeEventArguments

from antidetect.extensions import ExtensionCatalog
from antidetect.gui.constants import (
    EXTENSION_PLACE_TITLES,
    SHARED_EXTENSION_HINT,
    VISIBLE_EXTENSION_TEXT,
)
from antidetect.gui.extension_face import ExtensionFace
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Buttons, PropertySheet, Segments
from antidetect.structures import Extension, ExtensionPlace, Profile


class PlacePicker:
    """
    Choice of the profiles that load an extension.
    """

    def __init__(
        self,
        state: GuiState,
        extension: Extension,
        is_new: bool = False,
    ):
        self.state: GuiState = state
        self.extension: Extension = extension
        self.is_new: bool = is_new
        self.catalog: ExtensionCatalog = ExtensionCatalog(state.manager.store)
        self.profiles: list[Profile] = sorted(
            state.manager.store.list_profiles(),
            key=lambda profile: Formatter.sort_name(profile.name),
        )
        self.users: list[Profile] = (
            []
            if is_new
            else self.catalog.list_users(extension)
        )
        self.tags: set[str] = set(extension.tags)
        self.profile_ids: set[str] = {user.profile_id for user in self.users}
        self.kind: str = self._determine_kind()
        self.search: str = ''
        self.shown_limit: int = 200
        self.picks: ui.element | None = None
        self.search_input: ui.input | None = None
        self.count_label: ui.label | None = None
        self.change_label: ui.label | None = None
        self.shared_label: ui.label | None = None
        self.visible_warning: ui.element | None = None
        self.open_label: ui.label | None = None

    def _determine_kind(self) -> str:
        """
        Return the choice that the person sees first.
        """
        if self.is_new:
            return 'profiles' if self.extension.is_visible else 'all'

        if self.extension.is_shared:
            return 'all'

        if self.extension.tags:
            return 'tags'

        return 'profiles' if self.users else 'none'

    def generate_place(self) -> ExtensionPlace:
        """
        Generate the place that the person has chosen.
        """
        return ExtensionPlace(
            every_profile=self.kind == 'all',
            tags=tuple(sorted(self.tags)) if self.kind == 'tags' else (),
            profile_ids=(
                tuple(sorted(self.profile_ids))
                if self.kind == 'profiles'
                else ()
            ),
        )

    def _show_outcome(self):
        """
        Show how many profiles will load the extension and what changes for them.
        """
        users: list[Profile] = self.catalog.list_place(self.generate_place())
        user_ids: set[str] = {user.profile_id for user in users}
        old_ids: set[str] = {user.profile_id for user in self.users}
        new_names: list[str] = [
            profile.name
            for profile in self.profiles
            if profile.profile_id in user_ids - old_ids
        ]
        lost_names: list[str] = [
            profile.name
            for profile in self.profiles
            if profile.profile_id in old_ids - user_ids
        ]
        changes: list[str] = []
        if new_names and not self.is_new:
            changes.append(say('New: {names}.', names=Formatter.names(new_names)))
        if lost_names:
            changes.append(
                say('No longer in {names}.', names=Formatter.names(lost_names)),
            )
        self.count_label.set_text(
            say('It loads in {count} profiles.', count=len(users)),
        )
        self.change_label.set_text(Formatter.sentences(changes))
        is_shared: bool = self.kind == 'all'
        self.shared_label.set_visibility(is_shared)
        self.visible_warning.set_visibility(
            self.extension.is_visible
            and (self.is_new or is_shared or len(users) > 1),
        )
        changed_ids: set[str] = user_ids ^ old_ids
        self.open_label.set_visibility(
            any(map(self.state.manager.is_running, changed_ids)),
        )

    def _pick(
        self,
        chosen: set[str],
        value: str,
        event: ValueChangeEventArguments,
    ):
        """
        Take a tag or a profile into the choice or out of it.
        """
        if event.value:
            chosen.add(value)
        else:
            chosen.discard(value)
        self._show_outcome()

    def _add_pick(self, chosen: set[str], value: str, title: str, note: str):
        """
        Add the checkbox of a tag or a profile.
        """
        with ui.element('div').classes('place-pick'):
            checkbox: ui.checkbox = ui.checkbox(
                title,
                value=value in chosen,
                on_change=partial(self._pick, chosen, value),
            )
            checkbox.props('dense')
            ui.label(note).classes('hint cut')

    def _add_tags(self):
        """
        Add the tags of the profiles with how many profiles have each one.
        """
        count_by_tag: Counter[str] = Counter(
            tag
            for profile in self.profiles
            for tag in profile.tags
        )
        count_by_tag.update(dict.fromkeys(self.tags, 0))
        if not count_by_tag:
            ui.label(say('No profile has a tag yet.')).classes('muted')
        for tag in sorted(count_by_tag, key=str.lower):
            self._add_pick(
                chosen=self.tags,
                value=tag,
                title=tag,
                note=say('{count} profiles', count=count_by_tag[tag]),
            )

    def _add_profiles(self):
        """
        Add the profiles whose name or tag has the typed text.
        """
        found: list[Profile] = [
            profile
            for profile in self.profiles
            if self.search.lower() in ' '.join([profile.name, *profile.tags]).lower()
        ]
        if not found:
            ui.label(say('No profile fits.')).classes('muted')
        for profile in found[:self.shown_limit]:
            self._add_pick(
                chosen=self.profile_ids,
                value=profile.profile_id,
                title=profile.name,
                note=Formatter.join(profile.tags),
            )
        if len(found) > self.shown_limit:
            ui.label(
                say(
                    'Type a name to see the other {count}.',
                    count=len(found) - self.shown_limit,
                ),
            ).classes('hint')

    def _show_picks(self):
        """
        Show the tags or the profiles to choose from.
        """
        self.search_input.set_visibility(
            self.kind == 'profiles' and len(self.profiles) > 8,
        )
        self.picks.set_visibility(self.kind in ('tags', 'profiles'))
        self.picks.clear()
        with self.picks:
            if self.kind == 'tags':
                self._add_tags()
            if self.kind == 'profiles':
                self._add_profiles()
        self._show_outcome()

    def _pick_kind(self, kind: str):
        """
        Choose between every profile, tags, single profiles and none.
        """
        self.kind = kind
        self._show_picks()

    def _type_search(self, event: ValueChangeEventArguments):
        """
        Show only the profiles that fit the typed text.
        """
        self.search = (event.value or '').strip()
        self._show_picks()

    def render(self):
        """
        Add the choice to the current container.
        """
        with ui.element('div').classes('place-choice'):
            kinds: Segments = Segments(
                titles={
                    kind: say(title)
                    for kind, title in EXTENSION_PLACE_TITLES.items()
                },
                on_pick=self._pick_kind,
                label=say('Load it in'),
            )
            kinds.render(self.kind)
            self.search_input = ui.input(
                placeholder=say('Name or tag'),
                value=self.search,
                on_change=self._type_search,
            )
            self.search_input.props('clearable debounce=200').classes('search w-full')
            PropertySheet.name_control(
                control=self.search_input,
                title=say('Name or tag'),
            )
            self.picks = ui.element('div').classes('place-picks')
            with ui.element('div').classes('place-outcome'):
                self.count_label = ui.label()
                self.change_label = ui.label().classes('hint')
                self.open_label = ui.label(
                    say('Open profiles change at their next start.'),
                ).classes('hint')
                self.shared_label = ui.label(
                    say(SHARED_EXTENSION_HINT),
                ).classes('hint')
                self.visible_warning = ExtensionFace.add_warning(
                    say(VISIBLE_EXTENSION_TEXT),
                )
        self._show_picks()


class PlaceDialog:
    """
    Dialog that changes the profiles that load an extension.
    """

    def __init__(self, state: GuiState, extension: Extension):
        self.state: GuiState = state
        self.extension: Extension = extension
        self.picker: PlacePicker = PlacePicker(state=state, extension=extension)
        self.dialog: ui.dialog | None = None

    async def _save(self):
        """
        Load the extension in the chosen profiles.
        """
        place: ExtensionPlace = self.picker.generate_place()
        self.dialog.close()
        await asyncio.to_thread(
            self.picker.catalog.place,
            extension=self.extension,
            place=place,
        )
        self.state.mark_changed()

    def show(self):
        """
        Show the choice in a new dialog.
        """
        with (
            ui.dialog() as self.dialog,
            ui.card().props('flat').classes('dialog place'),
        ):
            ui.label(
                say('Where {title} loads', title=self.extension.title),
            ).classes('dialog-title')
            self.picker.render()
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Cancel'), on_click=self.dialog.close)
                Buttons.primary(say('Save'), on_click=self._save)
        self.dialog.on('hide', self.dialog.delete)
        self.dialog.open()
