import re
from collections.abc import Callable
from functools import partial

from nicegui import background_tasks, ui
from nicegui.events import GenericEventArguments, ValueChangeEventArguments

from antidetect.ai.cells import CellReader
from antidetect.ai.five_sim import FiveSimError
from antidetect.ai.model import ModelError
from antidetect.ai.service import AiService, AiUnavailableError
from antidetect.ai.structures import (
    AiTask,
    LineFormat,
    NumberChoice,
    OperatorOffer,
    ValueKind,
    ValueSource,
)
from antidetect.ai.value_book import ValueBook
from antidetect.ai.value_lists import ValueListError, ValueLists
from antidetect.ai.value_maker import PasswordMaker
from antidetect.gui.constants import (
    CARD_WARNING,
    CODE_HINT,
    CODE_NAME_PATTERN,
    LIST_PART_TITLES,
    NEW_LIST_KEY,
    NUMBER_RUNS_HINT,
    PASSWORD_HINT,
    PASTED_LINES_HANDLER,
    PHONE_NAME_PATTERN,
    SECRET_DOTS,
    SHOWN_NEXT_LINE_COUNT,
    VALUE_KIND_TITLES,
)
from antidetect.gui.language import say, say_finished, say_titles
from antidetect.gui.login_value import LoginValueFields
from antidetect.gui.number_panel import NumberPanel
from antidetect.gui.state import GuiState
from antidetect.gui.value_table import ValueTable
from antidetect.gui.widgets import Buttons, PropertySheet, Toast


class ValueFields:
    """
    Places that the values of a task come from, with their fields.
    """

    def __init__(
        self,
        state: GuiState,
        list_row_ids: Callable[[], list[str]],
        on_cells: Callable[[], object],
        on_kind: Callable[[], object],
        on_lines: Callable[[], object],
    ):
        self.state: GuiState = state
        self.service: AiService = state.ai
        self.lists: ValueLists = state.ai.lists
        self.list_row_ids: Callable[[], list[str]] = list_row_ids
        self.on_kind: Callable[[], object] = on_kind
        self.on_lines: Callable[[], object] = on_lines
        self.number_panel: NumberPanel = NumberPanel(
            state=state,
            on_choose=self._take_number,
        )
        self.table: ValueTable = ValueTable(
            store=state.manager.store,
            list_names=partial(self.list_kind_names, ValueKind.OWN),
            list_row_ids=list_row_ids,
            on_change=on_cells,
        )
        self.login_fields: LoginValueFields = LoginValueFields(
            state=state,
            list_row_ids=list_row_ids,
            on_change=self.refresh,
        )
        self.task: AiTask = AiTask()
        self.shown_state: tuple[object, ...] = ()
        self.guess_by_name: dict[str, ValueSource] = {}
        self.list_select_by_name: dict[str, ui.select] = {}
        self.lines_label_by_name: dict[str, ui.label] = {}
        self.text_by_pasted_name: dict[str, str] = {}
        self.pasted_name: str = ''
        self.is_new_list: bool = False
        self.box: ui.element | None = None

    def _generate_source(self, name: str) -> ValueSource:
        """
        Generate the source of a new value: a run finds {price} of 'Write down {price}' itself.
        """
        is_found: bool = ValueBook.is_left_to_run(task=self.task, name=name)

        return ValueSource(kind=ValueKind.FOUND if is_found else ValueKind.OWN)

    def _fit_new_names(self):
        """
        Choose where the new values of the text come from, more of it can change the choice.
        """
        source_by_name: dict[str, ValueSource] = self.task.source_by_name
        for name in ValueBook.list_names(self.task.prompt):
            is_guess: bool = (
                name in self.guess_by_name
                and source_by_name.get(name) == self.guess_by_name[name]
            )
            if name not in source_by_name or is_guess:
                self.guess_by_name[name] = self._generate_source(name)
                source_by_name[name] = self.guess_by_name[name]

    def _get_source(self, name: str) -> ValueSource:
        """
        Return where a value comes from.
        """
        return self.task.source_by_name.setdefault(name, ValueSource())

    def _change(self, name: str, changes: dict[str, object]):
        """
        Change where a value comes from.
        """
        source: ValueSource = self._get_source(name)
        self.task.source_by_name[name] = source.model_copy(update=changes)

    def list_kind_names(self, kind: ValueKind) -> list[str]:
        """
        Return the values that come from one place.
        """
        return [
            name
            for name in ValueBook.list_names(self.task.prompt)
            if self._get_source(name).kind is kind
        ]

    def _pair_value(self, kind: ValueKind, name_pattern: str):
        """
        Take the code from 5sim too when its number comes from there, or the number of a code.
        """
        if self.list_kind_names(kind):
            return

        for name in self.list_kind_names(ValueKind.OWN):
            is_typed: bool = self.task.has_typed_text(name)
            if re.fullmatch(name_pattern, name, re.IGNORECASE) and not is_typed:
                self._change(name=name, changes={'kind': kind})
                return

    def _open_panel(self):
        """
        Show the numbers of 5sim.
        """
        with self.box.parent_slot:
            self.number_panel.show(self.task.number)

    def pick_kind(self, name: str, kind: ValueKind):
        """
        Take a value from another place and show its fields.
        """
        self._change(name=name, changes={'kind': kind})
        if kind is ValueKind.NUMBER:
            self._pair_value(
                kind=ValueKind.CODE,
                name_pattern=CODE_NAME_PATTERN,
            )
        elif kind is ValueKind.CODE:
            self._pair_value(
                kind=ValueKind.NUMBER,
                name_pattern=PHONE_NAME_PATTERN,
            )
        elif self._get_source(name).has_logins:
            self.login_fields.fit(name)
        self.login_fields.offered_names.add(name)
        self.refresh()
        self.on_kind()
        if kind is ValueKind.NUMBER and not self.task.number.is_complete:
            self._open_panel()

    def _take_kind(self, name: str, event: ValueChangeEventArguments):
        """
        Take the place that the person has chosen in the field of a value.
        """
        self.pick_kind(name=name, kind=ValueKind(event.value))

    def _take_number(self, choice: NumberChoice):
        """
        Remember the number that the person has chosen.
        """
        self.task.number = choice
        self.refresh()

    def _set_text(
        self,
        row_id: str,
        name: str,
        event: ValueChangeEventArguments,
    ):
        """
        Remember a typed value.
        """
        self.task.set_typed_text(row_id=row_id, name=name, text=(event.value or '').strip())

    def _paste_lines(self, name: str, event: GenericEventArguments):
        """
        Take cells that are pasted into the field of one run, lines alone only after a question.
        """
        lines: list[list[str]] = CellReader.parse_pasted(event.args)
        if '\t' in event.args:
            self.table.take_cells(lines=lines, name=name)
            return

        Toast.show_button(
            text=say('{count} lines are pasted into {name}.', count=len(lines), name=name),
            button_title=say('A run for each line'),
            on_click=partial(self.table.take_cells, lines=lines, name=name),
        )

    def _add_typed(self, name: str):
        """
        Add the field of a single run, several runs have their values in the table.
        """
        row_ids: list[str] = self.list_row_ids()
        if len(row_ids) != 1:
            place: str = (
                say('In the table below.')
                if row_ids
                else say('Choose the profiles below first.')
            )
            ui.label(place).classes('hint line')
            return

        is_secret: bool = ValueBook.is_secret_name(name)
        with ui.element('div').classes('typed-line'):
            text_input: ui.input = ui.input(
                value=self.task.get_typed_text(row_id=row_ids[0], name=name),
                password=is_secret,
                password_toggle_button=is_secret,
                on_change=partial(self._set_text, row_ids[0], name),
            )
            text_input.props('outlined dense autocomplete=off spellcheck=false')
            text_input.on(
                'paste',
                partial(self._paste_lines, name),
                js_handler=PASTED_LINES_HANDLER,
            )
            PropertySheet.name_control(text_input, name)
            if is_secret and not ValueBook.is_card_name(name):
                Buttons.icon(
                    icon='casino',
                    label=say('Generate a password'),
                    on_click=partial(self._fill_password, name, text_input),
                )

    def _fill_password(self, name: str, text_input: ui.input):
        """
        Put a new password into a field.
        """
        text_input.set_value(PasswordMaker.make(self._get_source(name)))

    def _add_part(self, name: str):
        """
        Add the choice of a part of the lines.
        """
        part_select: ui.select = ui.select(
            say_titles(LIST_PART_TITLES),
            value=self._get_source(name).part,
            on_change=partial(self._pick_part, name),
        )
        part_select.props('outlined dense options-dense').classes('value-part')
        PropertySheet.name_control(
            part_select,
            say('Part of the line for {name}', name=name),
        )

    def _list_list_names(self) -> list[str]:
        """
        Return the values that come out of lists, 2FA keys too.
        """
        return [
            *self.list_kind_names(ValueKind.LIST),
            *self.list_kind_names(ValueKind.TWO_FACTOR),
        ]

    def _list_shown_lists(self) -> list[str]:
        """
        Return the lists to choose from, a deleted one that the task takes from is among them.
        """
        names: list[str] = self.lists.list_names()
        for name in self._list_list_names():
            list_name: str = self._get_source(name).list_name
            if list_name and list_name not in names:
                names.append(list_name)

        return names

    def _generate_list_titles(self) -> dict[str, str]:
        """
        Generate the lists to choose from: {'emails': 'emails, 12 lines left'}.
        """
        title_by_name: dict[str, str] = {
            list_name: say(
                '{name}, {count} lines left',
                name=list_name,
                count=len(self.lists.read(list_name)),
            )
            for list_name in self._list_shown_lists()
        }

        return title_by_name | {NEW_LIST_KEY: say('New list…')}

    def _fit_list(self, name: str, list_name: str):
        """
        Take a value from its part of 'ann@mail.example:password:2FA key' lines.
        """
        lines: list[str] = self.lists.read(list_name) if list_name else []
        line_format: LineFormat = self.lists.determine_format(lines)
        is_key: bool = self._get_source(name).kind is ValueKind.TWO_FACTOR
        part: int = 0
        if line_format.separator and is_key:
            part = min(line_format.part_count, max(LIST_PART_TITLES))
        elif line_format.separator:
            part = 2 if ValueBook.is_secret_name(name) else 1
        self._change(
            name=name,
            changes={'list_name': list_name, 'line_format': line_format, 'part': part},
        )

    def _set_lines(self, name: str, event: ValueChangeEventArguments):
        """
        Remember the lines that wait in the field of a value.
        """
        self.text_by_pasted_name[name] = event.value or ''

    def _add_lines(self, name: str):
        """
        Put the pasted lines into the list of a value, a new list gets the name of the value.
        """
        text: str = self.text_by_pasted_name[name]
        list_name: str = self._get_source(name).list_name
        is_shown: bool = name == self.pasted_name
        if not list_name or (is_shown and self.is_new_list):
            list_name = self.lists.find_free_name(name)
        try:
            count: int = self.lists.add(list_name=list_name, text=text)

        except ValueListError as error:
            Toast.error(str(error))
            return

        self._fit_list(name=name, list_name=list_name)
        self.text_by_pasted_name.pop(name)
        if is_shown:
            self.pasted_name = ''
        self.service.mark_changed()
        # Trap: NiceGUI shows no notice from a field that is gone, 'show' draws it again.
        with self.box.parent_slot:
            Toast.show(
                say('{count} lines are added to {name}.', count=count, name=list_name),
            )
        self.show()
        self.on_lines()

    def _take_lines(self, name: str, lines_input: ui.textarea):
        """
        Put the lines of a field into the list of its value, an empty field asks for them.
        """
        if self.text_by_pasted_name.get(name, '').strip():
            self._add_lines(name)
        else:
            lines_input.run_method('focus')

    def take_waiting_lines(self):
        """
        Put the lines that still wait in the fields into their lists, a start needs them there.
        """
        for name in self._list_list_names():
            has_field: bool = (
                name == self.pasted_name
                or not self._get_source(name).list_name
            )
            if has_field and self.text_by_pasted_name.get(name, '').strip():
                self._add_lines(name)

    def _open_lines(self, name: str):
        """
        Show the field for the lines of a value, or hide it again.
        """
        self.pasted_name = '' if self.pasted_name == name else name
        self.is_new_list = False
        self.show()

    def _open_new_list(self, name: str):
        """
        Show the field for the lines of a new list.
        """
        self.pasted_name = name
        self.is_new_list = True
        self.show()

    def _add_lines_field(self, name: str):
        """
        Add the field for the lines that the person pastes, a value without a list needs them.
        """
        is_new: bool = self.is_new_list or not self._get_source(name).list_name
        with ui.element('div').classes('lines-box'):
            lines_input: ui.textarea = ui.textarea(
                value=self.text_by_pasted_name.get(name, ''),
                placeholder=say('One line for each run'),
                on_change=partial(self._set_lines, name),
            )
            lines_input.props('outlined dense input-style="min-height: 72px; max-height: 160px"')
            PropertySheet.name_control(lines_input, say('Lines for {name}', name=name))
            Buttons.default(
                say('Create the list') if is_new else say('Add the lines'),
                on_click=partial(self._take_lines, name, lines_input),
            )

    def _add_lines_row(self, name: str):
        """
        Add what the next runs take out of a list and the way to put more lines there.
        """
        with ui.element('div').classes('sheet-line lines-row'):
            self.lines_label_by_name[name] = ui.label()
            Buttons.link(
                say('Paste lines'),
                on_click=partial(self._open_lines, name),
            )
        if self.pasted_name == name:
            self._add_lines_field(name)

    def _add_list(self, name: str):
        """
        Add the choice of a list and of the part of its lines, without lists the field for lines.
        """
        source: ValueSource = self._get_source(name)
        if not source.list_name:
            self._add_lines_field(name)
            return

        with ui.element('div').classes('typed-line'):
            list_select: ui.select = ui.select(
                self._generate_list_titles(),
                value=source.list_name,
                on_change=partial(self._pick_list, name),
            )
            list_select.props('outlined dense options-dense')
            PropertySheet.name_control(list_select, say('List for {name}', name=name))
            self.list_select_by_name[name] = list_select
            if source.line_format.separator:
                self._add_part(name)
        self._add_lines_row(name)

    @staticmethod
    def _hide_middle(text: str) -> str:
        """
        Return a password that only its owner knows again: 'first-1' -> 'f••••••••1'.
        """
        if len(text) < 5:
            return SECRET_DOTS

        return f'{text[0]}{SECRET_DOTS}{text[-1]}'

    def _list_next_parts(self, name: str) -> list[str]:
        """
        Return what the next runs take for a value out of its list, the first run first.
        """
        source: ValueSource = self._get_source(name)
        if not source.list_name:
            return []

        needed_parts: list[int] = [
            other.part
            for other in map(self._get_source, self._list_list_names())
            if other.list_name == source.list_name
        ]
        lines: list[str] = self.lists.list_usable(
            list_name=source.list_name,
            parts=needed_parts,
            line_format=source.line_format,
        )

        return [
            self.lists.get_part(
                line=line,
                part=source.part,
                line_format=source.line_format,
            )
            for line in lines
        ]

    def _show_lines_left(self):
        """
        Show what the next runs take out of the lists and where lines are missing.
        """
        needed_count: int = max(len(self.list_row_ids()), 1)
        title_by_name: dict[str, str] = self._generate_list_titles()
        for list_select in self.list_select_by_name.values():
            if list_select.options != title_by_name:
                list_select.set_options(title_by_name)
        for name, lines_label in self.lines_label_by_name.items():
            parts: list[str] = self._list_next_parts(name)
            if len(parts) < needed_count:
                lines_label.set_text(
                    say(
                        '{count} left, {needed} needed.',
                        count=len(parts),
                        needed=needed_count,
                    ),
                )
                lines_label.classes(replace='hint bad')
                continue

            shown_parts: list[str] = parts[:SHOWN_NEXT_LINE_COUNT]
            is_key: bool = self._get_source(name).kind is ValueKind.TWO_FACTOR
            if is_key or ValueBook.is_secret_name(name):
                shown_parts = list(map(self._hide_middle, shown_parts))
            lines_label.set_text(
                say(
                    'Each run takes the top line out: {lines}',
                    lines=', '.join(shown_parts),
                ),
            )
            lines_label.classes(replace='hint cut')

    def _list_row_texts(self, name: str) -> list[str]:
        """
        Return the text of a value for each run of the next start, empty ones come later.
        """
        row_ids: list[str] = self.list_row_ids()
        kind: ValueKind = self._get_source(name).kind
        if kind not in (ValueKind.OWN, ValueKind.LIST):
            return [''] * len(row_ids)

        if ValueBook.is_secret_name(name):
            return [''] * len(row_ids)

        if kind is ValueKind.OWN:
            return [
                self.task.get_typed_text(row_id=row_id, name=name)
                for row_id in row_ids
            ]

        parts: list[str] = self._list_next_parts(name)[:len(row_ids)]

        return [*parts, *([''] * (len(row_ids) - len(parts)))]

    def list_given_texts(self) -> list[str]:
        """
        Return what each run of the next start gets, without passwords: ['Diver watch, 30 mm'].
        """
        texts_by_row: list[list[str]] = [[] for _ in self.list_row_ids()]
        for name in ValueBook.list_names(self.task.prompt):
            for texts, text in zip(
                texts_by_row,
                self._list_row_texts(name),
                strict=True,
            ):
                if text:
                    texts.append(text)

        return [', '.join(texts) for texts in texts_by_row]

    def _fit_lists(self):
        """
        Choose a list for the values that have none, and a part once their lines have parts.
        """
        self.login_fields.offer_codes()
        list_names: list[str] = self.lists.list_names()
        for name in self.list_kind_names(ValueKind.LIST):
            source: ValueSource = self._get_source(name)
            if not source.list_name:
                self._fit_list(name=name, list_name=list_names[0] if list_names else '')
            # The list was empty when it was chosen, its lines have parts: 'ann@mail.example:pw'.
            elif not source.line_format.separator:
                self._fit_list(name=name, list_name=source.list_name)

    def _pick_list(self, name: str, event: ValueChangeEventArguments):
        """
        Take a value from another list, or ask for the lines of a new one.
        """
        if event.value == NEW_LIST_KEY:
            self._open_new_list(name)
            return

        self._fit_list(name=name, list_name=event.value)
        self.refresh()

    def _pick_part(self, name: str, event: ValueChangeEventArguments):
        """
        Take another part of the lines and show the next one.
        """
        self._change(name=name, changes={'part': event.value})
        self.refresh()

    async def _show_example(
        self,
        name: str,
        button: ui.button,
        example_label: ui.label,
    ):
        """
        Let the AI make a value once to show what comes.
        """
        button.props('loading')
        try:
            text: str = await self.service.make_example(
                task=self.task,
                name=name,
            )

        except (AiUnavailableError, ModelError) as error:
            example_label.set_text(say_finished(str(error)))

        else:
            example_label.set_text(text)

        finally:
            button.props(remove='loading')

    def _add_made(self, name: str):
        """
        Add the wish for a value that the AI makes.
        """
        with ui.element('div').classes('typed-line'):
            wish_input: ui.input = ui.input(
                value=self._get_source(name).wish,
                placeholder=say('A random home address in London'),
                on_change=lambda event: self._change(
                    name=name,
                    changes={'wish': event.value or ''},
                ),
            )
            wish_input.props('outlined dense')
            PropertySheet.name_control(wish_input, say('What {name} is', name=name))
            example_button: ui.button = Buttons.default(say('Example'))
        example_label: ui.label = ui.label(say('Another one for each run.')).classes('hint')
        example_button.on_click(
            partial(self._show_example, name, example_button, example_label),
        )

    def _set_length(
        self,
        name: str,
        field_name: str,
        event: ValueChangeEventArguments,
    ):
        """
        Remember the shortest or the longest length of the passwords.
        """
        if event.value and 6 <= event.value <= 64:
            self._change(name=name, changes={field_name: int(event.value)})

    def _set_symbols(self, name: str, event: ValueChangeEventArguments):
        """
        Remember the symbols of the passwords: '!@ #a' -> '!@#'.
        """
        symbols: dict[str, None] = dict.fromkeys(
            letter
            for letter in event.value or ''
            if not letter.isalnum() and not letter.isspace()
        )
        self._change(name=name, changes={'symbols': ''.join(symbols)})

    def _add_password(self, name: str):
        """
        Add the length and the symbols of random passwords.
        """
        source: ValueSource = self._get_source(name)
        with ui.element('div').classes('typed-line'):
            for title, length_title, field_name, length in (
                (
                    say('length from|from'),
                    say('Shortest length of {name}', name=name),
                    'length',
                    source.length,
                ),
                (
                    say('length to|to'),
                    say('Longest length of {name}', name=name),
                    'max_length',
                    source.max_length,
                ),
            ):
                length_input: ui.number = ui.number(
                    value=length,
                    min=6,
                    max=64,
                    prefix=title,
                    format='%d',
                    on_change=partial(self._set_length, name, field_name),
                )
                length_input.props('outlined dense').classes('ai-number')
                PropertySheet.name_control(length_input, length_title)
            symbols_input: ui.input = ui.input(
                value=source.symbols,
                placeholder=say('no symbols|none'),
                prefix=say('Symbols'),
                on_change=partial(self._set_symbols, name),
            )
            symbols_input.props('outlined dense autocomplete=off spellcheck=false')
            PropertySheet.name_control(symbols_input, say('Symbols of {name}', name=name))
            symbols_input.on(
                'blur',
                lambda: symbols_input.set_value(self._get_source(name).symbols),
            )
        ui.label(say(PASSWORD_HINT)).classes('hint')

    async def _show_price(self, price_label: ui.label):
        """
        Show what the chosen number costs now and for how many there is money.
        """
        choice: NumberChoice = self.task.number
        look: str = 'hint'
        try:
            async with self.service.generate_sms_client() as sms:
                offer: OperatorOffer | None = await sms.find_offer(choice)
                balance: float | None = None
                if offer and sms.key:
                    balance = await sms.fetch_balance()

        except FiveSimError as error:
            text: str = say_finished(str(error))
            look = 'hint bad'

        else:
            text = NumberPanel.generate_state(offer=offer, balance=balance)
            if not offer or balance is None or balance < offer.price:
                look = 'hint warn'

        if not price_label.is_deleted:
            price_label.set_text(text)
            price_label.classes(replace=look)

    def _add_number(self, name: str):
        """
        Add the number that 5sim rents and the button that opens its panel.
        """
        choice: NumberChoice = self.task.number
        title: str = choice.title if choice.is_complete else say('Choose a number…')
        with ui.element('div').classes('typed-line'):
            number_button: ui.button = Buttons.default(
                title,
                on_click=self._open_panel,
                icon='sim_card',
            )
            PropertySheet.name_control(
                number_button,
                say('Number for {name}: {title}', name=name, title=title),
            )
        if not choice.is_complete:
            return

        price_label: ui.label = ui.label().classes('hint')
        background_tasks.create(self._show_price(price_label))
        if len(self.list_row_ids()) > 1:
            ui.label(say(NUMBER_RUNS_HINT)).classes('hint')

    def _add_code(self, name: str):
        """
        Add which number a code comes to.
        """
        number_names: list[str] = self.list_kind_names(ValueKind.NUMBER)
        if number_names:
            ui.label(say(CODE_HINT, number=number_names[0])).classes('hint line')
        else:
            ui.label(say('Choose “5sim number” for the phone number too.')).classes(
                'hint bad line',
            )

    def _add_two_factor(self, name: str):
        """
        Add the choice where the 2FA key of a code is, in Logins or in a list.
        """
        source: ValueSource = self._get_source(name)
        titles: dict[str, str] = {'': say('From Logins')}
        for list_name in self._list_shown_lists():
            titles[list_name] = say('List {name}', name=list_name)
        with ui.element('div').classes('typed-line'):
            key_select: ui.select = ui.select(
                titles,
                value=source.list_name,
                on_change=partial(self._pick_list, name),
            )
            key_select.props('outlined dense options-dense')
            PropertySheet.name_control(
                control=key_select,
                title=say('Where the 2FA key for {name} is', name=name),
            )
            if source.list_name:
                self._add_part(name)
        if source.list_name:
            self._add_lines_row(name)
        else:
            self.login_fields.add(name)

    def _list_unsaved_found(self) -> list[str]:
        """
        Return the values that a run finds in this form only, the saved task asks for them.
        """
        saved: AiTask | None = self.service.task_by_id.get(self.task.task_id)
        old_names: list[str] = ValueBook.list_old_found(saved) if saved else []
        found_names: list[str] = self.list_kind_names(ValueKind.FOUND)

        return [name for name in found_names if name in old_names]

    def _keep_found(self):
        """
        Let the form save the values that a run finds now.
        """
        for name in self._list_unsaved_found():
            self.guess_by_name.pop(name, None)
        self.on_kind()

    def _add_found_names(self, names: list[str]):
        """
        Add the values that the AI finds, each of them can come from another place.
        """
        title_by_kind: dict[str, str] = say_titles(VALUE_KIND_TITLES)
        with PropertySheet.add_row(say('The AI finds')):
            with ui.element('div').classes('found-names'):
                for name in names:
                    name_button: ui.button = Buttons.quiet(name)
                    name_button.props('icon-right=sym_o_expand_more')
                    name_button.props['title'] = say('Where {name} comes from', name=name)
                    with name_button, ui.menu():
                        for kind_name, title in title_by_kind.items():
                            kind: ValueKind = ValueKind(kind_name)
                            item: ui.menu_item = ui.menu_item(
                                title,
                                on_click=partial(self.pick_kind, name, kind),
                            )
                            if kind is ValueKind.FOUND:
                                item.props('active disable')
            ui.label(say('They become columns in Results')).classes('hint')
            if self._list_unsaved_found():
                with ui.element('div').classes('sheet-line hint'):
                    ui.label(say('The saved task still asks you for them.'))
                    Buttons.link(say('Save'), on_click=self._keep_found)

    def _add_value(self, name: str):
        """
        Add where a value comes from and the fields of that place.
        """
        add_by_kind: dict[ValueKind, Callable[[str], None]] = {
            ValueKind.OWN: self._add_typed,
            ValueKind.LIST: self._add_list,
            ValueKind.MADE: self._add_made,
            ValueKind.PASSWORD: self._add_password,
            ValueKind.NUMBER: self._add_number,
            ValueKind.CODE: self._add_code,
            ValueKind.TWO_FACTOR: self._add_two_factor,
            ValueKind.LOGIN: self.login_fields.add,
        }
        with PropertySheet.add_row(name), ui.element('div').classes('value-row'):
            kind_select: ui.select = ui.select(
                say_titles(VALUE_KIND_TITLES),
                value=self._get_source(name).kind.value,
                on_change=partial(self._take_kind, name),
            )
            kind_select.props('outlined dense options-dense')
            PropertySheet.name_control(
                kind_select,
                say('Where {name} comes from', name=name),
            )
            with ui.element('div').classes('value-fields'):
                add_by_kind[self._get_source(name).kind](name)
                if ValueBook.is_card_name(name):
                    ui.label(say(CARD_WARNING)).classes('hint warn')

    def _generate_state(self) -> tuple[object, ...]:
        """
        Return what the fields depend on, the lines of a list change under the hands of a person.
        """
        names: list[str] = ValueBook.list_names(self.task.prompt)
        row_ids: list[str] = self.list_row_ids()

        return (
            names,
            row_ids if len(row_ids) == 1 else len(row_ids),
            [
                (
                    self._get_source(name).kind,
                    self._get_source(name).list_name,
                    self._get_source(name).part,
                )
                for name in names
            ],
            self.task.number,
            self._list_unsaved_found(),
            self.lists.list_names(),
            self.login_fields.generate_state(),
        )

    def show(self):
        """
        Show the fields of the values.
        """
        self._fit_new_names()
        self._fit_lists()
        self.box.clear()
        self.list_select_by_name = {}
        self.lines_label_by_name = {}
        found_names: list[str] = self.list_kind_names(ValueKind.FOUND)
        with self.box:
            for name in ValueBook.list_names(self.task.prompt):
                if name not in found_names:
                    self._add_value(name)
            if found_names:
                self._add_found_names(found_names)
        self._show_lines_left()
        self.shown_state = self._generate_state()

    def refresh(self):
        """
        Show the fields and the table when something that they depend on has changed.
        """
        self._fit_new_names()
        self._fit_lists()
        # Chrome takes the cursor out of a field that is drawn again while the person types.
        if self._generate_state() == self.shown_state:
            self._show_lines_left()
        else:
            self.show()
        is_table_drawn: bool = self.table.task is self.task
        if is_table_drawn:
            self.table.refresh()

    def render(self, task: AiTask):
        """
        Add the values of a task to the current container.
        """
        is_other: bool = task is not self.task
        self.task = task
        if is_other:
            self.guess_by_name = {
                name: self._get_source(name)
                for name in ValueBook.list_old_found(task)
            }
            self.text_by_pasted_name = {}
            self.pasted_name = ''
        self.login_fields.task = task
        self.box = ui.element('div').classes('sheet')
        self.login_fields.box = self.box
        self.show()
