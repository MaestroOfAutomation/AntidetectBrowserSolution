import asyncio
import json
import struct
from collections.abc import AsyncIterator
from hashlib import sha256
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from nicegui.testing import user_simulation

from antidetect import web_store
from antidetect.extension_files import ExtensionFormatError, ExtensionManifest
from antidetect.extensions import ExtensionCatalog
from antidetect.gui.extensions import AddExtensionDialog
from antidetect.gui.state import GuiState
from antidetect.manager import ProfileManager
from antidetect.profiles import Profiles
from antidetect.web_store import WebStore
from tests.test_extensions import make_field, make_zip
from tests.test_gui_extensions import press, type_path

# Ключ только для этих тестов: 768 бит хватает и подписывают быстро.
PRIMES = (
    0xdd465a979606eb001894bbb8e38cccf0685e534715cf41dbd7222131183a714adc40c5f9abfb3e79d2821804a0533c11,
    0xc3ddd15a6dcd70dedb2ac814f0821986ecd77aa60e80f2ea8f16c39357566c5d902b18568a60b6f2bfd57733def83e13,
)
EXPONENT = 65537
CONTEXT = b'CRX3 SignedData\x00'
MANIFEST = {'manifest_version': 3, 'name': 'Store Wallet', 'version': '2.0.0'}


def make_der(tag: int, content: bytes) -> bytes:
    """Элемент DER с длиной в двух байтах."""
    return bytes([tag, 0x82]) + len(content).to_bytes(2) + content


def make_public_key() -> bytes:
    """Открытый ключ в том виде, в котором он лежит в .crx."""
    modulus = PRIMES[0] * PRIMES[1]
    numbers = make_der(2, b'\x00' + modulus.to_bytes(96)) + b'\x02\x03' + EXPONENT.to_bytes(3)
    algorithm = bytes.fromhex('300d06092a864886f70d0101010500')

    return make_der(0x30, algorithm + make_der(3, b'\x00' + make_der(0x30, numbers)))


def sign(content: bytes) -> bytes:
    """Подпись PKCS#1 v1.5 с SHA-256."""
    first, second = PRIMES
    prefix = bytes.fromhex('3031300d060960864801650304020105000420')
    block = b'\x00\x01' + b'\xff' * (96 - 54) + b'\x00' + prefix + sha256(content).digest()
    private = pow(EXPONENT, -1, (first - 1) * (second - 1))

    return pow(int.from_bytes(block), private, first * second).to_bytes(96)


def make_signed_crx(archive: bytes) -> bytes:
    """Файл .crx с настоящей подписью автора."""
    key = make_public_key()
    signed_data = make_field(1, sha256(key).digest()[:16])
    signature = sign(CONTEXT + struct.pack('<I', len(signed_data)) + signed_data + archive)
    proof = make_field(1, key) + make_field(2, signature)
    header = make_field(2, proof) + make_field(10000, signed_data)

    return b'Cr24' + struct.pack('<II', 3, len(header)) + header + archive


EXTENSION_ID = ExtensionManifest.generate_id(make_public_key())
LINK = f'https://chromewebstore.google.com/detail/store-wallet/{EXTENSION_ID}'
CRX = make_signed_crx(make_zip({'manifest.json': json.dumps(MANIFEST)}))


@pytest.fixture
def answer() -> dict[str, object]:
    """Ответ магазина: тест меняет его поля."""
    return {'status': 200, 'body': CRX}


@pytest.fixture
async def asked_ids(answer: dict[str, object], monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[list[str]]:
    """Магазин на этом компьютере, в списке id, о которых его спросили."""
    ids: list[str] = []

    async def give(request: web.Request) -> web.Response:
        ids.append(request.query['id'])

        return web.Response(**answer)

    app = web.Application()
    app.router.add_get('/crx', give)
    async with TestServer(app) as server:
        monkeypatch.setattr(web_store, 'WEB_STORE_URL', f'{server.make_url("/crx")}?v={{version}}&id={{extension_id}}')
        yield ids


@pytest.mark.parametrize(('link', 'is_found'), [
    (LINK, True),
    (f' {LINK}?hl=ru&pli=1 ', True),
    (f'https://chromewebstore.google.com/detail/{EXTENSION_ID}', True),
    (f'https://chrome.google.com/webstore/detail/store-wallet/{EXTENSION_ID}/reviews', True),
    (f'chromewebstore.google.com/detail/кошелёк/{EXTENSION_ID}', True),
    (f'https://shop.example/detail/store-wallet/{EXTENSION_ID}', False),
    (f'https://chromewebstore.google.com/detail/store-wallet/{EXTENSION_ID}abc', False),
    ('https://chromewebstore.google.com/category/extensions', False),
    ('~/Downloads/my-extension', False),
    ('', False),
])
def test_link_of_store(link: str, is_found: bool):
    """Из ссылки берётся id, путь и чужой сайт остаются как есть."""
    assert WebStore.find_extension_id(link) == (EXTENSION_ID if is_found else None)


async def test_signed_file_is_taken(asked_ids: list[str]):
    """Файл автора проходит проверку без изменений."""
    assert await WebStore().fetch(EXTENSION_ID) == CRX
    assert asked_ids == [EXTENSION_ID]


@pytest.mark.parametrize(('changes', 'extension_id', 'reason'), [
    ({'body': CRX[:-1] + b'!'}, EXTENSION_ID, 'not signed by the author'),
    ({'body': CRX[:-1]}, EXTENSION_ID, 'not signed by the author'),
    ({'body': CRX}, 'a' * 32, 'not signed by the author'),
    ({'body': b'<html>Sign in to Wi-Fi</html>'}, EXTENSION_ID, 'not signed by the author'),
    ({'body': b'Cr24'}, EXTENSION_ID, 'damaged'),
    ({'status': 404, 'body': b''}, EXTENSION_ID, 'does not have this extension'),
    ({'status': 204, 'body': None}, EXTENSION_ID, 'does not have this extension'),
    ({'status': 503, 'body': b''}, EXTENSION_ID, 'does not answer: HTTP 503'),
])
async def test_wrong_file_is_refused(
    answer: dict[str, object],
    asked_ids: list[str],
    changes: dict[str, object],
    extension_id: str,
    reason: str,
):
    """Подменённый, обрезанный, чужой файл и отказ магазина: понятная причина вместо расширения."""
    answer |= changes
    with pytest.raises(ExtensionFormatError, match=reason):
        await WebStore().fetch(extension_id)


async def test_big_file_is_cut_off(asked_ids: list[str]):
    """Загрузка останавливается на пределе размера, а не в конце файла."""
    store = WebStore()
    store.size_limit = 100
    with pytest.raises(ExtensionFormatError, match='over 300 MB'):
        await store.fetch(EXTENSION_ID)


async def test_no_network_is_explained(monkeypatch: pytest.MonkeyPatch):
    """Магазин недоступен: ошибка говорит, что делать."""
    monkeypatch.setattr(web_store, 'WEB_STORE_URL', 'http://127.0.0.1:1/?v={version}&id={extension_id}')
    with pytest.raises(ExtensionFormatError, match='does not answer: .* Try again'):
        await WebStore().fetch(EXTENSION_ID)


async def test_script_adds_by_link(asked_ids: list[str], tmp_path: Path):
    """Скрипт отдаёт ссылку вместо файла, id у расширения тот же, что в магазине."""
    # Сервер живёт в этом же цикле событий: загрузку ждёт другой поток.
    extension = await asyncio.to_thread(Profiles(tmp_path).add_extension, LINK)
    assert (extension.title, extension.extension_id) == ('Store Wallet', EXTENSION_ID)


@pytest.mark.parametrize('is_local', [True, False])
async def test_window_adds_by_link(asked_ids: list[str], tmp_path: Path, is_local: bool):
    """Окно скачивает расширение по ссылке и спрашивает как о файле, в том числе с другого компьютера."""
    manager = ProfileManager(tmp_path)
    state = GuiState(manager)
    state.is_local = is_local
    async with user_simulation(root=lambda: AddExtensionDialog(state=state, on_added=lambda _: None).show()) as user:
        await user.open('/')
        type_path(user, LINK)
        await user.should_see('Add Store Wallet 2.0.0?')
        press(user, 'Add')
        await user.should_not_see('Add Store Wallet 2.0.0?')
    [extension] = ExtensionCatalog(manager.store).list_extensions()
    assert extension.extension_id == EXTENSION_ID


async def test_remote_page_takes_only_links(tmp_path: Path):
    """С другого компьютера путь к папке не читается: только ссылка магазина."""
    state = GuiState(ProfileManager(tmp_path))
    state.is_local = False
    async with user_simulation(root=lambda: AddExtensionDialog(state=state, on_added=lambda _: None).show()) as user:
        await user.open('/')
        type_path(user, str(tmp_path))
        await user.should_see('This is not a link of an extension')
