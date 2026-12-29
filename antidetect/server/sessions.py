import asyncio
import json
from pathlib import Path
from time import monotonic
from typing import Any

from aiohttp import ClientWebSocketResponse
from fastapi import WebSocket
from fastapi.responses import JSONResponse
from loguru import logger
from pydantic import JsonValue

from antidetect.cdp_filter import CdpMessage
from antidetect.gui.api_errors import API_ERRORS, ApiError
from antidetect.gui.cdp_relay import CdpRelay, RelayClients
from antidetect.launcher import BrowserSession
from antidetect.manager import ProfileEvent, ProfileManager
from antidetect.server.constants import (
    DOWNLOAD_METHODS,
    DOWNLOADS_DIR,
    DRAG_METHOD,
    FILE_METHOD_TEXT,
    FILE_METHODS,
    STATUS_CODE_BY_ERROR,
)
from antidetect.server.structures import (
    ServerErrorCode,
    ServerSession,
    SessionBody,
    SessionOptions,
)
from antidetect.structures import (
    BrowserKind,
    Profile,
    ProfileFields,
    ProfileStatus,
    ProxyEntry,
)


class ServerError(ApiError):
    """
    Refusal of the browser server with its stable code.
    """

    def __init__(self, code: ServerErrorCode, detail: str):
        super().__init__(code=code, detail=detail)

    def generate_response(self) -> JSONResponse:
        """
        Generate the HTTP answer.
        """
        content: dict[str, JsonValue] = {
            'detail': self.text,
            'code': self.code.value,
        }

        return JSONResponse(
            content=content,
            status_code=STATUS_CODE_BY_ERROR[self.code],
        )


class SessionRelay(CdpRelay):
    """
    Browsers of the server, each one with a profile of its own, and the websockets that drive them.
    """
    options_class: type[SessionOptions] = SessionOptions

    def __init__(
        self,
        manager: ProfileManager,
        limit: int,
        idle_timeout_s: float,
        time_limit_s: float | None,
    ):
        super().__init__(manager)
        self.limit: int = limit
        self.idle_timeout_s: float = idle_timeout_s
        self.time_limit_s: float | None = time_limit_s
        self.check_interval_s: float = 1.0
        self.place_timeout_s: float = 20.0
        self.places: asyncio.Semaphore = asyncio.Semaphore(limit)
        self.session_by_id: dict[str, ServerSession] = {}
        manager.subscribe(self._on_profile_event)

    @staticmethod
    def _is_file_command(
        method: str | None,
        parameters: dict[str, Any],
    ) -> bool:
        """
        Check if a CDP command takes a file of the server.
        """
        # {'type': 'drop', 'data': {'files': ['/etc/hosts']}} drops a file of this computer.
        if method == DRAG_METHOD and 'files' in parameters.get('data', {}):
            return bool(parameters['data']['files'])

        if 'perfettoConfig' in parameters:
            # Perfetto writes a trace of 'Tracing.start' into the 'output_path' of its settings.
            return True

        return method in FILE_METHODS

    async def _send_command(
        self,
        text: str | bytes,
        websocket: WebSocket,
        upstream: ClientWebSocketResponse,
        session: BrowserSession,
    ):
        """
        Send a CDP message to Chrome, but not one that reads or writes files of the server.
        """
        if not self.manager.hides_files:
            await super()._send_command(
                text=text,
                websocket=websocket,
                upstream=upstream,
                session=session,
            )
            return

        command: CdpMessage = json.loads(text)
        method: str | None = command.get('method')
        parameters: dict[str, Any] = command.get('params', {})
        if self._is_file_command(method=method, parameters=parameters):
            answer: CdpMessage = {
                'id': command.get('id'),
                'error': {
                    'code': -32000,
                    'message': FILE_METHOD_TEXT.format(method=method),
                },
            }
            if 'sessionId' in command:
                answer['sessionId'] = command['sessionId']
            await websocket.send_json(answer)
            return

        if method in DOWNLOAD_METHODS and 'downloadPath' in parameters:
            profile_path: Path = self.manager.store.determine_profile_path(
                session.profile,
            )
            parameters['downloadPath'] = str(profile_path / DOWNLOADS_DIR)
        # Chrome gets the text that was checked, not the one of the client: a name can come twice.
        await upstream.send_str(json.dumps(command))

    @staticmethod
    def _describe_stop(profile: Profile) -> str:
        """
        Return the request that closes a session.
        """
        return f'DELETE /api/sessions/{profile.profile_id}'

    def count_clients(self, session_id: str) -> int:
        """
        Count the clients that a session has now.
        """
        clients: RelayClients | None = self.clients_by_profile.get(session_id)

        return clients.count if clients else 0

    def _is_script_throwaway(self, profile_id: str) -> bool:
        """
        Check if a profile vanishes with its last client, a session of a request stays for the next.
        """
        session: ServerSession | None = self.session_by_id.get(profile_id)
        if session and session.is_kept:
            return False

        return super()._is_script_throwaway(profile_id)

    def get_session(self, session_id: str) -> ServerSession:
        """
        Return an open session by its id or refuse.
        """
        session: ServerSession | None = self.session_by_id.get(session_id)
        if not session:
            raise ServerError(
                code=ServerErrorCode.SESSION_NOT_FOUND,
                detail=f'No open session {session_id}: GET /api/sessions lists them',
            )

        return session

    def _get_saved_profile(self, reference: str) -> Profile:
        """
        Return a saved profile by its name or refuse.
        """
        profile: Profile | None = self.manager.store.find_profile(reference)
        if profile:
            return profile

        raise ServerError(
            code=ServerErrorCode.SESSION_NOT_FOUND,
            detail=(
                f'No open session and no profile "{reference}". A session closes '
                f'{self.idle_timeout_s:.0f} seconds after its client has left, '
                '/cdp?profile=<name> makes a profile'
            ),
        )

    def _find_named_session(self, name: str | None) -> ServerSession | None:
        """
        Return the open session of a saved profile.
        """
        profile: Profile | None = None
        if name:
            profile = self.manager.store.find_profile(name)

        return self.session_by_id.get(profile.profile_id) if profile else None

    async def _wait_for_place(self):
        """
        Wait until the server may open one browser more, refuse when none closes in time.
        """
        # 'browser.close()' of a script returns a second before Chrome has written its profile and
        # exits, and the next script connects at once.
        try:
            await asyncio.wait_for(
                self.places.acquire(),
                timeout=self.place_timeout_s,
            )

        except TimeoutError as error:
            raise ServerError(
                code=ServerErrorCode.TOO_MANY_SESSIONS,
                detail=(
                    f'All {self.limit} browsers of this server are busy, and none closed in '
                    f'{self.place_timeout_s:.0f} seconds: try later or start the server with a '
                    'larger --max-sessions'
                ),
            ) from error

    def _take_profile(
        self,
        name: str | None,
        fields: ProfileFields,
    ) -> Profile:
        """
        Return a new profile, or the saved one of a name with the given fields saved in it.
        """
        saved: Profile | None = None
        if name:
            saved = self.manager.store.find_profile(name)
        if saved:
            return self.manager.writer.change_profile(
                profile=saved,
                fields=fields,
            )

        if not fields.browser:
            fields = fields.model_copy(update={'browser': BrowserKind.ABS})

        return self.manager.writer.create_profile(
            name=name,
            fields=fields,
            is_throwaway=not name,
        )

    async def _add_session(
        self,
        name: str | None,
        fields: ProfileFields,
        client: str,
        is_kept: bool = False,
    ) -> ServerSession:
        """
        Return the open session of a saved profile or count a new one before its browser starts.
        """
        session: ServerSession | None = self._find_named_session(name)
        if not session:
            await self._wait_for_place()
            session = self._find_named_session(name)
            if session:
                self.places.release()
        if session:
            session.profile = self._take_profile(name=name, fields=fields)

            return session

        try:
            profile: Profile = self._take_profile(name=name, fields=fields)

        except BaseException:
            self.places.release()
            raise

        session = ServerSession(profile=profile, client=client, is_kept=is_kept)
        self.session_by_id[profile.profile_id] = session

        return session

    def find_proxy(self, profile: Profile) -> str | None:
        """
        Return the proxy of a profile without its password.
        """
        entry: ProxyEntry | None = self.manager.store.proxy_by_id.get(
            profile.proxy_id,
        )

        return self.manager.store.parse_proxy(entry).masked if entry else None

    def _forget_closed(self, session_id: str):
        """
        Forget a session whose browser is closed and that no client waits for.
        """
        is_used: bool = bool(self.count_clients(session_id))
        if is_used or self.manager.is_open(session_id):
            return

        if self.session_by_id.pop(session_id, None):
            self.places.release()

    def _log_start(self, session: ServerSession):
        """
        Log a browser that has opened.
        """
        session.is_opened = True
        logger.info(
            'Session opened',
            session=session.profile.profile_id,
            open=len(self.session_by_id),
            client=session.client,
            profile=None if session.profile.throwaway else session.profile.name,
            proxy=self.find_proxy(session.profile),
            start_s=round(monotonic() - session.started_at, 1),
        )

    def _log_end(self, session: ServerSession, error: str):
        """
        Log a browser that has closed or could not open.
        """
        session_id: str = session.profile.profile_id
        if not session.is_opened:
            logger.warning(
                'Session did not open',
                session=session_id,
                client=session.client,
                proxy=self.find_proxy(session.profile),
                reason=error or 'its client has left',
            )
            return

        session.is_opened = False
        is_used: bool = bool(self.count_clients(session_id))
        logger.info(
            'Session closed',
            session=session_id,
            lasted_s=round(monotonic() - session.started_at, 1),
            reason=session.reason or (
                'its browser has closed' if is_used else 'its client has left'
            ),
        )

    def _on_profile_event(self, event: ProfileEvent):
        """
        Log the start and the end of a browser, forget a session that is over.
        """
        session: ServerSession | None = self.session_by_id.get(event.profile_id)
        if not session:
            return

        if event.status is ProfileStatus.STARTING:
            session.started_at = monotonic()
        elif event.status is ProfileStatus.RUNNING:
            if not session.is_opened:
                self._log_start(session)
        else:
            self._log_end(session=session, error=event.message)
            self._forget_closed(event.profile_id)

    async def _serve_session(
        self,
        websocket: WebSocket,
        session: ServerSession,
        options: SessionOptions,
    ):
        """
        Serve one client of a session.
        """
        session_id: str = session.profile.profile_id
        session.left_at = None
        options.start = True
        try:
            await self._serve(
                websocket=websocket,
                profile=session.profile,
                options=options,
            )

        finally:
            if not self.count_clients(session_id):
                session.left_at = monotonic()
            self._forget_closed(session_id)
            await self._delete_unused(session.profile)

    @staticmethod
    def _find_client(websocket: WebSocket) -> str:
        """
        Return the IP address of a client.
        """
        return websocket.client.host if websocket.client else ''

    async def serve_new(self, websocket: WebSocket):
        """
        Relay the CDP websocket of a new browser: '/cdp?os=windows&profile=shop-1'.
        """
        try:
            options, fields = self._parse_address(websocket)
            session: ServerSession = await self._add_session(
                name=options.profile,
                fields=fields,
                client=self._find_client(websocket),
            )

        except API_ERRORS as error:
            await self._refuse(websocket=websocket, error=error)
            return

        await self._serve_session(
            websocket=websocket,
            session=session,
            options=options,
        )

    async def serve_known(self, websocket: WebSocket, reference: str):
        """
        Relay the CDP websocket of an open session or a saved profile: '/cdp/3f9a1c2e'.
        """
        try:
            options: SessionOptions = self._parse_options(
                self._parse_parameters(websocket),
            )
            session: ServerSession | None = self.session_by_id.get(reference)
            if not session:
                saved: Profile = self._get_saved_profile(reference)
                session = await self._add_session(
                    name=saved.name,
                    fields=ProfileFields(),
                    client=self._find_client(websocket),
                )

        except API_ERRORS as error:
            await self._refuse(websocket=websocket, error=error)
            return

        await self._serve_session(
            websocket=websocket,
            session=session,
            options=options,
        )

    async def open_session(
        self,
        body: SessionBody,
        client: str,
    ) -> ServerSession:
        """
        Start a browser that waits for its clients until it is closed or forgotten.
        """
        if self._find_named_session(body.profile):
            raise ServerError(
                code=ServerErrorCode.SESSION_OPEN,
                detail=(
                    f'{body.profile} is open already: GET /api/sessions has its address, '
                    'DELETE /api/sessions/<session_id> closes it'
                ),
            )

        given_names: set[str] = body.model_fields_set - {'profile', 'headless'}
        session: ServerSession = await self._add_session(
            name=body.profile,
            fields=ProfileFields.model_validate(
                body.model_dump(include=given_names),
            ),
            client=client,
            is_kept=True,
        )
        session_id: str = session.profile.profile_id
        try:
            await self.manager.open_session(
                profile_id=session_id,
                headless=body.headless,
                restore_tabs=False,
            )

        except BaseException:
            session.is_kept = False
            self._forget_closed(session_id)
            await self._delete_unused(session.profile)
            raise

        session.left_at = monotonic()

        return session

    async def close_session(self, session: ServerSession, reason: str):
        """
        Close the browser of a session, its clients lose their connection.
        """
        session.reason = reason
        await self.manager.stop(session.profile.profile_id)
        self._forget_closed(session.profile.profile_id)

    def _find_reason_to_close(self, session: ServerSession) -> str | None:
        """
        Return why the server closes a session by itself, None while it may live on.
        """
        session_id: str = session.profile.profile_id
        now: float = monotonic()
        if self.time_limit_s and now - session.started_at >= self.time_limit_s:
            return f'its time is over, {self.time_limit_s / 60:.0f} minutes'

        is_left: bool = (
            session.left_at is not None
            and not self.count_clients(session_id)
        )
        if is_left and now - session.left_at >= self.idle_timeout_s:
            return f'no client for {self.idle_timeout_s:.0f} seconds'

        return None

    async def forgotten_worker(self):
        """
        Close the sessions that nobody uses and those whose time is over.
        """
        while True:
            for session in list(self.session_by_id.values()):
                reason: str | None = self._find_reason_to_close(session)
                if not reason:
                    continue

                try:
                    await self.close_session(session=session, reason=reason)

                except Exception:
                    logger.exception(
                        'Failed to close a session',
                        session=session.profile.profile_id,
                    )
                    continue

            await asyncio.sleep(self.check_interval_s)

    async def close_all(self):
        """
        Close every session when the server stops.
        """
        for session in self.session_by_id.values():
            session.reason = 'the server stops'
        await self.manager.stop_all()
