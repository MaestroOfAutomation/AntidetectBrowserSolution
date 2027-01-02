from collections.abc import Awaitable, Callable
from functools import partial

from nicegui import Client, background_tasks, ui

from antidetect.constants import OWN_EXIT_KINDS, PROXY_FORMAT_ERROR
from antidetect.gui.autosave import Autosave
from antidetect.gui.constants import (
    NO_PROXY_FORBIDDEN_TEXT,
    NO_PROXY_TEXT,
    PROXY_DELETED_TEXT,
    PROXY_LIST_ERROR,
    PROXY_PASTE_HANDLER,
    PROXY_PASTE_PLACEHOLDER,
    SESSIONS_REFUSED_TEXT,
    STICKY_TEMPLATE_HINT,
    STICKY_TEMPLATE_PLACEHOLDER,
    TYPED_PROXY_FIELDS,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.rows import RowGenerator
from antidetect.gui.session_text import SessionText
from antidetect.gui.slots import PROXY_OPTION_LABEL, PROXY_OPTION_SLOT
from antidetect.gui.state import GuiState
from antidetect.gui.structures import (
    ExitNotice,
    FormValues,
    ProfileForm,
    ProxyForm,
)
from antidetect.gui.tunnel_notice import TunnelNotice
from antidetect.gui.widgets import (
    Buttons,
    ConfirmDialog,
    PropertySheet,
    SaveStatus,
    TagsField,
    Toast,
)
from antidetect.proxy import ProxyFormatError, ProxyListError, ProxyPartError
from antidetect.proxy_family import ProxyFamilies
from antidetect.sticky import (
    StickySessionError,
    StickySessions,
    StickyTemplateError,
)
from antidetect.store import ProxyNotFoundError, Store
from antidetect.structures import (
    PastedProxy,
    Profile,
    Proxy,
    ProxyCheck,
    ProxyEntry,
    Settings,
)


class ProxyActions:
    """
    Check, rotation and picker texts of saved proxies for every page.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state
        self.store: Store = state.manager.store
        self.families: ProxyFamilies = state.families
        self.rows: RowGenerator = RowGenerator(state)
        self.texts: SessionText = SessionText(state)
        self.formatter: Formatter = Formatter()

    async def _try_sessions(self, profile_ids: list[str], client: Client):
        """
        Try the new sessions of profiles and say which provider refused them.
        """
        self.state.checking_profile_ids.update(profile_ids)
        self.state.mark_changed()
        try:
            count_by_proxy: dict[str, int] = await self.families.try_sessions(
                profile_ids,
            )

        finally:
            self.state.checking_profile_ids.difference_update(profile_ids)
            self.state.mark_changed()
        for proxy_id, count in count_by_proxy.items():
            entry: ProxyEntry | None = self.store.proxy_by_id.get(proxy_id)
            if not entry:
                continue

            text: str = say(
                SESSIONS_REFUSED_TEXT,
                provider=self.texts.name_provider(entry),
                count=count,
            )
            with client:
                Toast.error(text)

    def try_sessions(self, profile_ids: list[str], client: Client):
        """
        Try the new sessions of profiles in the background, 'client' is the page for the answer.
        """
        background_tasks.create(
            self._try_sessions(profile_ids=profile_ids, client=client),
        )

    async def check(self, proxy_id: str) -> ProxyEntry | None:
        """
        Check a proxy while its row shows the spinner, None when it was deleted meanwhile.
        """
        self.state.checking_proxy_ids.add(proxy_id)
        self.state.mark_changed()
        try:
            return await self.state.manager.check_proxy(proxy_id)

        except ProxyNotFoundError:
            return None

        finally:
            self.state.checking_proxy_ids.discard(proxy_id)
            self.state.mark_changed()

    async def _rotate(self, proxy_id: str, with_open_profiles: bool):
        """
        Call the rotation link of a proxy and report the new exit IP.
        """
        self.state.checking_proxy_ids.add(proxy_id)
        self.state.mark_changed()
        try:
            entry: ProxyEntry = await self.state.manager.rotate_proxy(
                proxy_id=proxy_id,
                with_open_profiles=with_open_profiles,
            )

        except (StickySessionError, ProxyNotFoundError) as error:
            Toast.error(str(error))
            return

        finally:
            self.state.checking_proxy_ids.discard(proxy_id)
            self.state.mark_changed()
        Toast.show(say('New exit IP {ip}.', ip=entry.check.geo.ip))

    async def rotate(self, proxy_id: str):
        """
        Change the exit IP of a proxy, after a question when browsers work through it.
        """
        names: list[str] = [
            profile.name
            for profile in self.state.manager.list_open_profiles(proxy_id)
        ]
        if not names:
            await self._rotate(proxy_id=proxy_id, with_open_profiles=False)
            return

        ConfirmDialog.show(
            title=say('Change the IP now?'),
            text=say(
                '{count} open profiles will get the new IP: {names}.',
                count=len(names),
                names=self.formatter.names(names),
            ),
            button_title=say('New IP'),
            on_confirm=partial(
                self._rotate,
                proxy_id=proxy_id,
                with_open_profiles=True,
            ),
            is_danger=False,
        )

    def generate_options(self, proxy_id: str) -> dict[str, str]:
        """
        Generate the proxy picker: no proxy first, a deleted proxy that is picked last.
        """
        options: dict[str, str] = {'': say('No proxy')}
        entries: list[ProxyEntry] = sorted(
            self.store.list_proxies(),
            key=lambda entry: (
                self.families.determine_kind(entry) not in OWN_EXIT_KINDS
            ),
        )
        for entry in entries:
            options[entry.proxy_id] = self.formatter.describe_proxy(
                entry=entry,
                proxy=self.store.parse_proxy(entry),
                exits_text=self.texts.describe_option(entry),
            )
        # ui.select turns a value missing from its options into None: the profile lost its proxy.
        options.setdefault(proxy_id, say('Deleted proxy'))

        return options


class ProxyEditDialog:
    """
    Dialog with the address, label, tags and rotation link of a proxy, saved as they change.
    """

    def __init__(
        self,
        state: GuiState,
        on_changed: Callable[[], None] | None = None,
        start: Callable[[], Awaitable[object]] | None = None,
    ):
        self.state: GuiState = state
        self.store: Store = state.manager.store
        self.actions: ProxyActions = ProxyActions(state)
        self.formatter: Formatter = Formatter()
        self.on_changed: Callable[[], None] | None = on_changed
        self.start: Callable[[], Awaitable[object]] | None = start
        self.proxy_id: str = ''
        self.form: ProxyForm = ProxyForm()
        self.tags_field: TagsField = TagsField(self.form)
        self.address: str = ''
        self.address_input: ui.input | None = None
        self.rotate_input: ui.input | None = None
        self.template_input: ui.input | None = None
        self.state_line: ProxyStateLine | None = None
        self.exits_label: ui.label | None = None
        self.renewed_label: ui.label | None = None
        self.saved_template: str = ''
        self.dialog: ui.dialog | None = None
        self.timer: ui.timer | None = None
        self.autosave: Autosave = Autosave(
            read=self._read,
            write=self._write,
            load=self._load,
            typed_fields=TYPED_PROXY_FIELDS,
            take_typed=self._take_typed,
        )
        self.save_status: SaveStatus = SaveStatus(self.autosave)

    @property
    def is_server_link(self) -> bool:
        """
        Check if the proxy is a link of a VPN server, without a rotation link and sessions.
        """
        entry: ProxyEntry = self.store.get_proxy(self.proxy_id)

        return bool(self.store.parse_proxy(entry).link)

    def _find_address_problem(self) -> str:
        """
        Return why the entered address cannot be saved.
        """
        try:
            proxy: Proxy = self.store.parser.parse(self.address)

        except ProxyPartError as error:
            return Formatter.sentence(say_finished(str(error)))

        except ProxyFormatError:
            return say(PROXY_FORMAT_ERROR)

        is_taken: bool = any(
            self.store.parse_proxy(entry) == proxy
            for entry in self.store.list_proxies()
            if entry.proxy_id != self.proxy_id
        )

        return say('Another saved proxy has this address.') if is_taken else ''

    def _find_template_problem(self) -> str:
        """
        Return why the session template of the form cannot be saved.
        """
        template: str = (self.form.sticky_template or '').strip()
        try:
            if template:
                self.state.manager.sticky.check_template(template)

        except StickyTemplateError as error:
            return say_finished(f'{error}.')

        return ''

    def _read(self) -> FormValues:
        """
        Read the valid fields of the form and the reasons why the others are not.
        """
        rotate_url: str = (self.form.rotate_url or '').strip()
        values: dict[str, object] = {
            'label': (self.form.label or '').strip(),
            'tags': list(self.form.tags),
        }
        problems: dict[str, str] = {}
        address_problem: str = self._find_address_problem()
        if address_problem:
            problems['url'] = address_problem
        else:
            values['url'] = self.store.parser.parse(self.address).url
        if rotate_url and not rotate_url.startswith(('http://', 'https://')):
            problems['rotate_url'] = say(
                'The rotation link starts with http:// or https://.',
            )
        else:
            values['rotate_url'] = rotate_url or None
        template_problem: str = self._find_template_problem()
        if template_problem:
            problems['sticky_template'] = template_problem
        else:
            values['sticky_template'] = (self.form.sticky_template or '').strip() or None

        return FormValues(values=values, problems=problems)

    def _write(self, changes: dict[str, object]) -> dict[str, object]:
        """
        Save changed fields and return the values before.
        """
        entry: ProxyEntry = self.store.get_proxy(self.proxy_id)
        had_choice: bool = self.state.families.has_choice(entry)
        self.store.update_proxy(proxy_id=self.proxy_id, changes=changes)
        if changes.get('sticky_template') and not had_choice:
            self.state.families.keep_one_ip(self.proxy_id)
        self.state.mark_changed()
        if 'url' in changes:
            background_tasks.create(self.state_line.check())

        return {name: getattr(entry, name) for name in changes}

    def _load(self, names: set[str]):
        """
        Put saved fields back into the form.
        """
        entry: ProxyEntry = self.store.get_proxy(self.proxy_id)
        if 'url' in names:
            self.address = self.form.text = entry.url
        if 'label' in names:
            self.form.label = entry.label
        if 'tags' in names:
            self.form.tags = list(entry.tags)
        if 'rotate_url' in names:
            self.form.rotate_url = entry.rotate_url or ''
        if 'sticky_template' in names:
            self.form.sticky_template = entry.sticky_template or ''

    def _generate_renewed_text(self, entry: ProxyEntry) -> str:
        """
        Generate how many profiles a changed template gives a new IP, empty for none.
        """
        if (entry.sticky_template or '') == self.saved_template:
            return ''

        count: int = sum(
            profile.sticky_session
            for profile in self.state.families.list_profiles(self.proxy_id)
        )
        if not count:
            return ''

        return say('{count} profiles get a new IP at their next start.', count=count)

    def _show_problems(self):
        """
        Show the reasons under the fields that are not saved.
        """
        self.address_input.error = self.autosave.problems.get('url')
        self.rotate_input.error = self.autosave.problems.get('rotate_url')
        self.template_input.error = self.autosave.problems.get('sticky_template')
        entry: ProxyEntry = self.store.get_proxy(self.proxy_id)
        notice: ExitNotice = self.actions.texts.describe_address(entry)
        self.exits_label.set_text(notice.text)
        self.exits_label.classes(
            replace='hint warn' if notice.is_warning else 'hint',
        )
        self.exits_label.set_visibility(bool(notice.text))
        renewed_text: str = self._generate_renewed_text(entry)
        self.renewed_label.set_text(renewed_text)
        self.renewed_label.set_visibility(bool(renewed_text))
        self.save_status.show()

    def _save(self):
        """
        Save the form now and show its state.
        """
        self.autosave.flush()
        self._show_problems()

    def _accept_address(self):
        """
        Take the typed address on Enter, blur and close.
        """
        self.address = self.form.text or ''
        self._save()

    async def _start(self):
        """
        Start the profile that waits for this proxy, a wrong address keeps the dialog.
        """
        self._accept_address()
        if self.autosave.problems:
            return

        self.dialog.close()
        await self.start()

    def _take_typed(self):
        """
        Take the tag and the address that wait for Enter.
        """
        self.tags_field.take_typed()
        self.address = self.form.text or ''

    def _save_if_due(self):
        """
        Save the form when a change is due, close when the proxy was deleted.
        """
        if self.proxy_id not in self.store.proxy_by_id:
            self.dialog.close()
            return

        self.autosave.save_if_due()
        self._show_problems()

    def _finish(self):
        """
        Save the last edits after the dialog closes.
        """
        if self.dialog.value:
            return

        self.timer.cancel()
        self.state.forget_form(self.autosave)
        if self.on_changed:
            self.on_changed()

    def _describe_users(self) -> str:
        """
        Return who uses the proxy: 'Used by Shop DE, Ads US and 3 more.'.
        """
        names: list[str] = [
            profile.name
            for profile in self.store.group_profiles_by_proxy().get(
                self.proxy_id,
                [],
            )
        ]

        return (
            say('Used by {names}.', names=self.formatter.names(names))
            if names
            else say('No profile uses it.')
        )

    def _add_fields(self):
        """
        Add the fields of the proxy.
        """
        with PropertySheet.add_row(say('Address')):
            self.address_input = ui.input().bind_value(self.form, 'text').classes('mono')
            self.address_input.props('autofocus')
            PropertySheet.name_control(control=self.address_input, title=say('Address'))
            self.address_input.on('blur', self._accept_address)
            self.address_input.on(
                'keydown.enter',
                self._start if self.start else self._accept_address,
            )
            self.state_line = ProxyStateLine(
                state=self.state,
                get_proxy_id=lambda: self.proxy_id,
            )
            self.state_line.render()
            self.exits_label = ui.label().classes('hint')
        with PropertySheet.add_row(say('Label')):
            label_input: ui.input = ui.input(placeholder=say('Mobile DE #3'))
            label_input.bind_value(self.form, 'label')
            PropertySheet.name_control(control=label_input, title=say('Label'))
        with PropertySheet.add_row(say('Tags')):
            self.tags_field.render()
        with PropertySheet.add_row(say('Rotation link')) as rotate_row:
            self.rotate_input = ui.input(placeholder='https://provider.example/rotate?key=…')
            self.rotate_input.bind_value(self.form, 'rotate_url')
            PropertySheet.name_control(
                control=self.rotate_input,
                title=say('Rotation link'),
            )
            ui.label(say('A link of a mobile proxy that changes its exit IP.')).classes(
                'hint',
            )
        rotate_row.set_visibility(not self.is_server_link)

    def _add_template(self):
        """
        Add the login format of the provider for profiles that keep one IP, folded.
        """
        toggle_line: ui.element = ui.element('div').classes('sheet-line')
        with ui.element('div').classes('sheet') as template_sheet:
            with PropertySheet.add_row(say('Session template')):
                self.template_input = ui.input(
                    placeholder=say(STICKY_TEMPLATE_PLACEHOLDER),
                )
                self.template_input.bind_value(self.form, 'sticky_template').classes('mono')
                PropertySheet.name_control(
                    control=self.template_input,
                    title=say('Session template'),
                )
                self.template_input.on('blur', self._save)
                ui.label(say(STICKY_TEMPLATE_HINT)).classes('hint')
                self.renewed_label = ui.label().classes('hint warn').props('role=status')
        with toggle_line:
            PropertySheet.add_toggle(
                title=say('Session template'),
                sheet=template_sheet,
                is_open=bool(self.saved_template),
            )
        toggle_line.set_visibility(not self.is_server_link)

    def show(self, proxy_id: str):
        """
        Show the dialog of a proxy.
        """
        self.proxy_id = proxy_id
        self._load({'url', 'label', 'tags', 'rotate_url', 'sticky_template'})
        self.saved_template = self.form.sticky_template
        with (
            ui.dialog() as self.dialog,
            ui.card().props('flat').classes('dialog saves-itself'),
        ):
            with ui.element('div').classes('sheet-line w-full'):
                ui.label(say('Proxy')).classes('dialog-title')
                self.save_status.render()
            with ui.element('div').classes('sheet'):
                self._add_fields()
                self._add_template()
            ui.label(self._describe_users()).classes('hint')
            with ui.element('div').classes('dialog-buttons'):
                Buttons.close(self.dialog.close)
                if self.start:
                    Buttons.primary(say('Start'), on_click=self._start)
            self.timer = ui.timer(0.25, self._save_if_due)
        self.autosave.accept()
        self._show_problems()
        self.state.autosaves.append(self.autosave)
        ui.context.client.on_delete(
            lambda: self.state.forget_form(self.autosave),
        )
        self.dialog.on_value_change(self._finish)
        self.dialog.open()


class ProxyStateLine:
    """
    Last check of a proxy in words with the button that checks it again.
    """

    def __init__(self, state: GuiState, get_proxy_id: Callable[[], str]):
        self.state: GuiState = state
        self.store: Store = state.manager.store
        self.actions: ProxyActions = ProxyActions(state)
        self.formatter: Formatter = Formatter()
        self.get_proxy_id: Callable[[], str] = get_proxy_id
        self.note: str = ''
        self.empty_text: str = ''
        self.label: ui.label | None = None
        self.check_button: ui.button | None = None

    def _show_text(self, text: str, tone: str):
        """
        Show a text in a tone.
        """
        self.label.set_text(text)
        self.label.classes(replace=tone)

    @property
    def profile_id(self) -> str:
        """
        Return the id of the profile that gets the proxy, empty for several or none.
        """
        return ''

    def is_checking(self) -> bool:
        """
        Check if the picked proxy is checked now.
        """
        return self.get_proxy_id() in self.state.checking_proxy_ids

    def find_check(self, entry: ProxyEntry) -> ProxyCheck | None:
        """
        Return the last check to show.
        """
        return entry.check

    def describe_check(self, check: ProxyCheck | None) -> str:
        """
        Return the last check in words, the picker shows the place of the exit.
        """
        return self.formatter.describe_check(check)

    def show(self):
        """
        Show the state of the picked proxy.
        """
        proxy_id: str = self.get_proxy_id()
        entry: ProxyEntry | None = self.store.proxy_by_id.get(proxy_id)
        is_checking: bool = self.is_checking()
        self.check_button.set_visibility(bool(entry) and not is_checking)
        if not proxy_id:
            self._show_text(text=self.empty_text, tone='hint')
            return

        if not entry:
            self._show_text(text=say(PROXY_DELETED_TEXT), tone='bad')
            return

        if is_checking:
            self._show_text(text=say('Checking…'), tone='hint')
            return

        check: ProxyCheck | None = self.find_check(entry)
        is_failed: bool = bool(check and not check.is_ok)
        self._show_text(
            text=Formatter.sentences([self.note, self.describe_check(check)]),
            tone='bad' if is_failed else 'hint',
        )
        self.check_button.set_text(say('Check again') if is_failed else say('verb|Check'))

    async def check(self):
        """
        Check the picked proxy now.
        """
        await self.actions.check(self.get_proxy_id())
        self.show()

    async def try_session(self):
        """
        Check a proxy that is new here, a session needs a profile.
        """
        await self.check()

    def render(self):
        """
        Add the line to the current container.
        """
        with ui.element('div').classes('sheet-line'):
            self.label = ui.label()
            self.check_button = Buttons.link(say('verb|Check'), on_click=self.check)
        self.show()


class ProxyField:
    """
    Picker of the saved proxies with the paste field and the last check.
    """

    def __init__(self, state: GuiState, form: ProfileForm):
        self.state: GuiState = state
        self.store: Store = state.manager.store
        self.form: ProfileForm = form
        self.actions: ProxyActions = ProxyActions(state)
        self.empty_text: str = NO_PROXY_TEXT
        self.is_pasted: bool = False
        self.shown_proxy_id: str | None = form.proxy_id
        self.options: dict[str, str] = {}
        self.picker_line: ui.element | None = None
        self.select: ui.select | None = None
        self.menu_button: ui.button | None = None
        self.menu: ui.menu | None = None
        self.paste_input: ui.input | None = None
        self.state_line: ProxyStateLine = ProxyStateLine(
            state=state,
            get_proxy_id=lambda: self.form.proxy_id or '',
        )

    @property
    def typed_text(self) -> str:
        """
        Return the text of the paste field that is not a saved proxy yet.
        """
        return (self.paste_input.value or '').strip()

    def _generate_empty_text(self) -> str:
        """
        Generate what a profile without a proxy means, nothing while a new proxy is typed.
        """
        if self.typed_text or not self.empty_text:
            return ''

        settings: Settings = self.store.settings
        if settings.never_own_ip and not self.form.allows_own_ip:
            return say(NO_PROXY_FORBIDDEN_TEXT)

        return say(self.empty_text)

    def _show_state(self):
        """
        Show the last check of the picked proxy, or what a profile without one means.
        """
        self.state_line.empty_text = self._generate_empty_text()
        self.state_line.show()

    def refresh(self):
        """
        Show the saved proxies and the last check again after a change of them.
        """
        self.shown_proxy_id = self.form.proxy_id
        options: dict[str, str] = self.actions.generate_options(self.form.proxy_id or '')
        if options != self.options:
            self.options = options
            self.select.set_options(dict(options), value=self.form.proxy_id)
        self.menu_button.set_visibility(
            self.form.proxy_id in self.store.proxy_by_id,
        )
        self._show_state()

    def _keep_one_ip(self) -> bool:
        """
        Give the profile an IP of its own on a newly picked proxy, False when nothing is new.
        """
        entry: ProxyEntry | None = self.store.proxy_by_id.get(self.form.proxy_id or '')
        # Trap: ui.select reports a proxy that a script gave to the profile like a pick.
        if not entry or entry.proxy_id == self.shown_proxy_id:
            return False

        profile: Profile = Profile(
            profile_id=self.state_line.profile_id,
            name='',
            proxy_id=entry.proxy_id,
        )
        sticky: StickySessions = self.state.manager.sticky
        switches: dict[str, bool] = sticky.determine_switches(
            profile=profile,
            keep_one_ip=True,
        )
        self.form.sticky_session = switches['sticky_session']
        self.form.replaces_session = switches['replaces_session']

        return self.form.sticky_session

    def _show_picked(self):
        """
        Show the check of a proxy after the pick of it and try a new session.
        """
        self.state_line.note = ''
        is_session_new: bool = self._keep_one_ip()
        self.refresh()
        if is_session_new and self.state_line.profile_id:
            background_tasks.create(self.state_line.try_session())

    def _add_pasted(self) -> bool:
        """
        Save the text of the paste field and pick it, False when it is not a proxy.
        """
        if not self.typed_text:
            self.paste_input.error = None
            return True

        try:
            pasted: PastedProxy = self.store.parser.parse_line(self.typed_text)

        except ProxyListError:
            self.paste_input.error = say(PROXY_LIST_ERROR)
            return False

        except ProxyPartError as error:
            self.paste_input.error = say_finished(f'{error}.')
            return False

        except ProxyFormatError:
            self.paste_input.error = say(PROXY_FORMAT_ERROR)
            return False

        known_ids: set[str] = set(self.store.proxy_by_id)
        entry: ProxyEntry = self.store.add_pasted(pasted=[pasted], tags=[])[0]
        self.paste_input.error = None
        self.paste_input.set_value('')
        self.form.proxy_id = entry.proxy_id
        is_session_new: bool = self._keep_one_ip()
        self.state.mark_changed()
        self.refresh()
        is_known: bool = entry.proxy_id in known_ids
        if is_known:
            self.state_line.note = say('Already saved, picked it.')
            self.state_line.show()
        if not is_known or (is_session_new and self.state_line.profile_id):
            background_tasks.create(self.state_line.try_session())

        return True

    def take_typed(self) -> bool:
        """
        Take the typed proxy before the form ends, False with the focus on a text that is not one.
        """
        # Trap: q-input emits 'blur' after the 'click' that took its focus.
        is_taken: bool = self._add_pasted()
        if not is_taken:
            self.paste_input.run_method('focus')

        return is_taken

    def _mark_paste(self, line_count: int, wireguard_text: str):
        """
        Remember that the next text of the field is a paste, refuse a list of proxies.
        """
        if wireguard_text:
            self.paste_input.set_value(wireguard_text)
            self._add_pasted()
            return

        self.is_pasted = line_count == 1
        if line_count > 1:
            self.paste_input.error = say(PROXY_LIST_ERROR)

    def _add_after_paste(self):
        """
        Take a pasted proxy at once, a typed one waits for Enter or the next field.
        """
        if self.is_pasted:
            self.is_pasted = False
            self._add_pasted()
        elif not self.paste_input.value:
            self.paste_input.error = None
        self._show_state()

    def _open_editor(self):
        """
        Open the dialog of the picked proxy.
        """
        ProxyEditDialog(state=self.state, on_changed=self.refresh).show(
            self.form.proxy_id,
        )

    def _show_menu(self):
        """
        Fill the menu of the picked proxy.
        """
        entry: ProxyEntry | None = self.store.proxy_by_id.get(self.form.proxy_id or '')
        self.menu.clear()
        if not entry:
            return

        proxy: Proxy = self.store.parse_proxy(entry)
        with self.menu:
            copy_item: ui.menu_item = ui.menu_item(say('Copy'))
            copy_item.props['data-copy'] = proxy.url
            copy_item.props['data-copy-note'] = say('Copied {masked}', masked=proxy.masked)
            ui.menu_item(say('Edit…'), on_click=self._open_editor)
            if entry.rotate_url:
                ui.menu_item(
                    say('New IP'),
                    on_click=partial(self.actions.rotate, entry.proxy_id),
                )

    def _add_picker(self):
        """
        Add the picker of the saved proxies with the menu of the picked one.
        """
        self.options = self.actions.generate_options(self.form.proxy_id or '')
        with ui.element('div').classes('sheet-line') as self.picker_line:
            self.select = ui.select(dict(self.options), with_input=True)
            self.select.bind_value(self.form, 'proxy_id')
            self.select.classes('col').props[':option-label'] = PROXY_OPTION_LABEL
            self.select.add_slot('option', PROXY_OPTION_SLOT)
            PropertySheet.name_control(control=self.select, title=say('Proxy'))
            self.menu_button = Buttons.icon(
                icon='more_vert',
                label=say('Actions of the proxy'),
            )
            self.menu_button.on_click(self._show_menu)
            with self.menu_button:
                self.menu = ui.menu()
        self.select.on_value_change(self._show_picked)

    def _add_paste(self):
        """
        Add the field that takes a new proxy and the last check under it.
        """
        self.paste_input = ui.input(
            placeholder=say(PROXY_PASTE_PLACEHOLDER),
        ).classes('mono w-full')
        PropertySheet.name_control(control=self.paste_input, title=say('New proxy'))
        self.paste_input.on(
            'paste',
            lambda event: self._mark_paste(*event.args),
            js_handler=PROXY_PASTE_HANDLER,
        )
        self.paste_input.on_value_change(self._add_after_paste)
        self.paste_input.on('keydown.enter', self._add_pasted)
        self.paste_input.on('blur', self._add_pasted)
        self.state_line.render()
        TunnelNotice(
            state=self.state,
            is_needed=lambda: self.state.tunnel.is_missing(self.form.proxy_id),
            on_done=self.state_line.check,
        ).render()

    def render(self):
        """
        Add the picker, the paste field and the last check to a control cell.
        """
        self._add_picker()
        self._add_paste()
        self.refresh()
