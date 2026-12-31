import asyncio
from collections.abc import Callable
from functools import partial

from loguru import logger
from nicegui import ui
from nicegui.events import ValueChangeEventArguments
from patchright.async_api import Error as PlaywrightError

from antidetect.abs_features import AbsFeatures
from antidetect.constants import PASSKEY_FEATURE
from antidetect.gui.constants import REFRESH_INTERVAL_S
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.launch import ProfileStarter
from antidetect.gui.login_card import LoginCard
from antidetect.gui.login_form import LoginForm
from antidetect.gui.login_import import LoginImport
from antidetect.gui.login_lines import LoginLines
from antidetect.gui.login_safety import (
    CopiesDialog,
    LoginExport,
    RecoveryDialog,
)
from antidetect.gui.login_sign_in import SignInDialog
from antidetect.gui.login_texts import (
    CLOCK_LIMIT_S,
    CLOSED_COPY_TEXT,
    CLOSED_TITLE,
    DAMAGED_TITLE,
    LOGINS_CLOCK_TEXT,
    LOGINS_EMPTY_HINT,
    LOGINS_EMPTY_TEXT,
    LOGINS_FILE_KEY_TEXT,
    LOGINS_NO_MATCH_TEXT,
    LOGINS_NO_PASSWORD_TEXT,
    PASSKEYS_CHROME_OFF_TEXT,
    PASSKEYS_CHROME_ON_TEXT,
    PASSKEYS_OFF_TEXT,
    PASSKEYS_TEXT,
    PASSKEYS_TITLE,
    PASSKEYS_TRACE_TEXT,
    SAVED_PASSWORDS_TEXT,
    SAVED_PASSWORDS_TITLE,
    START_ANEW_TEXT,
    UNLOCK_TEXT,
)
from antidetect.gui.moved_profiles import TransferDialog
from antidetect.gui.state import GuiState
from antidetect.gui.structures import PagePlace
from antidetect.gui.trash import TrashDialog
from antidetect.gui.widgets import Buttons, ConfirmDialog, Toast
from antidetect.login_vault import VAULT_ERRORS
from antidetect.logins import LoginBook
from antidetect.manager import ProfileManager
from antidetect.structures import (
    BrowserKind,
    KeyPlace,
    Profile,
    SiteLogin,
    VaultState,
)


class PasskeySwitch:
    """
    Switch of the passkeys, it says where they are off and what a site can notice.
    """

    def __init__(self, state: GuiState):
        self.manager: ProfileManager = state.manager
        self.has_feature: bool = False
        self.is_on: bool = False
        self.switch: ui.switch | None = None
        self.trace_label: ui.label | None = None
        self.chrome_button: ui.button | None = None

    def _has_chrome(self) -> bool:
        """
        Check if a profile has a browser where sites notice the passkeys of the vault.
        """
        return any(
            profile.browser is not BrowserKind.ABS
            for profile in self.manager.store.profile_by_id.values()
        )

    def _determine_trace(self) -> str:
        """
        Return what a person has to know about the trace of the passkeys.
        """
        if not self.has_feature:
            return PASSKEYS_TRACE_TEXT if self.is_on else PASSKEYS_OFF_TEXT

        if not self.is_on or not self._has_chrome():
            return ''

        if self.manager.store.settings.has_passkeys:
            return PASSKEYS_CHROME_ON_TEXT

        return PASSKEYS_CHROME_OFF_TEXT

    def _show(self):
        """
        Show the switch and the words under it.
        """
        trace: str = self._determine_trace()
        self.switch.set_value(self.is_on)
        self.trace_label.set_text(say(trace) if trace else '')
        self.trace_label.set_visibility(bool(trace))
        self.chrome_button.set_visibility(trace == PASSKEYS_CHROME_OFF_TEXT)

    async def _save(self, has_passkeys: bool | None):
        """
        Turn the passkeys on or off, in the open profiles at once.
        """
        self.is_on = has_passkeys is not False
        try:
            await self.manager.turn_passkeys(has_passkeys)

        except (OSError, PlaywrightError) as error:
            logger.warning('Passkeys not turned', error=str(error)[:300])
            reason: str = Formatter.save_error(error)
            Toast.error(
                say('Not every open profile took this, start it again: {reason}', reason=reason),
            )
        self._show()

    async def _turn(self, event: ValueChangeEventArguments):
        """
        Take what the person has pressed.
        """
        # Trap: `set_value()` of refresh() raises the event of a switch too.
        if event.value == self.is_on:
            return

        # None leaves the browsers alone where a site can notice the passkeys.
        is_abs_only: bool = event.value and self.has_feature
        await self._save(None if is_abs_only else event.value)

    async def refresh(self):
        """
        Show whether the passkeys are on, ABS says itself what it can.
        """
        names: frozenset[str] = await asyncio.to_thread(
            AbsFeatures(self.manager.store.settings).list_names,
        )
        self.has_feature = PASSKEY_FEATURE in names
        saved: bool | None = self.manager.store.settings.has_passkeys
        self.is_on = self.has_feature if saved is None else saved
        self._show()

    def render(self):
        """
        Add the switch to the current container.
        """
        with ui.element('div').classes('passkey-bar'):
            self.switch = ui.switch(say(PASSKEYS_TITLE), on_change=self._turn)
            self.switch.props('dense')
            ui.label(say(PASSKEYS_TEXT)).classes('hint')
            self.trace_label = ui.label().classes('hint')
            self.chrome_button = Buttons.quiet(
                say('Turn on there too'),
                on_click=partial(self._save, has_passkeys=True),
            )


class PasswordSwitch:
    """
    Switch of the passwords that abs gives to the page, hidden without such an abs.
    """

    def __init__(self, state: GuiState):
        self.manager: ProfileManager = state.manager
        self.box: ui.element | None = None
        self.switch: ui.switch | None = None

    async def _turn(self, event: ValueChangeEventArguments):
        """
        Take what the person has pressed.
        """
        # Trap: `set_value()` of refresh() raises the event of a switch too.
        if event.value == self.manager.store.settings.takes_saved_passwords:
            return

        try:
            await self.manager.turn_saved_passwords(
                takes_passwords=event.value,
            )

        except OSError as error:
            Toast.error(say_finished(Formatter.save_error(error)))
            self.switch.set_value(not event.value)

    async def refresh(self):
        """
        Show whether the page takes the passwords.
        """
        has_feature: bool = await asyncio.to_thread(
            self.manager.saved_passwords.has_feature,
        )
        self.box.set_visibility(has_feature)
        self.switch.set_value(self.manager.store.settings.takes_saved_passwords)

    def render(self):
        """
        Add the switch to the current container.
        """
        with ui.element('div').classes('passkey-bar') as self.box:
            self.switch = ui.switch(
                say(SAVED_PASSWORDS_TITLE),
                value=self.manager.store.settings.takes_saved_passwords,
                on_change=self._turn,
            )
            self.switch.props('dense')
            ui.label(say(SAVED_PASSWORDS_TEXT)).classes('hint')
        self.box.set_visibility(False)


class ClosedLogins:
    """
    Place of the list when nobody can open the logins here.
    """

    def __init__(self, state: GuiState, on_change: Callable[[], object]):
        self.book: LoginBook = state.manager.logins
        self.on_change: Callable[[], object] = on_change
        self.copies: CopiesDialog = CopiesDialog(
            state=state,
            on_change=on_change,
        )
        self.box: ui.element | None = None
        self.button: ui.button | None = None
        self.password_input: ui.input | None = None

    async def _unlock(self):
        """
        Open the logins with the recovery password.
        """
        self.password_input.error = None
        self.button.props('loading')
        try:
            await asyncio.to_thread(
                self.book.vault.unlock,
                self.password_input.value or '',
            )

        except VAULT_ERRORS as error:
            self.password_input.error = say_finished(
                Formatter.save_error(error),
            )
            return

        finally:
            self.button.props(remove='loading')

        self.on_change()

    def _try_again(self):
        """
        Look for the key once more.
        """
        self.book.vault.try_again()
        self.on_change()

    def _start_anew(self):
        """
        Put the closed file away.
        """
        try:
            self.book.vault.start_anew()

        except VAULT_ERRORS as error:
            Toast.error(say_finished(Formatter.save_error(error)))
            return

        self.on_change()

    def _confirm_anew(self):
        """
        Ask before the closed file is put away.
        """
        ConfirmDialog.show(
            title=say('Start without the old logins?'),
            text=say(START_ANEW_TEXT),
            button_title=say('Start anew'),
            on_confirm=self._start_anew,
            cancel_title=say('Cancel'),
        )

    def show(self, vault_state: VaultState):
        """
        Show why the logins are closed and the ways out.
        """
        self.box.set_visibility(bool(vault_state.problem))
        self.box.clear()
        if not vault_state.problem:
            return

        with self.box, ui.element('div').classes('first-run'):
            ui.label(
                say(DAMAGED_TITLE)
                if vault_state.is_damaged
                else say(CLOSED_TITLE),
            ).classes('page-title')
            ui.label(say_finished(vault_state.problem))
            if vault_state.has_password:
                ui.label(say(UNLOCK_TEXT))
                with ui.element('div').classes('sheet'):
                    self.password_input = TransferDialog.add_password(
                        title=say('Recovery password'),
                        on_enter=self._unlock,
                    )
                self.button = Buttons.primary(say('Open the logins'), on_click=self._unlock)
            if vault_state.is_damaged:
                ui.label(say(CLOSED_COPY_TEXT))
            with ui.element('div').classes('sheet-line long'):
                Buttons.default(say('Try again'), on_click=self._try_again)
                Buttons.default(say('Bring back a copy…'), on_click=self.copies.show)
                Buttons.quiet(say('Start anew…'), on_click=self._confirm_anew)

    def render(self):
        """
        Add the place to the current container.
        """
        self.box = ui.element('div').classes('page-body')


class LoginsPage:
    """
    Accounts on sites that all profiles share, with their codes, passkeys and the sign-in.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state
        self.book: LoginBook = state.manager.logins
        self.starter: ProfileStarter = ProfileStarter(state)
        self.lines: LoginLines = LoginLines(
            state=state,
            on_open=self.open_card,
            on_sign_in=self.sign_in,
        )
        self.closed: ClosedLogins = ClosedLogins(
            state=state,
            on_change=self._take_change,
        )
        self.passwords: PasswordSwitch = PasswordSwitch(state)
        self.passkeys: PasskeySwitch = PasskeySwitch(state)
        self.trash_dialog: TrashDialog = TrashDialog(state)
        self.vault_state: VaultState = VaultState()
        self.profile_id: str = ''
        self.shown: tuple[object, ...] = ()
        self.header_tools: list[ui.element] = []
        self.more_button: ui.button | None = None
        self.search_input: ui.input | None = None
        self.profile_chip: ui.element | None = None
        self.profile_label: ui.label | None = None
        self.list_box: ui.element | None = None
        self.empty_box: ui.element | None = None
        self.body: ui.element | None = None
        self.dialog_place: ui.element | None = None
        self.no_match_label: ui.label | None = None
        self.password_line: ui.element | None = None
        self.password_label: ui.label | None = None
        self.clock_line: ui.element | None = None
        self.clock_label: ui.label | None = None

    def _find_profile(self) -> Profile | None:
        """
        Return the profile whose accounts the page shows, None for those of all.
        """
        return self.state.manager.store.profile_by_id.get(self.profile_id)

    def sign_in(self, login: SiteLogin):
        """
        Sign in with an account, in the profile of the page or in one that the person picks.
        """
        dialog: SignInDialog = SignInDialog(
            state=self.state,
            starter=self.starter,
            login=login,
        )
        profile: Profile | None = self._find_profile()
        with self.dialog_place:
            if profile:
                dialog.start_in(profile)
            else:
                dialog.show()

    def open_card(self, login: SiteLogin):
        """
        Show the card of an account.
        """
        # Trap: NiceGUI deletes a 'ui.dialog' together with the one that has opened it.
        with self.dialog_place:
            LoginCard(
                state=self.state,
                login=login,
                on_edit=self._edit,
                on_sign_in=self.sign_in,
                on_change=self._take_change,
            ).show()

    def _edit(self, login: SiteLogin):
        """
        Show the form of an account.
        """
        with self.dialog_place:
            LoginForm(
                state=self.state,
                login=login,
                on_saved=self._show_saved,
            ).show()

    def _show_saved(self, login: SiteLogin):
        """
        Show the account that the form has saved.
        """
        self._take_change()
        self.open_card(login)

    def open_add_dialog(self):
        """
        Show the empty form.
        """
        LoginForm(
            state=self.state,
            profile=self._find_profile(),
            on_saved=self._show_saved,
        ).show()

    def open_import_dialog(self):
        """
        Show the import.
        """
        LoginImport(state=self.state, on_change=self._take_change).show()

    def _take_change(self):
        """
        Show the changed accounts here and their codes in the table of the profiles.
        """
        self.state.mark_changed()
        self.refresh()

    def _show_clock(self):
        """
        Say that the clock is wrong, only when it is.
        """
        shift_s: float = self.state.installation.clock_shift_s
        has_codes: bool = any(login.two_factor for login in self.lines.logins)
        self.clock_line.set_visibility(
            has_codes and abs(shift_s) > CLOCK_LIMIT_S,
        )
        self.clock_label.set_text(
            say(LOGINS_CLOCK_TEXT, count=max(1, round(abs(shift_s) / 60))),
        )

    def refresh(self):
        """
        Show the accounts as they are now.
        """
        self.vault_state = self.book.vault.determine_state()
        is_open: bool = not self.vault_state.problem
        self.closed.show(self.vault_state)
        profile: Profile | None = self._find_profile()
        search: str = self.search_input.value or ''
        logins: list[SiteLogin] = self.book.search(search) if is_open else []
        has_logins: bool = is_open and bool(self.book.vault.records.logins)
        if profile:
            self.profile_label.set_text(profile.name)
            logins = sorted(
                (
                    login
                    for login in logins
                    if self.book.is_allowed(login=login, profile=profile)
                ),
                key=lambda login: (
                    profile.profile_id not in login.used_at_by_profile
                ),
            )
        self.profile_chip.set_visibility(bool(profile))
        self.body.set_visibility(is_open)
        self.more_button.set_visibility(is_open)
        for tool in self.header_tools:
            tool.set_visibility(has_logins)
        self.empty_box.set_visibility(is_open and not has_logins)
        self.list_box.set_visibility(has_logins)
        self.password_line.set_visibility(
            has_logins and not self.vault_state.has_password,
        )
        self.password_label.set_text(
            say(LOGINS_FILE_KEY_TEXT)
            if self.vault_state.place is KeyPlace.FILE
            else say(LOGINS_NO_PASSWORD_TEXT),
        )
        self.no_match_label.set_visibility(has_logins and not logins)
        self.no_match_label.set_text(
            say(LOGINS_NO_MATCH_TEXT, search=search)
            if search
            else say('This profile has no logins yet.'),
        )
        self.lines.show(logins)
        self._show_clock()
        self.shown = self._read_shown()

    def _read_shown(self) -> tuple[object, ...]:
        """
        Return what changes with the accounts and the names of the profiles.
        """
        return (
            self.book.vault.determine_state().problem,
            id(self.book.vault.records),
            self.state.version,
        )

    def _refresh_if_changed(self):
        """
        Show the accounts again after a change of another tab, a script or a site.
        """
        if self._read_shown() != self.shown:
            self.refresh()

    async def show_opened(self):
        """
        Show what may have changed while another page was open.
        """
        self.refresh()
        await self.passwords.refresh()
        await self.passkeys.refresh()

    def _show_all(self):
        """
        Show the accounts of all profiles again.
        """
        self.profile_id = ''
        self.refresh()

    def open_for(self, profile_id: str):
        """
        Show the accounts that a profile may use.
        """
        self.profile_id = profile_id
        self.search_input.set_value('')
        self.refresh()

    def read_place(self) -> PagePlace:
        """
        Return which accounts the page shows.
        """
        return PagePlace(
            search=self.search_input.value or '',
            profile_id=self.profile_id,
        )

    def open_place(self, place: PagePlace):
        """
        Show the accounts of a place.
        """
        self.profile_id = place.get('profile_id', '')
        self.search_input.set_value(place.get('search', ''))
        self.refresh()

    def _add_more_menu(self):
        """
        Add the actions that people need once.
        """
        with Buttons.icon(icon='more_vert', label=say('More')) as self.more_button, ui.menu():
            for title, handler in (
                    (
                        say('Export…'),
                        lambda: LoginExport(self.state).show(),
                    ),
                    (say('Recovery password…'), self.open_recovery),
                    (say('Bring back a copy…'), self.closed.copies.show),
                    (say('Trash'), self.trash_dialog.show),
            ):
                ui.menu_item(title, on_click=handler)

    def open_recovery(self):
        """
        Show the question for the recovery password, the page of closed logins asks for it itself.
        """
        if self.vault_state.problem:
            return

        RecoveryDialog(
            state=self.state,
            on_change=self.refresh,
        ).show(self.vault_state)

    def _add_header(self):
        """
        Add the title, the search and the main button.
        """
        with ui.element('div').classes('page-header'):
            ui.label(say('Logins')).classes('page-title')
            with ui.element('div').classes('tag login-profile') as self.profile_chip:
                self.profile_label = ui.label().classes('cut')
                Buttons.icon(
                    icon='close',
                    label=say('Show the logins of all profiles'),
                    on_click=self._show_all,
                )
            search_label: str = say('Search site, login, profile')
            self.search_input = ui.input(
                placeholder=say('Search'),
                on_change=self.refresh,
            )
            self.search_input.props('clearable clear-icon=sym_o_close debounce=200')
            self.search_input.classes('search').props['aria-label'] = search_label
            shortcut: str = say('Shortcut: /')
            self.search_input.props['title'] = f'{search_label}\n{shortcut}'
            self.search_input.add_slot('prepend', '<q-icon name="sym_o_search"></q-icon>')
            ui.element('div').classes('space')
            import_button: ui.button = Buttons.default(
                say('Import…'),
                on_click=self.open_import_dialog,
            )
            add_button: ui.button = Buttons.primary(
                say('Add login'),
                on_click=self.open_add_dialog,
                icon='add',
            )
            add_button.classes('page-main-action')
            add_button.props['aria-label'] = say('Add login')
            add_button.props['title'] = say('Add a login, shortcut N')
            self._add_more_menu()
        self.header_tools = [self.search_input, import_button, add_button]

    def _add_notices(self):
        """
        Add the lines about the clock and the recovery password.
        """
        with ui.element('div').classes('page-notice urgent') as self.clock_line:
            self.clock_label = ui.label().classes('notice-text')
        with ui.element('div').classes('page-notice') as self.password_line:
            self.password_label = ui.label().classes('notice-text hint')
            ui.element('div').classes('space')
            Buttons.link(say('Set a recovery password…'), on_click=self.open_recovery)

    def _add_empty_state(self):
        """
        Add what the page says without accounts.
        """
        with ui.element('div').classes('first-run') as self.empty_box:
            with ui.element('div'):
                ui.label(say('No logins yet')).classes('page-title')
                ui.label(say(LOGINS_EMPTY_TEXT))
            with ui.element('div').classes('sheet-line'):
                add_button: ui.button = Buttons.primary(
                    say('Add login'),
                    on_click=self.open_add_dialog,
                )
                add_button.classes('page-main-action')
                Buttons.default(say('Import…'), on_click=self.open_import_dialog)
            ui.label(say(LOGINS_EMPTY_HINT)).classes('hint')

    def render(self):
        """
        Add the page to the current container.
        """
        self.dialog_place = ui.element('div')
        self._add_header()
        self._add_notices()
        self.closed.render()
        with ui.element('div').classes('page-body') as self.body:
            self._add_empty_state()
            with ui.element('div') as self.list_box:
                self.lines.render()
                self.no_match_label = ui.label().classes('empty')
            self.passwords.render()
            self.passkeys.render()
        self.refresh()
        ui.timer(REFRESH_INTERVAL_S, self._refresh_if_changed)
