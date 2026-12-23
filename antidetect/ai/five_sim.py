import asyncio
import json
from time import monotonic
from types import TracebackType
from typing import Self

import aiohttp
from loguru import logger
from pydantic import JsonValue, TypeAdapter

from antidetect.ai.constants import (
    ANY_OPERATOR,
    FIVE_SIM_ERROR_BY_ANSWER,
    FIVE_SIM_PERIOD_BY_FIELD,
    FIVE_SIM_URL,
    POPULAR_SERVICES,
    TITLE_BY_SERVICE,
)
from antidetect.ai.structures import (
    CountryOffer,
    NumberChoice,
    OperatorOffer,
    ServiceOffer,
    SmsMessage,
    SmsOrder,
)


class FiveSimError(RuntimeError):
    """
    5sim refused a request or does not answer.
    """


class FiveSimSilentError(FiveSimError):
    """
    5sim has not answered, so it may have carried the request out.
    """


class FiveSimAccessError(FiveSimError):
    """
    5sim does not let a key or an address in, the orders stay as they are.
    """


ORDERS_ADAPTER: TypeAdapter[list[SmsOrder]] = TypeAdapter(list[SmsOrder])


class FiveSimClient:
    """
    Client of 5sim.net: rent a number, wait for its message, give it back.
    """

    def __init__(
        self,
        key: str,
        rent_lock: asyncio.Lock,
        url: str = FIVE_SIM_URL,
    ):
        self.key: str = key
        self.rent_lock: asyncio.Lock = rent_lock
        self.url: str = url
        self.timeout_s: float = 20.0
        self.poll_interval_s: float = 3.0
        self.retry_pauses_s: tuple[float, ...] = (1.0, 3.0, 6.0)
        self.session: aiohttp.ClientSession | None = None

    async def __aenter__(self) -> Self:
        self.session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=self.timeout_s),
            headers={'Accept': 'application/json'},
        )

        return self

    async def __aexit__(
        self,
        error_type: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ):
        await self.session.close()

    @staticmethod
    def _parse_answer(status: int, body: str) -> JsonValue:
        """
        Parse the JSON of an answer, a refusal is plain text: 200 'no free phones'.
        """
        text: str = body.strip()
        if status == 401:
            raise FiveSimAccessError(
                '5sim does not accept the API key. Copy it again from 5sim.net',
            )

        # Cloudflare in front of 5sim: '<title>Just a moment...</title>'.
        if status == 403:
            raise FiveSimAccessError('5sim is closed for this address: HTTP 403')

        try:
            payload: JsonValue = json.loads(text)

        except ValueError:
            payload = text

        # The price list answers null about a service that a country has no numbers for.
        if status == 200 and (payload is None or isinstance(payload, dict)):
            return payload or {}

        reason: str = payload if isinstance(payload, str) and payload else f'HTTP {status}'

        raise FiveSimError(f'5sim: {FIVE_SIM_ERROR_BY_ANSWER.get(reason, reason)}')

    async def _request_once(self, path: str, params: dict[str, str]) -> JsonValue | None:
        """
        Request a path, return None when 5sim asks to come later.
        """
        # The guest paths answer 401 to a wrong key, although they need none.
        headers: dict[str, str] = {}
        if path.startswith('user/'):
            headers['Authorization'] = f'Bearer {self.key}'
        try:
            async with self.session.get(
                f'{self.url}/{path}',
                params=params,
                headers=headers,
            ) as answer:
                status: int = answer.status
                body: str = await answer.text()

        except aiohttp.ClientConnectorError as error:
            raise FiveSimSilentError('5sim: no connection') from error

        except (aiohttp.ClientError, TimeoutError) as error:
            raise FiveSimSilentError('5sim does not answer') from error

        # 100 requests per second: 429 by the key, 503 by the address.
        if status in (429, 503):
            return None

        if status >= 500:
            raise FiveSimSilentError(f'5sim does not work now: HTTP {status}')

        return self._parse_answer(status=status, body=body)

    async def _request(
        self,
        path: str,
        params: dict[str, str] | None = None,
        is_repeatable: bool = True,
    ) -> JsonValue:
        """
        Request a path, again after a pause when 5sim is busy or silent.
        """
        for pause_s in (*self.retry_pauses_s, None):
            try:
                payload: JsonValue | None = await self._request_once(
                    path=path,
                    params=params or {},
                )
                if payload is not None:
                    return payload

            except FiveSimSilentError:
                if pause_s is None or not is_repeatable:
                    raise

            if pause_s is not None:
                await asyncio.sleep(pause_s)

        raise FiveSimSilentError('5sim is busy, try again in a minute')

    async def fetch_balance(self) -> float:
        """
        Fetch the money on the account.
        """
        payload: JsonValue = await self._request('user/profile')

        return float(payload['balance'])

    async def _list_orders(self) -> list[SmsOrder]:
        """
        Fetch the last orders, the newest first.
        """
        payload: JsonValue = await self._request(
            path='user/orders',
            params={
                'category': 'activation',
                'limit': '15',
                'offset': '0',
                'order': 'id',
                'reverse': 'true',
            },
        )

        return ORDERS_ADAPTER.validate_python(payload['Data'] or [])

    @staticmethod
    def _parse_service(product: str, raw_offer: dict[str, JsonValue]) -> ServiceOffer:
        """
        Parse a service: {"Category": "activation", "Qty": 5, "Price": 0.07}.
        """
        return ServiceOffer(
            product=product,
            title=TITLE_BY_SERVICE.get(product, product.capitalize()),
            price=raw_offer['Price'],
        )

    async def fetch_services(self) -> list[ServiceOffer]:
        """
        Fetch the services that have numbers, the popular ones first.
        """
        offer_by_product: JsonValue = await self._request('guest/products/any/any')
        services: list[ServiceOffer] = [
            self._parse_service(product=product, raw_offer=raw_offer)
            for product, raw_offer in offer_by_product.items()
            if raw_offer['Qty']
        ]
        rank_by_product: dict[str, int] = {
            product: rank
            for rank, product in enumerate(POPULAR_SERVICES)
        }

        return sorted(
            services,
            key=lambda service: (
                rank_by_product.get(service.product, len(POPULAR_SERVICES)),
                service.title.casefold(),
            ),
        )

    @staticmethod
    def _parse_operator(operator: str, raw_offer: dict[str, float]) -> OperatorOffer:
        """
        Parse an operator: {"cost": 1.04, "count": 126, "rate": 3.23, "rate24": 26.25}.
        """
        rate_by_period: dict[str, float] = {
            period: raw_offer[field_name]
            for field_name, period in FIVE_SIM_PERIOD_BY_FIELD.items()
            if field_name in raw_offer
        }
        rates: list[float] = [*rate_by_period.values()]
        if 'rate' in raw_offer:
            rates.append(raw_offer['rate'])

        return OperatorOffer(
            operator=operator,
            price=raw_offer['cost'],
            count=raw_offer['count'],
            # The site of 5sim shows the best period too.
            rate=max(rates, default=None),
            rate_by_period=rate_by_period,
        )

    @classmethod
    def _parse_country(
        cls,
        country: str,
        raw_country: dict[str, JsonValue],
        raw_offer_by_operator: dict[str, dict[str, float]],
    ) -> CountryOffer | None:
        """
        Parse a country: {"iso": {"gb": 1}, "prefix": {"+44": 1}, "text_en": "England"}.
        """
        operators: list[OperatorOffer] = [
            cls._parse_operator(operator=operator, raw_offer=raw_offer)
            for operator, raw_offer in raw_offer_by_operator.items()
            if raw_offer['count']
        ]
        if not operators:
            return None

        operators.sort(key=lambda offer: (-(offer.rate or 0.0), offer.price, offer.operator))

        return CountryOffer(
            country=country,
            title=raw_country['text_en'],
            iso_code=next(iter(raw_country['iso'])),
            prefix=next(iter(raw_country['prefix'])),
            total=OperatorOffer(
                operator=ANY_OPERATOR,
                price=min(offer.price for offer in operators),
                count=sum(offer.count for offer in operators),
                rate=None,
                rate_by_period={},
            ),
            operators=operators,
        )

    async def fetch_countries(self, product: str, country: str = '') -> list[CountryOffer]:
        """
        Fetch the countries that have numbers for a service, or only one of them.
        """
        params: dict[str, str] = {'product': product}
        if country:
            params['country'] = country
        raw_country_by_name, raw_prices = await asyncio.gather(
            self._request('guest/countries'),
            self._request('guest/prices', params=params),
        )
        # {"england": {"openai": {...}}} with a country, {"openai": {"england": {...}}} without.
        raw_offers_by_country: dict[str, dict[str, dict[str, float]]] = {
            name: raw_offers_by_product[product]
            for name, raw_offers_by_product in raw_prices.items()
        } if country else raw_prices.get(product, {})
        countries: list[CountryOffer | None] = [
            self._parse_country(
                country=name,
                raw_country=raw_country_by_name[name],
                raw_offer_by_operator=raw_offer_by_operator,
            )
            for name, raw_offer_by_operator in raw_offers_by_country.items()
            # The price list has two countries that 5sim no longer sells.
            if name in raw_country_by_name
        ]

        return sorted(
            (offer for offer in countries if offer),
            key=lambda offer: offer.title,
        )

    async def find_offer(self, choice: NumberChoice) -> OperatorOffer | None:
        """
        Find what a chosen number costs now, None when its operator has no numbers.
        """
        for country in await self.fetch_countries(choice.product, country=choice.country):
            return country.find_offer(choice.operator)

        return None

    async def _find_new_order(
        self,
        known_ids: set[int],
        product: str,
        country: str,
    ) -> SmsOrder | None:
        """
        Return the order that a request without an answer has made.
        """
        for order in await self._list_orders():
            is_same: bool = order.product == product and order.country == country
            if is_same and order.is_open and order.order_id not in known_ids:
                return order

        return None

    async def _buy(self, choice: NumberChoice, max_price: float) -> SmsOrder:
        """
        Buy a number, one that comes without an answer is found among the new orders.
        """
        known_ids: set[int] = {order.order_id for order in await self._list_orders()}
        params: dict[str, str] = {}
        # 5sim takes maxPrice only with the operator "any".
        if choice.operator == ANY_OPERATOR:
            params['maxPrice'] = f'{max_price:g}'
        try:
            payload: JsonValue = await self._request(
                path=(
                    f'user/buy/activation/{choice.country}/{choice.operator}/{choice.product}'
                ),
                params=params,
                is_repeatable=False,
            )

        except FiveSimSilentError:
            order: SmsOrder | None = await self._find_new_order(
                known_ids=known_ids,
                product=choice.product,
                country=choice.country,
            )
            if not order:
                raise

            logger.warning('Number found after a broken answer', order_id=order.order_id)
            return order.model_copy(update={'prefix': choice.prefix})

        return SmsOrder.model_validate(payload).model_copy(update={'prefix': choice.prefix})

    async def rent(self, choice: NumberChoice, max_price: float) -> SmsOrder:
        """
        Rent the number that the person has chosen.
        """
        # Trap: after an HTTP 502 the new order of another run in 'user/orders' looks like ours.
        async with self.rent_lock:
            return await self._buy(choice=choice, max_price=max_price)

    async def fetch_order(self, order_id: int) -> SmsOrder:
        """
        Fetch a rented number with its messages.
        """
        return SmsOrder.model_validate(await self._request(f'user/check/{order_id}'))

    async def wait_messages(
        self,
        order_id: int,
        seen_count: int,
        timeout_s: float,
    ) -> list[SmsMessage]:
        """
        Wait for a message after the seen ones and return all, none when nothing new has come.
        """
        deadline: float = monotonic() + timeout_s
        while True:
            order: SmsOrder = await self.fetch_order(order_id)
            if len(order.messages) > seen_count:
                return order.messages

            if not order.is_open:
                raise FiveSimError(f'5sim closed the number {order.phone}: {order.status.value}')

            if monotonic() + self.poll_interval_s > deadline:
                return []

            await asyncio.sleep(self.poll_interval_s)

    async def cancel(self, order_id: int) -> SmsOrder:
        """
        Cancel a number without messages, 5sim returns its money. Return the order as it is then.
        """
        order: SmsOrder = await self.fetch_order(order_id)
        if order.messages or not order.is_open:
            return order

        try:
            payload: JsonValue = await self._request(f'user/cancel/{order_id}')

        except FiveSimSilentError:
            raise

        except FiveSimError:
            # A message that comes between the two requests makes a cancel impossible.
            order = await self.fetch_order(order_id)
            if order.is_open and not order.messages:
                raise

            return order

        return SmsOrder.model_validate(payload)

    async def give_back(self, order_id: int):
        """
        Close a number: cancel it without a message, finish it after one.
        """
        order: SmsOrder = await self.cancel(order_id)
        if order.is_open:
            await self._request(f'user/finish/{order_id}')
