import re

import aiohttp

from antidetect.constants import (
    ABS_IDENTITY_VERSION,
    CRX_MAGIC,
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
    def check_id(content: bytes, extension_id: str):
        """
        Raise when a file is not the signed .crx of an extension.
        """
        # The login page of a Wi-Fi network answers here: b'<html>'.
        if not content.startswith(CRX_MAGIC):
            raise ExtensionFormatError(WEB_STORE_UNSIGNED_TEXT)

        _, key = ExtensionReader().parse_crx(content)
        if ExtensionManifest.generate_id(key) != extension_id:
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

        self.check_id(content=content, extension_id=extension_id)

        return content
