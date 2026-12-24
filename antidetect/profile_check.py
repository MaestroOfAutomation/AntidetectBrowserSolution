import asyncio
import sys
import tempfile
from datetime import datetime, timedelta
from ipaddress import ip_address
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from patchright.async_api import Page
from pydantic import JsonValue

from antidetect.alike import AlikeFinder
from antidetect.browser import ChromeSetup
from antidetect.constants import (
    CHECK_COPY_PREFIX,
    CHECK_PAGE_JS,
    CHECK_PAGE_URL,
    CHECK_PROXY,
    CHECKED_KEYS,
    EXTENSION_PROXY_PERMISSION,
    EXTENSION_WEBRTC_PERMISSION,
    FINDING_ADVICE_BY_FIX,
    FINDING_TEXT_BY_CODE,
    FINDING_TITLE_BY_CODE,
    NO_DEVICE_LEFT_TEXT,
    PAGE_VALUE_TITLE_BY_NAME,
    USED_PROFILE_TEXT_BY_CODE,
    WEBRTC_OTHER_IP_TEXT,
    WEBRTC_REAL_TEXT,
)
from antidetect.extension_files import ExtensionManifest
from antidetect.geo import GeoLocator
from antidetect.launcher import BrowserSession, Launcher
from antidetect.leftovers import Leftovers, finish
from antidetect.network import NetworkCatalog
from antidetect.sticky import StickySessions
from antidetect.store import Store
from antidetect.structures import (
    AlikeProfiles,
    BrowserKind,
    FindingCode,
    FindingFix,
    GeoInfo,
    LaunchPlan,
    PageReport,
    PageValues,
    Profile,
    ProfileCheck,
    ProfileFinding,
    Proxy,
    ProxyCheck,
    SeenDevice,
    StickyLogin,
    StickyState,
    WebRtcPolicy,
    utc_now,
)


class KnownLocation(GeoLocator):
    """
    Location of a profile that is known before its copy starts.
    """

    def __init__(self, geo: GeoInfo | None):
        super().__init__()
        self.geo: GeoInfo | None = geo

    async def check_proxy(self, proxy: Proxy) -> ProxyCheck:
        """
        Return the known location without a request.
        """
        return ProxyCheck(is_ok=True, geo=self.geo)


class ProfileChecker:
    """
    Check of what a page sees of a profile on a copy of it without its data and a network.
    """

    def __init__(self, store: Store, sticky: StickySessions):
        self.store: Store = store
        self.sticky: StickySessions = sticky
        self.alike: AlikeFinder = AlikeFinder(store=store, sticky=sticky)
        self.networks: NetworkCatalog = NetworkCatalog()
        self.exit_timeout_s: float = 20.0
        self.read_timeout_s: float = 15.0

    @staticmethod
    def _generate_finding(
        code: FindingCode,
        fix: FindingFix | None,
        values: dict[str, str],
        advice: str = '',
    ) -> ProfileFinding:
        """
        Generate a finding from its texts, with an own advice when no setting repairs it.
        """
        return ProfileFinding(
            code=code,
            title=FINDING_TITLE_BY_CODE[code].format(**values),
            text=FINDING_TEXT_BY_CODE[code].format(**values),
            fix=fix,
            advice=FINDING_ADVICE_BY_FIX[fix] if fix else advice,
        )

    @staticmethod
    def _describe_neighbours(alike: AlikeProfiles) -> str:
        """
        Describe who shows the same device: 'Shop DE shows', '3 other profiles show'.
        """
        if alike.count == 1:
            return f'{alike.oldest.name} shows'

        return f'{alike.count} other profiles show'

    @staticmethod
    def _has_same_time(timezone: str, other_timezone: str) -> bool:
        """
        Check if two time zones have the same clock in winter and in summer.
        """
        if timezone == other_timezone:
            return True

        now: datetime = utc_now()
        try:
            return all(
                moment.astimezone(ZoneInfo(timezone)).utcoffset()
                == moment.astimezone(ZoneInfo(other_timezone)).utcoffset()
                for moment in (now, now + timedelta(days=182))
            )

        except (ZoneInfoNotFoundError, ValueError):
            return False

    @staticmethod
    def _extract_ips(report: PageReport) -> list[str]:
        """
        Extract the IP addresses of WebRTC from '[2001:db8::7]', '4f0c1f6e-….local'.
        """
        return [
            str(ip_address(host.strip('[]')))
            for host in report.webrtc_hosts
            if not host.endswith('.local')
        ]

    def _find_network_problems(
        self,
        profile: Profile,
        exit_check: ProxyCheck | None,
        report: PageReport,
        proxy_extensions: list[str],
        webrtc_extensions: list[str],
    ) -> list[ProfileFinding]:
        """
        Find a missing or dead proxy and the ways past it.
        """
        if not exit_check:
            return [self._generate_finding(
                code=FindingCode.NO_PROXY,
                fix=FindingFix.PROXY,
                values={},
            )]

        findings: list[ProfileFinding] = []
        if not exit_check.is_ok:
            findings.append(self._generate_finding(
                code=FindingCode.PROXY_FAILED,
                fix=FindingFix.PROXY,
                values={'error': exit_check.error[:1].upper() + exit_check.error[1:]},
            ))
        shown_ips: set[str] = set(self._extract_ips(report))
        exit_ips: set[str] = set()
        if exit_check.geo:
            exit_ips.add(str(ip_address(exit_check.geo.ip)))
        if profile.webrtc is WebRtcPolicy.REAL:
            findings.append(self._generate_finding(
                code=FindingCode.WEBRTC_LEAK,
                fix=FindingFix.WEBRTC,
                values={'reason': WEBRTC_REAL_TEXT},
            ))
        elif exit_ips and shown_ips - exit_ips:
            findings.append(self._generate_finding(
                code=FindingCode.WEBRTC_LEAK,
                fix=FindingFix.KEYS if 'webrtc_ip' in profile.fingerprint_config else None,
                values={
                    'reason': WEBRTC_OTHER_IP_TEXT.format(
                        shown_ips=', '.join(sorted(shown_ips)),
                        exit_ip=exit_check.geo.ip,
                    ),
                },
                advice='Update the browser in Settings.',
            ))
        names_by_code: dict[FindingCode, list[str]] = {
            FindingCode.EXTENSION_PROXY: proxy_extensions,
        }
        if profile.webrtc is not WebRtcPolicy.REAL:
            names_by_code[FindingCode.EXTENSION_WEBRTC] = [
                name
                for name in webrtc_extensions
                if name not in proxy_extensions
            ]
        findings += [
            self._generate_finding(
                code=code,
                fix=None,
                values={'names': ', '.join(names)},
                advice=(
                    'Uncheck it in More settings of the profile or switch the profile to ABS, '
                    'which does not let it.'
                ),
            )
            for code, names in names_by_code.items()
            if names
        ]

        return findings

    def _find_place_problems(
        self,
        profile: Profile,
        geo: GeoInfo | None,
        report: PageReport,
    ) -> list[ProfileFinding]:
        """
        Find a time zone and a country that do not fit the exit IP.
        """
        findings: list[ProfileFinding] = []
        if not geo:
            return findings

        if not self._has_same_time(
            timezone=report.page.timezone,
            other_timezone=geo.timezone,
        ):
            is_own_key: bool = 'timezone' in profile.fingerprint_config
            findings.append(self._generate_finding(
                code=FindingCode.TIMEZONE_DIFFERS,
                fix=FindingFix.KEYS if is_own_key else FindingFix.TIMEZONE,
                values={
                    'page_timezone': report.page.timezone,
                    'geo_timezone': geo.timezone,
                },
            ))
        last_geo: GeoInfo | None = (
            profile.sticky_exit.geo
            if profile.sticky_exit
            else None
        )
        is_moved: bool = bool(
            last_geo
            and self.store.has_browser_data(profile)
            and geo.is_moved_from(last_geo),
        )
        if is_moved:
            findings.append(self._generate_finding(
                code=FindingCode.COUNTRY_CHANGED,
                fix=FindingFix.PROXY,
                values={
                    'new_place': f'{geo.country_code} {geo.city or ""}'.strip(),
                    'old_place': f'{last_geo.country_code} {last_geo.city or ""}'.strip(),
                },
            ))

        return findings

    def _find_value_problems(
        self,
        plan: LaunchPlan,
        report: PageReport,
    ) -> list[ProfileFinding]:
        """
        Find the values that a page does not see as the identity of the profile gives them.
        """
        findings: list[ProfileFinding] = []
        page_values: dict[str, JsonValue] = report.page.model_dump()
        worker_values: dict[str, JsonValue] = report.worker.model_dump()
        different_names: list[str] = [
            name
            for name, value in page_values.items()
            if worker_values[name] != value
        ]
        if different_names:
            extension_names: str = ', '.join(
                ExtensionManifest.generate_name(Path(path))
                for path in plan.extension_paths
            )
            cause: str = ''
            if extension_names:
                cause = f' An unpacked extension can do that: {extension_names}.'
            findings.append(self._generate_finding(
                code=FindingCode.PAGE_DIFFERS,
                fix=FindingFix.EXTENSIONS if extension_names else None,
                values={
                    'values': ', '.join(map(PAGE_VALUE_TITLE_BY_NAME.get, different_names)),
                    'cause': cause,
                },
                advice='Update the browser in Settings.',
            ))
        setup: ChromeSetup = ChromeSetup(self.store.settings)
        if not setup.is_identity_enabled(plan.profile):
            return findings

        fingerprint: dict[str, JsonValue] = setup.generate_fingerprint(plan)
        refused_keys: list[str] = [
            key
            for key in CHECKED_KEYS
            if fingerprint.get(key) is not None
            and str(fingerprint[key]) != str(worker_values[key])
        ]
        if refused_keys:
            is_own_key: bool = bool(
                refused_keys & plan.profile.fingerprint_config.keys(),
            )
            findings.append(self._generate_finding(
                code=FindingCode.KEY_REFUSED,
                fix=FindingFix.KEYS if is_own_key else None,
                values={
                    'values': '. '.join(
                        f'{key} is {fingerprint[key]}, a page sees {worker_values[key]}'
                        for key in refused_keys
                    ),
                },
                advice='Update ABS in Settings.',
            ))

        return findings

    def _find_alike_problems(self, profile: Profile) -> list[ProfileFinding]:
        """
        Find the profiles that sites can take for this one.
        """
        alike: AlikeProfiles | None = self.alike.find_all().get(
            profile.profile_id,
        )
        if not alike:
            return []

        is_repairable: bool = (
            alike.is_exit_shared
            or (alike.is_real and alike.free_count)
        )
        if not is_repairable:
            return []

        code: FindingCode = FindingCode.SAME_DEVICE
        if alike.is_real:
            code = FindingCode.REAL_DEVICE
        fix: FindingFix = FindingFix.FINGERPRINT
        if not alike.free_count:
            fix = FindingFix.PROXY
        elif profile.browser is not BrowserKind.ABS:
            fix = FindingFix.BROWSER
        cause: str = ''
        if not alike.free_count:
            cause = f' {NO_DEVICE_LEFT_TEXT}'
        elif self.store.has_browser_data(profile):
            cause = f' {USED_PROFILE_TEXT_BY_CODE[code]}'

        return [self._generate_finding(
            code=code,
            fix=fix,
            values={
                'neighbours': self._describe_neighbours(alike),
                'computer': 'Mac' if sys.platform == 'darwin' else 'computer',
                'cause': cause,
            },
        )]

    async def _find_exit(
        self,
        profile: Profile,
        is_exit_used: bool,
    ) -> ProxyCheck | None:
        """
        Find the exit of a profile, the last known one while an open browser uses its proxy.
        """
        login: StickyLogin = self.sticky.determine_login(profile)
        last_geo: GeoInfo | None = self.sticky.determine_proxy(profile)[1]
        if login.state is StickyState.NO_PROXY:
            return None

        if is_exit_used:
            return ProxyCheck(is_ok=True, geo=last_geo)

        if login.state is StickyState.FULL:
            return ProxyCheck(
                is_ok=False,
                error=self.sticky.builder.describe(login),
            )

        try:
            async with asyncio.timeout(self.exit_timeout_s):
                exit_check: ProxyCheck = await self.sticky.locator.check_proxy(
                    login.proxy,
                )

        except TimeoutError:
            exit_check = ProxyCheck(
                is_ok=False,
                error=f'no answer in {self.exit_timeout_s:.0f} seconds',
            )
        if exit_check.is_ok:
            return exit_check

        return exit_check.model_copy(update={'geo': last_geo})

    async def _find_webrtc_ip(
        self,
        profile: Profile,
        exit_check: ProxyCheck | None,
    ) -> str | None:
        """
        Find the exit IP that a STUN server tells a page: the copy has no way to the proxy.
        """
        launcher: Launcher = Launcher(self.store.settings)
        is_answered: bool = bool(
            exit_check
            and exit_check.is_ok
            and exit_check.geo
            and launcher.setup.has_home_webrtc(profile.browser),
        )
        if not is_answered:
            return None

        is_carried: bool = await launcher.check_proxied_udp(
            profile=profile,
            proxy=self.sticky.determine_proxy(profile)[0],
            exit_ip=exit_check.geo.ip,
        )

        return exit_check.geo.ip if is_carried else None

    async def _read_page(
        self,
        session: BrowserSession,
        has_proxy: bool,
    ) -> PageReport:
        """
        Read the values that a page of a browser sees.
        """
        page: Page = session.context.pages[0]
        await page.route(
            CHECK_PAGE_URL,
            lambda route: route.fulfill(content_type='text/html'),
        )
        try:
            async with asyncio.timeout(self.read_timeout_s):
                await page.goto(CHECK_PAGE_URL)
                report: dict[str, JsonValue] = await page.evaluate(
                    CHECK_PAGE_JS,
                    has_proxy,
                    isolated_context=False,
                )

        except TimeoutError as error:
            raise TimeoutError(
                f'The browser did not read a page in {self.read_timeout_s:.0f} seconds',
            ) from error

        return PageReport.model_validate(report)

    @staticmethod
    async def _close_copy(
        launcher: Launcher,
        session: BrowserSession | None,
        copy_path: Path,
    ):
        """
        Close the browser of a copy and delete its folder.
        """
        try:
            if session:
                await launcher.close(session)

        finally:
            await asyncio.to_thread(Leftovers.delete_copy, copy_path)

    async def _open_copy(
        self,
        profile: Profile,
        geo: GeoInfo | None,
        extension_paths: list[str],
    ) -> tuple[LaunchPlan, PageReport]:
        """
        Start a copy of a profile in a new folder without a window, read a page and delete it.
        """
        launcher: Launcher = Launcher(self.store.settings)
        launcher.locator = KnownLocation(geo)
        copy: Profile = profile.model_copy(update={'cdp': False})
        copy_path: Path = Path(tempfile.mkdtemp(prefix=CHECK_COPY_PREFIX))
        session: BrowserSession | None = None
        try:
            session = await launcher.launch(
                profile=copy,
                user_data_dir=copy_path,
                proxy=CHECK_PROXY,
                last_geo=None,
                headless=True,
                cdp=False,
                extension_paths=extension_paths,
            )
            report: PageReport = await self._read_page(
                session=session,
                has_proxy=bool(profile.proxy_id),
            )

            return session.plan, report

        finally:
            await finish(
                self._close_copy(
                    launcher=launcher,
                    session=session,
                    copy_path=copy_path,
                ),
            )

    def _generate_seen(
        self,
        window_plan: LaunchPlan,
        report: PageReport,
        has_proxy: bool,
    ) -> SeenDevice:
        """
        Generate what a page saw, without the values that a window changes.
        """
        profile: Profile = window_plan.profile
        values: PageValues = report.page
        is_screen_shown: bool = bool(window_plan.screen)
        is_place_known: bool = not has_proxy or bool(window_plan.timezone)
        is_webrtc_proxied: bool = (
            has_proxy
            and profile.webrtc is not WebRtcPolicy.REAL
        )

        return SeenDevice(
            gpu_renderer=values.gpu_renderer,
            hardware_concurrency=values.hardware_concurrency,
            device_memory=values.device_memory,
            screen_width=report.screen_width if is_screen_shown else None,
            screen_height=report.screen_height if is_screen_shown else None,
            timezone=values.timezone if is_place_known else None,
            languages=values.languages if is_place_known else None,
            webrtc_ips=self._extract_ips(report) if is_webrtc_proxied else None,
        )

    async def check(self, profile: Profile, is_exit_used: bool) -> ProfileCheck:
        """
        Check what a page sees of a saved profile, its folder and its open browser stay untouched.
        """
        exit_check: ProxyCheck | None = await self._find_exit(
            profile=profile,
            is_exit_used=is_exit_used,
        )
        geo: GeoInfo | None = exit_check.geo if exit_check else None
        setup: ChromeSetup = ChromeSetup(self.store.settings)
        window_plan: LaunchPlan = setup.generate_plan(
            profile=profile,
            user_data_dir=self.store.determine_browser_path(profile),
            proxy=None,
            browser_proxy=None,
            geo=geo,
            headless=False,
            cdp=False,
            extension_paths=self.store.list_extension_paths(profile),
        )
        # An extension with the "proxy" permission takes Chrome off the proxy of the copy.
        proxy_extensions: list[str] = setup.list_extensions_with(
            plan=window_plan,
            permission=EXTENSION_PROXY_PERMISSION,
        )
        plan, report = await self._open_copy(
            profile=profile,
            geo=geo,
            extension_paths=(
                []
                if proxy_extensions
                else window_plan.extension_paths
            ),
        )
        webrtc_ip: str | None = await self._find_webrtc_ip(
            profile=profile,
            exit_check=exit_check,
        )
        if webrtc_ip:
            report.webrtc_hosts.append(webrtc_ip)
        findings: list[ProfileFinding] = [
            *self._find_network_problems(
                profile=profile,
                exit_check=exit_check,
                report=report,
                proxy_extensions=proxy_extensions,
                webrtc_extensions=setup.list_extensions_with(
                    plan=window_plan,
                    permission=EXTENSION_WEBRTC_PERMISSION,
                ),
            ),
            *self._find_place_problems(profile=profile, geo=geo, report=report),
            *self._find_value_problems(plan=plan, report=report),
            *self._find_alike_problems(profile),
        ]
        is_proxy_alive: bool = bool(exit_check and exit_check.is_ok)
        if is_proxy_alive and self.networks.is_data_center(geo):
            findings.append(self._generate_finding(
                code=FindingCode.DATA_CENTER_IP,
                fix=FindingFix.PROXY,
                values={'network': self.networks.describe(geo)},
            ))

        return ProfileCheck(
            profile_id=profile.profile_id,
            findings=findings,
            seen=self._generate_seen(
                window_plan=window_plan,
                report=report,
                has_proxy=bool(exit_check),
            ),
            geo=geo,
            is_exit_checked=bool(
                exit_check
                and exit_check.is_ok
                and not is_exit_used,
            ),
        )
