from antidetect.abs_install import AbsInstallation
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
    FINGERPRINT_PLATFORM_TITLE_BY_NAME,
    NEXT_IP_TEXT,
    OLD_ABS_TEXT,
    OLD_ABS_TITLE,
    RENEWING_IP_TEXT,
    RUNNING_HEADLESS_TEXT,
    STATUS_TITLE_BY_NAME,
    THROWAWAY_NOTE,
    TUNNEL_NEEDED_TEXT,
)
from antidetect.gui.device import DeviceFields
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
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
    ProxyChild,
    ProxyEntry,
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
        self.formatter: Formatter = Formatter()

    @staticmethod
    def _generate_tag_cells(tags: list[str], limit: int) -> dict:
        """
        Generate the first tags of a row and the number of the others.
        """
        # 'banned' and 'crypto' fit whole into the column, 'clients' and 'warmup' with '+2' do not.
        text_limit: int = 14 if len(tags) == 2 else 9
        is_wide: bool = len(''.join(tags[:2])) > text_limit
        shown_count: int = min(limit, 1) if is_wide else limit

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

        child: ProxyChild = self.families.get_child(profile.profile_id)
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
            return self.families.get_child(profile.profile_id).is_alive is False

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

    @staticmethod
    def generate_browser_title(profile: Profile) -> str:
        """
        Generate the browser with another system than this one: 'abs · Windows'.
        """
        title: str = BROWSER_SHORT_TITLE_BY_KIND[profile.browser]
        platform: str = profile.fingerprint_platform or ''
        if (
            profile.browser is not BrowserKind.ABS
            or not DeviceFields.is_other_platform(platform)
        ):
            return title

        return f'{title} · {say(FINGERPRINT_PLATFORM_TITLE_BY_NAME[platform])}'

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

    def _generate_reason_cells(self, profile: Profile) -> dict:
        """
        Generate the second line of a row about a failed start, a download or the exit IP.
        """
        profile_id: str = profile.profile_id
        if profile_id in self.state.waiting_profile_ids:
            return {
                'reason': self.state.generate_wait_text(profile),
                'reason_class': 'muted',
            }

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

        warm_up: WarmUpRun | None = self.state.find_warm_up(profile_id)
        if warm_up and warm_up.status is WarmUpStatus.FAILED:
            return self.warm_up_words.generate_cells(warm_up)

        problem: str = self.state.find_problem(profile_id)
        reason: str = self.formatter.start_error(problem)
        is_dead: bool = self.is_proxy_dead(profile)
        if is_dead and not is_running and Formatter.is_proxy_failure(problem):
            reason = ''
        if is_running and is_dead and not is_proxy_changed:
            reason = say(DEAD_PROXY_TEXT)

        return {
            'reason': reason,
            'reason_class': 'bad',
            'reason_title': reason,
            'is_proxy_offered': bool(reason) and (
                is_dead
                or self._is_proxy_gone(profile)
                or self.state.manager.own_ip.is_forbidden(profile)
            ),
            'can_check_proxy': bool(reason) and is_dead,
            **self._generate_repair(profile),
        }

    def _is_login_wrong(self, profile: Profile) -> bool:
        """
        Check if a proxy has refused its login, another IP of it does not help then.
        """
        if self.has_own_exit(profile):
            error: str = self.families.get_child(profile.profile_id).error
        else:
            error = self.store.get_proxy(profile.proxy_id).check.error

        return WRONG_LOGIN_TEXT in error or LOGIN_NEEDED_TEXT in error

    def _generate_repair(self, profile: Profile) -> dict[str, str]:
        """
        Generate the first button for a dead proxy, another IP where that helps, else its address.
        """
        if not self.is_proxy_dead(profile):
            return {}

        if self.texts.can_renew(profile) and not self._is_login_wrong(profile):
            return {'repair_event': 'renew_ip', 'repair_title': say('New IP')}

        return {'repair_event': 'fix_proxy', 'repair_title': say('Fix the proxy…')}

    def _generate_repair_cells(self, profile: Profile, row: dict) -> dict:
        """
        Generate the buttons under the location of a closed profile whose proxy does not work.
        """
        is_closed: bool = (
            row['status'] in (ProfileStatus.STOPPED.value, ProfileStatus.FAILED.value)
            and not row['is_busy']
            and not row.get('is_proxy_offered')
        )
        is_gone: bool = self._is_proxy_gone(profile)
        if not is_closed or not (is_gone or self.is_proxy_dead(profile)):
            return {}

        return {
            'is_repair_offered': True,
            'can_check_proxy': not is_gone,
            **self._generate_repair(profile),
        }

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

    def _generate_alike_cells(self, alike: AlikeProfiles) -> dict:
        """
        Generate the second line of a row about the profiles with the same device.
        """
        text: str = self.generate_alike_text(alike)
        is_linked: bool = bool(alike.is_real or alike.is_exit_shared)

        return {
            'reason': text,
            'reason_class': 'warn' if is_linked else 'muted',
            'reason_title': text,
        }

    def _generate_update_cells(self, profile_id: str) -> dict:
        """
        Generate the second line of a row about an open abs that is older than the installed one.
        """
        session: BrowserSession | None = self.state.manager.get_session(
            profile_id,
        )
        if not session or not session.plan.abs_build:
            return {}

        setup: ChromeSetup = ChromeSetup(self.store.settings)
        old_version: str = session.plan.abs_build
        new_version: str = setup.find_browser_version(BrowserKind.ABS) or ''
        old_numbers: tuple[int, ...] | None = AbsInstallation.parse_version(
            old_version,
        )
        new_numbers: tuple[int, ...] | None = AbsInstallation.parse_version(
            new_version,
        )
        if not old_numbers or not new_numbers or new_numbers <= old_numbers:
            return {}

        return {
            'reason': say(OLD_ABS_TEXT),
            'reason_class': 'muted',
            'reason_title': say(
                OLD_ABS_TITLE,
                old_version=old_version,
                new_version=new_version,
            ),
            'is_restart_offered': True,
            'restart_title': say('Restart to update'),
        }

    def _generate_busy_text(self, profile_id: str) -> str:
        """
        Generate the step of a start: 'Waiting', 'Restarting' or 'Starting'.
        """
        if profile_id in self.state.queued_profile_ids:
            return say('Waiting')

        if profile_id in self.state.restarting_profile_ids:
            return say('Restarting')

        return say('Starting')

    def _generate_state_cells(self, profile: Profile) -> dict:
        """
        Generate the cells that depend on the running browser of a profile.
        """
        profile_id: str = profile.profile_id
        session: BrowserSession | None = self.state.manager.get_session(
            profile_id,
        )
        status: ProfileStatus = self.state.manager.determine_status(profile_id)
        problem: str = self.state.find_problem(profile_id)
        if problem:
            status = ProfileStatus.FAILED
        elif status is ProfileStatus.FAILED:
            status = ProfileStatus.STOPPED
        is_busy: bool = self.state.is_busy(profile_id)
        is_stopping: bool = self.state.is_stopping(profile_id)
        cells: dict = {
            'status': status.value,
            'status_text': say(STATUS_TITLE_BY_NAME[status]),
            'is_busy': is_busy,
            'is_stopping': is_stopping,
            'is_queued': profile_id in self.state.queued_profile_ids,
            'is_proxy_checked': self._is_proxy_checked(profile),
            'is_restart_needed': self.state.manager.is_restart_needed(profile),
            'can_renew_ip': self.texts.can_renew(profile),
            'is_ip_busy': (
                profile_id in self.state.renewing_profile_ids
                or profile.proxy_id in self.state.checking_proxy_ids
            ),
            'can_reset': self.store.has_saved_data(profile) and not is_busy,
            'last_started': self.formatter.ago(profile.last_started_at),
            'last_started_class': '' if profile.last_started_at else 'muted',
            'last_started_sort': '',
            **self._generate_reason_cells(profile),
        }
        if profile.last_started_at:
            cells['last_started_sort'] = profile.last_started_at.isoformat()
        if is_busy:
            cells['last_started'] = self._generate_busy_text(profile_id)
            cells['last_started_class'] = 'muted'
        if is_stopping:
            cells['status_text'] = say('Stopping')
        elif session and not is_busy:
            cells['last_started'] = self.formatter.uptime(session.started_at)
            cells['last_started_class'] = 'ok'
            if session.plan.headless or session.display:
                cells['status_text'] = say(RUNNING_HEADLESS_TEXT)
        if session and session.cdp_url:
            cells['cdp_path'] = f'/cdp/{profile_id}'

        return cells

    def generate_run_text(self, run: AiRun) -> str:
        """
        Generate what the AI does in a profile: 'AI works here', 'OpenRouter has no money left. …'.
        """
        if run.status is RunStatus.ASKING:
            return say(AI_ASKS_TEXT)

        pause: SourcePause | None = self.state.ai.find_pause(run)

        return say_finished(pause.text) if pause else say(AI_WORKS_TEXT)

    def _generate_run_cells(self, run: AiRun, is_windowless: bool) -> dict:
        """
        Generate the second line of a profile where the AI works, with the button that shows it.
        """
        text: str = self.generate_run_text(run)
        if text == say(AI_WORKS_TEXT) and is_windowless:
            text = say('AI works here, no window')
        is_asking: bool = run.status is RunStatus.ASKING
        pause: SourcePause | None = self.state.ai.find_pause(run)
        needs_person: bool = is_asking or bool(pause and pause.needs_person)

        return {
            'reason': text,
            'reason_class': 'warn' if needs_person else 'muted',
            'run_title': say('Answer') if is_asking else say('Show'),
        }

    def _generate_schedule_cells(self, profile_id: str) -> dict:
        """
        Generate the second line of a profile that warms up by itself.
        """
        schedule: WarmUpSchedule | None = self.state.warm_up_planner.find(
            profile_id,
        )
        if not schedule or not schedule.next_at:
            return {}

        return {
            'reason': say('Warms up {moment}', moment=self.formatter.at(schedule.next_at)),
            'reason_class': 'muted',
            'schedule_title': say('Change'),
        }

    def generate_profile_row(
        self,
        profile: Profile,
        new_profile_id: str | None,
        alike: AlikeProfiles | None = None,
        run: AiRun | None = None,
    ) -> dict:
        """
        Generate a table row of a profile, with whose device it shows when there is no other news.
        """
        row: dict = {
            'profile_id': profile.profile_id,
            'name': profile.name,
            'name_sort': self.formatter.sort_name(profile.name),
            'color': ProfileColors().determine_hex(profile),
            'notes': profile.notes,
            'browser_title': self.generate_browser_title(profile),
            'can_renew': profile.browser is BrowserKind.ABS,
            **self._generate_tag_cells(tags=profile.tags, limit=2),
            **self._generate_location_cells(profile),
            **self._generate_state_cells(profile),
        }
        is_windowless: bool = row['status_text'] == say(RUNNING_HEADLESS_TEXT)
        if alike and not row['reason']:
            row |= self._generate_alike_cells(alike)
        if run and not row['reason']:
            row |= self._generate_run_cells(
                run=run,
                is_windowless=is_windowless,
            )
        warm_up: WarmUpRun | None = self.state.find_warm_up(
            profile.profile_id,
        )
        if warm_up and not row['reason']:
            row |= self.warm_up_words.generate_cells(warm_up)
        if not row['reason']:
            row |= self._generate_update_cells(profile.profile_id)
        agent_text: str = self.state.find_agent_text(profile.profile_id)
        if agent_text and not row['reason']:
            row |= {'reason': agent_text, 'reason_class': 'accent'}
        if is_windowless and not row['reason']:
            row |= {'reason': row['status_text'], 'reason_class': 'muted'}
        if not row['reason']:
            row |= self._generate_schedule_cells(profile.profile_id)
        if profile.throwaway:
            problem: str = self.state.find_problem(profile.profile_id)
            is_crashed: bool = problem == BROWSER_CRASHED_TEXT
            row['vanish_text'] = say(
                CRASHED_THROWAWAY_NOTE if is_crashed else THROWAWAY_NOTE,
            )
        row |= self._generate_repair_cells(profile=profile, row=row)
        row_classes: list[str] = []
        if row['reason'] or profile.throwaway or 'is_repair_offered' in row:
            row_classes.append('row-tall')
        if profile.profile_id == new_profile_id:
            row_classes.append('row-new')
        row['row_class'] = ' '.join(row_classes)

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

        checked: str = self.formatter.age(
            max(report.checked_at for report in reports),
        )
        cells: dict = {
            'location_text': '',
            'check_text': say('Works · {checked}', checked=checked),
            'check_class': '',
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
        Generate the last check of a proxy: '234 ms · 5 min', 'Failed · 2 min'.
        """
        if not entry.check:
            return {
                'check_text': say('Not checked'),
                'check_class': 'muted',
                'last_check_sort': 10**7,
            }

        checked: str = self.formatter.age(entry.check.checked_at)
        if not entry.check.is_ok:
            return {
                'check_text': say('Failed · {checked}', checked=checked),
                'check_class': 'bad',
                'last_check_sort': 10 ** 6,
            }

        latency_ms: int = entry.check.latency_ms or 0

        return {
            'check_text': say(
                '{latency_ms} ms · {checked}',
                latency_ms=latency_ms,
                checked=checked,
            )
            if latency_ms
            else say('Works · {checked}', checked=checked),
            'check_class': 'warn' if latency_ms > 3000 else '',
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
            'country_code': child.country_code,
            'city': child.city,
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

        checked: str = self.formatter.age(child.checked_at)
        if child.is_alive:
            return {'check_text': say('Works · {checked}', checked=checked)}

        return {
            'check_text': say('Failed · {checked}', checked=checked),
            'check_class': 'bad',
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
            'used_by_count': len(profiles),
            'checking': entry.proxy_id in self.state.checking_proxy_ids,
            'row_class': 'row-tall' if reasons else '',
            **self._generate_tag_cells(
                tags=entry.tags,
                limit=0 if entry.label else 2,
            ),
            **self._generate_place_cells(entry),
            **self._generate_check_cells(entry),
            **self._generate_session_cells(entry=entry, profiles=profiles),
        }
        if row['checking']:
            # A known place stays: the text beside it is cut to 'Chec…'.
            has_place: bool = bool(entry.check and entry.check.geo)
            row |= {
                'location_text': '' if has_place else say('Checking…'),
                'location_class': 'muted',
            }
        elif entry.check and not entry.check.is_ok:
            # The column 'Last check' says 'Failed' already, the reason needs the room.
            reason: str = self.formatter.proxy_error(entry.check.error)
            row['location_text'] = Formatter.upper_start(reason)

        return row
