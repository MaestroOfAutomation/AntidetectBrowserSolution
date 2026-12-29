import re
import struct
from hashlib import sha256

import aiohttp

from antidetect.constants import (
    ABS_IDENTITY_VERSION,
    CRX_MAGIC,
    CRX_SIGNATURE_CONTEXT,
    SHA256_SIGNATURE_PREFIX,
    WEB_STORE_FAILED_TEXT,
    WEB_STORE_GONE_TEXT,
    WEB_STORE_LINK_PATTERN,
    WEB_STORE_SIZE_TEXT,
    WEB_STORE_UNSIGNED_TEXT,
    WEB_STORE_URL,
)
from antidetect.extension_files import (
    ExtensionFormatError,
    ExtensionManifest,
    ExtensionReader,
)


class RsaKey:
    """
    Public RSA key of a .crx.
    """

    def __init__(self, content: bytes):
        # b'\x30\x82\x01\x22' + the algorithm + b'\x03\x82\x01\x0f\x00' + b'\x30\x82\x01\x0a' +
        # the modulus and the exponent.
        key_info, _ = self._parse_element(content)
        _, bits = self._parse_element(key_info)
        bit_string, _ = self._parse_element(bits)
        numbers, _ = self._parse_element(bit_string[1:])
        modulus, rest = self._parse_element(numbers)
        exponent, _ = self._parse_element(rest)
        self.modulus: int = int.from_bytes(modulus)
        self.exponent: int = int.from_bytes(exponent)

    @staticmethod
    def _parse_element(content: bytes) -> tuple[bytes, bytes]:
        """
        Parse the first element of DER and return the rest: b'\\x02\\x01\\x03!' -> b'\\x03', b'!'.
        """
        start: int = 2
        size: int = content[1]
        if size >= 0x80:
            start += size - 0x80
            size = int.from_bytes(content[2:start])

        return content[start:start + size], content[start + size:]

    def is_signed(self, signature: bytes, digest: bytes) -> bool:
        """
        Check a signature of PKCS#1 v1.5 over a SHA-256 digest.
        """
        size: int = (self.modulus.bit_length() + 7) // 8
        signed_info: bytes = SHA256_SIGNATURE_PREFIX + digest
        padding: bytes = b'\xff' * (size - len(signed_info) - 3)
        expected: bytes = b'\x00\x01' + padding + b'\x00' + signed_info
        number: int = int.from_bytes(signature)
        if len(signature) != size or number >= self.modulus:
            return False

        opened: int = pow(number, self.exponent, self.modulus)

        return opened.to_bytes(size) == expected


class WebStore:
    """
    Chrome Web Store as a source of .crx files.
    """

    def __init__(self):
        self.size_limit: int = ExtensionReader().size_limit
        self.timeout: aiohttp.ClientTimeout = aiohttp.ClientTimeout(
            total=None,
            sock_connect=30.0,
            sock_read=60.0,
        )

    @staticmethod
    def find_extension_id(text: str) -> str | None:
        """
        Find the id in a link: 'https://chromewebstore.google.com/detail/wallet/abcd…' -> 'abcd…'.
        """
        found: re.Match[str] | None = re.match(
            WEB_STORE_LINK_PATTERN,
            text.strip(),
        )

        return found[1] if found else None

    @staticmethod
    def check_signature(content: bytes, extension_id: str):
        """
        Raise when a .crx is not signed with the key of an extension.
        """
        # The login page of a Wi-Fi network answers here: b'<html>'.
        if not content.startswith(CRX_MAGIC):
            raise ExtensionFormatError(WEB_STORE_UNSIGNED_TEXT)

        reader: ExtensionReader = ExtensionReader()
        archive, key = reader.parse_crx(content)
        if not key or ExtensionManifest.generate_id(key) != extension_id:
            raise ExtensionFormatError(WEB_STORE_UNSIGNED_TEXT)

        header: dict[int, list[bytes]] = reader.parse_crx_header(content)
        signed_data: bytes = header[10000][0]
        digest: bytes = sha256(
            CRX_SIGNATURE_CONTEXT + struct.pack('<I', len(signed_data)) + signed_data + archive,
        ).digest()
        for raw_proof in header[2]:
            proof: dict[int, list[bytes]] = reader.parse_fields(raw_proof)
            try:
                is_signed: bool = proof[1][0] == key and RsaKey(key).is_signed(
                    signature=proof[2][0],
                    digest=digest,
                )

            except (IndexError, OverflowError):
                break

            if is_signed:
                return

        raise ExtensionFormatError(WEB_STORE_UNSIGNED_TEXT)

    async def _download(self, extension_id: str) -> bytes:
        """
        Download the .crx of an extension.
        """
        version: str = '.'.join(map(str, ABS_IDENTITY_VERSION))
        url: str = WEB_STORE_URL.format(
            version=version,
            extension_id=extension_id,
        )
        content: bytearray = bytearray()
        async with (
            aiohttp.ClientSession(timeout=self.timeout) as session,
            session.get(url) as response,
        ):
            # 404 for an id that the store does not have, 204 for an extension without a version
            # for this Chrome.
            if response.status in (204, 404):
                raise ExtensionFormatError(WEB_STORE_GONE_TEXT)

            response.raise_for_status()
            async for chunk in response.content.iter_chunked(1024 * 1024):
                content += chunk
                if len(content) > self.size_limit:
                    raise ExtensionFormatError(WEB_STORE_SIZE_TEXT)

        return bytes(content)

    async def fetch(self, extension_id: str) -> bytes:
        """
        Fetch the .crx of an extension with a checked signature.
        """
        try:
            content: bytes = await self._download(extension_id)

        except aiohttp.ClientResponseError as error:
            raise ExtensionFormatError(
                WEB_STORE_FAILED_TEXT.format(reason=f'HTTP {error.status}'),
            ) from error

        except (aiohttp.ClientError, TimeoutError) as error:
            raise ExtensionFormatError(
                WEB_STORE_FAILED_TEXT.format(reason=str(error) or 'no answer'),
            ) from error

        self.check_signature(content=content, extension_id=extension_id)

        return content
