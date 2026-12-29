from typing import ClassVar

from pydantic import JsonValue

from antidetect.moving.constants import (
    GOLOGIN_OWN_PROXY_KINDS,
    GOLOGIN_URL,
    LOST_TOKEN_TEXT,
    OWN_PROXY_TEXT,
)
from antidetect.moving.source import (
    ProfileSource,
    SourceAccessError,
    SourceProfileError,
)
from antidetect.moving.structures import (
    GoLoginProfile,
    GoLoginProxy,
    NamedAnswer,
    SourceAccess,
    SourceExtension,
    SourceKind,
    SourceProfile,
    SourceProxy,
    SourceReply,
)


class GoLoginSource(ProfileSource):
    """
    Profiles of GoLogin from its cloud.
    """
    kind: ClassVar[SourceKind] = SourceKind.GOLOGIN

    def __init__(self, access: SourceAccess):
        super().__init__(access)
        self.interval_s: float = 0.35  # API: 300 requests a minute
        self.folder_by_id: dict[str, str] = {}

    def _is_busy(self, reply: SourceReply) -> bool:
        """
        Check if GoLogin asks to come later.
        """
        if reply.status == 429:
            raise SourceAccessError(LOST_TOKEN_TEXT)

        return super()._is_busy(reply)

    def _parse_proxy(self, profile: GoLoginProfile) -> SourceProxy | None:
        """
        Parse the proxy of a profile, a list has only its kind and host.
        """
        proxy: GoLoginProxy = profile.proxy
        kind: str = proxy.mode or profile.proxy_kind
        if not profile.is_proxy_on or kind == 'none':
            return None

        if not kind:
            return self._find_proxy_doubt(
                answer=profile,
                field_names=('proxy', 'proxyType'),
            )

        if kind in GOLOGIN_OWN_PROXY_KINDS:
            return SourceProxy(problem=self._generate_problem(OWN_PROXY_TEXT))

        host: str = proxy.host or profile.host
        port: str = proxy.port or profile.port

        return SourceProxy(
            scheme='ssh' if kind == 'possh' else kind,
            host=host,
            port=port,
            username=proxy.username,
            password=proxy.password,
            rotate_url=proxy.rotate_url,
            is_pending=not host or not port,
        )

    def _parse_profile(self, content: JsonValue) -> SourceProfile:
        """
        Parse a profile of the list or a whole one.
        """
        profile: GoLoginProfile = self._parse(GoLoginProfile, content)
        # A folder and a tag can be an id: '64f1c0a2b7d3e80012345678'.
        tags: list[str] = [
            self._generate_folder(folder=tag, name_by_id=self.folder_by_id)
            for tag in (*profile.folders, *profile.tags)
        ]
        language: str = ''
        if not profile.has_own_language:
            language = self._generate_language(profile.navigator.language)

        return SourceProfile(
            source_id=profile.profile_id,
            name=profile.name,
            tags=tuple(filter(None, tags)),
            notes=profile.notes,
            proxy=self._parse_proxy(profile),
            pages=tuple(profile.start_url.split()),
            extensions=tuple(
                SourceExtension(extension_id=extension_id)
                for extension_id in profile.extensions
            ),
            platform=self._find_platform(profile.system),
            is_phone=self._is_phone(profile.system),
            language=language,
        )

    async def _fetch_folders(self):
        """
        Fetch the names of the folders, profiles can have their ids.
        """
        try:
            content: JsonValue = await self.request(
                method='GET',
                url=f'{GOLOGIN_URL}/folders',
            )

        except SourceProfileError:
            return

        for item in content if isinstance(content, list) else []:
            folder: NamedAnswer = self._parse(NamedAnswer, item)
            self.folder_by_id[folder.answer_id] = folder.name

    async def fetch_profiles(self) -> list[SourceProfile]:
        """
        Fetch all profiles, a page has 30.
        """
        item_by_id: dict[str, JsonValue] = {}
        page: int = 1
        while True:
            content: JsonValue = await self.request(
                method='GET',
                url=f'{GOLOGIN_URL}/browser/v2',
                params={'page': str(page)},
            )
            known_count: int = len(item_by_id)
            for item in self._extract_items(content, 'profiles'):
                item_by_id[self._parse(GoLoginProfile, item).profile_id] = item
            is_known_page: bool = len(item_by_id) == known_count
            if is_known_page or len(item_by_id) == content.get('allProfilesCount'):
                break

            page += 1
        if item_by_id:
            await self._fetch_folders()

        return [self._parse_profile(item) for item in item_by_id.values()]

    async def fetch_rest(self, profile: SourceProfile) -> SourceProfile:
        """
        Fetch a whole profile: a list has no login of its proxy and no start page.
        """
        content: JsonValue = await self.request(
            method='GET',
            url=f'{GOLOGIN_URL}/browser/{profile.source_id}',
        )
        rest: SourceProfile = self._parse_profile(content)

        return rest._replace(
            tags=tuple(dict.fromkeys((*profile.tags, *rest.tags))),
            extensions=rest.extensions or profile.extensions,
        )

    async def fetch_cookies(self, profile: SourceProfile) -> list[JsonValue]:
        """
        Fetch the cookies of a profile.
        """
        content: JsonValue = await self.request(
            method='GET',
            url=f'{GOLOGIN_URL}/browser/{profile.source_id}/cookies',
        )

        return self._extract_items(content)
