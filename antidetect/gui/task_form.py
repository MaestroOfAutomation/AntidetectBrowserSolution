import re
from collections.abc import Callable, Sequence
from functools import partial

from nicegui import background_tasks, ui
from nicegui.events import GenericEventArguments, ValueChangeEventArguments

from antidetect.ai.cells import CellReader
from antidetect.ai.constants import LEARNED_TASK_FIELDS, NEW_PROFILE_LIMIT
from antidetect.ai.five_sim import FiveSimError
from antidetect.ai.model import ModelError
from antidetect.ai.profile_maker import ProfileMaker
from antidetect.ai.service import AiService, AiUnavailableError
from antidetect.ai.structures import (
    AfterRun,
    AiRun,
    AiTask,
    LineFormat,
    NewProfiles,
    NumberChoice,
    OperatorOffer,
    ValueKind,
    ValueSource,
)
from antidetect.ai.value_book import ValueBook
from antidetect.ai.value_maker import PasswordMaker
from antidetect.constants import NEW_PROFILE_ID
from antidetect.gui.ai_settings import SourceField
from antidetect.gui.autosave import Autosave
from antidetect.gui.constants import (
    AFTER_RUN_HINT,
    AFTER_RUN_TITLES,
    AI_STEP_TEXT,
    AT_ONCE_HINT,
    BROWSER_TITLE_BY_KIND,
    CARD_WARNING,
    CODE_HINT,
    CODE_NAME_PATTERN,
    FINGERPRINT_PLATFORM_TITLE_BY_NAME,
    FOUND_VALUE_HINT,
    LIST_PART_TITLES,
    MADE_UP_SITE_PATTERN,
    MADE_UP_SITE_TEXT,
    NEW_PROFILES_HINT,
    NUMBER_RUNS_HINT,
    OWN_AGENT_TEXT,
    OWN_PROFILES_HINT,
    PASSWORD_HINT,
    PASTED_LINES_HANDLER,
    PHONE_NAME_PATTERN,
    PLACE_TITLES,
    SECRET_DOTS,
    TASK_EXAMPLES,
    TASK_PLACEHOLDER,
    TASK_VALUES_HINT,
    TASKS_TEXT,
    TRIAL_HINT,
    TYPED_TASK_FIELDS,
    VALUE_KIND_TITLES,
)
from antidetect.gui.device import DeviceFields
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished, say_titles
from antidetect.gui.login_value import LoginValueFields
from antidetect.gui.number_panel import NumberPanel
from antidetect.gui.plan_fields import PlanFields
from antidetect.gui.proxy_field import ProxyActions
from antidetect.gui.slots import PROXY_OPTION_LABEL, PROXY_OPTION_SLOT
from antidetect.gui.state import DOWNLOAD_ERRORS, GuiState
from antidetect.gui.structures import FormValues, TaskExample
from antidetect.gui.value_table import ValueTable
from antidetect.gui.widgets import (
    Buttons,
    PropertySheet,
    SaveStatus,
    Segments,
    Toast,
)
from antidetect.store import Store
from antidetect.structures import BrowserKind, FingerprintPlatform, Profile


class ValueFields:
    """
    Values of a task: typed, from a list, made by the AI, random passwords or from 5sim.
    """

    def __init__(
        self,
        state: GuiState,
        list_row_ids: Callable[[], list[str]],
        on_new_list: Callable[[], object],
        on_cells: Callable[[], object],
        on_kind: Callable[[], object],
    ):
        self.state: GuiState = state
        self.service: AiService = state.ai
        self.list_row_ids: Callable[[], list[str]] = list_row_ids
        self.on_new_list: Callable[[], object] = on_new_list
        self.on_kind: Callable[[], object] = on_kind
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
        self.lines_label_by_name: dict[str, ui.label] = {}
        self.box: ui.element | None = None

    def _is_typed(self, name: str) -> bool:
        """
        Check if the person has typed a value for a run.
        """
        return any(
            text_by_name.get(name)
            for text_by_name in self.task.text_by_name_by_profile.values()
        )

    def _generate_source(self, name: str) -> ValueSource:
        """
        Generate the source of a new value: a run finds {price} of 'Write down {price}' itself.
        """
        is_found: bool = (
            not self._is_typed(name)
            and not ValueBook.is_secret_name(name)
            and ValueBook.is_found_name(prompt=self.task.prompt, name=name)
        )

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
        self.task.source_by_name[name] = self._get_source(name).model_copy(update=changes)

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
            is_typed: bool = self._is_typed(name)
            if re.fullmatch(name_pattern, name, re.IGNORECASE) and not is_typed:
                self._change(name=name, changes={'kind': kind})
                return

    def _open_panel(self):
        """
        Show the numbers of 5sim.
        """
        # Each change draws the fields again, a dialog between them would go with the old ones.
        with self.box.parent_slot:
            self.number_panel.show(self.task.number)

    def _pick_kind(self, name: str, event: ValueChangeEventArguments):
        """
        Take a value from another place and show its fields.
        """
        kind: ValueKind = ValueKind(event.value)
        self._change(name=name, changes={'kind': kind})
        if kind is ValueKind.NUMBER:
            self._pair_value(kind=ValueKind.CODE, name_pattern=CODE_NAME_PATTERN)
        elif kind is ValueKind.CODE:
            self._pair_value(kind=ValueKind.NUMBER, name_pattern=PHONE_NAME_PATTERN)
        elif self._get_source(name).has_logins:
            self.login_fields.fit(name)
        self.login_fields.offered_names.add(name)
        self.refresh()
        self.on_kind()
        if kind is ValueKind.NUMBER and not self.task.number.is_complete:
            self._open_panel()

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
        part_select.props('outlined dense options-dense')
        PropertySheet.name_control(
            part_select,
            say('Part of the line for {name}', name=name),
        )

    def _add_list(self, name: str):
        """
        Add the choice of a list and of the part of its lines.
        """
        list_names: list[str] = self.service.lists.list_names()
        if not list_names:
            with ui.element('div').classes('sheet-line'):
                Buttons.default(say('New list…'), on_click=self.on_new_list)
                ui.label(say('No lists yet.')).classes('hint')
            return

        source: ValueSource = self._get_source(name)
        with ui.element('div').classes('typed-line'):
            list_select: ui.select = ui.select(
                list_names,
                value=source.list_name,
                on_change=partial(self._pick_list, name),
            )
            list_select.props('outlined dense options-dense')
            PropertySheet.name_control(list_select, say('List for {name}', name=name))
            self._add_part(name)
        self.lines_label_by_name[name] = ui.label()

    @staticmethod
    def _hide_middle(text: str) -> str:
        """
        Return a password that only its owner knows again: 'first-1' -> 'f••••••••1'.
        """
        if len(text) < 5:
            return SECRET_DOTS

        return f'{text[0]}{SECRET_DOTS}{text[-1]}'

    def _show_lines_left(self):
        """
        Show how many lines are left and what the next run gets: '6 left, next: ann@mail.example'.
        """
        needed_count: int = max(len(self.list_row_ids()), 1)
        for name, lines_label in self.lines_label_by_name.items():
            source: ValueSource = self._get_source(name)
            lines: list[str] = self.service.lists.list_usable(
                list_name=source.list_name,
                parts=[source.part],
                line_format=source.line_format,
            )
            if len(lines) < needed_count:
                lines_label.set_text(
                    say(
                        '{count} left, {needed} needed.',
                        count=len(lines),
                        needed=needed_count,
                    ),
                )
                lines_label.classes(replace='hint bad')
                continue

            text: str = self.service.lists.get_part(
                line=lines[0],
                part=source.part,
                line_format=source.line_format,
            )
            is_key: bool = source.kind is ValueKind.TWO_FACTOR
            if is_key or ValueBook.is_secret_name(name):
                text = self._hide_middle(text)
            lines_label.set_text(
                say('{count} left, next: {text}', count=len(lines), text=text),
            )
            lines_label.classes(replace='hint cut')

    def _fit_list(self, name: str, list_name: str):
        """
        Take a value from its part of 'ann@mail.example:password:2FA key' lines.
        """
        lines: list[str] = self.service.lists.read(list_name) if list_name else []
        line_format: LineFormat = self.service.lists.determine_format(lines)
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

    def _fit_lists(self):
        """
        Choose a list for the values that have none, and a part once their lines have parts.
        """
        self.login_fields.offer_codes()
        list_names: list[str] = self.service.lists.list_names()
        for name in self.list_kind_names(ValueKind.TWO_FACTOR):
            if self._get_source(name).list_name not in ('', *list_names):
                self._change(name=name, changes={'list_name': ''})
        for name in self.list_kind_names(ValueKind.LIST):
            source: ValueSource = self._get_source(name)
            if source.list_name not in list_names:
                self._fit_list(name=name, list_name=list_names[0] if list_names else '')
            # The list was empty when it was chosen, its lines have parts: 'ann@mail.example:pw'.
            elif not source.line_format.separator:
                self._fit_list(name=name, list_name=source.list_name)

    def _pick_list(self, name: str, event: ValueChangeEventArguments):
        """
        Take a value from another list.
        """
        self._fit_list(name=name, list_name=event.value)
        self.refresh()

    def _pick_part(self, name: str, event: ValueChangeEventArguments):
        """
        Take another part of the lines and show the next one.
        """
        self._change(name=name, changes={'part': event.value})
        self.refresh()

    async def _show_example(self, name: str, button: ui.button, example_label: ui.label):
        """
        Let the AI make a value once to show what comes.
        """
        button.props('loading')
        try:
            text: str = await self.service.make_example(task=self.task, name=name)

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

    def _set_length(self, name: str, field_name: str, event: ValueChangeEventArguments):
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
        for list_name in self.service.lists.list_names():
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
            self.lines_label_by_name[name] = ui.label()
        else:
            self.login_fields.add(name)

    def _add_found(self, _name: str):
        """
        Say where the value that the AI finds goes.
        """
        ui.label(say(FOUND_VALUE_HINT)).classes('hint line')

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
            self.service.lists.list_names(),
            self.login_fields.generate_state(),
        )

    def show(self):
        """
        Show the fields of the values.
        """
        self._fit_new_names()
        self._fit_lists()
        self.box.clear()
        self.lines_label_by_name = {}
        add_by_kind: dict[ValueKind, Callable[[str], None]] = {
            ValueKind.OWN: self._add_typed,
            ValueKind.LIST: self._add_list,
            ValueKind.MADE: self._add_made,
            ValueKind.PASSWORD: self._add_password,
            ValueKind.NUMBER: self._add_number,
            ValueKind.CODE: self._add_code,
            ValueKind.TWO_FACTOR: self._add_two_factor,
            ValueKind.LOGIN: self.login_fields.add,
            ValueKind.FOUND: self._add_found,
        }
        with self.box:
            for name in ValueBook.list_names(self.task.prompt):
                with PropertySheet.add_row(name), ui.element('div').classes('value-row'):
                    kind_select: ui.select = ui.select(
                        say_titles(VALUE_KIND_TITLES),
                        value=self._get_source(name).kind.value,
                        on_change=partial(self._pick_kind, name),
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
        if task is not self.task:
            self.guess_by_name = {}
        self.task = task
        self.login_fields.task = task
        self.box = ui.element('div').classes('sheet')
        self.login_fields.box = self.box
        self.show()


class PlaceFields:
    """
    Where a task runs: in profiles that the start creates or in those that are there.
    """

    def __init__(self, state: GuiState, on_change: Callable[[], object]):
        self.state: GuiState = state
        self.store: Store = state.manager.store
        self.maker: ProfileMaker = state.ai.profile_maker
        self.on_change: Callable[[], object] = on_change
        self.proxy_actions: ProxyActions = ProxyActions(state)
        self.task: AiTask = AiTask()
        self.past_runs: Sequence[AiRun] = ()
        self.segments: Segments = Segments(
            titles=say_titles(PLACE_TITLES),
            on_pick=self._pick_place,
            label=say('Where to run'),
        )
        self.shown_state: tuple[object, ...] = ()
        self.box: ui.element | None = None
        self.name_input: ui.input | None = None
        self.names_box: ui.element | None = None
        self.name_label: ui.label | None = None

    def _change(self, changes: dict[str, object]):
        """
        Change what the new profiles are.
        """
        self.task.new_profiles = self.task.new_profiles.model_copy(update=changes)
        self.on_change()

    def _set_count(self, event: ValueChangeEventArguments):
        """
        Remember how many profiles a start creates.
        """
        if event.value and 1 <= event.value <= NEW_PROFILE_LIMIT:
            self._change({'count': int(event.value)})

    def _add_to_name(self, name: str):
        """
        Put a value of the task at the end of the name.
        """
        template: str = self.task.new_profiles.name.rstrip()
        self.name_input.set_value(f'{template} {{{name}}}'.lstrip())

    def show_names(self):
        """
        Offer the values of the task for the name of the new profiles and show a wrong one.
        """
        if not self.task.uses_new_profiles:
            return

        problem: str | None = self.maker.find_name_problem(self.task)
        self.name_label.set_text(say_finished(problem or ''))
        names: list[str] = [
            name
            for name in self.maker.list_name_values(self.task)
            if f'{{{name}}}' not in self.task.new_profiles.name
        ]
        self.names_box.clear()
        self.names_box.set_visibility(bool(names))
        with self.names_box:
            ui.label(say('Add to the name:')).classes('hint')
            for name in names:
                Buttons.link(
                    f'{{{name}}}',
                    on_click=partial(self._add_to_name, name),
                )

    def _set_name(self, event: ValueChangeEventArguments):
        """
        Remember how the new profiles are called.
        """
        self._change({'name': event.value or ''})
        self.show_names()

    def _set_profiles(self, event: ValueChangeEventArguments):
        """
        Remember the chosen profiles.
        """
        self.task.profile_ids = list(event.value)
        self.on_change()

    def list_profiles(self) -> list[Profile]:
        """
        Return the profiles by their names.
        """
        return sorted(
            self.store.profile_by_id.values(),
            key=lambda profile: Formatter.sort_name(profile.name),
        )

    def _pick_place(self, place: str):
        """
        Run in new profiles or in own ones.
        """
        self.task.uses_new_profiles = place == NEW_PROFILE_ID
        self.show()
        self.on_change()

    def show_own(self):
        """
        Choose the own profiles for a task that makes no sense in new ones.
        """
        self.segments.press('own')
        self._pick_place('own')

    def _list_past_runs(self) -> list[AiRun]:
        """
        Return the runs that are repeated and whose profiles are still there.
        """
        return [
            run
            for run in self.past_runs
            if run.profile_id in self.store.profile_by_id
        ]

    def _take_past_profiles(self):
        """
        Run in the profiles that the shown runs have made, with the values typed for them.
        """
        runs: list[AiRun] = self._list_past_runs()
        self.task.uses_new_profiles = False
        self.task.profile_ids = [run.profile_id for run in runs]
        source_by_name: dict[str, ValueSource] = self.task.source_by_name
        own_names: list[str] = [
            name
            for name in ValueBook.list_names(self.task.prompt)
            if source_by_name.get(name, ValueSource()).kind is ValueKind.OWN
        ]
        for run in runs:
            for name in own_names:
                self.task.set_typed_text(
                    row_id=run.profile_id,
                    name=name,
                    text=run.text_by_name.get(name, ''),
                )
        self.show_own()

    def _add_past_profiles(self):
        """
        Offer to repeat runs in the profiles that they have made.
        """
        count: int = len(self._list_past_runs())
        if not count:
            return

        text: str = say('The {count} profiles of these runs are still there.', count=count)
        title: str = say('Run in them again')
        if count == 1:
            text = say('The profile of this run is still there.')
            title = say('Run in it again')
        with ui.element('div').classes('sheet-line tag-links'):
            ui.label(text).classes('hint')
            Buttons.link(title, on_click=self._take_past_profiles)

    def _pick_browser(self, event: ValueChangeEventArguments):
        """
        Take another browser, only abs shows another system.
        """
        self._change({'browser': BrowserKind(event.value)})
        self.show()

    def _add_new(self):
        """
        Add the fields of the profiles that the start creates.
        """
        plan: NewProfiles = self.task.new_profiles
        with PropertySheet.add_row(say('How many')):
            with ui.element('div').classes('typed-line'):
                count_input: ui.number = ui.number(
                    value=plan.count,
                    min=1,
                    max=NEW_PROFILE_LIMIT,
                    format='%d',
                    on_change=self._set_count,
                )
                count_input.props('outlined dense').classes('ai-number')
                PropertySheet.name_control(count_input, say('How many profiles'))
                self.name_input = ui.input(
                    value=plan.name,
                    on_change=self._set_name,
                )
                self.name_input.props('outlined dense')
                self.name_input.props['prefix'] = say('Name')
                PropertySheet.name_control(self.name_input, say('Name of the profiles'))
            self.name_label = ui.label().classes('hint warn')
            self.names_box = ui.element('div').classes('sheet-line tag-links')
            self.show_names()
            ui.label(say(NEW_PROFILES_HINT)).classes('hint')
            self._add_past_profiles()
        with PropertySheet.add_row(say('Browser')), ui.element('div').classes('typed-line'):
            browser_select: ui.select = ui.select(
                {
                    kind.value: title
                    for kind, title in BROWSER_TITLE_BY_KIND.items()
                    if kind is not BrowserKind.ABS or self.state.is_abs_available()
                },
                value=plan.browser.value,
                on_change=self._pick_browser,
            )
            browser_select.props('outlined dense options-dense')
            PropertySheet.name_control(browser_select, say('Browser'))
            if plan.browser is BrowserKind.ABS:
                system_name: str = plan.platform.value if plan.platform else ''
                system_select: ui.select = ui.select(
                    DeviceFields.list_system_titles(
                        titles=say_titles(FINGERPRINT_PLATFORM_TITLE_BY_NAME),
                        current=system_name,
                    ),
                    value=system_name,
                    on_change=lambda event: self._change({
                        'platform': FingerprintPlatform(event.value) if event.value else None,
                    }),
                )
                system_select.props('outlined dense options-dense')
                PropertySheet.name_control(system_select, say('System that sites see'))
        with PropertySheet.add_row(say('Proxy')):
            proxy_select: ui.select = ui.select(
                self.proxy_actions.generate_options(plan.proxy),
                value=plan.proxy,
                with_input=True,
                on_change=lambda event: self._change({'proxy': event.value or ''}),
            )
            proxy_select.props('outlined dense options-dense')
            proxy_select.props[':option-label'] = PROXY_OPTION_LABEL
            proxy_select.add_slot('option', PROXY_OPTION_SLOT)
            PropertySheet.name_control(proxy_select, say('Proxy of the new profiles'))

    def _add_own(self):
        """
        Add the choice of the profiles that are there.
        """
        name_by_id: dict[str, str] = {
            profile.profile_id: profile.name
            for profile in self.list_profiles()
        }
        with PropertySheet.add_row(say('Profiles')):
            profile_select: ui.select = ui.select(
                name_by_id,
                value=self.task.profile_ids,
                multiple=True,
                with_input=True,
                on_change=self._set_profiles,
            )
            profile_select.props('outlined dense options-dense use-chips')
            PropertySheet.name_control(profile_select, say('Profiles'))
            self._add_tag_links(profile_select)
            ui.label(say(OWN_PROFILES_HINT)).classes('hint')

    def _add_tag_links(self, profile_select: ui.select):
        """
        Add links that choose all profiles or those with a tag.
        """
        profiles: list[Profile] = self.list_profiles()
        if len(profiles) < 2:
            return

        ids_by_title: dict[str, list[str]] = {
            say('profiles|All'): [profile.profile_id for profile in profiles],
        }
        tags: set[str] = {
            tag
            for profile in profiles
            for tag in profile.tags
        }
        for tag in sorted(tags):
            ids_by_title[tag] = [
                profile.profile_id
                for profile in profiles
                if tag in profile.tags
            ]

        with ui.element('div').classes('sheet-line tag-links'):
            for title, profile_ids in ids_by_title.items():
                Buttons.link(
                    f'{title} {len(profile_ids)}',
                    on_click=partial(profile_select.set_value, profile_ids),
                )
            Buttons.link(
                say('profiles|None'),
                on_click=partial(profile_select.set_value, []),
            )

    def _generate_state(self) -> tuple[object, ...]:
        """
        Return what the other pages can change in the fields.
        """
        return (
            [
                (profile.profile_id, profile.name, profile.tags)
                for profile in self.list_profiles()
            ],
            self.proxy_actions.generate_options(self.task.new_profiles.proxy),
        )

    def show(self):
        """
        Show the fields of the picked place.
        """
        self.box.clear()
        with self.box:
            if self.task.uses_new_profiles:
                self._add_new()
            else:
                self._add_own()
        self.shown_state = self._generate_state()

    def refresh(self):
        """
        Show the fields again when the profiles or the proxies have changed on their pages.
        """
        if self._generate_state() != self.shown_state:
            self.show()

    def render(self, task: AiTask, past_runs: Sequence[AiRun]):
        """
        Add the fields to the current container.
        """
        self.task = task
        self.past_runs = past_runs
        with PropertySheet.add_row(say('Run in')):
            self.segments.render(NEW_PROFILE_ID if task.uses_new_profiles else 'own')
        self.box = ui.element('div').classes('sheet')
        self.show()


class TaskForm:
    """
    Request of a person with the AI, the profiles and the values.
    """

    def __init__(
        self,
        state: GuiState,
        on_new_list: Callable[[], object],
        on_restore: Callable[[], object],
        on_connect_agent: Callable[[], object] | None = None,
    ):
        self.state: GuiState = state
        self.on_restore: Callable[[], object] = on_restore
        self.on_connect_agent: Callable[[], object] | None = on_connect_agent
        self.service: AiService = state.ai
        self.store: Store = state.manager.store
        self.source_field: SourceField = SourceField(
            service=state.ai,
            on_change=self._set_ai,
        )
        self.places: PlaceFields = PlaceFields(
            state=state,
            on_change=self._show_runs,
        )
        self.values: ValueFields = ValueFields(
            state=state,
            list_row_ids=self.list_row_ids,
            on_new_list=on_new_list,
            on_cells=self._take_cells,
            on_kind=self.places.show_names,
        )
        self.plan: PlanFields = PlanFields(state.ai)
        self.task: AiTask = AiTask()
        self.left_out_ids: Sequence[str] = ()
        self.awaited_browser: BrowserKind | None = None
        self.saves: Autosave = self._create_saves()
        self.save_status: SaveStatus | None = None
        self.save_box: ui.element | None = None
        self.refused_text: str = ''
        self.seen_task: AiTask | None = None
        self.has_steps: bool = False
        self.is_starting: bool = False
        self.prompt_input: ui.textarea | None = None
        self.example_box: ui.element | None = None
        self.site_label: ui.label | None = None
        self.window_label: ui.label | None = None
        self.after_row: ui.element | None = None
        self.parallel_row: ui.element | None = None
        self.start_button: ui.button | None = None
        self.trial_button: ui.button | None = None
        self.refusal_label: ui.label | None = None
        self.left_out_box: ui.element | None = None
        self.left_out_label: ui.label | None = None
        self.download_box: ui.element | None = None
        self.download_label: ui.label | None = None

    def _find_saved(self) -> AiTask | None:
        """
        Return the saved task of the form, None for a new or a deleted one.
        """
        return self.service.task_by_id.get(self.task.task_id)

    def _read_fields(self) -> FormValues:
        """
        Return what the person changes in the form, a task without a text is not saved.
        """
        values: dict[str, object] = {}
        if self.task.prompt.strip():
            task: AiTask = self.task.model_copy(deep=True)
            values = {
                name: getattr(task, name)
                for name in AiTask.model_fields
                if name not in LEARNED_TASK_FIELDS
            }
            # The field of a new '{email}' brings its own source along.
            values['source_by_name'] = {
                name: source
                for name, source in task.source_by_name.items()
                if source != self.values.guess_by_name.get(name, ValueSource())
            }

        return FormValues(values=values, problems={})

    def _write_fields(self, values: dict[str, object]) -> dict[str, object]:
        """
        Save the task with the given fields and return the ones that were saved before.
        """
        shown_values: dict[str, object] = self._read_fields().values
        for name, value in values.items():
            if value != shown_values.get(name):
                setattr(self.task, name, value)
        self.service.save_form(self.task)
        self.seen_task = self._find_saved()

        return {name: self.saves.saved.get(name) for name in values}

    def _show_restored(self, _names: set[str]):
        """
        Draw the form again with the values that Undo has brought back.
        """
        self.on_restore()

    def _create_saves(self) -> Autosave:
        """
        Create the saves of a task that the form has just opened.
        """
        return Autosave(
            read=self._read_fields,
            write=self._write_fields,
            load=self._show_restored,
            typed_fields=TYPED_TASK_FIELDS,
        )

    def list_row_ids(self) -> list[str]:
        """
        Return the rows that the next start runs.
        """
        return [
            row_id
            for row_id in self.task.row_ids
            if row_id not in self.left_out_ids
        ]

    def generate_task(self) -> AiTask:
        """
        Generate a new task with the AI, the kind of profiles and the number of the last one.
        """
        tasks: list[AiTask] = self.service.list_tasks()
        if tasks:
            plan: NewProfiles = tasks[0].new_profiles
            # The text of the new task has no '{email}' yet.
            name: str = ProfileMaker.fill_name(
                template=plan.name,
                text_by_name={},
            )

            return AiTask(
                number=tasks[0].number.model_copy(),
                source_id=tasks[0].source_id,
                model=tasks[0].model,
                parallel=tasks[0].parallel,
                is_headless=tasks[0].is_headless,
                after_run=tasks[0].after_run,
                uses_new_profiles=tasks[0].uses_new_profiles,
                new_profiles=plan.model_copy(update={'count': 1, 'name': name}),
            )

        return AiTask(
            uses_new_profiles=not self.store.list_profiles(),
            new_profiles=NewProfiles(browser=self.state.determine_default_browser()),
        )

    def _set_ai(self, source_id: str, model: str):
        """
        Remember the AI and the model of the task.
        """
        self.task.source_id = source_id
        self.task.model = model

    async def show_sources(self):
        """
        Show the connected AIs with the one of the task.
        """
        # Trap: 'The parent slot of Select(id=308) has been deleted' when a run has its place.
        if self.source_field.select.is_deleted:
            return

        await self.source_field.show(
            source_id=self.task.source_id,
            model=self.task.model,
        )

    def _generate_window_text(self) -> str:
        """
        Generate the warning about browsers that sites recognize without a window.
        """
        if not self.task.is_headless:
            return ''

        profiles: list[Profile] = [
            self.store.profile_by_id[profile_id]
            for profile_id in self.task.profile_ids
        ]
        if self.task.uses_new_profiles:
            profiles = [Profile(name='', browser=self.task.new_profiles.browser)]

        return self.state.describe_windowless(profiles)

    def _show_window(self):
        """
        Show what the choice of the window leads to.
        """
        text: str = self._generate_window_text()
        self.window_label.set_text(text)
        self.window_label.set_visibility(bool(text))
        self.after_row.set_visibility(not self.task.is_headless)

    def _sort_profiles(self):
        """
        Order the profiles of the task by their names, without those that are deleted.
        """
        chosen_ids: set[str] = set(self.task.profile_ids)
        self.task.profile_ids = [
            profile.profile_id
            for profile in self.places.list_profiles()
            if profile.profile_id in chosen_ids
        ]

    def _list_missing_browsers(self) -> list[BrowserKind]:
        """
        Return the browsers that the start has to download first.
        """
        browsers: list[BrowserKind] = self.service.list_browsers(
            task=self.task,
            row_ids=self.list_row_ids(),
        )

        return list(filter(self.state.is_download_needed, browsers))

    def _generate_start_title(self) -> str:
        """
        Generate what the button does: 'Start', 'Download abs and start 10 runs'.
        """
        count: int = len(self.list_row_ids())
        title: str = say('Start {count} runs', count=count) if count > 1 else say('task|Start')
        browsers: list[BrowserKind] = self._list_missing_browsers()
        if not browsers:
            return title

        names: str = say('between browsers| and ').join(
            BROWSER_TITLE_BY_KIND[browser]
            for browser in browsers
        )

        return say(
            'Download {names}, then start {count} runs',
            names=names,
            count=max(count, 1),
        )

    def _show_runs(self):
        """
        Show what the start does after a change of the profiles.
        """
        # The fields of the place are drawn before those below them.
        if not self.start_button:
            return

        self._sort_profiles()
        self.values.refresh()
        self.plan.show()
        self._show_window()
        count: int = len(self.list_row_ids())
        self.parallel_row.set_visibility(count > 1)
        self.start_button.set_text(self._generate_start_title())
        self.trial_button.set_visibility(count > 1)
        total: int = len(self.task.row_ids)
        self.left_out_box.set_visibility(count < total)
        self.left_out_label.set_text(
            say('Left out: {count} of {run_count}.', count=total - count, run_count=total),
        )

    def _take_cells(self):
        """
        Show the values and the profiles that the cells of a spreadsheet have brought.
        """
        self._sort_profiles()
        self.places.show()
        self.values.show()
        self._show_runs()

    def _include_all(self):
        """
        Let the start run every row of the task.
        """
        self.left_out_ids = ()
        self._show_runs()

    def show_download(self):
        """
        Show how far the browser is that the start waits for.
        """
        self.download_box.set_visibility(self.awaited_browser is not None)
        if self.awaited_browser:
            self.download_label.set_text(
                self.state.generate_download_text(self.awaited_browser),
            )

    async def download_browsers(self):
        """
        Download the missing browsers of the start.
        """
        for browser in self._list_missing_browsers():
            self.awaited_browser = browser
            self.show_download()
            try:
                await self.state.ensure_browser(browser)

            except DOWNLOAD_ERRORS as error:
                title: str = BROWSER_TITLE_BY_KIND[browser]
                raise AiUnavailableError(f'{title} did not download: {error}') from error

            finally:
                self.awaited_browser = None
                self.show_download()

    def _stop_download(self):
        """
        Stop the download that the start waits for.
        """
        if self.awaited_browser:
            self.state.cancel_download(self.awaited_browser)

    def refresh(self):
        """
        Show the lists, the profiles and the proxies that runs and other pages have changed.
        """
        self.save()
        self._sort_profiles()
        # Workaround: a profile with a new name is no step for Undo of the person.
        self.saves.accept({'profile_ids'})
        self.places.refresh()
        self._show_runs()

    def _show_prompt_hints(self):
        """
        Show the examples until the person writes, and the made up address that an example leaves.
        """
        prompt: str = self.task.prompt.strip()
        prompts: set[str] = {'', *(example.prompt for example in TASK_EXAMPLES)}
        self.example_box.set_visibility(prompt in prompts)
        site: re.Match[str] | None = re.search(MADE_UP_SITE_PATTERN, prompt)
        self.site_label.set_text(say(MADE_UP_SITE_TEXT, site=site.group()) if site else '')

    def _set_name(self, event: ValueChangeEventArguments):
        """
        Remember the name of the task.
        """
        self.task.name = (event.value or '').strip()

    def _set_prompt(self, event: ValueChangeEventArguments):
        """
        Remember the prompt and show the fields of its values.
        """
        self.task.prompt = event.value or ''
        self.values.refresh()
        self.places.show_names()
        self._show_prompt_hints()

    def _take_example(self, example: TaskExample):
        """
        Put the text and the values of an example into the task.
        """
        if example.needs_own_profiles:
            self.places.show_own()
        for name in ValueBook.list_names(example.prompt):
            kind: ValueKind = example.kind_by_name.get(name, ValueKind.OWN)
            self.task.source_by_name[name] = ValueSource(kind=kind)
            # The example before this one can have left 'ann@mail.example' here.
            for row_id in self.task.row_ids:
                self.task.set_typed_text(
                    row_id=row_id,
                    name=name,
                    text=example.text_by_name.get(name, ''),
                )
        self.prompt_input.set_value(example.prompt)

    def _add_name(self):
        """
        Add the field for the name of the task.
        """
        name_input: ui.input = ui.input(
            value=self.task.name,
            placeholder=say('Name (optional)'),
            on_change=self._set_name,
        )
        name_input.props('outlined dense maxlength=80')
        PropertySheet.name_control(name_input, say('Name of the task'))

    def _add_prompt(self):
        """
        Add the field for the request with examples and the values of its text.
        """
        with ui.element('div').classes('prompt'):
            with ui.element('div').classes('prompt-head'):
                if self.has_steps:
                    PropertySheet.add_title(say('2. Say what to do'))
                else:
                    self._add_name()
                with ui.element('div').classes('sheet-line') as self.save_box:
                    self.save_status = SaveStatus(self.saves)
                    self.save_status.render()
            self.prompt_input = ui.textarea(
                value=self.task.prompt,
                placeholder=say(TASK_PLACEHOLDER),
                on_change=self._set_prompt,
            )
            self.prompt_input.props('outlined dense autogrow input-style="min-height: 100px"')
            self.prompt_input.classes('w-full')
            PropertySheet.name_control(self.prompt_input, say('What to do'))
            self.site_label = ui.label().classes('hint warn')
            with ui.element('div').classes('sheet-line tag-links') as self.example_box:
                ui.label(say('Examples:')).classes('hint')
                has_profiles: bool = bool(self.store.profile_by_id)
                for example in TASK_EXAMPLES:
                    if example.needs_own_profiles and not has_profiles:
                        continue

                    Buttons.link(
                        say(example.title),
                        on_click=partial(self._take_example, example),
                    )
            ui.label(say(TASK_VALUES_HINT)).classes('hint')
        self.values.render(self.task)
        self._show_prompt_hints()

    def _set_parallel(self, event: ValueChangeEventArguments):
        """
        Remember how many runs work at once.
        """
        if event.value and 1 <= event.value <= 50:
            self.task.parallel = int(event.value)

    def _set_headless(self, event: ValueChangeEventArguments):
        """
        Remember whether the browsers have windows.
        """
        self.task.is_headless = event.value
        self._show_window()

    def _set_after_run(self, event: ValueChangeEventArguments):
        """
        Remember what happens to a browser after its run.
        """
        self.task.after_run = AfterRun(event.value)

    def show_refusal(self, text: str):
        """
        Show beside the button why the task does not start, until the person changes the form.
        """
        self.refused_text = self.task.model_dump_json() if text else ''
        self.refusal_label.set_text(say_finished(text))
        self.refusal_label.set_visibility(bool(text))

    def show_saves(self):
        """
        Show that the task is saved, a new one without a text is not.
        """
        self.save_status.show()
        self.save_box.set_visibility(
            bool(self.task.prompt.strip())
            and bool(self._find_saved() or self.saves.error),
        )

    def save(self):
        """
        Save what the person has changed since the last time.
        """
        text: str = self.task.model_dump_json()
        if self.refused_text and text != self.refused_text:
            self.show_refusal('')
        is_new: bool = not self._find_saved()
        # Another tab of the app can have the same task open: an untouched form writes nothing.
        self.saves.flush()
        if is_new:
            self.saves.steps.clear()

    def is_outdated(self) -> bool:
        """
        Check if another tab has changed the task since this form has shown or saved it.
        """
        # Trap: 'save_form' puts a new object in place of the task, runs write into the old one.
        return self._find_saved() is not self.seen_task

    def _add_run_rows(self):
        """
        Add how the browsers run.
        """
        with PropertySheet.add_row(say('At once')) as self.parallel_row:
            parallel_input: ui.number = ui.number(
                value=self.task.parallel,
                min=1,
                max=50,
                format='%d',
                on_change=self._set_parallel,
            )
            parallel_input.props('outlined dense').classes('ai-number')
            PropertySheet.name_control(parallel_input, say('Runs at once'))
            ui.label(say(AT_ONCE_HINT)).classes('hint')
        with PropertySheet.add_row(say('Window')):
            ui.switch(
                say('Work without a window'),
                value=self.task.is_headless,
                on_change=self._set_headless,
            ).props('dense')
            self.window_label = ui.label().classes('hint warn')
        with PropertySheet.add_row(say('After it')) as self.after_row:
            after_select: ui.select = ui.select(
                say_titles(AFTER_RUN_TITLES),
                value=self.task.after_run.value,
                on_change=self._set_after_run,
            )
            after_select.props('outlined dense options-dense')
            PropertySheet.name_control(
                after_select,
                say('What happens to the browser after the run'),
            )
            ui.label(say(AFTER_RUN_HINT)).classes('hint')
        self.plan.render(self.task)

    def show_starting(self, pressed_button: ui.button | None):
        """
        Show that a start goes on, a second click would start the task twice.
        """
        self.is_starting = pressed_button is not None
        if self.is_starting:
            self.show_refusal('')
        for button in (self.start_button, self.trial_button):
            button.set_enabled(pressed_button is None)
            if button is pressed_button:
                button.props('loading')
            else:
                button.props(remove='loading')

    def _add_ai_step(self):
        """
        Add what the page does and the connection of an AI as the first step.
        """
        ui.label(say(TASKS_TEXT))
        with ui.element('div'):
            PropertySheet.add_title(say('1. Connect an AI'))
            ui.label(say(AI_STEP_TEXT)).classes('hint')
            if self.on_connect_agent:
                with ui.element('div').classes('hint-line'):
                    ui.label(say(OWN_AGENT_TEXT)).classes('hint')
                    Buttons.link(say('Connect it instead'), on_click=self.on_connect_agent)
        with ui.element('div').classes('sheet'):
            self.source_field.render()

    def render(
        self,
        task: AiTask,
        left_out_ids: Sequence[str],
        past_runs: Sequence[AiRun],
    ):
        """
        Add the fields of a task to the current container, in three steps before the first run.
        """
        # A task from another computer can ask for abs, which has no build for this one.
        if task.new_profiles.browser is BrowserKind.ABS and not self.state.is_abs_available():
            task.new_profiles.browser = self.state.determine_default_browser()
        is_other: bool = task is not self.task
        self.task = task
        self.seen_task = self._find_saved()
        self.left_out_ids = left_out_ids
        self.awaited_browser = None
        self._sort_profiles()
        if is_other:
            self.saves = self._create_saves()
            self.saves.accept()
        self.start_button = None
        has_ai: bool = bool(self.store.settings.ai_sources)
        self.has_steps = not (has_ai and self.service.run_by_id)
        if self.has_steps:
            self._add_ai_step()
        self._add_prompt()
        with ui.element('div').classes('sheet'):
            if self.has_steps:
                PropertySheet.add_title(say('3. Start'))
            self.places.render(task=task, past_runs=past_runs)
        self.values.table.render(task)
        with ui.element('div').classes('sheet'):
            if not self.has_steps:
                self.source_field.render()
            self._add_run_rows()
        self.show_saves()

    def render_start(self, on_start: Callable[..., object]) -> ui.element:
        """
        Add the bar that starts the task, with what the start leaves out or waits for.
        """
        with ui.element('div').classes('start-bar') as bar:
            self.start_button = Buttons.primary(
                say('task|Start'),
                on_click=partial(on_start, is_trial=False),
                icon='play_arrow',
            )
            self.trial_button = Buttons.default(
                say('Try one first'),
                on_click=partial(on_start, is_trial=True),
            )
            self.trial_button.props['title'] = say(TRIAL_HINT)
            self.refusal_label = ui.label().classes('hint bad').props('role=alert')
            self.refusal_label.set_visibility(False)
            with ui.element('div').classes('sheet-line hint') as self.left_out_box:
                self.left_out_label = ui.label()
                Buttons.link(say('Include them'), on_click=self._include_all)
            with ui.element('div').classes('sheet-line hint') as self.download_box:
                self.download_label = ui.label().props('role=status')
                Buttons.link(say('Stop'), on_click=self._stop_download)
        self._show_runs()
        self.show_download()
        background_tasks.create(self.show_sources())

        return bar
