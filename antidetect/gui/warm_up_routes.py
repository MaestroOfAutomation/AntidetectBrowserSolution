from typing import Annotated

from fastapi import APIRouter, Query

from antidetect.gui.api_constants import (
    COMMON_ERROR_CODES,
    WARM_UP_DESCRIPTION,
)
from antidetect.gui.api_errors import ApiError, ApiRoute, ErrorTranslator
from antidetect.gui.api_structures import ErrorCode, ProfileReference
from antidetect.store import Store
from antidetect.structures import Profile
from antidetect.warm_up.service import WarmUpService
from antidetect.warm_up.structures import WarmUpRequest, WarmUpRun


class WarmUpRoutes:
    """
    REST routes of the warm-ups of profiles.
    """

    def __init__(self, service: WarmUpService):
        self.service: WarmUpService = service
        self.store: Store = service.manager.store

    def _get_run(self, reference: str) -> WarmUpRun:
        """
        Return the last warm-up of a profile or refuse.
        """
        profile: Profile = self.store.get_profile(reference)
        run: WarmUpRun | None = self.service.run_by_profile.get(
            profile.profile_id,
        )
        if not run:
            raise ApiError(
                code=ErrorCode.WARM_UP_NOT_FOUND,
                detail=(
                    f'{profile.name} has had no warm-up since the app started: POST '
                    f'/api/profiles/{reference}/warm-up starts one'
                ),
            )

        return run

    async def start_warm_up(
        self,
        reference: ProfileReference,
        body: WarmUpRequest = WarmUpRequest(),
    ) -> WarmUpRun:
        """
        Put a closed profile into the queue of the warm-ups and answer at once.
        """
        profile: Profile = self.store.get_profile(reference)

        return self.service.start(
            profile_id=profile.profile_id,
            request=body,
        )

    async def get_warm_up(self, reference: ProfileReference) -> WarmUpRun:
        """
        Return the last warm-up of a profile.
        """
        return self._get_run(reference)

    async def wait_warm_up(
        self,
        reference: ProfileReference,
        timeout_s: Annotated[
            float,
            Query(ge=0.0, le=3600.0, description='How long to wait, at most an hour.'),
        ] = 60.0,
    ) -> WarmUpRun:
        """
        Answer when the warm-up of a profile has ended and its browser is closed.
        """
        profile_id: str = self._get_run(reference).profile_id
        run: WarmUpRun = await self.service.wait(
            profile_id=profile_id,
            timeout_s=timeout_s,
        )
        if self.service.is_busy(profile_id):
            raise ApiError(
                code=ErrorCode.WAIT_TIMEOUT,
                detail=f'{run.profile_name} still warms up after {timeout_s:g} seconds',
            )

        return run

    async def stop_warm_up(self, reference: ProfileReference) -> WarmUpRun:
        """
        Stop the warm-up of a profile and answer when its browser is closed.
        """
        run: WarmUpRun = self._get_run(reference)
        await self.service.stop(run.profile_id)

        return run

    def generate_router(self) -> APIRouter:
        """
        Generate the router of the warm-ups with its OpenAPI metadata.
        """
        responses = ErrorTranslator.generate_responses
        router: APIRouter = APIRouter(
            prefix='/api/profiles/{reference}/warm-up',
            tags=['warm-up'],
            responses=responses(*COMMON_ERROR_CODES),
            route_class=ApiRoute,
        )
        router.add_api_route(
            '',
            self.start_warm_up,
            methods=['POST'],
            summary='Warm a profile up',
            description=WARM_UP_DESCRIPTION,
            response_description='The warm-up, it waits for its turn.',
            operation_id='startWarmUp',
            responses=responses(
                ErrorCode.PROFILE_NOT_FOUND,
                ErrorCode.PROFILE_OPEN,
                ErrorCode.PROFILE_BUSY,
                ErrorCode.NEW_EXIT,
                ErrorCode.OWN_IP_FORBIDDEN,
                ErrorCode.BROWSER_MISSING,
            ),
        )
        router.add_api_route(
            '',
            self.get_warm_up,
            methods=['GET'],
            summary='Show a warm-up',
            description=(
                'The last warm-up of a profile since the app started, also one that still works.'
            ),
            response_description='The warm-up with what the profile has done.',
            operation_id='getWarmUp',
            responses=responses(
                ErrorCode.PROFILE_NOT_FOUND,
                ErrorCode.WARM_UP_NOT_FOUND,
            ),
        )
        router.add_api_route(
            '/wait',
            self.wait_warm_up,
            methods=['GET'],
            summary='Wait for the end of a warm-up',
            description=(
                'Answer when the warm-up has ended and its browser is closed, without polling. '
                'Give the HTTP client a longer timeout than timeout_s.'
            ),
            response_description='The warm-up that has ended.',
            operation_id='waitWarmUp',
            responses=responses(
                ErrorCode.PROFILE_NOT_FOUND,
                ErrorCode.WARM_UP_NOT_FOUND,
                ErrorCode.WAIT_TIMEOUT,
            ),
        )
        router.add_api_route(
            '/stop',
            self.stop_warm_up,
            methods=['POST'],
            summary='Stop a warm-up',
            description=(
                'Take a profile out of the queue, or close the browser of its warm-up. What it has '
                'got so far stays in the profile. An ended warm-up is no error.'
            ),
            response_description='The warm-up that has ended.',
            operation_id='stopWarmUp',
            responses=responses(
                ErrorCode.PROFILE_NOT_FOUND,
                ErrorCode.WARM_UP_NOT_FOUND,
            ),
        )

        return router
