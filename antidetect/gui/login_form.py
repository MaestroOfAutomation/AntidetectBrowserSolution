import re
from collections.abc import Callable
from functools import partial

from nicegui import ui
from nicegui.events import UploadEventArguments

from antidetect.ai.structures import ValueSource
from antidetect.ai.value_maker import PasswordMaker
from antidetect.gui.constants import FILE_PICK_HANDLER
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.login_texts import (
    ADDRESS_HINT,
    BACKUP_CODES_HINT,
    LIMIT_HINT,
    LOGIN_FILE_SIZE_LIMIT,
    PICTURE_PASTE_HANDLER,
)
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Buttons, PropertySheet, TagsField, Toast
from antidetect.launcher import BrowserSession
from antidetect.login_vault import VAULT_ERRORS, LoginVaultError
from antidetect.logins import LoginBook
from antidetect.qr_codes import PageQrReader, QrCodeError
from antidetect.store import Store
from antidetect.structures import Profile, SiteLogin, TwoFactorKey, utc_now
from antidetect.two_factor import TwoFactorError, TwoFactorMaker


class LoginForm:
    """
    Fields of an account: the site, the login, the password and the 2FA key, the rest below.
    """

    def __init__(
        self,
        state: GuiState,
        on_saved: Callable[[SiteLogin], object],
        login: SiteLogin | None = None,
        profile: Profile | None = None,
    ):
        self.state: GuiState = state
        self.on_saved: Callable[[SiteLogin], object] = on_saved
        self.book: LoginBook = state.manager.logins
        self.known: SiteLogin | None = login
        self.profile: Profile | None = profile
        self.maker: TwoFactorMaker = TwoFactorMaker()
        self.page_reader: PageQrReader = PageQrReader()
        self.tags: list[str] = list(login.tags) if login else []
        self.tags_field: TagsField = TagsField(self)
        self.has_key: bool = bool(login and login.two_factor)
        self.dialog: ui.dialog | None = None
        self.upload: ui.upload | None = None
        self.page_button: ui.button | None = None
        self.site_input: ui.input | None = None
        self.login_input: ui.input | None = None
        self.password_input: ui.input | None = None
        self.key_input: ui.input | None = None
        self.address_input: ui.input | None = None
        self.codes_input: ui.textarea | None = None
        self.note_input: ui.textarea | None = None
        self.profile_select: ui.select | None = None

    def _take_key(self, text: str):
        """
        Put the key of a QR code into its field, with the site and the login that it names.
        """
        self.key_input.error = None
        key: TwoFactorKey = self.maker.parse_key(text)
        self.key_input.set_value(text)
        site: str = self.maker.find_site(key.site)
        if site and not self.site_input.value:
            self.site_input.set_value(site)
        if key.account and not self.login_input.value:
            self.login_input.set_value(key.account)

    async def _take_picture(self, event: UploadEventArguments):
        """
        Take the key from a picture with a QR code.
        """
        self.upload.reset()
        try:
            link: str = self.page_reader.reader.read(await event.file.read())
            self._take_key(link)

        except (QrCodeError, TwoFactorError) as error:
            self.key_input.error = say_finished(str(error))

    def _list_sessions(self) -> list[BrowserSession]:
        """
        Return the open browsers, the one of the form's profile first.
        """
        profile_ids: list[str] = sorted(
            self.state.manager.store.profile_by_id,
            key=lambda profile_id: (
                not self.profile
                or profile_id != self.profile.profile_id
            ),
        )

        return [
            session
            for profile_id in profile_ids
            if (session := self.state.manager.get_session(profile_id))
        ]

    async def _take_from_page(self):
        """
        Take the key from the QR code that a site shows in an open profile.
        """
        self.page_button.props('loading')
        try:
            link: str = await self.page_reader.find(self._list_sessions())
            self._take_key(link)

        except (QrCodeError, TwoFactorError) as error:
            self.key_input.error = say_finished(str(error))

        finally:
            self.page_button.props(remove='loading')

    def _parse_key(self) -> TwoFactorKey | None:
        """
        Parse the typed key, the empty field of a known account keeps the key that it has.
        """
        text: str = (self.key_input.value or '').strip()
        if not text:
            return self.known.two_factor if self.has_key else None

        return self.maker.parse_key(text)

    def _generate_login(self) -> SiteLogin | None:
        """
        Generate the account of the form, None with the reasons at its fields.
        """
        for field in (self.site_input, self.key_input, self.address_input):
            field.error = None
        site_text: str = self.site_input.value or ''
        try:
            site: str = self.book.parse_site(site_text)

        except LoginVaultError as error:
            self.site_input.error = say_finished(str(error))
            return None

        address: str = (self.address_input.value or '').strip()
        try:
            address = self.book.parse_address(address or site_text)

        except LoginVaultError as error:
            self.address_input.error = say_finished(str(error))
            return None

        try:
            two_factor: TwoFactorKey | None = self._parse_key()

        except TwoFactorError as error:
            self.key_input.error = say_finished(str(error))
            return None

        self.tags_field.take_typed()
        login: SiteLogin = self.known or SiteLogin(
            site=site,
            used_at_by_profile=(
                {self.profile.profile_id: utc_now()}
                if self.profile
                else {}
            ),
        )

        return login.model_copy(update={
            'site': site,
            'address': address,
            'login': (self.login_input.value or '').strip(),
            'password': self.password_input.value or '',
            'two_factor': two_factor,
            'backup_codes': re.findall(r'\S+', self.codes_input.value or ''),
            'note': (self.note_input.value or '').strip(),
            'profile_ids': list(self.profile_select.value or []),
            'tags': self.tags,
        })

    def _save(self):
        """
        Save the account, wrong fields say what to change.
        """
        login: SiteLogin | None = self._generate_login()
        if not login:
            return

        try:
            if self.known:
                # A site can get a passkey for the account while its form is open.
                current: SiteLogin = self.book.get_login(login.login_id)
                login = login.model_copy(update={
                    'passkeys': current.passkeys,
                    'used_at_by_profile': current.used_at_by_profile,
                })
            self.book.save_login(login)

        except VAULT_ERRORS as error:
            Toast.error(say_finished(Formatter.save_error(error)))
            return

        self.dialog.close()
        self.on_saved(login)

    @staticmethod
    def _add_input(
        title: str,
        value: str,
        placeholder: str = '',
        is_secret: bool = False,
    ) -> ui.input:
        """
        Add a field, the password manager of the person's own browser leaves it alone.
        """
        text_input: ui.input = ui.input(
            value=value,
            placeholder=placeholder,
            password=is_secret,
            password_toggle_button=is_secret,
        )
        text_input.without_auto_validation()
        # Chrome offers its own passwords in a field with 'off', not in one for a new password.
        autocomplete: str = 'new-password' if is_secret else 'off'
        text_input.props(f'outlined dense autocomplete={autocomplete} spellcheck=false')
        text_input.classes('w-full')
        PropertySheet.name_control(control=text_input, title=title)

        return text_input

    def _add_password(self):
        """
        Add the password with the button that makes a new one.
        """
        with (
            PropertySheet.add_row(say('Password')),
            ui.element('div').classes('typed-line'),
        ):
            self.password_input = self._add_input(
                title=say('Password'),
                value=self.known.password if self.known else '',
                is_secret=True,
            )
            Buttons.icon(
                icon='casino',
                label=say('Generate a password'),
                on_click=lambda: self.password_input.set_value(
                    PasswordMaker.make(ValueSource()),
                ),
            )

    def _forget_key(self, button: ui.button):
        """
        Leave the account without its 2FA key once the form is saved.
        """
        self.has_key = False
        self.key_input.props['placeholder'] = say(
            'The key is deleted when you press Save',
        )
        button.set_visibility(False)

    def _add_key(self):
        """
        Add the 2FA key with the ways to take it from a QR code.
        """
        with PropertySheet.add_row(say('2FA key')):
            self.key_input = self._add_input(
                title=say('2FA key'),
                value='',
                placeholder=(
                    say('There is one, type another to replace it')
                    if self.has_key
                    else 'JBSW Y3DP EHPK 3PXP'
                ),
                is_secret=True,
            )
            self.upload = ui.upload(
                max_file_size=LOGIN_FILE_SIZE_LIMIT,
                on_upload=self._take_picture,
                auto_upload=True,
            ).classes('hidden')
            upload_id: str = str(self.upload.id)
            self.key_input.on(
                'paste',
                js_handler=PICTURE_PASTE_HANDLER.replace('UPLOAD_ID', upload_id),
            )
            with ui.element('div').classes('sheet-line long'):
                ui.label(say('Or its QR code:')).classes('hint')
                Buttons.link(say('from a picture')).on(
                    'click',
                    js_handler=FILE_PICK_HANDLER.replace('UPLOAD_ID', upload_id),
                )
                self.page_button = Buttons.link(
                    say('from the open page of a profile'),
                    on_click=self._take_from_page,
                )
                self.page_button.set_visibility(bool(self._list_sessions()))
                if self.has_key:
                    ui.element('div').classes('space')
                    delete_button: ui.button = Buttons.link(say('Delete the key'))
                    delete_button.classes('bad').on_click(
                        partial(self._forget_key, delete_button),
                    )

    def _add_more(self):
        """
        Add the fields that few accounts need.
        """
        known: SiteLogin = self.known or SiteLogin(site='')
        with ui.element('div').classes('sheet') as sheet:
            with PropertySheet.add_row(say('Backup codes')):
                self.codes_input = ui.textarea(value='\n'.join(known.backup_codes))
                self.codes_input.props('outlined dense autogrow').classes('w-full mono')
                PropertySheet.name_control(self.codes_input, say('Backup codes'))
                ui.label(say(BACKUP_CODES_HINT)).classes('hint')
            with PropertySheet.add_row(say('Login page')):
                self.address_input = self._add_input(
                    title=say('Login page'),
                    value=known.address,
                    placeholder='https://shop.example/login',
                )
                ui.label(say(ADDRESS_HINT)).classes('hint')
            with PropertySheet.add_row(say('Note')):
                self.note_input = ui.textarea(value=known.note)
                self.note_input.props('outlined dense autogrow').classes('w-full')
                PropertySheet.name_control(self.note_input, say('Note'))
            with PropertySheet.add_row(say('Only profiles')):
                store: Store = self.state.manager.store
                name_by_id: dict[str, str] = {
                    profile.profile_id: profile.name
                    for profile in store.profile_by_id.values()
                }
                self.profile_select = ui.select(
                    name_by_id,
                    value=[
                        profile_id
                        for profile_id in known.profile_ids
                        if profile_id in name_by_id
                    ],
                    multiple=True,
                    with_input=True,
                )
                self.profile_select.props('outlined dense options-dense use-chips')
                self.profile_select.classes('w-full')
                PropertySheet.name_control(self.profile_select, say('Only profiles'))
            with PropertySheet.add_row(say('Only tags')):
                self.tags_field.render()
                ui.label(say(LIMIT_HINT)).classes('hint')
        PropertySheet.add_toggle(
            title=say('More'),
            sheet=sheet,
            is_open=known.is_limited,
        ).move(target_index=sheet.parent_slot.children.index(sheet))

    def show(self):
        """
        Show the form.
        """
        title: str = say('Edit the login') if self.known else say('New login')
        with ui.dialog() as self.dialog, ui.card().props('flat').classes('dialog'):
            ui.label(title).classes('dialog-title')
            with ui.element('div').classes('sheet'):
                with PropertySheet.add_row(say('Site')):
                    self.site_input = self._add_input(
                        title=say('Site'),
                        value=self.known.site if self.known else '',
                        placeholder='github.com',
                    )
                with PropertySheet.add_row(say('Login')):
                    self.login_input = self._add_input(
                        title=say('Login'),
                        value=self.known.login if self.known else '',
                        placeholder='ann@mail.example',
                    )
                self._add_password()
                self._add_key()
            self._add_more()
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Cancel'), on_click=self.dialog.close)
                Buttons.primary(say('Save'), on_click=self._save)
        if not self.known:
            self.site_input.props('autofocus')
        for field in (
                self.site_input,
                self.login_input,
                self.password_input,
                self.key_input,
        ):
            field.on('keydown.enter', self._save)
        self.dialog.on('hide', self.dialog.delete)
        self.dialog.open()
