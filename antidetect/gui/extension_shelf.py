from collections.abc import Awaitable, Callable
from functools import partial

from nicegui import ui

from antidetect.extensions import ExtensionCatalog
from antidetect.gui.constants import EXTENSION_SHELF
from antidetect.gui.language import say
from antidetect.gui.structures import ShelfEntry
from antidetect.gui.widgets import Buttons


class ExtensionShelf:
    """
    Known extensions of the Chrome Web Store that the app does not have yet.
    """

    def __init__(
        self,
        catalog: ExtensionCatalog,
        on_pick: Callable[[str], Awaitable[None]],
    ):
        self.catalog: ExtensionCatalog = catalog
        self.on_pick: Callable[[str], Awaitable[None]] = on_pick

    def _add_card(self, entry: ShelfEntry):
        """
        Add an extension with what it does.
        """
        with ui.element('div').classes('shelf-card'):
            ui.icon(entry.icon).classes('extension-icon')
            with ui.element('div').classes('library-text'):
                ui.label(entry.title).classes('library-title')
                ui.label(say(entry.text)).classes('hint')
            add_button: ui.button = Buttons.default(
                say('Add'),
                on_click=partial(self.on_pick, entry.extension_id),
            )
            add_button.props['aria-label'] = say('Add {name}', name=entry.title)

    def render(self):
        """
        Add the cards to the current container, nothing when the app has them all.
        """
        known_ids: set[str] = {
            extension.extension_id
            for extension in self.catalog.list_extensions()
        }
        entries: list[ShelfEntry] = [
            entry
            for entry in EXTENSION_SHELF
            if entry.extension_id not in known_ids
        ]
        if not entries:
            return

        title_label: ui.label = ui.label(say('From the Chrome Web Store'))
        title_label.classes('section-title library-shelf-title')
        with ui.element('div').classes('shelf'):
            for entry in entries:
                self._add_card(entry)
