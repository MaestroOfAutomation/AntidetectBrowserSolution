from collections.abc import Callable

from nicegui import ui

from antidetect.ai.structures import AiTask
from antidetect.gui.language import say
from antidetect.gui.structures import FormActions
from antidetect.gui.widgets import Buttons


class FormHeader:
    """
    Name of the task of a form with the way back, its state and its other actions.
    """

    def __init__(self, actions: FormActions):
        self.actions: FormActions = actions
        self.title_label: ui.label | None = None
        self.saved_items: list[ui.element] = []
        self.notes_item: ui.menu_item | None = None

    def show(self, task: AiTask, is_saved: bool):
        """
        Show the name of a task, a new one without a text has no actions of its own yet.
        """
        self.title_label.set_text(task.title if is_saved else say('New task'))
        for item in self.saved_items:
            item.set_visibility(is_saved)
        self.notes_item.set_visibility(is_saved and bool(task.notes))

    def render(self, add_status: Callable[[], object]):
        """
        Add the header to the current container.
        """
        with ui.element('div').classes('page-header'):
            back_button: ui.button = Buttons.icon(
                icon='chevron_left',
                label=say('Back'),
                on_click=self.actions.go_back,
            )
            back_button.classes('back')
            self.title_label = ui.label().classes('page-title cut')
            add_status()
            ui.element('div').classes('space')
            with Buttons.icon(icon='more_vert', label=say('More actions')), ui.menu():
                self.notes_item = ui.menu_item(
                    say('What the AI remembers…'),
                    on_click=self.actions.show_notes,
                )
                share_item: ui.menu_item = ui.menu_item(
                    say('Share…'),
                    on_click=self.actions.share,
                )
                script_item: ui.menu_item = ui.menu_item(
                    say('Start from a script…'),
                    on_click=self.actions.show_script,
                )
                ui.menu_item(
                    say('Import automation…'),
                    on_click=self.actions.open_import,
                )
                separator: ui.separator = ui.separator()
                delete_item: ui.menu_item = ui.menu_item(
                    say('Delete the task…'),
                    on_click=self.actions.delete_task,
                )
                delete_item.classes('bad')
        self.saved_items = [share_item, script_item, separator, delete_item]
