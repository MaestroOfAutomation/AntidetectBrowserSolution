from io import BytesIO

from PIL import Image, UnidentifiedImageError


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
        Return the picture of a file on white: a transparent one is black on black.
        """
        try:
            picture: Image.Image = Image.open(BytesIO(content)).convert('RGBA')

        except (Image.DecompressionBombError, OSError, UnidentifiedImageError) as error:
            raise QrCodeError(
                'This file is not a picture: take a PNG or JPEG.',
            ) from error

        white: Image.Image = Image.new('RGBA', picture.size, 'white')

        return Image.alpha_composite(white, picture).convert('L')

    def list_links(self, content: bytes) -> list[str]:
        """
        Return the links of authenticator apps in a picture.
        """
        # The library takes 1 MB and works only here: the app starts without it.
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
