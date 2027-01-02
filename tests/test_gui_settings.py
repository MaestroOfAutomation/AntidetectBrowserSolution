import asyncio
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from nicegui import ui
from nicegui.testing import UserInteraction, user_simulation

from antidetect import __version__
from antidetect.abs_install import AbsInstallation, AbsInstallError
from antidetect.browser import ChromeSetup
from antidetect.constants import APP_CONTROL_WARNING, GUI_LOG_FILE
from antidetect.gui.browser_field import BrowserField
from antidetect.gui.language import LANGUAGE
from antidetect.gui.settings import LogsPage, SettingsPage
from antidetect.gui.state import GuiState
from antidetect.gui.structures import ProfileForm
from antidetect.manager import ProfileManager
from antidetect.structures import (
    AbsBuild,
    AbsRelease,
    AiSource,
    BrowserKind,
    GoogleParts,
    Settings,
    StartPageKind,
)


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> GuiState:
    """Состояние GUI на компьютере, для которого у abs есть сборка, а Google Chrome установлен."""
    monkeypatch.setattr(AbsInstallation, 'determine_target', lambda self: 'macos-arm64')
    monkeypatch.setattr(ChromeSetup, 'find_chrome_path', lambda self: '/opt/chrome')

    return GuiState(ProfileManager(tmp_path / 'data'))


@pytest.fixture
def page(state: GuiState) -> SettingsPage:
    """Настройки, открытые в одной вкладке, без самой страницы."""
    return open_settings(state)


def open_settings(state: GuiState) -> SettingsPage:
    """Форма настроек с тем, что сохранено."""
    page = SettingsPage(state=state, api_port=3000, api_token=None, choose_theme=Mock())
    page._load({
        'default_browser', 'chrome_path', 'abs_path', 'start_page', 'start_urls', 'restore_tabs', 'check_updates',
    })
    page.autosave.accept()

    return page


def test_picked_browser_stays_picked(state: GuiState, page: SettingsPage):
    """Google Chrome, выбранный в настройках, остаётся выбором после перезапуска приложения."""
    page._pick_browser(BrowserKind.CHROME)
    saved = Settings.model_validate_json(state.manager.store.settings.model_dump_json())
    assert (saved.default_browser, saved.is_browser_chosen) == (BrowserKind.CHROME, True)
    assert state.determine_default_browser() is BrowserKind.CHROME
    page.autosave.undo()
    assert state.determine_default_browser() is page.form.default_browser is BrowserKind.ABS


@pytest.mark.parametrize(
    ('newest_version', 'latest_version', 'shown_text'),
    [
        ('99.0.0', '99.0.0', '99.0.0 is out: press “Update to 99.0.0” in the menu on the left.'),
        (__version__, None, f'{__version__} is the newest version.'),
        ('', None, 'PyPI does not answer: TimeoutError.'),
    ],
)
async def test_version_is_checked_by_button(
    state: GuiState,
    monkeypatch: pytest.MonkeyPatch,
    newest_version: str,
    latest_version: str | None,
    shown_text: str,
):
    """«Check now» спрашивает PyPI сразу и говорит, что вышло: новая версия, свежее нет или нет ответа."""
    async def fake_fetch() -> str:
        if not newest_version:
            raise TimeoutError

        return newest_version

    monkeypatch.setattr(state.installation, 'fetch_latest_version', fake_fetch)
    async with user_simulation(SettingsPage(state=state, api_port=3000, api_token=None, choose_theme=Mock()).render) as user:
        await user.open('/')
        user.find('Check now').click()
        await user.should_see(shown_text)
    assert state.latest_version == latest_version


async def test_new_abs_is_offered_and_installed(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """«Check for updates» находит ABS 160 рядом с прежней сборкой, а «Update» ставит её."""
    builds = [AbsBuild(version='159.0.8154.113-6', path=Path('/abs'), binary_path=Path(sys.executable))]
    release = AbsRelease(
        version='160.0.8195.99-1',
        asset_name='abs-160.0.8195.99-1-macos-arm64.tar.xz',
        asset_url='https://github.com/o/r/releases/download/abs/x.tar.xz',
        size_bytes=161_000_000,
        sha256='ab12',
        page_url='https://github.com/o/r/releases/tag/abs',
    )

    async def fake_fetch() -> AbsRelease:
        return release

    async def fake_install(release: AbsRelease, chrome_path: str | None) -> AbsBuild:
        builds.insert(0, builds[0]._replace(version=release.version))

        return builds[0]

    parts = GoogleParts(widevine_version='4.10.2934.0', has_model_library=True)
    monkeypatch.setattr(AbsInstallation, 'find_newest_build', lambda _: builds[0])
    monkeypatch.setattr(AbsInstallation, 'determine_google_parts', lambda _, app_path: parts)
    monkeypatch.setattr(state.abs_installation, 'fetch_latest_release', fake_fetch)
    monkeypatch.setattr(state.abs_installation, 'install_release', fake_install)
    async with user_simulation(SettingsPage(state=state, api_port=3000, api_token=None, choose_theme=Mock()).render) as user:
        await user.open('/')
        # Так же начинается надпись переключателя.
        user.find(kind=ui.button, content='Check for updates').click()
        await user.should_see('Update, 161 MB')
        user.find('Update, 161 MB').click()
        await user.should_see('160.0.8195.99-1')
        await user.should_not_see('Update, 161 MB')
    assert [build.version for build in builds] == ['160.0.8195.99-1', '159.0.8154.113-6']


async def test_failed_download_says_why(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Скачать ABS без сети: причина остаётся в настройках и пропадает, когда сборка скачалась."""
    builds: list[AbsBuild] = []
    failures = [AbsInstallError('GitHub did not answer: no network')]

    async def install() -> AbsBuild:
        if failures:
            raise failures.pop()

        builds.append(AbsBuild(version='159.0.8154.113-6', path=Path('/abs'), binary_path=Path(sys.executable)))

        return builds[0]

    parts = GoogleParts(widevine_version='4.10.2934.0', has_model_library=True)
    monkeypatch.setattr(AbsInstallation, 'find_newest_build', lambda _: builds[0] if builds else None)
    monkeypatch.setattr(AbsInstallation, 'determine_google_parts', lambda _, app_path: parts)
    monkeypatch.setattr(state, 'install_latest_abs', install)
    async with user_simulation(SettingsPage(state=state, api_port=3000, api_token=None, choose_theme=Mock()).render) as user:
        await user.open('/')
        user.find(kind=ui.button, content='Download').click()
        await user.should_see('GitHub did not answer: no network. Try again.')
        state.mark_changed()
        await asyncio.sleep(1.2)
        await user.should_see('GitHub did not answer: no network. Try again.')
        user.find(kind=ui.button, content='Download').click()
        await user.should_see('ABS 159.0.8154.113-6')
        await user.should_not_see('GitHub did not answer: no network. Try again.')


async def test_browsers_are_drawn_again_when_changed(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Раздел браузеров строился заново от каждой перемены в приложении и мигал. Части Chrome видны и в другой вкладке."""
    build = AbsBuild(version='159.0.8154.113-6', path=Path('/abs'), binary_path=Path(sys.executable))
    monkeypatch.setattr(AbsInstallation, 'add_google_parts', lambda self, app_path, chrome_path: None)
    pages = [SettingsPage(state=state, api_port=3000, api_token=None, choose_theme=Mock()) for _ in range(2)]

    def render():
        for page in pages:
            page.render()

    async with user_simulation(render) as user:
        await user.open('/')
        with user:
            state.mark_changed()
            for page in pages:
                rows = list(page.browsers_box)
                page._refresh()
                assert list(page.browsers_box) == rows
            await pages[0]._add_google_parts(build=build, chrome_path='/opt/chrome')
            for page in pages:
                rows = list(page.browsers_box)
                page._refresh()
                assert not set(page.browsers_box) & set(rows)


async def test_row_says_what_is_chosen(state: GuiState):
    """Строки ИИ-раздела говорят, что выбрано, поля открывает «Change» и прячет «Done». Без ИИ его поля открыты сразу."""
    page = SettingsPage(state=state, api_port=3000, api_token=None, choose_theme=Mock())
    async with user_simulation(page.render) as user:
        await user.open('/')
        rows = page.row_by_part
        assert {name: row.is_open for name, row in rows.items()} == {'ai': True, 'phone-numbers': False, 'webhook': False}
        assert [rows[name].words_label.text for name in ('ai', 'webhook')] == ['No AI yet', 'Off']
        with user:
            state.ai.save_source(AiSource(source_id='s1', name='OpenRouter', url='https://ai.example/v1', model='small'))
            page.ai_settings.show_sources()
        assert (rows['ai'].words_label.text, rows['ai'].hint_label.text) == ('OpenRouter', 'small · Asks after $0.50')
        await user.should_not_see('Get the address in Slack')
        button = rows['webhook'].button
        for title, is_open in (('Done', True), ('Change', False)):
            UserInteraction(user=user, elements={button}, target=None).click()
            await user.should_see(title)
            assert (button.text, button.props['aria-expanded'], rows['webhook'].fields_box.visible) == (
                title, str(is_open).lower(), is_open,
            )


async def test_browser_of_first_profile_is_shown(state: GuiState):
    """Браузер, который человек выбрал первому профилю, открытые настройки показывают сразу и не пишут поверх прежний."""
    page = SettingsPage(state=state, api_port=3000, api_token=None, choose_theme=Mock())
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            changes = {'default_browser': BrowserKind.CHROMIUM, 'is_browser_chosen': True}
            state.manager.store.update_settings(changes)
            page._refresh()
        assert page.form.default_browser is BrowserKind.CHROMIUM
        assert page.autosave.saved['default_browser'] is BrowserKind.CHROMIUM
    assert state.manager.store.settings.default_browser is BrowserKind.CHROMIUM


@pytest.mark.parametrize(('saved', 'shown'), [('ru', 'ru'), ('uk', ''), ('', '')])
async def test_only_languages_with_texts(state: GuiState, monkeypatch: pytest.MonkeyPatch, saved: str, shown: str):
    """В списке только языки со словарём, выбранный раньше язык без словаря страницу не ломает."""
    monkeypatch.setattr(LANGUAGE, 'title_by_code', {'en': 'English', 'ru': 'Русский'})
    state.manager.store.update_settings({'language': saved})
    async with user_simulation(SettingsPage(state=state, api_port=3000, api_token=None, choose_theme=Mock()).render) as user:
        await user.open('/')
        [select] = [
            select
            for select in user.find(ui.select).elements
            if 'en' in select.options
        ]
        assert select.options == {'': 'As on this computer', 'en': 'English', 'ru': 'Русский'}
        assert select.value == shown


def test_opened_settings_save_nothing(state: GuiState, page: SettingsPage):
    """Открыть настройки — ещё не выбор: abs по умолчанию не записывается за человека."""
    page.autosave.flush()
    assert not state.manager.store.settings.is_browser_chosen
    assert state.manager.store.settings.default_browser is BrowserKind.CHROME


def test_path_is_saved_only_when_it_exists(state: GuiState, page: SettingsPage, tmp_path: Path):
    """Путь к несуществующему файлу или к папке остаётся в поле с причиной, но не сохраняется."""
    page.form.chrome_path = str(tmp_path / 'chrome')
    page.autosave.flush()
    assert page.autosave.problem == 'There is no such file.'
    assert state.manager.store.settings.chrome_path is None
    page.form.chrome_path = str(tmp_path)
    page.autosave.flush()
    assert page.autosave.problem.startswith('This folder has no browser')
    tmp_path.joinpath('chrome').touch()
    page.form.chrome_path = f' {tmp_path / "chrome"} '
    page.autosave.flush()
    assert (page.autosave.problem, state.manager.store.settings.chrome_path) == ('', str(tmp_path / 'chrome'))
    page.form.chrome_path = ''
    page.autosave.flush()
    assert state.manager.store.settings.chrome_path is None


def test_mac_app_becomes_its_program(state: GuiState, page: SettingsPage, tmp_path: Path):
    """Человек выбирает в Finder «Google Chrome.app», а запускается файл внутри этой папки."""
    binary_path = tmp_path / 'Google Chrome.app' / 'Contents' / 'MacOS' / 'Google Chrome'
    binary_path.parent.mkdir(parents=True)
    binary_path.touch()
    page.form.chrome_path = str(tmp_path / 'Google Chrome.app')
    page.autosave.flush()
    assert (page.autosave.problem, state.manager.store.settings.chrome_path) == ('', str(binary_path))


def test_vanished_path_blocks_no_edit(state: GuiState, tmp_path: Path):
    """Сохранённый браузер удалили: у пути есть причина, но форма не говорит «Not saved» и сохраняет остальное."""
    missing_path = str(tmp_path / 'chrome')
    state.manager.store.save_settings(Settings(chrome_path=missing_path))
    page = open_settings(state)
    page.form.restore_tabs = False
    page.autosave.flush()
    assert page.path_problem_by_name['chrome_path'] == 'There is no such file.'
    assert page.autosave.problem == ''
    saved = state.manager.store.settings
    assert (saved.chrome_path, saved.restore_tabs) == (missing_path, False)


@pytest.mark.parametrize('has_path', [True, False])
async def test_wrong_path_opens_its_section(state: GuiState, tmp_path: Path, has_path: bool):
    """Путь к браузеру не годится: раздел «For developers» раскрыт, причина под полем видна. Без ошибки он свёрнут."""
    state.manager.store.save_settings(Settings(abs_path=str(tmp_path / 'gone') if has_path else None))
    page = SettingsPage(state=state, api_port=3000, api_token=None, choose_theme=Mock())
    async with user_simulation(page.render) as user:
        await user.open('/')
        assert page.developer_expansion.value is has_path
        assert page.abs_input.error == ('There is no such file.' if has_path else None)


def test_own_pages_saved_line_by_line(state: GuiState, page: SettingsPage):
    """Свои адреса нового окна: по одному в строке, пустые строки и пробелы не сохраняются."""
    assert page.form.start_page is StartPageKind.PROFILE
    page.form.start_page = StartPageKind.ADDRESSES
    page.form.start_urls = ' a.example \n\nhttps://b.example/cart\n'
    page.autosave.flush()
    saved = state.manager.store.settings
    assert (saved.start_page, saved.start_urls) == (StartPageKind.ADDRESSES, ['a.example', 'https://b.example/cart'])
    assert open_settings(state).form.start_urls == 'a.example\nhttps://b.example/cart'


def test_second_tab_keeps_other_settings(state: GuiState, page: SettingsPage):
    """Две вкладки меняют разные настройки: сохраняются обе."""
    second_page = open_settings(state)
    page.form.restore_tabs = False
    page.autosave.flush()
    second_page.form.never_own_ip = True
    second_page.autosave.flush()
    assert not state.manager.store.settings.restore_tabs
    assert state.manager.store.settings.never_own_ip


def test_closed_tab_saves_its_last_edit(state: GuiState, page: SettingsPage):
    """Вкладку закрыли сразу после переключателя, а приложение — раньше паузы: последняя правка на диске."""
    state.autosaves.append(page.autosave)
    page.form.restore_tabs = False
    state.save_forms()
    assert not Settings.model_validate_json(state.manager.store.settings_path.read_text()).restore_tabs
    page.form.check_updates = False
    state.forget_form(page.autosave)
    assert not state.manager.store.settings.check_updates
    assert not state.autosaves


async def test_old_logs_are_deleted_on_request(state: GuiState):
    """Логи прошлых версий удаляются только по кнопке и после вопроса. Лог этой версии и лог обновления остаются."""
    logs_path = state.update_log_path.parent
    logs_path.mkdir(parents=True)
    for name in (GUI_LOG_FILE, 'gui.2026-12-01_10-00-00_000000.log', 'gui.log', 'update.log'):
        logs_path.joinpath(name).touch()
    page = LogsPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        user.find('Delete old logs…').click()
        await user.should_see('Delete the old logs?')
        assert len(state.list_old_logs()) == 2
        delete_button = max(user.find(kind=ui.button, content='Delete').elements, key=lambda button: button.id)
        UserInteraction(user=user, elements={delete_button}, target='Delete').click()
        await user.should_see('Old logs deleted.')
        await user.should_not_see('Old logs can hold proxy passwords.')
    assert {path.name for path in logs_path.iterdir()} == {GUI_LOG_FILE, 'update.log'}


async def test_no_old_logs_no_offer(state: GuiState):
    """Без логов прошлых версий о них нет ни слова."""
    async with user_simulation(LogsPage(state).render) as user:
        await user.open('/')
        await user.should_not_see('Old logs can hold proxy passwords.')


@pytest.mark.parametrize(('app_control', 'is_warned'), [(None, False), (0, False), (1, True), (2, False)])
async def test_app_control_warns_next_to_abs(
    state: GuiState,
    monkeypatch: pytest.MonkeyPatch,
    app_control: int | None,
    is_warned: bool,
):
    """Включённый Smart App Control виден в настройках и там, где abs предлагают скачать. Пробный режим ничего не блокирует."""
    monkeypatch.setattr(AbsInstallation, 'find_app_control_state', lambda _: app_control)
    page = SettingsPage(state=state, api_port=3000, api_token=None, choose_theme=Mock())
    field = BrowserField(state=state, form=ProfileForm(browser=BrowserKind.ABS))
    for render in (page.render, field.render):
        async with user_simulation(render) as user:
            await user.open('/')
            await user.should_see('ABS')
            if is_warned:
                await user.should_see(APP_CONTROL_WARNING)
            else:
                await user.should_not_see(APP_CONTROL_WARNING, retries=1)
