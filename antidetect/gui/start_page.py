import asyncio
import re
from datetime import datetime
from pathlib import Path

from loguru import logger
from patchright.async_api import (
    CDPSession,
    Error as PlaywrightError,
    JSHandle,
    Page,
)
from pydantic import JsonValue

from antidetect.browser import ChromeSetup
from antidetect.constants import BROWSER_SHORT_TITLE_BY_KIND
from antidetect.cookie_files import CookieFileWriter
from antidetect.cookie_jar import SiteFilter
from antidetect.gui.constants import (
    DEAD_PROXY_TEXT,
    MEMORY_LIMIT_NOTE,
    START_CHANGE_TEXT_BY_CODE,
    START_DATA_CENTER_TEXT,
    START_FIRST_TEXT,
    START_IP_CHANGES_TEXT,
    START_NOTE_TONES,
    START_REAL_WEBRTC_TEXT,
    START_SAME_TEXT,
    START_STOPPED_TEXT,
)
from antidetect.gui.fingerprint import FingerprintSummarizer
from antidetect.gui.formatter import Formatter
from antidetect.gui.structures import (
    FingerprintSummary,
    RouteStop,
    StartColumn,
    StartFacts,
    SummaryLine,
    SummaryNote,
)
from antidetect.launcher import BrowserSession, Launcher
from antidetect.manager import ProfileManager
from antidetect.network import NetworkCatalog
from antidetect.sticky import ExitWatcher
from antidetect.store import Store
from antidetect.structures import (
    ExitState,
    GeoInfo,
    HistoryEvent,
    HistoryEventKind,
    Profile,
    Proxy,
    ProxyCheck,
    Settings,
    SiteCookie,
    StartPageKind,
    WebRtcPolicy,
)


class StartTab:
    """
    Blank first tab of a window with the page of its profile, its address stays blank.
    """

    def __init__(self, page: Page):
        self.page: Page = page
        self.script: str = Path(__file__).with_name('start_page.js').read_text(encoding='utf-8')
        self.markup: str = Path(__file__).with_name('start_page.html').read_text(encoding='utf-8')
        self.devtools: CDPSession | None = None
        self.entry_id: int | None = None
        self.view: JSHandle | None = None
        self.facts: StartFacts | None = None
        self.loaded: asyncio.Event = asyncio.Event()
        page.on('domcontentloaded', self._forget_view)

    def _forget_view(self, _: Page):
        """
        Let the page show again after a reload or the Back button.
        """
        self.view = None
        self.loaded.set()

    async def _is_first_entry(self) -> bool:
        """
        Check if the tab is at the blank page that the window opened with.
        """
        if not self.devtools:
            self.devtools = await self.page.context.new_cdp_session(self.page)
        history: dict[str, JsonValue] = await self.devtools.send('Page.getNavigationHistory')
        entries: list[dict[str, JsonValue]] = history['entries']
        if self.entry_id is None and len(entries) == 1:
            self.entry_id = entries[0]['id']
        entry: dict[str, JsonValue] = entries[history['currentIndex']]

        return entry['url'] == 'about:blank' and entry['id'] == self.entry_id

    async def show(self, facts: StartFacts):
        """
        Show the page of a profile, or what has changed on it.
        """
        if self.view and facts == self.facts:
            return

        if not self.view:
            self.view = await self.page.evaluate_handle(
                self.script,
                self.markup,
            )
        # Chrome ends a view with its document: the facts do not reach a site that opens meanwhile.
        view: JSHandle = self.view
        # A blank page that a site leaves in the tab can be read by the popups of the site.
        if not await self._is_first_entry():
            self.view = None
            return

        await view.evaluate('(view, facts) => view.show(facts)', facts)
        self.facts = facts


class StartPage:
    """
    First tab of a window that a person opens.
    """

    def __init__(self, manager: ProfileManager):
        self.manager: ProfileManager = manager
        self.store: Store = manager.store
        self.summarizer: FingerprintSummarizer = FingerprintSummarizer(manager)
        self.formatter: Formatter = Formatter()
        self.networks: NetworkCatalog = NetworkCatalog()
        self.interval_s: float = 5.0
        self.timeout_s: float = 5.0

    @staticmethod
    def _lower_first(text: str) -> str:
        """
        Return a text for the middle of a line: 'Yesterday' -> 'yesterday'.
        """
        return text[0].lower() + text[1:]

    def _find_watcher(self, session: BrowserSession) -> ExitWatcher | None:
        """
        Find the watch of the exit IP of a running browser.
        """
        return self.manager.sticky.watcher_by_id.get(session.profile.profile_id)

    def _find_geo(self, session: BrowserSession) -> GeoInfo | None:
        """
        Find the place that sites see now, None for the one of this computer.
        """
        watcher: ExitWatcher | None = self._find_watcher(session)
        if watcher:
            return watcher.geo

        return session.proxy_check.geo if session.proxy_check else None

    def _generate_exit_stop(self, session: BrowserSession) -> RouteStop:
        """
        Generate the place, the IP and the network that sites see.
        """
        geo: GeoInfo | None = self._find_geo(session)
        if not geo:
            return RouteStop(
                title='Sites see',
                value='Your own IP',
                lines=['As in your usual browser'],
            )

        lines: list[str] = [geo.ip]
        network: str = self.networks.describe(geo)
        if network:
            lines.append(network)

        is_seen: bool = session.proxy_check.is_ok

        return RouteStop(
            title='Sites see' if is_seen else 'Sites saw last',
            value=geo.city or geo.country_code,
            lines=lines,
            tone='' if is_seen else 'bad',
            country_code=geo.country_code,
        )

    def _generate_route(self, session: BrowserSession) -> list[RouteStop]:
        """
        Generate the way from this computer through the proxy to the sites.
        """
        computer: str = ChromeSetup.generate_computer_title()
        stops: list[RouteStop] = [RouteStop(title='From', value=computer)]
        proxy: Proxy | None = session.plan.proxy
        if proxy:
            check: ProxyCheck = session.proxy_check
            lines: list[str] = [proxy.scheme.upper()]
            if not check.is_ok:
                lines.append(f'Failed: {self.formatter.proxy_error(check.error)}')
            elif check.latency_ms:
                lines.append(f'{check.latency_ms} ms')
            stops.append(RouteStop(
                title='Through',
                value=self.formatter.host_port(proxy),
                lines=lines,
                tone='' if check.is_ok else 'bad',
            ))
        stops.append(self._generate_exit_stop(session))

        return stops

    def _generate_exit_notes(
        self,
        session: BrowserSession,
    ) -> list[SummaryNote]:
        """
        Generate the sentences about a dead proxy, a new exit IP and its network.
        """
        notes: list[SummaryNote] = []
        check: ProxyCheck | None = session.proxy_check
        if check and not check.is_ok:
            notes.append(SummaryNote(text=DEAD_PROXY_TEXT, tone='bad'))
        watcher: ExitWatcher | None = self._find_watcher(session)
        if watcher and watcher.pages_stopped:
            text: str = f'{watcher.report.text} {START_STOPPED_TEXT}'
            notes.append(SummaryNote(text=text, tone='bad'))
        elif watcher and watcher.report.state is ExitState.SILENT:
            notes.append(SummaryNote(text=watcher.report.text, tone='bad'))
        elif watcher and watcher.report.state is ExitState.CHANGED:
            text = ' '.join([watcher.report.text, *watcher.report.warnings])
            notes.append(SummaryNote(text=text, tone='warn'))
        policy: WebRtcPolicy = session.profile.webrtc
        if session.plan.proxy and policy is WebRtcPolicy.REAL:
            notes.append(SummaryNote(text=START_REAL_WEBRTC_TEXT, tone='bad'))
        if self.networks.is_data_center(self._find_geo(session)):
            notes.append(SummaryNote(text=START_DATA_CENTER_TEXT, tone='warn'))

        return notes

    @staticmethod
    def _generate_history_notes(
        starts: list[HistoryEvent],
        is_exit_known: bool,
    ) -> list[SummaryNote]:
        """
        Generate what sites see changed since the last start, from the starts newest first.
        """
        if len(starts) < 2:
            return [SummaryNote(text=START_FIRST_TEXT)]

        notes: list[SummaryNote] = []
        for change in starts[0].changes:
            template: str = START_CHANGE_TEXT_BY_CODE[change.code]
            notes.append(SummaryNote(
                text=template.format(before=change.before),
                tone='warn',
            ))
        if starts[0].ip_changes:
            notes.append(SummaryNote(text=START_IP_CHANGES_TEXT, tone='warn'))

        if not notes and is_exit_known:
            notes.append(SummaryNote(text=START_SAME_TEXT, tone='ok'))

        return notes

    def _generate_device_column(self, session: BrowserSession) -> StartColumn:
        """
        Generate the device with its graphics, processor and screen and the browser.
        """
        profile: Profile = session.profile
        setup: ChromeSetup = ChromeSetup(session.plan.settings)
        fingerprint: dict[str, JsonValue] = {}
        is_identity: bool = setup.is_identity_enabled(profile)
        if is_identity:
            fingerprint = setup.generate_fingerprint(session.plan)
        device_lines: list[SummaryLine] = self.summarizer.generate_device_lines(
            plan=session.plan,
            fingerprint=fingerprint,
        )
        value_by_title: dict[str, str] = {
            line.title: line.value
            for line in device_lines
        }
        browser: str = BROWSER_SHORT_TITLE_BY_KIND[profile.browser]
        lines: list[str] = [
            value_by_title['Processor'].removesuffix(MEMORY_LIMIT_NOTE),
            'screen',
            f'{browser} {session.browser_version}',
        ]
        # 'Windows · Laptop · AMD Radeon Graphics · Ryzen 7 4700U' has 'AMD Radeon(TM) Graphics'.
        graphics: str = value_by_title['Graphics']
        if re.sub(r'\((TM|R)\)', '', graphics) not in value_by_title['Device']:
            lines.insert(0, graphics)
        if is_identity:
            lines.append(f'Fingerprint number {profile.seed}')

        return StartColumn(
            title='Device',
            value=value_by_title['Device'],
            lines=lines,
        )

    def _generate_place_column(self, session: BrowserSession) -> StartColumn:
        """
        Generate the language, the time zone and what WebRTC shows.
        """
        geo: GeoInfo | None = None
        if session.proxy_check:
            geo = session.proxy_check.geo
        webrtc: SummaryLine = self.summarizer.generate_webrtc_line(
            plan=session.plan,
            geo=geo,
        )
        webrtc_text: str = self._lower_first(webrtc.value)
        if geo and webrtc.value == self._find_geo(session).ip:
            webrtc_text = 'the same IP'

        return StartColumn(
            title='Language and time',
            value='language',
            lines=[
                'languages',
                'timezone',
                f'WebRTC: {webrtc_text}',
            ],
        )

    def _generate_storage_column(
        self,
        session: BrowserSession,
        cookies: list[SiteCookie],
        starts: list[HistoryEvent],
    ) -> StartColumn:
        """
        Generate how many cookies there are and when the profile was open last.
        """
        value: str = 'No cookies yet'
        lines: list[str] = []
        if cookies:
            value = CookieFileWriter.describe_count(len(cookies))
            site_count: int = len(SiteFilter.count_by_site(cookies))
            lines.append('Of 1 site' if site_count == 1 else f'Of {site_count} sites')
        if len(starts) > 1:
            last: HistoryEvent = starts[1]
            day: str = self._lower_first(self.formatter.day(last.at))
            lines.append(f'Last start: {day}, {last.at.astimezone():%H:%M}')
        names: list[str] = starts[0].extension_names if starts else []
        if names:
            lines.append(f'Extensions: {Formatter.names(names)}')
        if session.cdp_url:
            lines.append('A script can connect to this browser')

        return StartColumn(title='Saved here', value=value, lines=lines)

    def generate_facts(
        self,
        session: BrowserSession,
        cookies: list[SiteCookie],
    ) -> StartFacts:
        """
        Generate what the page of a profile shows.
        """
        profile: Profile = self.store.profile_by_id.get(
            session.profile.profile_id,
            session.profile,
        )
        starts: list[HistoryEvent] = [
            event
            for event in self.manager.history.list_events(profile.profile_id)
            if event.event is HistoryEventKind.STARTED
        ]
        summary: FingerprintSummary = self.summarizer.summarize(session.profile)
        check: ProxyCheck | None = session.proxy_check
        notes: list[SummaryNote] = [
            *self._generate_exit_notes(session),
            *self._generate_history_notes(
                starts=starts,
                is_exit_known=not check or check.is_ok,
            ),
            *(
                SummaryNote(text=text, tone='warn')
                for text in session.warnings
            ),
            *summary.notes,
        ]
        notes.sort(key=lambda note: START_NOTE_TONES.index(note.tone))
        columns: list[StartColumn] = [
            self._generate_device_column(session),
            self._generate_place_column(session),
            self._generate_storage_column(
                session=session,
                cookies=cookies,
                starts=starts,
            ),
        ]

        return StartFacts(
            name=profile.name,
            tags=profile.tags,
            theme=self.store.settings.theme.value,
            computer_offset_min=int(
                datetime.now().astimezone().utcoffset().total_seconds() // 60,
            ),
            route=[stop._asdict() for stop in self._generate_route(session)],
            notes=[note._asdict() for note in notes],
            columns=[column._asdict() for column in columns],
        )

    async def _show(self, session: BrowserSession, tab: StartTab):
        """
        Show the page of a profile in its tab.
        """
        cookies: list[SiteCookie]
        cookies = await self.manager.cookie_jar.list_open(session)
        facts: StartFacts = self.generate_facts(
            session=session,
            cookies=cookies,
        )
        await tab.show(facts)

    async def _update_worker(self, session: BrowserSession, tab: StartTab):
        """
        Show the page of a profile and keep it up to date while its tab has no site.
        """
        with self.manager.hold_job():
            while not session.closed.is_set() and not tab.page.is_closed():
                tab.loaded.clear()
                try:
                    if tab.page.url == 'about:blank':
                        # Chrome that hangs answers no command. 'asyncio.wait_for' of Python 3.11
                        # loses a cancel that comes together with the answer.
                        async with asyncio.timeout(self.timeout_s):
                            await self._show(session=session, tab=tab)

                except (PlaywrightError, TimeoutError) as error:
                    tab.view = None
                    logger.debug('Page of a profile not updated', error=str(error))

                except Exception:
                    logger.exception('Failed to show the page of a profile')
                    return

                try:
                    async with asyncio.timeout(self.interval_s):
                        await tab.loaded.wait()

                except TimeoutError:
                    continue

    async def _open_tab(self, session: BrowserSession):
        """
        Open what the settings ask for in a window without tabs of its own.
        """
        settings: Settings = self.store.settings
        launcher: Launcher = Launcher(settings)
        if settings.start_page is StartPageKind.NEW_TAB:
            await launcher.open_new_tab(session)
            return

        is_own_page: bool = settings.start_page is StartPageKind.ADDRESSES
        if is_own_page and settings.start_urls:
            await launcher.open_pages(
                session=session,
                urls=settings.start_urls,
            )
            return

        for page in launcher.list_blank_pages(session.context)[:1]:
            tab: StartTab = StartTab(page)
            asyncio.create_task(
                self._update_worker(session=session, tab=tab),
            )

    async def _open_stop_tab(self, session: BrowserSession):
        """
        Open the page of a profile over the pages that do not load any more.
        """
        try:
            page: Page = await session.context.new_page()

        except PlaywrightError as error:
            logger.warning(
                'Tab about the new IP not opened',
                profile=session.profile.name,
                error=error.message,
            )
            return

        await self._update_worker(session=session, tab=StartTab(page))

    def show_stop(self, session: BrowserSession):
        """
        Show the person at the window why the pages do not load.
        """
        asyncio.create_task(self._open_stop_tab(session))

    async def open_first_tab(self, session: BrowserSession):
        """
        Open the first tab of a window that a person has started, saved tabs and pages stay.
        """
        has_window: bool = not session.plan.headless and not session.display
        if not has_window or session.profile.start_urls or session.list_tabs():
            return

        try:
            await self._open_tab(session)

        except PlaywrightError as error:
            logger.warning(
                'First tab not opened',
                profile=session.profile.name,
                error=error.message,
            )

        except Exception:
            logger.exception('Failed to open the first tab', profile=session.profile.name)
