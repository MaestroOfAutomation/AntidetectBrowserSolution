from typing import ClassVar

from pydantic import JsonValue

from antidetect.moving.constants import (
    HIDDEN_PROXY_TEXT,
    MULTILOGIN_APP_URL,
    MULTILOGIN_URL,
    OWN_PROXY_TEXT,
    PASSWORD_TEXT,
)
from antidetect.moving.source import ProfileSource
from antidetect.moving.structures import (
    MultiloginFolder,
    MultiloginParameters,
    MultiloginProfile,
    SourceAccess,
    SourceKind,
    SourceProfile,
    SourceProxy,
)


class MultiloginSource(ProfileSource):
    """
    Profiles of Multilogin from its cloud, their cookies from its app on this computer.
    """
    kind: ClassVar[SourceKind] = SourceKind.MULTILOGIN

    def __init__(self, access: SourceAccess):
        super().__init__(access)
        self.interval_s: float = 1.25  # API: 50 requests a minute of a team
        self.page_size: int = 100
        self.port: int = 45001
        self.app_url: str = MULTILOGIN_APP_URL
        self.folder_by_id: dict[str, str] = {}
        self.parameters_by_id: dict[str, MultiloginParameters] = {}

    def _parse_proxy(self, profile_id: str) -> SourceProxy | None:
        """
        Parse the proxy of a profile, one that Multilogin rents out has no host.
        """
        if profile_id not in self.parameters_by_id:
            return SourceProxy(
                problem=self._generate_problem(HIDDEN_PROXY_TEXT),
            )

        parameters: MultiloginParameters = self.parameters_by_id[profile_id]
        if not parameters.proxy:
            is_off: bool = parameters.flags.proxy_masking == 'disabled'
            if is_off and not parameters.content.get('proxy'):
                return None

            return self._find_proxy_doubt(parameters) or SourceProxy(
                problem=self._generate_problem(HIDDEN_PROXY_TEXT),
            )

        if not parameters.proxy.host:
            return SourceProxy(problem=self._generate_problem(OWN_PROXY_TEXT))

        return SourceProxy(
            scheme=parameters.proxy.kind,
            host=parameters.proxy.host,
            port=parameters.proxy.port,
            username=parameters.proxy.username,
            password=parameters.proxy.password,
        )

    def _parse_profile(self, profile: MultiloginProfile) -> SourceProfile:
        """
        Parse a profile of the search with its settings.
        """
        parameters: MultiloginParameters = self.parameters_by_id.get(
            profile.profile_id,
            MultiloginParameters(),
        )
        language: str = ''
        if parameters.flags.localization_masking == 'custom':
            language = self._generate_language(
                parameters.fingerprint.localization.locale,
            )

        return SourceProfile(
            source_id=profile.profile_id,
            name=profile.name,
            folder=self.folder_by_id.get(profile.folder_id, ''),
            folder_id=profile.folder_id,
            tags=tuple(profile.tags),
            notes=profile.notes,
            proxy=self._parse_proxy(profile.profile_id),
            pages=tuple(parameters.pages),
            platform=self._find_platform(profile.system),
            is_phone=self._is_phone(profile.system),
            language=language,
            cookie_problem=(
                self._generate_problem(PASSWORD_TEXT)
                if profile.has_password
                else ''
            ),
        )

    async def _fetch_folders(self):
        """
        Fetch the names of the folders.
        """
        content: JsonValue = await self.request(
            method='GET',
            url=f'{MULTILOGIN_URL}/workspace/folders',
        )
        for item in self._extract_items(content, 'data', 'folders'):
            folder: MultiloginFolder = self._parse(MultiloginFolder, item)
            self.folder_by_id[folder.folder_id] = folder.name

    async def _fetch_parameters(self, profiles: list[MultiloginProfile]):
        """
        Fetch the settings of profiles, a search has none.
        """
        content: JsonValue = await self.request(
            method='POST',
            url=f'{MULTILOGIN_URL}/profile/metas',
            body={'ids': [profile.profile_id for profile in profiles]},
        )
        for item in self._extract_items(content, 'data', 'profiles'):
            profile: MultiloginProfile = self._parse(MultiloginProfile, item)
            self.parameters_by_id[profile.profile_id] = profile.parameters

    async def _fetch_page(self, offset: int) -> list[SourceProfile]:
        """
        Fetch a page of the search with the settings of its profiles.
        """
        content: JsonValue = await self.request(
            method='POST',
            url=f'{MULTILOGIN_URL}/profile/search',
            body={
                'is_removed': False,
                'limit': self.page_size,
                'offset': offset,
                'search_text': '',
                'storage_type': 'all',
                'order_by': 'created_at',
                'sort': 'asc',
            },
        )
        profiles: list[MultiloginProfile] = [
            self._parse(MultiloginProfile, item)
            for item in self._extract_items(content, 'data', 'profiles')
        ]
        if not profiles:
            return []

        await self._fetch_parameters(profiles)

        return list(map(self._parse_profile, profiles))

    async def fetch_profiles(self) -> list[SourceProfile]:
        """
        Fetch all profiles page by page.
        """
        await self._fetch_folders()
        profiles: list[SourceProfile] = []
        while True:
            page: list[SourceProfile] = await self._fetch_page(
                offset=len(profiles),
            )
            profiles += page
            if len(page) < self.page_size:
                return profiles

    async def check_cookies(self, profile: SourceProfile):
        """
        Check that the app of Multilogin is open, only it gives cookies.
        """
        await self.request(method='GET', url=f'{self.app_url}/api/v1/version')

    async def fetch_cookies(self, profile: SourceProfile) -> JsonValue:
        """
        Fetch the cookies of a profile from the app.
        """
        content: JsonValue = await self.request(
            method='POST',
            url=f'{self.app_url}/api/v1/cookie_export',
            body={
                'profile_id': profile.source_id,
                'folder_id': profile.folder_id,
            },
        )

        return self._extract(content, 'data', 'cookies')
