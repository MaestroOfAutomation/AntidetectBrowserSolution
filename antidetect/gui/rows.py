from datetime import UTC, datetime

from antidetect.ai.pause_book import SourcePause
from antidetect.ai.structures import AiRun, RunStatus
from antidetect.browser import ChromeSetup
from antidetect.constants import (
    BROWSER_CRASHED_TEXT,
    BROWSER_SHORT_TITLE_BY_KIND,
    LOGIN_NEEDED_TEXT,
    OWN_EXIT_KINDS,
    WRONG_LOGIN_TEXT,
)
from antidetect.gui.constants import (
    AI_ASKS_TEXT,
    AI_WORKS_TEXT,
    CRASHED_THROWAWAY_NOTE,
    DEAD_PROXY_TEXT,
    NEXT_IP_TEXT,
    RENEWING_IP_TEXT,
    THROWAWAY_NOTE,
    TUNNEL_NEEDED_TEXT,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.profile_states import ProfileStates
from antidetect.gui.session_text import SessionText
from antidetect.gui.state import GuiState
from antidetect.gui.structures import ChildCounts, ExitNotice
from antidetect.gui.tunnel_setup import TunnelSetup
from antidetect.gui.warm_up_words import WarmUpWords
from antidetect.launcher import BrowserSession
from antidetect.profile_color import ProfileColors
from antidetect.proxy_family import ProxyFamilies
from antidetect.sticky import StickySessions
from antidetect.store import Store
from antidetect.structures import (
    AlikeProfiles,
    BrowserKind,
    ExitReport,
    ExitState,
    FamilyKind,
    GeoInfo,
    Profile,
    ProfileStatus,
    Proxy,
    ProxyCheck,
    ProxyChild,
    ProxyEntry,
    ShownDevice,
    StickyState,
    StickyStatus,
)
from antidetect.subscription import Subscriptions
from antidetect.warm_up.structures import (
    WarmUpRun,
    WarmUpSchedule,
    WarmUpStatus,
)


class RowGenerator:
    """
    Rows of the profiles and proxies tables.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state
        self.store: Store = state.manager.store
        self.sticky: StickySessions = state.manager.sticky
        self.families: ProxyFamilies = state.families
        self.texts: SessionText = SessionText(state)
        self.warm_up_words: WarmUpWords = WarmUpWords(state)
        self.states: ProfileStates = ProfileStates(
            state=state,
            warm_up_words=self.warm_up_words,
        )
        self.browser_name_by_kind: dict[BrowserKind, str] = {}
        self.formatter: Formatter = Formatter()

    @staticmethod
    def _generate_tag_cells(
        tags: list[str],
        limit: int,
        text_limit: int,
    ) -> dict:
        """
        Generate the first tags of a row and the number of the others.
        """
        fitting_count: int = sum(
            len(''.join(tags[:count])) <= text_limit
            for count in range(2, limit + 1)
        )
        shown_count: int = min(1 + fitting_count, limit)

        return {
            'shown_tags': tags[:shown_count],
            'more_tags': max(0, len(tags) - shown_count),
            'all_tags': ', '.join(tags),
        }

    def _generate_exit_cells(self, place: GeoInfo | ExitReport) -> dict:
        """
        Generate the country, city and IP of an exit.
        """
        return {
            'country_code': place.country_code,
            'city': place.city,
            'ip': self.formatter.short_ip(place.ip),
            'location_title': say('Exit {ip}', ip=place.ip),
            'location_sort': f'{place.country_code} {place.city}',
        }

    @staticmethod
    def _generate_place_text(row: dict) -> str:
        """
        Generate the place of a row: 'Berlin, DE', 'DE US, 3 IPs', 'Not checked'.
        """
        if 'failure' in row:
            return row['failure']

        cells: tuple[str, ...] = ('city', 'country_code', 'location_text')

        return ', '.join(row[cell] for cell in cells if row.get(cell))

    def _find_session(self, profile: Profile) -> StickyStatus | None:
        """
        Return the session of a profile that keeps one IP, None when it shares the proxy login.
        """
        if not profile.sticky_session and not profile.proxy_port:
            return None

        status: StickyStatus = self.sticky.describe(profile)

        return status if status.state is StickyState.ACTIVE else None

    def _list_session_exits(
        self,
        entry: ProxyEntry,
        profiles: list[Profile],
    ) -> list[ExitReport]:
        """
        Return the exits of profiles with own sessions that are newer than the check of the proxy.
        """
        reports: list[ExitReport] = []
        for profile in profiles:
            status: StickyStatus | None = self._find_session(profile)
            if status and status.current_exit:
                reports.append(status.current_exit)
        if not entry.check:
            return reports

        return [
            report
            for report in reports
            if report.checked_at > entry.check.checked_at
        ]

    def _generate_failed_cells(self, child: ProxyChild) -> dict:
        """
        Generate the reason why the exit of a profile does not answer.
        """
        reason: str = self.formatter.proxy_error(child.error)

        return {
            'country_code': child.country_code,
            'place_class': 'muted',
            'location_text': say('Failed: {reason}', reason=reason),
            'location_title': say('Failed: {reason}', reason=reason),
            'location_class': 'bad',
            'location_sort': '~',
            'failure': Formatter.upper_start(reason),
        }

    def _generate_place_cells(self, entry: ProxyEntry) -> dict:
        """
        Generate the country, city and IP of a proxy, or the state of its check in words.
        """
        address: str = self.formatter.address(self.store.parse_proxy(entry))
        geo: GeoInfo | None = entry.check.geo if entry.check else None
        # '~' sorts after every country code.
        cells: dict = {'location_title': address, 'location_sort': '~'}
        if geo:
            cells |= self._generate_exit_cells(geo)
            cells['location_title'] = say(
                '{address}, exit {ip}',
                address=address,
                ip=geo.ip,
            )
        if not entry.check:
            return cells | {'location_text': say('Not checked'), 'location_class': 'muted'}

        if entry.check.is_ok:
            return cells

        reason: str = self.formatter.proxy_error(entry.check.error)

        return cells | {
            'city': '',
            'location_text': say('Failed: {reason}', reason=reason),
            'location_title': say(
                '{address}, failed: {reason}',
                address=address,
                reason=reason,
            ),
            'failure': Formatter.upper_start(reason),
            'location_class': 'bad',
            'place_class': 'muted',
        }

    @staticmethod
    def generate_copy_cells(proxy: Proxy) -> dict[str, str]:
        """
        Generate what a click copies of a proxy and what the window says then.
        """
        return {
            'proxy_url': proxy.url,
            'copy_note': say('Copied {masked}', masked=proxy.masked),
        }

    def _generate_location_cells(self, profile: Profile) -> dict:
        """
        Generate the location cell of a profile.
        """
        if not profile.proxy_id:
            return {
                'location_text': say('No proxy'),
                'location_class': 'muted',
                'location_title': say('Sites see your own IP'),
                'location_sort': '~',
            }

        entry: ProxyEntry | None = self.store.proxy_by_id.get(profile.proxy_id)
        if not entry:
            return {
                'location_text': say('Deleted proxy'),
                'location_class': 'bad',
                'location_title': say(
                    'Pick another proxy, the profile does not start without it',
                ),
                'location_sort': '~',
            }

        proxy: Proxy = self.store.parse_proxy(entry)
        copy_cells: dict[str, str] = self.generate_copy_cells(proxy)
        status: StickyStatus | None = self._find_session(profile)
        if not status:
            return self._generate_place_cells(entry) | copy_cells

        child: ProxyChild = self._generate_child(profile)
        if child.is_alive is False and not self.state.find_exit_news(profile):
            return copy_cells | self._generate_failed_cells(child)

        title: str = say('{address}, one IP', address=self.formatter.address(proxy))
        if status.current_exit:
            title += f' {status.current_exit.ip}'
            return (
                copy_cells
                | self._generate_exit_cells(status.current_exit)
                | {
                    'location_title': title,
                }
            )

        return copy_cells | {
            'location_title': title,
            'location_text': say('Not checked'),
            'location_class': 'muted',
            'location_sort': '~',
        }

    def _generate_child(self, profile: Profile) -> ProxyChild:
        """
        Generate the exit of a profile as the data folder knows it, a new one is not there yet.
        """
        return self.families.generate_child(
            self.store.profile_by_id.get(profile.profile_id, profile),
        )

    def has_own_exit(self, profile: Profile) -> bool:
        """
        Check if a profile has a session or a port of its own on its proxy.
        """
        return bool(self._find_session(profile))

    def is_proxy_dead(self, profile: Profile) -> bool:
        """
        Check if the last check of the exit IP of a profile failed.
        """
        if self.has_own_exit(profile):
            return self._generate_child(profile).is_alive is False

        entry: ProxyEntry | None = self.store.proxy_by_id.get(
            profile.proxy_id or '',
        )

        return bool(entry and entry.check and not entry.check.is_ok)

    def _is_proxy_gone(self, profile: Profile) -> bool:
        """
        Check if the proxy of a profile was deleted.
        """
        return bool(
            profile.proxy_id
            and profile.proxy_id not in self.store.proxy_by_id,
        )

    def _is_proxy_checked(self, profile: Profile) -> bool:
        """
        Check if a check of the exit IP of a profile goes on.
        """
        return (
            profile.proxy_id in self.state.checking_proxy_ids
            or profile.profile_id in self.state.checking_profile_ids
        )

    def is_problem(self, profile: Profile) -> bool:
        """
        Check if a profile did not start or warm up, or its proxy is dead or has another IP.
        """
        if self.state.find_problem(profile.profile_id):
            return True

        warm_up: WarmUpRun | None = self.state.find_warm_up(profile.profile_id)
        if warm_up and warm_up.status is WarmUpStatus.FAILED:
            return True

        if not profile.proxy_id:
            return False

        if self._is_proxy_gone(profile):
            return True

        news: ExitReport | None = self.state.find_exit_news(profile)
        if news and (
                news.needs_restart
                or news.state is ExitState.SILENT
        ):
            return True

        return self.is_proxy_dead(profile)

    def _generate_tunnel_cells(self) -> dict:
        """
        Generate the second line of a profile that needs Mihomo, with the button that downloads it.
        """
        tunnel: TunnelSetup = self.state.tunnel
        if tunnel.download:
            return {
                'reason': tunnel.generate_progress_text(),
                'reason_class': 'muted',
            }

        reason: str = tunnel.error or say(TUNNEL_NEEDED_TEXT)

        return {
            'reason': reason,
            'reason_class': 'bad',
            'reason_title': reason,
            'tunnel_title': say('Download, {megabytes} MB', megabytes=tunnel.megabytes),
        }

    def _is_login_wrong(self, profile: Profile) -> bool:
        """
        Check if a proxy has refused its login, another IP of it does not help then.
        """
        if self.has_own_exit(profile):
            error: str = self._generate_child(profile).error
        else:
            error = self.store.get_proxy(profile.proxy_id).check.error

        return WRONG_LOGIN_TEXT in error or LOGIN_NEEDED_TEXT in error

    def _generate_repair(self, profile: Profile) -> dict:
        """
        Generate the first button for a dead proxy, another IP where that helps, else its address.
        """
        if not self.is_proxy_dead(profile):
            return {'is_repair_offered': True}

        can_renew: bool = (
            self.texts.can_renew(profile)
            and not self._is_login_wrong(profile)
        )

        return {
            'is_repair_offered': True,
            'can_check_proxy': True,
            'repair_event': 'renew_ip' if can_renew else 'fix_proxy',
            'repair_title': say('New IP') if can_renew else say('Fix the proxy…'),
        }

    def _generate_news_cells(self, profile: Profile, problem: str) -> dict:
        """
        Generate what a row says about the proxy and the IP of a profile, with what repairs them.
        """
        profile_id: str = profile.profile_id
        if profile_id in self.state.renewing_profile_ids:
            return {'reason': say(RENEWING_IP_TEXT), 'reason_class': 'muted'}

        is_running: bool = self.state.manager.is_running(profile_id)
        status: StickyStatus | None = None
        if is_running:
            status = self._find_session(profile)
        if status and status.next_exit:
            text: str = say(NEXT_IP_TEXT, ip=status.next_exit.ip)

            return {
                'reason': text,
                'reason_class': 'warn',
                'reason_title': text,
                'is_restart_offered': True,
            }

        is_proxy_changed: bool = self.state.manager.is_proxy_changed(profile)
        news: ExitReport | None = self.state.find_exit_news(profile)
        if news:
            is_silent: bool = news.state is ExitState.SILENT
            sentences: list[str] = list(
                map(say_finished, [news.text, *news.warnings]),
            )

            return {
                'reason': sentences[0],
                'reason_class': 'bad' if is_silent else 'warn',
                'reason_title': Formatter.sentences(sentences),
                'is_restart_offered': news.needs_restart or (
                    is_silent
                    and is_proxy_changed
                ),
                'is_renew_offered': is_silent and bool(status),
            }

        if self.state.is_tunnel_awaited(profile):
            return self._generate_tunnel_cells()

        is_dead: bool = self.is_proxy_dead(profile)
        if is_running and is_dead and not is_proxy_changed:
            return {
                'reason': say(DEAD_PROXY_TEXT),
                'reason_class': 'bad',
                'reason_title': say(DEAD_PROXY_TEXT),
                **self._generate_repair(profile),
            }

        if is_running or self.state.is_busy(profile_id):
            return {}

        if problem and self.state.manager.own_ip.is_forbidden(profile):
            reason: str = self.formatter.start_error(problem)

            return {
                'reason': reason,
                'reason_class': 'bad',
                'reason_title': reason,
                'is_repair_offered': True,
            }

        if is_dead or self._is_proxy_gone(profile):
            return self._generate_repair(profile)

        return {}

    def _is_told_by_place(self, profile: Profile, problem: str) -> bool:
        """
        Check if the location of a profile says already why it did not open.
        """
        is_dead: bool = self.is_proxy_dead(profile)

        return (
            self.state.is_tunnel_awaited(profile)
            or self.state.manager.own_ip.is_forbidden(profile)
            or (is_dead and Formatter.is_proxy_failure(problem))
        )

    @staticmethod
    def generate_alike_text(alike: AlikeProfiles) -> str:
        """
        Generate who shows the device of a profile too: 'Same device and IP as Shop DE'.
        """
        neighbours: str = alike.oldest.name
        if alike.count > 1:
            neighbours = say('{count} other profiles', count=alike.count)
        if alike.is_real:
            return say('Shows this computer, as {neighbours}', neighbours=neighbours)

        if alike.is_exit_shared:
            return say('Same device and IP as {neighbours}', neighbours=neighbours)

        if alike.is_exit_shared is False:
            return say('Same device as {neighbours}, another IP', neighbours=neighbours)

        return say('Same device as {neighbours}', neighbours=neighbours)

    def generate_browser_name(self, browser: BrowserKind) -> str:
        """
        Generate a browser with its version: 'ABS 160', 'ABS' when it is not installed.
        """
        if browser not in self.browser_name_by_kind:
            setup: ChromeSetup = ChromeSetup(self.store.settings)
            # Trap: patchright knows the version of its Chromium before the download.
            version: str = (
                ''
                if self.state.is_download_needed(browser)
                else setup.find_browser_version(browser) or ''
            )
            title: str = BROWSER_SHORT_TITLE_BY_KIND[browser]
            major: str = version.split('.', maxsplit=1)[0]
            self.browser_name_by_kind[browser] = f'{title} {major}'.strip()

        return self.browser_name_by_kind[browser]

    def is_browser_missing(self, browser: BrowserKind) -> bool:
        """
        Check if a browser is not installed.
        """
        title: str = BROWSER_SHORT_TITLE_BY_KIND[browser]

        return self.generate_browser_name(browser) == title

    def generate_browser_note(self, profile: Profile) -> str:
        """
        Generate the browser of a profile when it is not what people expect: 'ABS · not installed',
        'ABS 159' while ABS 160 is installed.
        """
        if self.is_browser_missing(profile.browser):
            name: str = BROWSER_SHORT_TITLE_BY_KIND[profile.browser]

            return f'{name} · {Formatter.lower_start(say("Not installed"))}'

        session: BrowserSession | None = self.state.manager.get_session(
            profile.profile_id,
        )
        if not session or not self.states.find_new_version(session):
            return ''

        old_version: str = session.plan.abs_build or ''

        return f'ABS {old_version.split(".", maxsplit=1)[0]}'

    def _generate_device_cells(
        self,
        profile: Profile,
        alike: AlikeProfiles | None,
    ) -> dict:
        """
        Generate the device that sites see and its browser, or who shows the same device.
        """
        setup: ChromeSetup = ChromeSetup(self.store.settings)
        device: ShownDevice = setup.describe_device(profile)
        name: str = Formatter.device_names(device.title)[0]
        browser_name: str = self.generate_browser_name(profile.browser)
        problem: str = self.generate_browser_note(profile)
        note: str = problem or browser_name
        is_abs: bool = profile.browser is BrowserKind.ABS
        if is_abs and device.gpu_name and not problem:
            note = Formatter.gpu(device.gpu_name)
        cells: dict = {
            'device_text': name,
            'device_title': ' · '.join(
                part
                for part in (name, device.gpu_name, problem or browser_name)
                if part
            ),
            'device_note': note,
            'device_sort': ' · '.join((name, note)),
        }
        if not alike:
            return cells

        neighbours: str = alike.oldest.name
        if alike.count > 1:
            neighbours = say('{count} other profiles', count=alike.count)

        return cells | {
            'device_note': say('Same as {neighbours}', neighbours=neighbours),
            'device_note_class': 'warn',
            'device_title': self.generate_alike_text(alike),
        }

    def _generate_state_cells(self, profile: Profile) -> dict:
        """
        Generate the cells that depend on the running browser of a profile.
        """
        profile_id: str = profile.profile_id
        session: BrowserSession | None = self.state.manager.get_session(
            profile_id,
        )
        status: ProfileStatus = self.state.manager.determine_status(profile_id)
        if self.state.find_problem(profile_id):
            status = ProfileStatus.FAILED
        elif status is ProfileStatus.FAILED:
            status = ProfileStatus.STOPPED
        is_busy: bool = self.state.is_busy(profile_id)
        cells: dict = {
            'status': status.value,
            'is_busy': is_busy,
            'is_stopping': self.state.is_stopping(profile_id),
            'is_proxy_checked': self._is_proxy_checked(profile),
            'is_restart_needed': self.state.manager.is_restart_needed(profile),
            'can_renew_ip': self.texts.can_renew(profile),
            'is_ip_busy': (
                profile_id in self.state.renewing_profile_ids
                or profile.proxy_id in self.state.checking_proxy_ids
            ),
            'can_reset': self.store.has_saved_data(profile) and not is_busy,
            'last_started_sort': '',
            # The profiles of one import stand by their names, '12:05+00:00' < '12:05:33+00:00'.
            'used_sort': profile.created_at.astimezone(UTC).isoformat(timespec='minutes'),
        }
        failed_at: datetime | None = self.states.find_failed_at(profile)
        used_at: datetime | None = failed_at or profile.last_started_at
        if used_at:
            cells['last_started_sort'] = used_at.isoformat()
            cells['used_sort'] = used_at.isoformat()
        if session and session.cdp_url:
            cells['cdp_path'] = f'/cdp/{profile_id}'
        schedule: WarmUpSchedule | None = self.state.warm_up_planner.find(
            profile_id,
        )
        if schedule and schedule.next_at:
            cells['warm_up_at'] = self.formatter.at(schedule.next_at)

        return cells

    def generate_run_text(self, run: AiRun) -> str:
        """
        Generate what the AI does in a profile: 'AI works here', 'OpenRouter has no money left. …'.
        """
        if run.is_page_taken:
            return self.states.run_words.describe(run)[0]

        if run.status is RunStatus.ASKING:
            return say(AI_ASKS_TEXT)

        pause: SourcePause | None = self.state.ai.find_pause(run)

        return say_finished(pause.text) if pause else say(AI_WORKS_TEXT)

    def _generate_place_lines(self, profile: Profile, row: dict) -> dict:
        """
        Generate two lines about the location of a profile, bad news stand in the first one.
        """
        if 'failure' in row:
            return {
                'place_text': row['failure'],
                'place_text_class': 'bad',
                'place_note': '',
                'place_title': row.get('reason_title') or row['location_title'],
            }

        is_news: bool = bool(row['reason']) and row['reason_class'] != 'muted'
        if is_news:
            return {
                'place_text': row['reason'],
                'place_text_class': row['reason_class'],
                'place_note': '',
                'place_title': row['reason_title'],
            }

        text: str = self._generate_place_text(row)
        if not profile.proxy_id:
            text = say('This computer')
        entry: ProxyEntry | None = self.store.proxy_by_id.get(profile.proxy_id or '')
        note: str = '' if profile.proxy_id else say('No proxy')
        if entry:
            host_port: str = Formatter.host_port(self.store.parse_proxy(entry))
            ip: str = row.get('ip', '')
            is_same: bool = host_port.startswith(f'{ip}:')
            address: str = entry.label or ('' if is_same and ip else host_port)
            note = ' · '.join(filter(None, [ip, address]))

        return {
            'place_text': text,
            'place_text_class': row.get('location_class', '') if profile.proxy_id else '',
            'place_note': row['reason'] or note,
            'place_title': row['location_title'],
        }

    def generate_profile_row(
        self,
        profile: Profile,
        new_profile_id: str | None,
        alike: AlikeProfiles | None = None,
        run: AiRun | None = None,
        last_run: AiRun | None = None,
    ) -> dict:
        """
        Generate a table row of a profile, with whose device it shows too.
        """
        problem: str = self.state.find_problem(profile.profile_id)
        row: dict = {
            'profile_id': profile.profile_id,
            'name': profile.name,
            'name_sort': self.formatter.sort_name(profile.name),
            'color': ProfileColors().determine_hex(profile),
            'notes': profile.notes,
            'can_renew': profile.browser is BrowserKind.ABS,
            'reason': '',
            **self._generate_tag_cells(
                tags=profile.tags,
                limit=3,
                text_limit=22,
            ),
            **self._generate_location_cells(profile),
            **self._generate_device_cells(profile=profile, alike=alike),
            **self._generate_state_cells(profile),
            **self._generate_news_cells(profile=profile, problem=problem),
            'row_class': 'row-new' if profile.profile_id == new_profile_id else '',
        }
        row |= self._generate_place_lines(profile=profile, row=row)
        is_told: bool = self._is_told_by_place(profile=profile, problem=problem)
        reason: str = self.formatter.start_error(problem) if not is_told else ''
        row |= self.states.generate_cells(
            profile=profile,
            problem=reason,
            run=run,
            last_run=last_run,
        )
        if profile.throwaway:
            is_crashed: bool = problem == BROWSER_CRASHED_TEXT
            row['vanish_text'] = say(
                CRASHED_THROWAWAY_NOTE if is_crashed else THROWAWAY_NOTE,
            )

        return row

    def generate_proxy_text(
        self,
        entry: ProxyEntry,
        profiles: list[Profile],
    ) -> str:
        """
        Generate the text the search looks in from the address, the label, exits and profiles.
        """
        address: str = self.formatter.address(self.store.parse_proxy(entry))
        parts: list[str] = [
            address,
            entry.label,
            *entry.tags,
            *(profile.name for profile in profiles),
        ]
        geo: GeoInfo | None = entry.check.geo if entry.check else None
        if geo:
            parts += [geo.ip, geo.country_code, geo.city or '', geo.timezone]
        for report in self._list_session_exits(entry=entry, profiles=profiles):
            parts += [report.ip, report.country_code, report.city or '', report.timezone]

        return ' '.join(parts)

    def generate_profile_text(self, profile: Profile) -> str:
        """
        Generate the text the search looks in: 'Shop DE shop socks5://user@1.2.3.4:1080 Berlin'.
        """
        parts: list[str] = [profile.name, profile.notes, *profile.tags]
        entry: ProxyEntry | None = self.store.proxy_by_id.get(profile.proxy_id or '')
        if entry:
            parts.append(
                self.generate_proxy_text(entry=entry, profiles=[profile]),
            )

        return ' '.join(parts)

    def list_hidden_texts(self, profile: Profile) -> list[tuple[str, str]]:
        """
        Return the texts of a profile that its row does not show: ('Note', 'Warm up until Friday').
        """
        texts: list[tuple[str, str]] = [
            (say('Note'), ' '.join(profile.notes.split())),
        ]
        entry: ProxyEntry | None = self.store.proxy_by_id.get(profile.proxy_id or '')
        if entry:
            address: str = self.formatter.address(self.store.parse_proxy(entry))
            texts += [
                (say('Proxy'), address),
                (say('Proxy'), ' '.join([entry.label, *entry.tags])),
            ]

        return texts

    def is_proxy_working(
        self,
        entry: ProxyEntry,
        profiles: list[Profile],
    ) -> bool:
        """
        Check if the last check of a proxy, or a newer one of a session through it, was good.
        """
        if self._list_session_exits(entry=entry, profiles=profiles):
            return True

        return bool(entry.check and entry.check.is_ok)

    def is_proxy_failed(
        self,
        entry: ProxyEntry,
        profiles: list[Profile],
    ) -> bool:
        """
        Check if the last check of a proxy failed and no session through it worked since.
        """
        if self._list_session_exits(entry=entry, profiles=profiles):
            return False

        return bool(entry.check and not entry.check.is_ok)

    def _generate_session_cells(
        self,
        entry: ProxyEntry,
        profiles: list[Profile],
    ) -> dict:
        """
        Generate the place and the check of a proxy from the profiles that keep one IP on it.
        """
        reports: list[ExitReport] = self._list_session_exits(
            entry=entry,
            profiles=profiles,
        )
        if not reports:
            if entry.check or not any(map(self._find_session, profiles)):
                return {}

            return {'location_text': ''}

        checked_at: datetime = max(report.checked_at for report in reports)
        cells: dict = {
            'location_text': '',
            'check_text': say('Works'),
            'check_class': '',
            'check_note': self.formatter.ago(checked_at),
            'last_check_sort': 0,
        }
        ips: set[str] = {report.ip for report in reports}
        if len(ips) == 1:
            return cells | self._generate_exit_cells(reports[0])

        countries: list[str] = sorted(
            {report.country_code for report in reports},
        )

        return cells | {
            'country_code': ' '.join(countries[:3]),
            'city': '',
            'ip': '',
            'location_text': say('{count} IPs', count=len(ips)),
            'location_class': 'muted',
            'location_sort': countries[0],
        }

    def _generate_check_cells(self, entry: ProxyEntry) -> dict:
        """
        Generate the last check of a proxy: '234 ms', 'Failed', with its time below.
        """
        if not entry.check:
            return {
                'check_text': say('Not checked'),
                'check_class': 'muted',
                'last_check_sort': 10**7,
            }

        checked: str = self.formatter.ago(entry.check.checked_at)
        if not entry.check.is_ok:
            return {
                'check_text': Formatter.upper_start(say('failed')),
                'check_class': 'bad',
                'check_note': checked,
                'last_check_sort': 10 ** 6,
            }

        latency_ms: int = entry.check.latency_ms or 0

        return {
            'check_text': say('{latency_ms} ms', latency_ms=latency_ms)
            if latency_ms
            else say('Works'),
            'check_class': 'warn' if latency_ms > 3000 else '',
            'check_note': checked,
            'last_check_sort': latency_ms,
        }

    def _generate_child_place(self, child: ProxyChild) -> dict:
        """
        Generate the exit of a profile of a proxy, or what is wrong with it.
        """
        profile_id: str = child.profile_id
        if profile_id in self.state.renewing_profile_ids:
            return {
                'location_text': say(RENEWING_IP_TEXT),
                'location_class': 'muted',
                'is_busy': True,
            }

        if profile_id in self.state.checking_profile_ids:
            return {
                'location_text': say('Checking…'),
                'location_class': 'muted',
                'is_busy': True,
            }

        if child.error and not child.is_alive:
            return self._generate_failed_cells(child)

        if not child.ip:
            return {'location_text': say('Not checked'), 'location_class': 'muted'}

        if child.error:
            problem: str = say_finished(child.error)
            return {
                'location_text': problem,
                'location_title': f'{child.ip}. {problem}',
                'location_class': 'warn',
            }

        return {
            'location_text': Formatter.city(
                f'{child.country_code or ""} {child.city or ""}',
            ),
            'ip': self.formatter.short_ip(child.ip),
            'location_title': say('Exit {ip}', ip=child.ip),
        }

    def _generate_child_check(self, child: ProxyChild) -> dict:
        """
        Generate when the exit of a profile was checked, or that a new IP waits for a restart.
        """
        profile: Profile = self.store.get_profile(child.profile_id)
        if (
            self.state.manager.is_running(child.profile_id)
            and self.sticky.describe(profile).is_pending
        ):
            return {'check_text': say('After a restart'), 'check_class': 'warn'}

        if not child.checked_at:
            return {'check_text': ''}

        return {
            'check_text': (
                say('Works')
                if child.is_alive
                else Formatter.upper_start(say('failed'))
            ),
            'check_class': '' if child.is_alive else 'bad',
            'check_note': self.formatter.ago(child.checked_at),
        }

    def _generate_child_row(
        self,
        child: ProxyChild,
        has_own_exits: bool,
        has_choice: bool,
    ) -> dict:
        """
        Generate the line of a profile under its proxy.
        """
        session_text: str = ''
        if child.port:
            session_text = say('port {port}', port=child.port)
        elif child.session_id:
            session_text = child.session_id
        elif has_choice:
            session_text = say('Keep one IP off')
        elif has_own_exits:
            session_text = say('IP of the address')
        is_kept: bool = bool(child.port or child.session_id)
        row: dict = {
            'profile_id': child.profile_id,
            'name': child.profile_name,
            'is_running': self.state.manager.is_running(child.profile_id),
            'session_text': session_text,
            'session_class': 'mono' if is_kept else '',
            'renew_title': say('New IP, turns on Keep one IP')
            if has_choice and not is_kept
            else say('New IP'),
            **self._generate_child_place(child),
        }
        if has_own_exits:
            row |= self._generate_child_check(child)

        return row

    @staticmethod
    def count_children(children: list[ProxyChild]) -> ChildCounts:
        """
        Count the profiles of a proxy by the state of their exits.
        """
        working_count: int = sum(
            bool(child.is_alive and not child.error)
            for child in children
        )
        same_ip_count: int = sum(
            bool(child.is_alive and child.error)
            for child in children
        )
        failed_count: int = sum(
            bool(child.error and not child.is_alive)
            for child in children
        )

        return ChildCounts(
            working=working_count,
            failed=failed_count,
            same_ip=same_ip_count,
            unchecked=(
                len(children) - working_count - same_ip_count - failed_count
            ),
        )

    def count_checked(self, profiles: list[Profile]) -> ChildCounts:
        """
        Count profiles by the last checks of their proxies, as their rows show them.
        """
        own_proxy_by_id: dict[str, str] = {
            profile.profile_id: profile.proxy_id
            for profile in profiles
            if self.has_own_exit(profile)
        }
        counts: ChildCounts = self.count_children([
            child
            for proxy_id in set(own_proxy_by_id.values())
            for child in self.families.list_children(proxy_id)
            if child.profile_id in own_proxy_by_id
        ])
        checks: list[ProxyCheck | None] = [
            self.store.get_proxy(profile.proxy_id).check
            for profile in profiles
            if profile.profile_id not in own_proxy_by_id
        ]
        outcomes: list[bool] = [check.is_ok for check in checks if check]

        return ChildCounts(
            working=counts.working + outcomes.count(True),
            failed=counts.failed + outcomes.count(False),
            same_ip=counts.same_ip,
            unchecked=counts.unchecked + checks.count(None),
        )

    @staticmethod
    def describe_counts(counts: ChildCounts) -> str:
        """
        Return the counts that are not zero: '11 working, 1 with the same IP'.
        """
        count_by_text: dict[str, int] = {
            '{count} working': counts.working,
            '{count} failed': counts.failed,
            '{count} with the same IP': counts.same_ip,
            '{count} not checked': counts.unchecked,
        }

        return Formatter.join(
            say(text, count=count)
            for text, count in count_by_text.items()
            if count
        )

    def _generate_children_text(
        self,
        children: list[ProxyChild],
        profile_count: int,
        has_own_exits: bool,
    ) -> str:
        """
        Generate the state of the profiles of a proxy: '12 profiles: 11 working, 1 failed'.
        """
        checking_count: int = sum(
            child.profile_id in self.state.checking_profile_ids
            for child in children
        )
        if checking_count:
            return say(
                'Checking, {left_count} of {count} profiles left',
                left_count=checking_count,
                count=profile_count,
            )

        if not profile_count:
            return say('No profile uses it yet')

        if len(children) < profile_count:
            return say(
                '{found_count} of {count} profiles match the search',
                found_count=len(children),
                count=profile_count,
            )

        title: str = say('{count} profiles', count=profile_count)
        if not has_own_exits:
            return title

        states: str = self.describe_counts(self.count_children(children))

        return say('{title}: {details}', title=title, details=states)

    @staticmethod
    def generate_child_text(child: ProxyChild) -> str:
        """
        Generate the text the search looks in: 'Shop 1 203.0.113.11 DE Berlin'.
        """
        return ' '.join(
            part
            for part in (
                child.profile_name,
                child.ip,
                child.country_code,
                child.city,
            )
            if part
        )

    def generate_children_cells(
        self,
        entry: ProxyEntry,
        children: list[ProxyChild],
        profile_count: int,
    ) -> dict:
        """
        Generate the open list of the profiles of a proxy.
        """
        kind: FamilyKind = self.families.determine_kind(entry)
        has_own_exits: bool = kind in OWN_EXIT_KINDS
        has_choice: bool = self.families.has_choice(entry)

        return {
            'is_expanded': True,
            'has_own_exits': has_own_exits,
            'is_ip_shared': kind is FamilyKind.ROTATION,
            'is_checking_children': (
                entry.proxy_id in self.state.child_check_by_proxy
            ),
            'renew_count': sum(
                has_own_exits and bool(child.error)
                for child in children
            ),
            'keep_count': sum(
                has_choice and not child.session_id
                for child in children
            ),
            'children_text': self._generate_children_text(
                children=children,
                profile_count=profile_count,
                has_own_exits=has_own_exits,
            ),
            'children': [
                self._generate_child_row(
                    child=child,
                    has_own_exits=has_own_exits,
                    has_choice=has_choice,
                )
                for child in children
            ],
        }

    @staticmethod
    def _generate_reasons(
        exits: ExitNotice,
        counts: ChildCounts,
    ) -> list[dict[str, str]]:
        """
        Generate the second line of a proxy: 'ProxyEmpire · own IP for each profile · 1 failed'.
        """
        reasons: list[tuple[str, str]] = []
        if exits.text:
            reasons.append((exits.text, 'warn' if exits.is_warning else ''))
        if counts.failed:
            reasons.append((say('{count} failed', count=counts.failed), 'bad'))
        if counts.same_ip:
            same_text: str = say('{count} with the same IP', count=counts.same_ip)
            reasons.append((same_text, 'warn'))

        return [{'text': text, 'tone': tone} for text, tone in reasons]

    @staticmethod
    def _generate_copy_hint(proxy: Proxy) -> str:
        """
        Generate the hint of the copy button that says if a secret goes along.
        """
        if proxy.link:
            return say('Copy the link with its key')

        return say('Copy with the password') if proxy.password else say('Copy')

    def generate_proxy_row(
        self,
        entry: ProxyEntry,
        profiles: list[Profile],
        children: list[ProxyChild],
    ) -> dict:
        """
        Generate a table row of a saved proxy, 'children' are the exits of its profiles.
        """
        counts: ChildCounts = self.count_children(children)
        proxy: Proxy = self.store.parse_proxy(entry)
        kind: FamilyKind = self.families.determine_kind(entry)
        short_host: str = self.formatter.short_ip(proxy.host)
        reasons: list[dict[str, str]] = self._generate_reasons(
            exits=self.texts.describe_row(
                entry=entry,
                profiles=profiles,
                has_same_ip=bool(counts.same_ip),
            ),
            counts=counts,
        )
        row: dict = {
            'proxy_id': entry.proxy_id,
            'host': self.formatter.host_port(proxy),
            'short_host': f'[{short_host}]'
            if ':' in proxy.host
            else short_host,
            'port': f':{proxy.server.rsplit(":", 1)[1]}',
            'reasons': reasons,
            'is_expandable': bool(profiles or kind is not FamilyKind.SINGLE),
            'details': ' · '.join(
                part
                for part in (
                    proxy.scheme,
                    proxy.username,
                    Subscriptions.get_host(entry.subscription_url or ''),
                )
                if part
            ),
            'address': self.formatter.address(proxy),
            **self.generate_copy_cells(proxy),
            'has_password': bool(proxy.password),
            'copy_hint': self._generate_copy_hint(proxy),
            'label': entry.label,
            'rotate_url': entry.rotate_url or '',
            'first_user': profiles[0].name if profiles else '',
            'used_by': ', '.join(profile.name for profile in profiles),
            'other_users': say('and {count} more', count=len(profiles) - 1)
            if profiles[1:]
            else '',
            'used_by_count': len(profiles),
            'checking': entry.proxy_id in self.state.checking_proxy_ids,
            **self._generate_tag_cells(
                tags=entry.tags,
                limit=2,
                text_limit=14,
            ),
            **self._generate_place_cells(entry),
            **self._generate_check_cells(entry),
            **self._generate_session_cells(entry=entry, profiles=profiles),
        }
        if row['checking']:
            has_place: bool = bool(entry.check and entry.check.geo)
            row |= {
                'location_text': '' if has_place else say('Checking…'),
                'location_class': 'muted',
            }
        elif entry.check and not entry.check.is_ok:
            row['location_text'] = row['failure']
        row['place_text'] = self._generate_place_text(row)

        return row
