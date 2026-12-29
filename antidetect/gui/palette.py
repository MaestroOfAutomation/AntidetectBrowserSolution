import inspect
from collections.abc import Callable
from functools import partial

from nicegui import ui
from nicegui.events import ValueChangeEventArguments

from antidetect.gui.language import say
from antidetect.gui.palette_search import CommandSearch, RecentCommands
from antidetect.gui.structures import Command


class CommandPalette:
    """
    Line that finds a profile, a page or an action and runs it from the keyboard.
    """

    def __init__(
        self,
        recent: RecentCommands,
        list_commands: Callable[[], list[Command]],
    ):
        self.recent: RecentCommands = recent
        self.list_commands: Callable[[], list[Command]] = list_commands
        self.search: CommandSearch = CommandSearch(commands=[], recent_keys=[])
        self.query: str = ''
        self.found: list[Command] = []
        self.rows: list[ui.element] = []
        self.chosen_index: int = 0
        self.row_limit: int = 8
        self.recent_limit: int = 5
        self.place: ui.element | None = None
        self.dialog: ui.dialog | None = None
        self.list_box: ui.element | None = None

    def _mark_chosen(self, index: int):
        """
        Mark the row that Enter runs.
        """
        if not self.rows:
            return

        self.rows[self.chosen_index].classes(remove='chosen').props('aria-selected=false')
        self.chosen_index = index % len(self.rows)
        self.rows[self.chosen_index].classes(add='chosen').props('aria-selected=true')

    def _choose_action(self, command: Command) -> Callable[[], object] | None:
        """
        Return what a command does, a question while the query does not name its profile.
        """
        name_words: set[str] = set(command.name.casefold().split())
        is_named: bool = bool(name_words) and name_words.issubset(
            self.query.casefold().split(),
        )

        return command.run if is_named or not command.ask else command.ask

    async def _run(self, command: Command):
        """
        Close the palette and run a command.
        """
        action: Callable[[], object] | None = self._choose_action(command)
        if action == command.run:
            self.recent.add(command.key)
        self.dialog.close()
        if not action:
            return

        # Trap: a dialog of a handler belongs to its row and goes with it: 'ui.dialog().delete()'.
        with self.place:
            answer: object = action()
            if inspect.isawaitable(answer):
                await answer

    async def _run_chosen(self):
        """
        Run the marked row, the page itself clicks one with a text for the clipboard.
        """
        if not self.found:
            return

        command: Command = self.found[self.chosen_index]
        if not command.copied_path and not command.code_login_id:
            await self._run(command)

    def _add_row(self, command: Command):
        """
        Add a command to the list.
        """
        row: ui.element = ui.element('div').classes('palette-row').props('role=option')
        if command.copied_text:
            row.props['data-copy'] = command.copied_text
            row.props['data-copy-note'] = command.copied_note
        if command.copied_path:
            row.props['data-copy'] = command.copied_path
            row.props['data-copy-origin'] = 'ws'
            row.props['data-copy-note'] = say('CDP address copied')
        if command.code_login_id:
            row.props['data-code-login'] = command.code_login_id
        row.on('click', partial(self._run, command))
        with row:
            ui.icon(command.icon)
            if command.color:
                mark: ui.element = ui.element('span').classes('profile-color')
                mark.style(f'--profile-color: {command.color}')
            ui.label(command.title).classes('cut')
            if command.hint:
                ui.label(command.hint).classes('hint')
        self.rows.append(row)

    def _list_help(self) -> list[Command]:
        """
        Return what helps a person when nothing fits the query.
        """
        return [
            command
            for command in self.search.commands
            if command.key == 'help'
        ]

    def _show_found(self, query: str):
        """
        Show the commands that fit a query, without one the last and the usual ones.
        """
        self.query = query
        recent: list[Command] = []
        lost_text: str = ''
        if query.strip():
            self.found = self.search.find(query)[:self.row_limit]
            if not self.found:
                lost_text = self.search.find_note(query)
            if not self.found and not lost_text:
                lost_text = say('Nothing found')
                self.found = self._list_help()
        else:
            recent = self.search.list_recent()[:self.recent_limit]
            usual: list[Command] = [
                command
                for command in self.search.commands
                if command not in recent
            ]
            self.found = [*recent, *usual][:self.row_limit]
        self.rows = []
        self.chosen_index = 0
        self.list_box.clear()
        with self.list_box:
            if recent:
                ui.label(say('Recent')).classes('hint palette-title')
            if lost_text:
                ui.label(lost_text).classes('hint palette-title')
            for index, command in enumerate(self.found):
                if recent and index == len(recent):
                    ui.label(say('Actions')).classes('hint palette-title')
                self._add_row(command)
        self._mark_chosen(0)

    def _search(self, event: ValueChangeEventArguments):
        """
        Search while a person types.
        """
        self._show_found(event.value or '')

    def _add_field(self):
        """
        Add the field with the keys of the list.
        """
        query_input: ui.input = ui.input(
            placeholder=say('Find or do: start Shop DE, new profile, dark theme'),
            on_change=self._search,
        )
        query_input.props('autofocus borderless').classes('palette-field')
        query_input.props['aria-label'] = say('Find a profile, a page or an action')
        query_input.add_slot('prepend', '<q-icon name="sym_o_search"></q-icon>')
        query_input.on(
            'keydown.down.prevent',
            lambda: self._mark_chosen(self.chosen_index + 1),
        )
        query_input.on(
            'keydown.up.prevent',
            lambda: self._mark_chosen(self.chosen_index - 1),
        )
        query_input.on('keydown.enter.prevent', self._run_chosen)

    def toggle(self):
        """
        Open the palette, or close it when it is open.
        """
        if self.dialog and not self.dialog.is_deleted and self.dialog.value:
            self.dialog.close()
            return

        self.search = CommandSearch(
            commands=self.list_commands(),
            recent_keys=self.recent.keys,
        )
        with self.place:
            self.dialog = ui.dialog().props('position=top')
        self.dialog.on('hide', self.dialog.delete)
        with self.dialog, ui.card().props('flat').classes('dialog palette'):
            self._add_field()
            self.list_box = ui.element('div').classes('palette-list').props('role=listbox')
            ui.label(say('Arrows choose, Enter runs, Esc closes')).classes('hint palette-keys')
        self._show_found('')
        self.dialog.open()

    def render(self):
        """
        Add the place of the palette and of the dialogs that its commands open.
        """
        self.place = ui.element('div')
