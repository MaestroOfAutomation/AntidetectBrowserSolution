import asyncio
import dataclasses
from collections.abc import Awaitable, Callable
from functools import partial

from nicegui import ui
from nicegui.events import GenericEventArguments

from antidetect.ai.structures import AiRun
from antidetect.constants import OWN_EXIT_KINDS
from antidetect.gui.constants import (
    MIXED_PLATFORMS,
    MIXED_SYSTEMS,
    NEW_SYSTEM_TITLE_BY_NAME,
    PROXY_CHILD_EVENTS,
    PROXY_LINES_PLACEHOLDER,
    PROXY_LINKS_HINT,
    PROXY_ROW_EVENTS,
    SERVERS_LEFT_TEXT,
    SYSTEM_HINT,
    TUNNEL_WAITS_TEXT,
    USED_PROXIES_TEXT,
    USED_PROXY_TEXT,
)
from antidetect.gui.device import DeviceFields
from antidetect.gui.editor import ProfileEditor
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished, say_template, say_titles
from antidetect.gui.launch import ProfileStarter
from antidetect.gui.proxy_children import ChildActions
from antidetect.gui.proxy_dialog import IpPreview, ProxyDialog
from antidetect.gui.proxy_field import ProxyActions, ProxyEditDialog
from antidetect.gui.proxy_list import BadLines
from antidetect.gui.rows import RowGenerator
from antidetect.gui.slots import PROXY_BODY_SLOT, PROXY_COLUMNS
from antidetect.gui.state import GuiState
from antidetect.gui.structures import ExitNotice, PagePlace, ProxyForm
from antidetect.gui.table_page import TablePage
from antidetect.gui.templates import ProfileCount, TemplateField
from antidetect.gui.tunnel_notice import TunnelNotice
from antidetect.gui.warm_up_hint import WarmUpHint
from antidetect.gui.widgets import (
    Buttons,
    ConfirmDialog,
    PageParts,
    PropertySheet,
    TagsField,
    Toast,
)
from antidetect.profile_templates import ProfileTemplates
from antidetect.proxy import ProxyParser
from antidetect.proxy_family import ProxyFamilies
from antidetect.sticky import StickySessions
from antidetect.store import (
    DuplicateNameError,
    ProfileNotFoundError,
    ProxyNotFoundError,
    ProxyPortsTakenError,
)
from antidetect.structures import (
    BrowserKind,
    FamilyKind,
    FingerprintPlatform,
    PastedProxy,
    Profile,
    ProfileTemplate,
    ProxyChild,
    ProxyEntry,
    SubscriptionChange,
)
from antidetect.subscription import SubscriptionError, Subscriptions


class ProxyPaste:
    """
    Field for a list of proxies with the count and the lines that are not proxies.
    """

    def __init__(self, page: 'ProxiesPage'):
        self.page: ProxiesPage = page
        self.form: ProxyForm = ProxyForm()
        self.tags_field: TagsField = TagsField(self.form)
        self.area: ui.textarea | None = None
        self.exits_label: ui.label | None = None
        self.bad_label: ui.label | None = None
        self.add_button: ui.button | None = None
        self.subscriptions: Subscriptions = Subscriptions(page.store)

    def _generate_exits_text(self, pasted: list[PastedProxy]) -> str:
        """
        Generate how pasted proxies give IPs: 'gate.example:7777 · Own IP for each profile'.
        """
        lines: list[str] = []
        for proxy, rotate_url, _ in pasted:
            exits: ExitNotice = self.page.rows.texts.describe_row(
                entry=ProxyEntry(url=proxy.url, rotate_url=rotate_url),
                profiles=[],
            )
            if exits.text:
                lines.append(f'{self.page.rows.formatter.host_port(proxy)} · {exits.text}')
        shown_lines: list[str] = lines[:3]
        if len(lines) > 3:
            shown_lines.append(
                say('{count} more give IPs to many profiles.', count=len(lines) - 3),
            )

        return '\n'.join(shown_lines)

    def _show_count(self):
        """
        Show how many proxies the text has, their IPs and the lines that are not proxies.
        """
        urls, list_text = self.page.store.parser.split_subscriptions(self.form.text or '')
        lines, bad_lines = self.page.store.parser.parse_lines(list_text)
        pasted: list[PastedProxy] = list(
            {line.proxy: line for line in lines}.values(),
        )
        self.add_button.set_text(
            say('Add {count} proxies', count=len(pasted))
            if pasted
            else say('Add proxies'),
        )
        self.add_button.set_enabled(bool(pasted or urls))
        notes: list[str] = [
            say(
                '{host}: the app loads all servers of this subscription.',
                host=self.subscriptions.get_host(url),
            )
            for url in urls
        ]
        exits_text: str = self._generate_exits_text(pasted)
        if exits_text:
            notes.append(exits_text)
        self.exits_label.set_text('\n'.join(notes))
        self.bad_label.set_text(
            BadLines.generate_text(
                parser=self.page.store.parser,
                text=self.form.text or '',
                bad_lines=bad_lines,
            ),
        )

    @staticmethod
    def _report_repeats(saved_ids: set[str], added_ids: set[str]):
        """
        Say how many of the pasted proxies the app has had already.
        """
        repeat_count: int = len(added_ids & saved_ids)
        if not repeat_count:
            return

        new_count: int = len(added_ids) - repeat_count
        if new_count:
            Toast.show(
                say(
                    'Added {new_count} new, {repeat_count} saved already.',
                    new_count=new_count,
                    repeat_count=repeat_count,
                ),
            )
            return

        Toast.show(
            say('This proxy is saved already.')
            if repeat_count == 1
            else say('All {count} proxies are saved already.', count=repeat_count),
        )

    async def _load_servers(self, urls: list[str]) -> list[str] | None:
        """
        Save the servers of the pasted subscriptions, None when one of them does not load.
        """
        server_ids: list[str] = []
        self.add_button.set_enabled(False)
        self.add_button.set_text(say('Loading servers…'))
        for url in urls:
            try:
                change: SubscriptionChange = await self.subscriptions.load(
                    url=url,
                    tags=self.form.tags,
                )

            except SubscriptionError as error:
                self._show_count()
                self.bad_label.set_text(
                    Formatter.sentence(say_finished(str(error))),
                )
                return None

            server_ids += change.added_ids + change.changed_ids
            Toast.show(
                say(
                    '{host}: added {count} servers.',
                    host=self.subscriptions.get_host(url),
                    count=len(change.added_ids),
                ),
            )

        return server_ids

    async def _add(self):
        """
        Save the pasted proxies and check them.
        """
        self.tags_field.take_typed()
        parser: ProxyParser = self.page.store.parser
        urls, list_text = parser.split_subscriptions(self.form.text or '')
        pasted: list[PastedProxy] = parser.parse_lines(list_text)[0]
        if not pasted and not urls:
            return

        server_ids: list[str] | None = []
        if urls:
            server_ids = await self._load_servers(urls)
        if server_ids is None or self.area.is_deleted:
            return

        saved_ids: set[str] = set(self.page.store.proxy_by_id)
        entries: list[ProxyEntry] = self.page.store.add_pasted(
            pasted=pasted,
            tags=self.form.tags,
        )
        self._report_repeats(
            saved_ids=saved_ids,
            added_ids={entry.proxy_id for entry in entries},
        )
        is_checked: bool = self.form.check_after_add
        self.area.set_value('')
        self.page.finish_add()
        if is_checked:
            proxy_ids: dict[str, None] = dict.fromkeys(
                [entry.proxy_id for entry in entries] + server_ids,
            )
            await self.page.check_proxies(list(proxy_ids))

    def render(self, on_cancel: Callable[[], object] | None = None):
        """
        Add the field, its options and the buttons to the current container.
        """
        self.area = ui.textarea(placeholder=say(PROXY_LINES_PLACEHOLDER))
        self.area.bind_value(self.form, 'text')
        self.area.props('rows=8 autofocus').classes('mono w-full')
        PropertySheet.name_control(control=self.area, title=say('Proxies, one per line'))
        self.area.on_value_change(self._show_count)
        self.exits_label = ui.label().classes('hint whitespace-pre-line')
        self.exits_label.props('role=status')
        self.bad_label = ui.label().classes('hint bad whitespace-pre-line')
        with ui.element('div').classes('sheet'):
            with PropertySheet.add_row(say('Tags')):
                self.tags_field.render()
            with PropertySheet.add_row(say('Check')):
                check_switch: ui.switch = ui.switch(say('Check after adding')).props(
                    'dense',
                )
                check_switch.bind_value(self.form, 'check_after_add')
        with ui.element('div').classes('dialog-buttons' if on_cancel else 'sheet-line'):
            if on_cancel:
                Buttons.quiet(say('Cancel'), on_click=on_cancel)
            self.add_button = Buttons.primary(say('Add proxies'), on_click=self._add)
        self._show_count()


class ProxiesPage(TablePage):
    """
    Saved proxies with checks, their profiles and bulk actions.
    """

    def __init__(
        self,
        state: GuiState,
        open_profiles: Callable[[], None],
        run_action: Callable[[str, str], Awaitable[None]] | None = None,
        open_run: Callable[[AiRun], None] | None = None,
    ):
        super().__init__(state=state, row_key='proxy_id', noun='proxy')
        starter: ProfileStarter = ProfileStarter(state)
        self.rows: RowGenerator = RowGenerator(state)
        self.actions: ProxyActions = ProxyActions(state)
        self.child_actions: ChildActions = ChildActions(state)
        self.editor: ProfileEditor = ProfileEditor(
            state=state,
            starter=starter,
            on_created=lambda profile_id: state.mark_changed(),
            run_action=run_action,
            open_run=open_run,
        )
        self.warm_up_hint: WarmUpHint = WarmUpHint(
            state=state,
            starter=starter,
            open_profiles=open_profiles,
        )
        self.expanded_ids: set[str] = set()
        self.header_tools: list[ui.element] = []
        self.check_button: ui.button | None = None
        self.stop_button: ui.button | None = None
        self.update_button: ui.button | None = None
        self.subscriptions: Subscriptions = Subscriptions(self.store)
        self.tunnel_notice: TunnelNotice = TunnelNotice(
            state=state,
            is_needed=lambda: bool(state.tunnel.list_waiting_ids()),
            on_done=self._check_waiting,
        )
        self.delete_failed_button: ui.button | None = None
        self.empty_box: ui.element | None = None
        self.add_dialog: ui.dialog | None = None
        self.create_button: ui.button | None = None
        self.system_row: ui.element | None = None
        self.template_field: TemplateField = TemplateField(
            state=state,
            on_change=self._show_system,
        )

    def _list_children(
        self,
        profiles_by_proxy: dict[str, list[Profile]],
    ) -> dict[str, list[ProxyChild]]:
        """
        Return the exits of the profiles of the proxies that give each profile its own.
        """
        families: ProxyFamilies = self.state.families

        return {
            entry.proxy_id: families.list_children(entry.proxy_id)
            for entry in self.store.list_proxies()
            if entry.proxy_id in profiles_by_proxy
            and families.determine_kind(entry) in OWN_EXIT_KINDS
        }

    def _list_dead_ids(self) -> list[str]:
        """
        Return ids of the proxies that do not work themselves, whatever their profiles have.
        """
        profiles_by_proxy: dict[str, list[Profile]] = (
            self.store.group_profiles_by_proxy()
        )

        return [
            entry.proxy_id
            for entry in self.store.list_proxies()
            if self.rows.is_proxy_failed(
                entry=entry,
                profiles=profiles_by_proxy.get(entry.proxy_id, []),
            )
        ]

    def _group_ids(
        self,
        profiles_by_proxy: dict[str, list[Profile]],
        children_by_proxy: dict[str, list[ProxyChild]],
    ) -> dict[str, set[str]]:
        """
        Return ids of the proxies of every filter, one failed profile makes a proxy failed.
        """
        ids_by_filter: dict[str, set[str]] = {
            'all': set(self.store.proxy_by_id),
            'working': set(),
            'failed': set(),
            'unused': set(self.store.proxy_by_id) - set(profiles_by_proxy),
        }
        for entry in self.store.list_proxies():
            profiles: list[Profile] = profiles_by_proxy.get(entry.proxy_id, [])
            children: list[ProxyChild] = children_by_proxy.get(
                entry.proxy_id,
                [],
            )
            if self.rows.count_children(children).failed:
                ids_by_filter['failed'].add(entry.proxy_id)
            elif self.rows.is_proxy_working(entry=entry, profiles=profiles):
                ids_by_filter['working'].add(entry.proxy_id)
            elif self.rows.is_proxy_failed(entry=entry, profiles=profiles):
                ids_by_filter['failed'].add(entry.proxy_id)

        return ids_by_filter

    def _show_check(self):
        """
        Show the progress of a check of many proxies.
        """
        is_checking: bool = bool(self.state.proxy_checks)
        self.check_button.set_visibility(
            not is_checking and bool(self.store.proxy_by_id),
        )
        self.stop_button.set_visibility(is_checking)
        total: int = self.state.proxy_check_total
        done_count: int = total - len(self.state.checking_proxy_ids)
        self.stop_button.set_text(
            say(
                'Stop, {done_count} of {total} checked',
                done_count=max(0, done_count),
                total=total,
            ),
        )

    def _generate_row(
        self,
        entry: ProxyEntry,
        profiles: list[Profile],
        children: list[ProxyChild],
    ) -> dict | None:
        """
        Generate the row of a proxy that fits the search, by itself or by some of its profiles.
        """
        proxy_text: str = self.rows.generate_proxy_text(
            entry=entry,
            profiles=profiles,
        )
        if not self.is_text_found(proxy_text):
            return None

        row: dict = self.rows.generate_proxy_row(
            entry=entry,
            profiles=profiles,
            children=children,
        )
        if entry.proxy_id not in self.expanded_ids:
            return row

        # A proxy with one IP for all its profiles has no exits to count above.
        children = children or self.state.families.list_children(entry.proxy_id)
        found_children: list[ProxyChild] = [
            child
            for child in children
            if self.is_text_found(self.rows.generate_child_text(child))
        ]

        return row | self.rows.generate_children_cells(
            entry=entry,
            children=found_children or children,
            profile_count=len(profiles),
        )

    def refresh(self):
        """
        Redraw the table and the counts, or the paste field without proxies.
        """
        entries: list[ProxyEntry] = self.store.list_proxies()
        profiles_by_proxy: dict[str, list[Profile]] = (
            self.store.group_profiles_by_proxy()
        )
        children_by_proxy: dict[str, list[ProxyChild]] = self._list_children(
            profiles_by_proxy,
        )
        ids_by_filter: dict[str, set[str]] = self._group_ids(
            profiles_by_proxy=profiles_by_proxy,
            children_by_proxy=children_by_proxy,
        )
        self.filters.show_counts(
            {name: len(ids) for name, ids in ids_by_filter.items()},
        )
        self.update_button.set_visibility(bool(self.subscriptions.list_urls()))
        self.empty_box.set_visibility(not entries)
        self.table.set_visibility(bool(entries))
        for tool in self.header_tools:
            tool.set_visibility(bool(entries))
        self.delete_failed_button.set_visibility(
            self.shown_filter == 'failed' and bool(self._list_dead_ids()),
        )
        self._show_check()
        self.columns.hide_same(
            values_by_column={
                'tags': {(entry.label, *entry.tags) for entry in entries},
                'used_by': {
                    tuple(
                        profile.profile_id
                        for profile in profiles_by_proxy.get(entry.proxy_id, [])
                    )
                    for entry in entries
                },
            },
            row_count=len(entries),
        )
        shown_ids: set[str] = ids_by_filter[self.shown_filter]
        rows: list[dict | None] = [
            self._generate_row(
                entry=entry,
                profiles=profiles_by_proxy.get(entry.proxy_id, []),
                children=children_by_proxy.get(entry.proxy_id, []),
            )
            for entry in entries
            if entry.proxy_id in shown_ids
        ]
        self.show_rows([row for row in rows if row])

    def read_place(self) -> PagePlace:
        """
        Return which proxies the page shows, the open ones and the profile in the open panel.
        """
        return super().read_place() | PagePlace(
            expanded_ids=','.join(sorted(self.expanded_ids)),
            profile_id=self.editor.opened_id,
        )

    def open_place(self, place: PagePlace):
        """
        Show the proxies of a place with the profiles that were open there.
        """
        self.expanded_ids = set(place.get('expanded_ids', '').split(',')) & set(
            self.store.proxy_by_id,
        )
        if self.expanded_ids:
            self.refresh()
        super().open_place(place)
        self.editor.open_again(place.get('profile_id', ''))

    async def _check_in_line(
        self,
        semaphore: asyncio.Semaphore,
        proxy_id: str,
    ) -> ProxyEntry | None:
        """
        Check a proxy when the semaphore lets it.
        """
        async with semaphore:
            return await self.actions.check(proxy_id)

    async def _run_checks(
        self, proxy_ids: list[str],
    ) -> list[ProxyEntry | None]:
        """
        Check proxies, no more than the limit of the manager at once.
        """
        semaphore: asyncio.Semaphore = asyncio.Semaphore(
            self.state.manager.check_concurrency,
        )

        return await asyncio.gather(*(
            self._check_in_line(semaphore=semaphore, proxy_id=proxy_id)
            for proxy_id in proxy_ids
        ))

    async def check_quietly(self, proxy_ids: list[str]) -> list[ProxyEntry]:
        """
        Check proxies a few at a time and return those that have an answer.
        """
        new_ids: list[str] = [
            proxy_id
            for proxy_id in proxy_ids
            if proxy_id not in self.state.checking_proxy_ids
            and not self.state.tunnel.is_missing(proxy_id)
        ]
        if not new_ids:
            return []

        if not self.state.proxy_checks:
            self.state.proxy_check_total = 0
        self.state.proxy_check_total += len(new_ids)
        self.state.checking_proxy_ids.update(new_ids)
        check: asyncio.Task[list[ProxyEntry | None]] = asyncio.create_task(
            self._run_checks(new_ids),
        )
        self.state.proxy_checks.append(check)
        self.state.mark_changed()
        await asyncio.wait([check])
        self.state.proxy_checks.remove(check)
        self.state.checking_proxy_ids.difference_update(new_ids)
        self.state.mark_changed()
        if check.cancelled():
            return []

        return [entry for entry in check.result() if entry]

    async def check_proxies(self, proxy_ids: list[str]):
        """
        Check proxies and report how many work, the row of a single one shows it.
        """
        entries: list[ProxyEntry] = await self.check_quietly(proxy_ids)
        if len(entries) < 2:
            return

        working_count: int = sum(
            bool(entry.check and entry.check.is_ok)
            for entry in entries
        )
        failed_count: int = len(entries) - working_count
        Toast.show(
            say(
                'Checked {count} proxies: {working_count} work, {failed_count} failed.',
                count=len(entries),
                working_count=working_count,
                failed_count=failed_count,
            ),
        )

    async def _check_waiting(self):
        """
        Check the links that have never been checked, after the download of their program.
        """
        await self.check_proxies([
            entry.proxy_id
            for entry in self.store.list_proxies()
            if not entry.check and self.store.parse_proxy(entry).link
        ])

    async def _update_servers(self):
        """
        Load every subscription again and check the servers that are new.
        """
        self.update_button.set_enabled(False)
        changes: list[SubscriptionChange] = []
        try:
            for url in self.subscriptions.list_urls():
                try:
                    change: SubscriptionChange = await self.subscriptions.load(
                        url=url,
                        tags=[],
                    )
                    changes.append(change)

                except SubscriptionError as error:
                    Toast.error(Formatter.sentence(say_finished(str(error))))

        finally:
            self.update_button.set_enabled(True)
            self.state.mark_changed()
        if not changes:
            return

        added_ids: list[str] = [
            proxy_id
            for change in changes
            for proxy_id in change.added_ids
        ]
        changed_ids: list[str] = [
            proxy_id
            for change in changes
            for proxy_id in change.changed_ids
        ]
        left_ids: list[str] = [
            proxy_id
            for change in changes
            for proxy_id in change.left_ids
        ]
        removed_count: int = sum(change.removed_count for change in changes)
        text: str = say('The servers have not changed.')
        if added_ids or changed_ids or removed_count:
            text = say(
                'Servers updated: {added} new, {changed} changed, {removed} removed.',
                added=len(added_ids),
                changed=len(changed_ids),
                removed=removed_count,
            )
        if left_ids:
            left_entries: list[ProxyEntry] = [
                self.store.get_proxy(proxy_id)
                for proxy_id in left_ids
            ]
            names: list[str] = [
                entry.label or self.store.parse_proxy(entry).masked
                for entry in left_entries
            ]
            left_text: str = say(
                SERVERS_LEFT_TEXT,
                names=self.rows.formatter.names(names),
            )
            text = Formatter.sentences([text, left_text])
        Toast.show(text)
        await self.check_proxies(added_ids + changed_ids)

    async def _check_all(self):
        """
        Check every saved proxy.
        """
        await self.check_proxies(list(self.store.proxy_by_id))

    def _stop_check(self):
        """
        Stop the check of many proxies, finished checks stay.
        """
        for check in self.state.proxy_checks:
            check.cancel()

    def finish_add(self):
        """
        Close the paste dialog and show the added proxies.
        """
        if self.add_dialog:
            self.add_dialog.close()
        self.state.mark_changed()

    def open_add_dialog(self):
        """
        Open the dialog that saves many pasted proxies at once.
        """
        if not self.store.proxy_by_id:
            return

        with ui.dialog() as self.add_dialog, ui.card().props('flat').classes('dialog'):
            ui.label(say('Add proxies')).classes('dialog-title')
            ui.label(
                Formatter.sentences([
                    say('One per line, any format.'),
                    say(PROXY_LINKS_HINT),
                ]),
            ).classes('hint')
            ProxyPaste(self).render(on_cancel=self.add_dialog.close)
        self.add_dialog.open()

    @staticmethod
    def _determine_platform(
        system: str,
        index: int,
    ) -> FingerprintPlatform | None:
        """
        Return the OS of a new profile, None for the one of this computer.
        """
        if system == MIXED_SYSTEMS:
            return MIXED_PLATFORMS[index % len(MIXED_PLATFORMS)]

        return FingerprintPlatform(system) if system else None

    async def _create_profile(
        self,
        form: ProxyForm,
        index: int,
        proxy_id: str,
        keep_one_ip: bool,
        template: ProfileTemplate | None,
    ) -> Profile:
        """
        Create one of the profiles that the form asks for.
        """
        name_prefix: str = (form.name_prefix or '').strip() or 'Profile'
        draft: Profile = Profile(
            name=name_prefix,
            tags=form.tags,
            browser=self.state.determine_default_browser(),
            fingerprint_platform=self._determine_platform(
                system=form.system,
                index=index,
            ),
            proxy_id=proxy_id,
        )
        if template:
            templated: Profile = ProfileTemplates(self.store).generate_profile(
                template=template,
                name=name_prefix,
            )
            draft = templated.model_copy(update={
                'proxy_id': proxy_id,
                'tags': list(dict.fromkeys([*template.tags, *form.tags])),
            })
        sticky: StickySessions = self.state.manager.sticky
        switches: dict[str, bool] = sticky.determine_switches(
            profile=draft,
            keep_one_ip=keep_one_ip,
        )
        draft = draft.model_copy(update=switches)
        seed: int = await asyncio.to_thread(self.store.draw_seed, draft)

        return self.store.save_profile(draft.model_copy(update={
            'name': self.store.generate_name(name_prefix),
            'seed': seed,
        }))

    async def _create_profiles(
        self,
        form: ProxyForm,
        tags_field: TagsField,
        preview: IpPreview,
        sheet: ui.element,
        dialog: ui.dialog,
    ):
        """
        Create one profile per selected proxy, or as many as the form asks from one of them.
        """
        if not self.create_button.enabled:
            return

        self.create_button.set_enabled(False)
        sheet.props('inert')
        tags_field.take_typed()
        asked_form: ProxyForm = dataclasses.replace(form)
        proxy_ids: list[str] = [
            entry.proxy_id
            for entry in preview.entries
        ] * int(asked_form.profile_count)
        proxy_by_profile: dict[str, str] = {}
        problem: str = ''
        for index, proxy_id in enumerate(proxy_ids):
            if not dialog.value:
                break

            self.create_button.set_text(
                say('Creating {index} of {count}…', index=index + 1, count=len(proxy_ids)),
            )
            try:
                profile: Profile = await self._create_profile(
                    form=asked_form,
                    index=index,
                    proxy_id=proxy_id,
                    keep_one_ip=preview.is_kept,
                    template=self.template_field.chosen,
                )

            except (DuplicateNameError, ProxyNotFoundError, OSError) as error:
                problem = Formatter.save_error(error)
                break

            proxy_by_profile[profile.profile_id] = proxy_id
        try:
            self.state.families.assign(
                proxy_by_profile=proxy_by_profile,
                keep_one_ip=preview.is_kept,
            )

        except (
            ProfileNotFoundError,
            ProxyNotFoundError,
            ProxyPortsTakenError,
        ) as error:
            problem = problem or say_finished(str(error))
        self.actions.try_sessions(
            profile_ids=list(proxy_by_profile),
            client=dialog.client,
        )
        self.state.mark_changed()
        if dialog.is_deleted:
            return

        dialog.close()
        self.clear_selection()
        if problem:
            Toast.error(problem)
        if self.warm_up_hint.show(list(proxy_by_profile)):
            return

        Toast.show(say('Created {count} profiles.', count=len(proxy_by_profile)))

    def _generate_system_hint(self, system: str, count: int) -> str:
        """
        Generate the systems of a mix and what sites can notice: '3 Windows, 2 macOS. Some …'.
        """
        if system != MIXED_SYSTEMS:
            return say(SYSTEM_HINT) if DeviceFields.is_other_platform(system) else ''

        platforms: list[FingerprintPlatform | None] = [
            self._determine_platform(system=system, index=index)
            for index in range(count)
        ]
        mac_count: int = platforms.count(FingerprintPlatform.MACOS)

        return f'{count - mac_count} Windows, {mac_count} macOS. {say(SYSTEM_HINT)}'

    def _show_new_profiles(
        self,
        entries: list[ProxyEntry],
        form: ProxyForm,
        preview: IpPreview,
        system_hint: ui.label,
    ):
        """
        Show which IPs the new profiles get, too many of them for the free ports are not created.
        """
        if ProfileCount.find_problem(form.profile_count):
            self.create_button.set_text(say('Create profiles'))
            self.create_button.set_enabled(False)
            return

        families: ProxyFamilies = self.state.families
        count: int = int(form.profile_count)
        left_count: int = sum(
            max(0, count - families.count_free_exits(entry))
            for entry in entries
            if families.determine_kind(entry) is FamilyKind.PORTS
        )
        total: int = count * len(entries)
        preview.show(
            entries=entries,
            profile_count=total,
            left_count=left_count,
            owners=[],
        )
        self.create_button.set_text(say('Create {count} profiles', count=total))
        self.create_button.set_enabled(not left_count)
        system_hint.set_text(
            self._generate_system_hint(system=form.system, count=total),
        )

    def _show_system(self):
        """
        Show the system of new ABS profiles, a template has its own.
        """
        browser: BrowserKind = self.state.determine_default_browser()
        self.system_row.set_visibility(
            browser is BrowserKind.ABS and not self.template_field.chosen,
        )

    def _open_create_dialog(self):
        """
        Ask how to name the profiles made from the selected proxies.
        """
        form: ProxyForm = ProxyForm()
        self.template_field.chosen = None
        tags_field: TagsField = TagsField(form)
        preview: IpPreview = IpPreview(self.state)
        entries: list[ProxyEntry] = [
            self.store.get_proxy(proxy_id)
            for proxy_id in self.list_selected_ids()
        ]
        count: int = len(entries)
        count_input: ui.number | None = None
        with ui.dialog() as dialog, ui.card().props('flat').classes('dialog'):
            title: str = say('Create profiles with this proxy')
            if count > 1:
                title = say('Create {count} profiles, one per proxy', count=count)
            ui.label(title).classes('dialog-title')
            with ui.element('div').classes('sheet') as sheet:
                self.template_field.render(is_hidden_without_any=True)
                if count == 1:
                    with PropertySheet.add_row(say('How many')):
                        count_input = ProfileCount.add_input()
                        count_input.bind_value(form, 'profile_count')
                with PropertySheet.add_row(say('Name')):
                    name_input: ui.input = ui.input().bind_value(form, 'name_prefix')
                    name_input.props('autofocus')
                    PropertySheet.name_control(control=name_input, title=say('Name'))
                    ui.label(say('A number is added to each next one.')).classes('hint')
                with PropertySheet.add_row(say('Tags')):
                    tags_field.render()
                with PropertySheet.add_row(say('System')) as self.system_row:
                    system_select: ui.select = ui.select(
                        DeviceFields.list_system_titles(
                            say_titles(NEW_SYSTEM_TITLE_BY_NAME),
                        ),
                    )
                    system_select.bind_value(form, 'system')
                    PropertySheet.name_control(
                        control=system_select,
                        title=say('System'),
                    )
                    system_hint: ui.label = ui.label().classes('hint')
                    system_hint.props('role=status')
                self._show_system()
                preview.render()
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Cancel'), on_click=dialog.close)
                self.create_button = Buttons.primary(
                    say('Create'),
                    on_click=partial(
                        self._create_profiles,
                        form=form,
                        tags_field=tags_field,
                        preview=preview,
                        sheet=sheet,
                        dialog=dialog,
                    ),
                )
        show_profiles: partial = partial(
            self._show_new_profiles,
            entries=entries,
            form=form,
            preview=preview,
            system_hint=system_hint,
        )
        system_select.on_value_change(lambda: show_profiles())
        if count_input:
            count_input.on_value_change(lambda: show_profiles())
        show_profiles()
        dialog.open()

    def _open_use_dialog(self, proxy_ids: list[str]):
        """
        Ask which profiles use proxies.
        """
        ProxyDialog(
            state=self.state,
            proxy_ids=proxy_ids,
            on_used=self.clear_selection,
        ).show()

    def _delete_proxies(self, proxy_ids: list[str]):
        """
        Delete proxies.
        """
        self.store.delete_proxies(proxy_ids)
        self.state.mark_changed()

    def _confirm_delete(self, proxy_ids: list[str]):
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
        title: str = say('Delete this proxy?')
        use_text: str = USED_PROXY_TEXT
        if len(proxy_ids) > 1:
            title = say('Delete {count} proxies?', count=len(proxy_ids))
            use_text = USED_PROXIES_TEXT
        text: str = say(use_text, count=used_count) if used_count else ''
        ConfirmDialog.show(
            title=title,
            text=text,
            button_title=say('Delete'),
            on_confirm=partial(self._delete_proxies, proxy_ids),
        )

    def _toggle_children(self, proxy_id: str):
        """
        Open or close the list of the profiles of a proxy.
        """
        self.expanded_ids ^= {proxy_id}
        self.refresh()

    async def _check_children(self, proxy_id: str):
        """
        Check the profiles of a proxy, or the proxy alone when they share its IP.
        """
        entry: ProxyEntry = self.store.get_proxy(proxy_id)
        if self.state.families.determine_kind(entry) in OWN_EXIT_KINDS:
            await self.child_actions.check_all(proxy_id)
        else:
            await self.actions.check(proxy_id)

    def _keep_children(self, proxy_id: str):
        """
        Turn on "Keep one IP" for the profiles of a proxy that have it off.
        """
        profile_ids: list[str] = [
            profile.profile_id
            for profile in self.state.families.list_profiles(proxy_id)
            if not profile.sticky_session
        ]
        self.state.families.keep_one_ip(proxy_id)
        self.state.mark_changed()
        self.actions.try_sessions(
            profile_ids=profile_ids,
            client=self.table.client,
        )

    async def _renew_failed(self, proxy_id: str):
        """
        Take new IPs for the profiles of a proxy that have no working IP of their own.
        """
        await self.child_actions.renew([
            child.profile_id
            for child in self.state.families.list_children(proxy_id)
            if child.error
        ])

    async def _handle_row_event(
        self, event_name: str, event: GenericEventArguments,
    ):
        """
        Route a click in a table row.
        """
        proxy_id: str = event.args['proxy_id']
        if proxy_id not in self.store.proxy_by_id:
            self.refresh()
            return

        if event_name == 'check' and self.state.tunnel.is_missing(proxy_id):
            Toast.show(say(TUNNEL_WAITS_TEXT))
        elif event_name == 'check':
            await self.actions.check(proxy_id)
        elif event_name == 'rotate':
            await self.actions.rotate(proxy_id)
        elif event_name == 'edit':
            ProxyEditDialog(self.state).show(proxy_id)
        elif event_name == 'delete':
            self._confirm_delete([proxy_id])
        elif event_name == 'expand':
            self._toggle_children(proxy_id)
        elif event_name == 'use':
            self._open_use_dialog([proxy_id])
        elif event_name == 'check_children':
            await self._check_children(proxy_id)
        elif event_name == 'stop_children':
            self.child_actions.stop(proxy_id)
        elif event_name == 'keep_children':
            self._keep_children(proxy_id)
        elif event_name == 'renew_failed':
            await self._renew_failed(proxy_id)

    async def _handle_child_event(
        self, event_name: str, event: GenericEventArguments,
    ):
        """
        Route a click in the line of a profile under its proxy.
        """
        profile_id: str = event.args['profile_id']
        if profile_id not in self.store.profile_by_id:
            self.refresh()
            return

        if event_name == 'open_child':
            self.editor.show(profile_id)
        elif event_name == 'check_child':
            await self.child_actions.check(profile_id)
        elif event_name == 'renew_child':
            await self.child_actions.renew([profile_id])
        elif event_name == 'move_child':
            ProxyDialog(
                state=self.state,
                profiles=[self.store.get_profile(profile_id)],
            ).show()

    def _add_header(self):
        """
        Add the title, the search and the main buttons.
        """
        with PageParts.add_header(say('Proxies')):
            ui.element('div').classes('space')
            self.add_search(say('Search IP, country, label, profile'))
            self.update_button = Buttons.quiet(
                say('Update servers'),
                on_click=self._update_servers,
            )
            self.check_button = Buttons.quiet(say('Check all'), on_click=self._check_all)
            self.stop_button = Buttons.quiet(say('Stop'), on_click=self._stop_check)
            add_button: ui.button = PageParts.add_main_button(
                title=say('Add proxies'),
                hint=say('Add proxies, shortcut N'),
                on_click=self.open_add_dialog,
            )
        self.header_tools = [self.search_input, add_button]

    def _ask_delete_failed(self):
        """
        Ask before the proxies that do not work go.
        """
        self._confirm_delete(self._list_dead_ids())

    def _add_words(self):
        """
        Add the row of words that filter the table.
        """
        with ui.element('div').classes('page-words') as words_row:
            self.add_filters({
                'all': say('All'),
                'working': say('proxies|Working'),
                'failed': say('proxies|Failed'),
                'unused': say('Unused'),
            })
            with ui.element('div').classes('words-end'):
                self.delete_failed_button = Buttons.quiet(
                    say('Delete failed…'),
                    on_click=self._ask_delete_failed,
                )
                self.delete_failed_button.classes('bad')
        self.header_tools.append(words_row)

    def _add_empty_state(self):
        """
        Add the paste field shown while there are no proxies.
        """
        with (
            ui.element('div').classes('page-body') as self.empty_box,
            PageParts.add_empty(
                title=say('No proxies yet'),
                text=say('Paste a list in any format, one proxy per line.'),
            ),
        ):
            ui.label(say(PROXY_LINKS_HINT)).classes('hint')
            ProxyPaste(self).render()

    def render(self):
        """
        Add the page to the current container.
        """
        self.editor.render()
        self._add_header()
        self._add_words()
        self.tunnel_notice.render()
        self._add_empty_state()
        self.add_table(columns=PROXY_COLUMNS, slot_by_column={})
        self.table.add_slot('body', say_template(PROXY_BODY_SLOT))
        for event_name in PROXY_ROW_EVENTS:
            self.table.on(
                event_name,
                partial(self._handle_row_event, event_name),
                args=['proxy_id'],
            )
        for event_name in PROXY_CHILD_EVENTS:
            self.table.on(
                event_name,
                partial(self._handle_child_event, event_name),
                args=['profile_id'],
            )
        self.add_bulk_bar(
            [
                (say('verb|Check'), lambda: self.check_proxies(self.list_selected_ids())),
                (say('Create profiles…'), self._open_create_dialog),
                (
                    say('Use for profiles…'),
                    lambda: self._open_use_dialog(self.list_selected_ids()),
                ),
                (
                    say('Delete…'),
                    lambda: self._confirm_delete(self.list_selected_ids()),
                ),
            ],
        )
        self.start_refresh()
