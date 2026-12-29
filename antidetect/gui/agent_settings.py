from functools import partial
from pathlib import Path

from nicegui import ui
from nicegui.events import ValueChangeEventArguments

from antidetect.gui.constants import AGENT_FILES_TEXT, AGENT_NETWORK_TEXT
from antidetect.gui.language import say
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Buttons, FolderOpener, PropertySheet
from antidetect.store import Store


class AgentSettings:
    """
    What AI agents may do with the files and the network of this computer.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state
        self.store: Store = state.manager.store
        self.folders_input: ui.textarea | None = None

    def _save_folders(self, text: str | None):
        """
        Save the folders that exist, name the first of the others.
        """
        folders: list[str] = []
        missing: list[str] = []
        for line in filter(None, map(str.strip, (text or '').splitlines())):
            try:
                path: Path = Path(line).expanduser()
                is_folder: bool = path.is_absolute() and path.is_dir()

            except (OSError, RuntimeError):
                is_folder = False
            if is_folder:
                folders.append(str(path))
            else:
                missing.append(line)
        error: str | None = None
        if missing:
            error = say('There is no folder {folder}', folder=missing[0])
        self.folders_input.error = error
        self.store.update_settings({'agent_folders': folders})

    def _save_network(self, event: ValueChangeEventArguments):
        """
        Save whether agents open addresses of the network at home.
        """
        self.store.update_settings({'agents_open_network': event.value})

    def render(self):
        """
        Add the section to the current container.
        """
        files_path: Path = self.store.agent_files_path
        with ui.element('div').classes('settings-section'):
            PropertySheet.add_title(say('AI agents'))
            with PropertySheet.add_row(say('Files for sites')):
                with ui.element('div').classes('sheet-line'):
                    ui.label(str(files_path)).classes('mono path')
                    if self.state.is_local:
                        Buttons.link(
                            say('Open'),
                            on_click=partial(FolderOpener.open_folder, files_path),
                        )
                ui.label(say(AGENT_FILES_TEXT)).classes('hint')
            with PropertySheet.add_row(say('More folders')):
                self.folders_input = ui.textarea(
                    value='\n'.join(self.store.settings.agent_folders),
                    placeholder=say('One folder in a line'),
                )
                self.folders_input.props('autogrow rows=1').classes('mono')
                self.state.typed_saves.follow(
                    control=self.folders_input,
                    save=self._save_folders,
                )
                PropertySheet.name_control(self.folders_input, say('More folders'))
            network_switch: ui.switch = ui.switch(
                say('AI agents may open addresses of my network'),
                value=self.store.settings.agents_open_network,
                on_change=self._save_network,
            )
            network_switch.props('dense')
            ui.label(say(AGENT_NETWORK_TEXT)).classes('hint')
