import asyncio

from fastapi import APIRouter, Request

from antidetect.gui.api_constants import COMMON_ERROR_CODES
from antidetect.gui.api_errors import ApiRoute, ErrorTranslator
from antidetect.gui.api_structures import (
    DeletedProfile,
    EmptiedTrash,
    ErrorCode,
    RestoredSummary,
    TrashedSummary,
    TrashReference,
)
from antidetect.gui.profile_routes import ProfileRoutes
from antidetect.manager import ProfileManager
from antidetect.structures import RestoredProfile, TrashedProfile


class TrashRoutes:
    """
    REST routes of the deleted profiles that can still come back.
    """

    def __init__(self, manager: ProfileManager, profiles: ProfileRoutes):
        self.manager: ProfileManager = manager
        self.profiles: ProfileRoutes = profiles

    async def list_trash(self) -> list[TrashedSummary]:
        """
        Return the deleted profiles, the last one first.
        """
        trashed_profiles: list[TrashedProfile] = await asyncio.to_thread(
            self.manager.trash.list_profiles,
        )

        return [
            TrashedSummary(**trashed._asdict())
            for trashed in trashed_profiles
        ]

    async def restore_profile(
        self,
        reference: TrashReference,
        request: Request,
    ) -> RestoredSummary:
        """
        Take a deleted profile back with its cookies and settings.
        """
        restored: RestoredProfile = await self.manager.restore_profile(
            reference,
        )

        return RestoredSummary(
            profile=self.profiles.generate_summary(
                profile=restored.profile,
                request=request,
            ),
            changes=restored.changes,
        )

    async def delete_trashed(self, reference: TrashReference) -> DeletedProfile:
        """
        Delete one profile of the trash for good.
        """
        trashed: TrashedProfile = self.manager.trash.get_profile(reference)
        await asyncio.to_thread(self.manager.trash.delete, trashed.trash_id)

        return DeletedProfile(deleted=trashed.trash_id)

    async def empty_trash(self) -> EmptiedTrash:
        """
        Delete every profile of the trash for good.
        """
        return EmptiedTrash(
            deleted=await asyncio.to_thread(self.manager.trash.delete_all),
        )

    def generate_router(self) -> APIRouter:
        """
        Generate the router of the trash with its OpenAPI metadata.
        """
        responses = ErrorTranslator.generate_responses
        router: APIRouter = APIRouter(
            prefix='/api/trash',
            tags=['profiles'],
            responses=responses(*COMMON_ERROR_CODES),
            route_class=ApiRoute,
        )
        router.add_api_route(
            '',
            self.list_trash,
            methods=['GET'],
            summary='List deleted profiles',
            description=(
                'The profiles that were deleted in the last 30 days, the last one first. They have '
                'their cookies, logins and settings. No other route shows them.'
            ),
            response_description='The deleted profiles.',
            operation_id='listTrash',
        )
        router.add_api_route(
            '/{reference}/restore',
            self.restore_profile,
            methods=['POST'],
            summary='Take a deleted profile back',
            description=(
                'Take a deleted profile back with its id, cookies, logins and settings. When '
                'another profile has its name or its port of the proxy now, it gets another one: '
                'changes tells.'
            ),
            response_description='The profile and what it could not keep.',
            operation_id='restoreProfile',
            responses=responses(
                ErrorCode.TRASH_NOT_FOUND,
                ErrorCode.OPEN_ELSEWHERE,
                ErrorCode.PROFILE_DAMAGED,
            ),
        )
        router.add_api_route(
            '/{reference}',
            self.delete_trashed,
            methods=['DELETE'],
            summary='Delete a profile of the trash for good',
            description=(
                'Delete a profile of the trash with its cookies, logins and settings. This cannot '
                'be undone.'
            ),
            response_description='Id of the profile that is gone.',
            operation_id='deleteTrashed',
            responses=responses(
                ErrorCode.TRASH_NOT_FOUND,
                ErrorCode.OPEN_ELSEWHERE,
            ),
        )
        # Trap: '/api/trash/' leads to '/api/trash', a DELETE of it would take all without a name.
        router.add_api_route(
            '/empty',
            self.empty_trash,
            methods=['POST'],
            summary='Empty the trash',
            description='Delete every profile of the trash for good. This cannot be undone.',
            response_description='How many profiles are gone.',
            operation_id='emptyTrash',
            responses=responses(ErrorCode.OPEN_ELSEWHERE),
        )

        return router
