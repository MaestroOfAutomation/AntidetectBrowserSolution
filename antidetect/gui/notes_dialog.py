from functools import partial

from nicegui import ui

from antidetect.ai.structures import AiTask
from antidetect.gui.constants import TASK_NOTES_TEXT
from antidetect.gui.language import say
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Buttons, PropertySheet


class NotesDialog:
    """
    Notes of the earlier runs of a task, the person can correct them.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state

    def _save(self, task_id: str, text: str | None):
        """
        Save the notes that the person has changed.
        """
        # Trap: another tab can delete the task before the pause after the last letter ends, then
        # 'task_by_id' has no such task.
        if task_id in self.state.ai.task_by_id:
            self.state.ai.correct_notes(task_id=task_id, text=text or '')

    def show(self, task: AiTask):
        """
        Show the notes of a task in a field that saves itself.
        """
        with ui.dialog() as dialog, ui.card().props('flat').classes('dialog'):
            ui.label(say('Experience of this task')).classes('dialog-title')
            ui.label(say(TASK_NOTES_TEXT)).classes('hint')
            notes_input: ui.textarea = ui.textarea(value=task.notes)
            notes_input.props('outlined dense autogrow').classes('w-full')
            PropertySheet.name_control(notes_input, say('Experience of this task'))
            self.state.typed_saves.follow(
                control=notes_input,
                save=partial(self._save, task.task_id),
            )
            with ui.element('div').classes('dialog-buttons'):
                Buttons.primary(say('Done'), on_click=dialog.close)
        dialog.on('hide', dialog.delete)
        dialog.open()
