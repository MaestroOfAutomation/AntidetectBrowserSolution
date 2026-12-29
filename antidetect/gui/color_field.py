from functools import partial

from nicegui import ui

from antidetect.constants import PROFILE_COLORS
from antidetect.gui.constants import PROFILE_COLOR_TITLE_BY_NAME
from antidetect.gui.language import say
from antidetect.gui.structures import ProfileForm
from antidetect.profile_color import ProfileColors
from antidetect.structures import Profile


class ColorField:
    """
    Colors of a profile in a row, the chosen one has a ring.
    """

    def __init__(self, form: ProfileForm, profile: Profile):
        self.form: ProfileForm = form
        self.saved_name: str = ProfileColors().determine_name(profile)
        self.button_by_name: dict[str, ui.element] = {}
        self.shown_name: str = ''

    def refresh(self):
        """
        Show which color the form has.
        """
        name: str = self.form.color or self.saved_name
        if name == self.shown_name:
            return

        self.shown_name = name
        for button_name, button in self.button_by_name.items():
            is_chosen: bool = button_name == name
            button.classes(add='chosen' if is_chosen else '', remove='' if is_chosen else 'chosen')
            button.props(f'aria-checked={str(is_chosen).lower()}')

    def _choose(self, name: str):
        """
        Give the profile a color.
        """
        self.form.color = name
        self.refresh()

    def render(self):
        """
        Add the colors with their names in the tooltips.
        """
        with ui.element('div').classes('swatches').props('role=radiogroup'):
            for name, title in PROFILE_COLOR_TITLE_BY_NAME.items():
                button: ui.element = ui.element('button').classes('swatch')
                button.props('type=button role=radio')
                button.props['title'] = say(title)
                button.props['aria-label'] = say(title)
                button.style(f'--profile-color: {PROFILE_COLORS.get(name, "transparent")}')
                button.on('click', partial(self._choose, name))
                self.button_by_name[name] = button
        self.refresh()
