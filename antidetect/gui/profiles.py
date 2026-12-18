import asyncio
from collections.abc import Callable
from functools import partial

from nicegui import ui
from nicegui.events import GenericEventArguments, ValueChangeEventArguments

from antidetect.browser import BrowserUnavailableError
from antidetect.gui.browser_picker import BrowserDownload
from antidetect.gui.constants import (
    BROWSER_TITLE_BY_KIND,
    BULK_BAR_CLASSES,
    BULK_START_CONCURRENCY,
    LAST_STARTED_SLOT,
    NO_MATCHES_SLOT,
    PROFILE_ACTIONS_SLOT,
    PROFILE_COLUMNS,
    PROFILE_NAME_SLOT,
    PROFILE_PROXY_SLOT,
    REFRESH_INTERVAL_S,
    TABLE_PAGE_SIZE,
    TABLE_PROPS,
)
from antidetect.gui.editor import ProfileEditor
from antidetect.gui.fingerprint import FreshStartDialog
from antidetect.gui.formatter import Formatter
from antidetect.gui.proxies import ProxyActions
from antidetect.gui.state import GuiState
from antidetect.launcher import LAUNCH_ERRORS, BrowserSession
from antidetect.manager import ProfileAlreadyRunningError, RuntimeState
from antidetect.store import Store
from antidetect.structures import (
    BrowserKind,
    GeoInfo,
    Profile,
    ProfileStatus,
    Proxy,
    ProxyEntry,
)

STATUS_LOOK_BY_STATUS: dict[ProfileStatus, tuple[str, str, str]] = {
    ProfileStatus.RUNNING: ('circle', 'positive', 'Running'),
    ProfileStatus.STOPPED: ('radio_button_unchecked', 'grey-6', 'Stopped'),
    ProfileStatus.STARTING: ('circle', 'warning', 'Starting'),
    ProfileStatus.FAILED: ('error', 'negative', 'Failed to start'),
}


class ProfilesPage:
    """
    Profiles table with search, tag filter, bulk actions and the editor.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state
        self.store: Store = state.manager.store
        self.formatter: Formatter = Formatter()
        self.proxy_actions: ProxyActions = ProxyActions(state)
        self.editor: ProfileEditor = ProfileEditor(
            state=state,
            on_saved=self.refresh,
            on_start=self.start_profile,
        )
        self.search: str = ''
        self.tag_filter: list[str] = []
        self.seen_version: int = -1
        self.table: ui.table | None = None
        self.summary_label: ui.label | None = None
        self.tag_select: ui.select | None = None
        self.bulk_bar: ui.row | None = None
        self.empty_box: ui.column | None = None
        self.content_box: ui.column | None = None

    def _generate_proxy_cells(self, profile: Profile) -> dict:
        """
        Generate the proxy and location cells of a row.
        """
        if not profile.proxy_id:
            return {'proxy_title': '', 'proxy_sort': ''}

        entry: ProxyEntry = self.store.get_proxy(profile.proxy_id)
        proxy: Proxy = self.store.parse_proxy(entry)
        address: str = self.formatter.address(proxy)
        host: str = self.formatter.host_port(proxy)
        cells: dict[str, str] = {
            'proxy_caption': host,
            'proxy_address': address,
            'proxy_url': proxy.url,
            'copy_note': f'Copied {proxy.masked}',
            'proxy_sort': address,
        }
        if not entry.check:
            return {**cells, 'proxy_title': 'Not checked yet', 'flag': '🌐'}

        if not entry.check.geo:
            return {
                **cells,
                'proxy_title': 'Proxy check failed',
                'flag': '⚠️',
                'proxy_error': entry.check.error,
            }

        geo: GeoInfo = entry.check.geo

        return {
            **cells,
            'proxy_title': f'{self.formatter.place(geo)} · {geo.ip}',
            'proxy_caption': f'{geo.timezone} · {host}',
            'proxy_sort': f'{geo.country_code} {geo.city}',
            'flag': self.formatter.flag(geo.country_code),
            'proxy_stale': not entry.check.is_ok,
            'proxy_error': entry.check.error,
        }

    def _generate_row(self, profile: Profile) -> dict:
        """
        Generate a table row of a profile.
        """
        runtime: RuntimeState = self.state.manager.determine_state(
            profile.profile_id,
        )
        icon, color, status_text = STATUS_LOOK_BY_STATUS[runtime.status]
        session: BrowserSession | None = runtime.session
        error: str = runtime.error
        last_started_sort: str = ''
        if profile.last_started_at:
            last_started_sort = profile.last_started_at.isoformat()
        cdp_path: str = ''
        if session and session.cdp_url:
            cdp_path = f'/cdp/{profile.profile_id}'
        running_for: str = ''
        if session:
            running_for = self.formatter.uptime(session.started_at)
        has_data: bool = self.store.has_browser_data(profile)
        is_starting: bool = runtime.status is ProfileStatus.STARTING
        renew_hint: str = ''
        if profile.browser is not BrowserKind.ABS:
            renew_hint = f'Real device of {BROWSER_TITLE_BY_KIND[profile.browser]}'
        reset_hint: str = '' if has_data else 'No browser data yet'
        if is_starting:
            renew_hint = 'Starting…'
            reset_hint = 'Starting…'
        row: dict = {
            'profile_id': profile.profile_id,
            'name': profile.name,
            'browser': profile.browser.value,
            'can_renew': not renew_hint,
            'renew_hint': renew_hint,
            'can_reset': not reset_hint,
            'reset_hint': reset_hint,
            'notes': profile.notes,
            'tags': profile.tags,
            'status': runtime.status.value,
            'status_icon': icon,
            'status_color': color,
            'status_text': f'{status_text}: {error}' if error else status_text,
            'error': error,
            'browser_title': BROWSER_TITLE_BY_KIND[profile.browser],
            'last_started': self.formatter.ago(profile.last_started_at),
            'last_started_sort': last_started_sort,
            'running_for': running_for,
            'cdp_path': cdp_path,
        }
        row.update(self._generate_proxy_cells(profile))

        return row

    def _generate_search_text(self, profile: Profile) -> str:
        """
        Generate the text the search looks in: names, tags, the proxy and its location.
        """
        parts: list[str] = [profile.name, profile.notes, *profile.tags]
        entry: ProxyEntry | None = self.store.proxy_by_id.get(profile.proxy_id or '')
        if entry:
            proxy: Proxy = self.store.parse_proxy(entry)
            parts += [entry.label, self.formatter.address(proxy)]
        if entry and entry.check and entry.check.geo:
            geo: GeoInfo = entry.check.geo
            parts += [geo.ip, geo.country_code, geo.city or '', geo.timezone]

        return ' '.join(parts).casefold()

    def _is_shown(self, profile: Profile) -> bool:
        """
        Check the profile against the search and the tag filter.
        """
        if self.tag_filter and not set(self.tag_filter) & set(profile.tags):
            return False

        needle: str = self.search.strip().casefold()
        if not needle:
            return True

        return needle in self._generate_search_text(profile)

    def _show_bulk_bar(self):
        """
        Show the bulk actions while rows are selected.
        """
        self.bulk_bar.set_visibility(bool(self.table.selected))

    def _list_selected_ids(self) -> list[str]:
        """
        Return ids of the selected rows.
        """
        return [row['profile_id'] for row in self.table.selected]

    def _show_pagination(self):
        """
        Show the page switcher only when the rows do not fit on one page.
        """
        if len(self.table.rows) > TABLE_PAGE_SIZE:
            self.table.props(remove='hide-pagination')
        else:
            self.table.props('hide-pagination')

    def refresh(self):
        """
        Redraw the table, the counters and the tag filter.
        """
        profiles: list[Profile] = self.store.list_profiles()
        running_count: int = sum(
            1
            for profile in profiles
            if self.state.manager.is_running(profile.profile_id)
        )
        self.summary_label.set_text(
            f'{len(profiles)} profiles · {running_count} running',
        )
        tags: list[str] = sorted(
            {tag for profile in profiles for tag in profile.tags},
        )
        self.tag_select.set_options(
            tags,
            value=[tag for tag in self.tag_filter if tag in tags],
        )
        self.table.rows = [
            self._generate_row(profile)
            for profile in profiles
            if self._is_shown(profile)
        ]
        self.empty_box.set_visibility(not profiles)
        self.content_box.set_visibility(bool(profiles))
        self._show_bulk_bar()
        self._show_pagination()

    def _refresh_if_changed(self):
        """
        Redraw when the shared state changed since the last redraw.
        """
        if self.state.version == self.seen_version:
            return

        self.seen_version = self.state.version
        self.refresh()

    async def _start_downloaded(self, dialog: ui.dialog, profile_id: str):
        """
        Close the download dialog and start the profile.
        """
        dialog.close()
        await self.start_profile(profile_id)

    def _offer_download(self, profile: Profile, profile_id: str):
        """
        Offer to download the missing browser of a profile and start the profile after it.
        """
        title: str = BROWSER_TITLE_BY_KIND[profile.browser]
        with ui.dialog() as dialog, ui.card().classes('q-pa-lg gap-3').style('min-width: 440px'):
            download: BrowserDownload = BrowserDownload(
                state=self.state,
                browser=profile.browser,
                on_done=lambda: self._start_downloaded(dialog=dialog, profile_id=profile_id),
            )
            ui.label(f'{title} is not downloaded yet').classes('text-h6')
            ui.label(f'{profile.name} runs on {title}. Download it and start the profile?')
            download.add_progress()
            with ui.row().classes('w-full justify-end'):
                ui.button('Cancel', on_click=dialog.close).props('flat no-caps')
                download.add_button()
        dialog.open()

    async def start_profile(self, profile_id: str):
        """
        Start a profile and report the outcome.
        """
        profile: Profile = self.store.get_profile(profile_id)
        try:
            session: BrowserSession = await self.state.manager.start(profile_id)

        except ProfileAlreadyRunningError:
            return

        except LAUNCH_ERRORS as error:
            is_missing: bool = isinstance(error, BrowserUnavailableError)
            if is_missing and self.state.can_download(profile.browser):
                self._offer_download(profile=profile, profile_id=profile_id)
                return

            ui.notify(f'{profile.name}: {error}', type='negative', multi_line=True, timeout=15000)
            return

        timezone: str = session.plan.timezone or 'system timezone'
        ui.notify(f'{profile.name} started · {timezone}', type='positive')

    async def stop_profile(self, profile_id: str):
        """
        Close the browser of a profile.
        """
        await self.state.manager.stop(profile_id)

    def clone_profile(self, profile_id: str):
        """
        Clone a profile without its browser data.
        """
        clone: Profile = self.store.clone_profile(profile_id)
        self.state.mark_changed()
        ui.notify(f'Created {clone.name}', type='positive')

    async def _delete_profiles(self, profile_ids: list[str], dialog: ui.dialog):
        """
        Stop and delete profiles.
        """
        for profile_id in profile_ids:
            await self.state.manager.stop(profile_id)
            self.store.delete_profile(profile_id)
        dialog.close()
        self.table.selected = []
        self.state.mark_changed()

    def confirm_delete(self, profile_ids: list[str]):
        """
        Ask before deleting profiles with their browser data.
        """
        names: list[str] = [
            self.store.get_profile(profile_id).name
            for profile_id in profile_ids
        ]
        title: str = f'Delete {len(names)} profiles?'
        if len(names) == 1:
            title = f'Delete {names[0]}?'
        with ui.dialog() as dialog, ui.card().classes('w-[420px]'):
            ui.label(title).classes('text-h6')
            ui.label('Cookies, history and logins are deleted from disk.').classes('text-grey-7')
            with ui.row().classes('w-full justify-end'):
                ui.button('Cancel', on_click=dialog.close).props('flat no-caps')
                ui.button(
                    'Delete',
                    color='negative',
                    on_click=lambda: self._delete_profiles(
                        profile_ids=profile_ids,
                        dialog=dialog,
                    ),
                ).props('unelevated no-caps')
        dialog.open()

    async def _start_quietly(
        self,
        semaphore: asyncio.Semaphore,
        profile_id: str,
    ) -> bool:
        """
        Start a profile when the semaphore lets it and return whether it runs.
        """
        async with semaphore:
            try:
                await self.state.manager.start(profile_id)

            except ProfileAlreadyRunningError:
                return True

            except LAUNCH_ERRORS:
                return False

        return True

    async def start_selected(self):
        """
        Start the selected profiles a few at a time and report how many run.
        """
        profile_ids: list[str] = [
            profile_id
            for profile_id in self._list_selected_ids()
            if not self.state.manager.is_running(profile_id)
        ]
        if not profile_ids:
            return

        semaphore: asyncio.Semaphore = asyncio.Semaphore(BULK_START_CONCURRENCY)
        starts = [
            self._start_quietly(semaphore=semaphore, profile_id=profile_id)
            for profile_id in profile_ids
        ]
        outcomes: list[bool] = await asyncio.gather(*starts)
        failed_count: int = outcomes.count(False)
        message: str = f'Started {len(outcomes) - failed_count} of {len(outcomes)}'
        if failed_count:
            message += ': the reasons are under the names'
        ui.notify(message, type='warning' if failed_count else 'positive')

    async def stop_selected(self):
        """
        Close the selected profiles.
        """
        for profile_id in self._list_selected_ids():
            await self.state.manager.stop(profile_id)

    def show_fresh_start(self, is_reset: bool):
        """
        Ask before giving the selected profiles a new fingerprint or deleting their data.
        """
        FreshStartDialog(self.state).show(
            profile_ids=self._list_selected_ids(),
            is_reset=is_reset,
        )

    def delete_selected(self):
        """
        Ask before deleting the selected profiles.
        """
        self.confirm_delete(self._list_selected_ids())

    def _assign_proxy(
        self,
        profile_ids: list[str],
        proxy_id: str,
        dialog: ui.dialog,
    ):
        """
        Give profiles one proxy.
        """
        for profile_id in profile_ids:
            self.store.update_profile(profile_id=profile_id, changes={'proxy_id': proxy_id or None})
        dialog.close()
        self.state.mark_changed()

    def _refresh_proxy_options(self, proxy_select: ui.select):
        """
        Show the proxies in a picker again after an edit of one.
        """
        proxy_select.set_options(
            self.proxy_actions.generate_options(),
            value=proxy_select.value,
        )
        self.refresh()

    def open_assign_proxy(self, profile_ids: list[str]):
        """
        Ask which proxy the profiles get, starting from the proxy of the first one.
        """
        first_profile: Profile = self.store.get_profile(profile_ids[0])
        title: str = f'Proxy for {len(profile_ids)} profiles'
        if len(profile_ids) == 1:
            title = f'Proxy for {first_profile.name}'
        with ui.dialog() as dialog, ui.card().classes('w-[560px] max-w-[95vw]'):
            ui.label(title).classes('text-h6')
            with ui.row().classes('w-full items-center no-wrap'):
                proxy_select: ui.select = ui.select(
                    self.proxy_actions.generate_options(),
                    value=first_profile.proxy_id or '',
                    label='Proxy',
                    with_input=True,
                ).props('outlined options-dense').classes('col')
                self.proxy_actions.add_picker_buttons(
                    proxy_select=proxy_select,
                    on_saved=partial(self._refresh_proxy_options, proxy_select),
                )
            ui.label('New proxies go in on the Proxies page.').classes('text-caption text-grey-7')
            with ui.row().classes('w-full justify-end'):
                ui.button('Cancel', on_click=dialog.close).props('flat no-caps')
                ui.button(
                    'Apply',
                    on_click=lambda: self._assign_proxy(
                        profile_ids=profile_ids,
                        proxy_id=proxy_select.value,
                        dialog=dialog,
                    ),
                ).props('unelevated no-caps')
        dialog.open()

    def _add_tag(self, tag: str, dialog: ui.dialog):
        """
        Add a tag to the selected profiles.
        """
        clean_tag: str = tag.strip()
        if not clean_tag:
            return

        for profile_id in self._list_selected_ids():
            profile: Profile = self.store.get_profile(profile_id)
            if clean_tag not in profile.tags:
                self.store.update_profile(
                    profile_id=profile_id,
                    changes={'tags': [*profile.tags, clean_tag]},
                )
        dialog.close()
        self.state.mark_changed()

    def open_add_tag(self):
        """
        Ask which tag the selected profiles get.
        """
        with ui.dialog() as dialog, ui.card().classes('w-[420px]'):
            ui.label(f'Tag {len(self.table.selected)} profiles').classes('text-h6')
            tag_input: ui.input = ui.input('Tag').props('outlined autofocus').classes('w-full')
            with ui.row().classes('w-full justify-end'):
                ui.button('Cancel', on_click=dialog.close).props('flat no-caps')
                ui.button(
                    'Add tag',
                    on_click=lambda: self._add_tag(
                        tag=tag_input.value,
                        dialog=dialog,
                    ),
                ).props('unelevated no-caps')
        dialog.open()

    def _handle_row_event(
        self,
        event_name: str,
        event: GenericEventArguments,
    ):
        """
        Route a click in a table row.
        """
        profile_id: str = event.args['profile_id']
        if event_name == 'edit':
            self.editor.show(profile_id)
        elif event_name == 'proxy':
            self.open_assign_proxy([profile_id])
        elif event_name == 'clone':
            self.clone_profile(profile_id)
        elif event_name in ('fingerprint', 'reset'):
            FreshStartDialog(self.state).show(
                profile_ids=[profile_id],
                is_reset=event_name == 'reset',
            )
        elif event_name == 'delete':
            self.confirm_delete([profile_id])

    def _search(self, event: ValueChangeEventArguments):
        """
        Filter the table by the search text.
        """
        self.search = event.value or ''
        self.refresh()

    def _filter_by_tags(self, event: ValueChangeEventArguments):
        """
        Filter the table by the picked tags.
        """
        self.tag_filter = event.value or []
        self.refresh()

    def _add_header(self):
        """
        Add the title, the search, the tag filter and the main buttons.
        """
        with ui.row().classes('w-full items-center q-mb-sm'):
            with ui.column().classes('gap-0'):
                ui.label('Profiles').classes('page-title')
                self.summary_label = ui.label().classes('text-grey-7')
            ui.space()
            search_input: ui.input = ui.input(
                placeholder='Name, tag, IP or country',
                on_change=self._search,
            ).props('outlined dense clearable').classes('w-64 page-search')
            search_input.add_slot('prepend', '<q-icon name="search" />')
            search_input.add_slot('append', '<kbd>/</kbd>')
            self.tag_select = ui.select(
                [],
                multiple=True,
                label='Tags',
                on_change=self._filter_by_tags,
            ).props('outlined dense use-chips clearable').classes('w-48')
            new_button: ui.button = ui.button(
                'New profile',
                icon='add',
                on_click=lambda: self.editor.show(None),
            ).props('unelevated no-caps').classes('page-main-action')
            new_button.tooltip('Shortcut: N')

    @staticmethod
    def _has_abs_rows(selected_rows: list[dict]) -> bool:
        """
        Check that the selection has a profile on abs, the only browser with a fingerprint.
        """
        return any(
            row['browser'] == BrowserKind.ABS.value
            for row in selected_rows
        )

    def _add_bulk_bar(self):
        """
        Add the bar of actions on selected rows.
        """
        with ui.row().classes(BULK_BAR_CLASSES) as bar:
            ui.label().bind_text_from(
                self.table,
                'selected',
                backward=lambda selected: f'{len(selected)} selected',
            ).classes('text-weight-medium')
            ui.space()
            bulk_actions: list[tuple[str, str, Callable[[], object]]] = [
                ('Start', 'play_arrow', self.start_selected),
                ('Stop', 'stop', self.stop_selected),
                ('Proxy', 'public', lambda: self.open_assign_proxy(self._list_selected_ids())),
                ('New fingerprint', 'casino', partial(self.show_fresh_start, is_reset=False)),
                ('Reset data', 'restart_alt', partial(self.show_fresh_start, is_reset=True)),
                ('Tag', 'sell', self.open_add_tag),
                ('Delete', 'delete_outline', self.delete_selected),
            ]
            button_by_title: dict[str, ui.button] = {}
            for title, icon, handler in bulk_actions:
                bulk_button: ui.button = ui.button(
                    title,
                    icon=icon,
                    on_click=handler,
                )
                bulk_button.props('flat no-caps color=white')
                button_by_title[title] = bulk_button
        renew_button: ui.button = button_by_title['New fingerprint']
        renew_button.bind_enabled_from(
            self.table,
            'selected',
            backward=self._has_abs_rows,
        )
        renew_button.tooltip('Only profiles on abs have a fingerprint to change')
        self.bulk_bar = bar

    def _add_table(self):
        """
        Add the profiles table with its cell templates and row events.
        """
        self.table = ui.table(
            columns=PROFILE_COLUMNS,
            rows=[],
            row_key='profile_id',
            selection='multiple',
            pagination={'rowsPerPage': TABLE_PAGE_SIZE, 'sortBy': 'name'},
            on_select=lambda _: self._show_bulk_bar(),
        ).props(TABLE_PROPS).classes('w-full sticky-table')
        self.table.add_slot('body-cell-name', PROFILE_NAME_SLOT)
        self.table.add_slot('body-cell-proxy', PROFILE_PROXY_SLOT)
        self.table.add_slot('body-cell-last_started', LAST_STARTED_SLOT)
        self.table.add_slot('body-cell-actions', PROFILE_ACTIONS_SLOT)
        self.table.add_slot('no-data', NO_MATCHES_SLOT)
        self.table.on('start', lambda event: self.start_profile(event.args['profile_id']))
        self.table.on('stop', lambda event: self.stop_profile(event.args['profile_id']))
        row_events: tuple[str, ...] = (
            'edit',
            'proxy',
            'fingerprint',
            'reset',
            'clone',
            'delete',
        )
        for event_name in row_events:
            self.table.on(
                event_name,
                partial(self._handle_row_event, event_name),
            )

    def _add_empty_state(self, open_proxies: Callable[[], None]):
        """
        Add the first-run screen shown while there are no profiles.
        """
        with ui.column().classes('w-full items-center q-pa-xl gap-2') as self.empty_box:
            ui.icon('fingerprint', size='64px').classes('text-primary')
            ui.label('No profiles yet').classes('text-h6')
            ui.label(
                'A profile is a separate Chrome with its own cookies, proxy, '
                'timezone and language.',
            ).classes('text-grey-7')
            with ui.row().classes('q-mt-md'):
                ui.button(
                    'Create a profile',
                    icon='add',
                    on_click=lambda: self.editor.show(None),
                ).props('unelevated no-caps')
                ui.button(
                    'Add proxies first',
                    icon='public',
                    on_click=open_proxies,
                ).props('outline no-caps')

    def _dismiss_legacy_banner(self, banner: ui.card):
        """
        Hide the 1.x notice for good.
        """
        self.store.save_settings(self.store.settings.model_copy(update={'legacy_converted': 0}))
        banner.delete()

    def _add_legacy_banner(self):
        """
        Add the notice about profiles converted from 1.x until it is dismissed.
        """
        converted: int = self.store.settings.legacy_converted
        if not converted:
            return

        banner: ui.card = ui.card().classes('w-full q-pa-md no-shadow legacy-banner')
        with banner, ui.row().classes('items-center no-wrap w-full'):
            ui.icon('upgrade', size='28px')
            with ui.column().classes('gap-0 col'):
                converted_text: str = f'{converted} profiles converted from version 1.x'
                ui.label(converted_text).classes('text-weight-medium')
                ui.label(
                    'Cookies, logins and tabs are kept, proxies moved to the Proxies page. '
                    'The browser now shows its real fingerprint instead of the injected one.',
                ).classes('text-body2')
            ui.button(
                'Got it',
                on_click=lambda: self._dismiss_legacy_banner(banner),
            ).props('flat no-caps')

    def render(self, open_proxies: Callable[[], None]):
        """
        Add the page to the current container.
        """
        self._add_legacy_banner()
        self._add_header()
        self._add_empty_state(open_proxies)
        with ui.column().classes('w-full gap-2') as self.content_box:
            self._add_table()
            self._add_bulk_bar()
            self.bulk_bar.move(target_index=0)
        self.refresh()
        ui.timer(REFRESH_INTERVAL_S, self._refresh_if_changed)
        ui.timer(30.0, self.refresh)
