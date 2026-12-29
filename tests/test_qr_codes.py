"""QR-коды 2FA: картинки, буфер и открытая страница профиля."""
import base64
from io import BytesIO
from types import SimpleNamespace

import pytest
from patchright.async_api import Error as PlaywrightError
from PIL import Image

from antidetect.qr_codes import PageQrReader, QrCodeError, QrReader

zxingcpp = pytest.importorskip('zxingcpp')
LINK = 'otpauth://totp/GitHub:ann?secret=JBSWY3DPEHPK3PXP&issuer=GitHub'


def draw(text: str = LINK, mode: str = 'L', side: int = 300) -> bytes:
    """Картинка PNG с QR-кодом посреди страницы, у прозрачной фон не закрашен."""
    barcode = zxingcpp.create_barcode(text, zxingcpp.BarcodeFormat.QRCode)
    image = zxingcpp.write_barcode_to_image(barcode, scale=6)
    code = Image.frombytes('L', (image.shape[1], image.shape[0]), bytes(memoryview(image).cast('B')))
    page = Image.new(mode, (side + 400, side + 200), 0 if mode == 'RGBA' else 255)
    if mode == 'RGBA':
        page.paste((0, 0, 0, 255), (120, 90), code.point(lambda level: 255 - level))
    else:
        page.paste(code, (120, 90))
    output = BytesIO()
    page.save(output, 'PNG')

    return output.getvalue()


@pytest.mark.parametrize('mode', ['L', 'RGB', 'RGBA'])
def test_code_of_picture(mode: str):
    """Код находится на снимке экрана и на картинке с прозрачным фоном."""
    assert QrReader().read(draw(mode=mode)) == LINK


@pytest.mark.parametrize(('content', 'problem'), [
    (b'not a picture', 'not a picture'),
    (draw('https://shop.example/'), 'no QR code of 2FA'),
    (b'', 'not a picture'),
])
def test_wrong_picture_says_what_to_do(content: bytes, problem: str):
    """Не картинка или QR-код с обычной ссылкой: причина словами."""
    with pytest.raises(QrCodeError, match=problem):
        QrReader().read(content)


class StubPage:
    """Вкладка со снимком: видимая, за другой вкладкой или уже закрытая."""

    def __init__(self, url: str, picture: bytes, state: str = 'visible', error: Exception | None = None):
        self.url = url
        self.picture = picture
        self.state = state
        self.error = error
        self.commands: list[str] = []
        self.context = SimpleNamespace(new_cdp_session=self.open_devtools)

    async def evaluate(self, _: str) -> str:
        """Видна ли вкладка."""
        if self.error:
            raise self.error

        return self.state

    async def open_devtools(self, _: object) -> 'StubPage':
        """Протокол вкладки."""
        return self

    async def send(self, command: str, _: dict) -> dict[str, str]:
        """Снимок без правки стилей страницы."""
        self.commands.append(command)

        return {'data': base64.b64encode(self.picture).decode()}

    async def detach(self):
        """Конец протокола."""


async def find(*pages: StubPage) -> str:
    """Ищет код во вкладках одного профиля."""
    return await PageQrReader().find([SimpleNamespace(context=SimpleNamespace(pages=list(pages)))])


async def test_code_of_open_page():
    """Код берётся с видимой страницы сайта, закрытая вкладка и страницы приложения не мешают."""
    blank = StubPage('chrome://newtab/', draw())
    hidden = StubPage('https://other.example/', draw(), state='hidden')
    closed = StubPage('https://gone.example/', b'', error=PlaywrightError('Target closed'))
    site = StubPage('https://github.com/settings/security', draw())
    assert await find(blank, hidden, closed, site) == LINK
    assert [page.commands for page in (blank, hidden, closed, site)] == [[], [], [], ['Page.captureScreenshot']]


async def test_page_without_code():
    """На открытых страницах кода нет: сказано, что открыть."""
    with pytest.raises(QrCodeError, match='Open the page of the site'):
        await find(StubPage('https://shop.example/', draw('https://shop.example/')))
