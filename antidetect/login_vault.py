import base64
import binascii
import hashlib
import os
import secrets
import shutil
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from loguru import logger
from pydantic import ValidationError

from antidetect.constants import (
    CLOSED_COPY_ENDING,
    COPY_TIME_FORMAT,
    LOGINS_COPIES_DIR,
    LOGINS_DIR,
    LOGINS_FILE,
    LOGINS_FILE_FORMAT,
    LOGINS_HALF_PREFIX,
    LOGINS_PASSWORD_ENV,
)
from antidetect.store import Store
from antidetect.structures import (
    ComputerSlot,
    LoginRecords,
    PasswordSlot,
    RestoredCopy,
    SiteLogin,
    VaultCopy,
    VaultFile,
    VaultState,
    utc_now,
)
from antidetect.vault_keys import ComputerKeys


class LoginVaultError(ValueError):
    """
    Vault with the logins that does not open, or a password that does not fit.
    """


class LockedVaultError(LoginVaultError):
    """
    Vault whose key this computer does not have.
    """


class DamagedVaultError(LoginVaultError):
    """
    File of the vault that is cut off or changed.
    """


VAULT_ERRORS: tuple[type[Exception], ...] = (LoginVaultError, OSError)


class VaultCipher:
    """
    Encryption of the accounts with a random key, and of this key with a password.
    """

    @staticmethod
    def _generate_label(vault_id: str) -> bytes:
        """
        Generate the open words that belong to every encrypted text of a vault.
        """
        return f'abs-logins {LOGINS_FILE_FORMAT} {vault_id}'.encode()

    @staticmethod
    def _derive_key(password: str, salt: bytes) -> bytes:
        """
        Return the key that a password and a salt give.
        """
        # Trap: 'й' has two forms, macOS gives it as two characters in the name of a file.
        text: str = unicodedata.normalize('NFKC', password)

        return hashlib.scrypt(
            text.encode(),
            salt=salt,
            n=1 << 17,
            r=8,
            p=1,
            maxmem=1 << 28,
            dklen=32,
        )

    def seal_key(
        self,
        vault_id: str,
        key: bytes,
        password: str,
    ) -> PasswordSlot:
        """
        Encrypt the key of a vault with a password.
        """
        salt: bytes = secrets.token_bytes(32)
        nonce: bytes = secrets.token_bytes(12)
        cipher: AESGCM = AESGCM(self._derive_key(password=password, salt=salt))
        sealed_key: bytes = cipher.encrypt(
            nonce,
            key,
            self._generate_label(vault_id),
        )

        return PasswordSlot(
            salt=base64.b64encode(salt).decode(),
            nonce=base64.b64encode(nonce).decode(),
            sealed_key=base64.b64encode(sealed_key).decode(),
        )

    def open_key(self, vault: VaultFile, password: str) -> bytes:
        """
        Decrypt the key of a vault with a password.
        """
        slot: PasswordSlot = vault.password
        try:
            cipher: AESGCM = AESGCM(
                self._derive_key(
                    password=password,
                    salt=base64.b64decode(slot.salt),
                ),
            )

            return cipher.decrypt(
                base64.b64decode(slot.nonce),
                base64.b64decode(slot.sealed_key),
                self._generate_label(vault.vault_id),
            )

        except (InvalidTag, ValueError):
            raise LoginVaultError('The password does not fit.') from None

    def seal(self, vault: VaultFile, key: bytes, records: LoginRecords):
        """
        Put accounts into the file of a vault.
        """
        nonce: bytes = secrets.token_bytes(12)
        sealed: bytes = AESGCM(key).encrypt(
            nonce,
            records.model_dump_json().encode(),
            self._generate_label(vault.vault_id),
        )
        vault.nonce = base64.b64encode(nonce).decode()
        vault.sealed = base64.b64encode(sealed).decode()

    def open_records(
        self,
        vault: VaultFile,
        key: bytes,
    ) -> LoginRecords | None:
        """
        Return the accounts of a vault, None when the key is another one.
        """
        try:
            opened: bytes = AESGCM(key).decrypt(
                base64.b64decode(vault.nonce),
                base64.b64decode(vault.sealed),
                self._generate_label(vault.vault_id),
            )

            return LoginRecords.model_validate_json(opened)

        except (InvalidTag, binascii.Error):
            return None

        except ValueError:
            # The error of pydantic has the passwords: "input_value={'login': 'ann', ...".
            raise DamagedVaultError('The logins are damaged.') from None


class LoginVault:
    """
    Encrypted file with the accounts of all profiles, its key is with the user of the computer.
    """

    def __init__(self, store: Store):
        self.store: Store = store
        self.folder: Path = store.data_path / LOGINS_DIR
        self.path: Path = self.folder / LOGINS_FILE
        self.copies_path: Path = self.folder / LOGINS_COPIES_DIR
        self.computer_keys: ComputerKeys = ComputerKeys(self.folder)
        self.cipher: VaultCipher = VaultCipher()
        self.vault: VaultFile | None = None
        self.key: bytes = b''
        self.records: LoginRecords = LoginRecords()
        self.stamp: tuple[int, int, int] | None = None
        self.refusal: LoginVaultError | None = None
        self.refused_stamp: tuple[int, int, int] | None = None
        self.password_length: int = 8
        self.copy_count: int = 14

    def check_password(self, password: str):
        """
        Raise for a new password that is easy to guess.
        """
        if len(password) < self.password_length:
            raise LoginVaultError(
                f'Take a password of {self.password_length} characters or more.',
            )

    def _read_stamp(self) -> tuple[int, int, int] | None:
        """
        Return what changes with every save of the file, None without a file.
        """
        try:
            stat: os.stat_result = self.path.stat()

        except FileNotFoundError:
            return None

        return stat.st_mtime_ns, stat.st_ino, stat.st_size

    @staticmethod
    def read_file(path: Path) -> VaultFile:
        """
        Read a file with logins and leave it closed.
        """
        try:
            vault: VaultFile = VaultFile.model_validate_json(path.read_bytes())

        except ValidationError:
            raise DamagedVaultError(
                f'{path.name} is damaged, or it is not a file with logins.',
            ) from None

        if vault.format_number > LOGINS_FILE_FORMAT:
            raise LoginVaultError(
                'A newer version of the app has made this file: update the app first.',
            )

        return vault

    def _list_keys(self, vault: VaultFile) -> Iterator[bytes]:
        """
        Return the keys of this computer that can fit a vault, the slow ones last.
        """
        if self.key:
            yield self.key

        yield from self.computer_keys.load(
            vault_id=vault.vault_id,
            slots=vault.computers,
        )
        password: str = os.environ.get(LOGINS_PASSWORD_ENV, '')
        if password and vault.password:
            try:
                yield self.cipher.open_key(vault=vault, password=password)

            except LoginVaultError:
                logger.warning('ANTIDETECT_LOGINS_PASSWORD does not fit the logins')

    def _open(self, vault: VaultFile) -> tuple[bytes, LoginRecords]:
        """
        Return the key and the accounts of a file.
        """
        for key in self._list_keys(vault):
            records: LoginRecords | None = self.cipher.open_records(
                vault=vault,
                key=key,
            )
            if records is not None:
                return key, records

        if vault.password:
            raise LockedVaultError(
                'The key of the logins is not on this computer: type their recovery password.',
            )

        raise LockedVaultError(
            'The key of the logins is not on this computer, and they have no recovery password.',
        )

    def _load(self):
        """
        Read the file again when another process has changed it.
        """
        stamp: tuple[int, int, int] | None = self._read_stamp()
        if stamp == self.stamp:
            return

        if not stamp:
            self.vault = None
            self.key = b''
            self.records = LoginRecords()
            self.stamp = None
            return

        # 'security' can ask the person each time, one answer is enough for one file.
        if stamp == self.refused_stamp:
            raise self.refusal

        try:
            vault: VaultFile = self.read_file(self.path)
            self.key, self.records = self._open(vault)

        except LoginVaultError as error:
            self.refusal = error
            self.refused_stamp = stamp
            raise

        self.vault = vault
        self.stamp = stamp

    def try_again(self):
        """
        Look for the key once more, the keychain can be open now.
        """
        self.refused_stamp = None

    def read(self) -> LoginRecords:
        """
        Return the accounts, nobody changes them outside change().
        """
        self._load()

        return self.records

    def determine_state(self) -> VaultState:
        """
        Return if the vault is open, and where its key is.
        """
        try:
            self._load()

        except LockedVaultError as error:
            return VaultState(
                problem=str(error),
                has_password=bool(self.read_file(self.path).password),
            )

        except (LoginVaultError, OSError) as error:
            return VaultState(problem=str(error), is_damaged=True)

        if not self.vault:
            return VaultState()

        return VaultState(
            has_password=bool(self.vault.password),
            place=self.computer_keys.find_place(self.vault.computers),
        )

    def _write(self):
        """
        Save the file, only its owner reads it.
        """
        # A process that is killed in the middle of a save leaves '.tmp-x7k2' beside the file.
        for half_path in self.folder.rglob(f'{LOGINS_HALF_PREFIX}*'):
            half_path.unlink(missing_ok=True)
        self.store.write_atomic(
            path=self.path,
            text=self.vault.model_dump_json(),
        )
        self.stamp = self._read_stamp()

    def _keep_key(self):
        """
        Give the key of the vault to this computer.
        """
        password: str = os.environ.get(LOGINS_PASSWORD_ENV, '')
        slot: ComputerSlot | None = self.computer_keys.save(
            vault_id=self.vault.vault_id,
            key=self.key,
            can_use_file=not password,
        )
        if slot and slot not in self.vault.computers:
            self.vault.computers.append(slot)
        if password and not self.vault.password:
            self.vault.password = self.cipher.seal_key(
                vault_id=self.vault.vault_id,
                key=self.key,
                password=password,
            )
        if not slot and not self.vault.password:
            raise LoginVaultError('This computer has no place for the key of the logins.')

    def _create(self):
        """
        Make a vault with a new key.
        """
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.key = secrets.token_bytes(32)
        self.vault = VaultFile(
            vault_id=secrets.token_hex(8),
            nonce='',
            sealed='',
        )
        self._keep_key()

    def _list_copy_names(self) -> list[str]:
        """
        Return the names of the copies, the newest first: '2026-12-29 10-15-03'.
        """
        return sorted(
            (path.stem for path in self.copies_path.glob('????-??-?? ??-??-??*.json')),
            reverse=True,
        )

    def _save_copy(self, ending: str = ''):
        """
        Keep the file as it is now under the time of this moment.
        """
        if not self.path.exists():
            return

        self.copies_path.mkdir(mode=0o700, parents=True, exist_ok=True)
        made_at: datetime = datetime.now()
        while any(self.copies_path.glob(f'{made_at:{COPY_TIME_FORMAT}}*')):
            made_at += timedelta(seconds=1)
        copy_path: Path = self.copies_path / (
            f'{made_at:{COPY_TIME_FORMAT}}{ending}.json'
        )
        shutil.copyfile(self.path, copy_path)
        copy_path.chmod(0o600)
        # A closed copy, '2026-12-29 10-15-03 closed.json', waits for its key.
        names: list[str] = [
            name
            for name in self._list_copy_names()
            if not name.endswith(CLOSED_COPY_ENDING)
        ]
        for name in names[self.copy_count:]:
            (self.copies_path / f'{name}.json').unlink(missing_ok=True)

    def _save_day_copy(self):
        """
        Keep the file before the first change of a day.
        """
        day: str = f'{datetime.now():%Y-%m-%d} '
        if not any(name.startswith(day) for name in self._list_copy_names()):
            self._save_copy()

    def list_copies(self) -> list[VaultCopy]:
        """
        Return the copies with their times and the numbers of their accounts, the newest first.
        """
        copies: list[VaultCopy] = []
        for name in self._list_copy_names():
            try:
                _, records = self._open(
                    self.read_file(self.copies_path / f'{name}.json'),
                )
                login_count: int | None = len(records.logins)

            except (LoginVaultError, OSError):
                login_count = None
            copies.append(
                VaultCopy(
                    name=name,
                    made_at=datetime.strptime(name[:19], COPY_TIME_FORMAT),
                    login_count=login_count,
                ),
            )

        return copies

    def change_copies(self, change: Callable[[LoginRecords], None]) -> int:
        """
        Change the accounts of every copy, return how many copies this computer cannot open.
        """
        closed_count: int = 0
        with self.store.lock_logins():
            for name in self._list_copy_names():
                path: Path = self.copies_path / f'{name}.json'
                try:
                    vault: VaultFile = self.read_file(path)
                    key, records = self._open(vault)

                except LoginVaultError:
                    closed_count += 1
                    continue

                change(records)
                self.cipher.seal(vault=vault, key=key, records=records)
                self.store.write_atomic(path=path, text=vault.model_dump_json())

        return closed_count

    @contextmanager
    def change(self) -> Iterator[LoginRecords]:
        """
        Give the accounts for a change and save them, an error inside changes nothing.
        """
        with self.store.lock_logins():
            self._load()
            records: LoginRecords = self.records.model_copy(deep=True)
            yield records

            self._save_day_copy()
            if not self.vault:
                self._create()
            self.cipher.seal(vault=self.vault, key=self.key, records=records)
            self._write()
            self.records = records

    def set_password(self, password: str):
        """
        Set the recovery password, it opens the logins on every computer.
        """
        self.check_password(password)
        with self.store.lock_logins():
            self._load()
            if not self.vault:
                self._create()
                self.cipher.seal(
                    vault=self.vault,
                    key=self.key,
                    records=self.records,
                )
            self.vault.password = self.cipher.seal_key(
                vault_id=self.vault.vault_id,
                key=self.key,
                password=password,
            )
            self._write()
        logger.info('Recovery password of the logins set')

    def unlock(self, password: str):
        """
        Open logins from another computer and give their key to this one.
        """
        with self.store.lock_logins():
            vault: VaultFile = self.read_file(self.path)
            if not vault.password:
                raise LoginVaultError('These logins have no recovery password.')

            key: bytes = self.cipher.open_key(vault=vault, password=password)
            records: LoginRecords | None = self.cipher.open_records(
                vault=vault,
                key=key,
            )
            if records is None:
                raise DamagedVaultError('The logins are damaged.')

            self.vault = vault
            self.key = key
            self.records = records
            self._keep_key()
            self._write()
        logger.info('Logins unlocked')

    def open_file(self, path: Path, password: str) -> LoginRecords:
        """
        Return the accounts of an exported file.
        """
        vault: VaultFile = self.read_file(path)
        if not vault.password:
            raise LoginVaultError(
                'This file has no password: it opens only on the computer where it was made.',
            )

        records: LoginRecords | None = self.cipher.open_records(
            vault=vault,
            key=self.cipher.open_key(vault=vault, password=password),
        )
        if records is None:
            raise DamagedVaultError('The file is damaged: export it again.')

        return records

    def export(self, path: Path, password: str, records: LoginRecords):
        """
        Write accounts into a file that opens with a password.
        """
        self.check_password(password)
        key: bytes = secrets.token_bytes(32)
        vault: VaultFile = VaultFile(
            vault_id=secrets.token_hex(8),
            nonce='',
            sealed='',
        )
        vault.password = self.cipher.seal_key(
            vault_id=vault.vault_id,
            key=key,
            password=password,
        )
        self.cipher.seal(vault=vault, key=key, records=records)
        self.store.write_atomic(path=path, text=vault.model_dump_json())

    @staticmethod
    def _read_fields(login: SiteLogin) -> dict[str, object]:
        """
        Return the fields of an account that a person sees change.
        """
        return login.model_dump(exclude={'used_at_by_profile', 'changed_at'})

    def _merge_copy(
        self,
        copied: LoginRecords,
        present: LoginRecords,
    ) -> RestoredCopy:
        """
        Add to a copy what it cannot know and count what it changes.
        """
        present_by_id: dict[str, SiteLogin] = {
            login.login_id: login
            for login in present.logins
        }
        returned_count: int = 0
        changed_count: int = 0
        for login in copied.logins:
            known: SiteLogin | None = present_by_id.pop(login.login_id, None)
            if not known:
                returned_count += 1
                continue

            passkey_ids: set[str] = {
                passkey.passkey_id
                for passkey in login.passkeys
            }
            # A site takes no copy of a lost passkey, so a later one stays.
            login.passkeys += [
                passkey
                for passkey in known.passkeys
                if passkey.passkey_id not in passkey_ids
            ]
            login.used_at_by_profile |= known.used_at_by_profile
            if self._read_fields(login) != self._read_fields(known):
                login.changed_at = utc_now()
                changed_count += 1
        copied.logins += present_by_id.values()
        copied.deleted = present.deleted
        copied.is_link_told |= present.is_link_told

        return RestoredCopy(
            returned_count=returned_count,
            changed_count=changed_count,
        )

    def restore(self, name: str) -> RestoredCopy:
        """
        Bring the accounts of a copy back, what is here now becomes a copy and later ones stay.
        """
        if name not in self._list_copy_names():
            raise LoginVaultError('This copy is gone.')

        vault: VaultFile = self.read_file(self.copies_path / f'{name}.json')
        with self.store.lock_logins():
            key, copied = self._open(vault)
            present: LoginRecords = LoginRecords()
            try:
                self._load()
                present = self.records
                self._save_copy()

            except LoginVaultError as error:
                logger.warning('Logins replaced by a copy', error=str(error))
                self._save_copy(CLOSED_COPY_ENDING)
                self.vault = None

            restored: RestoredCopy = self._merge_copy(
                copied=copied,
                present=present,
            )
            if not self.vault:
                self.vault = vault
                self.key = key
            self.cipher.seal(vault=self.vault, key=self.key, records=copied)
            self._write()
            self.records = copied
        logger.info('Logins restored from a copy', copy=name)

        return restored

    def start_anew(self):
        """
        Put away logins that nobody can open, their file stays among the copies.
        """
        with self.store.lock_logins():
            self._save_copy(CLOSED_COPY_ENDING)
            self.path.unlink()
            self._load()
