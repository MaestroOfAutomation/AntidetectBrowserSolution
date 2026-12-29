from functools import partial
from pathlib import Path

import pytest
from nicegui import ui
from nicegui.testing import user_simulation

from antidetect.constants import BOOKMARK_LIMIT
from antidetect.gui.constants import (
    BOOKMARKS_FILE_ERROR,
    BOOKMARKS_HINT,
    BOOKMARKS_LIMIT_ERROR,
)
from antidetect.gui.profiles import ProfilesPage
from antidetect.gui.shared_bookmarks import SharedBookmarksDialog
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Toast
from antidetect.manager import ProfileManager
from antidetect.structures import Profile, SharedBookmarks, SharedLink
from tests.conftest import wait_until


@pytest.fixture
def state(tmp_path: Path) -> GuiState:
    """Окно с двумя профилями: у одного есть тег."""
    state = GuiState(ProfileManager(tmp_path))
    state.manager.store.save_profile(Profile(name='Ann', tags=['shop']))
    state.manager.store.save_profile(Profile(name='Bob'))

    return state


@pytest.fixture
def toasts(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Сообщения окна."""
    texts: list[str] = []
    monkeypatch.setattr(Toast, 'show', texts.append)
    monkeypatch.setattr(Toast, 'error', texts.append)

    return texts


class PickedFile:
    """Файл, который человек выбрал в окне."""

    def __init__(self, content: bytes):
        self.file = self
        self.content = content

    async def read(self) -> bytes:
        """Содержимое файла."""
        return self.content


async def test_dialog_saves_bookmarks(state: GuiState, toasts: list[str]):
    """Строки человека становятся закладками, окно сразу говорит, как их поняло."""
    dialog = SharedBookmarksDialog(state)
    async with user_simulation(root=lambda: ui.button('Open', on_click=dialog.show)) as user:
        await user.open('/')
        user.find('Open').click()
        await user.should_see(BOOKMARKS_HINT)
        with user:
            dialog.text_input.set_value('https://news.example\nShops\nAmazon amazon.example')
        assert dialog.count_label.text == '2 bookmarks, folders: Shops'
        with user:
            dialog.title_input.set_value('Team')
            dialog.tag_select.set_value(['shop'])
        user.find('Save').click()
        await wait_until(lambda: toasts, 'Окно не ответило на сохранение')
    assert state.manager.shared_folder.read() == SharedBookmarks(
        title='Team',
        links=[
            SharedLink(title='news.example', url='https://news.example/'),
            SharedLink(title='Amazon', url='https://amazon.example/', folder='Shops'),
        ],
        tags=['shop'],
    )
    assert toasts == ['Saved. Profiles show it from their next start.']


async def test_save_with_open_profile(
    state: GuiState,
    toasts: list[str],
    monkeypatch: pytest.MonkeyPatch,
):
    """Открытый профиль получит закладки только после перезапуска, окно об этом говорит."""
    monkeypatch.setattr(state.manager, 'is_open', lambda profile_id: True)
    dialog = SharedBookmarksDialog(state)
    async with user_simulation(root=lambda: ui.button('Open', on_click=dialog.show)) as user:
        await user.open('/')
        user.find('Open').click()
        await user.should_see(BOOKMARKS_HINT)
        user.find('Save').click()
        await wait_until(lambda: toasts, 'Окно не ответило на сохранение')
    assert toasts == ['Saved. Open profiles show it after a restart.']


async def test_file_adds_bookmarks(state: GuiState, toasts: list[str]):
    """Файл браузера дополняет список без повторов, чужой файл ничего не портит."""
    dialog = SharedBookmarksDialog(state)
    page: bytes = (
        b'<DL><p><DT><A HREF="https://a.example/">A</A>'
        b'<DT><A HREF="https://b.example/">B</A></DL>'
    )
    async with user_simulation(root=lambda: ui.button('Open', on_click=dialog.show)) as user:
        await user.open('/')
        user.find('Open').click()
        await user.should_see(BOOKMARKS_HINT)
        with user:
            dialog.text_input.set_value('A https://a.example/')
            await dialog._take_file(PickedFile(page))
            assert dialog.text_input.value == 'A https://a.example/\nB https://b.example/'
            await dialog._take_file(PickedFile(b'%PDF-1.7'))
        assert dialog.text_input.value == 'A https://a.example/\nB https://b.example/'
    assert toasts == [BOOKMARKS_FILE_ERROR]


async def test_too_long_list_is_not_saved(state: GuiState):
    """Слишком длинный список виден до сохранения."""
    dialog = SharedBookmarksDialog(state)
    lines: list[str] = [f'https://a{index}.example' for index in range(BOOKMARK_LIMIT + 1)]
    async with user_simulation(root=lambda: ui.button('Open', on_click=dialog.show)) as user:
        await user.open('/')
        user.find('Open').click()
        await user.should_see(BOOKMARKS_HINT)
        with user:
            dialog.text_input.set_value('\n'.join(lines))
        assert dialog.count_label.text == BOOKMARKS_LIMIT_ERROR
        assert not dialog.save_button.enabled


async def test_unknown_line_stays(state: GuiState, toasts: list[str]):
    """
    Строка со ссылкой, которую не разобрать, не пропадает молча: окно называет её и не сохраняет,
    а файл браузера дополняет список, не выбрасывая её.
    """
    dialog = SharedBookmarksDialog(state)
    page: bytes = b'<DL><p><DT><A HREF="https://a.example/">A</A></DL>'
    async with user_simulation(root=lambda: ui.button('Open', on_click=dialog.show)) as user:
        await user.open('/')
        user.find('Open').click()
        await user.should_see(BOOKMARKS_HINT)
        with user:
            dialog.text_input.set_value('Shops\nebay https://ebay.example hello\nB b.example')
        assert dialog.count_label.text == 'Line 2 is not understood: ebay https://ebay.example hello'
        assert not dialog.save_button.enabled
        with user:
            await dialog._take_file(PickedFile(page))
        assert dialog.text_input.value.splitlines() == [
            'A https://a.example/',
            '',
            'Shops:',
            'B https://b.example/',
            'ebay https://ebay.example hello',
        ]
        with user:
            dialog.text_input.set_value('Shops\nebay https://ebay.example hello\n\nB b.example\nfile:///etc/hosts')
        assert dialog.count_label.text == (
            '2 lines are not understood: 2, 5. The first one: ebay https://ebay.example hello'
        )
        with user:
            dialog.text_input.set_value('Shops\nebay https://ebay.example\nB b.example')
        assert dialog.count_label.text == '2 bookmarks, folders: Shops'
        assert dialog.save_button.enabled
    assert toasts == []


async def test_menu_opens_bookmarks(state: GuiState):
    """Общие закладки стоят в меню страницы профилей."""
    page = ProfilesPage(
        state=state,
        open_proxies=lambda: None,
        connect_script=lambda profile_id: None,
        open_run=partial(print),
        open_logins=print,
    )
    async with user_simulation(root=page.render) as user:
        await user.open('/')
        user.find('Shared bookmarks…')
        with user:
            page.bookmarks_dialog.show()
        await user.should_see(BOOKMARKS_HINT)
