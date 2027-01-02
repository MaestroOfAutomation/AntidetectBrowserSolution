import asyncio
from functools import partial
from pathlib import Path

import pytest
from nicegui import ui
from nicegui.elements.upload_files import FileUpload
from nicegui.testing import User, UserInteraction, user_simulation

from antidetect.constants import SEALED_FILE_KIND
from antidetect.gui.computer_move import ComputerUpload
from antidetect.gui.constants import NO_PROXY_FORBIDDEN_TEXT
from antidetect.gui.profile_import import ProfileImportDialog
from antidetect.gui.profiles import ProfilesPage
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Toast
from antidetect.manager import ProfileManager
from antidetect.structures import Profile, SavedCookies
from tests.conftest import wait_until

TABLE = """name,proxy,cookie,password
Bad,no address,,
Shop,203.0.113.5:80:bob:pw,"[{""name"": ""sid"", ""value"": ""1"", ""domain"": ""shop.example""}]",x
New,,,
"""


@pytest.fixture
def state(tmp_path: Path) -> GuiState:
    """Окно, где уже есть профиль Shop."""
    state = GuiState(ProfileManager(tmp_path))
    state.manager.store.save_profile(Profile(name='Shop'))

    return state


def pick_tile(user: User, title: str):
    """Нажимает плитку по её названию: симуляция не передаёт клик с надписи на кнопку."""
    label = next(label for label in user.find(title).elements if label.text == title)
    tile = next(element for element in label.ancestors() if element.tag == 'button')
    UserInteraction(user=user, elements={tile}, target=None).click()


async def show_plan(user: User, dialog: ProfileImportDialog, text: str = TABLE):
    """Открывает импорт и читает вставленную таблицу."""
    await user.open('/')
    with user:
        dialog.show()
    user.find('Paste text…').click()
    user.find(kind=ui.textarea).type(text)
    user.find('Next').click()
    await user.should_see(kind=ui.table)


def list_rows(user: User) -> list[tuple[str, bool]]:
    """Строки таблицы: имя и осталась ли строка за бортом."""
    [table] = user.find(kind=ui.table).elements

    return [(row['name'], row['is_bad']) for row in table.rows]


async def test_import_shows_plan_first(state: GuiState):
    """До записи видно, что добавится, что нет и почему, занятое имя добавляется по желанию."""
    dialog = ProfileImportDialog(state)
    async with user_simulation(lambda: None) as user:
        await show_plan(user, dialog)
        await user.should_see('1 profile will be added')
        await user.should_see('2 profiles stay out')
        await user.should_see('Not taken from the file: password')
        assert list_rows(user) == [('Bad', True), ('Shop', True), ('New', False)]
        assert len(state.manager.store.profile_by_id) == 1
        user.find(kind=ui.switch).click()
        await user.should_see('2 profiles will be added')
        assert list_rows(user) == [('Bad', True), ('Shop 2', False), ('New', False)]


@pytest.mark.parametrize(('text', 'count', 'color'), [
    ('Name,Server,P\nDesk,gateway,8000\nMail,gateway,8001\n', 2, 'warn'),
    ('Name,Proxy\nDesk,203.0.113.5:80\nMail,\n', 1, 'warn'),
    ('Name,Proxy\nDesk,gateway\nMail,\n', 1, 'warn'),
    ('Name\nDesk\nMail\n', 2, 'hint'),
    ('Name,Proxy\nDesk,203.0.113.5:80\n', 0, ''),
])
async def test_plan_counts_own_ip(state: GuiState, text: str, count: int, color: str):
    """План до кнопки говорит, сколько профилей придёт без прокси: жёлтым, когда прокси мог потеряться."""
    dialog = ProfileImportDialog(state)
    async with user_simulation(lambda: None) as user:
        await show_plan(user, dialog, text)
        if not count:
            await user.should_not_see('Sites see your own IP')
            return

        await user.should_see(f'No proxy: {count} · Sites see your own IP and location.')
        [label] = user.find(kind=ui.label, content='Sites see your own IP').elements
        assert color in label.classes


async def test_plan_with_forbidden_own_ip(state: GuiState):
    """Настройки не открывают профили со своим IP: план не обещает, что сайты его увидят."""
    state.manager.store.update_settings({'never_own_ip': True})
    dialog = ProfileImportDialog(state)
    async with user_simulation(lambda: None) as user:
        await show_plan(user, dialog, 'Name\nDesk\nMail\n')
        await user.should_see(f'No proxy: 2 · {NO_PROXY_FORBIDDEN_TEXT}')


async def test_import_adds_and_reports(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Импорт идёт с ходом работы, а в конце называет профиль, который остался без cookies."""
    release = asyncio.Event()

    async def save_cookies(**_) -> SavedCookies:
        await release.wait()
        raise OSError('The disk is full')

    monkeypatch.setattr(state.manager.cookie_jar, 'save', save_cookies)
    dialog = ProfileImportDialog(state)
    async with user_simulation(lambda: None) as user:
        await show_plan(user, dialog)
        user.find(kind=ui.switch).click()
        await user.should_see('2 profiles will be added')
        user.find(kind=ui.button, content='Import').click()
        await user.should_see('Added 0 of 2…')
        release.set()
        await user.should_see('2 profiles are added.', retries=20)
        [table] = user.find(kind=ui.table).elements
        assert [(row['name'], row['note']) for row in table.rows] == [
            (
                'Shop 2',
                'The name is taken, the profile is called Shop 2\n'
                'Without cookies. The disk is full',
            ),
        ]
    assert {profile.name for profile in state.manager.store.list_profiles()} == {'Shop', 'Shop 2', 'New'}


async def test_import_stops(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """«Stop» добавляет начатые профили до конца и не трогает следующие."""
    release = asyncio.Event()

    async def save_cookies(**_) -> SavedCookies:
        await release.wait()

        return SavedCookies(saved=1, skipped=[])

    monkeypatch.setattr(state.manager.cookie_jar, 'save', save_cookies)
    dialog = ProfileImportDialog(state)
    dialog.importer.parallel_count = 1
    async with user_simulation(lambda: None) as user:
        await show_plan(user, dialog)
        user.find(kind=ui.switch).click()
        await user.should_see('2 profiles will be added')
        user.find(kind=ui.button, content='Import').click()
        await user.should_see('Added 0 of 2…')
        user.find('Stop').click()
        release.set()
        await wait_until(lambda: dialog.run.is_done, 'Импорт не остановился')
        await user.should_see('1 profile is added.', retries=20)
    assert {profile.name for profile in state.manager.store.list_profiles()} == {'Shop', 'Shop 2'}


async def test_import_empty_text(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Текст без профилей отвечает сообщением и оставляет поле с текстом."""
    errors: list[str] = []
    monkeypatch.setattr(Toast, 'error', errors.append)
    dialog = ProfileImportDialog(state)
    async with user_simulation(lambda: None) as user:
        await user.open('/')
        with user:
            dialog.show()
        user.find('Paste text…').click()
        user.find(kind=ui.textarea).type('name,proxy\n')
        user.find('Next').click()
        await wait_until(lambda: errors, 'Ошибки нет')
        await user.should_see(kind=ui.textarea)
    assert errors == ['There are no profiles here']


async def test_first_run_offers_import(tmp_path: Path):
    """Человек без профилей видит импорт на первой странице."""
    page = ProfilesPage(
        state=GuiState(ProfileManager(tmp_path)),
        open_proxies=lambda: None,
        connect_script=lambda profile_id: None,
        open_run=partial(print),
        open_logins=print,
    )
    async with user_simulation(page.render) as user:
        await user.open('/')
        way = next(iter(user.find('Bring your profiles').elements)).parent_slot.parent
        UserInteraction(user=user, elements={way}, target=None).click()
        await user.should_see('From another browser')
        await user.should_see('Dolphin{anty}')


def upload_files(user: User, content_by_name: dict[str, bytes]):
    """Отдаёт файлы окну так же, как их отдаёт Chrome."""
    [upload] = user.find(kind=ui.upload).elements

    return upload.handle_uploads([
        ui.upload.SmallFileUpload(name, 'application/octet-stream', content)
        for name, content in content_by_name.items()
    ])


async def test_import_knows_files(state: GuiState):
    """Таблица и файл cookies с именем профиля рядом с ней дают один профиль с cookies."""
    async with user_simulation(lambda: None) as user:
        await user.open('/')
        with user:
            ProfileImportDialog(state).show()
        await upload_files(user, {
            'all.csv': b'name,proxy\nNews,203.0.113.5:80',
            'News.json': b'[{"name": "sid", "value": "1", "domain": "shop.example"}]',
        })
        await user.should_see('1 profile will be added', retries=20)
        [table] = user.find(kind=ui.table).elements
        assert [(row['name'], row['cookies']) for row in table.rows] == [('News', 1)]


async def test_settings_among_tables_are_named(state: GuiState):
    """Файл настроек под паролем среди таблиц: сказано, где его импортировать, пароль не спрашивают."""
    dialog = ProfileImportDialog(state)
    sealed = b'{"kind":"%b","format_number":2,"version":"6.2.0"}\n' % SEALED_FILE_KIND.encode() + bytes(3000)
    async with user_simulation(lambda: None) as user:
        await user.open('/')
        with user:
            dialog.show()
        await upload_files(user, {'settings.absconfig': sealed, 'all.csv': b'name,proxy\nNews,203.0.113.5:80'})
        await user.should_see('1 profile stays out', retries=20)
        [table] = user.find(kind=ui.table).elements
        assert 'import it in Settings' in table.rows[0]['note']


@pytest.mark.parametrize('count', [1, 2])
async def test_import_opens_sealed_files(state: GuiState, monkeypatch: pytest.MonkeyPatch, count: int):
    """Файлы с другого компьютера, один или вместе, уходят в своё окно с содержимым и под любым именем."""
    contents: list[bytes] = []

    async def take_files(_: ComputerUpload, files: list[FileUpload]):
        contents.extend([await file.read() for file in files])

    monkeypatch.setattr(ComputerUpload, 'take_files', take_files)
    sealed = b'{"kind":"%b","format_number":1}\n' % SEALED_FILE_KIND.encode() + bytes(3000)
    dialog = ProfileImportDialog(state)
    async with user_simulation(lambda: None) as user:
        await user.open('/')
        with user:
            dialog.show()
        await upload_files(user, {f'renamed-{number}.bin': sealed for number in range(count)})
        await wait_until(lambda: contents, 'Файл не дошёл до своего окна')
    assert contents == [sealed] * count
    assert dialog.found is None
