from typing import ClassVar

from pydantic import JsonValue

from antidetect.moving.constants import (
    HIDDEN_LOGIN_TEXT,
    MORELOGIN_ACCESS_CODES,
    MORELOGIN_BUSY_CODES,
    MORELOGIN_SCHEME_BY_NUMBER,
    MORELOGIN_SYSTEM_BY_NUMBER,
    OWN_PROXY_TEXT,
    REQUEST_REFUSED_TEXT,
    TOKEN_REFUSED_TEXT,
)
from antidetect.moving.source import (
    ProfileSource,
    SourceAccessError,
    SourceProfileError,
)
from antidetect.moving.structures import (
    MoreLoginProfile,
    MoreLoginProxy,
    SourceAccess,
    SourceKind,
    SourceProfile,
    SourceProxy,
    SourceReply,
)


class MoreLoginSource(ProfileSource):
    """
    Profiles of MoreLogin from its app on this computer.
    """
    kind: ClassVar[SourceKind] = SourceKind.MORELOGIN

    def __init__(self, access: SourceAccess):
        super().__init__(access)
        self.interval_s: float = 0.35  # API: 200 requests a minute
        self.page_size: int = 100

    def _generate_headers(self) -> dict[str, str]:
        """
        Generate the header that carries the token, the app takes it without 'Bearer'.
        """
        return {'Authorization': self.token} if self.token else {}

    @staticmethod
    def _extract_code(reply: SourceReply) -> JsonValue:
        """
        Extract the code of an answer, a refusal comes with HTTP 200: {"code": 35000, "msg": "..."}.
        """
        return (
            reply.content.get('code')
            if isinstance(reply.content, dict)
            else None
        )

    def _is_busy(self, reply: SourceReply) -> bool:
        """
        Check if MoreLogin asks to come later.
        """
        return (
            super()._is_busy(reply)
            or self._extract_code(reply) in MORELOGIN_BUSY_CODES
        )

    def _check(self, reply: SourceReply):
        """
        Raise the problem of an answer that has no data.
        """
        super()._check(reply)
        code: JsonValue = self._extract_code(reply)
        if code == 0:
            return

        reason: str = self._extract_reason(reply.content) or f'code {code}'
        if code in MORELOGIN_ACCESS_CODES:
            raise SourceAccessError(self._generate_problem(TOKEN_REFUSED_TEXT))

        raise SourceProfileError(
            self._generate_problem(REQUEST_REFUSED_TEXT, reason),
        )

    def _parse_proxy(self, profile: MoreLoginProfile) -> SourceProxy | None:
        """
        Parse the proxy of a profile, a member of a team gets no password of it.
        """
        proxy: MoreLoginProxy | None = profile.proxy
        if not proxy:
            return self._find_proxy_doubt(
                answer=profile,
                field_names=('proxy', 'proxyId'),
            )

        scheme: str = MORELOGIN_SCHEME_BY_NUMBER.get(proxy.kind, '')
        if not proxy.host or not scheme:
            return SourceProxy(problem=self._generate_problem(OWN_PROXY_TEXT))

        if proxy.username and not proxy.password:
            return SourceProxy(
                problem=self._generate_problem(HIDDEN_LOGIN_TEXT),
            )

        return SourceProxy(
            scheme=scheme,
            host=proxy.host,
            port=proxy.port,
            username=proxy.username,
            password=proxy.password,
            rotate_url=proxy.rotate_url,
        )

    def _parse_profile(self, content: JsonValue) -> SourceProfile:
        """
        Parse a profile of the list or a whole one.
        """
        profile: MoreLoginProfile = self._parse(MoreLoginProfile, content)
        system: str = MORELOGIN_SYSTEM_BY_NUMBER.get(profile.system, '')

        return SourceProfile(
            source_id=profile.profile_id,
            name=profile.name,
            folder=profile.group_name,
            tags=tuple(tag.name for tag in profile.tags),
            notes=profile.notes,
            proxy=self._parse_proxy(profile),
            pages=tuple(profile.start.pages),
            platform=self._find_platform(system),
            is_phone=self._is_phone(system),
        )

    async def _fetch_whole(self, profile: SourceProfile) -> JsonValue:
        """
        Fetch a whole profile with its cookies.
        """
        content: JsonValue = await self.request(
            method='POST',
            url=f'{self.app_url}/api/env/detail',
            body={'envId': profile.source_id},
        )

        return self._extract(content, 'data')

    async def fetch_profiles(self) -> list[SourceProfile]:
        """
        Fetch all profiles page by page.
        """
        profiles: list[SourceProfile] = []
        page: int = 1
        while True:
            content: JsonValue = await self.request(
                method='POST',
                url=f'{self.app_url}/api/env/page',
                body={'pageNo': page, 'pageSize': self.page_size},
            )
            items: list[JsonValue] = self._extract_items(
                content,
                'data',
                'dataList',
            )
            profiles += [self._parse_profile(item) for item in items]
            if len(items) < self.page_size:
                return profiles

            page += 1

    async def fetch_rest(self, profile: SourceProfile) -> SourceProfile:
        """
        Fetch a whole profile: a list has neither its system nor its pages, a whole one no proxy.
        """
        rest: SourceProfile = self._parse_profile(
            await self._fetch_whole(profile),
        )

        return rest._replace(
            folder=profile.folder,
            tags=profile.tags,
            proxy=profile.proxy,
        )

    async def fetch_cookies(self, profile: SourceProfile) -> JsonValue:
        """
        Fetch the cookies of a profile, a part of its settings.
        """
        return self._extract(await self._fetch_whole(profile), 'cookies')
