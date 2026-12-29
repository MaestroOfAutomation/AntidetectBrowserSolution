import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock
from urllib.parse import unquote_plus

import pytest
from nicegui import ui
from nicegui.testing import User, UserInteraction, user_simulation

from antidetect.gui.profile_import import ProfileImportDialog
from antidetect.gui.state import GuiState
from antidetect.manager import ProfileManager
from antidetect.moving.constants import SOURCE_INFO_BY_KIND
from antidetect.moving.installed import ProgramFinder
from antidetect.moving.source import ProfileSource
from antidetect.moving.structures import SourceKind
from antidetect.structures import ParsedCookies, Profile, SavedCookies
from antidetect.web_store import WebStore
from tests.conftest import wait_until
from tests.fake_antidetects import FAKE_BY_KIND, TOKEN, make_profiles
from tests.test_extensions import make_zip
from tests.test_gui_extension_page import press_last
from tests.test_gui_profile_import import pick_tile


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> GuiState:
    """Окно без профилей, cookies не открывают браузер, запросы идут без пауз."""

    async def keep_pace(source: ProfileSource):
        await source._wait(0.0)

    async def save_cookies(parsed: ParsedCookies, **_) -> SavedCookies:
        return SavedCookies(saved=len(parsed.cookies), skipped=parsed.skipped)

    monkeypatch.setattr(ProfileSource, '_keep_pace', keep_pace)
    state = GuiState(ProfileManager(tmp_path))
    monkeypatch.setattr(state.manager.cookie_jar, 'save', save_cookies)

    return state


async def open_browser(user: User, dialog: ProfileImportDialog, title: str, token: str = TOKEN):
    """Открывает импорт, выбирает антидетект и вводит токен."""
    await user.open('/')
    with user:
        dialog.show()
    pick_tile(user, title)
    await user.should_see(f'Import from {title}')
    user.find(kind=ui.input).type(token)
    user.find('Find profiles').click()


def get_table(user: User) -> ui.table:
    """Таблица на экране."""
    [table] = user.find(kind=ui.table).elements

    return table


async def test_move_goes_through_window(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Токен, список, где профиль без своего прокси не отмечен, перенос и итог."""
    profiles = make_profiles(3)
    profiles[1] = profiles[1]._replace(proxy_kind='ssh')
    fake = FAKE_BY_KIND[SourceKind.DOLPHIN](profiles)
    dialog = ProfileImportDialog(state)
    async with fake.serve(monkeypatch), user_simulation(lambda: None) as user:
        await open_browser(user, dialog, 'Dolphin{anty}')
        await user.should_see('3 profiles found', retries=30)
        await user.should_see('1 profile would come without its proxy')
        await user.should_see('Each profile gets a new fingerprint here')
        table = get_table(user)
        assert [(row['name'], row['tags']) for row in table.selected] == [
            ('Shop 1', 'Shops, ads'),
            ('Shop 3', 'Shops, ads'),
        ]
        assert 'p:w' not in str(table.rows)
        assert state.manager.store.list_profiles() == []
        user.find('Import 2 profiles').click()
        await user.should_see('2 profiles are added.', retries=50)
        await user.should_see('These extensions are not here yet')
        await user.should_see('before you delete anything in Dolphin{anty}')

    assert {profile.name for profile in state.manager.store.list_profiles()} == {'Shop 1', 'Shop 3'}


async def test_move_shows_refusal_and_keeps_token(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Отказ виден рядом с полем, после правки поиск идёт снова, закрытое окно забывает токен."""
    fake = FAKE_BY_KIND[SourceKind.VISION](make_profiles(1))
    dialog = ProfileImportDialog(state)
    async with fake.serve(monkeypatch), user_simulation(lambda: None) as user:
        await open_browser(user, dialog, 'Vision', token='wrong-secret')
        await user.should_see('Vision does not accept the token', retries=30)
        assert dialog.panel.token == 'wrong-secret'
        dialog.panel.token = TOKEN
        user.find('Find profiles').click()
        await user.should_see('1 profile found', retries=30)
        UserInteraction(user=user, elements={dialog.dialog}, target=None).trigger('hide')
        await wait_until(lambda: not dialog.panel.token, 'Токен остался после закрытия')


async def test_missing_extension_comes_from_library(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """«Add» ставит расширение и сразу включает его у перенесённых профилей, а не у чужих."""
    state.manager.store.save_profile(Profile(name='Mine'))
    fake = FAKE_BY_KIND[SourceKind.DOLPHIN](make_profiles(2))
    manifest = {'manifest_version': 3, 'name': 'MetaMask', 'version': '1.0'}
    archive = make_zip({'manifest.json': json.dumps(manifest)})
    monkeypatch.setattr(WebStore, 'fetch', AsyncMock(return_value=archive))
    dialog = ProfileImportDialog(state)
    async with fake.serve(monkeypatch), user_simulation(lambda: None) as user:
        await open_browser(user, dialog, 'Dolphin{anty}')
        await user.should_see('2 profiles found', retries=30)
        user.find('Import 2 profiles').click()
        await user.should_see('These extensions are not here yet', retries=50)
        await user.should_see('Metamask')
        press_last(user, 'Add')
        await user.should_see('Add MetaMask 1.0?', retries=30)
        press_last(user, 'Add')
        await user.should_see('It loads in 2 profiles.', retries=30)

    [extension] = dialog.panel.catalog.list_extensions()
    users = dialog.panel.catalog.list_users(extension)
    assert {profile.name for profile in users} == {'Shop 1', 'Shop 2'}


async def test_free_plan_goes_on_without_cookies(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Бесплатный Dolphin cookies не даёт: профили приходят без них одной кнопкой."""
    fake = FAKE_BY_KIND[SourceKind.DOLPHIN](make_profiles(2))
    fake.status_by_path = {'/cookies/export': 402}
    dialog = ProfileImportDialog(state)
    async with fake.serve(monkeypatch), user_simulation(lambda: None) as user:
        await open_browser(user, dialog, 'Dolphin{anty}')
        await user.should_see('cookies only on a paid plan', retries=30)
        user.find('Continue without cookies').click()
        await user.should_see('2 profiles found', retries=30)
        assert not dialog.panel.takes_cookies


async def test_cookies_button_is_only_for_cookies(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """При неверном токене cookies ни при чём: кнопки нет, но путь через файлы есть."""
    fake = FAKE_BY_KIND[SourceKind.DOLPHIN](make_profiles(1))
    dialog = ProfileImportDialog(state)
    async with fake.serve(monkeypatch), user_simulation(lambda: None) as user:
        await open_browser(user, dialog, 'Dolphin{anty}', token='wrong-secret')
        await user.should_see('does not accept the token', retries=30)
        await user.should_not_see('Continue without cookies')
        await user.should_not_see('Tell us on GitHub')
        user.find('Take a file instead').click()
        await user.should_see('If Dolphin{anty} can save its profiles')
        await user.should_see('Choose files…')
        assert (dialog.panel.token, dialog.takes_files) == ('', True)


async def test_report_has_only_field(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Ссылка для нас называет поле и версию, а не токен, имена и прокси человека."""
    fake = FAKE_BY_KIND[SourceKind.OCTO](make_profiles(1))
    fake.value_by_field = {'proxy': 'socks5://bob:p:w@203.0.113.5:1080'}
    dialog = ProfileImportDialog(state)
    async with fake.serve(monkeypatch), user_simulation(lambda: None) as user:
        await user.open('/')
        with user:
            dialog.show()
        pick_tile(user, 'Octo Browser')
        dialog.panel.port = fake.port
        user.find(kind=ui.input).type(TOKEN)
        user.find('Find profiles').click()
        await user.should_see('1 profile would come without its proxy', retries=30)
        [link] = user.find('Tell us on GitHub').elements
        assert get_table(user).selected == []

    url = unquote_plus(link.props['href'])
    assert 'Import from Octo Browser: no proxy of OctoProfile' in url
    assert not any(secret in url for secret in (TOKEN, 'Shop 1', '203.0.113.5', 'bob'))


async def test_beta_is_told_before_token(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Пометка стоит у каждой программы своя: у проверенной её нет ни в списке, ни на шаге токена."""
    checked = SOURCE_INFO_BY_KIND[SourceKind.VISION]._replace(is_beta=False)
    monkeypatch.setitem(SOURCE_INFO_BY_KIND, SourceKind.VISION, checked)
    dialog = ProfileImportDialog(state)
    async with user_simulation(lambda: None) as user:
        await user.open('/')
        with user:
            dialog.show()
        assert len(user.find('Beta').elements) == len(SourceKind) - 1
        pick_tile(user, 'Vision')
        await user.should_see('Import from Vision')
        await user.should_not_see('nobody has tried it')
        user.find('Back').click()
        pick_tile(user, 'GoLogin')
        await user.should_see('nobody has tried it with a real account yet')


async def test_move_leaves_what_is_here(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Перенесённые раньше только посчитаны, а если новых нет, об этом сказано."""
    state.manager.store.save_profile(Profile(name='Mine', moved_from='vision:1'))
    fake = FAKE_BY_KIND[SourceKind.VISION](make_profiles(2))
    dialog = ProfileImportDialog(state)
    async with fake.serve(monkeypatch), user_simulation(lambda: None) as user:
        await open_browser(user, dialog, 'Vision')
        await user.should_see('1 profile found', retries=30)
        await user.should_see('1 more is here already and stays as it is.')
        assert [row['name'] for row in get_table(user).rows] == ['Shop 2']
        user.find('Import 1 profile').click()
        await user.should_see('1 profile is added.', retries=50)

        await open_browser(user, dialog, 'Vision')
        await user.should_see('All 2 profiles are here already.', retries=30)

    fake.profiles.append(make_profiles(3)[2]._replace(proxy_kind='ssh'))
    async with fake.serve(monkeypatch), user_simulation(lambda: None) as user:
        await open_browser(user, dialog, 'Vision')
        await user.should_see('Nothing new to import', retries=30)


async def test_move_goes_on_after_break(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Обрыв назван, перенесённое остаётся, а «Import the rest…» помнит токен."""
    fake = FAKE_BY_KIND[SourceKind.VISION](make_profiles(5))
    fake.status_by_path = {'/cookies/folder-1/4': 401}
    dialog = ProfileImportDialog(state)
    async with fake.serve(monkeypatch), user_simulation(lambda: None) as user:
        await open_browser(user, dialog, 'Vision')
        await user.should_see('Import 5 profiles', retries=30)
        user.find('Import 5 profiles').click()
        await user.should_see('Vision does not accept the token', retries=50)
        fake.status_by_path = {}
        user.find('Import the rest…').click()
        user.find('Find profiles').click()
        await user.should_see('1 profile found', retries=30)

    assert len(state.manager.store.profile_by_id) == 4


async def test_move_stops_at_once(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """«Stop» во время паузы заканчивает перенос, а окно говорит, чего ждали."""
    fake = FAKE_BY_KIND[SourceKind.VISION](make_profiles(2))
    monkeypatch.setattr(ProfileSource, '_keep_pace', ProfileSource._keep_pace)
    dialog = ProfileImportDialog(state)
    async with fake.serve(monkeypatch), user_simulation(lambda: None) as user:
        await open_browser(user, dialog, 'Vision')
        await user.should_see('Import 2 profiles', retries=30)
        source = dialog.panel.mover.source
        source.waits_until = asyncio.get_running_loop().time() + 60.0
        monkeypatch.setattr(
            ProfileSource,
            '_keep_pace',
            lambda self: self._wait(self.wait_s),
        )
        user.find('Import 2 profiles').click()
        await user.should_see('Vision asks to wait', retries=30)
        user.find('Stop').click()
        await user.should_see('0 profiles are added.', retries=30)

    assert state.manager.store.list_profiles() == []


@pytest.mark.parametrize(('title', 'token_title', 'has_port'), [
    ('Vision', 'Token', False),
    ('AdsPower', 'API key', True),
    ('Octo Browser', 'Token', True),
    ('Undetectable', None, True),
])
async def test_browser_asks_what_it_needs(
    title: str,
    token_title: str | None,
    has_port: bool,
    state: GuiState,
):
    """Токен спрашивают только там, где он нужен, порт свёрнут."""
    dialog = ProfileImportDialog(state)
    async with user_simulation(lambda: None) as user:
        await user.open('/')
        with user:
            dialog.show()
        pick_tile(user, title)
        await user.should_see(f'Import from {title}')
        if token_title:
            await user.should_see(token_title)
        else:
            await user.should_not_see(kind=ui.input)
        await user.should_not_see(kind=ui.number)
        if has_port:
            user.find(kind=ui.button, content='Another port').click()
            await user.should_see(kind=ui.number)
        else:
            await user.should_not_see('Another port')
        user.find('Back').click()
        await user.should_see('From another browser')


async def test_dropped_file_waits_for_move(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Файл, который бросили в окно посреди переноса, не меняет экран."""
    dialog = ProfileImportDialog(state)
    async with user_simulation(lambda: None) as user:
        await user.open('/')
        with user:
            dialog.show()
        pick_tile(user, 'Vision')
        await user.should_see('Import from Vision')
        assert dialog.takes_files is False


async def test_found_browser_is_first(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Антидетект, который стоит на этом компьютере, первый и с пометкой."""
    monkeypatch.setattr(ProgramFinder, 'find', lambda _: {SourceKind.VISION})
    async with user_simulation(lambda: None) as user:
        await user.open('/')
        with user:
            ProfileImportDialog(state).show()
        await user.should_see('Found on this computer')
        labels = sorted(user.find(kind=ui.label).elements, key=lambda label: label.id)
        titles = [label.text for label in labels if 'source-title' in label.classes]
        assert titles[:3] == ['Vision', 'Dolphin{anty}', 'AdsPower']
        assert len(titles) == len(SourceKind)
