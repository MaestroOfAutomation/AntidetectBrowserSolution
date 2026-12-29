from collections.abc import Collection

from antidetect.ai.structures import ValueKind, ValueSource
from antidetect.ai.value_book import ValueBook
from antidetect.login_vault import LoginVaultError
from antidetect.logins import LoginBook
from antidetect.structures import Profile, SiteLogin, TypedPart

PART_TITLES: dict[TypedPart, str] = {
    TypedPart.LOGIN: 'login',
    TypedPart.PASSWORD: 'password',
    TypedPart.CODE: '2FA key',
}


class LoginValues:
    """
    Accounts of the page Logins that a person has given to a task, each run gets its own ones.
    """

    def __init__(self, book: LoginBook):
        self.book: LoginBook = book

    @staticmethod
    def list_sources(
        prompt: str,
        source_by_name: dict[str, ValueSource],
    ) -> dict[str, ValueSource]:
        """
        Return the values of a task that come from accounts.
        """
        return {
            name: source_by_name[name]
            for name in ValueBook.list_names(prompt)
            if name in source_by_name and source_by_name[name].has_logins
        }

    @staticmethod
    def determine_part(source: ValueSource) -> TypedPart:
        """
        Return which part of an account a value is.
        """
        if source.kind is ValueKind.TWO_FACTOR:
            return TypedPart.CODE

        return source.login_part

    def is_password(self, source: ValueSource) -> bool:
        """
        Check if a value is the password of an account.
        """
        return self.determine_part(source) is TypedPart.PASSWORD

    def list_given(self, source: ValueSource) -> list[SiteLogin]:
        """
        Return the accounts that the person has chosen for a value and has not deleted.
        """
        return [
            login
            for login in self.book.list_logins()
            if login.login_id in source.login_ids
        ]

    def _is_own(self, login: SiteLogin, profile: Profile) -> bool:
        """
        Check if a profile has used an account or the account is limited to it.
        """
        return (
            profile.profile_id in login.used_at_by_profile
            or profile.profile_id in login.profile_ids
        )

    def _is_free(self, login: SiteLogin, taken_ids: Collection[str]) -> bool:
        """
        Check that no profile has used an account yet and no other run has it.
        """
        known_ids: set[str] = set(self.book.store.profile_by_id)

        return (
            login.login_id not in taken_ids
            and known_ids.isdisjoint(login.used_at_by_profile)
        )

    def _pick_login(
        self,
        name: str,
        logins: list[SiteLogin],
        profile: Profile | None,
        taken_ids: Collection[str],
    ) -> SiteLogin:
        """
        Return the account of a profile or the next free one, a new profile is not there yet.
        """
        shown_name: str = profile.name if profile else ''
        allowed: list[SiteLogin] = [
            login
            for login in logins
            if (
                self.book.is_allowed(login=login, profile=profile)
                if profile
                else not login.is_limited
            )
        ]
        own: list[SiteLogin] = [
            login
            for login in allowed
            if profile and self._is_own(login=login, profile=profile)
        ]
        if len(own) > 1:
            titles: str = ', '.join(login.title for login in own)
            raise LoginVaultError(
                f'{{{name}}}: {shown_name} uses several of the chosen logins: {titles}. Leave one '
                'of them in the task.',
            )

        if own:
            return own[0]

        if len(logins) == 1 and allowed:
            return allowed[0]

        for login in allowed:
            if self._is_free(login=login, taken_ids=taken_ids):
                return login

        if not profile:
            raise LoginVaultError(
                f'{{{name}}}: no free login is left for a new profile, choose more of them in the '
                'task.',
            )

        raise LoginVaultError(
            f'{{{name}}}: no free login is left for {shown_name}, choose more of them in the task.',
        )

    def pick(
        self,
        sources: dict[str, ValueSource],
        profile: Profile | None,
        taken_ids: Collection[str],
    ) -> dict[str, SiteLogin]:
        """
        Return the account of each value, one without the needed part raises an error.
        """
        login_by_name: dict[str, SiteLogin] = {}
        for name, source in sources.items():
            logins: list[SiteLogin] = self.list_given(source)
            if not logins:
                raise LoginVaultError(f'Choose a login for {{{name}}}.')

            login: SiteLogin = self._pick_login(
                name=name,
                logins=logins,
                profile=profile,
                taken_ids=taken_ids,
            )
            part: TypedPart = self.determine_part(source)
            if not login.has_part(part):
                part_title: str = PART_TITLES[part]
                raise LoginVaultError(
                    f'{{{name}}}: {login.title} has no {part_title}, add it on the page Logins.',
                )

            login_by_name[name] = login

        return login_by_name
