import hashlib
import json
import os
from collections.abc import Callable
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path

from loguru import logger
from pydantic import JsonValue, ValidationError

from antidetect.browser import ChromeSetup
from antidetect.constants import (
    BROWSER_SHORT_TITLE_BY_KIND,
    HISTORY_FILE,
    PROFILE_FILE,
)
from antidetect.device import DeviceCatalog
from antidetect.store import Store
from antidetect.structures import (
    BrowserKind,
    DevicePreset,
    FingerprintPlatform,
    GeoInfo,
    HistoryChange,
    HistoryChangeCode,
    HistoryEvent,
    HistoryEventKind,
    LastOpen,
    LaunchPlan,
    Profile,
    ProxyCheck,
    StickyExit,
    utc_now,
)
from antidetect.warm_up.structures import DeedCounts


class ProfileHistory:
    """
    Events of each profile with what sites saw, in profiles/<id>/history.jsonl.
    """

    def __init__(self, store: Store):
        self.store: Store = store
        self.max_count: int = 200
        self.max_age: timedelta = timedelta(days=90)
        self.tail_size: int = 16 * 1024
        self.last_open_by_id: dict[str, LastOpen] = {}

    def _determine_path(self, profile_id: str) -> Path:
        """
        Return the history file of a profile.
        """
        return self.store.profiles_path / profile_id / HISTORY_FILE

    def _find_ip_change(self, profile_id: str, geo: GeoInfo) -> bool | None:
        """
        Find if a check of the same exit said that its IP changes with each request.
        """
        profile: Profile = self.store.get_profile(profile_id)
        last_exit: StickyExit | None = profile.sticky_exit
        if not last_exit or last_exit.geo != geo:
            return None

        return last_exit.ip_changes

    @staticmethod
    def _generate_fingerprint_mark(profile: Profile, setup: ChromeSetup) -> str:
        """
        Generate a short mark of what makes the fingerprint of abs: '5f1c09ab'.
        """
        platform: FingerprintPlatform | None = setup.determine_device_platform(
            profile,
        )
        traits: list[JsonValue] = [
            profile.seed,
            profile.fingerprint_config,
            platform,
        ]
        if platform:
            device: DevicePreset = DeviceCatalog().determine_device(
                profile=profile,
                platform=platform,
            )
            traits += [
                device.gpu_renderer,
                device.hardware_concurrency,
                device.device_memory,
                device.screen_width,
                device.screen_height,
            ]
        traits_text: str = json.dumps(traits, sort_keys=True)

        return hashlib.sha256(traits_text.encode()).hexdigest()[:8]

    @staticmethod
    def _find_exit_change(
        event: HistoryEvent,
        last: HistoryEvent,
    ) -> HistoryChange | None:
        """
        Find another country, or the IP of this computer after a proxy and the other way round.
        """
        if not last.geo and event.geo:
            return HistoryChange(
                code=HistoryChangeCode.PROXY,
                before='your own IP',
            )

        if not last.geo:
            return None

        before: str = f'{last.geo.country_code} {last.geo.city or ""}'.strip()
        if event.has_proxy is False:
            return HistoryChange(code=HistoryChangeCode.OWN_IP, before=before)

        if event.geo and event.geo.is_moved_from(last.geo):
            return HistoryChange(code=HistoryChangeCode.COUNTRY, before=before)

        return None

    @staticmethod
    def _find_device_change(
        event: HistoryEvent,
        last: HistoryEvent,
    ) -> HistoryChange | None:
        """
        Find another device, or another fingerprint of the same one.
        """
        is_same: bool = event.fingerprint == last.fingerprint
        # A later version can name the same device in another way: 'Desktop · Ryzen 7 7700'.
        is_renamed: bool = is_same and event.fingerprint is not None
        if event.device != last.device and not is_renamed:
            return HistoryChange(
                code=HistoryChangeCode.DEVICE,
                before=last.device,
            )

        if is_same or event.browser is not last.browser:
            return None

        return HistoryChange(code=HistoryChangeCode.FINGERPRINT)

    @staticmethod
    def _find_window_change(
        event: HistoryEvent,
        last: HistoryEvent,
    ) -> HistoryChange | None:
        """
        Find a start without a window after one with it and the other way round.
        """
        if event.headless is last.headless:
            return None

        is_screen_same: bool = (
            event.screen_width == last.screen_width
            and event.screen_height == last.screen_height
        )
        # Without a window Chrome and Chromium show a drawn monitor, before version 136 of 800×600.
        if event.browser is BrowserKind.ABS and is_screen_same:
            return None

        return HistoryChange(
            code=HistoryChangeCode.WINDOW,
            before='no window' if last.headless else 'a window',
        )

    @staticmethod
    def _find_extension_change(
        event: HistoryEvent,
        last: HistoryEvent,
    ) -> HistoryChange | None:
        """
        Find another set of extensions.
        """
        if event.extension_names == last.extension_names:
            return None

        return HistoryChange(
            code=HistoryChangeCode.EXTENSIONS,
            before=', '.join(last.extension_names) or 'no extensions',
        )

    @staticmethod
    def _find_browser_change(
        event: HistoryEvent,
        last: HistoryEvent,
    ) -> HistoryChange | None:
        """
        Find another browser.
        """
        if event.browser is last.browser:
            return None

        return HistoryChange(
            code=HistoryChangeCode.BROWSER,
            before=BROWSER_SHORT_TITLE_BY_KIND[last.browser],
        )

    @staticmethod
    def find_last_start(events: list[HistoryEvent]) -> HistoryEvent | None:
        """
        Find the last start among events.
        """
        for event in reversed(events):
            if event.event is HistoryEventKind.STARTED:
                return event

        return None

    @staticmethod
    def find_last_exit(events: list[HistoryEvent]) -> HistoryEvent | None:
        """
        Find the last event that says which IP sites saw, a dead proxy opens no pages.
        """
        for event in reversed(events):
            if event.geo or event.has_proxy is False:
                return event

        return None

    def _find_changes(
        self,
        event: HistoryEvent,
        events: list[HistoryEvent],
    ) -> list[HistoryChange]:
        """
        Find what sites see changed since the events before.
        """
        changes: list[HistoryChange | None] = []
        last_exit: HistoryEvent | None = self.find_last_exit(events)
        if last_exit:
            changes.append(self._find_exit_change(event=event, last=last_exit))
        last_start: HistoryEvent | None = self.find_last_start(events)
        if last_start and event.event is HistoryEventKind.STARTED:
            changes += [
                self._find_device_change(event=event, last=last_start)
                or self._find_window_change(event=event, last=last_start),
                self._find_browser_change(event=event, last=last_start),
                self._find_extension_change(event=event, last=last_start),
            ]

        return [change for change in changes if change]

    @staticmethod
    def _parse_events(text: str) -> list[HistoryEvent]:
        """
        Parse lines such as '{"event": "reset", "at": "2026-12-22T14:02:11Z"}'.
        """
        events: list[HistoryEvent] = []
        # Workaround: splitlines() cuts at U+2028 too, and JSON has it in a string as it is.
        for line in text.split('\n'):
            if not line:
                continue

            try:
                events.append(HistoryEvent.model_validate_json(line))

            except ValidationError as error:
                logger.warning(
                    'History line not read',
                    errors=error.errors(include_input=False, include_url=False),
                )
                continue

        return events

    def _read_events(self, path: Path) -> list[HistoryEvent]:
        """
        Read the events of a profile, oldest first.
        """
        try:
            text: str = path.read_text(encoding='utf-8', errors='replace')

        except FileNotFoundError:
            return []

        return self._parse_events(text)

    @staticmethod
    def _determine_worth(event: HistoryEvent) -> int:
        """
        Return how long an event stays above the limit, 0 goes first.
        """
        if event.changes or event.event in {
            HistoryEventKind.COOKIES_IMPORTED,
            HistoryEventKind.VISITS_IMPORTED,
            HistoryEventKind.RESET,
        }:
            return 2

        return int(event.event in {
            HistoryEventKind.STARTED,
            HistoryEventKind.WARMED_UP,
        })

    def _trim(self, events: list[HistoryEvent]) -> list[HistoryEvent]:
        """
        Drop old events and those above the limit, but not what the next start is compared with.
        """
        last_start: HistoryEvent | None = self.find_last_start(events)
        last_exit: HistoryEvent | None = self.find_last_exit(events)
        last_places: set[int] = {
            place
            for place, event in enumerate(events)
            if event is last_start or event is last_exit
        }
        oldest_at: datetime = utc_now() - self.max_age
        fresh_places: list[int] = [
            place
            for place, event in enumerate(events)
            if event.at > oldest_at or place in last_places
        ]
        fresh_places.sort(
            key=lambda place: (
                place in last_places,
                self._determine_worth(events[place]),
                place,
            ),
        )
        kept_places: list[int] = fresh_places[-self.max_count:]

        return [events[place] for place in sorted(kept_places)]

    def _change(
        self,
        profile_id: str,
        change: Callable[[list[HistoryEvent]], None],
    ):
        """
        Change the events of a profile, a failed write stops no browser.
        """
        path: Path = self._determine_path(profile_id)
        try:
            with self.store.lock_profiles():
                # A deletion takes 'profile.json' first: the folder must not come back.
                if not path.with_name(PROFILE_FILE).exists():
                    return

                events: list[HistoryEvent] = self._read_events(path)
                change(events)
                lines: list[str] = [
                    event.model_dump_json(exclude_none=True)
                    for event in self._trim(events)
                ]
                self.store.write_atomic(path=path, text='\n'.join([*lines, '']))

        except Exception:
            logger.exception('History not saved', profile_id=profile_id)

    def _append(self, event: HistoryEvent, events: list[HistoryEvent]):
        """
        Append an event with what changed since the ones before.
        """
        event.changes = self._find_changes(event=event, events=events)
        events.append(event)

    def _append_exit(self, event: HistoryEvent, events: list[HistoryEvent]):
        """
        Append an exit that sites have not seen since the last start.
        """
        seen_events: list[HistoryEvent] = [
            seen_event
            for seen_event in events
            if seen_event.has_proxy
        ]
        if seen_events:
            last: HistoryEvent = seen_events[-1]
            is_seen: bool = bool(last.geo and last.geo.ip == event.geo.ip)
            if is_seen or last.ip_changes:
                return

        self._append(event=event, events=events)

    @staticmethod
    def _mark_stopped(started_at: datetime, events: list[HistoryEvent]):
        """
        Save the stop in the event of its start.
        """
        for event in events:
            if event.at == started_at:
                event.stopped_at = utc_now()

    def list_events(self, profile_id: str) -> list[HistoryEvent]:
        """
        Return the events of a profile, newest first.
        """
        return self._read_events(self._determine_path(profile_id))[::-1]

    def _read_last_open(self, path: Path) -> HistoryEvent | None:
        """
        Read the last start from the end of a history file, the cut line before it is left out.
        """
        with path.open('rb') as file:
            file.seek(max(path.stat().st_size - self.tail_size, 0))
            text: str = file.read().decode(encoding='utf-8', errors='replace')
        for line in reversed(text.split('\n')):
            if not line.startswith('{') or '"started"' not in line:
                continue

            events: list[HistoryEvent] = self._parse_events(line)
            event: HistoryEvent | None = self.find_last_start(events)
            if event:
                return event

        return None

    def find_last_open(self, profile_id: str) -> HistoryEvent | None:
        """
        Find the last start of a profile, a file is read again only after a change.
        """
        path: Path = self._determine_path(profile_id)
        try:
            file_state: os.stat_result = path.stat()
            known: LastOpen | None = self.last_open_by_id.get(profile_id)
            # Workaround: two writes within 15.6 ms have one time on Windows.
            if (
                known is None
                or known.changed_at_ns != file_state.st_mtime_ns
                or known.size_bytes != file_state.st_size
            ):
                known = LastOpen(
                    changed_at_ns=file_state.st_mtime_ns,
                    size_bytes=file_state.st_size,
                    event=self._read_last_open(path),
                )
                self.last_open_by_id[profile_id] = known

        except OSError:
            return None

        return known.event

    def add_start(
        self,
        plan: LaunchPlan,
        proxy_check: ProxyCheck | None,
        browser_version: str,
        started_at: datetime,
    ):
        """
        Add what sites see from this start on.
        """
        setup: ChromeSetup = ChromeSetup(plan.settings)
        profile: Profile = plan.profile
        event: HistoryEvent = HistoryEvent(
            event=HistoryEventKind.STARTED,
            at=started_at,
            browser=profile.browser,
            browser_version=browser_version,
            headless=plan.headless,
            device=setup.generate_device_title(profile),
            has_proxy=bool(plan.proxy),
            # A folder of Linux can have a name that is not UTF-8: 'caf\udce9' -> 'caf?'.
            extension_names=sorted(
                Path(path).name.encode(errors='replace').decode()
                for path in plan.extension_paths
            ),
        )
        if setup.is_identity_enabled(profile):
            event.fingerprint = self._generate_fingerprint_mark(
                profile=profile,
                setup=setup,
            )
        if plan.screen and not plan.host_display:
            event.screen_width, event.screen_height = plan.screen
        elif plan.headless_display:
            event.screen_width = plan.headless_display.width
            event.screen_height = plan.headless_display.height
        if proxy_check and proxy_check.is_ok:
            event.geo = proxy_check.geo
            event.ip_changes = self._find_ip_change(
                profile_id=profile.profile_id,
                geo=proxy_check.geo,
            )
        self._change(
            profile_id=profile.profile_id,
            change=partial(self._append, event),
        )

    def add_exit(self, profile_id: str, geo: GeoInfo):
        """
        Add another exit IP of a running profile.
        """
        event: HistoryEvent = HistoryEvent(
            event=HistoryEventKind.EXIT_CHANGED,
            at=utc_now(),
            has_proxy=True,
            geo=geo,
        )
        self._change(
            profile_id=profile_id,
            change=partial(self._append_exit, event),
        )

    def add_cookies(self, profile_id: str, cookie_count: int):
        """
        Add an import of cookies.
        """
        event: HistoryEvent = HistoryEvent(
            event=HistoryEventKind.COOKIES_IMPORTED,
            at=utc_now(),
            cookie_count=cookie_count,
        )
        self._change(
            profile_id=profile_id,
            change=partial(self._append, event),
        )

    def add_visits(self, profile_id: str, visit_count: int):
        """
        Add an import of browsing history.
        """
        event: HistoryEvent = HistoryEvent(
            event=HistoryEventKind.VISITS_IMPORTED,
            at=utc_now(),
            visit_count=visit_count,
        )
        self._change(
            profile_id=profile_id,
            change=partial(self._append, event),
        )

    def add_warm_up(
        self,
        profile_id: str,
        counts: DeedCounts,
        cookie_count: int,
    ):
        """
        Add a warm-up that has ended.
        """
        event: HistoryEvent = HistoryEvent(
            event=HistoryEventKind.WARMED_UP,
            at=utc_now(),
            search_count=counts.searches,
            site_count=counts.sites,
            video_count=counts.videos,
            cookie_count=cookie_count,
        )
        self._change(
            profile_id=profile_id,
            change=partial(self._append, event),
        )

    def add_reset(self, profile_id: str):
        """
        Add a reset of the browser data.
        """
        event: HistoryEvent = HistoryEvent(
            event=HistoryEventKind.RESET,
            at=utc_now(),
        )
        self._change(
            profile_id=profile_id,
            change=partial(self._append, event),
        )

    def add_stop(self, profile_id: str, started_at: datetime):
        """
        Add when the browser of a start closed.
        """
        self._change(
            profile_id=profile_id,
            change=partial(self._mark_stopped, started_at),
        )
