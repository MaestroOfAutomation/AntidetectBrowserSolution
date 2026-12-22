import re
from collections.abc import Callable
from functools import partial

from nicegui import background_tasks, ui
from nicegui.events import ValueChangeEventArguments

from antidetect.ai.five_sim import FiveSimError
from antidetect.ai.model import ModelError
from antidetect.ai.service import AiService, AiUnavailableError
from antidetect.ai.structures import (
    AfterRun,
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
from antidetect.browser import ChromeSetup
from antidetect.constants import HEADLESS_TRACE_WARNING, NEW_PROFILE_ID
from antidetect.gui.ai_settings import ModelField, SourceDialog
from antidetect.gui.constants import (
    AFTER_RUN_TITLES,
    BROWSER_TITLE_BY_KIND,
    CARD_WARNING,
    CODE_HINT,
    CODE_NAME_PATTERN,
    FINGERPRINT_PLATFORM_TITLE_BY_NAME,
    LIST_PART_TITLES,
    NEW_PROFILES_HINT,
    NUMBER_RUNS_HINT,
    OWN_PROFILES_HINT,
    PASSWORD_HINT,
    PHONE_NAME_PATTERN,
    PLACE_TITLES,
    TASK_PLACEHOLDER,
    TASK_VALUES_HINT,
    VALUE_KIND_TITLES,
    WINDOWLESS_PROFILES_TEXT,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.number_panel import NumberPanel
from antidetect.gui.proxy_field import ProxyActions
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Buttons, PropertySheet, Segments
from antidetect.store import Store
from antidetect.structures import AiSource, BrowserKind, FingerprintPlatform, Profile


class ValueFields:
    """
    Values of a task: typed, from a list, made by the AI, random passwords or from 5sim.
    """

    def __init__(self, service: AiService, store: Store, on_new_list: Callable[[], object]):
        self.service: AiService = service
        self.store: Store = store
        self.on_new_list: Callable[[], object] = on_new_list
        self.number_panel: NumberPanel = NumberPanel(service=service, on_choose=self._take_number)
        self.task: AiTask = AiTask()
        self.shown_state: tuple[object, ...] = ()
        self.box: ui.element | None = None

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

    def _list_kind_names(self, kind: ValueKind) -> list[str]:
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
        if self._list_kind_names(kind):
            return

        for name in self._list_kind_names(ValueKind.OWN):
            is_typed: bool = any(
                texts.get(name)
                for texts in self.task.text_by_name_by_profile.values()
            )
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
        self.refresh()
        if kind is ValueKind.NUMBER and not self.task.number.is_complete:
            self._open_panel()

    def _take_number(self, choice: NumberChoice):
        """
        Remember the number that the person has chosen.
        """
        self.task.number = choice
        self.refresh()

    def _set_text(self, profile_id: str, name: str, event: ValueChangeEventArguments):
        """
        Remember a typed value.
        """
        self.task.text_by_name_by_profile.setdefault(profile_id, {})[name] = event.value or ''

    def _add_typed(self, name: str):
        """
        Add a field for each profile that a value is typed for.
        """
        profile_ids: list[str] = self.task.typed_ids
        if not profile_ids:
            ui.label('Choose the profiles below, each gets its own field.').classes('hint line')

        for profile_id in profile_ids:
            with ui.element('div').classes('typed-line'):
                if len(profile_ids) > 1:
                    ui.label(self.store.get_profile(profile_id).name).classes('hint cut')
                texts: dict[str, str] = self.task.text_by_name_by_profile.get(profile_id, {})
                text_input: ui.input = ui.input(
                    value=texts.get(name, ''),
                    on_change=partial(self._set_text, profile_id, name),
                )
                text_input.props('outlined dense autocomplete=off spellcheck=false')
                PropertySheet.name_control(text_input, name)
                if ValueBook.is_secret_name(name) and not ValueBook.is_card_name(name):
                    Buttons.icon(
                        icon='casino',
                        label='Generate a password',
                        on_click=partial(self._fill_password, name, text_input),
                    )
        if self.task.uses_new_profiles and self.task.new_profiles.count > 1:
            ui.label('The same for all new profiles.').classes('hint')

    def _fill_password(self, name: str, text_input: ui.input):
        """
        Put a new password into a field.
        """
        text_input.set_value(PasswordMaker.make(self._get_source(name)))

    def _add_list(self, name: str):
        """
        Add the choice of a list and of the part of its lines.
        """
        list_names: list[str] = self.service.lists.list_names()
        if self._get_source(name).list_name not in list_names:
            self._fit_list(name=name, list_name=list_names[0] if list_names else '')
        # The list was empty when it was chosen: its lines show only now that they have parts.
        elif not self._get_source(name).line_format.separator:
            self._fit_list(name=name, list_name=self._get_source(name).list_name)
        source: ValueSource = self._get_source(name)
        if not list_names:
            with ui.element('div').classes('sheet-line'):
                Buttons.default('New list…', on_click=self.on_new_list)
                ui.label('No lists yet.').classes('hint')
            return

        with ui.element('div').classes('typed-line'):
            list_select: ui.select = ui.select(
                list_names,
                value=source.list_name,
                on_change=partial(self._pick_list, name),
            )
            list_select.props('outlined dense options-dense')
            PropertySheet.name_control(list_select, f'List for {name}')
            part_select: ui.select = ui.select(
                LIST_PART_TITLES,
                value=source.part,
                on_change=partial(self._pick_part, name),
            )
            part_select.props('outlined dense options-dense')
            PropertySheet.name_control(part_select, f'Part of the line for {name}')
        self._add_list_state(source)

    def _add_list_state(self, source: ValueSource):
        """
        Add how many lines are left and what the next run gets: '6 left, next: ann@mail.example'.
        """
        lines: list[str] = self.service.lists.list_usable(
            list_name=source.list_name,
            parts=[source.part],
            line_format=source.line_format,
        )
        if len(lines) < self.task.run_count:
            ui.label(f'{len(lines)} left, {self.task.run_count} needed.').classes('hint bad')
            return

        text: str = self.service.lists.get_part(
            line=lines[0],
            part=source.part,
            line_format=source.line_format,
        )
        ui.label(f'{len(lines)} left, next: {text}').classes('hint cut')

    def _fit_list(self, name: str, list_name: str):
        """
        Take a value from a list, from the first part of 'ann@mail.example:password' lines.
        """
        lines: list[str] = self.service.lists.read(list_name) if list_name else []
        line_format: LineFormat = self.service.lists.determine_format(lines)
        part: int = 0
        if line_format.separator:
            part = 2 if ValueBook.is_secret_name(name) else 1
        self._change(
            name=name,
            changes={'list_name': list_name, 'line_format': line_format, 'part': part},
        )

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
            example_label.set_text(str(error))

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
                placeholder='A random home address in London',
                on_change=lambda event: self._change(
                    name=name,
                    changes={'wish': event.value or ''},
                ),
            )
            wish_input.props('outlined dense')
            PropertySheet.name_control(wish_input, f'What {name} is')
            example_button: ui.button = Buttons.default('Example')
        example_label: ui.label = ui.label('Another one for each run.').classes('hint')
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
            for title, field_name, length in (
                ('from', 'length', source.length),
                ('to', 'max_length', source.max_length),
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
                PropertySheet.name_control(length_input, f'Length of {name}, {title}')
            symbols_input: ui.input = ui.input(
                value=source.symbols,
                placeholder='none',
                prefix='Symbols',
                on_change=partial(self._set_symbols, name),
            )
            symbols_input.props('outlined dense autocomplete=off spellcheck=false')
            PropertySheet.name_control(symbols_input, f'Symbols of {name}')
            symbols_input.on(
                'blur',
                lambda: symbols_input.set_value(self._get_source(name).symbols),
            )
        ui.label(PASSWORD_HINT).classes('hint')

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
            text: str = str(error)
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
        with ui.element('div').classes('typed-line'):
            number_button: ui.button = Buttons.default(
                choice.title if choice.is_complete else 'Choose a number…',
                on_click=self._open_panel,
                icon='sim_card',
            )
            PropertySheet.name_control(number_button, f'Number for {name}: {choice.title}')
        if not choice.is_complete:
            return

        price_label: ui.label = ui.label().classes('hint')
        background_tasks.create(self._show_price(price_label))
        if self.task.run_count > 1:
            ui.label(NUMBER_RUNS_HINT).classes('hint')

    def _add_code(self, name: str):
        """
        Add which number a code comes to.
        """
        number_names: list[str] = self._list_kind_names(ValueKind.NUMBER)
        if number_names:
            ui.label(CODE_HINT.format(number=number_names[0])).classes('hint line')
        else:
            ui.label('Choose «5sim number» for the phone number too.').classes('hint bad line')

    def _generate_state(self) -> tuple[object, ...]:
        """
        Return everything that the fields show.
        """
        names: list[str] = ValueBook.list_names(self.task.prompt)

        return (
            names,
            list(self.task.typed_ids),
            self.task.run_count,
            [
                (
                    self._get_source(name).kind,
                    self._get_source(name).list_name,
                    self._get_source(name).part,
                )
                for name in names
            ],
            self.task.number,
            {
                list_name: self.service.lists.read(list_name)
                for list_name in self.service.lists.list_names()
            },
        )

    def refresh(self):
        """
        Show the fields of the values when something that they depend on has changed.
        """
        # Typing goes on in the prompt: the fields change only with their names.
        if self._generate_state() == self.shown_state:
            return

        self.box.clear()
        add_by_kind: dict[ValueKind, Callable[[str], None]] = {
            ValueKind.OWN: self._add_typed,
            ValueKind.LIST: self._add_list,
            ValueKind.MADE: self._add_made,
            ValueKind.PASSWORD: self._add_password,
            ValueKind.NUMBER: self._add_number,
            ValueKind.CODE: self._add_code,
        }
        with self.box:
            for name in ValueBook.list_names(self.task.prompt):
                with PropertySheet.add_row(name), ui.element('div').classes('value-row'):
                    kind_select: ui.select = ui.select(
                        VALUE_KIND_TITLES,
                        value=self._get_source(name).kind.value,
                        on_change=partial(self._pick_kind, name),
                    )
                    kind_select.props('outlined dense options-dense')
                    PropertySheet.name_control(kind_select, f'Where {name} comes from')
                    with ui.element('div').classes('value-fields'):
                        add_by_kind[self._get_source(name).kind](name)
                        if ValueBook.is_card_name(name):
                            ui.label(CARD_WARNING).classes('hint warn')
        # A list that was just chosen gets its part while its fields are drawn.
        self.shown_state = self._generate_state()

    def render(self, task: AiTask):
        """
        Add the values of a task to the current container.
        """
        self.task = task
        self.shown_state = ()
        self.box = ui.element('div').classes('sheet')
        self.refresh()


class PlaceFields:
    """
    Where a task runs: in profiles that the start creates or in those that are there.
    """

    def __init__(self, state: GuiState, on_change: Callable[[], object]):
        self.state: GuiState = state
        self.store: Store = state.manager.store
        self.on_change: Callable[[], object] = on_change
        self.proxy_actions: ProxyActions = ProxyActions(state)
        self.task: AiTask = AiTask()
        self.box: ui.element | None = None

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
        if event.value and 1 <= event.value <= 500:
            self._change({'count': int(event.value)})

    def _set_profiles(self, event: ValueChangeEventArguments):
        """
        Remember the chosen profiles.
        """
        self.task.profile_ids = list(event.value)
        self.on_change()

    def _pick_place(self, place: str):
        """
        Run in new profiles or in own ones.
        """
        self.task.uses_new_profiles = place == NEW_PROFILE_ID
        self._show()
        self.on_change()

    def _pick_browser(self, event: ValueChangeEventArguments):
        """
        Take another browser, only abs shows another system.
        """
        self._change({'browser': BrowserKind(event.value)})
        self._show()

    def _add_new(self):
        """
        Add the fields of the profiles that the start creates.
        """
        plan: NewProfiles = self.task.new_profiles
        with PropertySheet.add_row('How many'):
            with ui.element('div').classes('typed-line'):
                count_input: ui.number = ui.number(
                    value=plan.count,
                    min=1,
                    max=500,
                    format='%d',
                    on_change=self._set_count,
                )
                count_input.props('outlined dense').classes('ai-number')
                PropertySheet.name_control(count_input, 'How many profiles')
                name_input: ui.input = ui.input(
                    value=plan.name,
                    on_change=lambda event: self._change({'name': event.value or ''}),
                )
                name_input.props('outlined dense prefix=Name')
                PropertySheet.name_control(name_input, 'Name of the profiles')
            ui.label(NEW_PROFILES_HINT).classes('hint')
        with PropertySheet.add_row('Browser'), ui.element('div').classes('typed-line'):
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
            PropertySheet.name_control(browser_select, 'Browser')
            if plan.browser is BrowserKind.ABS:
                system_select: ui.select = ui.select(
                    FINGERPRINT_PLATFORM_TITLE_BY_NAME,
                    value=plan.platform.value if plan.platform else '',
                    on_change=lambda event: self._change({
                        'platform': FingerprintPlatform(event.value) if event.value else None,
                    }),
                )
                system_select.props('outlined dense options-dense')
                PropertySheet.name_control(system_select, 'System that sites see')
        with PropertySheet.add_row('Proxy'):
            proxy_select: ui.select = ui.select(
                self.proxy_actions.generate_options(plan.proxy),
                value=plan.proxy,
                with_input=True,
                on_change=lambda event: self._change({'proxy': event.value or ''}),
            )
            proxy_select.props('outlined dense options-dense')
            PropertySheet.name_control(proxy_select, 'Proxy of the new profiles')

    def _add_own(self):
        """
        Add the choice of the profiles that are there.
        """
        name_by_id: dict[str, str] = {
            profile_id: profile.name
            for profile_id, profile in self.store.profile_by_id.items()
        }
        self.task.profile_ids = [
            profile_id
            for profile_id in self.task.profile_ids
            if profile_id in name_by_id
        ]
        with PropertySheet.add_row('Profiles'):
            profile_select: ui.select = ui.select(
                name_by_id,
                value=self.task.profile_ids,
                multiple=True,
                with_input=True,
                on_change=self._set_profiles,
            )
            profile_select.props('outlined dense options-dense use-chips')
            PropertySheet.name_control(profile_select, 'Profiles')
            self._add_tag_links(profile_select)
            ui.label(OWN_PROFILES_HINT).classes('hint')

    def _add_tag_links(self, profile_select: ui.select):
        """
        Add links that choose all profiles or those with a tag.
        """
        ids_by_title: dict[str, list[str]] = {'All': list(self.store.profile_by_id)}
        for profile_id, profile in self.store.profile_by_id.items():
            for tag in profile.tags:
                ids_by_title.setdefault(tag, []).append(profile_id)
        if len(ids_by_title['All']) < 2:
            return

        with ui.element('div').classes('sheet-line tag-links'):
            for title, profile_ids in ids_by_title.items():
                Buttons.link(
                    f'{title} {len(profile_ids)}',
                    on_click=partial(profile_select.set_value, profile_ids),
                )
            Buttons.link('None', on_click=partial(profile_select.set_value, []))

    def _show(self):
        """
        Show the fields of the picked place.
        """
        self.box.clear()
        with self.box:
            if self.task.uses_new_profiles:
                self._add_new()
            else:
                self._add_own()

    def render(self, task: AiTask):
        """
        Add the fields to the current container.
        """
        self.task = task
        with PropertySheet.add_row('Run in'):
            Segments(
                titles=PLACE_TITLES,
                on_pick=self._pick_place,
                label='Where to run',
            ).render(NEW_PROFILE_ID if task.uses_new_profiles else 'own')
        self.box = ui.element('div').classes('sheet')
        self._show()


class TaskForm:
    """
    Request of a person with the AI, the profiles and the values.
    """

    def __init__(self, state: GuiState, on_new_list: Callable[[], object]):
        self.state: GuiState = state
        self.service: AiService = state.ai
        self.store: Store = state.manager.store
        self.model_field: ModelField = ModelField(service=state.ai, on_pick=self._set_model)
        self.source_dialog: SourceDialog = SourceDialog(
            service=state.ai,
            on_save=self._take_source,
        )
        self.values: ValueFields = ValueFields(
            service=state.ai,
            store=self.store,
            on_new_list=on_new_list,
        )
        self.places: PlaceFields = PlaceFields(state=state, on_change=self._show_runs)
        self.task: AiTask = AiTask()
        self.kept_text: str = ''
        self.window_label: ui.label | None = None
        self.after_row: ui.element | None = None
        self.source_select: ui.select | None = None
        self.model_box: ui.element | None = None
        self.parallel_row: ui.element | None = None
        self.start_button: ui.button | None = None

    def generate_task(self) -> AiTask:
        """
        Generate a new task with the AI, the kind of profiles and the number of the last one.
        """
        tasks: list[AiTask] = self.service.list_tasks()
        if tasks:
            return AiTask(
                number=tasks[0].number.model_copy(),
                source_id=tasks[0].source_id,
                model=tasks[0].model,
                parallel=tasks[0].parallel,
                is_headless=tasks[0].is_headless,
                after_run=tasks[0].after_run,
                uses_new_profiles=tasks[0].uses_new_profiles,
                new_profiles=tasks[0].new_profiles.model_copy(update={'count': 1}),
            )

        return AiTask(
            uses_new_profiles=not self.store.list_profiles(),
            new_profiles=NewProfiles(browser=self.state.determine_default_browser()),
        )

    def _set_model(self, model: str):
        """
        Remember the model of the task.
        """
        self.task.model = model

    async def _take_source(self, source: AiSource):
        """
        Choose the AI that was just connected.
        """
        self.task.source_id = source.source_id
        self.task.model = source.model
        await self.show_sources()

    async def _pick_source(self, event: ValueChangeEventArguments):
        """
        Take another AI with its usual model.
        """
        source: AiSource | None = self.service.find_source(event.value or '')
        if source and source.source_id != self.task.source_id:
            await self._take_source(source)

    async def show_sources(self):
        """
        Show the connected AIs, the first one is chosen when nothing is.
        """
        sources: list[AiSource] = self.store.settings.ai_sources
        source: AiSource | None = self.service.find_source(self.task.source_id)
        if not source and sources:
            source = sources[0]
            self.task.source_id = source.source_id
            self.task.model = source.model
        self.source_select.set_options(
            {source.source_id: source.name for source in sources},
            value=source.source_id if source else None,
        )
        self.source_select.set_visibility(bool(sources))
        self.model_box.set_visibility(bool(sources))
        await self.model_field.show(source=source, model=self.task.model)

    def _generate_window_text(self) -> str:
        """
        Generate the warning about browsers that sites recognize without a window.
        """
        if not self.task.is_headless:
            return ''

        profiles: list[Profile] = [
            profile
            for profile_id, profile in self.store.profile_by_id.items()
            if profile_id in self.task.profile_ids
        ]
        if self.task.uses_new_profiles:
            profiles = [Profile(name='', browser=self.task.new_profiles.browser)]
        setup: ChromeSetup = ChromeSetup(self.store.settings)
        names: list[str] = [
            profile.name
            for profile in profiles
            if not setup.is_headless_hidden(profile)
        ]
        if not names:
            return ''

        if len(names) == len(profiles):
            return HEADLESS_TRACE_WARNING

        return WINDOWLESS_PROFILES_TEXT.format(names=Formatter.names(names))

    def _show_window(self):
        """
        Show what the choice of the window leads to.
        """
        text: str = self._generate_window_text()
        self.window_label.set_text(text)
        self.window_label.set_visibility(bool(text))
        self.after_row.set_visibility(not self.task.is_headless)

    def _show_runs(self):
        """
        Show what the start does after a change of the profiles.
        """
        # The fields of the place are drawn before those below them.
        if not self.start_button:
            return

        self.values.refresh()
        self._show_window()
        count: int = self.task.run_count
        self.parallel_row.set_visibility(count > 1)
        self.start_button.set_text(f'Start {count} runs' if count > 1 else 'Start')

    def _set_prompt(self, event: ValueChangeEventArguments):
        """
        Remember the prompt and show the fields of its values.
        """
        self.task.prompt = event.value or ''
        self.values.refresh()

    def _add_ai_rows(self):
        """
        Add the choice of the AI and then of its model.
        """
        with PropertySheet.add_row('AI'), ui.element('div').classes('typed-line'):
            self.source_select = ui.select({}, on_change=self._pick_source)
            self.source_select.props('outlined dense options-dense')
            PropertySheet.name_control(self.source_select, 'AI')
            Buttons.default(
                'Connect an AI…',
                on_click=partial(self.source_dialog.show, None),
            )
        with PropertySheet.add_row('Model') as self.model_box:
            self.model_field.render()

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

    def save(self):
        """
        Save what the person has changed since the last time.
        """
        text: str = self.task.model_dump_json()
        # Another tab of the app can have the same task open: an untouched form writes nothing.
        if text != self.kept_text and self.task.prompt.strip():
            self.kept_text = text
            self.service.save_form(self.task)

    def _add_run_rows(self):
        """
        Add how the browsers run.
        """
        with PropertySheet.add_row('At once') as self.parallel_row:
            parallel_input: ui.number = ui.number(
                value=self.task.parallel,
                min=1,
                max=50,
                format='%d',
                on_change=self._set_parallel,
            )
            parallel_input.props('outlined dense').classes('ai-number')
            PropertySheet.name_control(parallel_input, 'Runs at once')
            ui.label('A run that waits for you gives its place to the next one.').classes('hint')
        with PropertySheet.add_row('Window'):
            ui.switch(
                'Work without a window',
                value=self.task.is_headless,
                on_change=self._set_headless,
            ).props('dense')
            self.window_label = ui.label().classes('hint warn')
        with PropertySheet.add_row('After it') as self.after_row:
            after_select: ui.select = ui.select(
                AFTER_RUN_TITLES,
                value=self.task.after_run.value,
                on_change=self._set_after_run,
            )
            after_select.props('outlined dense options-dense')
            PropertySheet.name_control(after_select, 'What happens to the browser after the run')

    def render(self, task: AiTask, on_start: Callable[[], object]):
        """
        Add the fields of a task to the current container.
        """
        # A task from another computer can ask for abs, which has no build for this one.
        if task.new_profiles.browser is BrowserKind.ABS and not self.state.is_abs_available():
            task.new_profiles.browser = self.state.determine_default_browser()
        self.task = task
        self.kept_text = task.model_dump_json()
        self.start_button = None
        prompt_input: ui.textarea = ui.textarea(
            value=task.prompt,
            placeholder=TASK_PLACEHOLDER,
            on_change=self._set_prompt,
        )
        prompt_input.props('outlined dense autogrow input-style="min-height: 100px"')
        prompt_input.classes('w-full')
        PropertySheet.name_control(prompt_input, 'What to do')
        ui.label(TASK_VALUES_HINT).classes('hint')
        self.values.render(task)
        with ui.element('div').classes('sheet'):
            self.places.render(task)
        with ui.element('div').classes('sheet'):
            self._add_ai_rows()
            self._add_run_rows()
        self.start_button = Buttons.primary('Start', on_click=on_start, icon='play_arrow')
        self._show_runs()
        background_tasks.create(self.show_sources())
