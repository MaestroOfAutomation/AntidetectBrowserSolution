from collections.abc import Awaitable, Callable
from functools import partial
from urllib.parse import urlsplit

from nicegui import ui
from nicegui.events import ValueChangeEventArguments

from antidetect.ai.constants import AI_PROVIDER_BY_NAME, RECOMMENDED_MODELS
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
    FIVE_SIM_NOTE,
    FIVE_SIM_TEXT,
)
from antidetect.gui.folded_row import FoldedRow
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_decimal, say_finished, say_titles
from antidetect.gui.number_panel import SimAccount
from antidetect.gui.state import GuiState
from antidetect.gui.structures import SettingText
from antidetect.gui.widgets import Buttons, ConfirmDialog, PropertySheet, Segments
from antidetect.network import NetworkCatalog
from antidetect.store import Store
from antidetect.structures import AiSource, Settings


class ModelField:
    """
    Choice of a model of one connected AI, with the price and the privacy of each.
    """

    def __init__(
        self,
        service: AiService,
        on_pick: Callable[[str], object],
        on_change_key: Callable[[], object] | None = None,
    ):
        self.service: AiService = service
        self.on_pick: Callable[[str], object] = on_pick
        self.on_change_key: Callable[[], object] | None = on_change_key
        self.source: AiSource | None = None
        self.model: str = ''
        self.is_loaded: bool = False
        self.select: ui.select | None = None
        self.problem_box: ui.element | None = None
        self.problem_label: ui.label | None = None

    @staticmethod
    def format_cost(cost_usd: float) -> str:
        """
        Return a price: 0.0021 -> '$0.002', 0.4 -> '$0.40', 0.0002 -> 'under $0.001'.
        """
        if 0 < cost_usd < 0.0005:
            return say('under $0.001')

        return f'${cost_usd:.2f}' if cost_usd >= 0.1 else f'${cost_usd:.3f}'

    @classmethod
    def _generate_title(cls, model: ModelInfo) -> str:
        """
        Generate the line of a model: 'Qwen 4 · about $0.003 a task · private'.
        """
        parts: list[str] = [model.name]
        if model.task_cost_usd == 0:
            parts.append(say('free'))
        elif model.task_cost_usd is not None:
            parts.append(
                say('about {cost} a task', cost=cls.format_cost(model.task_cost_usd)),
            )
        if model.is_private:
            parts.append(say('private'))
        if model.model_id in RECOMMENDED_MODELS:
            parts.append(say('recommended'))

        return ' · '.join(parts)

    def _pick(self, event: ValueChangeEventArguments):
        """
        Report the chosen model.
        """
        if event.value and event.value != self.model:
            self.model = event.value
            self.on_pick(event.value)

    def _show_problem(self, text: str):
        """
        Show why there are no models, empty when they are there.
        """
        self.problem_label.set_text(say_finished(text))
        self.problem_box.set_visibility(bool(text))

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
            if source is self.source and not self.problem_label.is_deleted:
                self._show_problem(str(error))
            return

        # Another AI was chosen, or the page was closed, while this one answered.
        if source is not self.source or self.select.is_deleted:
            return

        self._show_problem('')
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
        if source != self.source:
            self._show_problem('')
        self.source = source
        self.model = model
        self.is_loaded = False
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
        PropertySheet.name_control(self.select, say('Model'))
        with ui.element('div').classes('sheet-line tag-links') as self.problem_box:
            self.problem_label = ui.label().classes('hint bad')
            if self.on_change_key:
                Buttons.link(say('Change this AI…'), on_click=self.on_change_key)
        self.problem_box.set_visibility(False)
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
        self.segments: Segments = Segments(
            titles=say_titles(AI_PROVIDER_TITLES),
            on_pick=self._pick_provider,
            label=say('Provider'),
        )
        self.name_input: ui.input | None = None
        self.url_input: ui.input | None = None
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

    def _offer_name(self, name: str):
        """
        Name the AI until the person has typed a name.
        """
        if not self.is_name_typed:
            self.name_input.set_value(name)
            self.is_name_typed = False

    def _is_own_server(self) -> bool:
        """
        Check if the address is a server of this computer that the person has typed.
        """
        url: str = self.source.url

        return (
            self.determine_provider(url) == 'local'
            and url != AI_PROVIDER_BY_NAME['local'].url
        )

    async def _find_local(self):
        """
        Look for a model server on this computer.
        """
        url: str | None = await self.service.catalog.find_local_url()
        if not url:
            self._show_check(say(AI_LOCAL_MISSING_TEXT), is_ok=False)
            return

        self._change({'url': url})
        self._show_access('local')
        await self._show_models('')
        self._show_check(say('Found at {url}', url=url), is_ok=True)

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

    @staticmethod
    def _complete_url(url: str) -> str:
        """
        Add the scheme that people leave out: 'api.example.com/v1' -> 'https://api.example.com/v1'.
        """
        if not url or '://' in url:
            return url

        host: str = urlsplit(f'//{url}').hostname or ''
        scheme: str = 'http' if NetworkCatalog.is_local_host(host) else 'https'

        return f'{scheme}://{url}'

    def _show_access(self, provider_name: str):
        """
        Show the address and the key that a provider needs.
        """
        is_local: bool = provider_name == 'local'
        provider: AiProvider | None = AI_PROVIDER_BY_NAME.get(provider_name)
        self.access_box.clear()
        self.url_input = None
        with self.access_box:
            if is_local or provider_name == 'other':
                with PropertySheet.add_row(say('Address')):
                    with ui.element('div').classes('typed-line'):
                        self.url_input = ui.input(
                            value=self.source.url,
                            placeholder='https://api.example.com/v1',
                        )
                        self.url_input.props('outlined dense spellcheck=false')
                        # A half typed address can belong to somebody else.
                        self.url_input.on('blur', self._take_url)
                        self.url_input.on('keydown.enter', self._take_url)
                        PropertySheet.name_control(self.url_input, say('Address'))
                        if is_local:
                            Buttons.default(say('Find it'), on_click=self._find_local)
                    ui.label(
                        say(AI_LOCAL_TEXT) if is_local else say(AI_OTHER_TEXT),
                    ).classes('hint')
            if is_local:
                return

            with PropertySheet.add_row(say('API key')):
                key_input: ui.input = ui.input(
                    value=self.source.key,
                    on_change=self._set_key,
                )
                key_input.props('outlined dense debounce=500 type=password autocomplete=off')
                PropertySheet.name_control(key_input, say('API key'))
                if provider:
                    ui.link(
                        say('Create a key at {title}', title=provider.title),
                        provider.key_url,
                        new_tab=True,
                    )
                ui.label(say(AI_KEY_HINT)).classes('hint')

    async def _pick_provider(self, provider_name: str):
        """
        Take the address of a provider, an own server keeps its address and gets a field for a key.
        """
        provider: AiProvider | None = AI_PROVIDER_BY_NAME.get(provider_name)
        url: str = provider.url if provider else ''
        name: str = say(AI_PROVIDER_TITLES[provider_name])
        if provider_name == 'other' and self._is_own_server():
            url = self.source.url
            name = urlsplit(url).hostname
        self._change({'url': url, 'key': ''})
        self._offer_name(name)
        self._show_access(provider_name)
        await self._show_models('')
        if provider_name == 'local':
            await self._find_local()

    async def _take_url(self):
        """
        Take an address that the person has finished, the key of another host does not go there.
        """
        url: str = self._complete_url((self.url_input.value or '').strip())
        self.url_input.set_value(url)
        if url == self.source.url:
            return

        old_url: str = self.source.url
        self._change({'url': url})
        origin: tuple[str, str] = self._determine_origin(url)
        is_other_host: bool = origin != self._determine_origin(old_url)
        has_lost_key: bool = bool(self.source.key and old_url) and is_other_host
        # 'This computer' has no field for the key of 'https://api.example.com/v1'.
        is_moved: bool = (
            self.segments.value == 'local'
            and self.determine_provider(url) == 'other'
        )
        if has_lost_key:
            self._change({'key': ''})
        if has_lost_key or is_moved:
            self.segments.press('other')
            self._show_access('other')
        if self.segments.value == 'other':
            self._offer_name(urlsplit(url).hostname or say(AI_PROVIDER_TITLES['other']))
        if has_lost_key:
            self.model_field.source = None
            text: str = say(AI_KEY_DROPPED_TEXT, host=urlsplit(old_url).netloc)
            self._show_check(text, is_ok=False)
            return

        await self._show_models(self.source.model)

    async def _find_missing(self) -> str:
        """
        Return what the person still has to fill in, empty when the model can be asked.
        """
        # Trap: Quasar reports 'blur' of the address after the click that has taken the focus.
        if self.url_input:
            await self._take_url()
        if not self.source.url:
            return say('Type the address first.')

        if not self.service.generate_model(
            self.source,
            model=self.source.model,
        ).has_access:
            return say('Add the key first.')

        if not self.source.model:
            await self.model_field.load()

        return '' if self.source.model else say('Choose a model first.')

    async def _check(self, button: ui.button):
        """
        Let the model do a small task and show how it went.
        """
        button.props('loading')
        try:
            missing_text: str = await self._find_missing()
            if missing_text:
                self._show_check(missing_text, is_ok=False)
                return

            check: ModelCheck = await self.service.check_model(
                source=self.source,
                model=self.source.model,
            )

        except ModelError as error:
            self._show_check(say_finished(str(error)), is_ok=False)
            return

        finally:
            button.props(remove='loading')

        if not check.can_act:
            self._show_check(
                say('It answers, but not in the form that tasks need.'), is_ok=False,
            )
        elif not check.can_see:
            self._show_check(
                say('Works, but does not see pictures: it reads only texts.'),
                is_ok=False,
            )
        else:
            self._show_check(
                say(
                    'Works and sees pictures, {seconds} s.',
                    seconds=say_decimal(f'{check.latency_s:.1f}'),
                ),
                is_ok=True,
            )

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
        missing_text: str = await self._find_missing()
        if missing_text:
            self._show_check(missing_text, is_ok=False)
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
        if provider_name == 'local' and self.source.key:
            provider_name = 'other'
        with ui.dialog() as dialog, ui.card().props('flat').classes('dialog wide'):
            ui.label(say('Change the AI') if source else say('Connect an AI')).classes(
                'dialog-title',
            )
            with ui.element('div').classes('sheet'):
                with PropertySheet.add_row(say('Provider')):
                    self.segments.render(provider_name)
                self.access_box = ui.element('div').classes('sheet')
                with PropertySheet.add_row(say('Model')):
                    self.model_field.render()
                    ui.label(say('A task can take another one.')).classes('hint')
                with PropertySheet.add_row(say('Name')):
                    self.name_input = ui.input(value=self.source.name)
                    self.name_input.props('outlined dense')
                    self.name_input.on_value_change(self._set_name)
                    PropertySheet.name_control(self.name_input, say('Name'))
                with PropertySheet.add_row(''), ui.element('div').classes('sheet-line'):
                    check_button: ui.button = Buttons.default(say('verb|Check'))
                    check_button.on_click(partial(self._check, check_button))
                    self.check_label = ui.label()
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Cancel'), on_click=dialog.close)
                Buttons.primary(say('Save'), on_click=partial(self._save, dialog))
        self._show_access(provider_name)
        dialog.on('hide', dialog.delete)
        dialog.open()
        with dialog:
            ui.timer(
                0.1,
                partial(self.model_field.show, source=self.source, model=self.source.model),
                once=True,
            )


class SourceField:
    """
    Choice of a connected AI and then of its model.
    """

    def __init__(
        self,
        service: AiService,
        on_change: Callable[[str, str], object],
    ):
        self.service: AiService = service
        self.on_change: Callable[[str, str], object] = on_change
        self.source_id: str = ''
        self.source_dialog: SourceDialog = SourceDialog(
            service=service,
            on_save=self.take,
        )
        self.model_field: ModelField = ModelField(
            service=service,
            on_pick=self._take_model,
            on_change_key=self._change_key,
        )
        self.select: ui.select | None = None
        self.model_box: ui.element | None = None

    def _change_key(self):
        """
        Open the chosen AI, its address or its key is wrong.
        """
        self.source_dialog.show(self.service.find_source(self.source_id))

    def _take_model(self, model: str):
        """
        Report another model of the same AI.
        """
        self.on_change(self.source_id, model)

    def _show_rows(self):
        """
        Show the choice of an AI and of its model once an AI is connected.
        """
        has_sources: bool = bool(self.service.manager.store.settings.ai_sources)
        self.select.set_visibility(has_sources)
        self.model_box.set_visibility(has_sources)

    async def show(self, source_id: str, model: str):
        """
        Show the connected AIs, the first one is chosen when nothing is.
        """
        settings: Settings = self.service.manager.store.settings
        sources: list[AiSource] = settings.ai_sources
        source: AiSource | None = self.service.find_source(source_id)
        if not source and sources:
            source = sources[0]
            model = source.model
            self.on_change(source.source_id, model)
        self.source_id = source.source_id if source else ''
        self.select.set_options(
            {source.source_id: source.name for source in sources},
            value=self.source_id or None,
        )
        self._show_rows()
        await self.model_field.show(source=source, model=model)

    async def take(self, source: AiSource):
        """
        Choose an AI with its usual model.
        """
        self.on_change(source.source_id, source.model)
        await self.show(source_id=source.source_id, model=source.model)

    async def _pick(self, event: ValueChangeEventArguments):
        """
        Choose another AI of the list.
        """
        source: AiSource | None = self.service.find_source(event.value or '')
        if source and source.source_id != self.source_id:
            await self.take(source)

    def render(self):
        """
        Add the rows of the AI and of its model to the current sheet.
        """
        with PropertySheet.add_row(say('AI')), ui.element('div').classes('typed-line'):
            self.select = ui.select({}, on_change=self._pick)
            self.select.props('outlined dense options-dense')
            PropertySheet.name_control(self.select, say('AI'))
            Buttons.default(
                say('Connect an AI…'),
                on_click=partial(self.source_dialog.show, None),
            )
        with PropertySheet.add_row(say('Model')) as self.model_box:
            self.model_field.render()
        self._show_rows()


class AiSettings:
    """
    Connected AIs, the limit of a run and the account of 5sim.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state
        self.service: AiService = state.ai
        self.store: Store = state.manager.store
        self.source_dialog: SourceDialog = SourceDialog(
            service=state.ai,
            on_save=self._show_saved,
        )
        self.sim_account: SimAccount = SimAccount(
            state=state,
            on_load=self._show_sim_words,
        )
        self.ai_row: FoldedRow = FoldedRow()
        self.sim_row: FoldedRow = FoldedRow()
        self.sources_box: ui.element | None = None
        self.limit_input: ui.number | None = None

    def _show_ai_words(self):
        """
        Show the connected AIs with the money after which a run asks.
        """
        settings: Settings = self.store.settings
        sources: list[AiSource] = settings.ai_sources
        notes: list[str] = [
            say(
                'Asks after {cost}',
                cost=ModelField.format_cost(settings.ai_max_cost_usd),
            ),
        ]
        if len(sources) == 1:
            notes.insert(0, sources[0].model)
        names: str = Formatter.names([source.name for source in sources])
        self.ai_row.show(
            SettingText(text=names, note=' · '.join(notes))
            if sources
            else SettingText(text=say('No AI yet'), tone='muted'),
        )

    def _show_sim_words(self):
        """
        Show the money on the account of 5sim or why nobody knows it.
        """
        self.sim_row.show(
            SettingText(
                text=self.sim_account.label.text or '5sim',
                note=say(FIVE_SIM_NOTE),
                tone=self.sim_account.look,
            ),
        )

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
            title=say('AI|Delete {name}?', name=source.name),
            text=say('The app forgets its key. Tasks that use it ask for another AI.'),
            button_title=say('Delete'),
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
                    Buttons.quiet(
                        say('Change'), on_click=partial(self.source_dialog.show, source),
                    )
                    Buttons.icon(
                        icon='delete',
                        label=say('Delete {name}', name=source.name),
                        on_click=partial(self._ask_delete, source),
                    )
        self._show_ai_words()

    async def _show_saved(self, source: AiSource):
        """
        Show a connected or changed AI in the list.
        """
        self.show_sources()

    def _save_limit(self, cost_usd: float | None):
        """
        Save the money after which a run asks, an empty or a wrong field changes nothing.
        """
        if cost_usd and cost_usd > 0:
            self.store.update_settings({'ai_max_cost_usd': cost_usd})
            if not self.limit_input.is_deleted:
                self._show_ai_words()

    def _show_limit(self):
        """
        Show the saved money in a field that is left empty.
        """
        if self.limit_input.value is None:
            self.limit_input.set_value(self.store.settings.ai_max_cost_usd)

    def _add_limit_row(self):
        """
        Add the money after which a run asks the person.
        """
        with PropertySheet.add_row(say('Ask me after')):
            self.limit_input = ui.number(
                value=self.store.settings.ai_max_cost_usd,
                min=0.01,
                step=0.1,
                prefix='$',
            )
            self.limit_input.props('outlined dense').classes('ai-number')
            self.state.typed_saves.follow(
                control=self.limit_input,
                save=self._save_limit,
            )
            self.limit_input.on('blur', self._show_limit)
            PropertySheet.name_control(self.limit_input, say('Money for one run'))
            ui.label(
                say('A run that costs more stops and asks whether to go on.'),
            ).classes('hint')

    def render(self):
        """
        Add the rows to the current container.
        """
        with self.ai_row.add(title=say('AI'), part='ai'):
            ui.label(say(AI_SOURCES_HINT))
            self.sources_box = ui.element('div').classes('source-list')
            with ui.element('div').classes('sheet-line'):
                Buttons.default(
                    say('Connect an AI…'),
                    on_click=partial(self.source_dialog.show, None),
                    icon='add',
                )
            self._add_limit_row()
        self.show_sources()
        if not self.store.settings.ai_sources:
            self.ai_row.open_fields()
        with self.sim_row.add(title=say('Phone numbers'), part='phone-numbers'):
            ui.label(say(FIVE_SIM_TEXT))
            self.sim_account.render()
            ui.timer(0.1, self.sim_account.load, once=True)
        self._show_sim_words()
