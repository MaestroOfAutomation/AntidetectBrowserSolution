from typing import ClassVar

from pydantic import JsonValue

from antidetect.moving.constants import (
    ADSPOWER_ACCESS_PATTERN,
    ADSPOWER_BUSY_PATTERN,
    HIDDEN_PROXY_TEXT,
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
    AdsPowerProfile,
    AdsPowerProxy,
    AdsPowerSavedProxy,
    SourceAccess,
    SourceKind,
    SourceProfile,
    SourceProxy,
    SourceReply,
)


class AdsPowerSource(ProfileSource):
    """
    Profiles of AdsPower from its app on this computer.
    """
    kind: ClassVar[SourceKind] = SourceKind.ADSPOWER

    def __init__(self, access: SourceAccess):
        super().__init__(access)
        self.interval_s: float = 1.05  # API: 60 requests a minute for cookies
        self.page_size: int = 100
        self.saved_proxy_by_id: dict[str, SourceProxy] = {}

    def _find_refusal(self, reply: SourceReply) -> str:
        """
        Return the words of a refusal, AdsPower sends it with HTTP 200: {"code": -1, "msg": "..."}.
        """
        content: JsonValue = reply.content
        if not isinstance(content, dict) or content.get('code') == 0:
            return ''

        return self._extract_reason(content) or f'code {content.get("code")}'

    def _is_busy(self, reply: SourceReply) -> bool:
        """
        Check if AdsPower asks to come later: 'Too many request per second, please check'.
        """
        return super()._is_busy(reply) or bool(
            ADSPOWER_BUSY_PATTERN.search(self._find_refusal(reply)),
        )

    def _check(self, reply: SourceReply):
        """
        Raise the problem of an answer that has no data.
        """
        super()._check(reply)
        reason: str = self._find_refusal(reply)
        if ADSPOWER_ACCESS_PATTERN.search(reason):
            raise SourceAccessError(self._generate_problem(TOKEN_REFUSED_TEXT))

        if reason:
            raise SourceProfileError(
                self._generate_problem(REQUEST_REFUSED_TEXT, reason),
            )

    def _parse_proxy(self, profile: AdsPowerProfile) -> SourceProxy | None:
        """
        Parse the proxy of a profile, it has an address, the number of a saved one or a seller.
        """
        proxy: AdsPowerProxy = profile.proxy
        if proxy.proxy_host:
            return SourceProxy(
                scheme=proxy.proxy_type,
                host=proxy.proxy_host,
                port=proxy.proxy_port,
                username=proxy.proxy_user,
                password=proxy.proxy_password,
                rotate_url=proxy.proxy_url,
            )

        if profile.saved_proxy_id not in ('', '0'):
            return self.saved_proxy_by_id.get(
                profile.saved_proxy_id,
                SourceProxy(problem=self._generate_problem(HIDDEN_PROXY_TEXT)),
            )

        if proxy.proxy_soft == 'no_proxy':
            return self._find_proxy_doubt(
                answer=profile,
                field_names=('fbcc_proxy_acc_id',),
            )

        if not proxy.proxy_soft:
            return self._find_proxy_doubt(
                answer=profile,
                field_names=('user_proxy_config', 'fbcc_proxy_acc_id'),
            )

        return SourceProxy(problem=self._generate_problem(OWN_PROXY_TEXT))

    def _parse_profile(self, profile: AdsPowerProfile) -> SourceProfile:
        """
        Parse a profile of the list.
        """
        is_in_group: bool = profile.group_name.lower() != 'ungrouped'

        return SourceProfile(
            source_id=profile.profile_id,
            name=profile.name or profile.number,
            folder=profile.group_name if is_in_group else '',
            notes=profile.remark,
            proxy=self._parse_proxy(profile),
            pages=(profile.platform,) if '.' in profile.platform else (),
        )

    async def _fetch_saved_proxies(self, proxy_ids: list[str]):
        """
        Fetch the saved proxies that profiles have only the numbers of.
        """
        for index in range(0, len(proxy_ids), self.page_size):
            content: JsonValue = await self.request(
                method='POST',
                url=f'{self.app_url}/api/v2/proxy-list/list',
                body={
                    'proxy_id': proxy_ids[index:index + self.page_size],
                    'page': 1,
                    'limit': self.page_size,
                },
            )
            for item in self._extract_items(content, 'data', 'list'):
                saved: AdsPowerSavedProxy = self._parse(
                    AdsPowerSavedProxy,
                    item,
                )
                self.saved_proxy_by_id[saved.proxy_id] = SourceProxy(
                    scheme=saved.kind,
                    host=saved.host,
                    port=saved.port,
                    username=saved.user,
                    password=saved.password,
                    rotate_url=saved.proxy_url,
                )

    async def fetch_profiles(self) -> list[SourceProfile]:
        """
        Fetch all profiles page by page, the answers have no total.
        """
        profile_by_id: dict[str, AdsPowerProfile] = {}
        page: int = 1
        while True:
            content: JsonValue = await self.request(
                method='POST',
                url=f'{self.app_url}/api/v2/browser-profile/list',
                body={'page': page, 'limit': self.page_size},
            )
            items: list[JsonValue] = self._extract_items(
                content,
                'data',
                'list',
            )
            known_count: int = len(profile_by_id)
            for item in items:
                profile: AdsPowerProfile = self._parse(AdsPowerProfile, item)
                profile_by_id[profile.profile_id] = profile
            if len(items) < self.page_size or len(profile_by_id) == known_count:
                break

            page += 1
        proxy_ids: list[str] = [
            profile.saved_proxy_id
            for profile in profile_by_id.values()
            if not profile.proxy.proxy_host
            and profile.saved_proxy_id not in ('', '0')
        ]
        await self._fetch_saved_proxies(list(dict.fromkeys(proxy_ids)))

        return [
            self._parse_profile(profile) for profile in profile_by_id.values()
        ]

    async def fetch_cookies(self, profile: SourceProfile) -> JsonValue:
        """
        Fetch the cookies of a profile, they are a text inside the JSON: {"cookies": "[{...}]"}.
        """
        content: JsonValue = await self.request(
            method='GET',
            url=f'{self.app_url}/api/v2/browser-profile/cookies',
            params={'profile_id': profile.source_id},
        )

        return self._extract(content, 'data', 'cookies')
