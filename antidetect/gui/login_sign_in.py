from datetime import datetime
from functools import partial

from loguru import logger
from nicegui import background_tasks, ui
from patchright.async_api import Error as PlaywrightError

from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.launch import ProfileStarter
from antidetect.gui.login_texts import (
    LINK_WARNING_TEXT,
    SIGN_IN_DONE_TEXT,
    SIGN_IN_NOTHING_TEXT,
    SIGN_IN_PASSKEY_TEXT,
    SIGN_IN_REFUSED_TEXTS,
    SIGN_IN_WAIT_TEXT,
    TYPED_PART_TITLES,
)
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import (
    Buttons,
    ConfirmDialog,
    PropertySheet,
    Toast,
)
from antidetect.launcher import BrowserSession
from antidetect.login_vault import VAULT_ERRORS
from antidetect.logins import LoginBook
from antidetect.sign_in import SignIn, SignInError
from antidetect.structures import Profile, SignInEnd, SiteLogin


class SignInDialog:
    """
    Sign-in with an account in a profile that the person chooses.
    """

    def __init__(
        self,
        state: GuiState,
        starter: ProfileStarter,
        login: SiteLogin,
    ):
        self.state: GuiState = state
        self.starter: ProfileStarter = starter
        self.login: SiteLogin = login
        self.book: LoginBook = state.manager.logins
        self.dialog: ui.dialog | None = None
        self.profile_select: ui.select | None = None
        self.link_label: ui.label | None = None

    def _is_news(self, profile_id: str) -> bool:
        """
        Check if this sign-in links a profile with others and the person does not know it yet.
        """
        others: set[str] = self.login.used_at_by_profile.keys() - {profile_id}
        is_linking: bool = (
            profile_id not in self.login.used_at_by_profile
            and not others.isdisjoint(self.state.manager.store.profile_by_id)
        )

        return is_linking and not self.book.vault.read().is_link_told

    def _show_end(self, end: SignInEnd):
        """
        Show what the profile has typed: 'Typed at shop.example: login, password.'.
        """
        if end.refused:
            Toast.error(say(SIGN_IN_REFUSED_TEXTS[end.refused]))
            return

        if end.typed:
            parts: str = ', '.join(say(TYPED_PART_TITLES[part]) for part in end.typed)
            Toast.show(say(SIGN_IN_DONE_TEXT, site=self.login.site, parts=parts))
            return

        Toast.show(
            say(SIGN_IN_PASSKEY_TEXT)
            if self.login.passkeys
            else say(SIGN_IN_NOTHING_TEXT, site=self.login.site),
        )

    async def _type(self, profile_id: str):
        """
        Start the profile when it is closed and let it type the account.
        """
        is_running: bool = await self.starter.start(profile_id)
        session: BrowserSession | None = self.state.manager.get_session(profile_id)
        if not is_running or not session:
            problem: str | None = self.state.problem_by_profile.get(profile_id)
            if problem:
                Toast.error(problem)
            return

        Toast.show(say(SIGN_IN_WAIT_TEXT))
        try:
            end: SignInEnd = await SignIn(
                session=session,
                book=self.book,
                login=self.login,
            ).run()

        except (SignInError, *VAULT_ERRORS) as error:
            Toast.error(say_finished(str(error)))
            return

        except PlaywrightError as error:
            logger.warning('Login not typed', error=error.message[:300])
            reason: str = Formatter.save_error(error)
            Toast.error(say('The sign-in stopped: {reason}', reason=reason))
            return

        self.state.mark_changed()
        self._show_end(end)

    def _start(self, profile_id: str):
        """
        Begin the sign-in, the page stays free meanwhile.
        """
        if self._is_news(profile_id):
            self.book.mark_link_told()
        # A dialog that closes would take the notices of its own task along.
        background_tasks.create(
            self._type(profile_id),
            context=ui.context.client,
        )

    def _take_choice(self):
        """
        Begin the sign-in in the chosen profile.
        """
        profile_id: str | None = self.profile_select.value
        if not profile_id:
            self.profile_select.error = say('Choose a profile.')
            return

        self.dialog.close()
        self._start(profile_id)

    def _show_link(self):
        """
        Show once that the chosen profile gets linked with another one.
        """
        profile_id: str | None = self.profile_select.value
        is_news: bool = bool(profile_id) and self._is_news(profile_id)
        self.link_label.set_text(say(LINK_WARNING_TEXT) if is_news else '')

    def _choose_first(self, profiles: list[Profile]) -> str | None:
        """
        Return the profile that has used the account last, or the only one.
        """
        used_at_by_profile: dict[str, datetime] = self.login.used_at_by_profile
        used: list[str] = sorted(
            {profile.profile_id for profile in profiles} & used_at_by_profile.keys(),
            key=used_at_by_profile.get,
        )
        if used:
            return used[-1]

        return profiles[0].profile_id if len(profiles) == 1 else None

    def start_in(self, profile: Profile):
        """
        Sign in in a known profile, once with the warning that this links two of them.
        """
        if not self._is_news(profile.profile_id):
            self._start(profile.profile_id)
            return

        ConfirmDialog.show(
            title=say('Sign in to {site}', site=self.login.site),
            text=say(LINK_WARNING_TEXT),
            button_title=say('Sign in'),
            on_confirm=partial(self._start, profile.profile_id),
            cancel_title=say('Cancel'),
            is_danger=False,
        )

    def show(self):
        """
        Ask for the profile.
        """
        profiles: list[Profile] = sorted(
            (
                profile
                for profile in self.state.manager.store.profile_by_id.values()
                if self.book.is_allowed(login=self.login, profile=profile)
            ),
            key=lambda profile: Formatter.sort_name(profile.name),
        )
        if not profiles:
            Toast.error(say('No profile can use this login. Change who can in its card.'))
            return

        with ui.dialog() as self.dialog, ui.card().props('flat').classes('dialog'):
            ui.label(
                say('Sign in to {site}', site=self.login.site),
            ).classes('dialog-title')
            with ui.element('div').classes('sheet'), PropertySheet.add_row(say('Profile')):
                self.profile_select = ui.select(
                    {profile.profile_id: profile.name for profile in profiles},
                    value=self._choose_first(profiles),
                    with_input=True,
                    on_change=self._show_link,
                )
                self.profile_select.props('outlined dense options-dense autofocus')
                self.profile_select.classes('w-full')
                PropertySheet.name_control(self.profile_select, say('Profile'))
            self.link_label = ui.label().classes('hint warn')
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Cancel'), on_click=self.dialog.close)
                Buttons.primary(say('Sign in'), on_click=self._take_choice)
        self._show_link()
        self.dialog.on('hide', self.dialog.delete)
        self.dialog.open()
