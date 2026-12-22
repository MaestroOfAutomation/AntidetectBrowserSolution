import ctypes
import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path

from loguru import logger

from antidetect.constants import (
    COOKIE_KEY_ITERATIONS,
    COOKIE_KEY_PASSWORD,
    COOKIE_KEY_SALT_BY_TAG,
    ENCRYPTED_COLUMNS,
)

AES_BLOCK_SIZE = 16
CC_ENCRYPT = 0
CC_DECRYPT = 1
CC_ALGORITHM_AES = 0
CC_OPTION_PKCS7_PADDING = 1


class CookieConverter:
    """
    Keys of the cookies and the passwords in a browser folder on macOS.
    """

    def __init__(self, default_path: Path):
        self.default_path: Path = default_path

    @staticmethod
    def _crypt(operation: int, tag: str, payload: bytes) -> bytes:
        """
        Encrypt or decrypt as Chrome does, with the key of a tag.
        """
        key: bytes = hashlib.pbkdf2_hmac(
            'sha1',
            COOKIE_KEY_PASSWORD,
            COOKIE_KEY_SALT_BY_TAG[tag],
            COOKIE_KEY_ITERATIONS,
            AES_BLOCK_SIZE,
        )
        output: ctypes.Array[ctypes.c_char] = ctypes.create_string_buffer(
            len(payload) + AES_BLOCK_SIZE,
        )
        output_size: ctypes.c_size_t = ctypes.c_size_t()
        status: int = ctypes.CDLL('/usr/lib/libSystem.B.dylib').CCCrypt(
            ctypes.c_uint32(operation),
            ctypes.c_uint32(CC_ALGORITHM_AES),
            ctypes.c_uint32(CC_OPTION_PKCS7_PADDING),
            key,
            ctypes.c_size_t(len(key)),
            b' ' * AES_BLOCK_SIZE,
            payload,
            ctypes.c_size_t(len(payload)),
            output,
            ctypes.c_size_t(len(output)),
            ctypes.byref(output_size),
        )
        if status:
            raise ValueError(f'CommonCrypto error {status}')

        return output.raw[:output_size.value]

    def _convert_file(self, file_name: str, tag: str) -> int:
        """
        Encrypt the values of one database that carry another tag again and count them.
        """
        path: Path = self.default_path / file_name
        if not path.exists():
            return 0

        table, column = ENCRYPTED_COLUMNS[file_name]
        converted_rows: list[tuple[bytes, int]] = []
        with closing(sqlite3.connect(path, timeout=1.0)) as connection:
            rows: list[tuple[int, bytes]] = connection.execute(
                f'SELECT rowid, {column} FROM {table} WHERE length({column}) > 3',
            ).fetchall()
            for row_id, encrypted_value in rows:
                old_tag: str = encrypted_value[:3].decode('latin-1')
                if old_tag == tag or old_tag not in COOKIE_KEY_SALT_BY_TAG:
                    continue

                value: bytes = self._crypt(
                    operation=CC_DECRYPT,
                    tag=old_tag,
                    payload=encrypted_value[3:],
                )
                new_value: bytes = self._crypt(
                    operation=CC_ENCRYPT,
                    tag=tag,
                    payload=value,
                )
                converted_rows.append((tag.encode() + new_value, row_id))
            with connection:
                connection.executemany(
                    f'UPDATE {table} SET {column} = ? WHERE rowid = ?',
                    converted_rows,
                )

        return len(converted_rows)

    def convert(self, tag: str):
        """
        Give the cookies and the passwords the key of the browser that starts next.
        """
        for file_name in ENCRYPTED_COLUMNS:
            try:
                count: int = self._convert_file(file_name=file_name, tag=tag)

            except (sqlite3.Error, ValueError) as error:
                logger.warning(
                    'Data of another browser not read',
                    file=file_name,
                    error=str(error),
                )
                continue

            if count:
                logger.info('Data of another browser taken over', file=file_name, count=count)
