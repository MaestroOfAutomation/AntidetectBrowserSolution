from pathlib import Path
from typing import Any

from fastapi import APIRouter, FastAPI, Request
from fastapi.openapi.utils import get_openapi
from starlette.responses import (
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
)
from starlette.routing import Match
from starlette.types import Scope

from antidetect import __version__
from antidetect.agents.agent_book import AgentBook
from antidetect.ai.service import AiService
from antidetect.constants import APP_TITLE
from antidetect.gui.agent_gate import AgentGate
from antidetect.gui.ai_routes import AiRoutes
from antidetect.gui.api_constants import (
    API_CONTACT,
    API_DESCRIPTION,
    API_METHODS,
    API_SECURITY,
    API_SECURITY_SCHEMES,
    API_SERVERS,
    API_TAGS,
)
from antidetect.gui.api_errors import ApiError, ApiRoute
from antidetect.gui.api_structures import ErrorCode
from antidetect.gui.app_routes import AppRoutes
from antidetect.gui.body_limit import BodyLimit
from antidetect.gui.cdp_relay import CdpRelay
from antidetect.gui.constants import API_GUIDE_URL
from antidetect.gui.guard import AccessGuard
from antidetect.gui.mcp_routes import McpRoutes
from antidetect.gui.page_routes import PageRoutes
from antidetect.gui.profile_list_routes import ProfileListRoutes
from antidetect.gui.profile_move_routes import ProfileMoveRoutes
from antidetect.gui.profile_routes import ProfileRoutes
from antidetect.gui.proxy_routes import ProxyRoutes
from antidetect.gui.trash_routes import TrashRoutes
from antidetect.gui.warm_up_routes import WarmUpRoutes
from antidetect.manager import ProfileManager
from antidetect.store import Store
from antidetect.warm_up.service import WarmUpService


class LocalApi:
    """
    REST API and CDP relay: start a profile and drive it with Playwright, Puppeteer or Selenium.
    """

    def __init__(
        self,
        manager: ProfileManager,
        ai: AiService,
        warm_up: WarmUpService,
    ):
        self.manager: ProfileManager = manager
        self.store: Store = manager.store
        self.agents: AgentBook = ai.agents
        self.relay: CdpRelay = CdpRelay(manager)
        profiles: ProfileRoutes = ProfileRoutes(
            manager=manager,
            warm_up=warm_up,
        )
        self.routers: list[APIRouter] = [
            profiles.generate_router(),
            PageRoutes(
                manager=manager,
                ai=ai,
                warm_up=warm_up,
            ).generate_router(),
            ProfileListRoutes(manager).generate_router(),
            ProfileMoveRoutes(manager).generate_router(),
            TrashRoutes(manager=manager, profiles=profiles).generate_router(),
            WarmUpRoutes(warm_up).generate_router(),
            ProxyRoutes(manager).generate_router(),
            AiRoutes(ai).generate_router(),
            AppRoutes(manager.store).generate_router(),
        ]
        self.routes: list[ApiRoute] = [
            route
            for router in self.routers
            for route in router.routes
        ]
        self.openapi_document: dict[str, Any] = self.generate_openapi()
        self.index_path: Path = Path(__file__).with_name('llms.md')
        self.guide_path: Path = Path(__file__).with_name('agents.md')

    def generate_openapi(self) -> dict[str, Any]:
        """
        Generate the OpenAPI document of the REST routes.
        """
        document: dict[str, Any] = get_openapi(
            title=f'{APP_TITLE} local API',
            version=__version__,
            description=API_DESCRIPTION,
            routes=self.routes,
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

    @staticmethod
    def _serve_text(path: Path, request: Request) -> PlainTextResponse:
        """
        Return a text with the address that a program has reached.
        """
        text: str = path.read_text(encoding='utf-8')

        return PlainTextResponse(text.replace('127.0.0.1:8188', request.url.netloc))

    async def serve_index(self, request: Request) -> PlainTextResponse:
        """
        Return the short page for programs that write scripts, with links to the rest.
        """
        return self._serve_text(path=self.index_path, request=request)

    async def serve_guide(self, request: Request) -> PlainTextResponse:
        """
        Return the whole guide for programs that write scripts.
        """
        return self._serve_text(path=self.guide_path, request=request)

    def _list_methods(self, scope: Scope) -> set[str]:
        """
        List the methods that a path takes.
        """
        return {
            method
            for route in self.routes
            if route.matches(scope)[0] is not Match.NONE
            for method in route.methods
        }

    async def refuse_path(self, request: Request) -> Response:
        """
        Refuse a path or a method that the API does not have, lead '/api/profiles/' to its path.
        """
        path: str = request.url.path
        short_path: str = path.rstrip('/')
        if path != short_path and self._list_methods(request.scope | {'path': short_path}):
            return RedirectResponse(request.url.replace(path=short_path))

        methods: set[str] = self._list_methods(request.scope)
        refusal: ApiError = ApiError(
            code=ErrorCode.PATH_NOT_FOUND,
            detail=f'No path {path}: GET /api/openapi.json lists all of them',
        )
        if methods:
            refusal = ApiError(
                code=ErrorCode.METHOD_NOT_ALLOWED,
                detail=f'{path} takes {", ".join(sorted(methods))}, not {request.method}',
            )

        return refusal.generate_response()

    async def refuse_plain_relay(self, request: Request) -> JSONResponse:
        """
        Refuse a CDP address that is opened as a page.
        """
        refusal: ApiError = ApiError(
            code=ErrorCode.WEBSOCKET_ONLY,
            detail=(
                f"This address is a websocket: connect_over_cdp('ws://{request.url.netloc}"
                f"{request.url.path}')"
            ),
        )

        return refusal.generate_response()

    def register(self, app: FastAPI, token: str | None):
        """
        Add the access guard, the REST routes, their OpenAPI document and the CDP relay to the app.
        """
        app.add_middleware(
            AgentGate,
            agents=self.agents,
            store=self.store,
        )
        app.add_middleware(BodyLimit)
        app.add_middleware(AccessGuard, token=token)
        for router in self.routers:
            app.include_router(router)
        app.add_api_route(
            '/api/openapi.json',
            self.serve_openapi,
            methods=['GET'],
            include_in_schema=False,
        )
        app.add_api_route(
            '/llms.txt',
            self.serve_index,
            methods=['GET'],
            include_in_schema=False,
        )
        app.add_api_route(
            '/llms-full.txt',
            self.serve_guide,
            methods=['GET'],
            include_in_schema=False,
        )
        McpRoutes().register(app)
        app.add_api_route(
            '/api/{path:path}',
            self.refuse_path,
            methods=list(API_METHODS),
            include_in_schema=False,
        )
        app.add_api_websocket_route('/cdp', self.relay.serve_throwaway)
        app.add_api_websocket_route('/cdp/{reference:path}', self.relay.serve_profile)
        # The page of NiceGUI for an unknown address logs it whole, with a proxy login in its query.
        for path in ('/cdp', '/cdp/{reference:path}'):
            app.add_api_route(
                path,
                self.refuse_plain_relay,
                methods=list(API_METHODS),
                include_in_schema=False,
            )
