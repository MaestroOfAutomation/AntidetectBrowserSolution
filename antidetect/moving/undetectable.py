from typing import ClassVar

from pydantic import JsonValue

from antidetect.moving.constants import REQUEST_REFUSED_TEXT
from antidetect.moving.source import ProfileSource, SourceProfileError
from antidetect.moving.structures import (
    SourceAccess,
    SourceKind,
    SourceProfile,
    SourceProxy,
    SourceReply,
    UndetectableProfile,
    UndetectableProxy,
)


class UndetectableSource(ProfileSource):
    """
    Profiles of Undetectable from its app on this computer.
    """
    kind: ClassVar[SourceKind] = SourceKind.UNDETECTABLE

    def __init__(self, access: SourceAccess):
        super().__init__(access)
        self.interval_s: float = 0.05
        self.proxy_by_id: dict[str, UndetectableProxy] = {}

    def _check(self, reply: SourceReply):
        """
        Raise the problem of an answer that has no data: {"code": 1, "data": {"error": "..."}}.
        """
        super()._check(reply)
        code: JsonValue = (
            reply.content.get('code')
            if isinstance(reply.content, dict)
            else None
        )
        if code == 0:
            return

        reason: str = ''
        if isinstance(reply.content, dict):
            reason = self._extract_reason(reply.content.get('data'))

        raise SourceProfileError(
            self._generate_problem(
                REQUEST_REFUSED_TEXT,
                reason or f'code {code}',
            ),
        )

    def _parse_proxy(self, profile: UndetectableProfile) -> SourceProxy | None:
        """
        Parse 'socks5://203.0.113.5:1080:login:pass', the id of a saved proxy or 'none'.
        """
        text: str = profile.proxy
        if text.lower() == 'none':
            return None

        if not text:
            return self._find_proxy_doubt(profile)

        saved: UndetectableProxy | None = self.proxy_by_id.get(text)
        if saved:
            return SourceProxy(
                scheme=saved.kind,
                host=saved.host,
                port=saved.port,
                username=saved.login,
                password=saved.password,
                rotate_url=saved.rotate_url,
            )

        scheme, mark, address = text.partition('://')
        if not mark:
            scheme, address = 'http', text
        host, _, rest = address.partition(':')
        port, _, login = rest.partition(':')
        username, _, password = login.partition(':')

        return SourceProxy(
            scheme=scheme,
            host=host,
            port=port,
            username=username,
            password=password,
        )

    async def _fetch_profile(self, profile_id: str) -> SourceProfile:
        """
        Fetch a whole profile, a list has no proxy.
        """
        content: JsonValue = await self.request(
            method='GET',
            url=f'{self.app_url}/profile/getinfo/{profile_id}',
        )
        profile: UndetectableProfile = self._parse(
            UndetectableProfile,
            self._extract(content, 'data'),
        )
        # 'Windows 10', 'macOS 14'
        system: str = profile.system.partition(' ')[0]

        return SourceProfile(
            source_id=profile_id,
            name=profile.name,
            folder=profile.folder,
            tags=tuple(profile.tags),
            notes=profile.notes,
            proxy=self._parse_proxy(profile),
            platform=self._find_platform(system),
            is_phone=self._is_phone(system),
        )

    async def fetch_profiles(self) -> list[SourceProfile]:
        """
        Fetch all profiles: {"data": {"5219…": {"name": "Profile1"}}}.
        """
        content: JsonValue = await self.request(
            method='GET',
            url=f'{self.app_url}/list',
        )
        profile_ids: list[str] = list(self._extract(content, 'data') or {})
        if not profile_ids:
            return []

        saved: JsonValue = await self.request(
            method='GET',
            url=f'{self.app_url}/proxies/list',
        )
        self.proxy_by_id = {
            proxy_id: self._parse(UndetectableProxy, item)
            for proxy_id, item in (self._extract(saved, 'data') or {}).items()
        }

        return [
            await self._fetch_profile(profile_id) for profile_id in profile_ids
        ]

    async def fetch_cookies(self, profile: SourceProfile) -> JsonValue:
        """
        Fetch the cookies of a profile.
        """
        content: JsonValue = await self.request(
            method='GET',
            url=f'{self.app_url}/profile/cookies/{profile.source_id}',
        )

        return self._extract(content, 'data', 'cookies')
