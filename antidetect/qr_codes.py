import asyncio
import base64
from collections.abc import Iterable
from io import BytesIO

from loguru import logger
from patchright.async_api import (
    CDPSession,
    Error as PlaywrightError,
    Page,
)
from PIL import Image, UnidentifiedImageError

from antidetect.launcher import BrowserSession


class QrCodeError(ValueError):
    """
    Picture without a QR code of an authenticator app.
    """


class QrReader:
    """
    QR codes of authenticator apps in a picture of any size.
    """

    @staticmethod
    def _open_picture(content: bytes) -> Image.Image:
        """
        Return the picture of a file on white, a transparent one is black on black.
        """
        try:
            picture: Image.Image = Image.open(BytesIO(content)).convert('RGBA')

        except (
            Image.DecompressionBombError,
            OSError,
            UnidentifiedImageError,
        ) as error:
            raise QrCodeError(
                'This file is not a picture: take a PNG or JPEG.',
            ) from error

        white: Image.Image = Image.new('RGBA', picture.size, 'white')

        return Image.alpha_composite(white, picture).convert('L')

    def list_links(self, content: bytes) -> list[str]:
        """
        Return the links of authenticator apps in a picture.
        """
        # The app starts without 'zxingcpp', it is needed only here.
        import zxingcpp

        barcodes: list[zxingcpp.Barcode] = zxingcpp.read_barcodes(
            self._open_picture(content),
            formats=zxingcpp.BarcodeFormat.QRCode,
        )

        return list(dict.fromkeys(
            barcode.text
            for barcode in barcodes
            if barcode.text.casefold().startswith(('otpauth://', 'otpauth-migration://'))
        ))

    def read(self, content: bytes) -> str:
        """
        Return the link of the QR code in a picture.
        """
        links: list[str] = self.list_links(content)
        if not links:
            raise QrCodeError(
                'There is no QR code of 2FA in the picture: take one where the whole code is '
                'visible.',
            )

        return links[0]


class PageQrReader:
    """
    QR codes on the pages that a person has open in the browsers of profiles.
    """

    def __init__(self):
        self.reader: QrReader = QrReader()
        self.page_timeout_s: float = 10.0

    async def _take_picture(self, page: Page) -> bytes | None:
        """
        Take a picture of a tab, None for one behind another tab.
        """
        if await page.evaluate('document.visibilityState') != 'visible':
            return None

        # `page.screenshot()` changes the styles of a page for a moment, a site can see that.
        devtools: CDPSession = await page.context.new_cdp_session(page)
        try:
            answer: dict[str, str] = await devtools.send(
                'Page.captureScreenshot',
                {'format': 'png'},
            )

        finally:
            await devtools.detach()

        return base64.b64decode(answer['data'])

    async def find(self, sessions: Iterable[BrowserSession]) -> str:
        """
        Return the link of the first QR code of 2FA that a browser shows.
        """
        for session in sessions:
            for page in session.context.pages:
                if not page.url.startswith(('http://', 'https://')):
                    continue

                try:
                    async with asyncio.timeout(self.page_timeout_s):
                        content: bytes | None = await self._take_picture(page)

                except (PlaywrightError, TimeoutError) as error:
                    logger.info('Picture of a tab not taken', error=str(error)[:200])
                    continue

                links: list[str] = []
                if content:
                    links = await asyncio.to_thread(
                        self.reader.list_links,
                        content,
                    )
                if links:
                    return links[0]

        raise QrCodeError(
            'The open pages show no QR code of 2FA. Open the page of the site where the whole code '
            'is on the screen.',
        )
