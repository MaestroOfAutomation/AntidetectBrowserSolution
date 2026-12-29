"""Окно «2FA codes» профиля: код с отсчётом, новый ключ, удаление после вопроса."""
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from nicegui import ui
from nicegui.testing import User, UserInteraction
from nicegui.testing.user_simulation import user_simulation

from antidetect.gui.state import GuiState
from antidetect.gui.two_factor import TwoFactorDialog
from antidetect.manager import ProfileManager
from antidetect.structures import Profile
from antidetect.two_factor import TwoFactorBook, TwoFactorMaker

KEY = 'JBSWY3DPEHPK3PXP'
START_S = 1_800_000_000.0


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Часы компьютера, начало периода."""
    clock = SimpleNamespace(now_s=START_S)
    monkeypatch.setattr('antidetect.gui.two_factor.time', SimpleNamespace(time=lambda: clock.now_s))

    return clock


@asynccontextmanager
async def open_dialog(tmp_path: Path) -> AsyncIterator[tuple[User, TwoFactorDialog, TwoFactorBook]]:
    """Окно профиля Shop, как из меню строки."""
    state = GuiState(ProfileManager(tmp_path / 'data'))
    profile = state.manager.store.save_profile(Profile(profile_id='shop', name='Shop'))
    dialog = TwoFactorDialog(state=state, profile=profile)
    async with user_simulation(lambda: ui.button('Open', on_click=dialog.show)) as user:
        await user.open('/')
        user.find('Open').click()
        await user.should_see('2FA codes of Shop')
        yield user, dialog, state.ai.two_factor


async def test_code_goes_on_by_itself(tmp_path: Path, clock: SimpleNamespace):
    """Ключ добавлен: виден код с секундами, через период он другой, и копируется уже новый."""
    async with open_dialog(tmp_path) as (user, dialog, book):
        with user:
            dialog.key_input.set_value('jbsw y3dp ehpk 3pxp')
            dialog.site_input.set_value('https://shop.example/login')
            dialog._add_key()
        await user.should_see('shop.example')
        await user.should_see('30 s')
        key = book.list_keys('shop')[0]
        for passed_s, seconds in ((0.0, '30 s'), (27.0, '3 s'), (30.0, '30 s')):
            clock.now_s = START_S + passed_s
            with user:
                dialog._show_codes()
            await user.should_see(seconds)
            code = TwoFactorMaker.generate_code(key, clock.now_s).text
            [line] = dialog.lines
            assert (line.code_label.text, line.copy_button.props['data-copy']) == (f'{code[:3]} {code[3:]}', code)
        assert dialog.key_input.value == ''


@pytest.mark.parametrize(('key', 'site', 'problem'), [
    ('482193', 'shop.example', 'This is a code, not a key'),
    (KEY, '', 'Write the site of this key'),
])
async def test_wrong_key_is_not_saved(tmp_path: Path, clock: SimpleNamespace, key: str, site: str, problem: str):
    """Код вместо ключа или ключ без сайта: причина стоит у поля, в профиле ничего нет."""
    async with open_dialog(tmp_path) as (user, dialog, book):
        with user:
            dialog.key_input.set_value(key)
            dialog.site_input.set_value(site)
            dialog._add_key()
        assert problem in (dialog.key_input.error or dialog.site_input.error)
        assert not book.list_keys('shop')


async def test_key_is_deleted_after_yes(tmp_path: Path, clock: SimpleNamespace):
    """Перед удалением окно говорит, чем это грозит, и лишь потом ключа нет."""
    async with open_dialog(tmp_path) as (user, dialog, book):
        book.add_key('shop', TwoFactorMaker().parse_key(KEY, site='shop.example'))
        with user:
            dialog._show_lines()
            dialog._confirm_delete(book.list_keys('shop')[0])
        await user.should_see('Delete the 2FA key of shop.example?')
        await user.should_see('you can lose the way into the account')
        assert book.has_keys('shop')
        [button] = [element for element in user.find(ui.button).elements if element.text == 'Delete']
        UserInteraction(user=user, elements={button}, target=None).click()
        await user.should_not_see('Copy the code of shop.example')
        assert not book.has_keys('shop')
