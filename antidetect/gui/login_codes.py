import json
import time

from nicegui import ui
from nicegui.events import GenericEventArguments

from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.login_lines import LoginCodes
from antidetect.gui.widgets import Buttons, Toast
from antidetect.login_vault import VAULT_ERRORS
from antidetect.logins import LoginBook
from antidetect.structures import SiteLogin


class CodeDesk:
    """
    2FA codes of a profile or of a search, the only one goes to the clipboard at once.
    """

    def __init__(self, book: LoginBook):
        self.book: LoginBook = book

    def show(self, title: str, logins: list[SiteLogin]):
        """
        Show the codes of accounts, a click copies one.
        """
        codes: LoginCodes = LoginCodes()
        with ui.dialog() as dialog, ui.card().props('flat').classes('dialog'):
            ui.label(title).classes('dialog-title')
            with ui.element('div').classes('login-lines'):
                for login in logins:
                    with ui.element('div').classes('login-line'):
                        with ui.element('div').classes('login-name'):
                            ui.label(login.site).classes('login-site cut')
                            ui.label(login.login).classes('hint cut')
                        codes.add(login)
            with ui.element('div').classes('dialog-buttons'):
                Buttons.primary(say('Close'), on_click=dialog.close)
            ui.timer(1.0, codes.refresh)
        dialog.on('hide', dialog.delete)
        dialog.open()

    def copy(self, event: GenericEventArguments):
        """
        Answer a click on a key, CODE_SCRIPT waits with the clipboard.
        """
        profile_id: str = event.args['profile_id']
        try:
            logins: list[SiteLogin] = (
                self.book.list_with_codes(profile_id)
                if profile_id
                else [self.book.get_login(event.args['login_id'])]
            )

        except VAULT_ERRORS as error:
            Toast.error(say_finished(Formatter.save_error(error)))
            return

        if len(logins) == 1 and event.args['can_copy']:
            code: str = LoginCodes().maker.generate_code(
                key=logins[0].two_factor,
                at_s=time.time(),
            ).text
            note: str = say('Copied the code of {site}', site=logins[0].site)
            ui.run_javascript(f'codeAnswer.resolve({json.dumps([code, note])})')
        elif logins:
            self.show(
                title=(
                    say(
                        '2FA codes of {profile}',
                        profile=self.book.store.get_profile(profile_id).name,
                    )
                    if profile_id
                    else say('2FA code')
                ),
                logins=logins,
            )
