import asyncio
from typing import Annotated

from fastapi import APIRouter, Query, Request

from antidetect.gui.api_constants import (
    COMMON_ERROR_CODES,
    LIST_ERROR_CODES,
    LIST_FILE_BODY,
    LIST_FORM_TEXT,
)
from antidetect.gui.api_errors import ApiError, ApiRoute, ErrorTranslator
from antidetect.gui.api_structures import (
    ErrorCode,
    ImportedLine,
    ImportedList,
    LeftOutLine,
)
from antidetect.manager import ProfileManager
from antidetect.profile_list import ProfileImporter
from antidetect.structures import ProfileList


class ProfileListRoutes:
    """
    REST route that adds the profiles of a table.
    """

    def __init__(self, manager: ProfileManager):
        self.importer: ProfileImporter = ProfileImporter(manager)

    async def _add(
        self,
        plan: ProfileList,
        is_dry_run: bool,
    ) -> list[ImportedLine]:
        """
        Add the profiles of a list, a dry run only shows them.
        """
        if not is_dry_run:
            return [
                ImportedLine(**added._asdict())
                async for added_profiles in self.importer.add(plan.profiles)
                for added in added_profiles
            ]

        return [
            ImportedLine(
                line=listed.line,
                name=listed.name,
                warnings=listed.warnings,
                cookie_count=(
                    len(listed.cookies.cookies) if listed.cookies else 0
                ),
            )
            for listed in plan.profiles
        ]

    async def import_profiles(
        self,
        request: Request,
        dry_run: Annotated[
            bool,
            Query(description='Only show what the import would do.'),
        ] = False,
        rename_taken: Annotated[
            bool,
            Query(description='Add a profile whose name is taken as "shop-1 2".'),
        ] = False,
    ) -> ImportedList:
        """
        Add the profiles of a table, one line after another.
        """
        # 'requests.post(url, files=...)' and 'curl -F' wrap a file into a form.
        content_type: str = request.headers.get('content-type', '')
        if content_type.lower().startswith('multipart/'):
            raise ApiError(code=ErrorCode.BAD_LIST, detail=LIST_FORM_TEXT)

        found: ProfileList = await asyncio.to_thread(
            self.importer.parser.parse_file,
            await request.body(),
        )
        plan: ProfileList = self.importer.plan(
            profile_list=found,
            renames_taken=rename_taken,
        )

        return ImportedList(
            profiles=await self._add(plan=plan, is_dry_run=dry_run),
            left_out=[
                LeftOutLine(
                    line=left_out.line,
                    name=left_out.name,
                    reason=left_out.reason,
                )
                for left_out in plan.left_out
            ],
            unknown_columns=plan.unknown_columns,
            without_proxy_count=plan.without_proxy_count,
        )

    def generate_router(self) -> APIRouter:
        """
        Generate the router of the import with its OpenAPI metadata.
        """
        responses = ErrorTranslator.generate_responses
        router: APIRouter = APIRouter(
            prefix='/api/profiles',
            tags=['profiles'],
            responses=responses(*COMMON_ERROR_CODES),
            route_class=ApiRoute,
        )
        router.add_api_route(
            '/import',
            self.import_profiles,
            methods=['POST'],
            summary='Add the profiles of a table',
            description=(
                'Add a profile for each line of an .xlsx or a CSV file, or for each profile of the '
                'text file that AdsPower exports. The body is the file itself. The titles of the '
                'columns are name, proxy, tags, notes, cookies and start pages, those of AdsPower '
                'fit too. A line whose proxy cannot be read is left out: its profile would show '
                'your own IP. A line whose name is taken is left out too, so the same file can be '
                'sent again. Cookies take a few seconds for each profile.'
            ),
            response_description='The new profiles and the lines that are left out.',
            operation_id='importProfiles',
            openapi_extra=LIST_FILE_BODY,
            responses=responses(*LIST_ERROR_CODES),
        )

        return router
