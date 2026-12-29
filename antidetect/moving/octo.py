import contextlib
import re
from typing import ClassVar

import aiohttp
from pydantic import JsonValue

from antidetect.moving.constants import (
    OCTO_URL,
    OPEN_PROFILE_TEXT,
    OWN_PROXY_TEXT,
    PASSWORD_TEXT,
    SIGNED_OUT_TEXT,
    SILENT_TEXT,
)
from antidetect.moving.source import (
    ProfileSource,
    SourceAccessError,
    SourceProfileError,
    SourceSilentError,
)
from antidetect.moving.structures import (
    OctoEntry,
    OctoProfile,
    OctoProxy,
    OctoStart,
    SourceAccess,
    SourceExtension,
    SourceKind,
    SourceProfile,
    SourceProxy,
    SourceReply,
)


class OctoSource(ProfileSource):
    """
    Profiles of Octo Browser from its cloud, their cookies from browsers that its app opens.
    """
    kind: ClassVar[SourceKind] = SourceKind.OCTO

    def __init__(self, access: SourceAccess):
        super().__init__(access)
        self.interval_s: float = 1.25  # API: 50 requests a minute of a team
        self.timeout_s: float = 150.0
        self.page_size: int = 100
        self.name_by_id: dict[str, str] = {}
        self.extension_by_id: dict[str, str] = {}

    def _generate_headers(self) -> dict[str, str]:
        """
        Generate the header that carries the token.
        """
        return {'X-Octo-Api-Token': self.token}

    def _check(self, reply: SourceReply):
        """
        Raise the problem of an answer that has no data.
        """
        if reply.status == 401 and reply.is_app:
            raise SourceAccessError(self._generate_problem(SIGNED_OUT_TEXT))

        super()._check(reply)

    def _parse_proxy(self, profile: OctoProfile) -> SourceProxy | None:
        """
        Parse the proxy of a profile, a VPN of Octo works only there.
        """
        proxy: OctoProxy | None = profile.proxy
        if not proxy or not proxy.kind:
            return self._find_proxy_doubt(profile)

        if proxy.kind == 'vpn':
            return SourceProxy(problem=self._generate_problem(OWN_PROXY_TEXT))

        return SourceProxy(
            scheme='socks5' if proxy.kind == 'socks' else proxy.kind,
            host=proxy.host,
            port=proxy.port,
            username=proxy.login,
            password=proxy.password,
            rotate_url=proxy.rotate_url,
        )

    def _parse_profile(self, content: JsonValue) -> SourceProfile:
        """
        Parse a profile of the list or a whole one.
        """
        profile: OctoProfile = self._parse(OctoProfile, content)
        languages: list[str] = profile.fingerprint.languages.titles
        # '[ru-RU] Russian (Russia)'
        found: re.Match[str] | None = (
            re.match(r'\[([\w-]+)]', languages[0]) if languages else None
        )

        return SourceProfile(
            source_id=profile.profile_id,
            name=profile.name,
            folder=self._generate_folder(
                folder=profile.folder_id,
                name_by_id=self.name_by_id,
            ),
            tags=tuple(
                self._generate_folder(folder=tag, name_by_id=self.name_by_id)
                for tag in profile.tags
            ),
            # A token without the right to edit profiles gets '**'.
            notes='' if profile.notes == '**' else profile.notes,
            proxy=self._parse_proxy(profile),
            pages=tuple(profile.pages),
            extensions=tuple(
                SourceExtension(title=self.extension_by_id[extension_id])
                for extension_id in profile.extensions
                if extension_id in self.extension_by_id
            ),
            platform=self._find_platform(profile.fingerprint.system),
            is_phone=self._is_phone(profile.fingerprint.system),
            language=self._generate_language(found[1]) if found else '',
            cookie_problem=(
                self._generate_problem(PASSWORD_TEXT)
                if profile.has_password
                else ''
            ),
        )

    async def _fetch_names(
        self,
        path: str,
        params: dict[str, str],
    ) -> dict[str, str]:
        """
        Fetch the names of folders or extensions, a token without the right to see them gets none.
        """
        try:
            content: JsonValue = await self.request(
                method='GET',
                url=f'{OCTO_URL}/{path}',
                params=params,
            )

        except SourceProfileError:
            return {}

        entries: list[OctoEntry] = [
            self._parse(OctoEntry, item)
            for item in self._extract_items(content, 'data')
        ]

        return {entry.entry_id: entry.name for entry in entries}

    async def fetch_profiles(self) -> list[SourceProfile]:
        """
        Fetch all profiles, a page has only the ids without the names of fields.
        """
        items: list[JsonValue] = []
        page: int = 0
        while True:
            content: JsonValue = await self.request(
                method='GET',
                url=f'{OCTO_URL}/profiles',
                params={
                    'page': str(page),
                    'page_len': str(self.page_size),
                    'fields': 'title,description,proxy,start_pages,tags,folder,has_user_password',
                    'ordering': 'created',
                },
            )
            page_items: list[JsonValue] = self._extract_items(content, 'data')
            items += page_items
            if len(page_items) < self.page_size:
                break

            page += 1
        if items:
            self.name_by_id = await self._fetch_names(path='folders', params={})
            self.extension_by_id = await self._fetch_names(
                path='teams/extensions',
                params={'start': '0', 'limit': '100'},
            )

        return [self._parse_profile(item) for item in items]

    async def fetch_rest(self, profile: SourceProfile) -> SourceProfile:
        """
        Fetch a whole profile, a list has neither its system nor its extensions.
        """
        content: JsonValue = await self.request(
            method='GET',
            url=f'{OCTO_URL}/profiles/{profile.source_id}',
        )
        rest: SourceProfile = self._parse_profile(
            self._extract(content, 'data'),
        )

        return rest._replace(cookie_problem=profile.cookie_problem)

    async def check_cookies(self, profile: SourceProfile):
        """
        Check that the app of Octo is open, only it gives cookies.
        """
        await self.request(
            method='GET',
            url=f'{self.app_url}/api/profiles/active',
        )

    async def _close_profile(self, profile_id: str):
        """
        Close the browser that gave the cookies, a stop of the move does not keep it open.
        """
        with contextlib.suppress(aiohttp.ClientError, TimeoutError):
            async with self.session.post(
                f'{self.app_url}/api/profiles/stop',
                json={'uuid': profile_id},
            ):
                pass

    async def _read_cookies(self, debug_url: str) -> list[JsonValue]:
        """
        Read the cookies of an open browser over its devtools protocol.
        """
        try:
            async with self.session.ws_connect(
                debug_url,
                max_msg_size=0,
            ) as socket:
                await socket.send_json(
                    {'id': 1, 'method': 'Storage.getCookies'},
                )
                while True:
                    answer: JsonValue = await socket.receive_json(timeout=30.0)
                    if answer.get('id') == 1:
                        return self._extract_items(answer, 'result', 'cookies')

        except (
            aiohttp.ClientError,
            TimeoutError,
            TypeError,
            ValueError,
        ) as error:
            raise SourceSilentError(
                self._generate_problem(SILENT_TEXT),
            ) from error

    async def fetch_cookies(self, profile: SourceProfile) -> list[JsonValue]:
        """
        Fetch the cookies of a profile from a browser that Octo opens and closes for that.
        """
        active: JsonValue = await self.request(
            method='GET',
            url=f'{self.app_url}/api/profiles/active',
        )
        for item in self._extract_items(active):
            if self._parse(OctoStart, item).profile_id == profile.source_id:
                raise SourceSilentError(
                    self._generate_problem(OPEN_PROFILE_TEXT),
                )

        content: JsonValue = await self.request(
            method='POST',
            url=f'{self.app_url}/api/profiles/start',
            body={
                'uuid': profile.source_id,
                'headless': True,
                'debug_port': True,
                'timeout': 120,
            },
        )
        start: OctoStart = self._parse(OctoStart, content)
        try:
            return await self._read_cookies(start.debug_url)

        finally:
            await self._close_profile(profile.source_id)
