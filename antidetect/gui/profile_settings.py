from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from functools import partial
from operator import attrgetter
from typing import NamedTuple
from urllib.parse import urlsplit

from nicegui import ui

from antidetect.ai.structures import AiRun, AiTask
from antidetect.cookie_jar import CookieJar
from antidetect.extensions import ExtensionCatalog
from antidetect.gui.constants import START_PAGE_TITLE_BY_KIND
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say
from antidetect.gui.run_words import RunWords
from antidetect.gui.state import GuiState
from antidetect.gui.structures import SettingText
from antidetect.login_vault import VAULT_ERRORS
from antidetect.store import Store
from antidetect.structures import (
    CookieCount,
    Extension,
    HistoryEvent,
    HistoryEventKind,
    Profile,
    SiteLogin,
    StartPageKind,
)
from antidetect.warm_up.structures import DeedCounts, WarmUpSchedule


class SettingWords:
    """
    Words of the closed rows of settings on the page of a profile.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state
        self.store: Store = state.manager.store
        self.jar: CookieJar = state.manager.cookie_jar
        self.extensions: ExtensionCatalog = ExtensionCatalog(self.store)
        self.run_words: RunWords = RunWords(state.ai)
        self.formatter: Formatter = Formatter()

    @staticmethod
    def find_host(url: str) -> str:
        """
        Return the site of an address: 'https://www.shop.example/cart' -> 'shop.example'.
        """
        return (urlsplit(url).hostname or url).removeprefix('www.')

    def list_logins(self, profile: Profile) -> list[SiteLogin]:
        """
        Return the accounts that a profile may use, none while the file with them cannot be read.
        """
        try:
            return self.state.manager.logins.list_for_profile(profile)

        except VAULT_ERRORS:
            return []

    def list_tasks(self, profile: Profile) -> list[AiTask]:
        """
        Return the tasks of the AI that work in a profile, the last used first.
        """
        return [
            task
            for task in self.state.ai.list_tasks()
            if profile.profile_id in task.row_ids
        ]

    def find_run(self, task: AiTask, profile: Profile) -> AiRun | None:
        """
        Return the last run of a task in a profile.
        """
        runs: list[AiRun] = [
            run
            for run in self.state.ai.run_by_id.values()
            if run.task_id == task.task_id
            and run.profile_id == profile.profile_id
        ]

        return max(runs, key=attrgetter('created_at'), default=None)

    def _describe_logins(self, profile: Profile) -> SettingText:
        """
        Describe the accounts: 'shop.example, mail.example' with '2 logins, 1 with a 2FA code'.
        """
        logins: list[SiteLogin] = self.list_logins(profile)
        if not logins:
            return SettingText(text=say('None'), tone='muted')

        sites: list[str] = list(dict.fromkeys(login.site for login in logins))
        notes: list[str] = [say('{count} logins', count=len(logins))]
        code_count: int = sum(bool(login.two_factor) for login in logins)
        if code_count:
            notes.append(say('{count} with a 2FA code', count=code_count))

        return SettingText(text=', '.join(sites), note=', '.join(notes))

    def _describe_pages(self, profile: Profile) -> SettingText:
        """
        Describe what the browser opens: 'shop.example, mail.example' with '2 saved tabs'.
        """
        has_tabs: bool = self.store.settings.restore_tabs and bool(profile.tabs)
        urls: list[str] = profile.tabs if has_tabs else profile.start_urls
        if not urls:
            kind: StartPageKind = self.store.settings.start_page

            return SettingText(text=say(START_PAGE_TITLE_BY_KIND[kind]))

        sites: list[str] = list(dict.fromkeys(map(self.find_host, urls)))
        note: str = say('{count} start pages', count=len(urls))
        if has_tabs:
            note = say('{count} saved tabs', count=len(urls))

        return SettingText(text=', '.join(sites), note=note)

    def _describe_extensions(self, profile: Profile) -> SettingText:
        """
        Describe the extensions: 'Ad Blocker 3.0, Wallet 1.2' with '1 in every profile'.
        """
        extensions: list[Extension] = self.extensions.list_extensions()
        names: set[str] = self.extensions.list_names(
            profile=profile,
            extensions=extensions,
        )
        if not names:
            return SettingText(text=say('None'), tone='muted')

        loaded: list[Extension] = [
            extension
            for extension in extensions
            if extension.name in names
        ]
        titles: list[str] = [
            f'{extension.title} {extension.version}'.strip()
            for extension in loaded
        ]
        missing: set[str] = names - {extension.name for extension in loaded}
        shared_count: int = sum(extension.is_shared for extension in loaded)
        note: str = ''
        if shared_count:
            note = say('{count} in every profile', count=shared_count)

        return SettingText(text=', '.join([*titles, *sorted(missing)]), note=note)

    def _describe_cookies(self, profile: Profile) -> SettingText:
        """
        Describe the cookies of a closed profile: '1204 cookies' with '86 sites'.
        """
        if self.state.manager.is_open(profile.profile_id):
            return SettingText(text=say('Counted when the profile is closed'), tone='muted')

        count: CookieCount | None = self.jar.count_cookies(profile)
        if not count:
            return SettingText(text=say('Not known yet'), tone='muted')

        if not count.cookies:
            return SettingText(text=say('None'), tone='muted')

        return SettingText(
            text=say('{count} cookies', count=count.cookies),
            note=say('{count} sites', count=count.sites),
        )

    def describe_plan(self, profile: Profile) -> str:
        """
        Describe the planned warm-ups of a profile: 'Mon, Wed, Fri at 09:00', empty without them.
        """
        schedule: WarmUpSchedule | None = self.state.warm_up_planner.find(
            profile.profile_id,
        )
        if not schedule or not schedule.is_on:
            return ''

        return self.formatter.plan(schedule.plan)

    def list_next_warm_ups(self, profile: Profile) -> list[str]:
        """
        Return when a profile warms up by itself the next time, none without a plan.
        """
        schedule: WarmUpSchedule | None = self.state.warm_up_planner.find(
            profile.profile_id,
        )
        if not schedule or not schedule.next_at:
            return []

        return [say('Next time: {moment}', moment=Formatter.at(schedule.next_at))]

    def _describe_warm_up(
        self,
        profile: Profile,
        events: list[HistoryEvent],
    ) -> SettingText:
        """
        Describe the last warm-up and the plan: 'yesterday', '6 searches, 9 sites'.
        """
        plan_text: str = self.describe_plan(profile)
        warm_ups: list[HistoryEvent] = [
            event
            for event in events
            if event.event is HistoryEventKind.WARMED_UP
        ]
        last: HistoryEvent | None = max(
            warm_ups,
            key=attrgetter('at'),
            default=None,
        )
        if not last:
            return SettingText(
                text=plan_text or say('Not warmed up yet'),
                tone='' if plan_text else 'muted',
            )

        counts: DeedCounts = DeedCounts(
            searches=last.search_count,
            sites=last.site_count,
            videos=last.video_count,
        )

        return SettingText(
            text=self.formatter.ago(last.at),
            note=' · '.join(filter(None, [Formatter.deeds(counts), plan_text])),
        )

    def describe_task(self, task: AiTask, profile: Profile) -> str:
        """
        Describe a task in a profile: 'Success · 5 min ago · Starts tomorrow at 09:00'.
        """
        parts: list[str] = []
        run: AiRun | None = self.find_run(task=task, profile=profile)
        if run:
            seen_at: datetime = (
                run.entries[-1].created_at if run.entries else run.created_at
            )
            parts += [
                self.run_words.describe(run)[0],
                self.formatter.ago(seen_at),
            ]
        next_at: datetime | None = task.planned.next_at
        if next_at:
            parts.append(say('Starts {moment}', moment=Formatter.at(next_at)))

        return ' · '.join(parts) or say('Not started')

    def _describe_tasks(self, profile: Profile) -> SettingText:
        """
        Describe the tasks of the AI: 'Compare prices' with 'Success · 5 min ago'.
        """
        tasks: list[AiTask] = self.list_tasks(profile)
        if not tasks:
            return SettingText(text=say('None'), tone='muted')

        return SettingText(
            text=', '.join(task.title for task in tasks[:3]),
            note=self.describe_task(task=tasks[0], profile=profile),
        )

    @staticmethod
    def _describe_switch(title: str, is_on: bool) -> str:
        """
        Describe a switch: 'CDP port: off'.
        """
        state: str = say('state|On') if is_on else say('state|Off')

        return say(
            '{title}: {details}',
            title=title,
            details=Formatter.lower_start(state),
        )

    def _describe_window(self, profile: Profile) -> SettingText:
        """
        Describe the window: '1280 × 800', 'Save memory: off'.
        """
        size: str = say('Any size')
        if profile.window_width and profile.window_height:
            size = f'{profile.window_width} × {profile.window_height}'

        return SettingText(
            text=size,
            note=self._describe_switch(title=say('Save memory'), is_on=profile.lean),
        )

    def _describe_keys(self, profile: Profile) -> SettingText:
        """
        Describe what scripts use: 'CDP port: off', 'Fingerprint number: 759954484'.
        """
        return SettingText(
            text=say(
                '{title}: {details}',
                title=say('Fingerprint number'),
                details=profile.seed,
            ),
            note=self._describe_switch(title=say('CDP port'), is_on=profile.cdp),
        )

    def describe(
        self,
        profile: Profile,
        events: list[HistoryEvent],
    ) -> dict[str, SettingText]:
        """
        Describe every row by its name.
        """
        return {
            'logins': self._describe_logins(profile),
            'pages': self._describe_pages(profile),
            'extensions': self._describe_extensions(profile),
            'cookies': self._describe_cookies(profile),
            'warm_up': self._describe_warm_up(profile=profile, events=events),
            'tasks': self._describe_tasks(profile),
            'window': self._describe_window(profile),
            'developers': self._describe_keys(profile),
        }


class SettingRow(NamedTuple):
    """
    Elements of a row of settings.
    """
    button: ui.element
    body: ui.element
    text_label: ui.label
    note_label: ui.label


class SettingRows:
    """
    Rows that say what is inside and open in place, one at a time.
    """

    def __init__(self, on_open: Callable[[str], object]):
        self.on_open: Callable[[str], object] = on_open
        self.row_by_name: dict[str, SettingRow] = {}
        self.opened_name: str = ''

    def _show_opened(self):
        """
        Show the body of the open row alone.
        """
        for name, row in self.row_by_name.items():
            is_opened: bool = name == self.opened_name
            row.body.set_visibility(is_opened)
            row.button.props['aria-expanded'] = str(is_opened).lower()
            row.button.update()

    def open_row(self, name: str):
        """
        Open a row and close the others, no name closes them all.
        """
        if name == self.opened_name:
            return

        self.opened_name = name
        self._show_opened()
        if name:
            self.on_open(name)

    def _toggle(self, name: str):
        """
        Open a row or close the open one.
        """
        self.open_row('' if name == self.opened_name else name)

    @contextmanager
    def add(self, name: str, title: str) -> Iterator[None]:
        """
        Add a row and open its body for the fields.
        """
        with ui.element('div').classes('setting') as setting:
            setting.props['data-setting'] = name
            with ui.element('button').classes('setting-head') as button:
                button.props('type=button aria-expanded=false')
                ui.label(title).classes('setting-title')
                with ui.element('span').classes('setting-words'):
                    text_label: ui.label = ui.label().classes('cut')
                    note_label: ui.label = ui.label().classes('hint cut')
                ui.icon('sym_o_chevron_right')
            with ui.element('div').classes('setting-body') as body:
                yield
        button.on('click', partial(self._toggle, name))
        body.set_visibility(False)
        self.row_by_name[name] = SettingRow(
            button=button,
            body=body,
            text_label=text_label,
            note_label=note_label,
        )

    def show(self, text_by_name: dict[str, SettingText]):
        """
        Show what the closed rows say.
        """
        for name, setting in text_by_name.items():
            row: SettingRow = self.row_by_name[name]
            row.text_label.set_text(setting.text)
            row.text_label.classes(replace=f'cut {setting.tone}'.strip())
            row.note_label.set_text(setting.note)
