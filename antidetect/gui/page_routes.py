import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from ipaddress import ip_address
from pathlib import Path
from typing import Annotated
from urllib.parse import unquote

from fastapi import APIRouter, Query, Request, Response
from patchright.async_api import Error as PlaywrightError

from antidetect.agents.constants import AGENT_FOLDER_HEADER
from antidetect.ai.actions import ActionError
from antidetect.ai.api_structures import (
    PAGE_DETAIL_TEXT,
    DoneSteps,
    DoStepsRequest,
    OpenPage,
    PageDetail,
    PageText,
)
from antidetect.ai.handover import HandedOverError, Handover
from antidetect.ai.page_desk import PageDesk
from antidetect.ai.service import AiService
from antidetect.gui.api_constants import (
    COMMON_ERROR_CODES,
    NO_STORE_HEADERS,
    STEPS_DESCRIPTION,
)
from antidetect.gui.api_errors import ApiError, ApiRoute, ErrorTranslator
from antidetect.gui.api_structures import ErrorCode, ProfileReference
from antidetect.launcher import BrowserSession
from antidetect.manager import ProfileManager
from antidetect.structures import Profile
from antidetect.warm_up.service import WarmUpService

Detail = Annotated[PageDetail, Query(description=PAGE_DETAIL_TEXT)]


class PageRoutes:
    """
    REST routes of the page of a running profile.
    """

    def __init__(
        self,
        manager: ProfileManager,
        ai: AiService,
        warm_up: WarmUpService,
    ):
        self.manager: ProfileManager = manager
        self.ai: AiService = ai
        self.warm_up: WarmUpService = warm_up
        self.desk_by_profile: dict[str, PageDesk] = {}
        self.person_wait_s: float = 45.0

    def _forget(self, profile_id: str, session: BrowserSession):
        """
        Forget the page of a closed browser.
        """
        desk: PageDesk | None = self.desk_by_profile.get(profile_id)
        if desk and desk.session is session:
            del self.desk_by_profile[profile_id]
            self.ai.handovers.give_back(profile_id)

    @staticmethod
    def _refuse(handover: Handover) -> ApiError:
        """
        Return the refusal for a page that the person has now.
        """
        return ApiError(
            code=ErrorCode.PERSON_HAS_PAGE,
            detail=(
                f'The person has {handover.profile_name} now: "{handover.text}". They press Done '
                'in the window of the app, until then ask again'
            ),
        )

    async def _wait_person(self, reference: str):
        """
        Wait until the person gives the page of a profile back, or refuse after some time.
        """
        profile: Profile = self.manager.store.get_profile(reference)
        handover: Handover | None = await self.ai.handovers.wait_back(
            profile_id=profile.profile_id,
            timeout_s=self.person_wait_s,
        )
        if handover:
            raise self._refuse(handover)

    def _get_desk(self, reference: str, request: Request) -> PageDesk:
        """
        Return the page of a running profile, or refuse while something else works in it.
        """
        profile: Profile = self.manager.store.get_profile(reference)
        profile_id: str = profile.profile_id
        if self.ai.has_run(profile_id):
            raise ApiError(
                code=ErrorCode.PROFILE_BUSY,
                detail=f'{profile.name} has a task of AI automation: wait for its end or stop it',
            )

        if self.warm_up.is_busy(profile_id):
            raise ApiError(
                code=ErrorCode.PROFILE_BUSY,
                detail=f'{profile.name} warms up: POST /api/profiles/{reference}/start ends that',
            )

        session: BrowserSession | None = self.manager.get_session(profile_id)
        if not session:
            raise ApiError(
                code=ErrorCode.PROFILE_NOT_RUNNING,
                detail=f'{profile.name} is not running: start it first',
            )

        desk: PageDesk | None = self.desk_by_profile.get(profile_id)
        if not desk or desk.session is not session:
            _, app_port = request.scope['server']
            desk = PageDesk(
                session=session,
                app_port=app_port,
                store=self.manager.store,
                handovers=self.ai.handovers,
            )
            self.desk_by_profile[profile_id] = desk
            session.context.once(
                'close',
                lambda _: self._forget(profile_id=profile_id, session=session),
            )

        return desk

    @staticmethod
    def _translate(error: PlaywrightError, desk: PageDesk) -> Exception:
        """
        Return the refusal for a browser that was closed in the middle.
        """
        if not desk.session.closed.is_set():
            return error

        return ApiError(
            code=ErrorCode.PROFILE_NOT_RUNNING,
            detail=f'The browser of {desk.session.profile.name} was closed meanwhile',
        )

    @asynccontextmanager
    async def _use_desk(
        self,
        reference: str,
        request: Request,
    ) -> AsyncIterator[PageDesk]:
        """
        Give the page of a running profile and translate what goes wrong with it.
        """
        await self._wait_person(reference)
        desk: PageDesk = self._get_desk(reference=reference, request=request)
        try:
            yield desk

        except HandedOverError as error:
            raise self._refuse(error.handover) from error

        except PlaywrightError as error:
            raise self._translate(error=error, desk=desk) from error

    @staticmethod
    async def _wait_until_gone(request: Request):
        """
        Wait until the program closes its request before the answer.
        """
        # Trap: 'is_disconnected()' stays False behind a middleware of Starlette.
        while (await request.receive())['type'] != 'http.disconnect':
            pass

    @staticmethod
    def _find_client_path(request: Request) -> Path | None:
        """
        Return the folder that an agent of this computer was started in.
        """
        folder: str = unquote(request.headers.get(AGENT_FOLDER_HEADER, ''))
        # Trap: a container sends its own folder, such as "/app", which is another one here.
        if not folder or not ip_address(request.client.host).is_loopback:
            return None

        return Path(folder)

    async def read_page(
        self,
        reference: ProfileReference,
        request: Request,
        detail: Detail = PageDetail.WHOLE,
    ) -> OpenPage:
        """
        Return the page of a running profile as text.
        """
        async with self._use_desk(reference=reference, request=request) as desk:
            return await desk.read(detail)

    async def do_steps(
        self,
        reference: ProfileReference,
        body: DoStepsRequest,
        request: Request,
    ) -> DoneSteps:
        """
        Do steps on the page of a running profile and return the page after them.
        """
        async with self._use_desk(reference=reference, request=request) as desk:
            departure: asyncio.Task[None] = asyncio.create_task(
                self._wait_until_gone(request),
            )
            try:
                return await desk.do_steps(
                    steps=body.steps,
                    detail=body.detail,
                    client_path=self._find_client_path(request),
                    is_cancelled=departure.done,
                )

            finally:
                departure.cancel()

    async def read_text(
        self,
        reference: ProfileReference,
        request: Request,
        find: Annotated[
            str,
            Query(description='Only the lines with these words and the two around each.'),
        ] = '',
        links: Annotated[
            bool,
            Query(description='With the address of each link: Desk lamp </item/3>.'),
        ] = False,
        offset: Annotated[int, Query(ge=0, description='next_offset of the part before.')] = 0,
        limit: Annotated[
            int,
            Query(ge=100, le=200000, description='Characters of one answer.'),
        ] = 20000,
    ) -> PageText:
        """
        Return the words of the whole page of a running profile.
        """
        async with self._use_desk(reference=reference, request=request) as desk:
            return await desk.read_text(
                words=find,
                has_links=links,
                offset=offset,
                limit=limit,
            )

    async def get_picture(
        self,
        reference: ProfileReference,
        request: Request,
        on: Annotated[
            int | None,
            Query(description='Only this element of the page, in full size.'),
        ] = None,
    ) -> Response:
        """
        Return the screenshot that belongs to the page that was read last.
        """
        async with self._use_desk(reference=reference, request=request) as desk:
            try:
                picture: bytes = await desk.get_picture(number=on)

            except ActionError as error:
                raise ApiError(
                    code=ErrorCode.ELEMENT_NOT_FOUND,
                    detail=str(error),
                ) from error

        return Response(
            content=picture,
            media_type='image/jpeg',
            headers=NO_STORE_HEADERS,
        )

    def generate_router(self) -> APIRouter:
        """
        Generate the router of the pages with its OpenAPI metadata.
        """
        page_codes: tuple[ErrorCode, ...] = (
            ErrorCode.PROFILE_NOT_FOUND,
            ErrorCode.PROFILE_NOT_RUNNING,
            ErrorCode.PROFILE_BUSY,
            ErrorCode.PERSON_HAS_PAGE,
            ErrorCode.LAUNCH_FAILED,
        )
        router: APIRouter = APIRouter(
            prefix='/api/profiles/{reference}/page',
            tags=['page'],
            responses=ErrorTranslator.generate_responses(
                *COMMON_ERROR_CODES,
                *page_codes,
            ),
            route_class=ApiRoute,
        )
        router.add_api_route(
            '',
            self.read_page,
            methods=['GET'],
            summary='Read the page',
            description=(
                'The open tab as short lines: what is on the screen, above and below it, with a '
                'number for each element. It waits until the page has loaded. A person can use '
                'the same browser meanwhile.'
            ),
            response_description='The page.',
            operation_id='readPage',
        )
        router.add_api_route(
            '/steps',
            self.do_steps,
            methods=['POST'],
            summary='Do steps on the page',
            description=STEPS_DESCRIPTION,
            response_description='What came out of each step, and the page after them.',
            operation_id='doSteps',
        )
        router.add_api_route(
            '/text',
            self.read_text,
            methods=['GET'],
            summary='Read all words of the page',
            description='The whole page in plain lines, to take data out of it.',
            response_description='The text or a part of it.',
            operation_id='readText',
        )
        router.add_api_route(
            '/picture',
            self.get_picture,
            methods=['GET'],
            summary='Get the screenshot',
            description=(
                'The screenshot that belongs to the page that was read last, so the numbers fit '
                'it. Its longest side is 1000 pixels. Passwords are covered.'
            ),
            response_class=Response,
            response_description='A JPEG picture.',
            responses={
                200: {'content': {'image/jpeg': {}}},
                **ErrorTranslator.generate_responses(
                    ErrorCode.PROFILE_NOT_FOUND,
                    ErrorCode.ELEMENT_NOT_FOUND,
                ),
            },
            operation_id='getPicture',
        )

        return router
