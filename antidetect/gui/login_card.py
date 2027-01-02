from collections.abc import Callable
from functools import partial

from nicegui import ui
from nicegui.events import ValueChangeEventArguments

from antidetect.gui.constants import SECRET_DOTS
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.login_lines import LoginCodes
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import (
    Buttons,
    PropertySheet,
    Toast,
)
from antidetect.login_vault import VAULT_ERRORS
from antidetect.logins import LoginBook
from antidetect.structures import Passkey, Profile, SiteLogin


class LoginCard:
    """
    Card of an account, a click copies its code or its password.
    """

    def __init__(
        self,
        state: GuiState,
        login: SiteLogin,
        on_edit: Callable[[SiteLogin], object],
        on_sign_in: Callable[[SiteLogin], object],
        on_change: Callable[[], object],
    ):
        self.state: GuiState = state
        self.login: SiteLogin = login
        self.on_edit: Callable[[SiteLogin], object] = on_edit
        self.on_sign_in: Callable[[SiteLogin], object] = on_sign_in
        self.on_change: Callable[[], object] = on_change
        self.book: LoginBook = state.manager.logins
        self.codes: LoginCodes = LoginCodes()
        self.dialog: ui.dialog | None = None
        self.card: ui.card | None = None
        self.password_label: ui.label | None = None
        self.eye_button: ui.button | None = None

    def _change(self, changes: dict[str, object]) -> bool:
        """
        Save changed fields of the account.
        """
        try:
            self.login = self.book.get_login(self.login.login_id).model_copy(
                update=changes,
            )
            self.book.save_login(self.login)

        except VAULT_ERRORS as error:
            Toast.error(say_finished(Formatter.save_error(error)))
            return False

        self.on_change()

        return True

    @staticmethod
    def _add_copy(text: str, title: str, note: str):
        """
        Add the button that copies a text.
        """
        button: ui.button = Buttons.icon(icon='content_copy', label=title)
        button.props['data-copy'] = text
        button.props['data-copy-note'] = note

    def _turn_password(self):
        """
        Show the password, or hide it again.
        """
        is_hidden: bool = self.password_label.text == SECRET_DOTS
        self.password_label.set_text(
            self.login.password if is_hidden else SECRET_DOTS,
        )
        self.eye_button.props(
            f'icon=sym_o_{"visibility_off" if is_hidden else "visibility"}',
        )

    def _add_password(self):
        """
        Add the hidden password.
        """
        with (
            PropertySheet.add_row(say('Password')),
            ui.element('div').classes('sheet-line value-line'),
        ):
            self.password_label = ui.label(SECRET_DOTS).classes('mono login-secret')
            self.eye_button = Buttons.icon(
                icon='visibility',
                label=say('Show or hide the password'),
                on_click=self._turn_password,
            )
            self._add_copy(
                text=self.login.password,
                title=say('Copy the password'),
                note=say('Copied the password'),
            )

    def _add_main(self):
        """
        Add the code, the login and the password.
        """
        with ui.element('div').classes('sheet'):
            if self.login.two_factor:
                with PropertySheet.add_row(say('2FA code')):
                    self.codes.add(self.login)
            if self.login.login:
                with (
                    PropertySheet.add_row(say('Login')),
                    ui.element('div').classes('sheet-line value-line'),
                ):
                    ui.label(self.login.login).classes('login-secret')
                    self._add_copy(
                        text=self.login.login,
                        title=say('Copy the login'),
                        note=say('Copied the login'),
                    )
            if self.login.password:
                self._add_password()

    def _mark_code(self, code: str, event: ValueChangeEventArguments):
        """
        Remember if a backup code is used, a site takes each one once.
        """
        used: list[str] = [
            used
            for used in self.login.used_codes
            if used != code
        ]
        if event.value:
            used.append(code)
        self._change({'used_codes': used})

    def _add_backup_codes(self, toggles: ui.element):
        """
        Add the backup codes, a used one gets a mark.
        """
        codes: list[str] = self.login.backup_codes
        left_count: int = len(set(codes) - set(self.login.used_codes))
        with ui.element('div').classes('backup-codes') as sheet:
            for code in codes:
                with ui.element('div').classes('sheet-line'):
                    ui.checkbox(
                        code,
                        value=code in self.login.used_codes,
                        on_change=partial(self._mark_code, code),
                    ).classes('mono').props(f'dense title="{say("Used")}"')
                    self._add_copy(
                        text=code,
                        title=say('Copy this backup code'),
                        note=say('Copied the backup code'),
                    )
        with toggles:
            PropertySheet.add_toggle(
                title=say('Backup codes: {count} left', count=left_count),
                sheet=sheet,
            )

    def _undo(self, deleted_id: str, name: str):
        """
        Take a deleted account or passkey back.
        """
        try:
            self.state.manager.login_trash.restore(deleted_id)

        except VAULT_ERRORS as error:
            Toast.error(say_finished(Formatter.save_error(error)))
            return

        self.on_change()
        login: SiteLogin | None = self.book.find_login(self.login.login_id)
        if login and not self.card.is_deleted:
            self.login = login
            self._show()
        Toast.show(say('{name} is back.', name=name))

    def _put_away(self, delete: Callable[[], str], name: str) -> bool:
        """
        Move something of the account into the trash and offer to undo it.
        """
        try:
            deleted_id: str = delete()

        except VAULT_ERRORS as error:
            Toast.error(say_finished(Formatter.save_error(error)))
            return False

        self.on_change()
        Toast.show_undo(
            text=say('{name} is in the trash.', name=name),
            on_undo=partial(self._undo, deleted_id=deleted_id, name=name),
        )

        return True

    def _delete_passkey(self, passkey: Passkey):
        """
        Move a passkey into the trash.
        """
        is_deleted: bool = self._put_away(
            delete=partial(
                self.state.manager.login_trash.delete_passkey,
                login_id=self.login.login_id,
                passkey_id=passkey.passkey_id,
            ),
            name=say('Passkey for {site}', site=passkey.rp_id),
        )
        if is_deleted:
            self.login = self.book.get_login(self.login.login_id)
            self._show()

    def _add_passkeys(self, toggles: ui.element):
        """
        Add the passkeys of the account.
        """
        with ui.element('div').classes('sheet') as sheet:
            for passkey in self.login.passkeys:
                with ui.element('div').classes('sheet-line'):
                    ui.label(passkey.user_name or passkey.rp_id)
                    ui.label(
                        say('made {date}', date=Formatter.full_date(passkey.created_at)),
                    ).classes('hint')
                    ui.element('div').classes('space')
                    Buttons.icon(
                        icon='delete',
                        label=say('Delete this passkey'),
                        on_click=partial(self._delete_passkey, passkey),
                    )
        with toggles:
            PropertySheet.add_toggle(
                title=say('Passkeys: {count}', count=len(self.login.passkeys)),
                sheet=sheet,
            )

    def _generate_use(self) -> str:
        """
        Generate who can use the account and who has: 'Used in One, Two. Every profile can use it.'.
        """
        profile_by_id: dict[str, Profile] = (
            self.state.manager.store.profile_by_id
        )
        used_names: list[str] = [
            profile_by_id[profile_id].name
            for profile_id in self.login.used_at_by_profile
            if profile_id in profile_by_id
        ]
        sentences: list[str] = []
        if used_names:
            sentences.append(say('Used in {names}.', names=Formatter.names(used_names)))
        if not self.login.is_limited:
            sentences.append(say('Every profile can use it.'))
            return Formatter.sentences(sentences)

        allowed_names: list[str] = [
            profile_by_id[profile_id].name
            for profile_id in self.login.profile_ids
            if profile_id in profile_by_id
        ]
        names: str = Formatter.names([*allowed_names, *self.login.tags])
        sentences.append(
            say('Only for {names}.', names=names)
            if names
            else say('Only for a deleted profile.'),
        )

        return Formatter.sentences(sentences)

    def _delete(self):
        """
        Move the account into the trash.
        """
        is_deleted: bool = self._put_away(
            delete=partial(
                self.state.manager.login_trash.delete_login,
                self.login.login_id,
            ),
            name=Formatter.login_title(self.login),
        )
        if is_deleted:
            self.dialog.close()

    def _leave(self, on_click: Callable[[SiteLogin], object]):
        """
        Close the card and go on with its account.
        """
        self.dialog.close()
        on_click(self.login)

    def _show(self):
        """
        Show the account as it is now.
        """
        self.card.clear()
        with self.card:
            ui.label(self.login.site).classes('dialog-title')
            self._add_main()
            toggles: ui.element = ui.element('div').classes('sheet-line toggles')
            toggles.set_visibility(
                bool(self.login.backup_codes or self.login.passkeys),
            )
            if self.login.backup_codes:
                self._add_backup_codes(toggles)
            if self.login.passkeys:
                self._add_passkeys(toggles)
            if self.login.note:
                ui.label(self.login.note).classes('dialog-text')
            ui.label(self._generate_use()).classes('hint')
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Delete'), on_click=self._delete).classes('bad')
                ui.element('div').classes('space')
                Buttons.close(self.dialog.close)
                Buttons.default(say('Edit…'), on_click=partial(self._leave, self.on_edit))
                Buttons.primary(say('Sign in'), on_click=partial(self._leave, self.on_sign_in))

    def show(self):
        """
        Show the card.
        """
        with ui.dialog() as self.dialog:
            self.card = ui.card().props('flat').classes('dialog')
            ui.timer(1.0, self.codes.refresh)
        self._show()
        self.dialog.on('hide', self.dialog.delete)
        self.dialog.open()
