import asyncio
import sys
from collections.abc import Callable
from urllib.parse import urlsplit

from loguru import logger
from patchright.async_api import (
    BrowserContext,
    CDPSession,
    Error as PlaywrightError,
    Worker,
)
from pydantic import JsonValue

from antidetect.abs_features import AbsFeatures
from antidetect.constants import (
    PASSKEY_AGAIN_CONFIRM,
    PASSKEY_AGAIN_TEXT,
    PASSKEY_ALGORITHM_ERROR,
    PASSKEY_CANCEL,
    PASSKEY_CREATE,
    PASSKEY_CREATE_NOTE,
    PASSKEY_CREATE_TEXT,
    PASSKEY_CREATE_TITLE,
    PASSKEY_EXTENSION_PATH,
    PASSKEY_FEATURE,
    PASSKEY_KEY,
    PASSKEY_KEY_TEXT,
    PASSKEY_KNOWN_CONFIRM,
    PASSKEY_KNOWN_ERROR,
    PASSKEY_KNOWN_TEXT,
    PASSKEY_LINK_NOTE,
    PASSKEY_NONE_TEXT,
    PASSKEY_OTHER,
    PASSKEY_OTHER_TEXT,
    PASSKEY_PICK_TEXT,
    PASSKEY_REFUSE,
    PASSKEY_REFUSED_ERROR,
    PASSKEY_SIGN_IN_TITLE,
    PASSKEY_UNUSED,
    PASSKEY_USED_IN,
    PASSKEY_WORKER_NAME,
)
from antidetect.launcher import BrowserSession
from antidetect.login_vault import VAULT_ERRORS
from antidetect.logins import LoginBook
from antidetect.passkeys import PasskeyMaker, PasskeyRequestError
from antidetect.structures import (
    BrowserKind,
    NewPasskey,
    Passkey,
    PasskeyAction,
    PasskeyEvent,
    PasskeyRequest,
    Profile,
    Settings,
    SiteLogin,
)


class PasskeyLink:
    """
    Passkeys of the vault in one running browser.
    """

    def __init__(
        self,
        session: BrowserSession,
        book: LoginBook,
        translate: Callable[..., str],
    ):
        self.session: BrowserSession = session
        self.book: LoginBook = book
        self.translate: Callable[..., str] = translate
        self.maker: PasskeyMaker = PasskeyMaker()
        self.worker: Worker | None = None
        self.extension_id: str = ''
        self.listener: asyncio.Task[None] | None = None
        self.pause: asyncio.Task[None] | None = None
        self.request_by_id: dict[int, PasskeyRequest] = {}
        self.worker_wait_ms: float = 10000.0
        self.pause_s: float = 120.0
        self.window_size: tuple[int, int] = (440, 420)
        self.is_mac: bool = sys.platform == 'darwin'

    def _get_profile(self) -> Profile:
        """
        Return the profile with the tags that it has now.
        """
        return self.book.store.get_profile(self.session.profile.profile_id)

    def _list_choices(
        self,
        request: PasskeyRequest,
    ) -> list[tuple[SiteLogin, Passkey]]:
        """
        Return the passkeys that can answer a request to sign in.
        """
        return [
            (login, passkey)
            for login, passkey in self.book.list_passkeys(
                rp_id=request.rp_id,
                profile=self._get_profile(),
            )
            if not request.listed_ids
            or passkey.passkey_id in request.listed_ids
        ]

    def _is_known(self, request: PasskeyRequest) -> bool:
        """
        Check if the site knows a passkey of the vault that it asks not to make again.
        """
        return any(
            passkey.passkey_id in request.listed_ids
            for _, passkey in self.book.list_passkeys(
                rp_id=request.rp_id,
                profile=self._get_profile(),
            )
        )

    def _describe_use(self, login: SiteLogin) -> str:
        """
        Return the profiles that have used an account.
        """
        names: list[str] = [
            self.book.store.profile_by_id[profile_id].name
            for profile_id in login.used_at_by_profile
            if profile_id in self.book.store.profile_by_id
        ]
        if not names:
            return self.translate(PASSKEY_UNUSED)

        return self.translate(PASSKEY_USED_IN, names=', '.join(names))

    def _is_link_news(self, logins: list[SiteLogin]) -> bool:
        """
        Check if a sign-in can link this profile with another one and the person does not know it.
        """
        profile_id: str = self.session.profile.profile_id
        is_elsewhere: bool = any(
            login.used_at_by_profile.keys() - {profile_id}
            and profile_id not in login.used_at_by_profile
            for login in logins
        )

        return is_elsewhere and not self.book.vault.read().is_link_told

    def _generate_view(self, request: PasskeyRequest) -> dict[str, JsonValue]:
        """
        Generate the texts of the window for a request.
        """
        is_new: bool = request.action is PasskeyAction.CREATE
        title: str = PASSKEY_CREATE_TITLE if is_new else PASSKEY_SIGN_IN_TITLE
        view: dict[str, JsonValue] = {
            'title': self.translate(title, site=request.rp_id),
            'text': '',
            'note': '',
            'accounts': [],
            'confirm': '',
            'cancel': self.translate(PASSKEY_REFUSE if is_new else PASSKEY_CANCEL),
            'other': self.translate(PASSKEY_KEY if self.is_mac else PASSKEY_OTHER),
            'again': self.translate(PASSKEY_AGAIN_TEXT),
            'againConfirm': self.translate(PASSKEY_AGAIN_CONFIRM),
            'theme': self.book.store.settings.theme.value,
        }
        try:
            if request.needs_other_device:
                view['text'] = self.translate(
                    PASSKEY_KEY_TEXT if self.is_mac else PASSKEY_OTHER_TEXT,
                )
            elif is_new and self._is_known(request):
                view['text'] = self.translate(PASSKEY_KNOWN_TEXT)
                view['confirm'] = self.translate(PASSKEY_KNOWN_CONFIRM)
            elif is_new:
                view['text'] = self.translate(
                    PASSKEY_CREATE_TEXT,
                    login=(
                        request.user_name
                        or request.display_name
                        or request.rp_id
                    ),
                )
                view['confirm'] = self.translate(PASSKEY_CREATE)
                view['note'] = self.translate(PASSKEY_CREATE_NOTE)
            else:
                choices: list[tuple[SiteLogin, Passkey]] = self._list_choices(
                    request,
                )
                view['text'] = self.translate(
                    PASSKEY_PICK_TEXT if choices else PASSKEY_NONE_TEXT,
                )
                view['accounts'] = [
                    {
                        'key': passkey.passkey_id,
                        'title': passkey.user_name or login.login or login.site,
                        'detail': self._describe_use(login),
                    }
                    for login, passkey in choices
                ]
                if self._is_link_news([login for login, _ in choices]):
                    view['note'] = self.translate(PASSKEY_LINK_NOTE)

        except VAULT_ERRORS as error:
            view['text'] = self.translate(str(error))

        return view

    async def _send_answer(
        self,
        action: PasskeyAction,
        request_id: int,
        answer: str = '',
        error: dict[str, str] | None = None,
    ):
        """
        Send an answer or an error to the site.
        """
        self.request_by_id.pop(request_id, None)
        try:
            await self.worker.evaluate(
                'answer => self.answer(answer)',
                {
                    'action': action.value,
                    'requestId': request_id,
                    'responseJson': answer,
                    'error': error,
                },
            )

        except PlaywrightError as failure:
            # The page is gone or the time of the request is over: 'Invalid requestId'.
            logger.info('Answer of a passkey not needed', error=failure.message)

    async def _answer(
        self,
        request: PasskeyRequest,
        answer: str = '',
        error: dict[str, str] | None = None,
    ):
        """
        Answer a request of the site.
        """
        await self._send_answer(
            action=request.action,
            request_id=request.request_id,
            answer=answer,
            error=error,
        )

    async def _refuse(self, event: PasskeyEvent):
        """
        Free a site from a request that the app cannot handle, else it waits for minutes.
        """
        known: PasskeyRequest | None = self.request_by_id.get(event.request_id)
        # Trap: `'end' in PasskeyAction` raises TypeError before Python 3.12.
        if not known and event.kind not in set(PasskeyAction):
            return

        await self._send_answer(
            action=known.action if known else PasskeyAction(event.kind),
            request_id=event.request_id,
            error=PASSKEY_REFUSED_ERROR,
        )

    async def _create(
        self,
        request: PasskeyRequest,
        login_id: str | None = None,
    ):
        """
        Create a passkey, keep it in the vault and only then give it to the site.
        """
        created: NewPasskey = self.maker.create(request)
        self.book.add_passkey(
            passkey=created.passkey,
            profile=self._get_profile(),
            login_id=login_id,
        )
        await self._answer(request=request, answer=created.answer)
        logger.info('Passkey created', site=request.rp_id)

    async def _sign(
        self,
        request: PasskeyRequest,
        login: SiteLogin,
        passkey: Passkey,
    ):
        """
        Sign in to a site with a passkey.
        """
        self.book.mark_used(
            login_id=login.login_id,
            profile_id=self.session.profile.profile_id,
        )
        await self._answer(
            request=request,
            answer=self.maker.sign(request=request, passkey=passkey),
        )
        logger.info('Signed in with a passkey', site=request.rp_id)

    def _list_granted_ids(self, request: PasskeyRequest) -> set[str]:
        """
        Return the accounts that a person has given to the AI task on the page of a request.
        """
        host: str = urlsplit(request.origin).hostname or ''

        return {
            login_id
            for run_id, login_ids in self.session.login_ids_by_run_id.items()
            if any(
                urlsplit(page.url).hostname == host
                for page in self.session.pages_by_run_id.get(run_id, [])
            )
            for login_id in login_ids
        }

    async def _answer_task(self, request: PasskeyRequest) -> bool:
        """
        Answer a request of an AI task with the account that the person has given to it.
        """
        granted_ids: set[str] = self._list_granted_ids(request)
        if not granted_ids or request.needs_other_device:
            return False

        if request.action is PasskeyAction.GET:
            for login, passkey in self._list_choices(request):
                if login.login_id in granted_ids:
                    await self._sign(
                        request=request,
                        login=login,
                        passkey=passkey,
                    )
                    return True

            return False

        if self._is_known(request):
            return False

        for login_id in granted_ids:
            login = self.book.get_login(login_id)
            if self.book.is_for_host(site=login.site, host=request.rp_id):
                await self._create(request=request, login_id=login_id)
                return True

        return False

    async def _take_request(self, event: PasskeyEvent):
        """
        Answer a request of a site or show the person its window.
        """
        action: PasskeyAction = PasskeyAction(event.kind)
        request: PasskeyRequest = self.maker.parse_request(
            action=action,
            request_id=event.request_id,
            details=event.text,
        )
        self.request_by_id[request.request_id] = request
        is_new: bool = action is PasskeyAction.CREATE
        if is_new and not self.maker.is_supported(request):
            await self._answer(request=request, error=PASSKEY_ALGORITHM_ERROR)
            return

        try:
            if await self._answer_task(request):
                return

        except VAULT_ERRORS as error:
            logger.warning('Logins do not open for a task', error=str(error))

        # Nobody sees a window here: the request waits for its end as in Chrome without a person.
        if self.session.plan.headless:
            return

        width, height = self.window_size
        await self.worker.evaluate(
            'question => self.ask(question)',
            {
                'requestId': request.request_id,
                'view': self._generate_view(request),
                'width': width,
                'height': height,
            },
        )

    async def _pause_worker(self):
        """
        Leave passkeys to the browser itself for a while, it knows phones and security keys.
        """
        try:
            await self.worker.evaluate(
                '() => chrome.webAuthenticationProxy.detach()',
            )
            await asyncio.sleep(self.pause_s)
            await self._attach()

        except PlaywrightError as error:
            logger.warning('Passkeys not turned on again', error=error.message)

    async def _take_choice(self, request: PasskeyRequest, choice: str):
        """
        Do what the person has pressed in the window.
        """
        if choice == 'other':
            await self._answer(request=request, error=PASSKEY_REFUSED_ERROR)
            self.pause = asyncio.create_task(self._pause_worker())
            return

        if choice == 'cancel':
            await self._answer(request=request, error=PASSKEY_REFUSED_ERROR)
            return

        if request.action is PasskeyAction.CREATE and self._is_known(request):
            await self._answer(request=request, error=PASSKEY_KNOWN_ERROR)
            return

        if request.action is PasskeyAction.CREATE:
            await self._create(request)
            return

        for login, passkey in self._list_choices(request):
            if passkey.passkey_id == choice:
                if self._is_link_news([login]):
                    self.book.mark_link_told()
                await self._sign(request=request, login=login, passkey=passkey)
                return

        await self._answer(request=request, error=PASSKEY_REFUSED_ERROR)

    async def _take_event(self, event: PasskeyEvent):
        """
        Handle an event of the extension.
        """
        if event.kind == 'end':
            self.request_by_id.pop(event.request_id, None)
            return

        if event.kind != 'choice':
            await self._take_request(event)
            return

        request: PasskeyRequest | None = self.request_by_id.get(
            event.request_id,
        )
        if not request:
            return

        try:
            await self._take_choice(request=request, choice=event.text)

        except VAULT_ERRORS as error:
            logger.warning('Passkey not used', error=str(error))
            await self._answer(request=request, error=PASSKEY_REFUSED_ERROR)

    async def _answer_event(self, raw_event: dict[str, JsonValue]):
        """
        Handle an event of the extension, a site gets an answer also when that fails.
        """
        event: PasskeyEvent = PasskeyEvent(
            kind=raw_event['kind'],
            request_id=raw_event['requestId'],
            text=raw_event['text'],
        )
        try:
            await self._take_event(event)

        except Exception:
            await self._refuse(event)
            raise

    async def _listen_worker(self):
        """
        Handle the requests of sites until the browser closes.
        """
        while not self.session.closed.is_set():
            try:
                raw_event: dict[str, JsonValue] = await self.worker.evaluate(
                    '() => self.next()',
                )

            except PlaywrightError as error:
                logger.debug('Passkeys of a browser end', error=error.message)
                return

            try:
                await self._answer_event(raw_event)

            except (PasskeyRequestError, PlaywrightError) as error:
                logger.warning('Request of a passkey failed', error=str(error))
                continue

            except Exception:
                logger.exception('Failed to handle a passkey')
                continue

    async def _attach(self):
        """
        Take the passkeys of all pages from the browser.
        """
        # Only one extension gets them: 'Error: Another extension is already attached'.
        await self.worker.evaluate('() => chrome.webAuthenticationProxy.attach()')

    async def start(self):
        """
        Load the extension into the browser and take its requests.
        """
        context: BrowserContext = self.session.context
        devtools: CDPSession = await context.browser.new_browser_cdp_session()
        try:
            async with context.expect_event(
                'serviceworker',
                predicate=lambda worker: (
                    worker.url.endswith(PASSKEY_WORKER_NAME)
                ),
                timeout=self.worker_wait_ms,
            ) as started:
                loaded: dict[str, str] = await devtools.send(
                    'Extensions.loadUnpacked',
                    {'path': str(PASSKEY_EXTENSION_PATH)},
                )
            self.worker = await started.value

        finally:
            await devtools.detach()
        self.extension_id = loaded['id']
        await self._attach()
        self.listener = asyncio.create_task(self._listen_worker())

    async def stop(self):
        """
        Give the passkeys back to the browser and take the extension out of it.
        """
        for task in (self.listener, self.pause):
            if task:
                task.cancel()
        if not self.extension_id:
            return

        context: BrowserContext = self.session.context
        devtools: CDPSession = await context.browser.new_browser_cdp_session()
        try:
            await devtools.send('Extensions.uninstall', {'id': self.extension_id})

        finally:
            await devtools.detach()


class PasskeyDesk:
    """
    Passkeys of the vault in all running browsers of the app.
    """

    def __init__(self, book: LoginBook):
        self.book: LoginBook = book
        self.link_by_session: dict[BrowserSession, PasskeyLink] = {}
        self.translate: Callable[..., str] = self._fill

    @staticmethod
    def _fill(text: str, **values: object) -> str:
        """
        Fill the fields of an English text.
        """
        return text.format(**values) if values else text

    def is_attached(self, session: BrowserSession) -> bool:
        """
        Check if sites in a browser get the passkeys of the vault.
        """
        return session in self.link_by_session

    def is_on(self, browser: BrowserKind) -> bool:
        """
        Check if the vault answers in a browser: as the person says, else where no site notices it.
        """
        settings: Settings = self.book.store.settings
        if settings.has_passkeys is not None:
            return settings.has_passkeys

        return (
            browser is BrowserKind.ABS
            and PASSKEY_FEATURE in AbsFeatures(settings).list_names()
        )

    @staticmethod
    async def _stop(link: PasskeyLink):
        """
        Take the extension out of a browser that can be closed already.
        """
        try:
            await link.stop()

        except PlaywrightError as error:
            logger.warning('Passkeys not turned off', error=error.message)

    async def attach(self, session: BrowserSession):
        """
        Give the passkeys of the vault to a browser.
        """
        if session in self.link_by_session:
            return

        if not await asyncio.to_thread(self.is_on, session.profile.browser):
            return

        # The keychain can ask for its password here, not in front of a site that waits.
        await asyncio.to_thread(self.book.vault.determine_state)
        link: PasskeyLink = PasskeyLink(
            session=session,
            book=self.book,
            translate=self.translate,
        )
        try:
            await link.start()

        except PlaywrightError as error:
            logger.warning(
                'Passkeys not turned on in a browser',
                profile=session.profile.name,
                error=error.message,
            )
            await self._stop(link)
            return

        self.link_by_session[session] = link

    def forget(self, session: BrowserSession):
        """
        Forget a browser that is closed.
        """
        link: PasskeyLink | None = self.link_by_session.pop(session, None)
        if link and link.listener:
            link.listener.cancel()
        if link and link.pause:
            link.pause.cancel()

    async def detach(self, session: BrowserSession):
        """
        Take the passkeys of the vault out of a running browser.
        """
        link: PasskeyLink | None = self.link_by_session.pop(session, None)
        if link:
            await self._stop(link)
