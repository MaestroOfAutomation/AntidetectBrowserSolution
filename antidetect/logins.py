import re
from collections.abc import Collection, Iterable
from datetime import timedelta
from pathlib import Path
from urllib.parse import SplitResult, urlsplit

from loguru import logger

from antidetect.login_vault import LoginVault, LoginVaultError
from antidetect.store import Store
from antidetect.structures import (
    DeletedLogin,
    LoginChange,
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
    Accounts on sites with their passwords, 2FA keys and passkeys, for all profiles.
    """

    def __init__(self, store: Store):
        self.store: Store = store
        self.vault: LoginVault = LoginVault(store)
        self.use_interval: timedelta = timedelta(minutes=1)

    @staticmethod
    def _decode_host(host: str) -> str:
        """
        Return a host as people write it: 'xn--e1afmkfd.xn--p1ai' -> 'пример.рф'.
        """
        try:
            return host.encode('ascii').decode('idna')

        except UnicodeError:
            return host

    @classmethod
    def parse_site(cls, text: str) -> str:
        """
        Parse a site from an address: 'https://www.shop.example/login' -> 'shop.example'.
        """
        site: str = text.strip()
        address: str = site if '://' in site else f'https://{site}'
        try:
            host: str = urlsplit(address).hostname or ''
            # Chrome exports passwords of apps too: 'android://Kq7@com.shop.app/'.
            parts: SplitResult = urlsplit(address)
            if parts.scheme not in ('http', 'https') or '@' in parts.netloc:
                host = ''

        except ValueError:
            host = ''

        is_site: bool = '.' in host or host == 'localhost'
        if not is_site or re.search(r'\s', host):
            raise LoginVaultError('Type the address of the site: github.com')

        return cls._decode_host(host).removeprefix('www.')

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

    @classmethod
    def is_for_host(cls, site: str, host: str) -> bool:
        """
        Check if a page belongs to a site: 'accounts.shop.example' belongs to 'shop.example'.
        """
        shown_site: str = cls._decode_host(site)
        shown_host: str = cls._decode_host(host)

        return shown_host == shown_site or shown_host.endswith(f'.{shown_site}')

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
            key=lambda login: (
                profile.profile_id not in login.used_at_by_profile
            ),
        )

    def search(self, text: str) -> list[SiteLogin]:
        """
        Return the accounts with all words of a search: 'github ann'.
        """
        words: list[str] = text.casefold().split()
        found: list[SiteLogin] = []
        for login in self.list_logins():
            profile_ids: set[str] = {*login.profile_ids, *login.used_at_by_profile}
            names: list[str] = [
                self.store.profile_by_id[profile_id].name
                for profile_id in profile_ids
                if profile_id in self.store.profile_by_id
            ]
            known: str = '\n'.join([
                login.site,
                login.login,
                login.note,
                *login.tags,
                *names,
            ]).casefold()
            if all(word in known for word in words):
                found.append(login)

        return found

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
        is_known: bool = any(
            (known.rp_id, known.user_id) == (passkey.rp_id, passkey.user_id)
            for known in login.passkeys
        )
        # Google asks at 'accounts.google.com' for a passkey of 'google.com'.
        is_near: bool = (
            self.is_for_host(site=login.site, host=passkey.rp_id)
            or self.is_for_host(site=passkey.rp_id, host=login.site)
        )

        return is_known or (
            is_near
            and self._is_same_account(
                login=login,
                site=login.site,
                name=passkey.user_name,
            )
        )

    @staticmethod
    def generate_deleted_passkey(
        login: SiteLogin,
        passkey: Passkey,
    ) -> DeletedLogin:
        """
        Generate the record of the trash for a passkey, without the password of its account.
        """
        return DeletedLogin(
            login=SiteLogin(
                login_id=login.login_id,
                site=login.site,
                login=login.login,
                passkeys=[passkey],
                profile_ids=login.profile_ids,
                tags=login.tags,
            ),
            is_passkey=True,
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
                    site=self.parse_site(passkey.rp_id),
                    login=passkey.user_name,
                )
                records.logins.append(owner)
            # WebAuthn: an authenticator keeps one passkey for a user of a site.
            replaced: list[Passkey] = [
                known
                for known in owner.passkeys
                if known.rp_id == passkey.rp_id
                and known.user_id == passkey.user_id
            ]
            # A site can refuse the new one after that, then the old one still signs in.
            records.deleted += [
                self.generate_deleted_passkey(login=owner, passkey=known)
                for known in replaced
            ]
            owner.passkeys = [
                known
                for known in owner.passkeys
                if known not in replaced
            ] + [passkey]
            owner.used_at_by_profile[profile.profile_id] = utc_now()
            owner.changed_at = utc_now()

        return owner

    def _find_saved(
        self,
        logins: list[SiteLogin],
        site: str,
        name: str,
        profile_id: str,
    ) -> SiteLogin | None:
        """
        Return the account that a browser has saved a password for, the one of the nearest site.
        """
        found: list[SiteLogin] = [
            login
            for login in logins
            if self.is_for_host(site=login.site, host=site)
            and login.login.casefold() == name.casefold()
            and (name or profile_id in login.profile_ids)
        ]

        return max(found, key=lambda login: len(login.site), default=None)

    def take_saved(
        self,
        profile: Profile,
        address: str,
        name: str,
        password: str,
    ):
        """
        Save a password of a browser, a new account is only for the profile of this browser.
        """
        site: str = self.parse_site(address)
        profile_id: str = profile.profile_id
        with self.vault.change() as records:
            login: SiteLogin | None = self._find_saved(
                logins=records.logins,
                site=site,
                name=name,
                profile_id=profile_id,
            )
            if not login:
                login = SiteLogin(
                    site=site,
                    address=self.parse_address(address),
                    login=name,
                    profile_ids=[profile_id],
                )
                records.logins.append(login)
            if not self.is_allowed(login=login, profile=profile):
                login.profile_ids.append(profile_id)
            login.password = password
            login.used_at_by_profile[profile_id] = utc_now()
            login.changed_at = utc_now()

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
        passkey_ids: set[str] = {
            passkey.passkey_id
            for passkey in newer.passkeys
        }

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

    def unite_with(
        self,
        logins: list[SiteLogin],
        taken: SiteLogin,
    ) -> SiteLogin | None:
        """
        Add an account to others or to the one that it is, return that one.
        """
        known: SiteLogin | None = self._find_twin(logins=logins, taken=taken)
        if known:
            logins[logins.index(known)] = self._unite(known=known, taken=taken)
        else:
            logins.append(taken)

        return known

    @staticmethod
    def _move_profiles(
        login: SiteLogin,
        id_by_id: dict[str, str],
    ) -> SiteLogin:
        """
        Return an account with the ids that its profiles have on this computer.
        """
        return login.model_copy(update={
            # Trap: without the id of a missing profile '[]' would mean every profile.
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
        known_id_by_id: dict[str, str] = {}
        with self.vault.change() as records:
            for login in logins:
                known: SiteLogin | None = self.unite_with(
                    logins=records.logins,
                    taken=self._move_profiles(login=login, id_by_id=id_by_id),
                )
                if known:
                    known_id_by_id[login.login_id] = known.login_id
                else:
                    added_count += 1
        united_count: int = len(known_id_by_id)
        logger.info('Logins imported', added=added_count, united=united_count)

        return TakenLogins(
            added_count=added_count,
            united_count=united_count,
            id_by_id=known_id_by_id,
        )

    @staticmethod
    def _find_row(logins: list[SiteLogin], row: SiteLogin) -> SiteLogin | None:
        """
        Return the account that a row of a table is about.
        """
        for known in logins:
            is_same: bool = (
                known.site == row.site
                and known.login.casefold() == row.login.casefold()
            )
            if is_same and (row.login or known.password == row.password):
                return known

        return None

    @staticmethod
    def _list_changes(known: SiteLogin, row: SiteLogin) -> dict[str, object]:
        """
        Return the fields that a row of a table changes in an account, its empty cells do not.
        """
        value_by_name: dict[str, object] = {
            'password': row.password,
            'two_factor': row.two_factor,
            'backup_codes': row.backup_codes,
            'note': row.note,
            'address': row.address,
        }
        if known.address:
            del value_by_name['address']

        return {
            name: value
            for name, value in value_by_name.items()
            if value and value != getattr(known, name)
        }

    def compare(self, rows: list[SiteLogin]) -> list[LoginChange]:
        """
        Return what each account of a table changes here.
        """
        logins: list[SiteLogin] = [*self.vault.read().logins]
        changes: list[LoginChange] = []
        for row in rows:
            known: SiteLogin | None = self._find_row(logins=logins, row=row)
            if not known:
                logins.append(row)
                changes.append(LoginChange.NEW)
            elif self._list_changes(known=known, row=row):
                changes.append(LoginChange.CHANGED)
            else:
                changes.append(LoginChange.SAME)

        return changes

    def take_table(self, rows: Iterable[SiteLogin]):
        """
        Add the accounts of a table, a second import of it changes nothing.
        """
        with self.vault.change() as records:
            for row in rows:
                known: SiteLogin | None = self._find_row(
                    logins=records.logins,
                    row=row,
                )
                if not known:
                    records.logins.append(row)
                    continue

                changes: dict[str, object] = self._list_changes(
                    known=known,
                    row=row,
                )
                if changes:
                    index: int = records.logins.index(known)
                    records.logins[index] = known.model_copy(
                        update=changes | {'changed_at': utc_now()},
                    )

    def import_file(self, path: Path, password: str) -> TakenLogins:
        """
        Add the accounts of an exported file.
        """
        records: LoginRecords = self.vault.open_file(
            path=path,
            password=password,
        )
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
        Return the accounts that one of the profiles has used or that are limited to it.
        """
        return [
            login
            for login in self.list_logins()
            if not login.used_at_by_profile.keys().isdisjoint(profile_ids)
            or not set(login.profile_ids).isdisjoint(profile_ids)
        ]

    def list_with_codes(self, profile_id: str) -> list[SiteLogin]:
        """
        Return the accounts of a profile that have a 2FA key.
        """
        return [
            login
            for login in self.list_used([profile_id])
            if login.two_factor
        ]

    def list_code_owners(self) -> set[str]:
        """
        Return the ids of the profiles that have an account with a 2FA key.
        """
        return {
            profile_id
            for login in self.vault.read().logins
            if login.two_factor
            for profile_id in (*login.used_at_by_profile, *login.profile_ids)
        }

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
