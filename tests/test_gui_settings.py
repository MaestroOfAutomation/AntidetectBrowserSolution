from pathlib import Path

import pytest

from antidetect.abs_install import AbsInstallation
from antidetect.browser import ChromeSetup
from antidetect.gui.settings import SettingsPage
from antidetect.gui.state import GuiState
from antidetect.manager import ProfileManager
from antidetect.structures import BrowserKind, Settings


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
    page = SettingsPage(state=state, api_port=3000, api_token=None)
    page._load({'default_browser', 'chrome_path', 'abs_path', 'restore_tabs', 'check_updates'})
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


def test_second_tab_keeps_other_settings(state: GuiState, page: SettingsPage):
    """Две вкладки меняют разные настройки: сохраняются обе."""
    second_page = open_settings(state)
    page.form.restore_tabs = False
    page.autosave.flush()
    second_page.form.check_updates = False
    second_page.autosave.flush()
    assert not state.manager.store.settings.restore_tabs
    assert not state.manager.store.settings.check_updates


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
