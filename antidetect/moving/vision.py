from typing import ClassVar

from pydantic import JsonValue

from antidetect.moving.constants import HIDDEN_PROXY_TEXT, VISION_URL
from antidetect.moving.source import ProfileSource
from antidetect.moving.structures import (
    SourceAccess,
    SourceKind,
    SourceProfile,
    SourceProxy,
    VisionFolder,
    VisionProfile,
    VisionProxy,
)


class VisionSource(ProfileSource):
    """
    Profiles of Vision from its cloud.
    """
    kind: ClassVar[SourceKind] = SourceKind.VISION

    def __init__(self, access: SourceAccess):
        super().__init__(access)
        self.interval_s: float = 0.35
        self.page_size: int = 100

    def _generate_headers(self) -> dict[str, str]:
        """
        Generate the header that carries the token.
        """
        return {'X-Token': self.token}

    def _parse_proxy(
        self,
        profile: VisionProfile,
        proxy_by_id: dict[str, VisionProxy],
    ) -> SourceProxy | None:
        """
        Parse the proxy of a profile or find it by its id.
        """
        proxy: VisionProxy | None = profile.proxy or proxy_by_id.get(
            profile.proxy_id,
        )
        if not proxy:
            if not profile.proxy_id:
                return self._find_proxy_doubt(
                    answer=profile,
                    field_names=('proxy', 'proxy_id'),
                )

            return SourceProxy(
                problem=self._generate_problem(HIDDEN_PROXY_TEXT),
            )

        return SourceProxy(
            scheme=proxy.kind.lower(),
            host=proxy.host,
            port=proxy.port,
            username=proxy.username,
            password=proxy.password,
            rotate_url=proxy.rotate_url,
        )

    async def _fetch_proxies(
        self,
        folder: VisionFolder,
    ) -> dict[str, VisionProxy]:
        """
        Fetch the proxies of a folder.
        """
        content: JsonValue = await self.request(
            method='GET',
            url=f'{VISION_URL}/folders/{folder.folder_id}/proxies',
        )
        proxies: list[VisionProxy] = [
            self._parse(VisionProxy, item)
            for item in self._extract_items(content, 'data')
        ]

        return {proxy.proxy_id: proxy for proxy in proxies}

    async def _fetch_items(self, folder: VisionFolder) -> list[VisionProfile]:
        """
        Fetch the profiles of a folder, the first page is 0.
        """
        profile_by_id: dict[str, VisionProfile] = {}
        page: int = 0
        while True:
            content: JsonValue = await self.request(
                method='GET',
                url=f'{VISION_URL}/folders/{folder.folder_id}/profiles',
                params={'pn': str(page), 'ps': str(self.page_size)},
            )
            known_count: int = len(profile_by_id)
            for item in self._extract_items(content, 'data', 'items'):
                profile: VisionProfile = self._parse(VisionProfile, item)
                profile_by_id[profile.profile_id] = profile
            total: JsonValue = content['data'].get('total')
            if len(profile_by_id) in (known_count, total):
                return list(profile_by_id.values())

            page += 1

    async def _fetch_folder(self, folder: VisionFolder) -> list[SourceProfile]:
        """
        Fetch the profiles of a folder with their proxies.
        """
        profiles: list[VisionProfile] = await self._fetch_items(folder)
        proxy_by_id: dict[str, VisionProxy] = {}
        if any(profile.proxy_id and not profile.proxy for profile in profiles):
            proxy_by_id = await self._fetch_proxies(folder)

        return [
            SourceProfile(
                source_id=profile.profile_id,
                name=profile.name,
                folder=folder.name,
                folder_id=folder.folder_id,
                tags=tuple(tag for tag in profile.tags if isinstance(tag, str)),
                notes=profile.notes,
                proxy=self._parse_proxy(
                    profile=profile,
                    proxy_by_id=proxy_by_id,
                ),
                platform=self._find_platform(profile.platform),
                is_phone=self._is_phone(profile.platform),
            )
            for profile in profiles
        ]

    async def fetch_profiles(self) -> list[SourceProfile]:
        """
        Fetch the profiles of all folders.
        """
        content: JsonValue = await self.request(
            method='GET',
            url=f'{VISION_URL}/folders',
        )
        folders: list[VisionFolder] = [
            self._parse(VisionFolder, item)
            for item in self._extract_items(content, 'data')
        ]

        return [
            profile
            for folder in folders
            for profile in await self._fetch_folder(folder)
        ]

    async def fetch_cookies(self, profile: SourceProfile) -> list[JsonValue]:
        """
        Fetch the cookies of a profile.
        """
        content: JsonValue = await self.request(
            method='GET',
            url=f'{VISION_URL}/cookies/{profile.folder_id}/{profile.source_id}',
        )

        return self._extract_items(content, 'data')
