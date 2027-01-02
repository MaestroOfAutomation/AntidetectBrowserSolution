from collections.abc import Awaitable, Callable
from functools import partial

from nicegui import ui

from antidetect.ai.service import AiService
from antidetect.ai.structures import AiTask
from antidetect.ai.value_lists import ValueListError, ValueLists
from antidetect.constants import TRASH_DAYS
from antidetect.gui.constants import (
    LIST_FILE_HINT,
    LIST_PLACEHOLDER,
    LIST_ROW_PREFIX,
    LIST_TEXT,
    SHOWN_LINE_COUNT,
    TRASH_KEEPS_TEXT,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Buttons, ConfirmDialog, FolderOpener, PropertySheet, Toast


class ValueListsView:
    """
    Text files with emails and other values that runs take line by line.
    """

    def __init__(
        self,
        state: GuiState,
        on_restore: Callable[[list[str]], Awaitable[None]],
        on_open_task: Callable[[str], object],
    ):
        self.state: GuiState = state
        self.on_restore: Callable[[list[str]], Awaitable[None]] = on_restore
        self.on_open_task: Callable[[str], object] = on_open_task
        self.service: AiService = state.ai
        self.lists: ValueLists = state.ai.lists
        self.list_name: str | None = None
        self.shown_state: tuple[object, ...] = ()
        self.names_box: ui.element | None = None
        self.view_box: ui.element | None = None
        self.takers_box: ui.element | None = None
        self.lines_box: ui.element | None = None
        self.count_label: ui.label | None = None

    def _add_lines(self, text_input: ui.textarea):
        """
        Add the pasted lines to the list, a line that is there already is left out.
        """
        pasted_text: str = text_input.value or ''
        try:
            count: int = self.lists.add(
                list_name=self.list_name,
                text=pasted_text,
            )

        except ValueListError as error:
            Toast.error(str(error))
            return

        self.service.mark_changed()
        text_input.set_value('')
        pasted_count: int = sum(bool(line.strip()) for line in pasted_text.splitlines())
        text: str = say('{count} added.', count=count)
        if pasted_count > count:
            text = say(
                '{count} added, {repeat_count} repeated.',
                count=count,
                repeat_count=pasted_count - count,
            )
        Toast.show(text)
        self.refresh()

    def _put_line_back(self, list_name: str, line: str, place: int):
        """
        Return a deleted line to where it stood.
        """
        self.lists.put_back(list_name=list_name, line=line, place=place)
        self.service.mark_changed()
        self.refresh()

    def _delete_line(self, line: str):
        """
        Delete a line of the list, a notice can bring it back.
        """
        lines: list[str] = self.lists.read(self.list_name)
        if line not in lines:
            self.refresh()
            return

        self.lists.save(
            list_name=self.list_name,
            lines=[other for other in lines if other != line],
        )
        self.service.mark_changed()
        self.refresh()
        # Trap: NiceGUI shows no notice from a button that is gone, 'refresh' removes its line.
        with self.view_box:
            Toast.show_undo(
                text=say(
                    'The line {line} is deleted.',
                    line=Formatter.cut(text=line, limit=40),
                ),
                on_undo=partial(
                    self._put_line_back,
                    list_name=self.list_name,
                    line=line,
                    place=lines.index(line),
                ),
            )

    async def _restore(self, trash_id: str, list_name: str):
        """
        Take a list out of the trash and show it again.
        """
        await self.on_restore([f'{LIST_ROW_PREFIX}{trash_id}'])
        self.open_list(self.lists.find_name(list_name))

    def _delete(self, list_name: str):
        """
        Move a list into the trash.
        """
        try:
            trash_id: str = self.service.list_trash.put(list_name)

        except OSError as error:
            Toast.error(Formatter.save_error(error))
            return

        self.service.mark_changed()
        self.open_list(None)
        # Trap: NiceGUI shows no notice from a button that is gone, 'open_list' removes it.
        with self.view_box:
            Toast.show_undo(
                text=say('{name} is in the trash.', name=list_name),
                on_undo=partial(
                    self._restore,
                    trash_id=trash_id,
                    list_name=list_name,
                ),
            )

    def _ask_delete(self):
        """
        Ask before a list goes.
        """
        ConfirmDialog.show(
            title=say('Delete the list {name}?', name=self.list_name),
            text=Formatter.sentences([
                say(
                    '{count} lines go with it.',
                    count=len(self.lists.read(self.list_name)),
                ),
                say(TRASH_KEEPS_TEXT, days=TRASH_DAYS),
            ]),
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

    def _is_short(self, list_name: str) -> bool:
        """
        Check if the next start of a task needs more lines than a list has.
        """
        return any(
            len(task.row_ids) > self.service.count_usable_lines(
                task=task,
                list_name=list_name,
            )
            for task in self.service.list_takers(list_name)
        )

    def _show_takers(self, takers: list[AiTask]):
        """
        Show which tasks take the lines and how many each start needs.
        """
        self.takers_box.clear()
        with self.takers_box:
            for task in takers:
                usable_count: int = self.service.count_usable_lines(
                    task=task,
                    list_name=self.list_name,
                )
                count: int = len(task.row_ids)
                Buttons.link(
                    Formatter.cut(text=task.title, limit=60),
                    on_click=partial(self.on_open_task, task.task_id),
                )
                ui.label(
                    say('takes {count} lines for each start', count=count),
                ).classes('hint bad' if usable_count < count else 'hint')

    def _show_names(
        self,
        count_by_name: dict[str, int],
        short_names: list[str],
    ):
        """
        Show the lists with the number of their lines, red when a task needs more.
        """
        self.names_box.set_visibility(bool(count_by_name))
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
                    count_label.classes('hint bad' if list_name in short_names else 'hint')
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
        short_names: list[str] = list(filter(self._is_short, count_by_name))
        takers: list[AiTask] = (
            self.service.list_takers(self.list_name)
            if self.list_name
            else []
        )
        state: tuple[object, ...] = (
            self.list_name,
            count_by_name,
            short_names,
            [(task.task_id, task.title, len(task.row_ids)) for task in takers],
            lines,
            problem,
        )
        if state == self.shown_state:
            return

        self.shown_state = state
        self._show_names(count_by_name=count_by_name, short_names=short_names)
        if self.list_name:
            self._show_lines(lines=lines, problem=problem)
            self._show_takers(takers)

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
                self.takers_box = ui.element('div').classes('list-takers')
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
