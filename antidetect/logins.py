from collections.abc import Collection, Iterable
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

from loguru import logger

from antidetect.login_vault import LoginVault, LoginVaultError
from antidetect.store import Store
from antidetect.structures import (
    LoginRecords,
    Passkey,
    Profile,
    SiteLogin,
    TakenLogins,
    TwoFactorKey,
    utc_now,
)


class LoginNotFoundError(LoginVaultError):
    """
    Account that somebody has deleted.
    """


class LoginBook:
    """
    Accounts on sites for all profiles: logins, passwords, 2FA keys, backup codes and passkeys.
    """

    def __init__(self, store: Store):
        self.store: Store = store
        self.vault: LoginVault = LoginVault(store)
        self.use_interval: timedelta = timedelta(minutes=1)

    @staticmethod
    def parse_site(text: str) -> str:
        """
        Parse a site from an address: 'https://www.shop.example/login' -> 'shop.example'.
        """
        site: str = text.strip()
        address: str = site if '://' in site else f'https://{site}'
        try:
            host: str = urlsplit(address).hostname or ''

        except ValueError:
            host = ''

        is_site: bool = bool(host) and not any(letter.isspace() for letter in host)
        if not is_site or ('.' not in host and host != 'localhost'):
            raise LoginVaultError('Type the address of the site: github.com')

        return host.removeprefix('www.')

    @classmethod
    def parse_address(cls, text: str) -> str:
        """
        Return the page with the login form, nothing for a bare site: 'shop.example' -> ''.
        """
        site: str = cls.parse_site(text)
        address: str = text.strip()
        if address.rstrip('/').casefold() in (site, f'www.{site}'):
            return ''

        return address if '://' in address else f'https://{address}'

    @staticmethod
    def is_for_host(site: str, host: str) -> bool:
        """
        Check if a page belongs to a site: 'accounts.shop.example' belongs to 'shop.example'.
        """
        return host == site or host.endswith(f'.{site}')

    @staticmethod
    def is_allowed(login: SiteLogin, profile: Profile) -> bool:
        """
        Check if a profile may use an account.
        """
        return (
            not login.is_limited
            or profile.profile_id in login.profile_ids
            or not set(login.tags).isdisjoint(profile.tags)
        )

    def list_logins(self) -> list[SiteLogin]:
        """
        Return all accounts by site and login.
        """
        return sorted(
            self.vault.read().logins,
            key=lambda login: (login.site.casefold(), login.login.casefold()),
        )

    def list_for_profile(self, profile: Profile) -> list[SiteLogin]:
        """
        Return the accounts that a profile may use, those that it has used first.
        """
        allowed: list[SiteLogin] = [
            login
            for login in self.list_logins()
            if self.is_allowed(login=login, profile=profile)
        ]

        return sorted(
            allowed,
            key=lambda login: profile.profile_id not in login.used_at_by_profile,
        )

    def find_login(self, login_id: str) -> SiteLogin | None:
        """
        Return an account, None when nobody has it.
        """
        for login in self.vault.read().logins:
            if login.login_id == login_id:
                return login

        return None

    def get_login(self, login_id: str) -> SiteLogin:
        """
        Return an account.
        """
        login: SiteLogin | None = self.find_login(login_id)
        if not login:
            raise LoginNotFoundError('This login is deleted.')

        return login

    def save_login(self, login: SiteLogin):
        """
        Add an account or save its new fields.
        """
        login = login.model_copy(update={'changed_at': utc_now()}, deep=True)
        with self.vault.change() as records:
            for index, known in enumerate(records.logins):
                if known.login_id == login.login_id:
                    records.logins[index] = login
                    return

            records.logins.append(login)

    def delete_login(self, login_id: str):
        """
        Delete an account with its passkeys.
        """
        with self.vault.change() as records:
            records.logins = [
                login
                for login in records.logins
                if login.login_id != login_id
            ]
        logger.info('Login deleted')

    def mark_used(self, login_id: str, profile_id: str):
        """
        Remember that a profile has used an account.
        """
        used_at = self.get_login(login_id).used_at_by_profile.get(profile_id)
        if used_at and utc_now() - used_at < self.use_interval:
            return

        with self.vault.change() as records:
            for login in records.logins:
                if login.login_id == login_id:
                    login.used_at_by_profile[profile_id] = utc_now()

    def mark_link_told(self):
        """
        Remember that the person knows how one account links two profiles.
        """
        with self.vault.change() as records:
            records.is_link_told = True

    def list_passkeys(
        self,
        rp_id: str,
        profile: Profile,
    ) -> list[tuple[SiteLogin, Passkey]]:
        """
        Return the passkeys that a profile may use on a site, the newest ones first.
        """
        found: list[tuple[SiteLogin, Passkey]] = [
            (login, passkey)
            for login in self.list_for_profile(profile)
            for passkey in login.passkeys
            if passkey.rp_id == rp_id
        ]

        return sorted(
            found,
            key=lambda pair: pair[1].created_at,
            reverse=True,
        )

    @staticmethod
    def _is_same_account(login: SiteLogin, site: str, name: str) -> bool:
        """
        Check if an account is on a site under a login.
        """
        return (
            bool(name)
            and login.site == site
            and login.login.casefold() == name.casefold()
        )

    def _is_owner(self, login: SiteLogin, passkey: Passkey) -> bool:
        """
        Check if an account is the one that a site has made a passkey for.
        """
        return any(
            (known.rp_id, known.user_id) == (passkey.rp_id, passkey.user_id)
            for known in login.passkeys
        ) or self._is_same_account(
            login=login,
            site=passkey.rp_id.removeprefix('www.'),
            name=passkey.user_name,
        )

    def add_passkey(
        self,
        passkey: Passkey,
        profile: Profile,
        login_id: str | None = None,
    ) -> SiteLogin:
        """
        Add a new passkey to an account, by default to the one of its login or to a new one.
        """
        with self.vault.change() as records:
            owner: SiteLogin | None = next(
                (
                    login
                    for login in records.logins
                    if (
                        login.login_id == login_id
                        if login_id
                        else self.is_allowed(login=login, profile=profile)
                        and self._is_owner(login=login, passkey=passkey)
                    )
                ),
                None,
            )
            if not owner:
                owner = SiteLogin(
                    site=passkey.rp_id.removeprefix('www.'),
                    login=passkey.user_name,
                )
                records.logins.append(owner)
            # WebAuthn: an authenticator keeps one passkey for a user of a site.
            owner.passkeys = [
                known
                for known in owner.passkeys
                if (known.rp_id, known.user_id) != (passkey.rp_id, passkey.user_id)
            ] + [passkey]
            owner.used_at_by_profile[profile.profile_id] = utc_now()
            owner.changed_at = utc_now()

        return owner

    @staticmethod
    def _unite(known: SiteLogin, taken: SiteLogin) -> SiteLogin:
        """
        Return an account with what only one of its two copies has, the later change wins.
        """
        newer, older = (
            (taken, known)
            if taken.changed_at > known.changed_at
            else (known, taken)
        )
        passkey_ids: set[str] = {passkey.passkey_id for passkey in newer.passkeys}

        return newer.model_copy(update={
            'login_id': known.login_id,
            'profile_ids': list(dict.fromkeys([*known.profile_ids, *taken.profile_ids])),
            'tags': list(dict.fromkeys([*known.tags, *taken.tags])),
            'password': newer.password or older.password,
            'two_factor': newer.two_factor or older.two_factor,
            'backup_codes': newer.backup_codes or older.backup_codes,
            'note': newer.note or older.note,
            'passkeys': [
                *newer.passkeys,
                *(
                    passkey
                    for passkey in older.passkeys
                    if passkey.passkey_id not in passkey_ids
                ),
            ],
            'used_at_by_profile': {
                **older.used_at_by_profile,
                **newer.used_at_by_profile,
            },
        })

    @staticmethod
    def _is_fitting(known: SiteLogin, taken: SiteLogin) -> bool:
        """
        Check that two records of one account do not contradict each other.
        """
        is_password_same: bool = (
            not known.password
            or not taken.password
            or known.password == taken.password
        )
        is_key_same: bool = (
            not known.two_factor
            or not taken.two_factor
            or known.two_factor.secret == taken.two_factor.secret
        )

        return (
            is_password_same
            and is_key_same
            and known.is_limited == taken.is_limited
        )

    def _find_twin(
        self,
        logins: list[SiteLogin],
        taken: SiteLogin,
    ) -> SiteLogin | None:
        """
        Return the account that is the same as one from a file.
        """
        for known in logins:
            if known.login_id == taken.login_id:
                return known

        for known in logins:
            is_same: bool = self._is_same_account(
                login=known,
                site=taken.site,
                name=taken.login,
            )
            if is_same and self._is_fitting(known=known, taken=taken):
                return known

        return None

    @staticmethod
    def _move_profiles(
        login: SiteLogin,
        id_by_id: dict[str, str],
    ) -> SiteLogin:
        """
        Return an account with the ids that its profiles have on this computer.
        """
        return login.model_copy(update={
            # An id without a profile here stays: without it all profiles get the account.
            'profile_ids': [
                id_by_id.get(profile_id, profile_id)
                for profile_id in login.profile_ids
            ],
            'used_at_by_profile': {
                id_by_id[profile_id]: used_at
                for profile_id, used_at in login.used_at_by_profile.items()
                if profile_id in id_by_id
            },
        })

    def take(
        self,
        logins: Iterable[SiteLogin],
        id_by_id: dict[str, str],
    ) -> TakenLogins:
        """
        Add accounts of a file to those that are here, nothing here is lost.
        """
        added_count: int = 0
        united_count: int = 0
        with self.vault.change() as records:
            for login in logins:
                taken: SiteLogin = self._move_profiles(
                    login=login,
                    id_by_id=id_by_id,
                )
                known: SiteLogin | None = self._find_twin(
                    logins=records.logins,
                    taken=taken,
                )
                if known:
                    records.logins[records.logins.index(known)] = self._unite(
                        known=known,
                        taken=taken,
                    )
                    united_count += 1
                else:
                    records.logins.append(taken)
                    added_count += 1
        logger.info('Logins imported', added=added_count, united=united_count)

        return TakenLogins(added_count=added_count, united_count=united_count)

    def import_file(self, path: Path, password: str) -> TakenLogins:
        """
        Add the accounts of an exported file.
        """
        records: LoginRecords = self.vault.open_file(path=path, password=password)
        profile_ids: dict[str, str] = {
            profile_id: profile_id
            for profile_id in self.store.profile_by_id
        }

        return self.take(logins=records.logins, id_by_id=profile_ids)

    def export_file(self, path: Path, password: str) -> int:
        """
        Write all accounts into a file under a password, return their number.
        """
        logins: list[SiteLogin] = self.list_logins()
        self.vault.export(
            path=path,
            password=password,
            records=LoginRecords(logins=logins),
        )
        logger.info('Logins exported', count=len(logins))

        return len(logins)

    def list_used(self, profile_ids: Collection[str]) -> list[SiteLogin]:
        """
        Return the accounts that belong to profiles: used in one of them or limited to it.
        """
        return [
            login
            for login in self.list_logins()
            if not login.used_at_by_profile.keys().isdisjoint(profile_ids)
            or not set(login.profile_ids).isdisjoint(profile_ids)
        ]

    def find_two_factor(
        self,
        host: str,
        logins: list[SiteLogin],
    ) -> TwoFactorKey | None:
        """
        Return the 2FA key of a site, None when several of these accounts are there.
        """
        keys: list[TwoFactorKey] = [
            login.two_factor
            for login in logins
            if login.two_factor and self.is_for_host(site=login.site, host=host)
        ]

        return keys[0] if len(keys) == 1 else None
