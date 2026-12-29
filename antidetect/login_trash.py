from collections.abc import Collection
from datetime import timedelta
from functools import partial

from loguru import logger

from antidetect.constants import TRASH_DAYS
from antidetect.logins import LoginBook, LoginNotFoundError
from antidetect.structures import (
    DeletedLogin,
    LoginRecords,
    Passkey,
    SiteLogin,
    utc_now,
)


class LoginTrash:
    """
    Deleted accounts and passkeys, encrypted beside the others, each one can come back.
    """

    def __init__(self, book: LoginBook):
        self.book: LoginBook = book
        self.keep_time: timedelta = timedelta(days=TRASH_DAYS)

    def list_deleted(self) -> list[DeletedLogin]:
        """
        Return the deleted accounts and passkeys, the last one first.
        """
        return sorted(
            self.book.vault.read().deleted,
            key=lambda deleted: deleted.deleted_at,
            reverse=True,
        )

    def delete_login(self, login_id: str) -> str:
        """
        Move an account with its passkeys into the trash and return its id there.
        """
        with self.book.vault.change() as records:
            login: SiteLogin = self.book.get_login(login_id)
            records.logins = [
                known
                for known in records.logins
                if known.login_id != login_id
            ]
            deleted: DeletedLogin = DeletedLogin(login=login)
            records.deleted.append(deleted)
        logger.info('Login deleted')

        return deleted.deleted_id

    def delete_passkey(self, login_id: str, passkey_id: str) -> str:
        """
        Move a passkey of an account into the trash and return its id there.
        """
        with self.book.vault.change() as records:
            found: list[tuple[SiteLogin, Passkey]] = [
                (login, passkey)
                for login in records.logins
                for passkey in login.passkeys
                if login.login_id == login_id
                and passkey.passkey_id == passkey_id
            ]
            if not found:
                raise LoginNotFoundError('This passkey is deleted.')

            login, passkey = found[0]
            deleted: DeletedLogin = self.book.generate_deleted_passkey(
                login=login,
                passkey=passkey,
            )
            login.passkeys.remove(passkey)
            login.changed_at = utc_now()
            records.deleted.append(deleted)
        logger.info('Passkey deleted')

        return deleted.deleted_id

    def _put_back(self, logins: list[SiteLogin], deleted: DeletedLogin):
        """
        Add something deleted to the accounts.
        """
        for login in logins:
            if deleted.is_passkey and login.login_id == deleted.login.login_id:
                login.passkeys += deleted.login.passkeys
                login.changed_at = utc_now()
                return

        self.book.unite_with(logins=logins, taken=deleted.login)

    def restore(self, deleted_id: str) -> DeletedLogin:
        """
        Take an account or a passkey back, an account that was made anew meanwhile gets the rest.
        """
        with self.book.vault.change() as records:
            deleted: DeletedLogin | None = next(
                (
                    deleted
                    for deleted in records.deleted
                    if deleted.deleted_id == deleted_id
                ),
                None,
            )
            if not deleted:
                raise LoginNotFoundError('It is not in the trash any more.')

            records.deleted.remove(deleted)
            self._put_back(logins=records.logins, deleted=deleted)
        logger.info('Login restored')

        return deleted

    @staticmethod
    def _erase(
        records: LoginRecords,
        deleted_ids: set[str],
        login_ids: set[str],
        passkey_ids: set[str],
    ):
        """
        Take accounts and passkeys out of the vault or of one of its copies.
        """
        records.deleted = [
            deleted
            for deleted in records.deleted
            if deleted.deleted_id not in deleted_ids
            and deleted.login.login_id not in login_ids
        ]
        records.logins = [
            login
            for login in records.logins
            if login.login_id not in login_ids
        ]
        deleted_logins: list[SiteLogin] = [
            deleted.login
            for deleted in records.deleted
        ]
        for login in [*records.logins, *deleted_logins]:
            login.passkeys = [
                passkey
                for passkey in login.passkeys
                if passkey.passkey_id not in passkey_ids
            ]

    def erase(self, deleted_ids: Collection[str]) -> int:
        """
        Delete for good, also in the copies, and return how many copies this computer cannot open.
        """
        records: LoginRecords = self.book.vault.read()
        erased: list[DeletedLogin] = [
            deleted
            for deleted in records.deleted
            if deleted.deleted_id in deleted_ids
        ]
        kept_logins: list[SiteLogin] = [
            *records.logins,
            *(
                deleted.login
                for deleted in records.deleted
                if deleted.deleted_id not in deleted_ids
            ),
        ]
        passkeys: list[Passkey] = [
            passkey
            for deleted in erased
            for passkey in deleted.login.passkeys
        ]
        erase = partial(
            self._erase,
            deleted_ids={deleted.deleted_id for deleted in erased},
            login_ids={
                deleted.login.login_id
                for deleted in erased
                if not deleted.is_passkey
            } - {login.login_id for login in kept_logins},
            passkey_ids={passkey.passkey_id for passkey in passkeys} - {
                passkey.passkey_id
                for login in kept_logins
                for passkey in login.passkeys
            },
        )
        with self.book.vault.change() as records:
            erase(records)
        closed_count: int = self.book.vault.change_copies(erase)
        logger.info('Deleted logins erased', count=len(erased), closed_copies=closed_count)

        return closed_count

    def clean(self) -> int:
        """
        Delete for good what lies in the trash for too long and return its number.
        """
        old_ids: list[str] = [
            deleted.deleted_id
            for deleted in self.list_deleted()
            if utc_now() - deleted.deleted_at > self.keep_time
        ]
        if old_ids:
            self.erase(old_ids)

        return len(old_ids)
