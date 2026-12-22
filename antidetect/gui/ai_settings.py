from collections.abc import Awaitable, Callable
from functools import partial
from urllib.parse import urlsplit

from nicegui import ui
from nicegui.events import ValueChangeEventArguments

from antidetect.ai.constants import AI_PROVIDER_BY_NAME, RECOMMENDED_MODELS
from antidetect.ai.five_sim import FiveSimError
from antidetect.ai.model import ModelError
from antidetect.ai.service import AiService
from antidetect.ai.structures import AiProvider, ModelCheck, ModelInfo
from antidetect.constants import CONTAINER_COMPUTER_HOST, LOCAL_HOSTS
from antidetect.gui.constants import (
    AI_KEY_DROPPED_TEXT,
    AI_KEY_HINT,
    AI_LOCAL_MISSING_TEXT,
    AI_LOCAL_TEXT,
    AI_OTHER_TEXT,
    AI_PROVIDER_TITLES,
    AI_SOURCES_HINT,
    FIVE_SIM_KEY_URL,
    FIVE_SIM_NUMBER_ROWS,
    FIVE_SIM_TASK_HINT,
    FIVE_SIM_TEXT,
    WHOLE_AI_FIELDS,
)
from antidetect.gui.state import GuiState
from antidetect.gui.structures import NumberRow
from antidetect.gui.widgets import Buttons, ConfirmDialog, PropertySheet, Segments
from antidetect.store import Store
from antidetect.structures import AiSource


class ModelField:
    """
    Choice of a model of one connected AI, with the price and the privacy of each.
    """

    def __init__(self, service: AiService, on_pick: Callable[[str], object]):
        self.service: AiService = service
        self.on_pick: Callable[[str], object] = on_pick
        self.source: AiSource | None = None
        self.model: str = ''
        self.is_loaded: bool = False
        self.select: ui.select | None = None
        self.problem_label: ui.label | None = None

    @staticmethod
    def format_cost(cost_usd: float) -> str:
        """
        Return a price: 0.0021 -> '$0.002', 0.4 -> '$0.40', 0.0002 -> 'under $0.001'.
        """
        if 0 < cost_usd < 0.0005:
            return 'under $0.001'

        return f'${cost_usd:.2f}' if cost_usd >= 0.1 else f'${cost_usd:.3f}'

    @classmethod
    def _generate_title(cls, model: ModelInfo) -> str:
        """
        Generate the line of a model: 'Qwen 4 · about $0.003 a task · private'.
        """
        parts: list[str] = [model.name]
        if model.task_cost_usd == 0:
            parts.append('free')
        elif model.task_cost_usd is not None:
            parts.append(f'about {cls.format_cost(model.task_cost_usd)} a task')
        if model.is_private:
            parts.append('private')
        if model.model_id in RECOMMENDED_MODELS:
            parts.append('recommended')

        return ' · '.join(parts)

    def _pick(self, event: ValueChangeEventArguments):
        """
        Report the chosen model.
        """
        if event.value and event.value != self.model:
            self.model = event.value
            self.on_pick(event.value)

    async def load(self):
        """
        Show the models of the AI, the first one is chosen when nothing is.
        """
        source: AiSource | None = self.source
        if not source or not source.url:
            return

        try:
            models: list[ModelInfo] = await self.service.fetch_models(source)

        except ModelError as error:
            if not self.problem_label.is_deleted:
                self.problem_label.set_text(str(error))
            return

        # Another AI was chosen, or the page was closed, while this one answered.
        if source is not self.source or self.select.is_deleted:
            return

        self.problem_label.set_text('')
        self.is_loaded = True
        title_by_id: dict[str, str] = {
            model.model_id: self._generate_title(model)
            for model in models
        }
        if self.model:
            title_by_id.setdefault(self.model, self.model)
        self.select.set_options(
            title_by_id,
            value=self.model or next(iter(title_by_id), None),
        )

    async def _load_opened(self):
        """
        Show the models once the person opens the list.
        """
        if not self.is_loaded:
            await self.load()

    async def show(self, source: AiSource | None, model: str):
        """
        Show the models of another AI.
        """
        self.source = source
        self.model = model
        self.is_loaded = False
        self.problem_label.set_text('')
        self.select.set_options({model: model} if model else {}, value=model or None)
        # Without a key nobody works with this AI yet: the app does not call it by itself.
        if source and self.service.generate_model(source, model=model).has_access:
            await self.load()

    def render(self):
        """
        Add the field to the current container.
        """
        self.select = ui.select({}, with_input=True, on_change=self._pick)
        self.select.props('outlined dense options-dense').classes('ai-model')
        PropertySheet.name_control(self.select, 'Model')
        self.problem_label = ui.label().classes('hint bad')
        self.select.on('focus', self._load_opened)


class SourceDialog:
    """
    Dialog that connects an AI: its provider, its key and the model that new tasks take.
    """

    def __init__(self, service: AiService, on_save: Callable[[AiSource], Awaitable[None]]):
        self.service: AiService = service
        self.on_save: Callable[[AiSource], Awaitable[None]] = on_save
        self.source: AiSource = AiSource(name='', url='')
        self.is_name_typed: bool = False
        self.model_field: ModelField = ModelField(
            service=service,
            on_pick=lambda model: self._change({'model': model}),
        )
        self.name_input: ui.input | None = None
        self.access_box: ui.element | None = None
        self.check_label: ui.label | None = None

    @staticmethod
    def determine_provider(url: str) -> str:
        """
        Return the name of the provider with an address.
        """
        for name, provider in AI_PROVIDER_BY_NAME.items():
            if provider.url == url:
                return name

        is_local: bool = urlsplit(url).hostname in LOCAL_HOSTS | {CONTAINER_COMPUTER_HOST}

        return 'local' if is_local else 'other'

    def _change(self, changes: dict[str, object]):
        """
        Change the source that is not saved yet.
        """
        self.source = self.source.model_copy(update=changes)

    def _show_check(self, text: str, is_ok: bool):
        """
        Show how a check went.
        """
        self.check_label.set_text(text)
        self.check_label.classes(replace='ok' if is_ok else 'bad')

    async def _show_models(self, model: str):
        """
        Show the models of the changed source.
        """
        self._change({'model': model})
        self.check_label.set_text('')
        await self.model_field.show(source=self.source, model=model)

    async def _pick_provider(self, provider_name: str):
        """
        Take the address of a provider.
        """
        provider: AiProvider | None = AI_PROVIDER_BY_NAME.get(provider_name)
        self._change({'url': provider.url if provider else '', 'key': ''})
        if not self.is_name_typed:
            self.name_input.set_value(AI_PROVIDER_TITLES[provider_name])
            self.is_name_typed = False
        self._show_access(provider_name)
        await self._show_models('')
        if provider_name == 'local':
            await self._find_local()

    async def _find_local(self):
        """
        Look for a model server on this computer.
        """
        url: str | None = await self.service.catalog.find_local_url()
        if not url:
            self._show_check(AI_LOCAL_MISSING_TEXT, is_ok=False)
            return

        self._change({'url': url})
        self._show_access('local')
        await self._show_models('')
        self._show_check(f'Found at {url}', is_ok=True)

    @staticmethod
    def _determine_origin(url: str) -> tuple[str, str]:
        """
        Return the part of an address that a key is for.
        """
        address = urlsplit(url)

        return address.scheme, address.netloc

    async def _set_key(self, event: ValueChangeEventArguments):
        """
        Take a typed key and show the models behind it.
        """
        self._change({'key': (event.value or '').strip()})
        if '://' in self.source.url:
            await self._show_models(self.source.model)

    async def _set_url(self, url_input: ui.input):
        """
        Take an address that the person has finished, the key of another host does not go there.
        """
        url: str = (url_input.value or '').strip()
        if url == self.source.url:
            return

        old_url: str = self.source.url
        self._change({'url': url})
        is_other_host: bool = self._determine_origin(url) != self._determine_origin(old_url)
        if self.source.key and is_other_host:
            self._change({'key': ''})
            self._show_access(self.determine_provider(url))
            self.model_field.source = None
            text: str = AI_KEY_DROPPED_TEXT.format(host=urlsplit(old_url).netloc)
            self._show_check(text, is_ok=False)
            return

        if '://' in url:
            await self._show_models(self.source.model)

    def _show_access(self, provider_name: str):
        """
        Show the address and the key that a provider needs.
        """
        is_local: bool = provider_name == 'local'
        self.access_box.clear()
        with self.access_box:
            if is_local or provider_name == 'other':
                with PropertySheet.add_row('Address'):
                    with ui.element('div').classes('typed-line'):
                        url_input: ui.input = ui.input(
                            value=self.source.url,
                            placeholder='https://api.example.com/v1',
                        )
                        url_input.props('outlined dense spellcheck=false')
                        # A half typed address can belong to somebody else.
                        url_input.on('blur', partial(self._set_url, url_input))
                        url_input.on('keydown.enter', partial(self._set_url, url_input))
                        PropertySheet.name_control(url_input, 'Address')
                        if is_local:
                            Buttons.default('Find it', on_click=self._find_local)
                    ui.label(AI_LOCAL_TEXT if is_local else AI_OTHER_TEXT).classes('hint')
            if is_local:
                return

            with PropertySheet.add_row('API key'):
                key_input: ui.input = ui.input(
                    value=self.source.key,
                    on_change=self._set_key,
                )
                key_input.props('outlined dense debounce=500 type=password autocomplete=off')
                PropertySheet.name_control(key_input, 'API key')
                with ui.element('div').classes('sheet-line hint'):
                    provider: AiProvider | None = AI_PROVIDER_BY_NAME.get(provider_name)
                    if provider:
                        ui.link(f'Create a key at {provider.title}', provider.key_url, new_tab=True)
                    ui.label(AI_KEY_HINT)

    async def _check(self, button: ui.button):
        """
        Let the model do a small task and show how it went.
        """
        if not self.service.generate_model(self.source, model=self.source.model).is_ready:
            self._show_check('Add the key and choose a model first.', is_ok=False)
            return

        button.props('loading')
        try:
            check: ModelCheck = await self.service.check_model(
                source=self.source,
                model=self.source.model,
            )

        except ModelError as error:
            self._show_check(str(error), is_ok=False)
            return

        finally:
            button.props(remove='loading')

        if not check.can_act:
            self._show_check('It answers, but not in the form that tasks need.', is_ok=False)
        elif not check.can_see:
            self._show_check('Works, but does not see pictures: it reads only texts.', is_ok=False)
        else:
            self._show_check(f'Works and sees pictures, {check.latency_s:.1f} s.', is_ok=True)

    def _set_name(self, event: ValueChangeEventArguments):
        """
        Take the name that the person has typed.
        """
        self.is_name_typed = True
        self._change({'name': event.value or ''})

    async def _save(self, dialog: ui.dialog):
        """
        Save the source and close the dialog.
        """
        if not self.service.generate_model(self.source, model=self.source.model).is_ready:
            self._show_check('Add the key and choose a model first.', is_ok=False)
            return

        name: str = self.source.name.strip() or urlsplit(self.source.url).hostname
        self._change({'name': name})
        self.service.save_source(self.source)
        dialog.close()
        await self.on_save(self.source)

    def show(self, source: AiSource | None):
        """
        Show the dialog for a new source or for a connected one.
        """
        self.source = source or AiSource(
            name=AI_PROVIDER_BY_NAME['venice'].title,
            url=AI_PROVIDER_BY_NAME['venice'].url,
        )
        self.is_name_typed = source is not None
        provider_name: str = self.determine_provider(self.source.url)
        with ui.dialog() as dialog, ui.card().props('flat').classes('dialog wide'):
            ui.label('Change the AI' if source else 'Connect an AI').classes('dialog-title')
            with ui.element('div').classes('sheet'):
                with PropertySheet.add_row('Provider'):
                    Segments(
                        titles=AI_PROVIDER_TITLES,
                        on_pick=self._pick_provider,
                        label='Provider',
                    ).render(provider_name)
                self.access_box = ui.element('div').classes('sheet')
                with PropertySheet.add_row('Model'):
                    self.model_field.render()
                    ui.label('A task can take another one.').classes('hint')
                with PropertySheet.add_row('Name'):
                    self.name_input = ui.input(value=self.source.name)
                    self.name_input.props('outlined dense')
                    self.name_input.on_value_change(self._set_name)
                    PropertySheet.name_control(self.name_input, 'Name')
                with PropertySheet.add_row(''), ui.element('div').classes('sheet-line'):
                    check_button: ui.button = Buttons.default('Check')
                    check_button.on_click(partial(self._check, check_button))
                    self.check_label = ui.label()
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet('Cancel', on_click=dialog.close)
                Buttons.primary('Save', on_click=partial(self._save, dialog))
        self._show_access(provider_name)
        dialog.on('hide', dialog.delete)
        dialog.open()
        with dialog:
            ui.timer(
                0.1,
                partial(self.model_field.show, source=self.source, model=self.source.model),
                once=True,
            )


class AiSettings:
    """
    Connected AIs, the limit of a run and the account of 5sim.
    """

    def __init__(self, state: GuiState):
        self.service: AiService = state.ai
        self.store: Store = state.manager.store
        self.source_dialog: SourceDialog = SourceDialog(
            service=state.ai,
            on_save=self._show_saved,
        )
        self.sources_box: ui.element | None = None
        self.sms_label: ui.label | None = None

    def _change(self, changes: dict[str, object]):
        """
        Save changed settings.
        """
        self.store.save_settings(self.store.settings.model_copy(update=changes))

    def _delete_source(self, source: AiSource):
        """
        Forget a connected AI.
        """
        self.service.delete_source(source.source_id)
        self.show_sources()

    def _ask_delete(self, source: AiSource):
        """
        Ask before a key goes.
        """
        ConfirmDialog.show(
            title=f'Delete {source.name}?',
            text='The app forgets its key. Tasks that use it ask for another AI.',
            button_title='Delete',
            on_confirm=partial(self._delete_source, source),
        )

    def show_sources(self):
        """
        Show the connected AIs.
        """
        self.sources_box.clear()
        with self.sources_box:
            for source in self.store.settings.ai_sources:
                with ui.element('div').classes('source-row'):
                    with ui.element('div').classes('source-text'):
                        ui.label(source.name).classes('name cut')
                        ui.label(source.model).classes('hint cut')
                    Buttons.quiet('Change', on_click=partial(self.source_dialog.show, source))
                    Buttons.icon(
                        icon='delete',
                        label=f'Delete {source.name}',
                        on_click=partial(self._ask_delete, source),
                    )
            if not self.store.settings.ai_sources:
                ui.label('No AI yet.').classes('muted')

    async def _show_saved(self, source: AiSource):
        """
        Show a connected or changed AI in the list.
        """
        self.show_sources()

    async def _check_sms(self, button: ui.button):
        """
        Show the money on the account of 5sim.
        """
        button.props('loading')
        try:
            balance: float = await self.service.fetch_sms_balance()

        except FiveSimError as error:
            self.sms_label.set_text(str(error))
            self.sms_label.classes(replace='bad')

        else:
            self.sms_label.set_text(f'Works, {balance:g} on the account.')
            self.sms_label.classes(replace='ok')

        finally:
            button.props(remove='loading')

    def _add_limit_row(self):
        """
        Add the money after which a run asks the person.
        """
        with PropertySheet.add_row('Ask me after'):
            limit_input: ui.number = ui.number(
                value=self.store.settings.ai_max_cost_usd,
                min=0.01,
                step=0.1,
                prefix='$',
                on_change=lambda event: self._change({'ai_max_cost_usd': event.value or 0.5}),
            )
            limit_input.props('outlined dense debounce=500').classes('ai-number')
            PropertySheet.name_control(limit_input, 'Money for one run')
            ui.label('A run that costs more stops and asks whether to go on.').classes('hint')

    def _save_number(self, row: NumberRow, event: ValueChangeEventArguments):
        """
        Save a number of 5sim, an empty or a wrong field changes nothing.
        """
        if event.value is None or not row.least <= event.value <= row.most:
            return

        value: float = event.value * row.unit_s
        is_whole: bool = row.field_name in WHOLE_AI_FIELDS
        self._change({row.field_name: int(value) if is_whole else value})

    def _add_number_row(self, row: NumberRow):
        """
        Add a number of 5sim, minutes are seconds in the settings.
        """
        with PropertySheet.add_row(row.title):
            number_input: ui.number = ui.number(
                value=self.store.settings.model_dump()[row.field_name] / row.unit_s,
                min=row.least,
                max=row.most,
                suffix=row.suffix,
                format='%g',
                on_change=partial(self._save_number, row),
            )
            number_input.props('outlined dense debounce=500').classes('ai-number')
            PropertySheet.name_control(number_input, row.title)
            ui.label(row.hint).classes('hint')

    def _add_sms_section(self):
        """
        Add the account of 5sim that rents phone numbers.
        """
        with ui.element('div').classes('settings-section'):
            PropertySheet.add_title('Phone numbers')
            ui.label(FIVE_SIM_TEXT)
            with PropertySheet.add_row('5sim key'):
                key_input: ui.input = ui.input(
                    value=self.store.settings.five_sim_key,
                    on_change=lambda event: self._change({'five_sim_key': event.value.strip()}),
                )
                key_input.props('outlined dense debounce=500 type=password autocomplete=off')
                PropertySheet.name_control(key_input, '5sim key')
                with ui.element('div').classes('sheet-line hint'):
                    ui.link('Take the key at 5sim', FIVE_SIM_KEY_URL, new_tab=True)
            for row in FIVE_SIM_NUMBER_ROWS:
                self._add_number_row(row)
            ui.label(FIVE_SIM_TASK_HINT).classes('hint')
            with PropertySheet.add_row(''), ui.element('div').classes('sheet-line'):
                sms_button: ui.button = Buttons.default('Check')
                sms_button.on_click(lambda: self._check_sms(sms_button))
                self.sms_label = ui.label()

    def render(self):
        """
        Add the sections to the current container.
        """
        with ui.element('div').classes('settings-section'):
            PropertySheet.add_title('AI')
            ui.label(AI_SOURCES_HINT)
            self.sources_box = ui.element('div').classes('source-list')
            with ui.element('div').classes('sheet-line'):
                Buttons.default(
                    'Connect an AI…',
                    on_click=partial(self.source_dialog.show, None),
                    icon='add',
                )
            self._add_limit_row()
        self.show_sources()
        self._add_sms_section()
