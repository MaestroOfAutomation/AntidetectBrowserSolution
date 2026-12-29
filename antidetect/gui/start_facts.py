from datetime import datetime
from itertools import takewhile

from pydantic import JsonValue

from antidetect.browser import ChromeSetup
from antidetect.constants import BROWSER_SHORT_TITLE_BY_KIND
from antidetect.cookie_jar import SiteFilter
from antidetect.gui.constants import (
    START_CHANGE_NOTE_BY_CODE,
    START_DATA_CENTER_NOTE,
    START_DEAD_NOTE,
    START_EXIT_TEXT,
    START_FIRST_TEXT,
    START_IP_CHANGES_NOTE,
    START_NOTE_TONES,
    START_OPEN_EXIT_TEXT,
    START_OWN_NOTE,
    START_READY_TEXT,
    START_READY_TITLE,
    START_RESTART_TEXT,
    START_SAME_TEXT,
    START_SILENT_NOTE,
    START_STOPPED_NOTE,
    START_VANISH_NOTE,
    START_WEBRTC_NOTE,
)
from antidetect.gui.fingerprint import FingerprintSummarizer
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import LANGUAGE, say, say_finished
from antidetect.gui.structures import (
    StartFacts,
    StartGroup,
    StartLine,
    SummaryLine,
    SummaryNote,
)
from antidetect.history import ProfileHistory
from antidetect.launcher import BrowserSession
from antidetect.manager import ProfileManager
from antidetect.network import NetworkCatalog
from antidetect.sticky import ExitWatcher
from antidetect.structures import (
    ExitState,
    GeoInfo,
    HistoryEvent,
    LaunchPlan,
    Profile,
    Proxy,
    ProxyCheck,
    ProxyEntry,
    SiteCookie,
    StickyLogin,
    StickyState,
    WebRtcPolicy,
)


class StartFactsGenerator:
    """
    Facts about a running browser for the page in its first tab.
    """

    def __init__(self, manager: ProfileManager, session: BrowserSession):
        self.manager: ProfileManager = manager
        self.session: BrowserSession = session
        self.plan: LaunchPlan = session.plan
        self.profile: Profile = session.profile
        self.summarizer: FingerprintSummarizer = FingerprintSummarizer(manager)
        self.formatter: Formatter = Formatter()
        self.networks: NetworkCatalog = NetworkCatalog()
        self.entry: ProxyEntry | None = manager.store.proxy_by_id.get(
            self.profile.proxy_id or '',
        )
        self.watcher: ExitWatcher | None = manager.sticky.watcher_by_id.get(
            self.profile.profile_id,
        )
        self.check: ProxyCheck | None = self._find_check()
        self.geo: GeoInfo | None = self.check.geo if self.check else None
        events: list[HistoryEvent] = manager.history.list_events(
            self.profile.profile_id,
        )[::-1]
        # Windows can set its clock back between two starts: '18:20', then '17:21'.
        last_events: list[HistoryEvent] = list(takewhile(
            lambda event: event.at != session.started_at,
            events,
        ))
        self.start: HistoryEvent | None = next(
            iter(events[len(last_events):]),
            None,
        )
        self.last_start: HistoryEvent | None = ProfileHistory.find_last_start(
            last_events,
        )
        last_exit: HistoryEvent | None = ProfileHistory.find_last_exit(
            last_events,
        )
        self.known_geo: GeoInfo | None = last_exit.geo if last_exit else None
        self.is_moved_open: bool = self._is_moved_open()
        if self.is_moved_open:
            self.known_geo = session.proxy_check.geo
        self.is_exit_new: bool = self._is_exit_new()
        self.is_place_new: bool = self._is_place_new()

    @property
    def is_silent(self) -> bool:
        """
        Check if the exit of an open browser does not answer any more.
        """
        return bool(
            self.watcher
            and self.watcher.report.state is ExitState.SILENT,
        )

    def _find_check(self) -> ProxyCheck | None:
        """
        Find the last check of the proxy with the exit that sites see now.
        """
        check: ProxyCheck | None = self.session.proxy_check
        if check and self.watcher:
            changes: dict[str, object] = {'geo': self.watcher.geo}
            if self.watcher.report.checked_at > check.checked_at:
                changes |= {'is_ok': True, 'error': ''}
            check = check.model_copy(update=changes)
        if not check or check.is_ok or not self.entry or not self.entry.check:
            return check

        # A person can check a dead proxy again in the app, without the session id of a profile.
        login: StickyLogin = self.manager.sticky.determine_login(self.profile)
        is_same_login: bool = (
            login.state is not StickyState.ACTIVE
            and login.proxy == self.plan.proxy
        )

        return self.entry.check if is_same_login else check

    def _is_moved_open(self) -> bool:
        """
        Check if the exit IP changed while the browser is open.
        """
        first_check: ProxyCheck | None = self.session.proxy_check
        if not first_check or not first_check.is_ok:
            return False

        return first_check.geo.ip != self.geo.ip

    def _is_exit_new(self) -> bool:
        """
        Check if sites see another exit than the one before.
        """
        if not self.check or not self.check.is_ok or not self.known_geo:
            return False

        if self.is_moved_open or self.geo.is_moved_from(self.known_geo):
            return True

        # One exit is '198.51.100.24' for ipwho.is and '2001:db8::24' for ipinfo.io.
        is_same_version: bool = (':' in self.geo.ip) == (':' in self.known_geo.ip)

        return is_same_version and self.geo.ip != self.known_geo.ip

    def _is_place_new(self) -> bool:
        """
        Check if the new exit is in another country or city.
        """
        if not self.is_exit_new:
            return False

        if self.geo.country_code != self.known_geo.country_code:
            return True

        is_known: bool = bool(self.geo.city and self.known_geo.city)

        return is_known and self.geo.city != self.known_geo.city

    def _fill_text(self, text: str, before: str | None = None) -> str:
        """
        Fill what was there before into a text, the page names the place itself.
        """
        return say(
            text,
            before=Formatter.device(before or ''),
            place='{place}',
            ip=self.known_geo.ip if self.known_geo else '',
        )

    @staticmethod
    def _say_note(note: SummaryNote) -> SummaryNote:
        """
        Return a sentence in the language of the window.
        """
        return note._replace(title=say(note.title), text=say(note.text))

    def _generate_new_exit_note(self) -> SummaryNote:
        """
        Generate the sentence about another exit than the one before.
        """
        if self.is_moved_open:
            texts: list[str] = [self._fill_text(START_OPEN_EXIT_TEXT)]
            warnings: list[str] = self.watcher.report.warnings
            if warnings:
                texts += [*map(say_finished, warnings), say(START_RESTART_TEXT)]

            return SummaryNote(
                title=say('The IP changed while the browser is open'),
                text=Formatter.sentences(texts),
                tone='warn',
            )

        title: str = say('New IP')
        if self.geo.country_code != self.known_geo.country_code:
            title = say('Another country')
        elif self.is_place_new:
            title = say('New IP and city')

        return SummaryNote(
            title=title,
            text=self._fill_text(START_EXIT_TEXT),
            tone='warn',
        )

    def _generate_exit_notes(self) -> list[SummaryNote]:
        """
        Generate the sentences about a dead proxy, a new exit IP and its network.
        """
        notes: list[SummaryNote] = []
        if self.check and not self.check.is_ok:
            notes.append(self._say_note(START_DEAD_NOTE))
        elif self.watcher and self.watcher.pages_stopped:
            notes.append(self._say_note(START_STOPPED_NOTE))
        elif self.is_silent:
            notes.append(self._say_note(START_SILENT_NOTE))
        elif self.start and self.start.ip_changes:
            notes.append(self._say_note(START_IP_CHANGES_NOTE))
        elif self.is_exit_new:
            notes.append(self._generate_new_exit_note())
        if self.plan.proxy and self.profile.webrtc is WebRtcPolicy.REAL:
            notes.append(self._say_note(START_WEBRTC_NOTE))
        if self.networks.is_data_center(self.geo):
            notes.append(self._say_note(START_DATA_CENTER_NOTE))

        return notes

    def _generate_change_notes(self) -> list[SummaryNote]:
        """
        Generate what else sites see changed since the last start.
        """
        notes: list[SummaryNote] = []
        for change in self.start.changes if self.start else []:
            note: SummaryNote | None = START_CHANGE_NOTE_BY_CODE.get(
                change.code,
            )
            if not note:
                continue

            text: str = self._fill_text(text=note.text, before=change.before)
            notes.append(note._replace(title=say(note.title), text=text))

        return notes

    def _generate_ready_note(self) -> SummaryNote:
        """
        Generate the sentence that nothing is wrong.
        """
        if not self.plan.proxy:
            return self._say_note(START_OWN_NOTE)

        texts: list[str] = [say(START_READY_TEXT)]
        if not self.last_start:
            texts.append(say(START_FIRST_TEXT))
        elif self.known_geo and self.known_geo.ip == self.geo.ip:
            texts.append(say(START_SAME_TEXT))

        return SummaryNote(
            title=say(START_READY_TITLE),
            text=Formatter.sentences(texts),
            tone='ok',
        )

    def _list_notes(self) -> list[SummaryNote]:
        """
        Return the sentences at the top of the page, the worst one first.
        """
        notes: list[SummaryNote] = [
            *self._generate_exit_notes(),
            *self._generate_change_notes(),
            *(
                SummaryNote(text=say_finished(Formatter.hide_command(text)), tone='warn')
                for text in self.session.warnings
            ),
            *self.summarizer.generate_place_notes(
                plan=self.plan,
                geo=self.geo,
            ),
            *self.summarizer.generate_device_notes(self.profile),
        ]
        if all(note.tone == 'hint' for note in notes):
            notes.insert(0, self._generate_ready_note())
        notes.sort(key=lambda note: START_NOTE_TONES.index(note.tone))
        saved_profile: Profile | None = self.manager.store.profile_by_id.get(
            self.profile.profile_id,
        )
        if saved_profile and saved_profile.throwaway:
            notes.insert(0, self._say_note(START_VANISH_NOTE))

        return notes

    def _generate_exit_lines(self) -> list[StartLine]:
        """
        Generate the exit IP and its network.
        """
        if not self.geo:
            return [
                StartLine(
                    title=say('IP address'),
                    value=say('Your real IP'),
                    hint=say('The app does not look it up'),
                ),
            ]

        lines: list[StartLine] = [
            StartLine(
                title=say('IP address'),
                value=self.geo.ip,
                look='address',
                mark=say('New') if self.is_exit_new else '',
            ),
        ]
        if self.geo.network:
            is_data_center: bool = self.networks.is_data_center(self.geo)
            lines.append(StartLine(
                title=say('Internet provider'),
                value=self.geo.network,
                mark=say('Data center') if is_data_center else '',
            ))

        return lines

    def _generate_place(self) -> StartGroup:
        """
        Generate the place, the network, the time and the language that sites see.
        """
        own_timezone: str | None = self.profile.timezone
        is_foreign: bool = bool(
            self.geo
            and own_timezone
            and own_timezone != self.geo.timezone,
        )
        place: StartGroup = StartGroup(
            title=say('Place'),
            value=say('Your real place'),
            mark=say('New') if self.is_place_new else '',
            lines=[
                *self._generate_exit_lines(),
                StartLine(title=say('Local time'), read='time'),
                StartLine(
                    title=say('Time zone'),
                    read='timezone',
                    look='code',
                    mark=say('Does not fit') if is_foreign else '',
                ),
                StartLine(title=say('Language'), read='language'),
            ],
        )
        if not self.geo:
            return place

        place |= StartGroup(
            city=self.geo.city,
            country_code=self.geo.country_code,
        )
        if not self.check.is_ok:
            seen_at: str = self.formatter.at(self.geo.checked_at)
            place |= StartGroup(
                title=say('Last known place, {seen_at}', seen_at=seen_at),
                is_old=True,
            )

        return place

    @staticmethod
    def _generate_device_name(title: str) -> str:
        """
        Generate a short name: 'Windows · Laptop · Core i7-13650HX' -> 'Windows laptop'.
        """
        parts: list[str] = title.split(' · ')
        if parts[1:2] == ['Desktop']:
            return say('{system} desktop', system=parts[0])

        if parts[1:2] == ['Laptop']:
            return say('{system} laptop', system=parts[0])

        # 'macOS · Mac mini · M4 · 16 GB · 2560 × 1440 display' on Windows.
        models: list[str] = [part for part in parts if part != 'macOS']

        return Formatter.join(map(say_finished, models[:2]))

    def _generate_device(self) -> StartGroup:
        """
        Generate the device that sites see with its graphics, processor and screen.
        """
        setup: ChromeSetup = ChromeSetup(self.plan.settings)
        fingerprint: dict[str, JsonValue] = {}
        if setup.is_identity_enabled(self.profile):
            fingerprint = setup.generate_fingerprint(self.plan)
        lines: list[SummaryLine] = self.summarizer.generate_device_lines(
            plan=self.plan,
            fingerprint=fingerprint,
        )
        value_by_title: dict[str, str] = {
            line.title: line.value
            for line in lines
        }
        cores, memory_gb = self.summarizer.determine_hardware(fingerprint)

        return StartGroup(
            title=say('Device'),
            value=self._generate_device_name(
                setup.generate_device_title(self.profile),
            ),
            lines=[
                StartLine(
                    title=say('Graphics'),
                    value=value_by_title[say('Graphics')],
                ),
                StartLine(
                    title=say('Processor'),
                    value=say('{count} cores', count=cores),
                ),
                StartLine(
                    title=say('Memory'),
                    value=say('{memory_gb} GB', memory_gb=memory_gb),
                ),
                StartLine(title=say('Screen'), read='screen'),
                StartLine(title=say('Browser'), read='browser'),
            ],
        )

    def _generate_more_lines(self) -> list[StartLine]:
        """
        Generate the values that few people look for.
        """
        first_check: ProxyCheck | None = self.session.proxy_check
        webrtc_geo: GeoInfo | None = first_check.geo if first_check else None
        # A STUN server behind a proxy with UDP answers with the exit of the moment.
        if self.plan.proxied_udp:
            webrtc_geo = self.geo
        webrtc: SummaryLine = self.summarizer.generate_webrtc_line(
            plan=self.plan,
            geo=webrtc_geo,
        )
        is_same_ip: bool = bool(self.geo and webrtc.value == self.geo.ip)
        lines: list[StartLine] = [
            StartLine(title=say('User agent'), read='user_agent', look='code'),
            StartLine(title=say('All languages'), read='languages', look='code'),
            StartLine(
                title='WebRTC',
                value=say('Shows the same IP') if is_same_ip else webrtc.value,
                hint=say('Sites use it for video calls'),
            ),
        ]
        # Chrome takes the position of a new exit, abs keeps the one of the start.
        if self.plan.geolocation and not self.is_moved_open:
            latitude, longitude = self.plan.geolocation
            lines.append(StartLine(
                title=say('Position'),
                value=f'{latitude:.2f}, {longitude:.2f}',
                look='code',
                hint=say('Only for a site that you allow to see your location'),
            ))
        if self.geo and self.geo.asn:
            lines.append(StartLine(
                title=say('IP network'),
                value=self.networks.describe(self.geo),
            ))

        return lines

    def _generate_proxy_line(self) -> StartLine:
        """
        Generate the name and the address of the proxy and if it works.
        """
        proxy: Proxy | None = self.plan.proxy
        if not proxy:
            return StartLine(title=say('Proxy'), value=say('None'))

        address: str = self.formatter.host_port(proxy)
        scheme: str = proxy.scheme.upper()
        line: StartLine = StartLine(
            title=say('Proxy'),
            value=address,
            hint=scheme,
            state=say('Works'),
            tone='ok',
        )
        if self.entry and self.entry.label:
            line |= StartLine(
                value=self.entry.label,
                hint=f'{address}, {scheme}',
            )
        if not self.check.is_ok:
            reason: str = self.formatter.proxy_error(self.check.error)
            checked_at: datetime = self.check.checked_at.astimezone()
            line |= StartLine(
                state=say(
                    'Failed at {checked_at}: {reason}',
                    checked_at=f'{checked_at:%H:%M}',
                    reason=reason,
                ),
                tone='bad',
            )
        elif self.is_silent:
            line |= StartLine(state=say('Does not answer'), tone='bad')
        elif self.check.latency_ms:
            line['state'] = say(
                'Works, answers in {latency_ms} ms',
                latency_ms=self.check.latency_ms,
            )

        return line

    def _generate_own_lines(self, cookies: list[SiteCookie]) -> list[StartLine]:
        """
        Generate the proxy, what is saved in the profile and what its browser runs with.
        """
        lines: list[StartLine] = [self._generate_proxy_line()]
        if self.entry and self.manager.sticky.takes_session(self.entry):
            is_kept: bool = self.profile.sticky_session
            lines.append(
                StartLine(
                    title=say('Keep one IP'),
                    value=say('state|On') if is_kept else say('state|Off'),
                    hint=''
                    if is_kept
                    else say('The proxy provider decides when the IP changes'),
                ),
            )
        saved: str = say('Nothing yet')
        if cookies:
            site_count: int = len(SiteFilter.count_by_site(cookies))
            saved = say(
                '{cookies} from {sites}',
                cookies=say('{count} cookies', count=len(cookies)),
                sites=say('cookies from|{count} sites', count=site_count),
            )
        last_start: str = say('This is the first one')
        if self.last_start:
            started_at: datetime = self.last_start.at.astimezone()
            last_start = f'{self.formatter.day(started_at)}, {started_at:%H:%M}'
        lines += [
            StartLine(title=say('Saved'), value=saved),
            StartLine(title=say('Last start'), value=last_start),
        ]
        names: list[str] = self.start.extension_names if self.start else []
        if names:
            lines.append(StartLine(
                title=say('Extensions'),
                value=self.formatter.names(names),
            ))
        if self.session.cdp_url:
            lines.append(StartLine(
                title=say('Scripts'),
                value=say('A script can connect to this browser'),
            ))
        browser: str = BROWSER_SHORT_TITLE_BY_KIND[self.profile.browser]
        lines.append(StartLine(
            title=say('Runs in'),
            value=f'{browser} {self.session.browser_version}',
        ))

        return lines

    def generate(self, cookies: list[SiteCookie]) -> StartFacts:
        """
        Generate what the page of a profile shows.
        """
        profile: Profile = self.manager.store.profile_by_id.get(
            self.profile.profile_id,
            self.profile,
        )
        is_dead: bool = bool(self.check and not self.check.is_ok)
        known_geo: GeoInfo | None = self.known_geo

        return StartFacts(
            name=profile.name,
            tags=profile.tags,
            notes=profile.notes,
            theme=self.manager.store.settings.theme.value,
            language=LANGUAGE.catalog.code,
            computer_offset_min=int(
                datetime.now().astimezone().utcoffset().total_seconds() // 60,
            ),
            alerts=[note._asdict() for note in self._list_notes()],
            known_city=known_geo.city if known_geo else None,
            known_country_code=known_geo.country_code if known_geo else None,
            seen_title=say('What sites saw last') if is_dead else say('What sites see'),
            groups=[self._generate_place(), self._generate_device()],
            more_lines=self._generate_more_lines(),
            own_lines=self._generate_own_lines(cookies),
            has_links=not is_dead,
        )
