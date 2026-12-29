import asyncio
import json
import sys
from collections.abc import AsyncIterator
from urllib.parse import urlencode

from loguru import logger
from pydantic import JsonValue

from antidetect import __version__
from antidetect.browser import ChromeSetup
from antidetect.constants import (
    COOKIE_DATE_KEYS,
    FINGERPRINT_PLATFORM_BY_SYSTEM,
    IMPORT_COOKIES_TEXT,
    IMPORT_HOST_PATTERN,
    IMPORT_PAGES_TEXT,
)
from antidetect.cookie_files import CookieFileParser, CookieFormatError
from antidetect.extensions import ExtensionCatalog
from antidetect.gui.constants import REPOSITORY_URL
from antidetect.manager import ProfileManager
from antidetect.moving.adspower import AdsPowerSource
from antidetect.moving.constants import (
    ANSWER_ERRORS,
    HIDDEN_PROXY_TEXT,
    MOVED_TEXT,
    OWN_IP_TEXT,
    PHONE_TEXT,
    PROXY_TYPE_TEXT,
    REPORT_BODY,
    REPORT_HEAD,
    UNKNOWN_ANSWER_TEXT,
)
from antidetect.moving.dolphin import DolphinSource
from antidetect.moving.gologin import GoLoginSource
from antidetect.moving.morelogin import MoreLoginSource
from antidetect.moving.multilogin import MultiloginSource
from antidetect.moving.octo import OctoSource
from antidetect.moving.source import (
    ProfileSource,
    SourceError,
    SourceFieldError,
    SourceProfileError,
    SourceSilentError,
    SourceStoppedError,
)
from antidetect.moving.structures import (
    SourceExtension,
    SourceKind,
    SourceProfile,
    SourceProxy,
)
from antidetect.moving.undetectable import UndetectableSource
from antidetect.moving.vision import VisionSource
from antidetect.profile_list import ProfileImporter
from antidetect.proxy import ProxyFormatError
from antidetect.store import Store
from antidetect.structures import (
    AddedProfile,
    BrowserKind,
    Extension,
    FingerprintPlatform,
    LeftOutProfile,
    ListedProfile,
    ParsedCookies,
    ProfileFields,
    ProfileList,
    Proxy,
)

SOURCE_BY_KIND: dict[SourceKind, type[ProfileSource]] = {
    source.kind: source
    for source in (
        DolphinSource,
        AdsPowerSource,
        OctoSource,
        GoLoginSource,
        MultiloginSource,
        MoreLoginSource,
        VisionSource,
        UndetectableSource,
    )
}


class ProfileMover:
    """
    Move of the profiles of another antidetect browser into the app.
    """

    def __init__(self, manager: ProfileManager, source: ProfileSource):
        self.max_name_length: int = 200
        self.max_shown_length: int = 80
        self.source: ProfileSource = source
        self.store: Store = manager.store
        self.importer: ProfileImporter = ProfileImporter(manager)
        self.cookies: CookieFileParser = CookieFileParser()
        self.catalog: ExtensionCatalog = ExtensionCatalog(self.store)
        self.installed: list[Extension] = []
        self.takes_cookies: bool = True
        self.takes_platform: bool = False
        self.profile_by_line: dict[int, SourceProfile] = {}
        self.left_out: list[LeftOutProfile] = []
        self.failure: SourceError | None = None
        self.missing_by_line: dict[int, list[SourceExtension]] = {}
        self.missing_extensions: dict[SourceExtension, list[str]] = {}
        self.missing_fields: set[str] = set()
        self.has_cookie_problem: bool = False

    @property
    def report_url(self) -> str:
        """
        Return the link of an issue about an unknown answer, '' while every answer is clear.
        """
        if not self.missing_fields:
            return ''

        title: str = self.source.title
        fields: list[str] = sorted(self.missing_fields)
        issue: dict[str, str] = {
            'title': REPORT_HEAD.format(title=title, field=fields[0]),
            'body': REPORT_BODY.format(
                version=__version__,
                title=title,
                fields=', '.join(fields),
            ),
        }

        return f'{REPOSITORY_URL}/issues/new?{urlencode(issue)}'

    def _parse_proxy(self, proxy: SourceProxy | None) -> tuple[str, str]:
        """
        Parse the proxy of a profile into the text for the profile and the text for a person.
        """
        if not proxy:
            return '', ''

        if proxy.is_pending:
            return '', proxy.scheme

        if proxy.problem:
            raise ProxyFormatError(proxy.problem)

        if not proxy.host:
            raise ProxyFormatError(
                HIDDEN_PROXY_TEXT.format(title=self.source.title),
            )

        if proxy.scheme in ('ssh', 'socks4'):
            raise ProxyFormatError(
                PROXY_TYPE_TEXT.format(scheme=proxy.scheme.upper()),
            )

        parsed: Proxy = self.store.parser.parse_settings({
            'server': f'{proxy.scheme}://{proxy.host}:{proxy.port}',
            'username': proxy.username,
            'password': proxy.password,
        })
        has_link: bool = proxy.rotate_url.startswith(('http://', 'https://'))
        address: str = (
            f'{parsed.url} {proxy.rotate_url}' if has_link else parsed.url
        )

        return address, parsed.masked

    @staticmethod
    def _parse_pages(pages: tuple[str, ...]) -> tuple[list[str], list[str]]:
        """
        Parse start pages into addresses and into texts that are none.
        """
        addresses: list[str] = []
        wrong_pages: list[str] = []
        for page in filter(None, map(str.strip, pages)):
            if not IMPORT_HOST_PATTERN.fullmatch(page):
                wrong_pages.append(page)
                continue

            addresses.append(page if '://' in page else f'https://{page}')

        return addresses, wrong_pages

    def _find_extension(self, wanted: SourceExtension) -> Extension | None:
        """
        Return the extension of the app with the id or the title of a wanted one.
        """
        for extension in self.installed:
            is_same_id: bool = (
                wanted.extension_id == extension.extension_id != ''
            )
            is_same_title: bool = (
                wanted.title.casefold() == extension.title.casefold()
            )
            if is_same_id or (wanted.title and is_same_title):
                return extension

        return None

    def _choose_extensions(self, profile: SourceProfile) -> list[str] | None:
        """
        Return the names of the extensions for a profile, None for the shared ones alone.
        """
        found: list[Extension | None] = list(
            map(self._find_extension, profile.extensions),
        )
        own_names: list[str] = [
            extension.name
            for extension in found
            if extension and not extension.is_shared
        ]
        if not own_names:
            return None

        shared_names: list[str] = [
            extension.name
            for extension in self.installed
            if extension.is_shared
        ]

        return [*shared_names, *own_names]

    def _determine_platform(
        self,
        profile: SourceProfile,
    ) -> FingerprintPlatform | None:
        """
        Return the system of a profile for abs, None for the one of the computer.
        """
        own_platform: FingerprintPlatform | None = (
            FINGERPRINT_PLATFORM_BY_SYSTEM.get(sys.platform)
        )
        if not self.takes_platform or profile.platform is own_platform:
            return None

        return profile.platform

    def _generate_listed(
        self,
        line: int,
        profile: SourceProfile,
    ) -> ListedProfile:
        """
        Generate the profile of the app from the one of another browser.
        """
        warnings: list[str] = []
        proxy_text: str = ''
        shown_proxy: str = ''
        needs_proxy: bool = False
        try:
            proxy_text, shown_proxy = self._parse_proxy(profile.proxy)

        except ProxyFormatError as error:
            needs_proxy = True
            warnings += [str(error), OWN_IP_TEXT]

        pages, wrong_pages = self._parse_pages(profile.pages)
        if wrong_pages:
            shown_pages: str = ', '.join(wrong_pages)[:self.max_shown_length]
            warnings.append(IMPORT_PAGES_TEXT.format(pages=shown_pages))
        if profile.is_phone:
            warnings.append(PHONE_TEXT)
        if self.takes_cookies and profile.cookie_problem:
            warnings.append(
                IMPORT_COOKIES_TEXT.format(reason=profile.cookie_problem),
            )

        return ListedProfile(
            line=line,
            name=' '.join(profile.name.split())[:self.max_name_length],
            fields=ProfileFields(
                proxy=proxy_text or None,
                os=self._determine_platform(profile),
                language=profile.language or None,
                start_urls=pages,
                tags=[profile.folder, *profile.tags],
                notes=profile.notes,
                extension_names=self._choose_extensions(profile),
            ),
            proxy=shown_proxy,
            cookies=None,
            warnings=warnings,
            moved_from=f'{self.source.kind}:{profile.source_id}',
            needs_proxy=needs_proxy,
        )

    def _get_name_by_origin(self) -> dict[str, str]:
        """
        Return the names of the profiles that came from other browsers.
        """
        return {
            profile.moved_from: profile.name
            for profile in self.store.profile_by_id.values()
            if profile.moved_from
        }

    def plan(self) -> ProfileList:
        """
        Give each found profile a free name, leave out those that are here already.
        """
        name_by_origin: dict[str, str] = self._get_name_by_origin()
        listed_profiles: list[ListedProfile] = []
        left_out: list[LeftOutProfile] = []
        for line, profile in self.profile_by_line.items():
            listed: ListedProfile = self._generate_listed(
                line=line,
                profile=profile,
            )
            if listed.moved_from not in name_by_origin:
                listed_profiles.append(listed)
                continue

            left_out.append(
                LeftOutProfile(
                    line=line,
                    name=listed.name,
                    reason=MOVED_TEXT.format(
                        name=name_by_origin[listed.moved_from],
                    ),
                ),
            )

        return self.importer.plan(
            profile_list=ProfileList(
                profiles=listed_profiles,
                left_out=left_out,
                unknown_columns=[],
            ),
            renames_taken=True,
        )

    def choose(
        self,
        plan: ProfileList,
        source_ids: list[str] | None,
        takes_without_proxy: bool,
    ) -> ProfileList:
        """
        Keep the profiles with the given ids, leave out those that would show the own IP.
        """
        chosen: ProfileList = plan
        if source_ids is not None:
            lines: set[int] = {
                line
                for line, profile in self.profile_by_line.items()
                if profile.source_id in source_ids
            }
            chosen = plan._replace(
                profiles=[
                    listed
                    for listed in plan.profiles
                    if listed.line in lines
                ],
                left_out=[
                    left_out
                    for left_out in plan.left_out
                    if left_out.line in lines
                ],
            )
        if takes_without_proxy:
            return chosen

        unsafe_profiles: list[LeftOutProfile] = [
            LeftOutProfile(
                line=listed.line,
                name=listed.name,
                reason=f'{listed.warnings[0]}. {OWN_IP_TEXT}',
            )
            for listed in chosen.profiles
            if listed.needs_proxy
        ]

        return chosen._replace(
            profiles=[
                listed
                for listed in chosen.profiles
                if not listed.needs_proxy
            ],
            left_out=sorted([*chosen.left_out, *unsafe_profiles]),
        )

    async def _check_cookies(self, profiles: list[SourceProfile]):
        """
        Raise when the browser gives no cookies now, the profiles can come without them.
        """
        asked_profile: SourceProfile | None = next(
            (profile for profile in profiles if not profile.cookie_problem),
            None,
        )
        if not self.takes_cookies or not asked_profile:
            return

        try:
            await self.source.check_cookies(asked_profile)

        except SourceError:
            self.has_cookie_problem = True
            raise

    async def find_profiles(self) -> ProfileList:
        """
        Fetch the profiles of the other browser and plan them, nothing is saved.
        """
        try:
            async with self.source:
                profiles: list[SourceProfile] = (
                    await self.source.fetch_profiles()
                )
                await self._check_cookies(profiles)

        except SourceFieldError as error:
            self.missing_fields.add(error.missing_field)
            raise

        except ANSWER_ERRORS as error:
            raise SourceError(
                UNKNOWN_ANSWER_TEXT.format(title=self.source.title),
            ) from error

        self.profile_by_line = dict(enumerate(profiles, start=1))
        self.missing_fields.update(
            profile.proxy.missing_field
            for profile in profiles
            if profile.proxy and profile.proxy.missing_field
        )
        self.installed = await asyncio.to_thread(self.catalog.list_extensions)
        setup: ChromeSetup = ChromeSetup(self.store.settings)
        self.takes_platform = (
            setup.determine_default_browser() is BrowserKind.ABS
        )

        return self.plan()

    @staticmethod
    def _generate_cookie(item: JsonValue) -> JsonValue:
        """
        Return a cookie as extensions write it, Dolphin has milliseconds and others 'samesite'.
        """
        if not isinstance(item, dict):
            return item

        cookie: dict[str, JsonValue] = {'sameSite': item.get('samesite')} | item
        for key in COOKIE_DATE_KEYS:
            date: JsonValue = cookie.get(key)
            # Dolphin writes 1717788735000, its API has milliseconds.
            if isinstance(date, int | float) and date > 100_000_000_000:
                cookie[key] = date / 1000

        return cookie

    def _parse_cookies(self, content: JsonValue) -> ParsedCookies | None:
        """
        Parse the cookies of a profile, raise when it has some and none can be saved.
        """
        if isinstance(content, str):
            try:
                content = json.loads(content or '[]')

            except ValueError:
                return self.cookies.parse_text(content)

        if not content:
            return None

        if not isinstance(content, list):
            raise CookieFormatError('There are no cookies in this answer.')

        parsed: ParsedCookies = self.cookies.parse_items(
            [self._generate_cookie(item) for item in content],
        )
        if not parsed.cookies and parsed.skipped:
            raise CookieFormatError(
                f'The first one: {parsed.skipped[0].reason}',
            )

        return parsed

    def _leave_out(self, listed: ListedProfile, reason: str):
        """
        Remember a chosen profile that stays in the other browser.
        """
        self.left_out.append(
            LeftOutProfile(
                line=listed.line,
                name=listed.name,
                reason=reason,
            ),
        )

    async def _fetch_whole(self, listed: ListedProfile) -> ListedProfile:
        """
        Fetch what the list does not have, raise when the profile would lose its proxy by surprise.
        """
        known: SourceProfile = self.profile_by_line[listed.line]
        profile: SourceProfile = await self.source.fetch_rest(known)
        is_lost: bool = bool(known.proxy) and not profile.proxy
        is_pending: bool = bool(profile.proxy) and profile.proxy.is_pending
        if is_pending or (is_lost and not listed.needs_proxy):
            raise SourceProfileError(
                HIDDEN_PROXY_TEXT.format(title=self.source.title),
            )

        whole: ListedProfile = self._generate_listed(
            line=listed.line,
            profile=profile,
        )
        if whole.needs_proxy and not listed.needs_proxy:
            if profile.proxy.missing_field:
                self.missing_fields.add(profile.proxy.missing_field)
            raise SourceProfileError(whole.warnings[0])

        self.missing_by_line[listed.line] = [
            extension
            for extension in profile.extensions
            if not self._find_extension(extension)
        ]
        whole = whole._replace(
            name=listed.name,
            needs_proxy=listed.needs_proxy or whole.needs_proxy,
        )
        if not self.takes_cookies or profile.cookie_problem:
            return whole

        try:
            cookies: ParsedCookies | None = self._parse_cookies(
                await self.source.fetch_cookies(profile),
            )

        except (SourceProfileError, CookieFormatError) as error:
            logger.info('Profile moves without cookies', profile=listed.name)
            warning: str = IMPORT_COOKIES_TEXT.format(reason=error)

            return whole._replace(warnings=[*whole.warnings, warning])

        return whole._replace(cookies=cookies)

    async def _prepare(self, listed: ListedProfile) -> ListedProfile | None:
        """
        Fetch the whole of a chosen profile, None for one that does not come.
        """
        try:
            return await self._fetch_whole(listed)

        except (SourceProfileError, SourceSilentError) as error:
            self._leave_out(listed=listed, reason=str(error))

        except SourceFieldError as error:
            self.missing_fields.add(error.missing_field)
            self._leave_out(listed=listed, reason=str(error))

        except SourceStoppedError:
            pass

        except SourceError as error:
            self.failure = error

        except ANSWER_ERRORS:
            self._leave_out(
                listed=listed,
                reason=UNKNOWN_ANSWER_TEXT.format(title=self.source.title),
            )

        return None

    def _drop_moved(self, profiles: list[ListedProfile]) -> list[ListedProfile]:
        """
        Drop profiles that another move has added since the list was shown.
        """
        name_by_origin: dict[str, str] = self._get_name_by_origin()
        new_profiles: list[ListedProfile] = []
        for listed in profiles:
            if listed.moved_from not in name_by_origin:
                new_profiles.append(listed)
                continue

            name: str = name_by_origin[listed.moved_from]
            self._leave_out(listed=listed, reason=MOVED_TEXT.format(name=name))

        return new_profiles

    def _remember_extensions(self, added_profiles: list[AddedProfile]):
        """
        Remember which new profiles had each extension that the app does not have.
        """
        for added in added_profiles:
            for extension in self.missing_by_line[added.line]:
                self.missing_extensions.setdefault(extension, []).append(
                    added.profile_id,
                )

    async def _add(
        self,
        profiles: list[ListedProfile],
    ) -> list[AddedProfile]:
        """
        Add a group, another move of the same moment has given its profiles and names already.
        """
        async with self.importer.manager.move_lock:
            plan: ProfileList = self.importer.plan(
                profile_list=ProfileList(
                    profiles=self._drop_moved(profiles),
                    left_out=[],
                    unknown_columns=[],
                ),
                renames_taken=True,
            )
            added_profiles: list[AddedProfile] = [
                added
                async for group in self.importer.add(plan.profiles)
                for added in group
            ]
        self._remember_extensions(added_profiles)

        return added_profiles

    async def move(
        self,
        profiles: list[ListedProfile],
    ) -> AsyncIterator[list[AddedProfile]]:
        """
        Add chosen profiles in groups, 'left_out' gets those that the other browser did not give.
        """
        self.failure = None
        self.left_out = []
        count: int = self.importer.parallel_count
        async with self.source:
            for index in range(0, len(profiles), count):
                prepared: list[ListedProfile | None] = await asyncio.gather(
                    *map(self._prepare, profiles[index:index + count]),
                )
                added_profiles: list[AddedProfile] = await self._add(
                    list(filter(None, prepared)),
                )
                if added_profiles:
                    yield added_profiles
                if self.failure:
                    raise self.failure

                if self.source.stopped.is_set():
                    return
