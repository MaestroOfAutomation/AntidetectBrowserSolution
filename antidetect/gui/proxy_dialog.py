from collections import Counter
from collections.abc import Callable

from nicegui import ui

from antidetect.constants import OWN_EXIT_KINDS
from antidetect.gui.constants import (
    FIRST_IP_TEXT,
    NO_PORT_TEXT,
    OWN_IP_TEXT,
    PORTS_SHORT_TEXT,
    PROVIDER_CHANGES_IPS_TEXT,
    REPLACED_PROXIES_TEXT,
    REPLACED_PROXY_TEXT,
    SAME_EXIT_TEXT,
    SAME_EXITS_TEXT,
    SHARED_IP_TEXT_BY_KIND,
    SHARED_PROXIES_TEXT,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say
from antidetect.gui.proxy_field import ProxyField
from antidetect.gui.session_text import SessionText
from antidetect.gui.state import GuiState
from antidetect.gui.structures import ExitNotice, ProfileForm, ProxyForm
from antidetect.gui.widgets import Buttons, PropertySheet, Toast
from antidetect.proxy import ProxyFormatError
from antidetect.proxy_family import ProxyFamilies
from antidetect.store import ProxyPortsTakenError, Store
from antidetect.structures import FamilyKind, Profile, Proxy, ProxyEntry


class IpPreview:
    """
    Which IPs profiles get from the picked proxies, with the switch that gives each its own.
    """

    def __init__(self, state: GuiState):
        self.families: ProxyFamilies = state.families
        self.texts: SessionText = SessionText(state)
        self.keep_one_ip: bool = True
        self.entries: list[ProxyEntry] = []
        self.profile_count: int = 0
        self.left_count: int = 0
        self.has_own_ips: bool = False
        self.row: ui.element | None = None
        self.switch_line: ui.element | None = None
        self.label: ui.label | None = None

    @property
    def is_kept(self) -> bool:
        """
        Return if the shown switch "Keep one IP" is on.
        """
        return self.switch_line.visible and self.keep_one_ip

    def _generate_ports_text(self) -> str:
        """
        Generate how many profiles get no port of a range.
        """
        if self.profile_count == 1:
            return say(NO_PORT_TEXT)

        return say(
            PORTS_SHORT_TEXT,
            left_count=self.left_count,
            count=self.profile_count,
        )

    def _is_session_free(self, entry: ProxyEntry) -> bool:
        """
        Check if the next profile keeps the session id of a login: 'user-session-abc123'.
        """
        return (
            self.families.determine_kind(entry) is FamilyKind.SESSION
            and not self.families.has_choice(entry)
            and not self.families.list_profiles(entry.proxy_id)
        )

    def _generate_text(self) -> str:
        """
        Generate which IPs the profiles get: 'All 3 profiles get the same IP.'.
        """
        count: int = self.profile_count
        if not self.entries or not count:
            return ''

        entry: ProxyEntry = self.entries[0]
        is_single: bool = len(self.entries) == 1
        if self.switch_line.visible and not self.keep_one_ip:
            return say(
                PROVIDER_CHANGES_IPS_TEXT,
                provider=self.texts.name_provider(entry)
                if is_single
                else say('The provider'),
            )

        kinds: set[FamilyKind] = {
            self.families.determine_kind(entry)
            for entry in self.entries
        }
        notice: ExitNotice = self.texts.describe_address(entry)
        if is_single and notice.is_warning:
            return notice.text

        if count < 2:
            return ''

        if is_single and self._is_session_free(entry):
            return say(FIRST_IP_TEXT)

        if self.has_own_ips or kinds <= OWN_EXIT_KINDS:
            return say(OWN_IP_TEXT)

        if is_single:
            return say(SHARED_IP_TEXT_BY_KIND[kinds.pop()], count=count)

        if len(self.entries) >= count:
            return say('Each profile gets a proxy of its own.')

        return say(SHARED_PROXIES_TEXT, count=count, proxy_count=len(self.entries))

    def _is_checked_exit_used(self, entry: ProxyEntry) -> bool:
        """
        Check if a new profile of a proxy gets the exit IP that its last check found.
        """
        if not entry.check or not entry.check.geo or entry.check.ip_changes:
            return False

        if self.families.determine_kind(entry) not in OWN_EXIT_KINDS:
            return True

        return self._is_session_free(entry)

    def _generate_same_exit_text(self) -> str:
        """
        Generate how many proxies lead to one exit IP, '' when each has its own.
        """
        count_by_ip: Counter[str] = Counter(
            entry.check.geo.ip
            for entry in self.entries
            if self._is_checked_exit_used(entry)
        )
        shared_counts: list[int] = [
            count
            for count in count_by_ip.values()
            if count > 1
        ]
        if not shared_counts or not self.profile_count:
            return ''

        if len(shared_counts) == 1:
            return say(SAME_EXIT_TEXT, count=shared_counts[0])

        return say(
            SAME_EXITS_TEXT,
            count=sum(shared_counts),
            exit_count=len(shared_counts),
        )

    def _refresh(self):
        """
        Show the text for the present choice.
        """
        warning: str = (
            self._generate_ports_text()
            if self.left_count
            else self._generate_same_exit_text()
        )
        text: str = warning or self._generate_text()
        is_warning: bool = bool(warning) or (
            len(self.entries) == 1
            and self.texts.describe_address(self.entries[0]).is_warning
        )
        self.label.set_text(text)
        self.label.classes(replace='text-line warn' if is_warning else 'text-line')
        self.row.set_visibility(bool(text) or self.switch_line.visible)

    def show(
        self,
        entries: list[ProxyEntry],
        profile_count: int,
        left_count: int,
        owners: list[Profile],
        has_own_ips: bool = False,
    ):
        """
        Show what so many profiles get from proxies, 'left_count' of them get no port.
        """
        urls: list[str] = [entry.url for entry in entries]
        if urls != [entry.url for entry in self.entries]:
            self.keep_one_ip = not owners or any(
                owner.sticky_session
                for owner in owners
            )
        self.entries = entries
        self.profile_count = profile_count
        self.left_count = left_count
        self.has_own_ips = has_own_ips
        has_choice: bool = any(map(self.families.has_choice, entries))
        self.switch_line.set_visibility(has_choice and bool(profile_count))
        self._refresh()

    def render(self):
        """
        Add the row with the switch and the text to the current sheet.
        """
        with PropertySheet.add_row('IP') as self.row:
            with ui.element('div').classes('sheet-line') as self.switch_line:
                keep_switch: ui.switch = ui.switch(say('Keep one IP')).props('dense')
                keep_switch.bind_value(self, 'keep_one_ip')
            self.label = ui.label().props('role=status')
        keep_switch.on_value_change(self._refresh)


class ProxyDialog:
    """
    Question which profiles use which proxies, one side is given and the other one is picked.
    """

    def __init__(
        self,
        state: GuiState,
        profiles: list[Profile] | None = None,
        proxy_ids: list[str] | None = None,
        on_used: Callable[[], None] | None = None,
    ):
        self.state: GuiState = state
        self.store: Store = state.manager.store
        self.families: ProxyFamilies = state.families
        self.formatter: Formatter = Formatter()
        self.given_profiles: list[Profile] = profiles or []
        self.given_proxy_ids: list[str] = proxy_ids or []
        self.on_used: Callable[[], None] | None = on_used
        self.form: ProfileForm = ProfileForm(
            proxy_id=self._find_common_proxy_id(),
            allows_own_ip=all(
                profile.allows_own_ip
                for profile in self.given_profiles
            ),
        )
        self.choice: ProxyForm = ProxyForm()
        self.proxy_field: ProxyField = ProxyField(state=state, form=self.form)
        self.preview: IpPreview = IpPreview(state)
        self.dialog: ui.dialog | None = None
        self.names_label: ui.label | None = None
        self.replaced_label: ui.label | None = None
        self.use_button: ui.button | None = None

    def _find_common_proxy_id(self) -> str | None:
        """
        Find the proxy that all the profiles have, empty for none of them, None for several.
        """
        proxy_ids: set[str] = {
            profile.proxy_id or ''
            for profile in self.given_profiles
        }

        return proxy_ids.pop() if len(proxy_ids) == 1 else None

    def _list_profiles(self) -> list[Profile]:
        """
        Return the given profiles that still exist, or those that fit the choice.
        """
        if not self.given_proxy_ids:
            return [
                self.store.profile_by_id[profile.profile_id]
                for profile in self.given_profiles
                if profile.profile_id in self.store.profile_by_id
            ]

        return [
            profile
            for profile in self.store.list_profiles()
            if profile.proxy_id not in self.given_proxy_ids
            and not (self.choice.only_free_profiles and profile.proxy_id)
            and self.choice.profile_tag in (None, *profile.tags)
        ]

    def _list_entries(self) -> list[ProxyEntry]:
        """
        Return the given proxies, or the picked or typed one.
        """
        typed_text: str = ''
        proxy_ids: list[str] = self.given_proxy_ids
        if not proxy_ids:
            typed_text = self.proxy_field.typed_text
            proxy_ids = [self.form.proxy_id or '']
        if not typed_text:
            return [
                self.store.proxy_by_id[proxy_id]
                for proxy_id in proxy_ids
                if proxy_id in self.store.proxy_by_id
            ]

        try:
            proxy: Proxy = self.store.parser.parse_line(typed_text).proxy

        except ProxyFormatError:
            return []

        return [ProxyEntry(url=proxy.url)]

    def _count_left(
        self,
        entries: list[ProxyEntry],
        profiles: list[Profile],
    ) -> int:
        """
        Return how many of the profiles get no port of the proxies.
        """
        if not entries:
            return 0

        if entries[0].proxy_id in self.store.proxy_by_id:
            proxy_by_profile: dict[str, str] = self.families.share(
                proxy_ids=[entry.proxy_id for entry in entries],
                profiles=profiles,
            )

            return len(profiles) - len(proxy_by_profile)

        if self.families.determine_kind(entries[0]) is not FamilyKind.PORTS:
            return 0

        # A typed proxy is not saved yet, so nobody has a port of it.
        port_count: int = len(self.store.parse_proxy(entries[0]).ports)

        return max(0, len(profiles) - port_count)

    def _generate_replaced_text(
        self,
        entries: list[ProxyEntry],
        profiles: list[Profile],
    ) -> str:
        """
        Generate how many of several profiles lose the proxy they have.
        """
        picked_ids: set[str] = {entry.proxy_id for entry in entries}
        count: int = sum(
            profile.proxy_id not in (None, *picked_ids)
            for profile in profiles
        )
        if not count or not entries or len(profiles) == 1:
            return ''

        if count == len(profiles):
            return say(REPLACED_PROXIES_TEXT)

        return say(REPLACED_PROXY_TEXT, count=count)

    def _show_choice(self):
        """
        Show who gets which IP, a choice without a proxy, a profile or a port cannot be used.
        """
        entries: list[ProxyEntry] = self._list_entries()
        profiles: list[Profile] = self._list_profiles()
        count: int = len(profiles)
        left_count: int = self._count_left(entries=entries, profiles=profiles)
        if self.names_label:
            names: str = self.formatter.names(
                [profile.name for profile in profiles],
            )
            self.names_label.set_text(
                f'{names}.' if names else say('No other profile fits.'),
            )
        self.replaced_label.set_text(
            self._generate_replaced_text(entries=entries, profiles=profiles),
        )
        picked_ids: set[str] = {entry.proxy_id for entry in entries}
        self.preview.show(
            entries=entries,
            profile_count=count,
            left_count=left_count,
            owners=[
                profile
                for profile in profiles
                if profile.proxy_id in picked_ids
            ],
        )
        is_picked: bool = bool(entries)
        if not self.given_proxy_ids and not entries:
            # A typed text that is no proxy gets its reason on the click.
            is_picked = bool(
                self.form.proxy_id == '' or self.proxy_field.typed_text,
            )
        self.use_button.set_text(
            say('Use for {count} profiles', count=count)
            if count
            else say('Use'),
        )
        self.use_button.set_enabled(
            is_picked and bool(count) and not left_count,
        )

    def _use(self):
        """
        Give the profiles the proxies.
        """
        if not self.given_proxy_ids and not self.proxy_field.take_typed():
            return

        self._show_choice()
        if not self.use_button.enabled:
            return

        profiles: list[Profile] = self._list_profiles()
        proxy_ids: list[str] = [
            entry.proxy_id
            for entry in self._list_entries()
        ]
        if proxy_ids:
            try:
                self.families.assign(
                    proxy_by_profile=self.families.share(
                        proxy_ids=proxy_ids,
                        profiles=profiles,
                    ),
                    keep_one_ip=self.preview.is_kept,
                )

            except ProxyPortsTakenError as error:
                Toast.error(str(error))
                return

        for profile in profiles:
            if not proxy_ids:
                self.store.update_profile(
                    profile_id=profile.profile_id,
                    changes={'proxy_id': None},
                )
            self.state.forget_problem(profile.profile_id)
        self.dialog.close()
        if proxy_ids:
            self.proxy_field.actions.try_sessions(
                profile_ids=[profile.profile_id for profile in profiles],
                client=self.dialog.client,
            )
        if self.on_used:
            self.on_used()
        self.state.mark_changed()

    def _generate_title(self) -> str:
        """
        Generate the question: 'Proxy for Shop DE', 'Use Mobile DE for profiles'.
        """
        if len(self.given_profiles) == 1:
            return say('Proxy for {name}', name=self.given_profiles[0].name)

        if self.given_profiles:
            return say('Proxy for {count} profiles', count=len(self.given_profiles))

        if len(self.given_proxy_ids) == 1:
            entry: ProxyEntry = self.store.get_proxy(self.given_proxy_ids[0])
            proxy: Proxy = self.store.parse_proxy(entry)
            address: str = self.formatter.host_port(proxy)

            return say('Use {name} for profiles', name=entry.label or address)

        return say('Use {count} proxies for profiles', count=len(self.given_proxy_ids))

    def _add_proxy_choice(self):
        """
        Add the picker of the proxy.
        """
        with PropertySheet.add_row(say('Proxy')):
            if self.form.proxy_id is None:
                self.proxy_field.empty_text = ''
            self.proxy_field.render()
            self.proxy_field.select.props['placeholder'] = say('Pick a proxy')
            self.replaced_label = ui.label().classes('text-line warn').props('role=status')
        self.proxy_field.select.on_value_change(self._show_choice)
        self.proxy_field.paste_input.on_value_change(self._show_choice)
        self.proxy_field.paste_input.props('autofocus').on('keydown.enter', self._use)

    def _add_profile_choice(self):
        """
        Add the filter of the profiles and the names that fit it.
        """
        tags: list[str] = sorted({
            tag
            for profile in self.store.list_profiles()
            for tag in profile.tags
        })
        if tags:
            with PropertySheet.add_row(say('Tag')):
                tag_select: ui.select = ui.select(
                    tags,
                    with_input=True,
                    clearable=True,
                )
                tag_select.bind_value(self.choice, 'profile_tag')
                tag_select.props['placeholder'] = say('Any tag')
                tag_select.on_value_change(self._show_choice)
                PropertySheet.name_control(control=tag_select, title=say('Tag'))
        with PropertySheet.add_row(say('Profiles')):
            free_switch: ui.switch = ui.switch(say('Only without a proxy')).props('dense')
            free_switch.bind_value(self.choice, 'only_free_profiles')
            free_switch.on_value_change(self._show_choice)
            self.names_label = ui.label().classes('text-line').props('role=status')
            self.replaced_label = ui.label().classes('text-line warn').props('role=status')

    def show(self):
        """
        Show the question.
        """
        with ui.dialog() as self.dialog, ui.card().props('flat').classes('dialog'):
            ui.label(self._generate_title()).classes('dialog-title')
            with ui.element('div').classes('sheet'):
                if self.given_proxy_ids:
                    self._add_profile_choice()
                else:
                    self._add_proxy_choice()
                self.preview.render()
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Cancel'), on_click=self.dialog.close)
                self.use_button = Buttons.primary(say('Use'), on_click=self._use)
        self._show_choice()
        self.dialog.open()
