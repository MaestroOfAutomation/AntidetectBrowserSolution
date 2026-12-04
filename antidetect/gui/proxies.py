from collections.abc import Callable
from functools import partial

import aiohttp
from nicegui import ui
from nicegui.events import GenericEventArguments, ValueChangeEventArguments

from antidetect.gui.constants import (
    BULK_BAR_CLASSES,
    NO_PROXIES_SLOT,
    PROXY_ACTIONS_SLOT,
    PROXY_ADDRESS_SLOT,
    PROXY_CHECKED_SLOT,
    PROXY_COLUMNS,
    PROXY_FORMATS_HINT,
    PROXY_LATENCY_SLOT,
    PROXY_LOCATION_SLOT,
    PROXY_USED_BY_SLOT,
    REFRESH_INTERVAL_S,
    STATUS_SLOT,
    TABLE_PAGE_SIZE,
    TABLE_PROPS,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.state import GuiState
from antidetect.gui.structures import ProxyForm
from antidetect.proxy import ProxyFormatError
from antidetect.store import Store
from antidetect.structures import GeoInfo, Profile, Proxy, ProxyEntry


class ProxiesPage:
    """
    Proxy pool page with the paste dialog, checks, usage and handing out to profiles.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state
        self.store: Store = state.manager.store
        self.formatter: Formatter = Formatter()
        self.search: str = ''
        self.seen_version: int = -1
        self.table: ui.table | None = None
        self.summary_label: ui.label | None = None
        self.bulk_bar: ui.row | None = None

    def _generate_check_cells(self, entry: ProxyEntry) -> dict:
        """
        Generate the status, location and latency cells of a row.
        """
        if entry.proxy_id in self.state.checking_proxy_ids:
            return {
                'status': 'starting',
                'location_hint': 'Checking…',
                'latency': '',
                'latency_sort': 0,
            }

        if not entry.check:
            return {
                'status_icon': 'radio_button_unchecked',
                'status_color': 'grey-6',
                'status_text': 'Not checked',
                'location_hint': 'Not checked yet',
                'latency': '',
                'latency_sort': 0,
            }

        cells: dict = {
            'status_icon': 'circle' if entry.check.is_ok else 'error',
            'status_color': 'positive' if entry.check.is_ok else 'negative',
            'status_text': 'Working' if entry.check.is_ok else entry.check.error,
            'location_hint': 'Check failed',
            'error': entry.check.error or '',
            'latency': f'{entry.check.latency_ms}\u00a0ms' if entry.check.latency_ms else '',
            'latency_sort': entry.check.latency_ms or 0,
            'latency_class': 'text-negative' if (entry.check.latency_ms or 0) > 3000 else '',
        }
        if entry.check.geo:
            geo: GeoInfo = entry.check.geo
            cells.update({
                'flag': self.formatter.flag(geo.country_code),
                'place': self.formatter.place(geo),
                'ip': geo.ip,
                'timezone': geo.timezone,
                'location_sort': f'{geo.country_code} {geo.city}',
            })

        return cells

    def _generate_row(self, entry: ProxyEntry, profiles: list[Profile]) -> dict:
        """
        Generate a table row of a saved proxy.
        """
        proxy: Proxy = self.store.parse_proxy(entry)
        row: dict = {
            'proxy_id': entry.proxy_id,
            'status': 'checked',
            'address': self.formatter.address(proxy),
            'label': entry.label,
            'tags': entry.tags,
            'rotate_url': entry.rotate_url or '',
            'used_by': [profile.name for profile in profiles],
            'used_by_count': len(profiles),
            'checked': self.formatter.ago(entry.check.checked_at) if entry.check else '',
            'checked_sort': entry.check.checked_at.isoformat() if entry.check else '',
            'checking': entry.proxy_id in self.state.checking_proxy_ids,
            'location_sort': '',
        }
        row.update(self._generate_check_cells(entry))

        return row

    def _is_shown(self, entry: ProxyEntry) -> bool:
        """
        Check the proxy against the search.
        """
        needle: str = self.search.strip().casefold()
        if not needle:
            return True

        geo: GeoInfo | None = entry.check.geo if entry.check else None
        parts: list[str] = [entry.url, entry.label, *entry.tags]
        if geo:
            parts += [geo.ip, geo.country_code, geo.city or '', geo.timezone]

        return needle in ' '.join(parts).casefold()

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
        Redraw the table and the counters.
        """
        entries: list[ProxyEntry] = self.store.list_proxies()
        profiles_by_proxy: dict[str, list[Profile]] = (
            self.store.group_profiles_by_proxy()
        )
        working_count: int = sum(
            1
            for entry in entries
            if entry.check and entry.check.is_ok
        )
        failed_count: int = sum(
            1
            for entry in entries
            if entry.check and not entry.check.is_ok
        )
        self.summary_label.set_text(
            f'{len(entries)} proxies · {working_count} working · {failed_count} failed · '
            f'{len(entries) - working_count - failed_count} not checked',
        )
        self.table.rows = [
            self._generate_row(
                entry=entry,
                profiles=profiles_by_proxy.get(entry.proxy_id, []),
            )
            for entry in entries
            if self._is_shown(entry)
        ]
        self.bulk_bar.set_visibility(bool(self.table.selected))
        self._show_pagination()

    def _refresh_if_changed(self):
        """
        Redraw when the shared state changed since the last redraw.
        """
        if self.state.version == self.seen_version:
            return

        self.seen_version = self.state.version
        self.refresh()

    def _show_bulk_bar(self):
        """
        Show the bulk bar while rows are selected.
        """
        self.bulk_bar.set_visibility(bool(self.table.selected))

    def _search(self, event: ValueChangeEventArguments):
        """
        Filter the table by the search text.
        """
        self.search = event.value or ''
        self.refresh()

    def _add_tags_input(self, form: ProxyForm):
        """
        Add the tags field of a proxy dialog.
        """
        tags_input: ui.input_chips = ui.input_chips('Tags', new_value_mode='add-unique')
        tags_input.bind_value(form, 'tags').props('outlined dense').classes('w-full')

    def _list_selected_ids(self) -> list[str]:
        """
        Return ids of the selected rows.
        """
        return [row['proxy_id'] for row in self.table.selected]

    async def check_proxies(self, proxy_ids: list[str]):
        """
        Check proxies a few at a time and redraw.
        """
        self.state.checking_proxy_ids.update(proxy_ids)
        self.state.mark_changed()
        try:
            entries: list[ProxyEntry] = await self.state.manager.check_proxies(
                proxy_ids,
            )
        finally:
            self.state.checking_proxy_ids.difference_update(proxy_ids)
            self.state.mark_changed()
        working_count: int = sum(1 for entry in entries if entry.check.is_ok)
        failed_count: int = len(entries) - working_count
        ui.notify(
            f'Checked {len(entries)}: {working_count} working, {failed_count} failed',
            type='warning' if failed_count else 'positive',
        )

    async def check_all(self):
        """
        Check every saved proxy.
        """
        proxy_ids: list[str] = [
            entry.proxy_id
            for entry in self.store.list_proxies()
        ]
        await self.check_proxies(proxy_ids)

    async def check_selected(self):
        """
        Check the selected proxies.
        """
        await self.check_proxies(self._list_selected_ids())

    async def rotate_proxy(self, proxy_id: str):
        """
        Call the rotation link of a proxy and check the new exit IP.
        """
        self.state.checking_proxy_ids.add(proxy_id)
        self.state.mark_changed()
        try:
            entry: ProxyEntry = await self.state.manager.rotate_proxy(proxy_id)

        except aiohttp.ClientResponseError as error:
            ui.notify(f'Rotation link answered {error.status} {error.message}', type='negative')
            return

        except (aiohttp.ClientError, TimeoutError) as error:
            ui.notify(f'Rotation link failed: {error or "timed out"}', type='negative')
            return

        finally:
            self.state.checking_proxy_ids.discard(proxy_id)
            self.state.mark_changed()
        geo: GeoInfo | None = entry.check.geo if entry.check else None
        ui.notify(f'New exit IP {geo.ip if geo else "unknown"}', type='positive')

    async def _add_proxies(self, form: ProxyForm, dialog: ui.dialog):
        """
        Save the pasted proxies and check them.
        """
        proxies, bad_lines = self.store.parser.parse_lines(form.text)
        if not proxies:
            ui.notify('No proxy recognized: see the formats under the field', type='warning')
            return

        entries: list[ProxyEntry] = self.store.add_proxies(
            proxies=proxies,
            tags=form.tags,
        )
        dialog.close()
        self.state.mark_changed()
        message: str = f'Saved {len(entries)} proxies'
        if bad_lines:
            message += f', {len(bad_lines)} lines not recognized'
        ui.notify(message, type='positive' if not bad_lines else 'warning')
        if form.check_after_add:
            await self.check_proxies([entry.proxy_id for entry in entries])

    @staticmethod
    def _describe_paste(
        text: str,
        parser_result: tuple[list[Proxy], list[str]],
    ) -> str:
        """
        Return the live summary under the paste field: '12 proxies, 1 line not recognized: …'.
        """
        if not text.strip():
            return 'Paste one proxy per line, in any of the formats below.'

        proxies, bad_lines = parser_result
        summary: str = f'{len(proxies)} proxies recognized'
        if bad_lines:
            summary += f', {len(bad_lines)} not: {bad_lines[0][:60]}'

        return summary

    def open_add_dialog(self):
        """
        Open the dialog that saves many pasted proxies at once.
        """
        form: ProxyForm = ProxyForm()
        with ui.dialog() as dialog, ui.card().classes('w-[640px] max-w-[95vw]'):
            ui.label('Add proxies').classes('text-h6')
            paste_area: ui.textarea = ui.textarea(
                'Proxies',
                placeholder='socks5://user:pass@1.2.3.4:1080\n1.2.3.4:8080:user:pass',
            ).bind_value(form, 'text')
            paste_area.props('outlined rows=8 autofocus').classes('w-full text-mono')
            summary: ui.label = ui.label().classes('text-body2')
            summary.bind_text_from(
                paste_area,
                'value',
                backward=lambda text: self._describe_paste(
                    text=text or '',
                    parser_result=self.store.parser.parse_lines(text or ''),
                ),
            )
            ui.label(PROXY_FORMATS_HINT).classes('text-caption text-grey-7')
            self._add_tags_input(form)
            ui.switch('Check them after adding').bind_value(form, 'check_after_add')
            with ui.row().classes('w-full justify-end'):
                ui.button('Cancel', on_click=dialog.close).props('flat no-caps')
                ui.button(
                    'Add',
                    icon='add',
                    on_click=partial(
                        self._add_proxies,
                        form=form,
                        dialog=dialog,
                    ),
                ).props('unelevated no-caps')
        dialog.open()

    def _save_proxy(self, proxy_id: str, form: ProxyForm, dialog: ui.dialog):
        """
        Save the edited address, label, tags and rotation link of a proxy.
        """
        try:
            proxy: Proxy = self.store.parser.parse(form.text)

        except ProxyFormatError as error:
            ui.notify(str(error), type='warning')
            return

        rotate_url: str = form.rotate_url.strip()
        if rotate_url and not rotate_url.startswith(('http://', 'https://')):
            ui.notify('The rotation link starts with http:// or https://', type='warning')
            return

        self.store.update_proxy(
            proxy_id=proxy_id,
            changes={
                'url': proxy.url,
                'label': form.label.strip(),
                'tags': form.tags,
                'rotate_url': rotate_url or None,
            },
        )
        dialog.close()
        self.state.mark_changed()

    def open_edit_dialog(self, proxy_id: str):
        """
        Open the dialog that edits one proxy.
        """
        entry: ProxyEntry = self.store.get_proxy(proxy_id)
        form: ProxyForm = ProxyForm(
            text=entry.url,
            label=entry.label,
            tags=list(entry.tags),
            rotate_url=entry.rotate_url or '',
        )
        with ui.dialog() as dialog, ui.card().classes('w-[560px] max-w-[95vw]'):
            ui.label('Edit proxy').classes('text-h6')
            address_input: ui.input = ui.input('Address').bind_value(form, 'text')
            address_input.props('outlined').classes('w-full text-mono')
            label_input: ui.input = ui.input('Label', placeholder='Mobile DE #3')
            label_input.bind_value(form, 'label').props('outlined').classes('w-full')
            self._add_tags_input(form)
            rotate_input: ui.input = ui.input(
                'Rotation link',
                placeholder='https://provider.example/rotate?key=…',
            ).bind_value(form, 'rotate_url').classes('w-full')
            rotate_input.props(
                'outlined hint="Mobile proxies: a link that changes the exit IP"',
            )
            with ui.row().classes('w-full justify-end'):
                ui.button('Cancel', on_click=dialog.close).props('flat no-caps')
                ui.button(
                    'Save',
                    on_click=partial(
                        self._save_proxy,
                        proxy_id=proxy_id,
                        form=form,
                        dialog=dialog,
                    ),
                ).props('unelevated no-caps')
        dialog.open()

    def _create_profiles(self, form: ProxyForm, dialog: ui.dialog):
        """
        Create one profile per selected proxy.
        """
        created: list[Profile] = []
        for proxy_id in self._list_selected_ids():
            profile: Profile = Profile(
                name=self.store.generate_name(form.name_prefix.strip() or 'Profile'),
                proxy_id=proxy_id,
                tags=form.tags,
                browser=self.store.settings.default_browser,
            )
            created.append(self.store.save_profile(profile))
        dialog.close()
        self.table.selected = []
        self.state.mark_changed()
        ui.notify(f'Created {len(created)} profiles', type='positive')

    def open_create_profiles(self):
        """
        Ask how to name the profiles made from the selected proxies.
        """
        form: ProxyForm = ProxyForm()
        with ui.dialog() as dialog, ui.card().classes('w-[480px]'):
            ui.label(f'One profile per proxy: {len(self.table.selected)}').classes('text-h6')
            prefix_input: ui.input = ui.input('Name prefix').bind_value(form, 'name_prefix')
            prefix_input.props('outlined').classes('w-full')
            self._add_tags_input(form)
            with ui.row().classes('w-full justify-end'):
                ui.button('Cancel', on_click=dialog.close).props('flat no-caps')
                ui.button(
                    'Create',
                    on_click=partial(
                        self._create_profiles,
                        form=form,
                        dialog=dialog,
                    ),
                ).props('unelevated no-caps')
        dialog.open()

    def _assign_to_profiles(self, form: ProxyForm, dialog: ui.dialog):
        """
        Hand the selected proxies to profiles in turn.
        """
        proxy_ids: list[str] = self._list_selected_ids()
        profiles: list[Profile] = [
            profile
            for profile in self.store.list_profiles()
            if not form.only_free_profiles or not profile.proxy_id
        ]
        for index, profile in enumerate(profiles):
            self.store.update_profile(
                profile_id=profile.profile_id,
                changes={'proxy_id': proxy_ids[index % len(proxy_ids)]},
            )
        dialog.close()
        self.state.mark_changed()
        ui.notify(f'{len(profiles)} profiles got a proxy', type='positive')

    def open_assign_dialog(self):
        """
        Ask which profiles get the selected proxies.
        """
        form: ProxyForm = ProxyForm()
        with ui.dialog() as dialog, ui.card().classes('w-[480px]'):
            ui.label(f'Hand out {len(self.table.selected)} proxies').classes('text-h6')
            hint: str = 'Profiles get the proxies in turn: first, second, …, first again.'
            ui.label(hint).classes('text-grey-7')
            ui.switch('Only profiles without a proxy').bind_value(form, 'only_free_profiles')
            with ui.row().classes('w-full justify-end'):
                ui.button('Cancel', on_click=dialog.close).props('flat no-caps')
                ui.button(
                    'Hand out',
                    on_click=partial(
                        self._assign_to_profiles,
                        form=form,
                        dialog=dialog,
                    ),
                ).props('unelevated no-caps')
        dialog.open()

    def _delete_proxies(self, proxy_ids: list[str], dialog: ui.dialog):
        """
        Delete proxies and detach them from profiles.
        """
        self.store.delete_proxies(proxy_ids)
        dialog.close()
        self.table.selected = []
        self.state.mark_changed()

    def confirm_delete(self, proxy_ids: list[str]):
        """
        Ask before deleting proxies that profiles may use.
        """
        profiles_by_proxy: dict[str, list[Profile]] = (
            self.store.group_profiles_by_proxy()
        )
        used_count: int = sum(
            len(profiles_by_proxy.get(proxy_id, []))
            for proxy_id in proxy_ids
        )
        with ui.dialog() as dialog, ui.card().classes('w-[420px]'):
            ui.label(f'Delete {len(proxy_ids)} proxies?').classes('text-h6')
            if used_count:
                detach_text: str = f'{used_count} profiles lose their proxy and go out directly.'
                ui.label(detach_text).classes('text-negative')
            with ui.row().classes('w-full justify-end'):
                ui.button('Cancel', on_click=dialog.close).props('flat no-caps')
                ui.button(
                    'Delete',
                    color='negative',
                    on_click=partial(
                        self._delete_proxies,
                        proxy_ids=proxy_ids,
                        dialog=dialog,
                    ),
                ).props('unelevated no-caps')
        dialog.open()

    def confirm_delete_failed(self):
        """
        Ask before deleting every proxy whose last check failed.
        """
        failed_ids: list[str] = [
            entry.proxy_id
            for entry in self.store.list_proxies()
            if entry.check and not entry.check.is_ok
        ]
        if not failed_ids:
            ui.notify('No failed proxies', type='info')
            return

        self.confirm_delete(failed_ids)

    def delete_selected(self):
        """
        Ask before deleting the selected proxies.
        """
        self.confirm_delete(self._list_selected_ids())

    def _handle_row_event(
        self,
        event_name: str,
        event: GenericEventArguments,
    ):
        """
        Route a click in a table row.
        """
        proxy_id: str = event.args['proxy_id']
        if event_name == 'edit':
            self.open_edit_dialog(proxy_id)
        elif event_name == 'copy':
            ui.clipboard.write(self.store.get_proxy(proxy_id).url)
            ui.notify('Copied with the password', type='info')
        elif event_name == 'delete':
            self.confirm_delete([proxy_id])

    def _add_header(self):
        """
        Add the title, the search and the main buttons.
        """
        with ui.row().classes('w-full items-center q-mb-sm'):
            with ui.column().classes('gap-0'):
                ui.label('Proxies').classes('page-title')
                self.summary_label = ui.label().classes('text-grey-7')
            ui.space()
            search_input: ui.input = ui.input(
                placeholder='IP, country, label or tag',
                on_change=self._search,
            ).props('outlined dense clearable').classes('w-64 page-search')
            search_input.add_slot('prepend', '<q-icon name="search" />')
            search_input.add_slot('append', '<kbd>/</kbd>')
            ui.button(
                'Check all',
                icon='travel_explore',
                on_click=self.check_all,
            ).props('outline no-caps')
            with ui.button(icon='more_vert').props('flat round'), ui.menu():
                ui.menu_item('Delete failed', on_click=self.confirm_delete_failed)
            add_button: ui.button = ui.button(
                'Add proxies',
                icon='add',
                on_click=self.open_add_dialog,
            ).props('unelevated no-caps').classes('page-main-action')
            add_button.tooltip('Shortcut: N')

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
                ('Check', 'travel_explore', self.check_selected),
                ('Create profiles', 'person_add', self.open_create_profiles),
                ('Hand out', 'call_split', self.open_assign_dialog),
                ('Delete', 'delete_outline', self.delete_selected),
            ]
            for title, icon, handler in bulk_actions:
                bulk_button: ui.button = ui.button(
                    title,
                    icon=icon,
                    on_click=handler,
                )
                bulk_button.props('flat no-caps color=white')
        self.bulk_bar = bar

    def _add_table(self):
        """
        Add the proxies table with its cell templates and row events.
        """
        self.table = ui.table(
            columns=PROXY_COLUMNS,
            rows=[],
            row_key='proxy_id',
            selection='multiple',
            pagination={'rowsPerPage': TABLE_PAGE_SIZE},
            on_select=self._show_bulk_bar,
        ).props(TABLE_PROPS).classes('w-full sticky-table')
        self.table.add_slot('body-cell-status', STATUS_SLOT)
        self.table.add_slot('body-cell-location', PROXY_LOCATION_SLOT)
        self.table.add_slot('body-cell-address', PROXY_ADDRESS_SLOT)
        self.table.add_slot('body-cell-latency', PROXY_LATENCY_SLOT)
        self.table.add_slot('body-cell-used_by', PROXY_USED_BY_SLOT)
        self.table.add_slot('body-cell-checked', PROXY_CHECKED_SLOT)
        self.table.add_slot('body-cell-actions', PROXY_ACTIONS_SLOT)
        self.table.add_slot('no-data', NO_PROXIES_SLOT)
        self.table.on('check', lambda event: self.check_proxies([event.args['proxy_id']]))
        self.table.on('rotate', lambda event: self.rotate_proxy(event.args['proxy_id']))
        for event_name in ('edit', 'copy', 'delete'):
            self.table.on(
                event_name,
                partial(self._handle_row_event, event_name),
            )

    def render(self):
        """
        Add the page to the current container.
        """
        self._add_header()
        self._add_table()
        self._add_bulk_bar()
        self.bulk_bar.move(
            target_index=self.table.parent_slot.children.index(self.table),
        )
        self.refresh()
        ui.timer(REFRESH_INTERVAL_S, self._refresh_if_changed)
        ui.timer(30.0, self.refresh)
