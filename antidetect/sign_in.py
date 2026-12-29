import asyncio
import re
import time
from functools import partial
from urllib.parse import SplitResult, urlsplit

from loguru import logger
from patchright.async_api import (
    ElementHandle,
    Error as PlaywrightError,
    Frame,
    Locator,
    Page,
)

from antidetect.browser import ChromeSetup
from antidetect.constants import (
    LOCAL_HOSTS,
    SIGN_IN_ADDRESS_PATTERN,
    SIGN_IN_CHANGED_TEXT,
    SIGN_IN_FIELDS,
    SIGN_IN_HTTP_TEXT,
    SIGN_IN_LOCKED_TEXTS,
    SIGN_IN_NAMED_FIELD,
    SIGN_IN_PASSWORD_FIELD,
)
from antidetect.humanize import attach_humanize
from antidetect.launcher import BrowserSession, Launcher
from antidetect.logins import LoginBook
from antidetect.secret_text import hide_secrets
from antidetect.structures import (
    BrowserKind,
    SignInEnd,
    SiteLogin,
    TwoFactorCode,
    TypedPart,
)
from antidetect.two_factor import TwoFactorMaker
from antidetect.typing_guard import TypingGuard, TypingStoppedError


class SignInError(RuntimeError):
    """
    Page where nothing of an account may be typed.
    """


class SignIn:
    """
    Sign-in of a person with one press: the hand of the profile types an account into its site.
    """

    def __init__(
        self,
        session: BrowserSession,
        book: LoginBook,
        login: SiteLogin,
    ):
        self.session: BrowserSession = session
        self.book: LoginBook = book
        self.login: SiteLogin = login
        self.maker: TwoFactorMaker = TwoFactorMaker()
        self.typed: list[TypedPart] = []
        self.load_timeout_ms: float = 45000.0
        self.reach_timeout_ms: float = 5000.0
        self.type_timeout_ms: float = 30000.0
        self.look_interval_s: float = 0.4
        self.field_wait_s: float = 12.0
        self.code_left_s: float = 6.0
        self.answer_wait_s: float = 8.0
        self.quiet_look_count: int = 4

    def _attach_hand(self):
        """
        Give the pages of the browser the mouse and the keys of a person.
        """
        attach_humanize(
            context=self.session.context,
            setting=True,
            os=ChromeSetup.determine_platform(self.session.profile).value,
            seed=self.session.profile.seed,
            languages=[
                self.session.plan.display_language or 'en-US',
                *self.session.plan.languages,
            ],
            is_abs=self.session.profile.browser is BrowserKind.ABS,
        )

    def _is_own_host(self, url: str) -> bool:
        """
        Check if an address belongs to the site of the account.
        """
        try:
            host: str = urlsplit(url).hostname or ''

        except ValueError:
            return False

        return self.book.is_for_host(site=self.login.site, host=host)

    def _is_own_address(self, url: str) -> bool:
        """
        Check if an address belongs to the site of the account and nobody reads it on its way.
        """
        return self._is_own_host(url) and (
            url.startswith('https://')
            or urlsplit(url).hostname in LOCAL_HOSTS
        )

    def _is_open_text(self, url: str) -> bool:
        """
        Check if the site of the account has opened without encryption.
        """
        return self._is_own_host(url) and not self._is_own_address(url)

    def _list_wanted(self) -> list[TypedPart]:
        """
        Return what the account has and the site has not asked for yet.
        """
        return [
            part
            for part in TypedPart
            if self.login.has_part(part) and part not in self.typed
        ]

    def _describe_error(self, error: PlaywrightError, code: str = '') -> str:
        """
        Return the first line of an error without the secrets of the account.
        """
        return hide_secrets(
            text=error.message.partition('\n')[0],
            secrets=(self.login.password, self.login.login, code),
        )

    async def _find_field(self, page: Page, part: TypedPart) -> Locator | None:
        """
        Return the visible field for a part of the account in the frames of the site.
        """
        frames: list[Frame] = [
            frame
            for frame in page.frames
            if self._is_own_address(frame.url)
        ]
        for frame in frames:
            fields: Locator = frame.locator(SIGN_IN_FIELDS[part]).filter(
                visible=True,
            )
            if part is TypedPart.LOGIN and not await fields.count():
                # Some sites name no login field: '<input type="text"><input type="password">'.
                fields = frame.locator(
                    f'form:has({SIGN_IN_PASSWORD_FIELD}) input[type="text"]',
                ).filter(visible=True)
            if await fields.count():
                return fields.first

        return None

    async def _is_login_page(self, page: Page) -> bool:
        """
        Check if a lone field for an address of mail is no 'Get our news' of the first page.
        """
        parts: SplitResult = urlsplit(page.url)
        is_named: bool = bool(
            re.search(
                SIGN_IN_ADDRESS_PATTERN,
                f'{parts.hostname}{parts.path}',
                re.IGNORECASE,
            ),
        )

        named_fields: Locator = page.locator(SIGN_IN_NAMED_FIELD)

        return is_named or bool(await named_fields.filter(visible=True).count())

    async def _find_parts(self, page: Page) -> list[TypedPart]:
        """
        Return the parts of the account that the page has visible fields for.
        """
        parts: list[TypedPart] = [
            part
            for part in self._list_wanted()
            if await self._find_field(page=page, part=part)
        ]
        is_sure: bool = parts != [TypedPart.LOGIN] or bool(self.login.address)
        if not is_sure and not await self._is_login_page(page):
            return []

        return parts

    async def _wait_parts(self, page: Page) -> list[TypedPart]:
        """
        Wait until the site shows a field that the account can fill, nothing when it does not.
        """
        started_at: float = time.monotonic()
        while time.monotonic() - started_at < self.field_wait_s:
            try:
                parts: list[TypedPart] = await self._find_parts(page)

            except PlaywrightError as error:
                # 'Execution context was destroyed': the page goes on to the next one.
                logger.debug('Fields of a form not read', error=self._describe_error(error))
                parts = []
            if parts:
                return parts

            await asyncio.sleep(self.look_interval_s)

        return []

    async def _make_code(self) -> str:
        """
        Make a 2FA code that lives long enough to be typed.
        """
        code: TwoFactorCode = self.maker.generate_code(
            key=self.login.two_factor,
            at_s=time.time(),
        )
        if code.left_s < self.code_left_s:
            pause_s: float = code.left_s + 0.3
            await asyncio.sleep(pause_s)
            code = self.maker.generate_code(
                key=self.login.two_factor,
                at_s=time.time(),
            )

        return code.text

    async def _find_ready_field(
        self,
        page: Page,
        part: TypedPart,
    ) -> ElementHandle | None:
        """
        Wait until the field of a part takes typing and return its element, not its place.
        """
        is_pressed: bool = False
        started_at: float = time.monotonic()
        while time.monotonic() - started_at < self.field_wait_s:
            try:
                found: Locator | None = await self._find_field(
                    page=page,
                    part=part,
                )
                text_field: ElementHandle | None = (
                    await found.element_handle(timeout=self.reach_timeout_ms)
                    if found
                    else None
                )
                if text_field and await text_field.is_editable():
                    return text_field

                if text_field and not is_pressed:
                    # '<input readonly onfocus="this.readOnly = false">' keeps saved passwords out.
                    is_pressed = await text_field.is_enabled()
                    if is_pressed:
                        await text_field.click(timeout=self.reach_timeout_ms)
                        continue

            except PlaywrightError as error:
                logger.debug('Field of a form not ready', error=self._describe_error(error))
            await asyncio.sleep(self.look_interval_s)

        return None

    def _is_own_place(self, page: Page, address: str) -> bool:
        """
        Check that a document and the tab around it belong to the site of the account.
        """
        return self._is_own_address(address) and self._is_own_address(page.url)

    def _generate_stop(self, page: Page, part: TypedPart) -> SignInError:
        """
        Generate the error that says why a part is not typed.
        """
        if self._is_open_text(page.url):
            return SignInError(SIGN_IN_HTTP_TEXT)

        if not self._is_own_address(page.url):
            return SignInError(
                f'The page is not {self.login.site} any more, nothing else is typed.',
            )

        if part in self.typed:
            return SignInError(SIGN_IN_CHANGED_TEXT)

        return SignInError(SIGN_IN_LOCKED_TEXTS[part])

    async def _type(self, page: Page, part: TypedPart):
        """
        Type a part of the account into the element of the page that was checked.
        """
        text_field: ElementHandle | None = await self._find_ready_field(
            page=page,
            part=part,
        )
        is_code: bool = part is TypedPart.CODE
        text: str = self.login.login
        if part is TypedPart.PASSWORD:
            text = self.login.password
        if is_code and text_field:
            text = await self._make_code()
            # The site can draw the field again while the next code is on its way.
            text_field = await self._find_ready_field(page=page, part=part)
        if not text_field:
            raise self._generate_stop(page=page, part=part)

        guard: TypingGuard = TypingGuard(
            text_field=text_field,
            is_allowed=partial(self._is_own_place, page),
            is_row=is_code,
        )
        self.typed.append(part)
        try:
            async with guard.watch():
                if is_code:
                    # Some sites have a field for each digit and go on to the next one.
                    await text_field.click(timeout=self.reach_timeout_ms)
                    await page.keyboard.type(text)
                else:
                    await text_field.fill(text, timeout=self.type_timeout_ms)

        except TypingStoppedError:
            raise self._generate_stop(page=page, part=part) from None

        except PlaywrightError as error:
            # Trap: Playwright writes the typed text into its error, 'fill("Kq7-violet")'.
            logger.warning(
                'Login not typed',
                site=self.login.site,
                part=part.value,
                error=self._describe_error(error, code=text if is_code else ''),
            )
            raise self._generate_stop(page=page, part=part) from None

    async def _send(self, page: Page):
        """
        Press Enter in a filled form that is still there.
        """
        await asyncio.sleep(self.look_interval_s)
        try:
            if await self._find_field(page=page, part=self.typed[-1]):
                await page.keyboard.press('Enter')

        except PlaywrightError as error:
            logger.debug('Form gone before Enter', error=self._describe_error(error))

    async def _is_open_form(self, page: Page) -> bool:
        """
        Check if a tab shows the login form, a lone login field only at the address of the account.
        """
        if not self._is_own_address(page.url):
            return False

        parts: list[TypedPart] = await self._find_parts(page)
        if parts != [TypedPart.LOGIN] or not self.login.address:
            return bool(parts)

        return urlsplit(page.url).path == urlsplit(self.login.address).path

    async def _find_open_page(self) -> Page | None:
        """
        Return the tab where the form of the site is open already.
        """
        for page in reversed(self.session.context.pages):
            try:
                if await self._is_open_form(page):
                    return page

            except PlaywrightError as error:
                logger.debug('Tab not read', error=self._describe_error(error))
                continue

        return None

    async def _open_page(self) -> Page:
        """
        Open the page with the login form in a new tab.
        """
        page: Page = await self.session.context.new_page()
        address: str = self.login.address or self.login.site
        await page.goto(
            Launcher.complete_url(address),
            timeout=self.load_timeout_ms,
            wait_until='domcontentloaded',
        )
        if self._is_open_text(page.url):
            raise SignInError(SIGN_IN_HTTP_TEXT)

        if not self._is_own_address(page.url):
            host: str = urlsplit(page.url).hostname or page.url
            raise SignInError(
                f'The site has opened {host} instead of {self.login.site}, nothing is typed. If '
                'you sign in there, write this address into the login.',
            )

        return page

    async def _find_refused(self, page: Page) -> TypedPart | None:
        """
        Return the typed part that the page shows a field for again.
        """
        for part in reversed(self.typed):
            if not await self._find_field(page=page, part=part):
                continue

            # The page after a sign-in can ask for an address too: 'Get our news'.
            if part is not TypedPart.LOGIN or await self._is_login_page(page):
                return part

        return None

    async def _wait_answer(self, page: Page) -> TypedPart | None:
        """
        Wait for the answer of the site, return the part that it still asks for.
        """
        quiet_count: int = 0
        refused: TypedPart | None = None
        started_at: float = time.monotonic()
        while time.monotonic() - started_at < self.answer_wait_s:
            await asyncio.sleep(self.look_interval_s)
            try:
                refused = await self._find_refused(page)

            except PlaywrightError as error:
                logger.debug('Answer of a site not read', error=self._describe_error(error))
                quiet_count = 0
                continue

            quiet_count = 0 if refused else quiet_count + 1
            # A page that loads again with 'Wrong password' has no fields for a moment.
            if quiet_count == self.quiet_look_count:
                return None

        return refused

    async def _sign_in(self) -> SignInEnd:
        """
        Type the account step by step and wait for the answer of the site.
        """
        self._attach_hand()
        page: Page = await self._find_open_page() or await self._open_page()
        await page.bring_to_front()
        while self._list_wanted() and (parts := await self._wait_parts(page)):
            for part in parts:
                await self._type(page=page, part=part)
            await self._send(page)
            self.book.mark_used(
                login_id=self.login.login_id,
                profile_id=self.session.profile.profile_id,
            )

        refused: TypedPart | None = None
        if self.typed:
            refused = await self._wait_answer(page)
        logger.info(
            'Login typed',
            profile=self.session.profile.name,
            site=self.login.site,
            parts=[part.value for part in self.typed],
            refused=refused,
        )

        return SignInEnd(typed=self.typed, refused=refused)

    async def run(self) -> SignInEnd:
        """
        Type the account where its site asks for it, return what is typed and what is not taken.
        """
        try:
            return await self._sign_in()

        except PlaywrightError as error:
            reason: str = self._describe_error(error)
            logger.warning('Sign-in stopped', site=self.login.site, error=reason)
            raise SignInError(f'The sign-in stopped: {reason}') from None
