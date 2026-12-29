import asyncio
from functools import partial

from loguru import logger
from patchright.async_api import (
    CDPSession,
    Error as PlaywrightError,
)

from antidetect.abs_features import AbsFeatures
from antidetect.constants import SAVED_PASSWORDS_FEATURE
from antidetect.launcher import BrowserSession
from antidetect.login_vault import VAULT_ERRORS
from antidetect.logins import LoginBook
from antidetect.store import ProfileNotFoundError
from antidetect.structures import BrowserKind, Profile


class SavedPasswordDesk:
    """
    Passwords that people save in abs, the browser itself gives them to the vault.
    """

    def __init__(self, book: LoginBook):
        self.book: LoginBook = book
        self.devtools_by_session: dict[BrowserSession, CDPSession] = {}

    def has_feature(self) -> bool:
        """
        Check if the installed abs tells the app about a saved password.
        """
        features: AbsFeatures = AbsFeatures(self.book.store.settings)

        return SAVED_PASSWORDS_FEATURE in features.list_names()

    def is_on(self, profile: Profile) -> bool:
        """
        Check if the vault takes the passwords of a profile, a throwaway one leaves nothing here.
        """
        return (
            self.book.store.settings.takes_saved_passwords
            and profile.browser is BrowserKind.ABS
            and not profile.throwaway
            and self.has_feature()
        )

    def _take(self, session: BrowserSession, event: dict[str, str]):
        """
        Add a password that a person has just saved to the vault.
        """
        profile_name: str = session.profile.name
        try:
            self.book.take_saved(
                profile=self.book.store.get_profile(session.profile.profile_id),
                address=event['url'],
                name=event['username'],
                password=event['password'],
            )

        except (ProfileNotFoundError, *VAULT_ERRORS) as error:
            logger.warning(
                'Password stays only in the browser',
                profile=profile_name,
                error=str(error),
            )
            return

        logger.info('Password of the browser saved in Logins', profile=profile_name)

    async def attach(self, session: BrowserSession):
        """
        Take the passwords that a person saves in a browser from now on.
        """
        if session in self.devtools_by_session:
            return

        if not await asyncio.to_thread(self.is_on, session.profile):
            return

        # The keychain can ask for its password here, not after the button 'Save'.
        await asyncio.to_thread(self.book.vault.determine_state)
        try:
            devtools: CDPSession = (
                await session.context.browser.new_browser_cdp_session()
            )
            devtools.on('Browser.passwordSaved', partial(self._take, session))
            await devtools.send(
                'Browser.setSavedPasswordEvents',
                {'enabled': True},
            )

        except PlaywrightError as error:
            logger.warning(
                'Passwords of a browser stay in it',
                profile=session.profile.name,
                error=error.message,
            )
            return

        self.devtools_by_session[session] = devtools

    def forget(self, session: BrowserSession):
        """
        Forget a browser that is closed.
        """
        self.devtools_by_session.pop(session, None)

    async def detach(self, session: BrowserSession):
        """
        Leave the passwords of a running browser to it.
        """
        devtools: CDPSession | None = self.devtools_by_session.pop(session, None)
        if not devtools:
            return

        try:
            await devtools.detach()

        except PlaywrightError as error:
            logger.warning(
                'Browser goes on without Logins',
                profile=session.profile.name,
                error=error.message,
            )
