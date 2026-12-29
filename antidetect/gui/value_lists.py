from functools import partial

from nicegui import ui

from antidetect.ai.service import AiService
from antidetect.ai.value_lists import ValueListError, ValueLists
from antidetect.gui.constants import LIST_FILE_HINT, LIST_PLACEHOLDER, LIST_TEXT, SHOWN_LINE_COUNT
from antidetect.gui.language import say, say_finished
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Buttons, ConfirmDialog, FolderOpener, PropertySheet, Toast


class ValueListsView:
    """
    Text files with emails and other values that runs take line by line.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state
        self.service: AiService = state.ai
        self.lists: ValueLists = state.ai.lists
        self.list_name: str | None = None
        self.shown_state: tuple[object, ...] = ()
        self.names_box: ui.element | None = None
        self.view_box: ui.element | None = None
        self.lines_box: ui.element | None = None
        self.count_label: ui.label | None = None

    def _add_lines(self, text_input: ui.textarea):
        """
        Add the pasted lines to the list, a line that is there already is left out.
        """
        lines: list[str] = self.lists.read(self.list_name)
        pasted: list[str] = [
            line.strip()
            for line in (text_input.value or '').splitlines()
            if line.strip()
        ]
        known_lines: set[str] = set(lines)
        fresh: list[str] = [
            line
            for line in dict.fromkeys(pasted)
            if line not in known_lines
        ]
        try:
            self.lists.save(list_name=self.list_name, lines=[*lines, *fresh])

        except ValueListError as error:
            Toast.error(str(error))
            return

        self.service.mark_changed()
        text_input.set_value('')
        text: str = say('{count} added.', count=len(fresh))
        if len(pasted) > len(fresh):
            text = say(
                '{count} added, {repeat_count} repeated.',
                count=len(fresh),
                repeat_count=len(pasted) - len(fresh),
            )
        Toast.show(text)
        self.refresh()

    def _delete_line(self, line: str):
        """
        Delete a line of the list.
        """
        lines: list[str] = self.lists.read(self.list_name)
        self.lists.save(
            list_name=self.list_name,
            lines=[other for other in lines if other != line],
        )
        self.service.mark_changed()
        self.refresh()

    def _delete(self, list_name: str):
        """
        Delete a list.
        """
        self.lists.delete(list_name)
        self.service.mark_changed()
        self.open_list(None)

    def _ask_delete(self):
        """
        Ask before a list goes.
        """
        ConfirmDialog.show(
            title=say('Delete the list {name}?', name=self.list_name),
            text=say(
                '{count} lines go with it.',
                count=len(self.lists.read(self.list_name)),
            ),
            button_title=say('Delete'),
            on_confirm=partial(self._delete, self.list_name),
        )

    def _create(self, name_input: ui.input, dialog: ui.dialog):
        """
        Create an empty list.
        """
        list_name: str = (name_input.value or '').strip()
        found_name: str | None = self.lists.find_name(list_name)
        try:
            if not found_name:
                self.lists.save(list_name=list_name, lines=[])

        except ValueListError as error:
            Toast.error(str(error))
            return

        dialog.close()
        self.service.mark_changed()
        self.open_list(found_name or list_name)

    def show_new(self):
        """
        Ask for the name of a new list.
        """
        with ui.dialog() as dialog, ui.card().props('flat').classes('dialog'):
            ui.label(say('New list')).classes('dialog-title')
            name_input: ui.input = ui.input(placeholder='emails')
            name_input.props('outlined dense autofocus').classes('w-full')
            PropertySheet.name_control(name_input, say('Name of the list'))
            create: partial = partial(self._create, name_input=name_input, dialog=dialog)
            name_input.on('keydown.enter', lambda: create())
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Cancel'), on_click=dialog.close)
                Buttons.primary(say('Create'), on_click=create)
        dialog.on('hide', dialog.delete)
        dialog.open()

    def _show_names(self, count_by_name: dict[str, int]):
        """
        Show the lists with the number of their lines.
        """
        self.names_box.clear()
        with self.names_box:
            for list_name, count in count_by_name.items():
                item: ui.element = ui.element('button').classes('task-item')
                item.on('click', partial(self.open_list, list_name))
                if list_name == self.list_name:
                    item.classes('active')
                with item:
                    ui.label(list_name).classes('cut')
                    count_label: ui.label = ui.label(say('{count} lines', count=count))
                    count_label.classes('hint' if count else 'hint bad')
            if count_by_name:
                Buttons.quiet(say('New list…'), on_click=self.show_new, icon='add')

    def _show_lines(self, lines: list[str], problem: str | None):
        """
        Show the lines in the order in which runs take them, or why there are none.
        """
        self.count_label.set_text(
            say_finished(problem or '')
            or say('{count} left, the top one goes first', count=len(lines)),
        )
        self.count_label.classes(replace='hint bad' if problem else 'hint')
        self.lines_box.clear()
        with self.lines_box:
            for line in lines[:SHOWN_LINE_COUNT]:
                with ui.element('div').classes('list-line'):
                    ui.label(line).classes('mono cut')
                    Buttons.icon(
                        icon='close',
                        label=say('Delete {line}', line=line),
                        on_click=partial(self._delete_line, line),
                    )
            if len(lines) > SHOWN_LINE_COUNT:
                ui.label(
                    say('and {count} more', count=len(lines) - SHOWN_LINE_COUNT),
                ).classes('hint')

    def refresh(self):
        """
        Show the lists again when a run or another program has changed them.
        """
        count_by_name: dict[str, int] = {
            list_name: len(self.lists.read(list_name))
            for list_name in self.lists.list_names()
        }
        if self.list_name and not self.lists.find_name(self.list_name):
            self.open_list(None)
            return

        lines: list[str] = []
        problem: str | None = None
        if self.list_name:
            lines = self.lists.read(self.list_name)
            problem = self.lists.find_problem(self.list_name)
        state: tuple[object, ...] = (
            self.list_name,
            count_by_name,
            lines,
            problem,
        )
        if state == self.shown_state:
            return

        self.shown_state = state
        self._show_names(count_by_name)
        if self.list_name:
            self._show_lines(lines=lines, problem=problem)

    def open_list(self, list_name: str | None):
        """
        Show the lines of a list, or what lists are for.
        """
        self.list_name = list_name
        self.shown_state = ()
        self.view_box.clear()
        with self.view_box, ui.element('div').classes('task-form'):
            if not list_name:
                ui.label(say(LIST_TEXT))
                with ui.element('div').classes('sheet-line'):
                    Buttons.primary(say('New list…'), on_click=self.show_new, icon='add')
                    self._add_folder_button()
                if self.state.is_local:
                    ui.label(say(LIST_FILE_HINT)).classes('hint')
            else:
                with ui.element('div').classes('sheet-line'):
                    PropertySheet.add_title(list_name)
                    ui.element('div').classes('space')
                    self._add_folder_button()
                    Buttons.icon(
                        icon='delete',
                        label=say('Delete the list'),
                        on_click=self._ask_delete,
                    )
                text_input: ui.textarea = ui.textarea(
                    placeholder=say(LIST_PLACEHOLDER),
                )
                text_input.props('outlined dense input-style="min-height: 72px; max-height: 200px"')
                text_input.classes('w-full mono')
                PropertySheet.name_control(text_input, say('Lines to add'))
                with ui.element('div').classes('sheet-line'):
                    Buttons.primary(
                        say('Add'),
                        on_click=partial(self._add_lines, text_input),
                    )
                    self.count_label = ui.label().classes('hint')
                self.lines_box = ui.element('div').classes('list-lines')
        self.refresh()

    def _add_folder_button(self):
        """
        Add the button that shows the files of the lists on this computer.
        """
        if self.state.is_local:
            Buttons.default(
                say('Open the folder'),
                on_click=partial(FolderOpener.open_folder, self.lists.folder),
            )

    def render(self):
        """
        Add the lists to the current container.
        """
        self.names_box = ui.element('div').classes('task-list')
        self.view_box = ui.element('div').classes('task-view')
        self.open_list(None)
