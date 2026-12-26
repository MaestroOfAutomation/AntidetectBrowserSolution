"""Журнал изменений в окне: места входа, окно обновления, отказ GitHub, раскрытие версии."""
import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import aiohttp
import pytest
from nicegui import ui
from nicegui.testing import User, UserInteraction, user_simulation

from antidetect.gui.app import GuiShell
from antidetect.gui.changelog import Changelog, ChangelogParser
from antidetect.gui.changelog_view import ChangelogDialog, ChangelogView
from antidetect.gui.constants import RELEASES_URL
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Toast
from antidetect.manager import ProfileManager
from antidetect.structures import Profile

VERSION = '5.1.0'
OLD_CHANGES = """## [Unreleased]

- A secret of the next version.

## [5.1.0] - 2026-12-22

- Something that you have.

## [5.0.0] - 2026-12-20

- Something old.
"""
CHANGES = """## [Unreleased]

- A secret of the next version.

## [5.3.0] - 2026-12-26

- A version that is on its way.

## [5.2.0] - 2026-12-25

### Added

- **A new page for proxies.** It checks a list of them.
- A second change. More about it.
- A third change.
- The last change of a long list.

## [5.1.1] - 2026-12-24

- A version that you have missed.
""" + OLD_CHANGES
LOADED_TEXT = 'This text came from GitHub today at'


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> GuiState:
    """Приложение 5.1.0 после 5.0.0, в пакете которого журнал кончается на 5.1.0."""
    for module in ('antidetect', 'antidetect.gui.app', 'antidetect.gui.changelog_view', 'antidetect.gui.state', 'antidetect.install'):
        monkeypatch.setattr(f'{module}.__version__', VERSION)
    (tmp_path / 'version.json').write_text('{"version": "5.0.0", "is_announced": true}', encoding='utf-8')
    ProfileManager(tmp_path).store.save_profile(Profile(name='Shop'))
    gui_state = GuiState(ProfileManager(tmp_path))
    gui_state.changelog.releases = ChangelogParser().parse(OLD_CHANGES)
    monkeypatch.setattr(gui_state.installation, 'fetch_latest_version', AsyncMock(return_value=VERSION))

    return gui_state


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """GitHub, который отдаёт CHANGES."""
    request = AsyncMock(return_value=CHANGES)
    monkeypatch.setattr(Changelog, '_request', request)

    return request


def fail_with(status: int) -> aiohttp.ClientResponseError:
    """Ответ GitHub с таким кодом."""
    return aiohttp.ClientResponseError(request_info=Mock(), history=(), status=status)


def list_shown_versions(user: User) -> list[str]:
    """Версии в окне сверху вниз и черта между новыми для человека и остальными."""
    names = {'release-version', 'release-mark'}
    labels = [
        element
        for element in user.client.elements.values()
        if isinstance(element, ui.label) and names & set(element.classes)
    ]

    return [label.text for label in sorted(labels, key=lambda label: label.id)]


@asynccontextmanager
async def open_window(show: Callable[[], None]) -> AsyncIterator[User]:
    """Страница с кнопкой, которая открыла окно."""
    async with user_simulation(lambda: ui.button('Open', on_click=show)) as user:
        await user.open('/')
        user.find('Open').click()
        await user.should_see(ui.dialog)
        yield user


def show_update(state: GuiState) -> Callable[[], None]:
    """Окно обновления."""
    return GuiShell(state=state, api_port=8188, api_token=None)._show_update


@pytest.mark.parametrize('place', ['help', 'settings', 'notice'])
async def test_changes_open_in_app(state: GuiState, github: AsyncMock, monkeypatch: pytest.MonkeyPatch, place: str):
    """Меню Help, настройки и сообщение после обновления открывают журнал в самом окне, новая версия сверху."""
    notices: list[tuple[str, str]] = []

    def keep(text: str, button_title: str, on_click: Callable[[], None]):
        notices.append((text, button_title))
        ui.button('Notice', on_click=on_click)

    monkeypatch.setattr(Toast, 'show_button', keep)
    state.updated_to = VERSION if place == 'notice' else None
    shell = GuiShell(state=state, api_port=8188, api_token=None)
    async with user_simulation(shell.render) as user:
        await user.open('/')
        if place == 'help':
            [word] = user.find(kind=ui.item_section, content='What is new…').elements
            UserInteraction(user, {word.parent_slot.parent}, None).click()
        elif place == 'settings':
            shell._open_page('settings')
            user.find(kind=ui.button, content='What is new…').click()
        else:
            await user.should_see('Notice')
            user.find('Notice').click()
            assert notices == [(f'Updated to {VERSION}.', 'What is new…')]
        await user.should_see(LOADED_TEXT)
        assert list_shown_versions(user) == ['5.1.0', 'You had 5.0.0 before the update', '5.0.0']
        [tag] = user.find('Installed').elements
        assert tag.parent_slot.children[0].text == VERSION
        [dialog] = user.find(ui.dialog).elements
        assert dialog.props['aria-label'] == 'What is new'
        await user.should_not_see('A secret of the next version')


async def test_update_shows_missed_versions(state: GuiState, github: AsyncMock):
    """В окне обновления всё между версией человека и новой: без его версии, без Unreleased и без того, чего ещё нет на PyPI."""
    state.latest_version = '5.2.0'
    async with open_window(show_update(state)) as user:
        await user.should_see('New since 5.1.0, the version that you have.')
        assert list_shown_versions(user) == ['5.2.0', '5.1.1']
        await user.should_see('A new page for proxies')
        await user.should_see('A version that you have missed.')
        await user.should_not_see('It checks a list of them')
        await user.should_not_see('The last change of a long list')


async def test_version_opens_and_closes(state: GuiState, github: AsyncMock):
    """«All 4 changes» раскрывает версию на месте и сворачивает её, у короткой версии кнопки нет."""
    state.latest_version = '5.2.0'
    async with open_window(show_update(state)) as user:
        await user.should_see('All 4 changes')
        [button] = user.find('All 4 changes').elements
        assert (button.props['aria-expanded'], button.props['aria-label']) == ('false', 'All 4 changes of 5.2.0')
        user.find('All 4 changes').click()
        await user.should_see('It checks a list of them')
        await user.should_see('The last change of a long list')
        assert button.props['aria-expanded'] == 'true'
        user.find('All 4 changes').click()
        await user.should_not_see('It checks a list of them')
        assert button.props['aria-expanded'] == 'false'
        await user.should_not_see('All 1 changes')


@pytest.mark.parametrize(('error', 'text'), [
    (fail_with(404), 'The changes of 5.2.0 did not load: GitHub answered 404.'),
    (fail_with(403), 'The changes of 5.2.0 did not load: GitHub takes no more questions from this IP now, wait an hour.'),
    (TimeoutError(), 'The changes of 5.2.0 did not load: GitHub is not reachable, check the internet.'),
])
async def test_failed_load_is_tried_again(state: GuiState, github: AsyncMock, error: Exception, text: str):
    """GitHub не ответил: окно обновления называет причину и работает дальше, «Try again» приносит журнал."""
    github.side_effect = error
    state.latest_version = '5.2.0'
    async with open_window(show_update(state)) as user:
        await user.should_see(text)
        assert list_shown_versions(user) == []
        await user.should_see('Close')
        github.side_effect = None
        user.find('Try again').click()
        await user.should_see('New since 5.1.0, the version that you have.')
        assert list_shown_versions(user) == ['5.2.0', '5.1.1']
        await user.should_not_see('Try again')


async def test_old_text_says_where_it_is_from(state: GuiState, github: AsyncMock):
    """GitHub молчит, а журнал открыт: виден текст из пакета, и сказано, что он оттуда."""
    github.side_effect = TimeoutError()
    async with open_window(ChangelogDialog(state).show) as user:
        await user.should_see('GitHub is not reachable, check the internet. This text came with version 5.1.0.')
        assert list_shown_versions(user)[0] == '5.1.0'
        await user.should_see('Try again')


async def test_text_without_new_version(state: GuiState, github: AsyncMock):
    """Версия вышла минуту назад, а файл на GitHub ещё прежний: сказано, что о ней пока ничего нет."""
    github.return_value = OLD_CHANGES
    state.latest_version = '5.2.0'
    async with open_window(show_update(state)) as user:
        await user.should_see('GitHub has no text about 5.2.0 yet.')
        await user.should_see('Load from GitHub')


async def test_window_asks_github_once(state: GuiState, github: AsyncMock):
    """Окно открывают снова и снова, и во второй вкладке тоже: запрос один."""
    async with open_window(ChangelogDialog(state).show) as user:
        await user.should_see(LOADED_TEXT)
        with user:
            for _ in range(3):
                ChangelogDialog(state).show()
        await asyncio.sleep(0.05)
    assert github.await_count == 1


async def test_switched_off_updates_ask_nothing(state: GuiState, github: AsyncMock):
    """Проверка обновлений выключена: окно само в сеть не идёт, журнал приносит кнопка."""
    store = state.manager.store
    store.save_settings(store.settings.model_copy(update={'check_updates': False}))
    async with open_window(ChangelogDialog(state).show) as user:
        await user.should_see('This text came with version 5.1.0.')
        await asyncio.sleep(0.05)
        assert github.await_count == 0
        user.find('Load from GitHub').click()
        await user.should_see(LOADED_TEXT)
        await user.should_not_see('Load from GitHub')
    assert github.await_count == 1


async def test_two_clicks_load_once(state: GuiState, github: AsyncMock):
    """«Load from GitHub» нажали в двух вкладках сразу: запрос один."""
    for _ in range(2):
        state.load_changelog()
    await state.changelog_load
    assert github.await_count == 1


@pytest.mark.parametrize(('on_pypi', 'versions'), [
    ('5.3.0', ['5.3.0', '5.2.0', '5.1.1', '5.1.0']),
    ('5.1.0', ['5.1.0']),
    (None, ['5.1.0']),
])
async def test_new_version_in_text_is_checked(
    state: GuiState,
    github: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
    on_pypi: str | None,
    versions: list[str],
):
    """Журнал назвал версию, о которой приложение не знало: оно спрашивает PyPI и показывает её, только если она вышла."""
    fetch = AsyncMock(return_value=on_pypi, side_effect=None if on_pypi else TimeoutError)
    monkeypatch.setattr(state.installation, 'fetch_latest_version', fetch)
    async with open_window(ChangelogDialog(state).show) as user:
        await user.should_see(LOADED_TEXT)
        assert list_shown_versions(user)[:-2] == versions
    assert fetch.await_count == 1
    assert state.latest_version == (on_pypi if on_pypi != VERSION else None)


async def test_found_version_brings_its_changes(state: GuiState, github: AsyncMock, monkeypatch: pytest.MonkeyPatch):
    """Приложение нашло новую версию: её журнал загружен заранее и один раз, окно обновления открывается уже с ним."""
    monkeypatch.setattr(state.installation, 'fetch_latest_version', AsyncMock(return_value='5.2.0'))
    for _ in range(3):
        await state.check_version()
        await state.changelog_load
        state.changelog.pause_s = 0.0
    assert github.await_count == 1
    async with open_window(show_update(state)) as user:
        assert list_shown_versions(user) == ['5.2.0', '5.1.1']


async def test_check_without_news_loads_nothing(state: GuiState, github: AsyncMock):
    """Новой версии нет: проверка обновлений журнал не трогает."""
    await state.check_version()
    assert state.changelog_load is None
    assert github.await_count == 0


async def test_idle_changes_send_nothing(state: GuiState, github: AsyncMock, monkeypatch: pytest.MonkeyPatch):
    """Ничего нового: открытое окно не перерисовывается, и раскрытая версия остаётся на месте."""
    sent_elements: list[ui.element] = []
    view = ChangelogView(state)
    async with user_simulation(view.render) as user:
        await user.open('/')
        await user.should_see(LOADED_TEXT)
        monkeypatch.setattr(ui.element, 'update', lambda element: sent_elements.append(element))
        with user:
            view._refresh()
        assert not sent_elements


async def test_closed_changes_are_deleted(state: GuiState, github: AsyncMock):
    """Закрытое окно уходит со страницы вместе со своим таймером."""
    async with open_window(ChangelogDialog(state).show) as user:
        await user.should_see(LOADED_TEXT)
        user.find(ui.dialog).trigger('hide')
        await user.should_not_see(ui.dialog)
        assert not [element for element in user.client.elements.values() if isinstance(element, ui.timer)]


async def test_github_link_is_only_in_footer(state: GuiState, github: AsyncMock):
    """Наружу ведёт одна второстепенная ссылка внизу окна, в новой вкладке."""
    async with open_window(ChangelogDialog(state).show) as user:
        await user.should_see(LOADED_TEXT)
        [link] = user.find(ui.link).elements
    assert (link.props['href'], link.props['target']) == (RELEASES_URL, '_blank')
