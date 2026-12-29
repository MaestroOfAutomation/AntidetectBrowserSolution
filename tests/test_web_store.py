import asyncio
import json
from collections.abc import AsyncIterator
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
from tests.conftest import wait_until
from tests.crx_tools import KEY, make_crx
from tests.test_extensions import make_zip
from tests.test_gui_extensions import press, type_path

MANIFEST = {'manifest_version': 3, 'name': 'Store Wallet', 'version': '2.0.0'}


EXTENSION_ID = ExtensionManifest.generate_id(KEY)
LINK = f'https://chromewebstore.google.com/detail/store-wallet/{EXTENSION_ID}'
CRX = make_crx(make_zip({'manifest.json': json.dumps(MANIFEST)}))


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
    ({'body': CRX[:-1] + b'!'}, EXTENSION_ID, 'does not match its files'),
    ({'body': CRX[:-1]}, EXTENSION_ID, 'does not match its files'),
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
        await wait_until(ExtensionCatalog(manager.store).list_extensions, 'The extension is not added')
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
