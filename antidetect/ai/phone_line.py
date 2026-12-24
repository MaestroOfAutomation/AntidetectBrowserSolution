import asyncio
import contextlib
import re
from collections.abc import Awaitable, Callable
from time import monotonic

from loguru import logger

from antidetect.ai.constants import RENT_ANSWERS, STOCK_ANSWERS
from antidetect.ai.five_sim import FiveSimClient, FiveSimError
from antidetect.ai.secret_guard import SecretGuard
from antidetect.ai.structures import (
    NumberChoice,
    OperatorOffer,
    RentedNumber,
    SmsMessage,
    SmsOrder,
)
from antidetect.ai.value_book import ValueBook
from antidetect.structures import utc_now


class PhoneLineError(RuntimeError):
    """
    A run gets no number or no code, the text goes to the model.
    """


class PhoneLine:
    """
    Phone number of a run: 5sim rents it when the model types it and reads its messages.
    """

    def __init__(
        self,
        sms: FiveSimClient,
        book: ValueBook,
        number_names: list[str],
        code_names: list[str],
        find_choice: Callable[[], NumberChoice],
        renew_choice: Callable[[], NumberChoice],
        asks_always: bool,
        on_number: Callable[[RentedNumber], None],
    ):
        self.sms: FiveSimClient = sms
        self.book: ValueBook = book
        self.number_names: list[str] = number_names
        self.code_names: list[str] = code_names
        self.find_choice: Callable[[], NumberChoice] = find_choice
        self.renew_choice: Callable[[], NumberChoice] = renew_choice
        self.asks_always: bool = asks_always
        self.on_number: Callable[[RentedNumber], None] = on_number
        self.order: SmsOrder | None = None
        self.purchase: asyncio.Task[SmsOrder] | None = None
        self.rent_count: int = 0
        self.is_refused: bool = False
        self.is_number_typed: bool = False
        self.seen_sms_count: int = 0
        self.untyped_code: str = ''
        self.typed_digits: str = ''
        self.typed_text: str = ''
        self.wait_deadline: float | None = None
        self.is_resend_asked: bool = False
        self.expiry_guard: asyncio.Task[None] | None = None
        self.expiry_margin_s: float = 20.0
        # A run that goes on has the number that it has rented before.
        for name in number_names:
            if name in book.text_by_name:
                self._keep_text(name=name, phone=book.text_by_name[name])

    @property
    def has_text(self) -> bool:
        """
        Check if the run knows its number.
        """
        return any(name in self.book.text_by_name for name in self.number_names)

    @property
    def names(self) -> set[str]:
        """
        Return the values that come with a number: 'mobile', 'mobile_local', 'code'.
        """
        local_names: list[str] = [f'{name}_local' for name in self.number_names]

        return {*self.number_names, *local_names, *self.code_names}

    def _keep_text(self, name: str, phone: str):
        """
        Keep a number as a value, also without the code of its country.
        """
        self.book.text_by_name |= {
            name: phone,
            f'{name}_local': phone.removeprefix(self.find_choice().prefix),
        }

    def _forget_text(self):
        """
        Leave the values without a number, the next typing rents another one.
        """
        for name in self.number_names:
            self.book.text_by_name.pop(name, None)
            self.book.text_by_name.pop(f'{name}_local', None)

    def generate_values(self) -> list[str]:
        """
        Generate what the model has to know about a number and a code that are not there yet.
        """
        choice: NumberChoice = self.find_choice()
        number_lines: list[str] = [
            (
                f'{{{name}}} is a phone number of {choice.country_title}, {choice.prefix}, for '
                'messages only. The browser rents it for money when you type it: type it only '
                f'where the site takes a phone number. {{{name}_local}} is the same number without '
                f'{choice.prefix}, for a site with the country in a field of its own'
            )
            for name in self.number_names
            if name not in self.book.text_by_name
        ]
        code_lines: list[str] = [
            (
                f'{{{name}}} is typed already, typed again it waits for the next message'
                if name in self.book.text_by_name and not self.untyped_code
                else f'{{{name}}} is the code that the site sends to '
                f'{{{self.number_names[0]}}}: do not wait and do not ask for it, type the word '
                f'{{{name}}} once, into the first field for it, and the browser waits for the '
                'message'
            )
            for name in self.code_names
        ]

        return number_lines + code_lines

    def _report_number(self, is_open: bool):
        """
        Tell the run what has become of the rented number.
        """
        self.on_number(
            RentedNumber(
                order_id=self.order.order_id,
                phone=self.order.phone,
                product=self.order.product,
                country=self.order.country,
                price=self.order.price,
                is_open=is_open,
                has_message=self.seen_sms_count > 0,
                expires=self.order.expires,
            ),
        )

    def _count_left_seconds(self) -> float:
        """
        Return how long 5sim keeps the number open.
        """
        return (self.order.expires - utc_now()).total_seconds() - self.expiry_margin_s

    def _forget_number(self, is_open: bool):
        """
        Leave a number, one that is still open stays in the run until 5sim answers.
        """
        self._report_number(is_open=is_open)
        if self.seen_sms_count == 0:
            self._forget_text()
        self.order = None
        if self.expiry_guard:
            self.expiry_guard.cancel()
            self.expiry_guard = None

    async def give_back(self):
        """
        Close the order of the rented number, without a message its money comes back.
        """
        # Trap: a run stopped in the middle of a purchase has its number paid a second later.
        if self.purchase:
            with contextlib.suppress(FiveSimError):
                self.order = await self.purchase
            self.purchase = None
        if not self.order:
            return

        order_id: int = self.order.order_id
        is_open: bool = False
        try:
            await self.sms.give_back(order_id)

        except FiveSimError as error:
            logger.warning('Number not given back', order_id=order_id, error=str(error))
            is_open = True

        self._forget_number(is_open=is_open)

    async def _guard_expiry(self):
        """
        Cancel the number before it expires while a run waits for the person.
        """
        # 5sim returns the money of a cancelled number always, of an expired one only sometimes.
        await asyncio.sleep(max(self._count_left_seconds() + self.expiry_margin_s / 2, 0.0))
        if self.seen_sms_count == 0:
            self.expiry_guard = None
            await self.give_back()

    def _generate_question(self, choice: NumberChoice, price: float) -> str:
        """
        Generate what the person has to allow before a number is rented, '' when nothing.
        """
        if self.rent_count >= choice.max_numbers:
            return (
                f'This run has rented {self.rent_count} numbers. Go on with others? One costs '
                f'${price:g} now.'
            )

        if price > choice.max_price:
            return (
                f'{choice.title}: a number costs ${price:g} now, more than your '
                f'${choice.max_price:g}. Rent it?'
            )

        if self.asks_always:
            return f'{choice.title}: rent a number for ${price:g}?'

        return ''

    async def _rent(self, ask_person: Callable[..., Awaitable[str]]) -> str:
        """
        Rent a number of the operator that the person has chosen.
        """
        if self.is_refused:
            raise PhoneLineError('the person rents no number: ask for a number of their own')

        choice: NumberChoice = self.find_choice()
        offer: OperatorOffer | None = await self.sms.find_offer(choice)
        while not offer:
            answer: str = await ask_person(
                f'{choice.title}: 5sim has no numbers now. Choose another operator in the task, '
                'then try again.',
                STOCK_ANSWERS,
            )
            if SecretGuard.is_no(answer):
                self.is_refused = True
                raise PhoneLineError('5sim has no such numbers now')

            choice = self.renew_choice()
            offer = await self.sms.find_offer(choice)
        question: str = self._generate_question(choice=choice, price=offer.price)
        if question:
            self.is_refused = not SecretGuard.is_yes(await ask_person(question, RENT_ANSWERS))
            if self.is_refused:
                raise PhoneLineError('the person rents no number: ask for a number of their own')

            if self.rent_count >= choice.max_numbers:
                self.rent_count = 0
        self.purchase = asyncio.create_task(
            self.sms.rent(
                choice=choice,
                max_price=max(offer.price, choice.max_price),
            ),
        )
        self.order = await asyncio.shield(self.purchase)
        self.purchase = None
        self.rent_count += 1
        self.is_number_typed = False
        self.seen_sms_count = 0
        self.untyped_code = ''
        self.wait_deadline = None
        self.is_resend_asked = False
        for name in self.number_names:
            self._keep_text(name=name, phone=self.order.phone)
        self._report_number(is_open=True)
        self.expiry_guard = asyncio.create_task(self._guard_expiry())
        logger.info('Number rented', order_id=self.order.order_id, price=self.order.price)

        return f'rented {self.order.phone} for ${self.order.price:g}'

    def _read_messages(self, messages: list[SmsMessage]) -> str:
        """
        Keep the code of the last message and return this message in words.
        """
        # A site that sends its code twice takes only the last one.
        message: SmsMessage = messages[-1]
        self.seen_sms_count = len(messages)
        # The next message of the same number gets the whole time again.
        self.wait_deadline = None
        self.is_resend_asked = False
        self._report_number(is_open=True)
        if not message.code:
            raise PhoneLineError(
                f'a message without a clear code, type what the site needs from it: {message.text}',
            )

        self.untyped_code = message.code
        self.typed_text = ''
        for name in self.code_names:
            self.book.text_by_name[name] = message.code

        return f'the message: {message.text or message.code}'

    async def _end_wait(self, order_id: int) -> str:
        """
        Cancel the number that has got no message in time.
        """
        if self.seen_sms_count:
            raise PhoneLineError('no new message has come, the number stays open')

        order: SmsOrder = await self.sms.cancel(order_id)
        # The server of 5sim can answer after 'expires', the guard has closed the number then.
        if self.order:
            if order.messages:
                return self._read_messages(order.messages)

            logger.info('Number cancelled without a message', order_id=order_id)
            self._forget_number(is_open=False)

        raise PhoneLineError(
            'no message has come, the number is given back and its money too: go back to the field '
            f'for the phone and type {{{self.number_names[0]}}} there, it is another number now',
        )

    async def _wait_code(self) -> str:
        """
        Wait for the next message to the number, cancel the number when none comes.
        """
        if self.untyped_code:
            return ''

        if not self.order:
            raise PhoneLineError(
                'the number is closed and gets no more messages: ask the person for the code'
                if self.has_text
                else f'no number is rented: type {{{self.number_names[0]}}} into the site first',
            )

        if not self.is_number_typed:
            raise PhoneLineError('the site does not have the number yet: type it there and send it')

        choice: NumberChoice = self.find_choice()
        order_id: int = self.order.order_id
        if self.wait_deadline is None:
            self.wait_deadline = monotonic() + min(choice.wait_s, self._count_left_seconds())
        timeout_s: float = max(self.wait_deadline - monotonic(), 0.0)
        is_resend_ahead: bool = (
            not self.is_resend_asked
            and 0.0 < choice.resend_s < timeout_s
        )
        messages: list[SmsMessage] = await self.sms.wait_messages(
            order_id=order_id,
            seen_count=self.seen_sms_count,
            timeout_s=choice.resend_s if is_resend_ahead else timeout_s,
        )
        if messages:
            return self._read_messages(messages)

        if is_resend_ahead:
            self.is_resend_asked = True
            raise PhoneLineError(
                'no message yet: press the button of the site that sends it again if there is '
                f'one, then type {{{self.code_names[0]}}} again',
            )

        return await self._end_wait(order_id)

    async def prepare(self, text: str, ask_person: Callable[..., Awaitable[str]]) -> str:
        """
        Rent the number or wait for the code that a text has, return what has come.
        """
        names: list[str] = ValueBook.list_names(text)
        if not self.has_text and any(
            name.removesuffix('_local') in self.number_names
            for name in names
        ):
            return await self._rent(ask_person)

        if any(name in self.code_names for name in names):
            return await self._wait_code()

        return ''

    def mark_number(self, text: str):
        """
        Remember that the site has got the number.
        """
        # A site can have fields of 3, 3 and 4 for a number.
        self.typed_digits += re.sub(r'\D', '', text)
        if self.order and self.typed_digits.endswith(self.order.phone[-7:]):
            self.is_number_typed = True

    def mark_code(self, text: str):
        """
        Remember that the site has got the code, the next one needs another message.
        """
        # A site can have two fields of three for a code.
        self.typed_text += text
        if self.untyped_code and self.untyped_code in self.typed_text:
            self.untyped_code = ''

    async def take_another(self) -> str:
        """
        Give back a number that a site refuses.
        """
        if not self.has_text:
            raise PhoneLineError('no number is rented yet')

        await self.give_back()
        self._forget_text()

        return f'the number is given back, {{{self.number_names[0]}}} is another one now'
