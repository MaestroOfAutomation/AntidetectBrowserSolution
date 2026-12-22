import asyncio
import difflib
import json
from time import monotonic
from types import TracebackType
from typing import Self

import aiohttp
from loguru import logger
from pydantic import JsonValue, TypeAdapter

from antidetect.ai.constants import FIVE_SIM_ERROR_BY_ANSWER, FIVE_SIM_URL
from antidetect.ai.structures import SmsMessage, SmsOrder


class FiveSimError(RuntimeError):
    """
    5sim refused a request or does not answer.
    """


class FiveSimSilentError(FiveSimError):
    """
    5sim has not answered, so it may have carried the request out.
    """


ORDERS_ADAPTER: TypeAdapter[list[SmsOrder]] = TypeAdapter(list[SmsOrder])


class FiveSimClient:
    """
    Client of 5sim.net: rent a number, wait for its message, give it back.
    """

    def __init__(self, key: str, url: str = FIVE_SIM_URL):
        self.key: str = key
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
            raise FiveSimError('5sim does not accept the API key. Copy it again from 5sim.net')

        try:
            payload: JsonValue = json.loads(text)

        except ValueError:
            payload = text

        if status == 200 and isinstance(payload, dict):
            return payload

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
    def _choose_name(kind: str, name: str, names: list[str]) -> str:
        """
        Return the name that 5sim uses: 'Telegram ' -> 'telegram'.
        """
        key: str = ''.join(letter for letter in name.casefold() if letter.isalnum())
        if key in names:
            return key

        similar: list[str] = difflib.get_close_matches(key, names, n=5, cutoff=0.6)
        hint: str = f', similar: {", ".join(similar)}' if similar else ''

        raise FiveSimError(f'5sim has no {kind} {name!r}{hint}')

    async def _choose_offer(self, product: str, country: str) -> tuple[str, str, str]:
        """
        Return the service, the country and its phone code in the words of the shop of 5sim.
        """
        country_by_name: JsonValue = await self._request('guest/countries')
        country = self._choose_name(kind='country', name=country, names=list(country_by_name))
        offer_by_product: JsonValue = await self._request(f'guest/products/{country}/any')
        product = self._choose_name(
            kind=f'service in {country}',
            name=product,
            names=list(offer_by_product),
        )

        # "england": {"prefix": {"+44": 1}, "text_en": "England", ...}
        prefix: str = next(iter(country_by_name[country]['prefix']))

        return product, country, prefix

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

    async def rent(
        self,
        product: str,
        country: str,
        max_price: float | None = None,
    ) -> SmsOrder:
        """
        Rent a number of a country for the messages of one service.
        """
        product, country, prefix = await self._choose_offer(product=product, country=country)
        known_ids: set[int] = {order.order_id for order in await self._list_orders()}
        params: dict[str, str] = {}
        if max_price is not None:
            params['maxPrice'] = f'{max_price:g}'
        try:
            # maxPrice works only with the operator "any".
            payload: JsonValue = await self._request(
                path=f'user/buy/activation/{country}/any/{product}',
                params=params,
                is_repeatable=False,
            )

        except FiveSimSilentError:
            order: SmsOrder | None = await self._find_new_order(
                known_ids=known_ids,
                product=product,
                country=country,
            )
            if not order:
                raise

            logger.warning('Number found after a broken answer', order_id=order.order_id)
            return order.model_copy(update={'prefix': prefix})

        return SmsOrder.model_validate(payload).model_copy(update={'prefix': prefix})

    async def fetch_order(self, order_id: int) -> SmsOrder:
        """
        Fetch a rented number with its messages.
        """
        return SmsOrder.model_validate(await self._request(f'user/check/{order_id}'))

    async def wait_message(
        self,
        order_id: int,
        seen_count: int,
        timeout_s: float,
    ) -> SmsMessage | None:
        """
        Wait for a message after the seen ones, return None when none has come in time.
        """
        deadline: float = monotonic() + timeout_s
        while True:
            order: SmsOrder = await self.fetch_order(order_id)
            if len(order.messages) > seen_count:
                return order.messages[-1]

            if not order.is_open:
                raise FiveSimError(f'5sim closed the number {order.phone}: {order.status.value}')

            if monotonic() + self.poll_interval_s > deadline:
                return None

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
