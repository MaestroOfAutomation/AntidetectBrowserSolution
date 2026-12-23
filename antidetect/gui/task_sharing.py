import re
from collections.abc import Callable
from functools import partial

from nicegui import ui
from nicegui.events import UploadEventArguments, ValueChangeEventArguments

from antidetect.ai.config_files import ConfigFormatError
from antidetect.ai.service import AiService
from antidetect.ai.shared_tasks import TaskSharing
from antidetect.ai.structures import AiTask, SharedTask
from antidetect.ai.value_lists import ValueListError
from antidetect.gui.constants import (
    FILE_PICK_HANDLER,
    SHARE_CODE_LIMIT,
    SHARE_EXPERIENCE_HINT,
    SHARE_LONG_CODE_TEXT,
    SHARE_PREVIEW_TEXT,
    SHARE_TEXT,
    SHARE_VALUES_TITLE,
    SHARE_VALUES_WARNING,
    SHARED_TASK_PLACEHOLDER,
    SHARED_TASK_SIZE_ERROR,
    SHARED_TASK_SIZE_LIMIT,
    SHARED_TASK_WARNING,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.widgets import Buttons, FileDrop, PropertySheet


class ShareDialog:
    """
    Choice of what goes to another person with a task.
    """

    def __init__(self, service: AiService, task: AiTask):
        self.sharing: TaskSharing = TaskSharing(service)
        self.task: AiTask = task
        self.has_experience: bool = True
        self.has_values: bool = False
        self.shared: SharedTask | None = None
        self.dialog: ui.dialog | None = None
        self.preview_label: ui.label | None = None
        self.missing_label: ui.label | None = None
        self.values_warning: ui.label | None = None
        self.length_warning: ui.label | None = None
        self.copy_button: ui.button | None = None

    def _generate_file_name(self) -> str:
        """
        Generate the name of the file: 'Sofas in Berlin' -> 'sofas-in-berlin-automation.json'.
        """
        name: str = re.sub(r'[^\w.-]+', '-', self.task.name.lower())

        return f'{name[:60].strip("-.") or "my"}-automation.json'

    def _show(self):
        """
        Show the text that goes to the other person.
        """
        self.shared = self.sharing.share(
            task=self.task,
            has_experience=self.has_experience,
            has_values=self.has_values,
        )
        self.preview_label.set_text(self.sharing.describe(self.shared))
        missing: str = ', '.join(self.sharing.list_missing(self.shared))
        self.missing_label.set_text(f'They choose: {missing}.')
        self.missing_label.set_visibility(bool(missing))
        self.values_warning.set_visibility(self.has_values)
        code: str = self.sharing.generate_code(self.shared)
        length_text: str = SHARE_LONG_CODE_TEXT.format(count=len(code))
        self.length_warning.set_text(length_text)
        self.length_warning.set_visibility(len(code) > SHARE_CODE_LIMIT)
        self.copy_button.props['data-copy'] = code
        self.copy_button.update()

    def _change(self, field_name: str, event: ValueChangeEventArguments):
        """
        Take a part into the automation or leave it out.
        """
        setattr(self, field_name, event.value)
        self._show()

    def _download(self):
        """
        Give the file to the browser of the user.
        """
        ui.download.content(
            self.sharing.generate_file(self.shared),
            filename=self._generate_file_name(),
            media_type='application/json',
        )

    def _add_switches(self):
        """
        Add the switches for the experience and for the values.
        """
        experience_switch: ui.switch = ui.switch('With its experience', value=True)
        experience_switch.on_value_change(partial(self._change, 'has_experience')).props('dense')
        ui.label(SHARE_EXPERIENCE_HINT).classes('hint')
        list_names: list[str] = self.sharing.list_list_names(self.task)
        names: str = Formatter.names(list_names) if list_names else 'the typed ones'
        values_title: str = SHARE_VALUES_TITLE.format(names=names)
        values_switch: ui.switch = ui.switch(values_title)
        values_switch.on_value_change(partial(self._change, 'has_values')).props('dense')
        values_switch.set_visibility(self.sharing.has_values(self.task))
        self.values_warning = ui.label(SHARE_VALUES_WARNING).classes('hint warn')

    def show(self):
        """
        Open the choice in a dialog.
        """
        with ui.dialog() as self.dialog, ui.card().props('flat').classes('dialog wide'):
            ui.label('Share automation').classes('dialog-title')
            ui.label(SHARE_TEXT)
            with ui.element('div').classes('sheet'):
                self._add_switches()
            ui.label(SHARE_PREVIEW_TEXT)
            self.preview_label = ui.label().classes('shared-text')
            self.missing_label = ui.label().classes('hint path')
            self.length_warning = ui.label().classes('hint warn')
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet('Close', on_click=self.dialog.close)
                Buttons.default('Download', on_click=self._download)
                self.copy_button = Buttons.primary('Copy', on_click=None)
                self.copy_button.props['data-copy-note'] = 'Copied: paste it to the other person'
        self._show()
        self.dialog.on('hide', self.dialog.delete)
        self.dialog.open()


class ShareImportDialog:
    """
    Field for the automation of another person, then what it does.
    """

    def __init__(
        self,
        service: AiService,
        on_import: Callable[[AiTask], object],
    ):
        self.sharing: TaskSharing = TaskSharing(service)
        self.on_import: Callable[[AiTask], object] = on_import
        self.dialog: ui.dialog | None = None
        self.card: ui.card | None = None
        self.upload: ui.upload | None = None
        self.area: ui.textarea | None = None

    def _import(self, shared: SharedTask):
        """
        Add the task and open its form.
        """
        try:
            task: AiTask = self.sharing.take(shared)

        except ValueListError as error:
            self._show_field(f'Not imported: {error}')
            return

        self.dialog.close()
        self.on_import(task)

    def _show_shared(self, shared: SharedTask):
        """
        Show what the AI will be told and what is left to choose.
        """
        missing: str = ', '.join(self.sharing.list_missing(shared))
        self.card.clear()
        with self.card:
            ui.label('Import this automation?').classes('dialog-title')
            ui.label(self.sharing.describe(shared)).classes('shared-text')
            if missing:
                ui.label(f'You choose then: {missing}.').classes('path')
            ui.label(SHARED_TASK_WARNING).classes('hint')
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet('Cancel', on_click=self.dialog.close)
                Buttons.primary('Import', on_click=partial(self._import, shared))

    def _take_text(self, text: str):
        """
        Show a pasted automation, or what is wrong with it.
        """
        try:
            shared: SharedTask = self.sharing.parse(text)

        except ConfigFormatError as error:
            self.area.error = str(error)
            return

        self._show_shared(shared)

    def _take_typed(self, event: ValueChangeEventArguments):
        """
        Read the text of the field.
        """
        self.area.error = None
        if (event.value or '').strip():
            self._take_text(event.value)

    async def _take_file(self, event: UploadEventArguments):
        """
        Read a chosen or dropped file.
        """
        content: bytes = await event.file.read()
        self.upload.reset()
        self._show_field()
        self._take_text(content.decode('utf-8-sig', errors='replace'))

    def _show_field(self, problem: str = ''):
        """
        Show the empty field.
        """
        self.card.clear()
        with self.card:
            ui.label('Import automation').classes('dialog-title')
            self.area = ui.textarea(placeholder=SHARED_TASK_PLACEHOLDER)
            # Workaround: NiceGUI validates a field after each change and clears its error.
            self.area.without_auto_validation()
            self.area.props('rows=6 autofocus debounce=200').classes('mono w-full')
            PropertySheet.name_control(control=self.area, title='Automation')
            self.area.on_value_change(self._take_typed)
            self.area.error = problem or None
            with ui.element('div').classes('dialog-buttons'):
                Buttons.default('Choose a file…').on(
                    'click',
                    js_handler=FILE_PICK_HANDLER.replace('UPLOAD_ID', str(self.upload.id)),
                )
                ui.element('div').classes('space')
                Buttons.quiet('Close', on_click=self.dialog.close)

    def show(self):
        """
        Open the field in a dialog.
        """
        with ui.dialog() as self.dialog:
            self.card = ui.card().props('flat').classes('dialog wide')
            self.upload = ui.upload(
                max_file_size=SHARED_TASK_SIZE_LIMIT,
                on_upload=self._take_file,
                on_rejected=lambda: self._show_field(SHARED_TASK_SIZE_ERROR),
                auto_upload=True,
            )
            self.upload.classes('hidden')
        FileDrop.attach(
            dialog=self.dialog,
            upload=self.upload,
            on_folder=lambda: self._show_field('This is a folder: choose the file in it.'),
        )
        self._show_field()
        self.dialog.on('hide', self.dialog.delete)
        self.dialog.open()
