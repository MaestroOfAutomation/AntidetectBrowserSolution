from functools import partial

from nicegui import ui
from nicegui.events import MultiUploadEventArguments

from antidetect.gui.computer_move import ComputerExportDialog, ComputerUpload
from antidetect.gui.constants import (
    CONFIG_FILE_SIZE_ERROR,
    CONFIG_WORDS,
    FILE_PICK_HANDLER,
    TRANSFER_FILE_SIZE_LIMIT,
)
from antidetect.gui.language import say
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Buttons, PropertySheet, Toast


class ConfigSection:
    """
    Export of everything for another computer and the import there.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state
        self.computer_upload: ComputerUpload = ComputerUpload(state)
        self.upload: ui.upload | None = None

    async def _show_export(self):
        """
        Ask what goes to another computer.
        """
        await ComputerExportDialog(self.state).show()

    async def _take_files(self, event: MultiUploadEventArguments):
        """
        Show what the chosen files have.
        """
        self.upload.reset()
        await self.computer_upload.take_files(event.files)

    def render(self):
        """
        Add the row to the current container.
        """
        self.upload = ui.upload(
            multiple=True,
            max_file_size=TRANSFER_FILE_SIZE_LIMIT,
            on_multi_upload=self._take_files,
            on_rejected=partial(Toast.error, say(CONFIG_FILE_SIZE_ERROR)),
            auto_upload=True,
        )
        self.upload.classes('hidden')
        self.upload.on('uploading', self.computer_upload.show_reading, args=[])
        self.upload.on('failed', self.computer_upload.hide_reading, args=[])
        with ui.element('div').classes('folded-row') as row:
            row.props['data-part'] = 'config'
            with (
                PropertySheet.add_row(say('Another computer')),
                ui.element('div').classes('sheet-line words-line'),
            ):
                ui.label(say(CONFIG_WORDS)).classes('words')
                Buttons.link(say('Export…'), on_click=self._show_export)
                Buttons.link(say('Import…')).on(
                    'click',
                    js_handler=FILE_PICK_HANDLER.replace('UPLOAD_ID', str(self.upload.id)),
                )
