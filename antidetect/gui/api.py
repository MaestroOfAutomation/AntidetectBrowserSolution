import asyncio
from typing import Any

from aiohttp import (
    ClientError,
    ClientSession,
    ClientTimeout,
    ClientWebSocketResponse,
    WSMsgType,
)
from fastapi import (
    APIRouter,
    FastAPI,
    HTTPException,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.openapi.utils import get_openapi
from loguru import logger

from antidetect import __version__
from antidetect.constants import APP_TITLE
from antidetect.gui.constants import (
    ACCESS_RESPONSES,
    API_CONTACT,
    API_DESCRIPTION,
    API_GUIDE_URL,
    API_SECURITY,
    API_SECURITY_SCHEMES,
    API_SERVERS,
    API_TAGS,
    CREATE_RESPONSES,
    PROFILE_RESPONSES,
    START_DESCRIPTION,
    START_RESPONSES,
)
from antidetect.gui.guard import AccessGuard
from antidetect.gui.structures import (
    CreateProfileRequest,
    DeletedProfile,
    ProfileReference,
    ProfileSummary,
)
from antidetect.launcher import LAUNCH_ERRORS, BrowserSession
from antidetect.manager import ProfileAlreadyRunningError, ProfileManager
from antidetect.proxy import ProxyFormatError
from antidetect.store import DuplicateNameError, ProfileNotFoundError, Store
from antidetect.structures import Profile, Proxy, ProxyCheck, ProxyEntry


class LocalApi:
    """
    REST API and CDP relay: start a profile and drive it with Playwright, Puppeteer or Selenium.
    """

    def __init__(self, manager: ProfileManager):
        self.manager: ProfileManager = manager
        self.router: APIRouter = self._generate_router()
        self.openapi_document: dict[str, Any] = self.generate_openapi()

    def _find_profile(self, reference: str) -> Profile:
        """
        Return a profile by its id or name, or answer 404.
        """
        try:
            return self.manager.store.get_profile(reference)

        except ProfileNotFoundError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    def generate_summary(self, profile: Profile) -> ProfileSummary:
        """
        Generate the API view of a profile.
        """
        session: BrowserSession | None = self.manager.get_session(
            profile.profile_id,
        )
        proxy_check: ProxyCheck | None = None
        if session:
            proxy_check = session.proxy_check
        cdp_path: str | None = None
        if session and session.cdp_url:
            cdp_path = f'/cdp/{profile.profile_id}'
        exit_ip: str | None = None
        if proxy_check and proxy_check.geo:
            exit_ip = proxy_check.geo.ip

        return ProfileSummary(
            profile_id=profile.profile_id,
            name=profile.name,
            browser=profile.browser,
            tags=profile.tags,
            status=self.manager.determine_status(profile.profile_id),
            cdp_url=session.cdp_url if session else None,
            cdp_path=cdp_path,
            exit_ip=exit_ip,
            timezone=session.plan.timezone if session else None,
        )

    async def list_profiles(self) -> list[ProfileSummary]:
        """
        Return all profiles.
        """
        return [
            self.generate_summary(profile)
            for profile in self.manager.store.list_profiles()
        ]

    async def create_profile(
        self,
        body: CreateProfileRequest,
    ) -> ProfileSummary:
        """
        Create a profile, adding its proxy to the pool.
        """
        store: Store = self.manager.store
        try:
            proxy: Proxy | None = store.parser.parse_optional(body.proxy)
            profile: Profile = store.save_profile(
                Profile(
                    name=body.name,
                    browser=body.browser or store.settings.default_browser,
                    tags=body.tags,
                ),
            )

        except (ProxyFormatError, DuplicateNameError) as error:
            raise HTTPException(status_code=400, detail=str(error)) from error

        if proxy:
            entries: list[ProxyEntry] = store.add_proxies(
                proxies=[proxy],
                tags=[],
            )
            profile = store.update_profile(
                profile_id=profile.profile_id,
                changes={'proxy_id': entries[0].proxy_id},
            )

        return self.generate_summary(profile)

    async def start_profile(
        self,
        reference: ProfileReference,
        headless: bool = False,
    ) -> ProfileSummary:
        """
        Start a profile with CDP on, or return it running already.
        """
        profile: Profile = self._find_profile(reference)
        try:
            await self.manager.start(
                profile_id=profile.profile_id,
                headless=headless,
                cdp=True,
            )

        except ProfileAlreadyRunningError:
            return self.generate_summary(profile)

        except LAUNCH_ERRORS as error:
            raise HTTPException(status_code=500, detail=str(error)) from error

        return self.generate_summary(profile)

    async def stop_profile(self, reference: ProfileReference) -> ProfileSummary:
        """
        Close the browser of a profile.
        """
        profile: Profile = self._find_profile(reference)
        await self.manager.stop(profile.profile_id)

        return self.generate_summary(profile)

    async def delete_profile(
        self,
        reference: ProfileReference,
    ) -> DeletedProfile:
        """
        Close and delete a profile.
        """
        profile: Profile = self._find_profile(reference)
        await self.manager.stop(profile.profile_id)
        self.manager.store.delete_profile(profile.profile_id)

        return DeletedProfile(deleted=profile.profile_id)

    @staticmethod
    async def _pipe_to_browser(
        websocket: WebSocket,
        upstream: ClientWebSocketResponse,
    ):
        """
        Copy CDP messages from the client to Chrome.
        """
        while True:
            message = await websocket.receive()
            if message['type'] == 'websocket.disconnect':
                return

            if message.get('text') is not None:
                await upstream.send_str(message['text'])
            else:
                await upstream.send_bytes(message['bytes'])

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

    async def _relay(
        self,
        websocket: WebSocket,
        upstream: ClientWebSocketResponse,
    ):
        """
        Copy CDP messages both ways until one side closes.
        """
        to_browser: asyncio.Task = asyncio.create_task(
            self._pipe_to_browser(websocket=websocket, upstream=upstream),
        )
        to_client: asyncio.Task = asyncio.create_task(
            self._pipe_to_client(websocket=websocket, upstream=upstream),
        )
        pipes: list[asyncio.Task] = [to_browser, to_client]
        await asyncio.wait(pipes, return_when=asyncio.FIRST_COMPLETED)
        for pipe in pipes:
            pipe.cancel()
        await asyncio.gather(*pipes, return_exceptions=True)

    async def relay_cdp(self, websocket: WebSocket, reference: str):
        """
        Relay the CDP websocket of a running profile through the GUI port.
        """
        try:
            profile: Profile = self.manager.store.get_profile(reference)

        except ProfileNotFoundError:
            await websocket.close(code=1011, reason='No such profile')
            return

        session: BrowserSession | None = self.manager.get_session(
            profile.profile_id,
        )
        if not session or not session.cdp_url:
            await websocket.close(code=1011, reason='Profile is not running with CDP')
            return

        # aiohttp applies `total` to the handshake only, not to the open websocket.
        timeout: ClientTimeout = ClientTimeout(total=10.0)
        async with ClientSession(timeout=timeout) as client:
            try:
                # CDP sends a screenshot or a PDF in one message, aiohttp stops at 4 MiB.
                upstream: ClientWebSocketResponse = await client.ws_connect(
                    session.cdp_url,
                    max_msg_size=0,
                )

            except ClientError as error:
                logger.warning('Chrome refused CDP', profile=profile.name, error=str(error))
                await websocket.close(code=1011, reason='Chrome refused CDP')
                return

            await websocket.accept()
            async with upstream:
                await self._relay(websocket=websocket, upstream=upstream)
        try:
            await websocket.close()

        except (RuntimeError, OSError, WebSocketDisconnect):
            return

    def _generate_router(self) -> APIRouter:
        """
        Generate the router of the REST routes with their OpenAPI metadata.
        """
        router: APIRouter = APIRouter(
            prefix='/api/profiles',
            tags=['profiles'],
            responses=ACCESS_RESPONSES,
        )
        router.add_api_route(
            '',
            self.list_profiles,
            methods=['GET'],
            summary='List profiles',
            response_description='All profiles.',
            operation_id='listProfiles',
        )
        router.add_api_route(
            '',
            self.create_profile,
            methods=['POST'],
            summary='Create a profile',
            response_description='The new profile.',
            operation_id='createProfile',
            responses=CREATE_RESPONSES,
        )
        router.add_api_route(
            '/{reference}/start',
            self.start_profile,
            methods=['POST'],
            summary='Start a profile',
            description=START_DESCRIPTION,
            response_description='The running profile.',
            operation_id='startProfile',
            responses=START_RESPONSES,
        )
        router.add_api_route(
            '/{reference}/stop',
            self.stop_profile,
            methods=['POST'],
            summary='Stop a profile',
            response_description='The stopped profile.',
            operation_id='stopProfile',
            responses=PROFILE_RESPONSES,
        )
        router.add_api_route(
            '/{reference}',
            self.delete_profile,
            methods=['DELETE'],
            summary='Delete a profile',
            response_description='Id of the deleted profile.',
            operation_id='deleteProfile',
            responses=PROFILE_RESPONSES,
        )

        return router

    def generate_openapi(self) -> dict[str, Any]:
        """
        Generate the OpenAPI document of the REST routes.
        """
        document: dict[str, Any] = get_openapi(
            title=f'{APP_TITLE} local API',
            version=__version__,
            description=API_DESCRIPTION,
            routes=self.router.routes,
            tags=API_TAGS,
            servers=API_SERVERS,
            contact=API_CONTACT,
            external_docs={'description': 'Guide', 'url': API_GUIDE_URL},
        )
        document['components']['securitySchemes'] = API_SECURITY_SCHEMES
        document['security'] = API_SECURITY

        return document

    async def serve_openapi(self) -> dict[str, Any]:
        """
        Return the OpenAPI document of the API.
        """
        return self.openapi_document

    def register(self, app: FastAPI, token: str | None):
        """
        Add the access guard, the REST routes, their OpenAPI document and the CDP relay to the app.
        """
        app.add_middleware(AccessGuard, token=token)
        app.include_router(self.router)
        app.add_api_route(
            '/api/openapi.json',
            self.serve_openapi,
            methods=['GET'],
            include_in_schema=False,
        )
        app.add_api_websocket_route('/cdp/{reference}', self.relay_cdp)
