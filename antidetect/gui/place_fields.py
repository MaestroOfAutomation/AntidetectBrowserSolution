from collections.abc import Callable, Sequence
from functools import partial

from nicegui import ui
from nicegui.events import ValueChangeEventArguments

from antidetect.ai.constants import NEW_PROFILE_LIMIT
from antidetect.ai.profile_maker import ProfileMaker
from antidetect.ai.structures import (
    AiRun,
    AiTask,
    NewProfiles,
    ValueKind,
    ValueSource,
)
from antidetect.ai.value_book import ValueBook
from antidetect.constants import NEW_PROFILE_ID
from antidetect.gui.constants import (
    BROWSER_TITLE_BY_KIND,
    FINGERPRINT_PLATFORM_TITLE_BY_NAME,
    NEW_PROFILES_HINT,
    OWN_PROFILES_HINT,
    PLACE_TITLES,
)
from antidetect.gui.device import DeviceFields
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished, say_titles
from antidetect.gui.proxy_field import ProxyActions
from antidetect.gui.slots import PROXY_OPTION_LABEL, PROXY_OPTION_SLOT
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Buttons, PropertySheet, Segments
from antidetect.store import Store
from antidetect.structures import BrowserKind, FingerprintPlatform, Profile


class PlaceFields:
    """
    Profiles of a task, the ones that are there or new ones for each start.
    """

    def __init__(self, state: GuiState, on_change: Callable[[], object]):
        self.state: GuiState = state
        self.store: Store = state.manager.store
        self.maker: ProfileMaker = state.ai.profile_maker
        self.on_change: Callable[[], object] = on_change
        self.proxy_actions: ProxyActions = ProxyActions(state)
        self.task: AiTask = AiTask()
        self.past_runs: Sequence[AiRun] = ()
        self.segments: Segments = Segments(
            titles=say_titles(PLACE_TITLES),
            on_pick=self._pick_place,
            label=say('Where to run'),
        )
        self.shown_state: tuple[object, ...] = ()
        self.choice_box: ui.element | None = None
        self.hint_box: ui.element | None = None
        self.box: ui.element | None = None
        self.own_box: ui.element | None = None
        self.profile_select: ui.select | None = None
        self.name_input: ui.input | None = None
        self.names_box: ui.element | None = None
        self.name_label: ui.label | None = None

    def _change(self, changes: dict[str, object]):
        """
        Change what the new profiles are.
        """
        self.task.new_profiles = self.task.new_profiles.model_copy(
            update=changes,
        )
        self.on_change()

    def _set_count(self, event: ValueChangeEventArguments):
        """
        Remember how many profiles a start creates.
        """
        if event.value and 1 <= event.value <= NEW_PROFILE_LIMIT:
            self._change({'count': int(event.value)})

    def _add_to_name(self, name: str):
        """
        Put a value of the task at the end of the name.
        """
        template: str = self.task.new_profiles.name.rstrip()
        self.name_input.set_value(f'{template} {{{name}}}'.lstrip())

    def show_names(self):
        """
        Offer the values of the task for the name of the new profiles and show a wrong one.
        """
        if not self.task.uses_new_profiles:
            return

        problem: str | None = self.maker.find_name_problem(self.task)
        self.name_label.set_text(say_finished(problem or ''))
        names: list[str] = [
            name
            for name in self.maker.list_name_values(self.task)
            if f'{{{name}}}' not in self.task.new_profiles.name
        ]
        self.names_box.clear()
        self.names_box.set_visibility(bool(names))
        with self.names_box:
            ui.label(say('Add to the name:')).classes('hint')
            for name in names:
                Buttons.link(
                    f'{{{name}}}',
                    on_click=partial(self._add_to_name, name),
                )

    def _set_name(self, event: ValueChangeEventArguments):
        """
        Remember how the new profiles are called.
        """
        self._change({'name': event.value or ''})
        self.show_names()

    def _show_names_of_own(self):
        """
        Show the name of the chosen profile or how many there are, the card has all names.
        """
        names: list[str] = [
            self.store.profile_by_id[profile_id].name
            for profile_id in self.task.profile_ids
            if profile_id in self.store.profile_by_id
        ]
        text: str = names[0] if names else say('Choose the profiles')
        if len(names) > 1:
            text = say('{count} profiles', count=len(names))
        self.profile_select.props['display-value'] = text
        self.own_box.props['data-full'] = '\n'.join(names) if len(names) > 1 else ''

    def _set_profiles(self, event: ValueChangeEventArguments):
        """
        Remember the chosen profiles.
        """
        self.task.profile_ids = list(event.value)
        self._show_names_of_own()
        self.on_change()

    def list_profiles(self) -> list[Profile]:
        """
        Return the profiles by their names.
        """
        return sorted(
            self.store.profile_by_id.values(),
            key=lambda profile: Formatter.sort_name(profile.name),
        )

    def _pick_place(self, place: str):
        """
        Run in new profiles or in own ones.
        """
        self.task.uses_new_profiles = place == NEW_PROFILE_ID
        self.show()
        self.on_change()

    def show_own(self):
        """
        Choose the own profiles for a task that makes no sense in new ones.
        """
        self.segments.press('own')
        self._pick_place('own')

    def _list_past_runs(self) -> list[AiRun]:
        """
        Return the runs that are repeated and whose profiles are still there.
        """
        return [
            run
            for run in self.past_runs
            if run.profile_id in self.store.profile_by_id
        ]

    def _take_past_profiles(self):
        """
        Run in the profiles that the shown runs have made, with the values typed for them.
        """
        runs: list[AiRun] = self._list_past_runs()
        self.task.uses_new_profiles = False
        self.task.profile_ids = [run.profile_id for run in runs]
        source_by_name: dict[str, ValueSource] = self.task.source_by_name
        own_names: list[str] = [
            name
            for name in ValueBook.list_names(self.task.prompt)
            if source_by_name.get(name, ValueSource()).kind is ValueKind.OWN
        ]
        for run in runs:
            for name in own_names:
                self.task.set_typed_text(
                    row_id=run.profile_id,
                    name=name,
                    text=run.text_by_name.get(name, ''),
                )
        self.show_own()

    def _add_past_profiles(self):
        """
        Offer to repeat runs in the profiles that they have made.
        """
        count: int = len(self._list_past_runs())
        if not count:
            return

        text: str = say('The {count} profiles of these runs are still there.', count=count)
        title: str = say('Run in them again')
        if count == 1:
            text = say('The profile of this run is still there.')
            title = say('Run in it again')
        with ui.element('div').classes('sheet-line tag-links'):
            ui.label(text).classes('hint')
            Buttons.link(title, on_click=self._take_past_profiles)

    def _pick_browser(self, event: ValueChangeEventArguments):
        """
        Take another browser, only abs shows another system.
        """
        self._change({'browser': BrowserKind(event.value)})
        self.show()

    def _add_count(self, plan: NewProfiles):
        """
        Add how many profiles a start creates and how they are called.
        """
        count_input: ui.number = ui.number(
            value=plan.count,
            min=1,
            max=NEW_PROFILE_LIMIT,
            format='%d',
            on_change=self._set_count,
        )
        count_input.props('outlined dense').classes('new-count')
        PropertySheet.name_control(count_input, say('How many profiles'))
        self.name_input = ui.input(
            value=plan.name,
            on_change=self._set_name,
        )
        self.name_input.props('outlined dense')
        self.name_input.props['prefix'] = say('Name')
        PropertySheet.name_control(self.name_input, say('Name of the profiles'))

    def _add_browser(self, plan: NewProfiles):
        """
        Add the browser of the new profiles and the system that sites see.
        """
        browser_select: ui.select = ui.select(
            {
                kind.value: title
                for kind, title in BROWSER_TITLE_BY_KIND.items()
                if kind is not BrowserKind.ABS or self.state.is_abs_available()
            },
            value=plan.browser.value,
            on_change=self._pick_browser,
        )
        browser_select.props('outlined dense options-dense')
        PropertySheet.name_control(browser_select, say('Browser'))
        if plan.browser is not BrowserKind.ABS:
            return

        system_name: str = plan.platform.value if plan.platform else ''
        system_select: ui.select = ui.select(
            DeviceFields.list_system_titles(
                titles=say_titles(FINGERPRINT_PLATFORM_TITLE_BY_NAME),
                current=system_name,
            ),
            value=system_name,
            on_change=lambda event: self._change({
                'platform': FingerprintPlatform(event.value) if event.value else None,
            }),
        )
        system_select.props('outlined dense options-dense')
        PropertySheet.name_control(system_select, say('System that sites see'))

    def _add_proxy(self, plan: NewProfiles):
        """
        Add the proxy of the new profiles.
        """
        proxy_select: ui.select = ui.select(
            self.proxy_actions.generate_options(plan.proxy),
            value=plan.proxy,
            with_input=True,
            on_change=lambda event: self._change({'proxy': event.value or ''}),
        )
        proxy_select.props('outlined dense options-dense')
        proxy_select.props[':option-label'] = PROXY_OPTION_LABEL
        proxy_select.add_slot('option', PROXY_OPTION_SLOT)
        PropertySheet.name_control(proxy_select, say('Proxy of the new profiles'))

    def _show_new(self):
        """
        Show the fields of the profiles that the start creates.
        """
        plan: NewProfiles = self.task.new_profiles
        with self.choice_box:
            self._add_count(plan)
        with self.hint_box:
            self.name_label = ui.label().classes('hint warn')
            self.names_box = ui.element('div').classes('sheet-line tag-links')
            self.show_names()
            ui.label(say(NEW_PROFILES_HINT)).classes('hint')
            self._add_past_profiles()
        with self.box:
            with PropertySheet.add_row(say('Browser')):
                with ui.element('div').classes('typed-line'):
                    self._add_browser(plan)
            with PropertySheet.add_row(say('Proxy')):
                self._add_proxy(plan)

    def _show_own(self):
        """
        Show the choice of the profiles that are there.
        """
        name_by_id: dict[str, str] = {
            profile.profile_id: profile.name
            for profile in self.list_profiles()
        }
        with self.choice_box:
            self.own_box = ui.element('div').classes('own-profiles full-list')
        with self.own_box:
            self.profile_select = ui.select(
                name_by_id,
                value=self.task.profile_ids,
                multiple=True,
                with_input=True,
                on_change=self._set_profiles,
            )
            self.profile_select.props('outlined dense options-dense')
            self.profile_select.props('popup-content-class="select-popup own-options"')
            PropertySheet.name_control(self.profile_select, say('Profiles'))
            self._show_names_of_own()
            self._add_tag_links()
        with self.hint_box:
            ui.label(say(OWN_PROFILES_HINT)).classes('hint')

    def _add_tag_links(self):
        """
        Add links above the options that choose all profiles or those with a tag.
        """
        profiles: list[Profile] = self.list_profiles()
        if len(profiles) < 2:
            return

        ids_by_title: dict[str, list[str]] = {
            say('profiles|All'): [profile.profile_id for profile in profiles],
        }
        tags: set[str] = {
            tag
            for profile in profiles
            for tag in profile.tags
        }
        for tag in sorted(tags):
            ids_by_title[tag] = [
                profile.profile_id
                for profile in profiles
                if tag in profile.tags
            ]

        with (
            self.profile_select.add_slot('before-options'),
            ui.element('div').classes('option-links'),
        ):
            for title, profile_ids in ids_by_title.items():
                Buttons.link(
                    f'{title} {len(profile_ids)}',
                    on_click=partial(
                        self.profile_select.set_value,
                        profile_ids,
                    ),
                )
            Buttons.link(
                say('profiles|None'),
                on_click=partial(self.profile_select.set_value, []),
            )

    def _generate_state(self) -> tuple[object, ...]:
        """
        Return what the other pages can change in the fields.
        """
        return (
            [
                (profile.profile_id, profile.name, profile.tags)
                for profile in self.list_profiles()
            ],
            self.proxy_actions.generate_options(self.task.new_profiles.proxy),
        )

    def show(self):
        """
        Show the fields of the picked place.
        """
        for box in (self.choice_box, self.hint_box, self.box):
            box.clear()
        if self.task.uses_new_profiles:
            self._show_new()
        else:
            self._show_own()
        self.shown_state = self._generate_state()

    def refresh(self):
        """
        Show the fields again when the profiles or the proxies have changed on their pages.
        """
        if self._generate_state() != self.shown_state:
            self.show()

    def render(self, task: AiTask, past_runs: Sequence[AiRun]):
        """
        Add the fields to the current container.
        """
        self.task = task
        self.past_runs = past_runs
        with PropertySheet.add_row(say('Profiles')):
            with ui.element('div').classes('place-line'):
                self.segments.render(NEW_PROFILE_ID if task.uses_new_profiles else 'own')
                self.choice_box = ui.element('div').classes('typed-line')
            self.hint_box = ui.element('div').classes('place-hints')
        self.box = ui.element('div').classes('sheet')
        self.show()
