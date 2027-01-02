import asyncio
import math
from collections.abc import Callable
from functools import partial

from nicegui import background_tasks, ui
from nicegui.events import TableSelectionEventArguments, ValueChangeEventArguments

from antidetect.ai.constants import ANY_OPERATOR
from antidetect.ai.five_sim import FiveSimError
from antidetect.ai.service import AiService
from antidetect.ai.structures import (
    CountryOffer,
    NumberChoice,
    OperatorOffer,
    ServiceOffer,
)
from antidetect.gui.constants import (
    FIVE_SIM_KEY_URL,
    NUMBER_LIMIT_ROWS,
    NUMBER_LIMITS_TEXT,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import (
    say,
    say_columns,
    say_decimal,
    say_finished,
    say_template,
)
from antidetect.gui.slots import (
    COUNTRY_COLUMNS,
    OFFER_BODY_SLOT,
    OPERATOR_COLUMNS,
    SERVICE_COLUMNS,
)
from antidetect.gui.state import GuiState
from antidetect.gui.structures import NumberRow
from antidetect.gui.table_columns import TableColumns
from antidetect.gui.widgets import Buttons, PropertySheet
from antidetect.store import Store


class SimAccount:
    """
    Key of 5sim with the money on its account.
    """

    def __init__(
        self,
        state: GuiState,
        on_load: Callable[[], object] | None = None,
    ):
        self.state: GuiState = state
        self.service: AiService = state.ai
        self.store: Store = state.manager.store
        self.on_load: Callable[[], object] | None = on_load
        self.balance: float | None = None
        self.look: str = 'muted'
        self.label: ui.label | None = None

    def _show(self, text: str, look: str):
        """
        Show how the account is.
        """
        self.look = look
        self.label.set_text(text)
        self.label.classes(replace=look)

    async def load(self):
        """
        Show the money on the account.
        """
        key: str = self.store.settings.five_sim_key
        text: str = say('No key yet')
        look: str = 'muted'
        balance: float | None = None
        if key:
            try:
                balance = await self.service.fetch_sms_balance()

            except FiveSimError as error:
                text = say_finished(str(error))
                look = 'bad'

            else:
                text = say('Balance ${balance}', balance=f'{balance:.2f}')
                look = 'ok'

        # Another key was typed, or the page was closed, while 5sim answered.
        if self.label.is_deleted or key != self.store.settings.five_sim_key:
            return

        self.balance = balance
        self._show(text=text, look=look)
        if self.on_load:
            self.on_load()

    def _save_key(self, key: str):
        """
        Save a typed key and show its account.
        """
        self.store.update_settings({'five_sim_key': key.strip()})
        if not self.label.is_deleted:
            background_tasks.create(self.load(), context=self.label.client)

    def render(self):
        """
        Add the key and the money to the current container.
        """
        with ui.element('div').classes('sim-account'):
            key_input: ui.input = ui.input(
                value=self.store.settings.five_sim_key,
            )
            key_input.props('outlined dense type=password autocomplete=off')
            key_input.props['prefix'] = say('5sim key')
            PropertySheet.name_control(key_input, say('5sim key'))
            self.state.typed_saves.follow(
                control=key_input,
                save=self._save_key,
            )
            self.label = ui.label()
            Buttons.icon(
                icon='refresh',
                label=say('Ask for the balance again'),
                on_click=self.load,
            )
            ui.link(say('Take the key at 5sim'), FIVE_SIM_KEY_URL, new_tab=True)


class OfferTable:
    """
    Services, countries or operators with their prices, a click picks one.
    """

    def __init__(
        self,
        name: str,
        title: str,
        columns: list[dict],
        on_pick: Callable[[str], object],
    ):
        self.name: str = name
        self.title: str = title
        self.columns: list[dict] = columns
        self.on_pick: Callable[[str], object] = on_pick
        self.table: ui.table | None = None

    def _pick(self, event: TableSelectionEventArguments) -> object:
        """
        Report the picked row.
        """
        return self.on_pick(event.selection[0]['key'])

    def show(self, rows: list[dict[str, object]], picked_key: str):
        """
        Show other rows, the picked one in the middle of the list.
        """
        self.table.update_rows(rows)
        for index, row in enumerate(rows):
            if row['key'] != picked_key:
                continue

            self.table.selected = [row]
            # Quasar knows the height of its rows only after it has drawn them.
            scroll: str = f'runMethod({self.table.id}, "scrollTo", [{index}, "center"])'
            self.table.client.run_javascript(f'setTimeout(() => {scroll}, 100)')
        self.table.update()

    def render(self):
        """
        Add the search and the rows to the current container.
        """
        with ui.element('div').classes('offer-list'):
            search_input: ui.input = ui.input(
                placeholder=say('{title}: search', title=self.title),
            )
            search_input.props('outlined dense clearable').classes('search')
            PropertySheet.name_control(
                search_input,
                say('Search: {title}', title=self.title),
            )
            self.table = ui.table(
                rows=[],
                columns=self.columns,
                row_key='key',
                selection='single',
                on_select=self._pick,
            )
            self.table.props(
                'flat hide-bottom virtual-scroll virtual-scroll-item-size=33 '
                'virtual-scroll-sticky-size-start=32 :rows-per-page-options="[0]" '
                ':filter-method="(rows, words) => rows.filter(row => '
                'row.words.includes(words.toLowerCase()))"',
            )
            self.table.classes('events offers')
            self.table.add_slot('body', say_template(OFFER_BODY_SLOT))
            TableColumns(self.name).attach(self.table)
            search_input.bind_value_to(self.table, 'filter', forward=lambda words: words or '')


class NumberPanel:
    """
    Numbers of 5sim: the service, the country and the operator with their prices and rates.
    """

    def __init__(
        self,
        state: GuiState,
        on_choose: Callable[[NumberChoice], object],
    ):
        self.service: AiService = state.ai
        self.on_choose: Callable[[NumberChoice], object] = on_choose
        self.choice: NumberChoice = NumberChoice()
        self.services: list[ServiceOffer] = []
        self.countries: list[CountryOffer] = []
        self.account: SimAccount = SimAccount(
            state=state,
            on_load=self._show_operators,
        )
        self.service_table: OfferTable = OfferTable(
            name='services',
            title=say('Service'),
            columns=say_columns(SERVICE_COLUMNS),
            on_pick=self._pick_service,
        )
        self.country_table: OfferTable = OfferTable(
            name='countries',
            title=say('Country'),
            columns=say_columns(COUNTRY_COLUMNS),
            on_pick=self._pick_country,
        )
        self.operator_table: OfferTable = OfferTable(
            name='operators',
            title=say('Operator'),
            columns=say_columns(OPERATOR_COLUMNS),
            on_pick=self._pick_operator,
        )
        self.input_by_field: dict[str, ui.number] = {}
        self.dialog: ui.dialog | None = None
        self.summary_label: ui.label | None = None
        self.limits_label: ui.label | None = None
        self.choose_button: ui.button | None = None

    @staticmethod
    def format_rate(rate: float | None) -> str:
        """
        Return the part of the numbers that get their message: 38.09 -> '38 %', 1.54 -> '1.5 %'.
        """
        return '' if rate is None else say_decimal(f'{rate:.2g} %')

    @staticmethod
    def format_count(count: int) -> str:
        """
        Return how many numbers there are: 7806 -> '7,806', 200265 -> '200K', 99029619 -> '99M'.
        """
        if count >= 10_000_000:
            return f'{count // 1_000_000}M'

        return f'{count // 1000}K' if count >= 100_000 else Formatter.number(count)

    @staticmethod
    def count_affordable(balance: float, price: float) -> int:
        """
        Return how many numbers the money on the account buys.
        """
        # 0.3 / 0.1 is 2.9999999999999996.
        return math.floor(round(balance / price, 6))

    @classmethod
    def generate_state(cls, offer: OperatorOffer | None, balance: float | None) -> str:
        """
        Generate what a number costs now: '$0.15 now, your $3.40 is enough for 22'.
        """
        if not offer:
            return say('No numbers of this operator now: choose another one')

        parts: list[str] = [say('${price} now', price=f'{offer.price:g}')]
        if offer.rate is not None:
            parts.append(say('{rate} get their message', rate=cls.format_rate(offer.rate)))
        if balance is None:
            parts.append(say('no key of 5sim yet'))
        elif balance < offer.price:
            parts.append(say('your ${balance} is not enough', balance=f'{balance:.2f}'))
        else:
            affordable_count: int = cls.count_affordable(balance=balance, price=offer.price)
            parts.append(
                say(
                    'your ${balance} is enough for {number}',
                    balance=f'{balance:.2f}',
                    number=Formatter.number(affordable_count),
                    count=affordable_count,
                ),
            )

        return Formatter.join(parts)

    @staticmethod
    def _suggest_limit(country: CountryOffer, offer: OperatorOffer) -> float:
        """
        Return a limit a little above the price, for any operator the price of the dearest one.
        """
        if offer.operator == ANY_OPERATOR:
            return math.ceil(max(offer.price for offer in country.operators) * 100) / 100

        return math.ceil(offer.price * 110) / 100

    @staticmethod
    def _generate_service_row(offer: ServiceOffer) -> dict[str, object]:
        """
        Generate the row of a service.
        """
        return {
            'key': offer.product,
            'title': offer.title,
            'words': f'{offer.title} {offer.product}'.casefold(),
            'price': offer.price,
            'price_text': f'${offer.price:g}',
        }

    @classmethod
    def _generate_country_row(cls, offer: CountryOffer) -> dict[str, object]:
        """
        Generate the row of a country with the best of its operators.
        """
        return {
            'key': offer.country,
            'title': offer.title,
            'words': f'{offer.title} {offer.country} {offer.iso_code} {offer.prefix}'.casefold(),
            'rate': offer.rate or 0.0,
            'rate_text': cls.format_rate(offer.rate),
            'count': offer.total.count,
            'count_text': cls.format_count(offer.total.count),
            'price': offer.total.price,
            'price_text': f'${offer.total.price:g}',
        }

    @staticmethod
    def _find_marks(country: CountryOffer) -> dict[str, str]:
        """
        Return the marks that 5sim gives the operators: {'virtual66': 'Best rate'}.
        """
        if len(country.operators) < 3:
            return {}

        best: OperatorOffer = country.operators[0]
        cheapest: OperatorOffer = min(country.operators, key=lambda offer: offer.price)
        if best.price == cheapest.price:
            return {best.operator: say('Best')}

        return {best.operator: say('Best rate'), cheapest.operator: say('Low price')}

    def _generate_operator_row(self, offer: OperatorOffer, mark: str) -> dict[str, object]:
        """
        Generate the row of an operator with how many numbers the balance buys.
        """
        is_any: bool = offer.operator == ANY_OPERATOR
        title: str = say('Any operator') if is_any else offer.operator
        affordable_count: int = 0
        if self.account.balance is not None:
            affordable_count = self.count_affordable(
                balance=self.account.balance,
                price=offer.price,
            )

        affordable_text: str = ''
        if self.account.balance is not None:
            affordable_text = Formatter.number(affordable_count)

        return {
            'key': offer.operator,
            'title': title,
            'words': title.casefold(),
            'mark': mark,
            'rate': offer.rate or 0.0,
            'rate_text': self.format_rate(offer.rate),
            'rate_hint': ', '.join(
                f'{period}: {say_decimal(f"{rate:g}")} %'
                for period, rate in offer.rate_by_period.items()
            ),
            'count': offer.count,
            'count_text': self.format_count(offer.count),
            'price': offer.price,
            'price_text': f'${offer.price:g}+' if is_any else f'${offer.price:g}',
            'affordable': affordable_count,
            'affordable_text': affordable_text,
        }

    def _change(self, changes: dict[str, object]):
        """
        Change the choice that is not saved yet.
        """
        self.choice = NumberChoice.model_validate(self.choice.model_dump() | changes)

    def _find_country(self) -> CountryOffer | None:
        """
        Return the chosen country, None when it has no numbers for the service.
        """
        for offer in self.countries:
            if offer.country == self.choice.country:
                return offer

        return None

    def _find_offer(self) -> OperatorOffer | None:
        """
        Return the chosen operator, None when it has no numbers.
        """
        country: CountryOffer | None = self._find_country()

        return country.find_offer(self.choice.operator) if country else None

    def _show_summary(self):
        """
        Show what the choice costs and what a run does with it.
        """
        offer: OperatorOffer | None = self._find_offer()
        self.choose_button.set_enabled(bool(offer))
        self.limits_label.set_text(
            say(
                NUMBER_LIMITS_TEXT,
                price=f'{self.choice.max_price:g}',
                resend=say_decimal(f'{self.choice.resend_s / 60:g}'),
                wait=say_decimal(f'{self.choice.wait_s / 60:g}'),
                count=self.choice.max_numbers,
            ),
        )
        if not offer:
            self.summary_label.set_text(say('Choose a service, a country and an operator.'))
            self.summary_label.classes(replace='muted')
            return

        balance: float | None = self.account.balance
        state: str = self.generate_state(offer=offer, balance=balance)
        self.summary_label.set_text(f'{self.choice.title}: {state}')
        is_enough: bool = balance is not None and balance >= offer.price
        self.summary_label.classes(replace='' if is_enough else 'warn')

    def _show_operators(self):
        """
        Show the operators of the chosen country.
        """
        country: CountryOffer | None = self._find_country()
        rows: list[dict[str, object]] = []
        if country:
            mark_by_operator: dict[str, str] = self._find_marks(country)
            rows = [
                self._generate_operator_row(
                    offer=offer,
                    mark=mark_by_operator.get(offer.operator, ''),
                )
                for offer in (country.total, *country.operators)
            ]
        self.operator_table.show(rows=rows, picked_key=self.choice.operator)
        self._show_summary()

    def _fit_limit(self):
        """
        Put the limit a little above the price of the chosen number.
        """
        offer: OperatorOffer | None = self._find_offer()
        if offer:
            self.input_by_field['max_price'].set_value(
                self._suggest_limit(country=self._find_country(), offer=offer),
            )

    def _show_problem(self, text: str):
        """
        Show why there are no prices.
        """
        self.choose_button.set_enabled(False)
        self.summary_label.set_text(
            say(
                '{problem}. Close this window and open it again.',
                problem=say_finished(text),
            ),
        )
        self.summary_label.classes(replace='bad')

    async def _load_countries(self):
        """
        Show the countries that have numbers for the chosen service.
        """
        product: str = self.choice.product
        self.countries = []
        self.country_table.show(rows=[], picked_key='')
        self._show_operators()
        try:
            async with self.service.generate_sms_client() as sms:
                countries: list[CountryOffer] = await sms.fetch_countries(product)

        except FiveSimError as error:
            if not self.dialog.is_deleted:
                self._show_problem(str(error))
            return

        # Another service was picked, or the panel was closed, while 5sim answered.
        if self.dialog.is_deleted or product != self.choice.product:
            return

        self.countries = countries
        self.country_table.show(
            rows=[self._generate_country_row(offer) for offer in countries],
            picked_key=self.choice.country,
        )
        self._show_operators()

    async def _pick_service(self, product: str):
        """
        Take a service, the country and the operator stay when they have numbers for it.
        """
        title_by_product: dict[str, str] = {
            offer.product: offer.title
            for offer in self.services
        }
        self._change({'product': product, 'service_title': title_by_product[product]})
        await self._load_countries()
        if not self.dialog.is_deleted:
            self._fit_limit()

    def _pick_country(self, country: str):
        """
        Take a country and show its operators.
        """
        self._change({'country': country})
        offer: CountryOffer = self._find_country()
        self._change({'country_title': offer.title, 'prefix': offer.prefix})
        self._show_operators()
        self._fit_limit()

    def _pick_operator(self, operator: str):
        """
        Take an operator.
        """
        self._change({'operator': operator})
        self._show_summary()
        self._fit_limit()

    def _set_limit(self, row: NumberRow, event: ValueChangeEventArguments):
        """
        Remember a limit of a run, an empty or a wrong field changes nothing.
        """
        if event.value is None or not row.least <= event.value <= row.most:
            return

        self._change({row.field_name: event.value * row.unit_s})
        self._show_summary()

    def _add_limit(self, row: NumberRow):
        """
        Add a limit of a run, minutes are seconds in the task.
        """
        with ui.element('div'):
            ui.label(say(row.title)).classes('hint')
            limit_input: ui.number = ui.number(
                value=self.choice.model_dump()[row.field_name] / row.unit_s,
                min=row.least,
                max=row.most,
                prefix=row.prefix,
                suffix=say(row.suffix),
                format='%g',
                on_change=partial(self._set_limit, row),
            )
            limit_input.props('outlined dense').classes('ai-number')
            PropertySheet.name_control(limit_input, say(row.title))
        self.input_by_field[row.field_name] = limit_input

    async def _load_services(self):
        """
        Show the services, then the countries of the chosen one.
        """
        try:
            async with self.service.generate_sms_client() as sms:
                self.services = await sms.fetch_services()

        except FiveSimError as error:
            if not self.dialog.is_deleted:
                self._show_problem(str(error))
            return

        if self.dialog.is_deleted:
            return

        self.service_table.show(
            rows=[self._generate_service_row(offer) for offer in self.services],
            picked_key=self.choice.product,
        )
        if self.choice.product:
            await self._load_countries()

    async def _load(self):
        """
        Show the money and the prices.
        """
        await asyncio.gather(self.account.load(), self._load_services())

    def _choose(self):
        """
        Give the choice to the task.
        """
        self.dialog.close()
        self.on_choose(self.choice)

    def show(self, choice: NumberChoice):
        """
        Show the panel with the number that a task has now.
        """
        self.choice = choice.model_copy()
        self.countries = []
        with ui.dialog() as self.dialog, ui.card().props('flat').classes('dialog shop'):
            ui.label(say('Phone number from 5sim')).classes('dialog-title')
            self.account.render()
            with ui.element('div').classes('offer-lists'):
                for table in (self.service_table, self.country_table, self.operator_table):
                    table.render()
            self.summary_label = ui.label()
            with ui.element('div').classes('offer-limits'):
                for row in NUMBER_LIMIT_ROWS:
                    self._add_limit(row)
            self.limits_label = ui.label().classes('hint')
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Cancel'), on_click=self.dialog.close)
                self.choose_button = Buttons.primary(say('Choose'), on_click=self._choose)
        self._show_summary()
        self.dialog.on('hide', self.dialog.delete)
        self.dialog.open()
        with self.dialog:
            ui.timer(0.1, self._load, once=True)
