import math
import time
from collections.abc import Callable
from functools import partial
from typing import NamedTuple

from nicegui import ui

from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Buttons
from antidetect.structures import SiteLogin, TwoFactorCode, TwoFactorKey
from antidetect.two_factor import TwoFactorMaker


class CodeButton(NamedTuple):
    """
    Elements that change with the code of a 2FA key.
    """
    key: TwoFactorKey
    button: ui.button
    left_label: ui.label


class LoginCodes:
    """
    2FA codes on the screen with the seconds they live, a click copies one.
    """

    def __init__(self):
        self.maker: TwoFactorMaker = TwoFactorMaker()
        self.buttons: list[CodeButton] = []
        self.last_seconds: int = 5

    @staticmethod
    def _split(code: str) -> str:
        """
        Return a code in two parts: '482193' -> '482 193'.
        """
        middle: int = len(code) // 2

        return f'{code[:middle]} {code[middle:]}'

    def _show(self, line: CodeButton, now_s: float):
        """
        Show the code of a moment.
        """
        code: TwoFactorCode = self.maker.generate_code(key=line.key, at_s=now_s)
        left_s: int = math.ceil(code.left_s)
        line.left_label.set_text(say('{count} s', count=left_s))
        line.left_label.classes(
            replace='left warn' if left_s <= self.last_seconds else 'left muted',
        )
        if line.button.props.get('data-copy') != code.text:
            line.button.props['data-copy'] = code.text
            line.button.set_text(self._split(code.text))

    def refresh(self):
        """
        Show the codes of this moment and forget those that are gone from the screen.
        """
        now_s: float = time.time()
        self.buttons = [
            line
            for line in self.buttons
            if not line.button.is_deleted
        ]
        for line in self.buttons:
            self._show(line=line, now_s=now_s)

    def add(self, login: SiteLogin):
        """
        Add the code of an account to the current container.
        """
        with ui.element('div').classes('login-code'):
            button: ui.button = ui.button(color=None)
            button.props('flat no-caps').classes('code-digits')
            title: str = say('Copy the code of {site}', site=login.site)
            button.props['aria-label'] = title
            button.props['title'] = title
            button.props['data-copy-note'] = say('Copied the code')
            line: CodeButton = CodeButton(
                key=login.two_factor,
                button=button,
                left_label=ui.label(),
            )
        self.buttons.append(line)
        self._show(line=line, now_s=time.time())


class LoginLines:
    """
    List of accounts: the site, the login, the code and the button that signs in.
    """

    def __init__(
        self,
        state: GuiState,
        on_open: Callable[[SiteLogin], object],
        on_sign_in: Callable[[SiteLogin], object],
    ):
        self.state: GuiState = state
        self.on_open: Callable[[SiteLogin], object] = on_open
        self.on_sign_in: Callable[[SiteLogin], object] = on_sign_in
        self.codes: LoginCodes = LoginCodes()
        self.page_size: int = 50
        self.shown_count: int = self.page_size
        self.logins: list[SiteLogin] = []
        self.box: ui.element | None = None

    def _generate_details(self, login: SiteLogin) -> str:
        """
        Generate the second line of an account: 'ann@mail.example · passkey · only Shop DE'.
        """
        details: list[str] = [login.login or say('No login')]
        if login.passkeys:
            details.append(say('passkey'))
        if login.is_limited:
            profile_by_id = self.state.manager.store.profile_by_id
            names: list[str] = [
                profile_by_id[profile_id].name
                for profile_id in login.profile_ids
                if profile_id in profile_by_id
            ]
            shown: str = Formatter.join([*names, *login.tags])
            details.append(
                say('only {names}', names=shown)
                if shown
                else say('only a deleted profile'),
            )

        return ' · '.join(details)

    def _add_line(self, login: SiteLogin):
        """
        Add an account.
        """
        with ui.element('div').classes('login-line'):
            opener: ui.button = ui.button(
                color=None,
                on_click=partial(self.on_open, login),
            )
            opener.props('flat no-caps').classes('login-name')
            opener.props['aria-label'] = say('Open {title}', title=Formatter.login_title(login))
            with opener:
                ui.label(login.site).classes('login-site cut')
                ui.label(self._generate_details(login)).classes('hint cut')
            if login.two_factor:
                self.codes.add(login)
            else:
                ui.element('div')
            Buttons.default(
                say('Sign in'),
                on_click=partial(self.on_sign_in, login),
            ).classes('btn-row')

    def _show_more(self):
        """
        Show the next accounts of a long list.
        """
        self.shown_count += self.page_size
        self.show(self.logins)

    def show(self, logins: list[SiteLogin]):
        """
        Show accounts in place of the ones before.
        """
        self.logins = logins
        self.box.clear()
        with self.box:
            for login in logins[:self.shown_count]:
                self._add_line(login)
            left_count: int = len(logins) - self.shown_count
            if left_count > 0:
                Buttons.link(
                    say('Show {count} more', count=min(left_count, self.page_size)),
                    on_click=self._show_more,
                )
        self.codes.refresh()

    def render(self):
        """
        Add the list to the current container.
        """
        self.box = ui.element('div').classes('login-lines')
        ui.timer(1.0, self.codes.refresh)
