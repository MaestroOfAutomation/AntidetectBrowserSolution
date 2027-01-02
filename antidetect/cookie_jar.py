import asyncio
import json
import shutil
import sqlite3
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, closing
from functools import partial
from pathlib import Path
from time import time

from loguru import logger
from patchright.async_api import (
    CDPSession,
    Error as PlaywrightError,
    Page,
)
from pydantic import JsonValue

from antidetect.browser import ChromeProcess
from antidetect.constants import (
    BOUND_LOGIN_FILES,
    BROWSER_SHORT_TITLE_BY_KIND,
    CHROME_EPOCH_OFFSET_US,
    COOKIE_ACCESS_QUERY,
    COOKIE_COUNT_QUERY,
    COOKIE_DOMAINS_QUERY,
    COOKIE_FILES,
    COOKIE_SITES_QUERY,
    COOKIES_BUSY_TEXT,
    COOKIES_COPY_DIR,
    COOKIES_REFUSED_ERROR,
    DAMAGED_COOKIES_TEXT,
    GOOGLE_LOGIN_QUERY,
    LOST_COOKIE_REASON,
    NETWORK_FOLDER_MARK,
    OPEN_ELSEWHERE_TEXT,
    REFUSED_COOKIE_REASON,
    UNREADABLE_COOKIES_TEXT,
    UNREADABLE_IMPORT_TEXT,
)
from antidetect.copy_browser import CopyBrowser
from antidetect.launcher import BrowserSession
from antidetect.leftovers import Leftovers, finish
from antidetect.store import Store
from antidetect.structures import (
    CookieCount,
    ParsedCookies,
    Profile,
    ProfileCookies,
    SavedCookies,
    SiteCookie,
    SkippedCookie,
)


class CookiesLockedError(RuntimeError):
    """
    Another program works with the cookies of a profile.
    """


class UnreadableCookiesError(RuntimeError):
    """
    Cookies of a profile that its browser cannot read.
    """


class SiteFilter:
    """
    Choice of the cookies that some sites get.
    """

    def __init__(self, sites: set[str]):
        self.sites: set[str] = sites
        self.parents: set[str] = {
            parent
            for site in sites
            for parent in self.list_parents(site)
        }

    @staticmethod
    def list_parents(host: str) -> list[str]:
        """
        Return a host and the domains above it: 'www.shop.example' -> [..., 'shop.example', ...].
        """
        labels: list[str] = host.split('.')

        return [
            '.'.join(labels[index:])
            for index in range(len(labels))
        ]

    @classmethod
    def count_by_site(cls, cookies: list[SiteCookie]) -> Counter[str]:
        """
        Count cookies by the highest domain that has some: 'pay.shop.example' -> 'shop.example'.
        """
        hosts: set[str] = {cookie.host for cookie in cookies}

        return Counter(
            next(
                parent
                for parent in reversed(cls.list_parents(cookie.host))
                if parent in hosts
            )
            for cookie in cookies
        )

    def _is_inside(self, host: str) -> bool:
        """
        Check if a host is one of the sites or a subdomain of it.
        """
        return not self.sites.isdisjoint(self.list_parents(host))

    def _is_chosen(self, cookie: SiteCookie) -> bool:
        """
        Check if the sites or their subdomains get a cookie, a partitioned one also inside them.
        """
        partition_host: str = (cookie.partition_site or '').partition('://')[2]

        return (
            self._is_inside(cookie.host)
            or (cookie.domain.startswith('.') and cookie.host in self.parents)
            or partition_host in self.parents
        )

    def list_cookies(self, cookies: list[SiteCookie]) -> list[SiteCookie]:
        """
        Return the cookies that the sites get.
        """
        return [cookie for cookie in cookies if self._is_chosen(cookie)]

    def narrow(self, read_cookies: ProfileCookies) -> ProfileCookies:
        """
        Return what the sites get of the cookies and the bound logins of a profile.
        """
        return read_cookies._replace(
            cookies=self.list_cookies(read_cookies.cookies),
            bound_sites=[
                site
                for site in read_cookies.bound_sites
                if site in self.parents or self._is_inside(site)
            ],
        )


class CookieJar:
    """
    Cookies of a profile that its own browser reads and writes.
    """

    def __init__(self, store: Store):
        self.store: Store = store
        self.copy_browser: CopyBrowser = CopyBrowser(store)
        self.leftovers: Leftovers = Leftovers(store)
        self.copy_slots: asyncio.Semaphore = asyncio.Semaphore(3)
        self.bound_wait_s: float = 2.0
        self.lock_wait_s: float = 1.0
        self.copy_min_age_s: float = 10.0

    @staticmethod
    def _determine_now_us() -> int:
        """
        Return the time as Chrome writes it into its files.
        """
        return int(time() * 1_000_000) + CHROME_EPOCH_OFFSET_US

    @staticmethod
    def _find_file(browser_path: Path) -> Path | None:
        """
        Find the file with the cookies that Chrome takes in a browser folder.
        """
        names: tuple[str, ...] = COOKIE_FILES
        if not (browser_path / NETWORK_FOLDER_MARK).exists():
            names = COOKIE_FILES[::-1]
        for name in names:
            path: Path = browser_path / name
            if path.exists():
                return path

        return None

    def is_signed_in(self, profile: Profile) -> bool:
        """
        Check if a closed profile has a login of Google.
        """
        path: Path | None = self._find_file(
            self.store.determine_browser_path(profile),
        )
        if not path:
            return False

        # Chrome encrypts the value of a cookie, its name and its site stay readable.
        try:
            with closing(
                sqlite3.connect(f'{path.as_uri()}?mode=ro', uri=True),
            ) as connection:
                return bool(
                    connection.execute(GOOGLE_LOGIN_QUERY).fetchone(),
                )

        except sqlite3.Error as error:
            logger.debug(
                'Login of Google not looked up',
                profile=profile.name,
                error=str(error),
            )
            return False

    def count_cookies(self, profile: Profile) -> CookieCount | None:
        """
        Count the cookies of a closed profile with their sites, None when nobody can read them now.
        """
        path: Path | None = self._find_file(
            self.store.determine_browser_path(profile),
        )
        if not path:
            return CookieCount(cookies=0, sites=0)

        try:
            with closing(
                sqlite3.connect(
                    f'{path.as_uri()}?mode=ro',
                    uri=True,
                    timeout=0.1,
                ),
            ) as connection:
                [row] = connection.execute(COOKIE_SITES_QUERY)

                return CookieCount(*row)

        except sqlite3.Error as error:
            logger.debug(
                'Cookies not counted',
                profile=profile.name,
                error=str(error),
            )
            return None

    @staticmethod
    def _has_bound_logins(browser_path: Path) -> bool:
        """
        Check if the browser of a folder keeps logins that sites tie to it.
        """
        return any((browser_path / name).exists() for name in BOUND_LOGIN_FILES)

    @staticmethod
    def _parse_cookie(raw_cookie: dict[str, JsonValue]) -> SiteCookie:
        """
        Parse {"name": "sid", "domain": ".shop.example", "expires": -1, "httpOnly": true, ...}.
        """
        partition: dict[str, JsonValue] = raw_cookie.get('partitionKey', {})

        return SiteCookie(
            name=raw_cookie['name'],
            value=raw_cookie['value'],
            domain=raw_cookie['domain'],
            path=raw_cookie['path'],
            expires=raw_cookie['expires'],
            is_http_only=raw_cookie['httpOnly'],
            is_secure=raw_cookie['secure'],
            same_site=raw_cookie.get('sameSite'),
            partition_site=partition.get('topLevelSite'),
            has_cross_site_ancestor=partition.get('hasCrossSiteAncestor', False),
        )

    @staticmethod
    def _generate_parameters(cookie: SiteCookie) -> dict[str, JsonValue]:
        """
        Generate the fields of a cookie for 'Storage.setCookies'.
        """
        parameters: dict[str, JsonValue] = {
            'name': cookie.name,
            'value': cookie.value,
            'domain': cookie.domain,
            'path': cookie.path,
            'httpOnly': cookie.is_http_only,
            'secure': cookie.is_secure,
        }
        if cookie.expires > 0:
            parameters['expires'] = cookie.expires
        if cookie.same_site:
            parameters['sameSite'] = cookie.same_site
        if cookie.partition_site:
            parameters['partitionKey'] = {
                'topLevelSite': cookie.partition_site,
                'hasCrossSiteAncestor': cookie.has_cross_site_ancestor,
            }

        return parameters

    @staticmethod
    @asynccontextmanager
    async def _open_devtools(
        session: BrowserSession,
    ) -> AsyncIterator[CDPSession]:
        """
        Open DevTools of a whole browser, no page notices them.
        """
        devtools: CDPSession = (
            await session.context.browser.new_browser_cdp_session()
        )
        try:
            yield devtools

        finally:
            await devtools.detach()

    async def _request_cookies(self, devtools: CDPSession) -> list[SiteCookie]:
        """
        Return the cookies of a running browser.
        """
        answer: dict[str, JsonValue] = await devtools.send('Storage.getCookies')

        return [
            self._parse_cookie(raw_cookie)
            for raw_cookie in answer['cookies']
            # <iframe credentialless> has cookies that no other frame gets, without the partition
            # that says so: {"name": "sid", "partitionKeyOpaque": false, ...}.
            if 'partitionKeyOpaque' not in raw_cookie
        ]

    async def list_open(self, session: BrowserSession) -> list[SiteCookie]:
        """
        Return the cookies of a running browser without a look into its pages.
        """
        async with self._open_devtools(session) as devtools:
            return await self._request_cookies(devtools)

    async def _request_bound_sites(self, session: BrowserSession) -> list[str]:
        """
        Return the sites that tie a login to the browser: ['bank.example'].
        """
        pages: list[Page] = session.context.pages
        if not pages:
            return []

        answer: asyncio.Future[list[dict[str, JsonValue]]] = (
            asyncio.get_running_loop().create_future()
        )
        devtools: CDPSession = await session.context.new_cdp_session(pages[0])
        devtools.on(
            'Network.deviceBoundSessionsAdded',
            lambda event: answer.done() or answer.set_result(event['sessions']),
        )
        try:
            async with asyncio.timeout(self.bound_wait_s):
                await devtools.send(
                    'Network.enableDeviceBoundSessions',
                    {'enable': True},
                )
                bound_sessions: list[dict[str, JsonValue]] = await answer

        except (TimeoutError, PlaywrightError) as error:
            # abs without "bound_keys" does not answer, a browser without such logins knows no
            # 'Network.enableDeviceBoundSessions'.
            logger.debug('Bound logins not read', error=str(error))
            return []

        finally:
            await devtools.detach()

        # {"key": {"site": "https://bank.example", "id": "a1"}, "expiryDate": 1832499608.9, ...}
        sites: set[str] = {
            bound_session['key']['site'].partition('://')[2]
            for bound_session in bound_sessions
        }

        return sorted(sites)

    async def _read_browser(
        self,
        session: BrowserSession,
        has_bound_logins: bool,
    ) -> ProfileCookies:
        """
        Read the cookies of a running browser with the sites that tie a login to it.
        """
        cookies: list[SiteCookie] = await self.list_open(session)
        bound_sites: list[str] = []
        if has_bound_logins:
            bound_sites = await self._request_bound_sites(session)

        return ProfileCookies(cookies=cookies, bound_sites=bound_sites)

    async def _take_cookies(
        self,
        devtools: CDPSession,
        cookies: list[SiteCookie],
    ) -> bool:
        """
        Give cookies to a running browser, False when it refuses one of them and takes none.
        """
        raw_cookies: list[dict[str, JsonValue]] = [
            self._generate_parameters(cookie)
            for cookie in cookies
        ]
        try:
            await devtools.send('Storage.setCookies', {'cookies': raw_cookies})

        except PlaywrightError as error:
            # Chrome does not say which one: 'Storage.setCookies: Invalid cookie fields'.
            if COOKIES_REFUSED_ERROR not in str(error):
                raise

            return False

        return True

    async def _set_cookies(
        self,
        devtools: CDPSession,
        cookies: list[SiteCookie],
        old_cookies: list[SiteCookie],
    ) -> list[SiteCookie]:
        """
        Replace old cookies of a running browser by new ones and return those that it refuses.
        """
        # Chrome deletes the cookie that it has for one with {"expires": 1}.
        deletions: list[SiteCookie] = [
            cookie._replace(expires=1.0)
            for cookie in old_cookies
        ]
        if await self._take_cookies(devtools, cookies=[*deletions, *cookies]):
            return []

        refused_cookies: list[SiteCookie] = []
        taken_cookies: list[SiteCookie] = []
        for cookie in cookies:
            if await self._take_cookies(devtools, cookies=[cookie]):
                taken_cookies.append(cookie)
            else:
                refused_cookies.append(cookie)
        if taken_cookies:
            for deletion in deletions:
                await self._take_cookies(devtools, cookies=[deletion])
            await self._take_cookies(devtools, cookies=taken_cookies)

        return refused_cookies

    def _list_domains(self, profile: Profile, copy_path: Path) -> list[str]:
        """
        Return the domain of each cookie in a copy that the browser has to read.
        """
        path: Path | None = self._find_file(copy_path)
        # An import that was cut off leaves 'Default/Cookies' with 0 bytes.
        if not path or not path.stat().st_size:
            return []

        try:
            with closing(sqlite3.connect(path)) as connection:
                rows: list[tuple[str]] = connection.execute(
                    COOKIE_DOMAINS_QUERY,
                    (self._determine_now_us(),),
                ).fetchall()

        except sqlite3.DatabaseError as error:
            # Chrome empties a damaged file and makes the table 'cookies' at its next start.
            if error.sqlite_errorcode == sqlite3.SQLITE_ERROR:
                return []

            raise UnreadableCookiesError(
                DAMAGED_COOKIES_TEXT.format(profile=profile.name),
            ) from error

        return [domain for (domain,) in rows]

    @staticmethod
    def describe_unreadable(profile: Profile, count: int) -> str:
        """
        Return why the browser of a profile does not read some of its cookies.
        """
        return UNREADABLE_COOKIES_TEXT.format(
            browser=BROWSER_SHORT_TITLE_BY_KIND[profile.browser],
            count=count,
            profile=profile.name,
        )

    @staticmethod
    def _count_unreadable(domains: list[str], cookies: list[SiteCookie]) -> int:
        """
        Count the cookies of the domains that the browser returned nothing of.
        """
        # For one value that it cannot decrypt Chrome deletes every cookie of the site. A row that
        # breaks its rules, '__Host-id' with the path '/shop', goes alone.
        read_domains: set[str] = {cookie.domain for cookie in cookies}

        return sum(domain not in read_domains for domain in domains)

    def _copy_files(self, profile: Profile, copy_path: Path):
        """
        Copy the cookies, the bound logins and the key of a profile.
        """
        browser_path: Path = self.store.determine_browser_path(profile)
        for name in (
            'Local State',
            NETWORK_FOLDER_MARK,
            *COOKIE_FILES,
            *BOUND_LOGIN_FILES,
        ):
            for path in browser_path.glob(f'{name}*'):
                target_path: Path = copy_path / path.relative_to(browser_path)
                target_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, target_path)

    @asynccontextmanager
    async def _open_copy(self, profile: Profile) -> AsyncIterator[Path]:
        """
        Copy the files with the cookies of a profile, delete the copy at the end.
        """
        profile_path: Path = self.store.determine_profile_path(profile)
        copy_path: Path = profile_path / COOKIES_COPY_DIR
        async with self.copy_slots:
            await asyncio.to_thread(
                self.leftovers.delete_cookies_copy,
                profile=profile,
                min_age_s=self.copy_min_age_s,
            )
            try:
                copy_path.mkdir(mode=0o700)

            except FileExistsError as error:
                raise CookiesLockedError(
                    COOKIES_BUSY_TEXT.format(profile=profile.name),
                ) from error

            try:
                await finish(
                    asyncio.to_thread(
                        self._copy_files,
                        profile=profile,
                        copy_path=copy_path,
                    ),
                )
                yield copy_path

            finally:
                await finish(
                    asyncio.to_thread(Leftovers.delete_copy, copy_path),
                )

    @staticmethod
    def _check_copy(
        source: sqlite3.Connection,
        since_us: int,
        cookie_count: int,
    ):
        """
        Raise when the browser of a copy has closed before it wrote the cookies of a file.
        """
        (written_count,) = source.execute(
            COOKIE_COUNT_QUERY,
            (since_us,),
        ).fetchone()
        if written_count < cookie_count:
            raise OSError(
                'The browser closed before it wrote the cookies. Try again.',
            )

    @staticmethod
    def _read_state(browser_path: Path) -> dict[str, JsonValue]:
        """
        Read 'Local State' of a browser folder, a broken one is empty as for Chrome.
        """
        try:
            state: JsonValue = json.loads(
                (browser_path / 'Local State').read_text(encoding='utf-8'),
            )

        except (FileNotFoundError, ValueError):
            return {}

        return state if isinstance(state, dict) else {}

    def _put_key(self, browser_path: Path, copy_path: Path):
        """
        Put the key that Chrome on Windows made for the cookies of a copy into a browser folder.
        """
        # {"os_crypt": {"audit_enabled": true, "encrypted_key": "RFBBUEkBAAAA..."}, ...}
        keys: JsonValue = self._read_state(copy_path).get('os_crypt')
        state: dict[str, JsonValue] = self._read_state(browser_path)
        if not keys or 'encrypted_key' not in keys or keys == state.get('os_crypt'):
            return

        Store.write_atomic(
            path=browser_path / 'Local State',
            text=json.dumps({**state, 'os_crypt': keys}),
        )

    @staticmethod
    def _read_files(browser_path: Path) -> dict[str, bytes]:
        """
        Read the files with the cookies of a browser folder, 'Default/Cookies-journal' too.
        """
        return {
            path.relative_to(browser_path).as_posix(): path.read_bytes()
            for name in COOKIE_FILES
            for path in browser_path.glob(f'{name}*')
        }

    @staticmethod
    def _raise_if_locked(
        profile: Profile,
        status: int,
        _remaining: int,
        _total: int,
    ):
        """
        Raise when another program holds the file that backup() writes to.
        """
        # Workaround: backup() waits for a locked file without an end.
        if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise CookiesLockedError(
                OPEN_ELSEWHERE_TEXT.format(profile=profile.name),
            )

    def _raise_if_changed(
        self,
        profile: Profile,
        copied_files: dict[str, bytes],
    ):
        """
        Raise when another program has opened a profile while its copy was in use.
        """
        browser_path: Path = self.store.determine_browser_path(profile)
        if ChromeProcess(browser_path).is_running():
            raise CookiesLockedError(
                OPEN_ELSEWHERE_TEXT.format(profile=profile.name),
            )

        if self._read_files(browser_path) != copied_files:
            # A script has opened the profile, logged in to a site and closed it meanwhile.
            raise CookiesLockedError(
                COOKIES_BUSY_TEXT.format(profile=profile.name),
            )

    def _put_back(
        self,
        profile: Profile,
        copy_path: Path,
        copied_files: dict[str, bytes],
        since_us: int,
        cookie_count: int,
    ):
        """
        Write the cookies of a copy into the folder of a closed profile.
        """
        browser_path: Path = self.store.determine_browser_path(profile)
        copied_path: Path = (
            self._find_file(copy_path)
            or copy_path / COOKIE_FILES[-1]
        )
        path: Path = (
            self._find_file(browser_path)
            or browser_path / copied_path.relative_to(copy_path)
        )
        try:
            # Workaround: connect() makes an empty file in place of a deleted copy, and backup()
            # empties the profile with it. One connection counts the cookies and gives them.
            with closing(sqlite3.connect(copied_path)) as source:
                self._check_copy(
                    source=source,
                    since_us=since_us,
                    cookie_count=cookie_count,
                )
                self._raise_if_changed(
                    profile=profile,
                    copied_files=copied_files,
                )
                self._put_key(browser_path=browser_path, copy_path=copy_path)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch(mode=0o600)
                with closing(
                    sqlite3.connect(path, timeout=self.lock_wait_s),
                ) as target:
                    source.backup(
                        target,
                        progress=partial(self._raise_if_locked, profile),
                    )
                    with target:
                        target.execute(COOKIE_ACCESS_QUERY)

        except sqlite3.OperationalError as error:
            # Chrome on Windows opens the file so that nobody else can.
            if error.sqlite_errorcode == sqlite3.SQLITE_CANTOPEN:
                raise CookiesLockedError(
                    OPEN_ELSEWHERE_TEXT.format(profile=profile.name),
                ) from error

            raise OSError(
                f'The cookies were not saved: {error}',
            ) from error

    @staticmethod
    def _generate_saved(
        parsed: ParsedCookies,
        refused_cookies: list[SiteCookie],
        kept_cookies: list[SiteCookie],
    ) -> SavedCookies:
        """
        Compare the cookies of a file with those that the browser has after the import.
        """
        kept_marks: set[tuple] = {cookie.mark for cookie in kept_cookies}
        lost: list[SkippedCookie] = [
            SkippedCookie(
                item=parsed.item_by_key[cookie.key],
                name=cookie.name[:80],
                domain=cookie.domain,
                reason=(
                    REFUSED_COOKIE_REASON
                    if cookie in refused_cookies
                    else LOST_COOKIE_REASON
                ),
            )
            for cookie in parsed.cookies
            if cookie.mark not in kept_marks
        ]

        return SavedCookies(
            saved=len(parsed.cookies) - len(lost),
            skipped=sorted(
                [*parsed.skipped, *lost],
                key=lambda skipped: skipped.item,
            ),
        )

    async def _save_in_browser(
        self,
        devtools: CDPSession,
        parsed: ParsedCookies,
        replace: bool,
    ) -> SavedCookies:
        """
        Give the cookies of a file to a running browser.
        """
        old_cookies: list[SiteCookie] = []
        if replace:
            site_filter: SiteFilter = SiteFilter({
                cookie.host
                for cookie in parsed.cookies
            })
            old_cookies = site_filter.list_cookies(
                await self._request_cookies(devtools),
            )
        refused_cookies: list[SiteCookie] = await self._set_cookies(
            devtools=devtools,
            cookies=parsed.cookies,
            old_cookies=old_cookies,
        )

        return self._generate_saved(
            parsed=parsed,
            refused_cookies=refused_cookies,
            kept_cookies=await self._request_cookies(devtools),
        )

    async def _save_closed(
        self,
        profile: Profile,
        parsed: ParsedCookies,
        replace: bool,
    ) -> SavedCookies:
        """
        Save cookies in a copy of the files of a closed profile and put them back.
        """
        async with self._open_copy(profile) as copy_path:
            copied_files: dict[str, bytes] = await asyncio.to_thread(
                self._read_files,
                copy_path,
            )
            domains: list[str] = await asyncio.to_thread(
                self._list_domains,
                profile=profile,
                copy_path=copy_path,
            )
            since_us: int = self._determine_now_us()
            async with (
                self.copy_browser.open_copy(
                    profile=profile,
                    copy_path=copy_path,
                ) as session,
                self._open_devtools(session) as devtools,
            ):
                unreadable_count: int = self._count_unreadable(
                    domains=domains,
                    cookies=await self._request_cookies(devtools),
                )
                if unreadable_count:
                    problem: str = self.describe_unreadable(
                        profile=profile,
                        count=unreadable_count,
                    )
                    raise UnreadableCookiesError(
                        f'{problem} {UNREADABLE_IMPORT_TEXT}',
                    )

                saved: SavedCookies = await self._save_in_browser(
                    devtools=devtools,
                    parsed=parsed,
                    replace=replace,
                )
                cookies: list[SiteCookie] = await self._request_cookies(
                    devtools,
                )
            if saved.saved:
                await finish(
                    asyncio.to_thread(
                        self._put_back,
                        profile=profile,
                        copy_path=copy_path,
                        copied_files=copied_files,
                        since_us=since_us,
                        cookie_count=sum(
                            cookie.key in parsed.item_by_key
                            for cookie in cookies
                        ),
                    ),
                )

        return saved

    async def read(
        self,
        profile: Profile,
        session: BrowserSession | None,
    ) -> ProfileCookies:
        """
        Read the cookies of a profile, those of a closed one from a copy of its files.
        """
        has_bound_logins: bool = self._has_bound_logins(
            self.store.determine_browser_path(profile),
        )
        if session:
            return await self._read_browser(
                session=session,
                has_bound_logins=has_bound_logins,
            )

        async with self._open_copy(profile) as copy_path:
            domains: list[str] = await asyncio.to_thread(
                self._list_domains,
                profile=profile,
                copy_path=copy_path,
            )
            if not domains and not has_bound_logins:
                return ProfileCookies(cookies=[], bound_sites=[])

            async with self.copy_browser.open_copy(
                profile=profile,
                copy_path=copy_path,
            ) as copy_session:
                read_cookies: ProfileCookies = await self._read_browser(
                    session=copy_session,
                    has_bound_logins=has_bound_logins,
                )

        return read_cookies._replace(
            unreadable_count=self._count_unreadable(
                domains=domains,
                cookies=read_cookies.cookies,
            ),
        )

    async def save(
        self,
        profile: Profile,
        session: BrowserSession | None,
        parsed: ParsedCookies,
        replace: bool,
    ) -> SavedCookies:
        """
        Save the cookies of a file in a profile, `replace` deletes the old ones of their sites.
        """
        if not session:
            return await self._save_closed(
                profile=profile,
                parsed=parsed,
                replace=replace,
            )

        async with self._open_devtools(session) as devtools:
            return await self._save_in_browser(
                devtools=devtools,
                parsed=parsed,
                replace=replace,
            )
