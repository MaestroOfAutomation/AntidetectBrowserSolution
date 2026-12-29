import asyncio
import json
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from functools import partial

from aiohttp import (
    ClientError,
    ClientSession,
    ClientTimeout,
    ClientWebSocketResponse,
    WSMsgType,
)
from fastapi import WebSocket, WebSocketDisconnect
from loguru import logger
from pydantic import ValidationError
from starlette.websockets import WebSocketState

from antidetect.cdp_filter import CdpFilter
from antidetect.gui.api_constants import (
    NAMELESS_ADDRESS_TEXT,
    REPEATED_PARAMETERS,
)
from antidetect.gui.api_errors import API_ERRORS, ApiError, ErrorTranslator
from antidetect.gui.api_structures import ErrorCode, RelayOptions
from antidetect.launcher import BrowserSession
from antidetect.manager import OpenedSession, ProfileManager
from antidetect.structures import Profile, ProfileFields

CLIENT_GONE_ERRORS: tuple[type[Exception], ...] = (
    RuntimeError,
    OSError,
    WebSocketDisconnect,
)


@dataclass(slots=True)
class RelayClients:
    """
    Clients of the relay that one profile has now and the browser that closes with the last one.
    """
    count: int = 0
    closing_session: BrowserSession | None = None
    served_session: BrowserSession | None = None


class CdpRelay:
    """
    Websockets that pass CDP between clients and browsers, starting and closing the browsers.
    """
    options_class: type[RelayOptions] = RelayOptions

    def __init__(self, manager: ProfileManager):
        self.manager: ProfileManager = manager
        self.clients_by_profile: dict[str, RelayClients] = {}
        self.first_command_timeout_s: float = 10.0

    @staticmethod
    def _parse_parameters(websocket: WebSocket) -> dict[str, str | list[str]]:
        """
        Parse the query without the token: '?os=windows&tags=a&tags=b' -> {'os': 'windows', ...}.
        """
        parameters: dict[str, str | list[str]] = {}
        for name, value in websocket.query_params.multi_items():
            if name in REPEATED_PARAMETERS:
                parameters.setdefault(name, []).append(value)
            elif name != 'token':
                parameters[name] = value

        return parameters

    @classmethod
    def _parse_options(
        cls,
        parameters: dict[str, str | list[str]],
    ) -> RelayOptions:
        """
        Parse the parameters of a relay: {'start': 'true'} -> RelayOptions(start=True).
        """
        try:
            return cls.options_class.model_validate(parameters)

        except ValidationError as error:
            raise ErrorTranslator.translate_validation(
                error=error,
                known_names=sorted(cls.options_class.model_fields),
                section='query',
            ) from error

    @classmethod
    def _parse_fields(
        cls,
        parameters: dict[str, str | list[str]],
    ) -> ProfileFields:
        """
        Parse the fields of a throwaway profile from an address.
        """
        try:
            return ProfileFields.model_validate(parameters)

        except ValidationError as error:
            raise ErrorTranslator.translate_validation(
                error=error,
                known_names=sorted({
                    *cls.options_class.model_fields,
                    *ProfileFields.model_fields,
                }),
                section='query',
            ) from error

    async def _send_command(
        self,
        text: str | bytes,
        websocket: WebSocket,
        upstream: ClientWebSocketResponse,
        session: BrowserSession,
    ):
        """
        Send a CDP message of a client to Chrome.
        """
        if isinstance(text, str):
            await upstream.send_str(text)
        else:
            await upstream.send_bytes(text)

    @staticmethod
    async def _pipe_to_browser(
        websocket: WebSocket,
        send: Callable[[str | bytes], Awaitable[None]],
    ):
        """
        Copy CDP messages from the client to Chrome.
        """
        while True:
            message = await websocket.receive()
            if message['type'] == 'websocket.disconnect':
                return

            text: str | None = message.get('text')
            await send(message['bytes'] if text is None else text)

    @staticmethod
    async def _pipe_to_client(
        websocket: WebSocket,
        upstream: ClientWebSocketResponse,
    ):
        """
        Copy CDP messages from Chrome to the client.
        """
        async for message in upstream:
            if message.type is WSMsgType.TEXT:
                await websocket.send_text(message.data)
            elif message.type is WSMsgType.BINARY:
                await websocket.send_bytes(message.data)

    @staticmethod
    async def _read_client(
        websocket: WebSocket,
        cdp_filter: CdpFilter,
        browser_queue: asyncio.Queue[str],
    ):
        """
        Filter CDP messages of the client and wait until Chrome has the result.
        """
        while True:
            message = await websocket.receive()
            if message['type'] == 'websocket.disconnect':
                return

            try:
                cdp_filter.receive_from_client(message.get('text') or message['bytes'].decode())

            except Exception:
                logger.exception('Could not filter a CDP command')
                continue

            await browser_queue.join()

    @staticmethod
    async def _read_browser(
        upstream: ClientWebSocketResponse,
        cdp_filter: CdpFilter,
        client_queue: asyncio.Queue[str],
    ):
        """
        Filter CDP messages of Chrome and wait until the client has the result.
        """
        async for message in upstream:
            if message.type is not WSMsgType.TEXT:
                continue

            try:
                cdp_filter.receive_from_browser(message.data)

            except Exception:
                logger.exception('Could not filter a CDP message of Chrome')
                continue

            await client_queue.join()

    @staticmethod
    async def _write_worker(
        queue: asyncio.Queue[str],
        send: Callable[[str], Awaitable[None]],
    ):
        """
        Send the messages of a queue in their order.
        """
        while True:
            text: str = await queue.get()
            await send(text)
            queue.task_done()

    @staticmethod
    async def _run_pipes(pipes: list[Coroutine[None, None, None]]):
        """
        Run the pipes of a relay until one of them ends.
        """
        tasks: list[asyncio.Task] = [
            asyncio.create_task(pipe)
            for pipe in pipes
        ]
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _relay_raw(
        self,
        websocket: WebSocket,
        upstream: ClientWebSocketResponse,
        send_to_browser: Callable[[str | bytes], Awaitable[None]],
    ):
        """
        Copy CDP messages both ways until one side closes.
        """
        await self._run_pipes([
            self._pipe_to_browser(websocket=websocket, send=send_to_browser),
            self._pipe_to_client(websocket=websocket, upstream=upstream),
        ])

    async def _relay_filtered(
        self,
        websocket: WebSocket,
        upstream: ClientWebSocketResponse,
        send_to_browser: Callable[[str | bytes], Awaitable[None]],
    ):
        """
        Pass CDP messages both ways through the filter until one side closes.
        """
        client_queue: asyncio.Queue[str] = asyncio.Queue()
        browser_queue: asyncio.Queue[str] = asyncio.Queue()
        cdp_filter: CdpFilter = CdpFilter(
            send_to_client=client_queue.put_nowait,
            send_to_browser=browser_queue.put_nowait,
        )
        await self._run_pipes([
            self._read_client(
                websocket=websocket,
                cdp_filter=cdp_filter,
                browser_queue=browser_queue,
            ),
            self._read_browser(
                upstream=upstream,
                cdp_filter=cdp_filter,
                client_queue=client_queue,
            ),
            self._write_worker(queue=client_queue, send=websocket.send_text),
            self._write_worker(queue=browser_queue, send=send_to_browser),
        ])

    async def _refuse_command(self, websocket: WebSocket, refusal: ApiError):
        """
        Answer the first CDP command of a client with a refusal.
        """
        await websocket.accept()
        async with asyncio.timeout(self.first_command_timeout_s):
            command: dict = json.loads(await websocket.receive_text())
        await websocket.send_json({
            'id': command['id'],
            'error': {
                'code': -32000,
                'message': refusal.text,
                'data': f'[{refusal.code.value}]',
            },
        })
        await websocket.close(code=1011, reason=refusal.code.value)

    async def _refuse(self, websocket: WebSocket, error: Exception):
        """
        Answer a handshake with the status and the body of an error of the REST API.
        """
        refusal: ApiError = ErrorTranslator.translate(error)
        user_agent: str = websocket.headers.get('user-agent', '')
        try:
            # Puppeteer hides the body of a refusal: 'Unexpected server response: 409'.
            if user_agent.startswith('Puppeteer'):
                await self._refuse_command(websocket=websocket, refusal=refusal)
            else:
                await websocket.send_denial_response(
                    refusal.generate_response(),
                )

        except CLIENT_GONE_ERRORS:
            return

    async def _start(
        self,
        websocket: WebSocket,
        profile: Profile,
        options: RelayOptions,
    ) -> OpenedSession | None:
        """
        Start a profile while its client waits, None when it has left and nobody else needs that.
        """
        # The first message is {'type': 'websocket.connect'}, the next one tells that it has left.
        await websocket.receive()
        start: asyncio.Task[OpenedSession] = asyncio.create_task(
            self.manager.open_session(
                profile_id=profile.profile_id,
                headless=options.headless,
                # A page that a playwright script leaves open would come back at each next start.
                restore_tabs=False,
                allow_own_ip=options.allow_own_ip,
            ),
        )
        leave: asyncio.Task[object] = asyncio.create_task(websocket.receive())
        await asyncio.wait([start, leave], return_when=asyncio.FIRST_COMPLETED)
        is_alone: bool = self.clients_by_profile[profile.profile_id].count == 1
        is_closing: bool = (
            options.stop
            or self._is_script_throwaway(profile.profile_id)
        )
        if not start.done() and is_alone and is_closing:
            start.cancel()
        await asyncio.wait([start])
        leave.cancel()
        await asyncio.wait([leave])

        return None if start.cancelled() else start.result()

    def _is_script_throwaway(self, profile_id: str) -> bool:
        """
        Check if a profile vanishes with its last client, a new name or the window keeps it.
        """
        profile: Profile | None = self.manager.store.profile_by_id.get(
            profile_id,
        )
        if not profile or not profile.throwaway:
            return False

        return not self.manager.determine_state(profile_id).is_opened_by_person

    def _find_session(self, profile: Profile) -> BrowserSession:
        """
        Return the running browser of a profile or refuse.
        """
        session: BrowserSession | None = self.manager.get_session(
            profile.profile_id,
        )
        if not session or session.closed.is_set():
            raise ApiError(
                code=ErrorCode.PROFILE_NOT_RUNNING,
                detail=(
                    f'{profile.name} is not running: add ?start=true to the address or call '
                    f'POST /api/profiles/{profile.profile_id}/start first'
                ),
            )

        return session

    @staticmethod
    def _describe_stop(profile: Profile) -> str:
        """
        Return the request that closes the browser of a profile.
        """
        return f'POST /api/profiles/{profile.profile_id}/stop'

    async def _open(
        self,
        websocket: WebSocket,
        profile: Profile,
        options: RelayOptions,
    ) -> OpenedSession | None:
        """
        Return the browser that a client drives, None when the client has left before its start.
        """
        opened: OpenedSession | None
        if options.start:
            opened = await self._start(
                websocket=websocket,
                profile=profile,
                options=options,
            )
        else:
            opened = OpenedSession(
                session=self._find_session(profile),
                is_new=False,
            )
        if not opened or opened.is_new:
            return opened

        if not opened.session.cdp_url:
            raise ApiError(
                code=ErrorCode.PROFILE_WITHOUT_CDP,
                detail=(
                    f'{profile.name} runs without a CDP port: stop it and connect again with '
                    '?start=true'
                ),
            )

        # A script that has just given the profile a proxy would show sites the old IP.
        is_ip_old: bool = self.manager.is_proxy_changed(
            self.manager.store.get_profile(profile.profile_id),
        )
        if options.start and is_ip_old:
            raise ApiError(
                code=ErrorCode.NEEDS_RESTART,
                detail=(
                    f'{profile.name} is open with its old proxy: '
                    f'{self._describe_stop(profile)} first'
                ),
            )

        return opened

    async def _pass_cdp(
        self,
        websocket: WebSocket,
        session: BrowserSession,
        is_raw: bool,
    ):
        """
        Connect to Chrome, then pass CDP until the client or Chrome closes.
        """
        if websocket.client_state is WebSocketState.DISCONNECTED:
            return

        profile_name: str = session.profile.name
        # aiohttp applies `total` to the handshake only, not to the open websocket.
        timeout: ClientTimeout = ClientTimeout(total=10.0)
        async with ClientSession(timeout=timeout) as client:
            try:
                # CDP sends a screenshot or a PDF in one message, aiohttp stops at 4 MiB.
                upstream: ClientWebSocketResponse = await client.ws_connect(
                    session.cdp_url,
                    max_msg_size=0,
                )

            except (ClientError, TimeoutError) as error:
                logger.warning('Chrome refused CDP', profile=profile_name, error=str(error))
                raise ApiError(
                    code=ErrorCode.LAUNCH_FAILED,
                    detail=(
                        f'The browser of {profile_name} does not answer: stop the profile and '
                        'start it again'
                    ),
                ) from error

            async with upstream:
                await websocket.accept()
                relay = self._relay_raw if is_raw else self._relay_filtered
                await relay(
                    websocket=websocket,
                    upstream=upstream,
                    send_to_browser=partial(
                        self._send_command,
                        websocket=websocket,
                        upstream=upstream,
                        session=session,
                    ),
                )
        try:
            await websocket.close()

        except CLIENT_GONE_ERRORS:
            return

    async def _serve(
        self,
        websocket: WebSocket,
        profile: Profile,
        options: RelayOptions,
    ):
        """
        Serve one client of a profile, the last one can close the browser.
        """
        profile_id: str = profile.profile_id
        clients: RelayClients = self.clients_by_profile.setdefault(
            profile_id,
            RelayClients(),
        )
        clients.count += 1
        try:
            opened: OpenedSession | None = await self._open(
                websocket=websocket,
                profile=profile,
                options=options,
            )
            if opened:
                # '?start=true&stop=true' leaves a window that was open before.
                clients.served_session = opened.session
                is_own: bool = opened.is_new or not options.start
                if options.stop and is_own:
                    clients.closing_session = opened.session
                await self._pass_cdp(
                    websocket=websocket,
                    session=opened.session,
                    is_raw=options.raw,
                )

        except API_ERRORS as error:
            await self._refuse(websocket=websocket, error=error)

        finally:
            clients.count -= 1
            if not clients.count:
                self.clients_by_profile.pop(profile_id)
        session: BrowserSession | None = self.manager.get_session(profile_id)
        if clients.count or not session:
            return

        # Another API client can have stopped the profile and started it again meanwhile.
        is_closing: bool = session is clients.closing_session
        is_vanishing: bool = (
            session is clients.served_session
            and self._is_script_throwaway(profile_id)
        )
        if is_closing or is_vanishing:
            await self.manager.stop(profile_id)

    async def serve_profile(self, websocket: WebSocket, reference: str):
        """
        Relay the CDP websocket of a profile, starting and closing its browser when asked to.
        """
        if not reference:
            nameless: ApiError = ApiError(
                code=ErrorCode.PROFILE_NOT_FOUND,
                detail=NAMELESS_ADDRESS_TEXT,
            )
            await self._refuse(websocket=websocket, error=nameless)
            return

        try:
            options: RelayOptions = self._parse_options(
                self._parse_parameters(websocket),
            )
            profile: Profile = self.manager.store.get_profile(reference)

        except API_ERRORS as error:
            await self._refuse(websocket=websocket, error=error)
            return

        await self._serve(websocket=websocket, profile=profile, options=options)

    def _parse_address(
        self,
        websocket: WebSocket,
    ) -> tuple[RelayOptions, ProfileFields]:
        """
        Parse the parameters of a new profile: '?os=windows&headless=true' has both kinds.
        """
        parameters: dict[str, str | list[str]] = self._parse_parameters(
            websocket,
        )
        option_parameters: dict[str, str | list[str]] = {
            name: parameters.pop(name)
            for name in self.options_class.model_fields
            if name in parameters
        }

        return (
            self._parse_options(option_parameters),
            self._parse_fields(parameters),
        )

    async def _delete_unused(self, profile: Profile):
        """
        Delete a throwaway profile that no client has any more.
        """
        is_used: bool = profile.profile_id in self.clients_by_profile
        if self._is_script_throwaway(profile.profile_id) and not is_used:
            await self.manager.delete_profile(
                profile_id=profile.profile_id,
                is_cleanup=True,
            )

    async def serve_throwaway(self, websocket: WebSocket):
        """
        Relay the CDP websocket of a new profile that vanishes with its last client.
        """
        try:
            options, fields = self._parse_address(websocket)
            profile: Profile = self.manager.writer.create_profile(
                name=None,
                fields=fields,
                is_throwaway=True,
            )

        except API_ERRORS as error:
            await self._refuse(websocket=websocket, error=error)
            return

        options.start = True
        try:
            await self._serve(
                websocket=websocket,
                profile=profile,
                options=options,
            )

        finally:
            await self._delete_unused(profile)
