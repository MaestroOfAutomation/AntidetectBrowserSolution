from typing import Annotated

from fastapi import APIRouter, Query

from antidetect.constants import PROXY_FORMATS_TEXT
from antidetect.gui.api_constants import COMMON_ERROR_CODES
from antidetect.gui.api_errors import ApiError, ApiRoute, ErrorTranslator
from antidetect.gui.api_structures import (
    AddedProxies,
    AddProxiesRequest,
    BadLine,
    CheckProxiesRequest,
    DeletedProxy,
    ErrorCode,
    ProxyCheckSummary,
    ProxyReference,
    ProxySummary,
    UpdateProxyRequest,
)
from antidetect.manager import ProfileManager
from antidetect.network import NetworkCatalog
from antidetect.store import Store
from antidetect.structures import GeoInfo, Profile, ProxyCheck, ProxyEntry


class ProxyRoutes:
    """
    REST routes of saved proxies.
    """

    def __init__(self, manager: ProfileManager):
        self.manager: ProfileManager = manager
        self.store: Store = manager.store

    @staticmethod
    def _generate_check(check: ProxyCheck) -> ProxyCheckSummary:
        """
        Generate the API view of a proxy check.
        """
        geo: GeoInfo | None = check.geo

        return ProxyCheckSummary(
            is_ok=check.is_ok,
            ip=geo.ip if geo else None,
            country_code=geo.country_code if geo else None,
            city=geo.city if geo else None,
            timezone=geo.timezone if geo else None,
            asn=geo.asn if geo else None,
            network=geo.network if geo else None,
            is_known_data_center=NetworkCatalog().is_data_center(geo),
            latency_ms=check.latency_ms,
            error=check.error or None,
            checked_at=check.checked_at,
        )

    def _generate_summaries(
        self,
        entries: list[ProxyEntry],
    ) -> list[ProxySummary]:
        """
        Generate the API view of saved proxies, without their passwords and rotation links.
        """
        profiles_by_proxy: dict[str, list[Profile]] = (
            self.store.group_profiles_by_proxy()
        )

        return [
            ProxySummary(
                proxy_id=entry.proxy_id,
                address=self.store.parse_proxy(entry).masked,
                label=entry.label,
                tags=entry.tags,
                has_rotate_url=bool(entry.rotate_url),
                sticky_template=entry.sticky_template,
                profile_ids=[
                    profile.profile_id
                    for profile in profiles_by_proxy.get(entry.proxy_id, [])
                ],
                check=(
                self._generate_check(entry.check)
                if entry.check
                else None
            ),
                created_at=entry.created_at,
            )
            for entry in entries
        ]

    def _get_entry(self, proxy_id: str) -> ProxyEntry:
        """
        Return a saved proxy or refuse.
        """
        entry: ProxyEntry | None = self.store.proxy_by_id.get(proxy_id)
        if not entry:
            raise ApiError(
                code=ErrorCode.PROXY_NOT_FOUND,
                detail=f'No proxy {proxy_id}: GET /api/proxies lists all',
            )

        return entry

    async def list_proxies(
        self,
        tag: Annotated[
            list[str],
            Query(description='Only proxies with this tag, or with all of several.'),
        ] = [],
    ) -> list[ProxySummary]:
        """
        Return the saved proxies.
        """
        return self._generate_summaries([
            entry
            for entry in self.store.list_proxies()
            if set(tag) <= set(entry.tags)
        ])

    async def add_proxies(self, body: AddProxiesRequest) -> AddedProxies:
        """
        Save proxies in any form.
        """
        text: str = '\n'.join(body.proxies)
        pasted, bad_texts = self.store.parser.parse_lines(text)
        if not pasted:
            raise ApiError(code=ErrorCode.BAD_PROXY, detail=PROXY_FORMATS_TEXT)

        entries: list[ProxyEntry] = self.store.add_pasted(
            pasted=pasted,
            tags=body.tags,
        )

        return AddedProxies(
            proxies=self._generate_summaries(entries),
            bad_lines=[
                BadLine(
                    line=number,
                    text=self.store.parser.mask_line(line.strip()),
                )
                for number, line in enumerate(text.splitlines(), start=1)
                if line.strip() in bad_texts
            ],
        )

    async def get_proxy(self, proxy_id: ProxyReference) -> ProxySummary:
        """
        Return one saved proxy.
        """
        return self._generate_summaries([self._get_entry(proxy_id)])[0]

    async def update_proxy(
        self,
        proxy_id: ProxyReference,
        body: UpdateProxyRequest,
    ) -> ProxySummary:
        """
        Change the given fields of a saved proxy.
        """
        entry: ProxyEntry = self._get_entry(proxy_id)
        changes: dict[str, object] = body.model_dump(
            include={'label', 'tags'},
            exclude_none=True,
        )
        changes |= body.model_dump(
            include={'rotate_url', 'sticky_template'},
            exclude_unset=True,
        )
        if body.sticky_template:
            self.manager.sticky.check_template(body.sticky_template)
        if body.proxy:
            changes['url'] = self.manager.writer.parse_proxy(body.proxy).proxy.url
        entry = self.store.update_proxy(proxy_id=proxy_id, changes=changes)

        return self._generate_summaries([entry])[0]

    async def check_proxies(
        self,
        body: CheckProxiesRequest = CheckProxiesRequest(),
    ) -> list[ProxySummary]:
        """
        Check all saved proxies or the given ones.
        """
        proxy_ids: list[str] = list(self.store.proxy_by_id)
        if body.proxy_ids is not None:
            proxy_ids = [
                self._get_entry(proxy_id).proxy_id
                for proxy_id in body.proxy_ids
            ]
        entries: list[ProxyEntry] = await self.manager.check_proxies(proxy_ids)

        return self._generate_summaries(entries)

    async def check_proxy(self, proxy_id: ProxyReference) -> ProxySummary:
        """
        Check one saved proxy.
        """
        entry: ProxyEntry = await self.manager.check_proxy(
            self._get_entry(proxy_id).proxy_id,
        )

        return self._generate_summaries([entry])[0]

    async def rotate_proxy(self, proxy_id: ProxyReference) -> ProxySummary:
        """
        Open the rotation link of a mobile proxy and wait for its new IP.
        """
        entry: ProxyEntry = await self.manager.rotate_proxy(
            self._get_entry(proxy_id).proxy_id,
        )

        return self._generate_summaries([entry])[0]

    async def delete_proxy(self, proxy_id: ProxyReference) -> DeletedProxy:
        """
        Delete a saved proxy that no profile has.
        """
        entry: ProxyEntry = self._get_entry(proxy_id)
        profiles: list[Profile] = self.store.group_profiles_by_proxy().get(
            entry.proxy_id,
            [],
        )
        if profiles:
            names: str = ', '.join(profile.name for profile in profiles)
            raise ApiError(
                code=ErrorCode.PROXY_IN_USE,
                detail=f'Profiles have this proxy: {names}. Give them another one first.',
            )

        self.store.delete_proxies([entry.proxy_id])

        return DeletedProxy(deleted=entry.proxy_id)

    def _add_pool_routes(self, router: APIRouter):
        """
        Add the routes that read and write saved proxies.
        """
        responses = ErrorTranslator.generate_responses
        router.add_api_route(
            '',
            self.list_proxies,
            methods=['GET'],
            summary='List proxies',
            description='Return all saved proxies, or those with the given tags.',
            response_description='The proxies, never with a password.',
            operation_id='listProxies',
        )
        router.add_api_route(
            '',
            self.add_proxies,
            methods=['POST'],
            summary='Add proxies',
            description=(
                'Save proxies in any form. One that is saved already stays one entry, so a script '
                'can send its list on every run. Lines that are not a proxy come back in '
                'bad_lines, and only a request without any proxy is an error. Nothing checks the '
                'proxies here: POST /api/proxies/check does.'
            ),
            response_description='The entries of the accepted lines.',
            operation_id='addProxies',
            responses=responses(ErrorCode.BAD_PROXY),
        )
        router.add_api_route(
            '/{proxy_id}',
            self.get_proxy,
            methods=['GET'],
            summary='Show a proxy',
            response_description='The proxy.',
            operation_id='getProxy',
            responses=responses(ErrorCode.PROXY_NOT_FOUND),
        )
        router.add_api_route(
            '/{proxy_id}',
            self.update_proxy,
            methods=['PATCH'],
            summary='Change a proxy',
            description=(
                'Change the address, the name, the tags, the rotation link or the session template '
                'of a proxy. Its profiles take a new address at their next start.'
            ),
            response_description='The changed proxy.',
            operation_id='updateProxy',
            responses=responses(
                ErrorCode.BAD_PROXY,
                ErrorCode.BAD_TEMPLATE,
                ErrorCode.PROXY_TAKEN,
                ErrorCode.PROXY_NOT_FOUND,
            ),
        )
        router.add_api_route(
            '/{proxy_id}',
            self.delete_proxy,
            methods=['DELETE'],
            summary='Delete a proxy',
            description='Delete a saved proxy. Refused while a profile has it.',
            response_description='Id of the deleted proxy.',
            operation_id='deleteProxy',
            responses=responses(
                ErrorCode.PROXY_NOT_FOUND,
                ErrorCode.PROXY_IN_USE,
            ),
        )

    def _add_check_routes(self, router: APIRouter):
        """
        Add the routes that go out through a proxy.
        """
        responses = ErrorTranslator.generate_responses
        router.add_api_route(
            '/check',
            self.check_proxies,
            methods=['POST'],
            summary='Check proxies',
            description=(
                'Check all saved proxies or the given ones, 20 at a time. A dead proxy is no '
                'error: read check.is_ok and check.error of each. One takes up to 45 seconds.'
            ),
            response_description='The proxies with their new checks.',
            operation_id='checkProxies',
            responses=responses(ErrorCode.PROXY_NOT_FOUND),
        )
        router.add_api_route(
            '/{proxy_id}/check',
            self.check_proxy,
            methods=['POST'],
            summary='Check a proxy',
            description=(
                'Find the exit IP and the place of a proxy. A dead proxy is no error: read '
                'check.is_ok and check.error. Takes up to 45 seconds.'
            ),
            response_description='The proxy with its new check.',
            operation_id='checkProxy',
            responses=responses(ErrorCode.PROXY_NOT_FOUND),
        )
        router.add_api_route(
            '/{proxy_id}/rotate',
            self.rotate_proxy,
            methods=['POST'],
            summary='Change the IP of a mobile proxy',
            description=(
                'Open the rotation link of a proxy, then check it until its IP is another one. '
                'Refused while a profile is open through it. The other way to a new IP, a session '
                'id or a port of one profile, is POST /api/profiles/{reference}/sticky/renew.'
            ),
            response_description='The proxy with its new IP in check.',
            operation_id='rotateProxy',
            responses=responses(
                ErrorCode.NO_OTHER_EXIT,
                ErrorCode.PROXY_NOT_FOUND,
                ErrorCode.PROXY_BUSY,
                ErrorCode.EXIT_NOT_CHANGED,
            ),
        )

    def generate_router(self) -> APIRouter:
        """
        Generate the router of the proxies with its OpenAPI metadata.
        """
        router: APIRouter = APIRouter(
            prefix='/api/proxies',
            tags=['proxies'],
            responses=ErrorTranslator.generate_responses(*COMMON_ERROR_CODES),
            route_class=ApiRoute,
        )
        self._add_pool_routes(router)
        self._add_check_routes(router)

        return router
