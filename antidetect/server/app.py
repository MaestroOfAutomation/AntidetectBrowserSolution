import asyncio
import socket
from collections.abc import AsyncIterator, Coroutine
from contextlib import asynccontextmanager
from http import HTTPStatus
from typing import ClassVar

import uvicorn
from fastapi import APIRouter, FastAPI, Request
from starlette.responses import JSONResponse, Response

from antidetect import __version__
from antidetect.browser import ChromeSetup
from antidetect.constants import APP_TITLE
from antidetect.gui.api_constants import API_METHODS
from antidetect.gui.api_errors import ApiError, ApiRoute
from antidetect.gui.api_structures import ErrorCode
from antidetect.gui.guard import AccessGuard
from antidetect.launcher import BrowserSession
from antidetect.manager import ProfileManager
from antidetect.server.constants import (
    HEALTH_METHODS,
    HEALTH_PATH,
    SERVER_TOKEN_TEXT,
    UNKNOWN_PATH_TEXT,
    VERSION_PATHS,
)
from antidetect.server.sessions import SessionRelay
from antidetect.server.structures import (
    ServerSession,
    SessionBody,
    SessionInfo,
    SessionList,
)
from antidetect.structures import BrowserKind, GeoInfo, Profile


class ServerGuard(AccessGuard):
    """
    Access of the browser server by its token, without one only from this computer.
    """
    takes_cookie: ClassVar[bool] = False

    def find_denial(
        self,
        headers: dict[str, str],
        query: dict[str, list[str]],
        path: str,
        method: str | None,
    ) -> ApiError | None:
        """
        Let in the probes of Docker and Kubernetes, which have no token, check any other request.
        """
        if self.token and path == HEALTH_PATH and method in HEALTH_METHODS:
            return None

        denial: ApiError | None = super().find_denial(
            headers=headers,
            query=query,
            path=path,
            method=method,
        )
        if denial and denial.code is ErrorCode.TOKEN_REQUIRED:
            denial.detail = SERVER_TOKEN_TEXT

        return denial


class BrowserServer:
    """
    Browsers for scripts of any language on one port, over CDP and with a few JSON requests.
    """

    def __init__(
        self,
        manager: ProfileManager,
        token: str | None,
        limit: int,
        idle_timeout_s: float,
        time_limit_s: float | None,
    ):
        self.manager: ProfileManager = manager
        self.token: str | None = token
        self.relay: SessionRelay = SessionRelay(
            manager=manager,
            limit=limit,
            idle_timeout_s=idle_timeout_s,
            time_limit_s=time_limit_s,
        )

    @staticmethod
    def _generate_address(request: Request, path: str) -> str:
        """
        Generate a websocket address on the host that the client has reached.
        """
        # Behind nginx or a tunnel with TLS the server itself hears plain http.
        scheme: str = request.headers.get('x-forwarded-proto', request.url.scheme)
        ws_scheme: str = 'wss' if scheme == 'https' else 'ws'

        return f'{ws_scheme}://{request.url.netloc}{path}'

    def _describe_session(
        self,
        session: ServerSession,
        request: Request,
    ) -> SessionInfo:
        """
        Describe a session for its client.
        """
        profile: Profile = session.profile
        browser: BrowserSession | None = self.manager.get_session(
            profile.profile_id,
        )
        geo: GeoInfo | None = None
        if browser and browser.proxy_check:
            geo = browser.proxy_check.geo
        token: str | None = request.query_params.get('token')
        path: str = f'/cdp/{profile.profile_id}'

        return SessionInfo(
            session_id=profile.profile_id,
            cdp_url=self._generate_address(
                request=request,
                path=f'{path}?token={token}' if token else path,
            ),
            profile=None if profile.throwaway else profile.name,
            browser=profile.browser,
            os=ChromeSetup.determine_platform(profile),
            proxy=self.relay.find_proxy(profile),
            exit=geo,
            client=session.client,
            client_count=self.relay.count_clients(profile.profile_id),
            opened_at=session.opened_at,
        )

    async def open_session(
        self,
        body: SessionBody,
        request: Request,
    ) -> SessionInfo:
        """
        Open a browser and return its address.
        """
        session: ServerSession = await self.relay.open_session(
            body=body,
            client=request.client.host if request.client else '',
        )

        return self._describe_session(session=session, request=request)

    async def list_sessions(self, request: Request) -> SessionList:
        """
        Return the open sessions.
        """
        return SessionList(
            limit=self.relay.limit,
            sessions=[
                self._describe_session(session=session, request=request)
                for session in self.relay.session_by_id.values()
            ],
        )

    async def close_session(self, session_id: str):
        """
        Close a session, a saved profile keeps its cookies.
        """
        await self.relay.close_session(
            session=self.relay.get_session(session_id),
            reason='a request has closed it',
        )

    async def serve_health(self) -> Response:
        """
        Check that the server has its browser.
        """
        # The reason can be 'No ABS at /opt/abs/chrome', and anybody can ask.
        is_missing: bool = bool(
            ChromeSetup(self.manager.store.settings).check_browser(
                BrowserKind.ABS,
            ),
        )
        if is_missing:
            return JSONResponse(
                content={'status': 'failed'},
                status_code=HTTPStatus.SERVICE_UNAVAILABLE,
            )

        return JSONResponse(content={'status': 'ok'})

    async def serve_version(self, request: Request) -> dict[str, str]:
        """
        Answer 'http://127.0.0.1:9222?os=windows' of connect_over_cdp as a port of Chrome does.
        """
        query: str = request.url.query
        path: str = f'/cdp?{query}' if query else '/cdp'

        return {
            'Browser': f'{APP_TITLE}/{__version__}',
            'Protocol-Version': '1.3',
            'webSocketDebuggerUrl': self._generate_address(request=request, path=path),
        }

    async def refuse_path(self, request: Request) -> Response:
        """
        Refuse a path that the server does not have and name those that it has.
        """
        refusal: ApiError = ApiError(
            code=ErrorCode.PATH_NOT_FOUND,
            detail=UNKNOWN_PATH_TEXT.format(path=request.url.path),
        )

        return refusal.generate_response()

    def _generate_router(self) -> APIRouter:
        """
        Generate the router of the JSON requests.
        """
        router: APIRouter = APIRouter(route_class=ApiRoute)
        router.add_api_route(
            '/api/sessions',
            self.open_session,
            methods=['POST'],
            status_code=HTTPStatus.CREATED,
        )
        router.add_api_route('/api/sessions', self.list_sessions, methods=['GET'])
        router.add_api_route(
            '/api/sessions/{session_id}',
            self.close_session,
            methods=['DELETE'],
            status_code=HTTPStatus.NO_CONTENT,
        )

        return router

    @asynccontextmanager
    async def _run_workers(self, _: FastAPI) -> AsyncIterator[None]:
        """
        Keep the background loops while the server runs, then close every browser.
        """
        workers: list[Coroutine[None, None, None]] = [
            self.relay.forgotten_worker(),
            self.manager.throwaway_worker(),
            asyncio.to_thread(self.manager.leftovers.delete_all),
        ]
        tasks: list[asyncio.Task[None]] = [
            asyncio.create_task(worker)
            for worker in workers
        ]
        try:
            yield

        finally:
            for task in tasks:
                task.cancel()
            await self.relay.close_all()

    def generate_app(self) -> FastAPI:
        """
        Generate the ASGI app of the server.
        """
        app: FastAPI = FastAPI(
            title=f'{APP_TITLE} browser server',
            version=__version__,
            lifespan=self._run_workers,
            openapi_url='/api/openapi.json',
            # FastAPI loads the scripts of '/docs' from cdn.jsdelivr.net.
            docs_url=None,
            redoc_url=None,
        )
        app.add_middleware(ServerGuard, token=self.token)
        app.include_router(self._generate_router())
        app.add_api_route(
            HEALTH_PATH,
            self.serve_health,
            methods=list(HEALTH_METHODS),
            include_in_schema=False,
        )
        for path in VERSION_PATHS:
            app.add_api_route(path, self.serve_version, include_in_schema=False)
        app.add_api_websocket_route('/cdp', self.relay.serve_new)
        app.add_api_websocket_route('/cdp/{reference:path}', self.relay.serve_known)
        app.add_api_route(
            '/{path:path}',
            self.refuse_path,
            methods=list(API_METHODS),
            include_in_schema=False,
        )

        return app

    def run(self, listener: socket.socket):
        """
        Serve on an open port until stopped.
        """
        config: uvicorn.Config = uvicorn.Config(
            self.generate_app(),
            # The access log would keep the token and the proxy login of each address.
            access_log=False,
            log_level='warning',
            # Chrome takes a CDP message of 100 MB, uvicorn stops at 16.
            ws_max_size=100 * 1024 * 1024,
            ws_ping_interval=20.0,
            ws_ping_timeout=40.0,
            timeout_graceful_shutdown=10,
        )
        uvicorn.Server(config).run(sockets=[listener])
