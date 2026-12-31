from collections import Counter
from collections.abc import Callable
from functools import partial

from nicegui import ui
from nicegui.events import ValueChangeEventArguments

from antidetect.gui.language import say
from antidetect.gui.widgets import PropertySheet
from antidetect.structures import Profile


class TagRow:
    """
    Tags with their counts above the profiles, a pressed one leaves only its profiles.
    """

    def __init__(self, on_pick: Callable[[], None]):
        self.on_pick: Callable[[], None] = on_pick
        self.button_limit: int = 40
        self.picked: list[str] = []
        self.shown_tags: list[str] = []
        self.button_by_tag: dict[str, ui.button] = {}
        self.count_label_by_tag: dict[str, ui.label] = {}
        self.row: ui.element | None = None
        self.button_box: ui.element | None = None
        self.tag_select: ui.select | None = None

    def is_fitting(self, profile: Profile) -> bool:
        """
        Check if a profile has one of the picked tags.
        """
        return not self.picked or not set(self.picked).isdisjoint(profile.tags)

    def _take_picked(self, event: ValueChangeEventArguments):
        """
        Leave the profiles with the tags that are picked now.
        """
        self.picked = event.value or []
        self.on_pick()

    def pick(self, tag: str):
        """
        Leave only the profiles with a tag, a picked one is taken out of the filter.
        """
        picked: list[str] = [tag]
        if tag in self.picked:
            picked = [other for other in self.picked if other != tag]
        self.tag_select.set_value(picked)

    def set_picked(self, tags: list[str]):
        """
        Pick the tags that a profile still has.
        """
        self.tag_select.set_value(
            [tag for tag in tags if tag in self.tag_select.options],
        )

    def _add_buttons(self, tags: list[str]):
        """
        Add the buttons of the tags in place of the old ones.
        """
        self.shown_tags = tags
        self.button_by_tag.clear()
        self.count_label_by_tag.clear()
        self.button_box.clear()
        with self.button_box:
            for tag in tags:
                button: ui.button = ui.button(
                    tag,
                    color=None,
                    on_click=partial(self.pick, tag),
                )
                button.props('flat no-caps').classes('tag-pick')
                button.props['title'] = tag
                with button:
                    self.count_label_by_tag[tag] = ui.label().classes('count')
                self.button_by_tag[tag] = button

    def show(self, profiles: list[Profile], found: list[Profile]):
        """
        Show the tags of all profiles, the most used first, with how many found profiles have each.
        """
        count_by_tag: Counter[str] = Counter(
            tag for profile in profiles for tag in set(profile.tags)
        )
        found_count_by_tag: Counter[str] = Counter(
            tag for profile in found for tag in set(profile.tags)
        )
        options: list[str] = sorted(count_by_tag)
        if options != self.tag_select.options:
            self.tag_select.set_options(
                options,
                value=[tag for tag in self.picked if tag in count_by_tag],
            )
        tags: list[str] = sorted(
            count_by_tag,
            key=lambda tag: (-count_by_tag[tag], tag.lower(), tag),
        )
        shown_tags: list[str] = [
            tag
            for index, tag in enumerate(tags)
            if index < self.button_limit or tag in self.picked
        ]
        if shown_tags != self.shown_tags:
            self._add_buttons(shown_tags)
        for tag, button in self.button_by_tag.items():
            is_picked: bool = tag in self.picked
            button.classes(
                add='pressed' if is_picked else None,
                remove=None if is_picked else 'pressed',
            )
            button.props['aria-pressed'] = 'true' if is_picked else 'false'
            self.count_label_by_tag[tag].set_text(str(found_count_by_tag[tag]))
        self.row.props['data-rest'] = str(len(tags) - len(shown_tags))
        self.tag_select.set_visibility(len(tags) > 1)
        self.row.set_visibility(bool(tags) and bool(found or self.picked))

    def render(self):
        """
        Add the row to the current container, tag_row.js of the page hides what does not fit.
        """
        with ui.element('div').classes('tag-row') as self.row:
            self.button_box = ui.element('div').classes('segments plain')
            self.button_box.props('role=group')
            self.button_box.props['aria-label'] = say('Filter by tags')
            self.tag_select = ui.select(
                [],
                multiple=True,
                on_change=self._take_picked,
            )
            self.tag_select.props('borderless', remove='outlined')
            self.tag_select.classes('tag-more')
            self.tag_select.props['display-value'] = ''
            PropertySheet.name_control(
                control=self.tag_select,
                title=say('Filter by tags'),
            )
