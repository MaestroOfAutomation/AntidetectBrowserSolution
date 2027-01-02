from collections.abc import Iterator
from contextlib import contextmanager

from nicegui import ui

from antidetect.gui.language import say
from antidetect.gui.structures import SettingText
from antidetect.gui.widgets import Buttons, PropertySheet


class FoldedRow:
    """
    Row that says what is chosen now, its fields open under it.
    """

    def __init__(self):
        self.is_open: bool = False
        self.words_label: ui.label | None = None
        self.hint_label: ui.label | None = None
        self.button: ui.button | None = None
        self.fields_box: ui.element | None = None

    def show(self, setting: SettingText):
        """
        Show what is chosen now.
        """
        self.words_label.set_text(setting.text)
        self.words_label.classes(replace=f'words {setting.tone}'.strip())
        self.hint_label.set_text(setting.note)

    def _show_fields(self):
        """
        Show or hide the fields.
        """
        self.fields_box.set_visibility(self.is_open)
        self.button.set_text(say('Done') if self.is_open else say('Change'))
        self.button.props['aria-expanded'] = str(self.is_open).lower()

    def open_fields(self):
        """
        Show the fields.
        """
        self.is_open = True
        self._show_fields()

    def _toggle(self):
        """
        Open the closed fields or close the open ones.
        """
        self.is_open = not self.is_open
        self._show_fields()

    @contextmanager
    def add(self, title: str, part: str) -> Iterator[None]:
        """
        Add the row, links find it by `part`, and open its place for the fields.
        """
        with ui.element('div').classes('folded-row') as row:
            row.props['data-part'] = part
            with PropertySheet.add_row(title):
                with ui.element('div').classes('sheet-line words-line'):
                    self.words_label = ui.label().classes('words')
                    self.button = Buttons.link(say('Change'), on_click=self._toggle)
                    self.button.props['aria-label'] = title
                self.hint_label = ui.label().classes('hint')
            with ui.element('div').classes('sheet folded-fields') as self.fields_box:
                yield
        self._show_fields()
