from fastapi import APIRouter

from antidetect.gui.api_constants import COMMON_ERROR_CODES, MOVE_ERROR_CODES
from antidetect.gui.api_errors import ApiRoute, ErrorTranslator
from antidetect.gui.api_structures import (
    MissingExtension,
    MovedLine,
    MovedList,
    MoveRequest,
    StayedLine,
)
from antidetect.manager import ProfileManager
from antidetect.moving.constants import ABSENT_TEXT
from antidetect.moving.mover import SOURCE_BY_KIND, ProfileMover
from antidetect.moving.source import SourceError
from antidetect.moving.structures import SourceAccess, SourceKind
from antidetect.store import Store
from antidetect.structures import ProfileList


class ProfileMoveRoutes:
    """
    REST route that adds the profiles of another antidetect browser.
    """

    def __init__(self, manager: ProfileManager):
        self.manager: ProfileManager = manager

    @staticmethod
    def _generate_stayed(
        mover: ProfileMover,
        plan: ProfileList,
        source_ids: list[str],
    ) -> list[StayedLine]:
        """
        Generate the lines of the profiles that are not added, ids without a profile are the last.
        """
        known_ids: set[str] = {
            profile.source_id
            for profile in mover.profile_by_line.values()
        }

        return [
            *(
                StayedLine(
                    source_id=mover.profile_by_line[left_out.line].source_id,
                    name=left_out.name,
                    reason=left_out.reason,
                )
                for left_out in sorted([*plan.left_out, *mover.left_out])
            ),
            *(
                StayedLine(
                    source_id=source_id,
                    name='',
                    reason=ABSENT_TEXT.format(title=mover.source.title),
                )
                for source_id in source_ids
                if source_id not in known_ids
            ),
        ]

    def _describe_proxy(self, profile_id: str) -> str:
        """
        Return the proxy of a new profile without its password, '' for a profile without one.
        """
        store: Store = self.manager.store
        proxy_id: str | None = store.get_profile(profile_id).proxy_id
        if not proxy_id:
            return ''

        return store.parse_proxy(store.get_proxy(proxy_id)).masked

    async def _add(
        self,
        mover: ProfileMover,
        plan: ProfileList,
    ) -> tuple[list[MovedLine], str]:
        """
        Add the profiles of a plan, return them and why the other browser gave no more.
        """
        added: list[MovedLine] = []
        try:
            async for added_profiles in mover.move(plan.profiles):
                added += [
                    MovedLine(
                        source_id=mover.profile_by_line[profile.line].source_id,
                        profile_id=profile.profile_id,
                        name=profile.name,
                        proxy=self._describe_proxy(profile.profile_id),
                        cookie_count=profile.cookie_count,
                        warnings=profile.warnings,
                    )
                    for profile in added_profiles
                ]

        except SourceError as error:
            return added, str(error)

        return added, ''

    async def move_profiles(
        self,
        source: SourceKind,
        options: MoveRequest,
    ) -> MovedList:
        """
        Add the profiles of another antidetect browser.
        """
        mover: ProfileMover = ProfileMover(
            manager=self.manager,
            source=SOURCE_BY_KIND[source](
                SourceAccess(token=options.token, port=options.port),
            ),
        )
        mover.takes_cookies = options.cookies
        plan: ProfileList = mover.choose(
            plan=await mover.find_profiles(),
            source_ids=options.source_ids,
            takes_without_proxy=options.without_proxy,
        )
        problem: str = ''
        moved: list[MovedLine] = [
            MovedLine(
                source_id=mover.profile_by_line[listed.line].source_id,
                name=listed.name,
                proxy=listed.proxy,
                warnings=listed.warnings,
            )
            for listed in plan.profiles
        ]
        if not options.dry_run:
            moved, problem = await self._add(mover=mover, plan=plan)

        return MovedList(
            profiles=moved,
            left_out=self._generate_stayed(
                mover=mover,
                plan=plan,
                source_ids=options.source_ids or [],
            ),
            missing_extensions=[
                MissingExtension(title=extension.title, url=extension.url)
                for extension in sorted(mover.missing_extensions)
            ],
            problem=problem,
        )

    def generate_router(self) -> APIRouter:
        """
        Generate the router of the move with its OpenAPI metadata.
        """
        responses = ErrorTranslator.generate_responses
        router: APIRouter = APIRouter(
            prefix='/api/profiles',
            tags=['profiles'],
            responses=responses(*COMMON_ERROR_CODES),
            route_class=ApiRoute,
        )
        router.add_api_route(
            '/move/{source}',
            self.move_profiles,
            methods=['POST'],
            summary='Add the profiles of another antidetect browser',
            description=(
                'Add the profiles of your account in Dolphin{anty}, AdsPower, Octo Browser, '
                'GoLogin, Multilogin, MoreLogin, Vision or Undetectable: names, folders as tags, '
                'notes, proxies, start pages and cookies. Beta: made by the documentation of these '
                'browsers. Each profile gets a new fingerprint. '
                'The token goes only to that browser and is saved nowhere. A profile that is here '
                'already is left out, so the same request can be sent again. A profile whose '
                'proxy cannot come is left out too: it would show your own IP. Cookies take a few '
                'seconds for each profile, so move hundreds in parts with source_ids.'
            ),
            response_description='The new profiles and the ones that stay in the other browser.',
            operation_id='moveProfiles',
            responses=responses(*MOVE_ERROR_CODES),
        )

        return router
