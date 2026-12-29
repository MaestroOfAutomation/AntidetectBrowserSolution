import base64
import binascii
import ctypes
import os
import secrets
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Protocol

from loguru import logger

from antidetect.constants import (
    LOGINS_HALF_PREFIX,
    LOGINS_KEY_SERVICE,
    LOGINS_KEY_SUFFIX,
)
from antidetect.structures import ComputerSlot, KeyPlace

KEY_ERRORS: tuple[type[Exception], ...] = (
    OSError,
    ValueError,
    subprocess.SubprocessError,
)


class KeyHolder(Protocol):
    """
    Place of this computer for the key of a vault.
    """
    place: KeyPlace

    def save(self, vault_id: str, key: bytes) -> str:
        """
        Keep a key and return what the vault has to remember about it.
        """

    def load(self, vault_id: str, sealed_key: str) -> bytes:
        """
        Return the key of a vault.
        """


class Keychain:
    """
    Keychain of macOS, the user of the computer opens it with the login.
    """
    place: KeyPlace = KeyPlace.KEYCHAIN

    def __init__(self):
        self.tool: str = '/usr/bin/security'
        # macOS can ask for the password of the keychain.
        self.timeout_s: float = 60.0

    def save(self, vault_id: str, key: bytes) -> str:
        """
        Keep a key in the keychain.
        """
        # Every program sees the arguments of a process, 'security -i' takes them from stdin.
        command: str = (
            f'add-generic-password -U -a "{vault_id}" -s "{LOGINS_KEY_SERVICE}" '
            f'-l "{LOGINS_KEY_SERVICE}" -w {key.hex()}\n'
        )
        subprocess.run(
            [self.tool, '-i'],
            input=command,
            capture_output=True,
            text=True,
            timeout=self.timeout_s,
            check=True,
        )

        return ''

    def load(self, vault_id: str, sealed_key: str) -> bytes:
        """
        Return the key of a vault from the keychain.
        """
        found: subprocess.CompletedProcess[str] = subprocess.run(
            [
                self.tool,
                'find-generic-password',
                '-a',
                vault_id,
                '-s',
                LOGINS_KEY_SERVICE,
                '-w',
            ],
            capture_output=True,
            text=True,
            timeout=self.timeout_s,
            check=True,
        )

        return bytes.fromhex(found.stdout.strip())


class DataBlob(ctypes.Structure):
    """
    DATA_BLOB of the Windows API.
    """
    _fields_ = (
        ('size', ctypes.c_uint32),
        ('content', ctypes.POINTER(ctypes.c_char)),
    )


class Dpapi:
    """
    Data protection of Windows, only the same user of the same computer opens the key.
    """
    place: KeyPlace = KeyPlace.DPAPI

    def __init__(self):
        # CRYPTPROTECT_UI_FORBIDDEN: a service without a desktop gets an error, not a window.
        self.flags: int = 1

    def _run(self, function_name: str, vault_id: str, content: bytes) -> bytes:
        """
        Encrypt or decrypt bytes, the id of the vault belongs to them.
        """
        function = getattr(ctypes.windll.crypt32, function_name)
        source: DataBlob = DataBlob(
            len(content),
            ctypes.create_string_buffer(content, len(content)),
        )
        salt: bytes = vault_id.encode()
        entropy: DataBlob = DataBlob(
            len(salt),
            ctypes.create_string_buffer(salt, len(salt)),
        )
        target: DataBlob = DataBlob()
        is_done: int = function(
            ctypes.byref(source),
            None,
            ctypes.byref(entropy),
            None,
            None,
            self.flags,
            ctypes.byref(target),
        )
        if not is_done:
            raise ctypes.WinError()

        try:
            return ctypes.string_at(target.content, target.size)

        finally:
            free = ctypes.windll.kernel32.LocalFree
            free.argtypes = [ctypes.c_void_p]
            free(ctypes.cast(target.content, ctypes.c_void_p))

    def save(self, vault_id: str, key: bytes) -> str:
        """
        Return a key that only this user opens.
        """
        sealed_key: bytes = self._run(
            function_name='CryptProtectData',
            vault_id=vault_id,
            content=key,
        )

        return base64.b64encode(sealed_key).decode()

    def load(self, vault_id: str, sealed_key: str) -> bytes:
        """
        Return the key of a vault.
        """
        return self._run(
            function_name='CryptUnprotectData',
            vault_id=vault_id,
            content=base64.b64decode(sealed_key),
        )


class SecretService:
    """
    Keyring of a Linux desktop, such as GNOME Keyring, KWallet or KeePassXC.
    """
    place: KeyPlace = KeyPlace.SECRET_SERVICE

    def __init__(self):
        self.tool: str = 'secret-tool'
        # The desktop asks for the password of a locked keyring.
        self.timeout_s: float = 60.0

    @staticmethod
    def is_here() -> bool:
        """
        Check if the computer has a desktop with a keyring.
        """
        return bool(
            shutil.which('secret-tool')
            and os.environ.get('DBUS_SESSION_BUS_ADDRESS'),
        )

    @staticmethod
    def _list_attributes(vault_id: str) -> list[str]:
        """
        Return the attributes that name the key of a vault.
        """
        return ['service', LOGINS_KEY_SERVICE, 'vault', vault_id]

    def save(self, vault_id: str, key: bytes) -> str:
        """
        Keep a key in the keyring.
        """
        subprocess.run(
            [
                self.tool,
                'store',
                f'--label={LOGINS_KEY_SERVICE}',
                *self._list_attributes(vault_id),
            ],
            input=key.hex(),
            capture_output=True,
            text=True,
            timeout=self.timeout_s,
            check=True,
        )

        return ''

    def load(self, vault_id: str, sealed_key: str) -> bytes:
        """
        Return the key of a vault from the keyring.
        """
        found: subprocess.CompletedProcess[str] = subprocess.run(
            [self.tool, 'lookup', *self._list_attributes(vault_id)],
            capture_output=True,
            text=True,
            timeout=self.timeout_s,
            check=True,
        )

        return bytes.fromhex(found.stdout.strip())


class KeyFile:
    """
    File beside the vault for a computer without a keyring, whoever reads the folder reads the key.
    """
    place: KeyPlace = KeyPlace.FILE

    def __init__(self, folder: Path):
        self.folder: Path = folder

    def _determine_path(self, vault_id: str) -> Path:
        """
        Return the file for the key of a vault, the copies of an older vault still need its own.
        """
        return self.folder / f'{vault_id}{LOGINS_KEY_SUFFIX}'

    def save(self, vault_id: str, key: bytes) -> str:
        """
        Write a key into a file of its owner.
        """
        part_path: Path = self.folder / f'{LOGINS_HALF_PREFIX}{secrets.token_hex(4)}'
        with os.fdopen(
            os.open(part_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
            'w',
        ) as file:
            file.write(key.hex())
        os.replace(part_path, self._determine_path(vault_id))

        return ''

    def load(self, vault_id: str, sealed_key: str) -> bytes:
        """
        Return the key of a vault from the file.
        """
        return bytes.fromhex(self._determine_path(vault_id).read_text(encoding='utf-8'))


class ComputerKeys:
    """
    Keys of vaults on this computer, in the safest place that it has.
    """

    def __init__(self, folder: Path):
        self.folder: Path = folder

    def _list_holders(self) -> list[KeyHolder]:
        """
        Return the places of this computer, the safest one first.
        """
        holders: list[KeyHolder] = []
        if sys.platform == 'darwin':
            holders.append(Keychain())
        elif sys.platform == 'win32':
            holders.append(Dpapi())
        elif SecretService.is_here():
            holders.append(SecretService())

        return [*holders, KeyFile(self.folder)]

    def find_place(self, slots: list[ComputerSlot]) -> KeyPlace | None:
        """
        Return where this computer has the key of a vault.
        """
        places: set[KeyPlace] = {slot.place for slot in slots}
        for holder in self._list_holders():
            if holder.place in places:
                return holder.place

        return None

    def save(
        self,
        vault_id: str,
        key: bytes,
        can_use_file: bool,
    ) -> ComputerSlot | None:
        """
        Keep a key in the first place that gives it back, None when only a file is left.
        """
        for holder in self._list_holders():
            if holder.place is KeyPlace.FILE and not can_use_file:
                continue

            try:
                sealed_key: str = holder.save(vault_id=vault_id, key=key)
                # 'security -i' ends with 0 also when the keychain is locked.
                is_kept: bool = holder.load(
                    vault_id=vault_id,
                    sealed_key=sealed_key,
                ) == key

            except KEY_ERRORS as error:
                logger.warning(
                    'Key of the logins not kept',
                    place=holder.place.value,
                    error=type(error).__name__,
                )
                continue

            if is_kept:
                return ComputerSlot(place=holder.place, sealed_key=sealed_key)

        return None

    def load(self, vault_id: str, slots: list[ComputerSlot]) -> list[bytes]:
        """
        Return the keys that this computer has for a vault.
        """
        keys: list[bytes] = []
        for holder in self._list_holders():
            for slot in slots:
                if slot.place is not holder.place:
                    continue

                try:
                    keys.append(
                        holder.load(
                            vault_id=vault_id,
                            sealed_key=slot.sealed_key,
                        ),
                    )

                except (*KEY_ERRORS, binascii.Error) as error:
                    # A folder from another computer: its key is there.
                    logger.debug(
                        'No key of the logins here',
                        place=holder.place.value,
                        error=type(error).__name__,
                    )
                    continue

        return keys
