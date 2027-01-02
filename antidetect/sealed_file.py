import base64
import binascii
import hashlib
import hmac
import os
import secrets
import unicodedata
from pathlib import Path
from typing import BinaryIO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import ValidationError

from antidetect.constants import (
    NEWER_FILE_TEXT,
    SEALED_COMPUTER_FORMAT,
    SEALED_CONFIG_FORMAT,
    SEALED_FILE_FORMAT,
    SEALED_FILE_KIND,
)
from antidetect.structures import SealedFileHead


class SealedFileError(ValueError):
    """
    File under a password that is damaged, cut off or something else.
    """


class WrongPasswordError(SealedFileError):
    """
    Password that does not open a file.
    """


class NewerFileError(SealedFileError):
    """
    File of a newer version of the app.
    """


class FileKeys:
    """
    Keys that a password and the salt of a file give.
    """

    def __init__(self, password: str, salt: bytes):
        # Trap: 'й' has two forms, macOS gives it as two characters in the name of a file.
        text: str = unicodedata.normalize('NFKC', password)
        # Workaround: OpenSSL needs 128 MB here and answers 'memory limit exceeded' with its 32 MB.
        derived: bytes = hashlib.scrypt(
            text.encode(),
            salt=salt,
            n=1 << 17,
            r=8,
            p=1,
            maxmem=1 << 28,
            dklen=64,
        )
        self.cipher: AESGCM = AESGCM(derived[:32])
        self.password_mark: bytes = hmac.digest(
            derived[32:],
            b'password',
            'sha256',
        )

    @staticmethod
    def generate_nonce(index: int, is_last: bool) -> bytes:
        """
        Generate the nonce of a chunk, the last one has a mark that a cut file lacks.
        """
        return index.to_bytes(11, 'big') + bytes([is_last])


class SealedWriter:
    """
    New file under a password, it is encrypted in chunks and never lies open on the disk.
    """

    def __init__(
        self,
        path: Path,
        password: str,
        version: str,
        format_number: int = SEALED_FILE_FORMAT,
    ):
        self.path: Path = path
        self.chunk_size: int = 1 << 20
        self.chunk_index: int = 0
        self.waiting: bytearray = bytearray()
        salt: bytes = secrets.token_bytes(32)
        self.keys: FileKeys = FileKeys(password=password, salt=salt)
        head: SealedFileHead = SealedFileHead(
            kind=SEALED_FILE_KIND,
            format_number=format_number,
            version=version,
            salt=base64.b64encode(salt).decode(),
            password_mark=base64.b64encode(self.keys.password_mark).decode(),
        )
        self.head_line: bytes = head.model_dump_json().encode() + b'\n'
        self.file: BinaryIO = os.fdopen(
            os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
            'wb',
        )
        self.file.write(self.head_line)

    def _write_chunk(self, chunk: bytes, is_last: bool):
        """
        Encrypt a chunk, its place in the file and the head belong to its signature.
        """
        self.file.write(
            self.keys.cipher.encrypt(
                self.keys.generate_nonce(
                    index=self.chunk_index,
                    is_last=is_last,
                ),
                chunk,
                self.head_line,
            ),
        )
        self.chunk_index += 1

    def write(self, content: bytes):
        """
        Add bytes to the file.
        """
        self.waiting += content
        while len(self.waiting) > self.chunk_size:
            self._write_chunk(
                chunk=bytes(self.waiting[:self.chunk_size]),
                is_last=False,
            )
            del self.waiting[:self.chunk_size]

    def finish(self):
        """
        Write the last chunk and wait until the disk has everything.
        """
        self._write_chunk(chunk=bytes(self.waiting), is_last=True)
        self.waiting.clear()
        self.file.flush()
        os.fsync(self.file.fileno())
        self.file.close()

    def drop(self):
        """
        Close the file and delete it.
        """
        self.file.close()
        self.path.unlink(missing_ok=True)


class SealedReader:
    """
    File under a password that is decrypted in chunks, a changed or a cut one raises an error.
    """

    def __init__(self, path: Path):
        self.path: Path = path
        self.sealed_size: int = (1 << 20) + 16
        self.head_limit: int = 4096
        self.file: BinaryIO = path.open('rb')
        self.size: int = os.fstat(self.file.fileno()).st_size
        self.head_line: bytes = b''
        self.head: SealedFileHead | None = None
        self.keys: FileKeys | None = None
        self.chunk_index: int = 0
        self.next_sealed: bytes = b''
        self.opened: bytearray = bytearray()
        self.is_ended: bool = False

    @staticmethod
    def is_sealed(start: bytes) -> bool:
        """
        Check if a file is one under a password by its first bytes.
        """
        return start.startswith(b'{"kind":"%b"' % SEALED_FILE_KIND.encode())

    @staticmethod
    def has_settings(start: bytes) -> bool:
        """
        Check if a file under a password has more than profiles by its first bytes.
        """
        return start.startswith(
            tuple(
                b'{"kind":"%b","format_number":%d,' % (
                    SEALED_FILE_KIND.encode(),
                    format_number,
                )
                for format_number in (SEALED_CONFIG_FORMAT, SEALED_COMPUTER_FORMAT)
            ),
        )

    @property
    def passed_share(self) -> float:
        """
        Return how much of the file is read, from 0 to 1.
        """
        return self.file.tell() / self.size

    @staticmethod
    def generate_damage() -> SealedFileError:
        """
        Generate the error of a changed or a cut file.
        """
        return SealedFileError(
            'The file is damaged or not whole: copy it again, or export it again.',
        )

    def _parse_head(self) -> SealedFileHead:
        """
        Parse the open first line of the file.
        """
        try:
            head: SealedFileHead = SealedFileHead.model_validate_json(
                self.head_line,
            )

        except ValidationError:
            raise SealedFileError(
                'This is not a file of Export with logins.',
            ) from None

        if head.kind != SEALED_FILE_KIND:
            raise SealedFileError('This is not a file of Export with logins.')

        if head.format_number > SEALED_COMPUTER_FORMAT:
            raise NewerFileError(NEWER_FILE_TEXT.format(version=head.version))

        return head

    def read_head(self) -> SealedFileHead:
        """
        Read the open first line of the file.
        """
        if not self.head:
            self.head_line = self.file.readline(self.head_limit)
            self.head = self._parse_head()

        return self.head

    def rewind(self):
        """
        Go back to the first chunk.
        """
        self.file.seek(len(self.head_line))
        self.chunk_index = 0
        self.opened.clear()
        self.is_ended = False
        self.next_sealed = self.file.read(self.sealed_size)

    def unlock(self, password: str):
        """
        Check the password and stand at the first chunk.
        """
        head: SealedFileHead = self.read_head()
        try:
            salt: bytes = base64.b64decode(head.salt, validate=True)
            password_mark: bytes = base64.b64decode(
                head.password_mark,
                validate=True,
            )

        except binascii.Error:
            raise self.generate_damage() from None

        self.keys = FileKeys(password=password, salt=salt)
        if not hmac.compare_digest(self.keys.password_mark, password_mark):
            raise WrongPasswordError('The password does not fit this file.')

        self.rewind()

    def _open_chunk(self):
        """
        Decrypt the next chunk.
        """
        sealed: bytes = self.next_sealed
        self.next_sealed = self.file.read(self.sealed_size)
        is_last: bool = not self.next_sealed
        try:
            self.opened += self.keys.cipher.decrypt(
                self.keys.generate_nonce(
                    index=self.chunk_index,
                    is_last=is_last,
                ),
                sealed,
                self.head_line,
            )

        except (InvalidTag, ValueError):
            raise self.generate_damage() from None

        self.chunk_index += 1
        self.is_ended = is_last

    def is_at_end(self) -> bool:
        """
        Check if everything is read.
        """
        while not self.opened and not self.is_ended:
            self._open_chunk()

        return not self.opened

    def read(self, limit: int) -> bytes:
        """
        Read up to `limit` bytes, nothing at the end.
        """
        if self.is_at_end():
            return b''

        content: bytes = bytes(self.opened[:limit])
        del self.opened[:limit]

        return content

    def read_exact(self, size: int) -> bytes:
        """
        Read this number of bytes, a file with fewer is damaged.
        """
        content: bytearray = bytearray()
        while len(content) < size:
            part: bytes = self.read(size - len(content))
            if not part:
                raise self.generate_damage()

            content += part

        return bytes(content)

    def close(self):
        """
        Close the file.
        """
        self.file.close()
