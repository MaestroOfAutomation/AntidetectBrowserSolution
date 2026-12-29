import contextlib
import html
import re
from typing import ClassVar
from urllib.parse import parse_qs, unquote, urlsplit

from pydantic import JsonValue

from antidetect.moving.constants import (
    COOKIE_PLAN_TEXT,
    DOLPHIN_COOKIES_URL,
    DOLPHIN_PAGES_URL,
    DOLPHIN_URL,
    LOCAL_PROFILE_TEXT,
    OLD_LIST_TEXT,
    PASSWORD_TEXT,
    STORE_PAGE_PATTERN,
)
from antidetect.moving.source import (
    ProfileSource,
    SourceError,
    SourcePlanError,
    SourceProfileError,
    SourceSilentError,
)
from antidetect.moving.structures import (
    DolphinProfile,
    DolphinProxy,
    NamedAnswer,
    SourceAccess,
    SourceExtension,
    SourceKind,
    SourceProfile,
    SourceProxy,
)


class DolphinSource(ProfileSource):
    """
    Profiles of Dolphin{anty} from its cloud.
    """
    kind: ClassVar[SourceKind] = SourceKind.DOLPHIN

    def __init__(self, access: SourceAccess):
        super().__init__(access)
        self.interval_s: float = 0.15  # API: 500 requests a minute
        self.folder_by_id: dict[str, str] = {}
        self.page_by_id: dict[str, str] = {}
        self.names_proxies: bool = False

    @staticmethod
    def _parse_notes(notes: JsonValue) -> str:
        """
        Parse the notes of a profile: {"content": "<p>Paid</p>"} -> 'Paid'.
        """
        content: JsonValue = (
            notes.get('content') if isinstance(notes, dict) else notes
        )
        if not isinstance(content, str):
            return ''

        text: str = re.sub(r'<br\s*/?>|</(?:p|div|li|h\d)>', '\n', content)
        text = html.unescape(re.sub(r'<[^>]+>', '', text)).replace('\xa0', ' ')

        return text.strip()

    def _parse_proxy(self, profile: DolphinProfile) -> SourceProxy | None:
        """
        Parse the proxy of a profile.
        """
        proxy: DolphinProxy | None = profile.proxy
        if not proxy or not proxy.host:
            if profile.content.get('proxyId'):
                return self._find_proxy_doubt(
                    answer=profile,
                    field_names=('proxyId',),
                )

            # The documents do not promise the field to a profile without a proxy.
            if self.names_proxies and 'proxy' not in profile.content:
                return None

            return self._find_proxy_doubt(profile)

        return SourceProxy(
            scheme=proxy.kind,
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
        profile: DolphinProfile = self._parse(DolphinProfile, content)
        cookie_problem: str = ''
        if profile.has_password:
            cookie_problem = self._generate_problem(PASSWORD_TEXT)
        elif profile.is_local:
            cookie_problem = self._generate_problem(LOCAL_PROFILE_TEXT)
        language: str = self._generate_language(profile.locale.value)

        return SourceProfile(
            source_id=profile.profile_id,
            name=profile.name,
            folder=self.folder_by_id.get(profile.folder_id, ''),
            tags=tuple(profile.tags),
            notes=self._parse_notes(profile.notes),
            proxy=self._parse_proxy(profile),
            pages=tuple(
                self.page_by_id.get(page.answer_id) or page.url or page.name
                for page in profile.pages
            ),
            extensions=tuple(
                SourceExtension(
                    extension_id=found['extension_id'],
                    title=unquote(found['name'] or '').replace('-', ' ').title(),
                )
                for extension in profile.extensions
                for found in STORE_PAGE_PATTERN.finditer(extension.url)
            ),
            platform=self._find_platform(profile.platform),
            is_phone=self._is_phone(profile.platform),
            language=language if profile.locale.mode == 'manual' else '',
            cookie_problem=cookie_problem,
        )

    async def _fetch_pages(self):
        """
        Fetch the addresses of the start pages, a profile has only their ids.
        """
        params: dict[str, str] = {'limit': '100', 'page': '1'}
        while True:
            content: JsonValue = await self.request(
                method='GET',
                url=DOLPHIN_PAGES_URL,
                params=params,
            )
            for item in self._extract_items(content, 'data'):
                page: NamedAnswer = self._parse(NamedAnswer, item)
                self.page_by_id[page.answer_id] = page.url
            if not content.get('next_page_url'):
                return

            params['page'] = str(int(params['page']) + 1)

    async def _fetch_folders(self):
        """
        Fetch the names of the folders.
        """
        content: JsonValue = await self.request(
            method='GET',
            url=f'{DOLPHIN_URL}/folders',
        )
        for item in self._extract_items(content, 'data'):
            folder: NamedAnswer = self._parse(NamedAnswer, item)
            self.folder_by_id[folder.answer_id] = folder.name

    async def fetch_profiles(self) -> list[SourceProfile]:
        """
        Fetch all profiles page by page, the next page needs the same filters and a cursor.
        """
        params: dict[str, str] = {
            'limit': '100',
            'with_proxy_credentials': 'true',
        }
        items: list[JsonValue] = []
        while True:
            try:
                content: JsonValue = await self.request(
                    method='GET',
                    url=f'{DOLPHIN_URL}/browser_profiles/list-cursor',
                    params=params,
                )

            except SourceProfileError as error:
                # 404 'Cursor pagination is not enabled for your account.'
                if 'cursor' in str(error).lower():
                    raise SourceError(OLD_LIST_TEXT) from error

                raise

            items += self._extract_items(content, 'data')
            next_url: JsonValue = content.get('next_page_url')
            cursors: list[str] = parse_qs(
                urlsplit(str(next_url or '')).query,
            ).get('cursor', [])
            if not cursors or cursors[0] == params.get('cursor'):
                break

            params['cursor'] = cursors[0]
        self.names_proxies = any(
            isinstance(item, dict) and 'proxy' in item
            for item in items
        )
        if items:
            await self._fetch_folders()
            await self._fetch_pages()

        return [self._parse_profile(item) for item in items]

    async def fetch_rest(self, profile: SourceProfile) -> SourceProfile:
        """
        Fetch a whole profile: a list has neither its extensions nor the link of its proxy.
        """
        try:
            content: JsonValue = await self.request(
                method='GET',
                url=f'{DOLPHIN_URL}/browser_profiles/{profile.source_id}',
            )

        except SourceProfileError:
            # The API answers 403 for a profile with a password, the list has the rest of it.
            return profile

        rest: SourceProfile = self._parse_profile(content.get('data', content))
        is_known: bool = bool(rest.proxy) and not rest.proxy.problem

        return rest._replace(
            proxy=rest.proxy if is_known else profile.proxy or rest.proxy,
        )

    async def fetch_cookies(self, profile: SourceProfile) -> list[JsonValue]:
        """
        Fetch the cookies that the cloud keeps for a profile.
        """
        try:
            content: JsonValue = await self.request(
                method='POST',
                url=DOLPHIN_COOKIES_URL,
                body={
                    'browserProfileId': int(profile.source_id),
                    'browserProfilePassword': None,
                },
            )

        except SourcePlanError as error:
            raise SourcePlanError(
                self._generate_problem(COOKIE_PLAN_TEXT),
            ) from error

        return self._extract_items(content, 'cookies')

    async def check_cookies(self, profile: SourceProfile):
        """
        Check that the plan gives cookies, an account without one has only the profiles.
        """
        with contextlib.suppress(SourceProfileError, SourceSilentError):
            await self.fetch_cookies(profile)
