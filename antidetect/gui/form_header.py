from collections.abc import Callable

from nicegui import ui

from antidetect.ai.structures import AiTask
from antidetect.gui.language import say
from antidetect.gui.widgets import Buttons


class FormHeader:
    """
    Name of the task of a form with the way back, a saved task has its other actions there.
    """

    def __init__(
        self,
        on_back: Callable[[], object],
        on_share: Callable[[], object],
        on_script: Callable[[], object],
        on_delete: Callable[[], object],
    ):
        self.on_back: Callable[[], object] = on_back
        self.on_share: Callable[[], object] = on_share
        self.on_script: Callable[[], object] = on_script
        self.on_delete: Callable[[], object] = on_delete

    def render(self, task: AiTask, is_saved: bool):
        """
        Add the header to the current container.
        """
        with ui.element('div').classes('page-header'):
            back_button: ui.button = Buttons.icon(
                icon='chevron_left',
                label=say('Back'),
                on_click=self.on_back,
            )
            back_button.classes('back')
            title: str = task.title if is_saved else say('New task')
            ui.label(title).classes('page-title cut')
            ui.element('div').classes('space')
            if not is_saved:
                return

            with Buttons.icon(icon='more_vert', label=say('More actions')), ui.menu():
                ui.menu_item(say('Share…'), on_click=self.on_share)
                ui.menu_item(
                    say('Start from a script…'),
                    on_click=self.on_script,
                )
                ui.separator()
                delete_item: ui.menu_item = ui.menu_item(
                    say('Delete the task…'),
                    on_click=self.on_delete,
                )
                delete_item.classes('bad')
