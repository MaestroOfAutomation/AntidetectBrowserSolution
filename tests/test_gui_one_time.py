import asyncio
from collections.abc import Callable
from functools import partial
from pathlib import Path

import pytest
from nicegui import ui
from nicegui.testing import user_simulation

from antidetect.gui.constants import (
    NO_PROXY_FORBIDDEN_TEXT,
    ONE_TIME_PROXY_LOST_TEXT,
    ONE_TIME_TEXT,
    THROWAWAY_NOTE,
)
from antidetect.gui.launch import ProfileStarter
from antidetect.gui.one_time import OneTimeProfile
from antidetect.gui.profiles import ProfilesPage
from antidetect.gui.state import GuiState
from antidetect.manager import ProfileManager
from antidetect.profile_templates import ProfileTemplates
from antidetect.structures import (
    BrowserKind,
    FingerprintPlatform,
    OneTimeChoice,
    Profile,
)
from tests.conftest import needs_posix
from tests.test_gui_proxies import add_proxy


class FakeStarter(ProfileStarter):
    """Запуск, который только запоминает профиль."""

    def __init__(self, state: GuiState):
        super().__init__(state)
        self.started: list[Profile] = []

    async def start(self, profile_id: str, **_):
        """Запомнить профиль таким, каким его запускают."""
        self.started.append(self.store.get_profile(profile_id))


@pytest.fixture
def state(tmp_path: Path, host_mac: Callable) -> GuiState:
    """Пустое окно на Маке с ABS."""
    return GuiState(ProfileManager(tmp_path))


def make_button(state: GuiState) -> OneTimeProfile:
    """Кнопка с запуском без браузера."""
    return OneTimeProfile(
        state=state,
        starter=FakeStarter(state),
        on_created=lambda profile_id: None,
    )


@needs_posix
async def test_click_without_proxies(state: GuiState):
    """Прокси нет, выбирать нечего: первый же щелчок создаёт и запускает одноразовый профиль."""
    button = make_button(state)
    async with user_simulation(root=button.render) as user:
        await user.open('/')
        with user:
            await button.start()
            await button.start()
    first, second = button.starter.started
    assert (first.name, second.name) == ('One-time 1', 'One-time 2')
    assert first.throwaway
    assert first.proxy_id is None
    assert first.seed != second.seed


@needs_posix
async def test_first_click_asks_for_proxy(state: GuiState):
    """С сохранёнными прокси свой IP молча не показываем: выбор один раз, потом один щелчок."""
    proxy_id = add_proxy(state, 'socks5://bob:secret@203.0.113.10:1080').proxy_id
    button = make_button(state)
    async with user_simulation(root=button.render) as user:
        await user.open('/')
        with user:
            await button.start()
        await user.should_see(ONE_TIME_TEXT)
        assert button.starter.started == []
        state.manager.store.update_settings({'one_time': OneTimeChoice(proxy_id=proxy_id)})
        with user:
            button.refresh()
            await button.start()
        title: str = button.button.props['title']
    assert [profile.proxy_id for profile in button.starter.started] == [proxy_id]
    assert '203.0.113.10' in title
    assert 'secret' not in title


@needs_posix
async def test_dialog_remembers_choice(state: GuiState):
    """Прокси и шаблон из окна выбора остаются для следующего щелчка."""
    proxy_id = add_proxy(state, 'socks5://203.0.113.10:1080').proxy_id
    templates = ProfileTemplates(state.manager.store)
    source = Profile(
        name='Shop',
        browser=BrowserKind.ABS,
        fingerprint_platform=FingerprintPlatform.WINDOWS,
    )
    templates.save(templates.generate_template(name='Germany', profile=source))
    state.manager.store.update_settings({
        'one_time': OneTimeChoice(proxy_id=proxy_id, template='Germany'),
    })
    button = make_button(state)
    async with user_simulation(root=button.render) as user:
        await user.open('/')
        with user:
            button.show()
        await user.should_see(ONE_TIME_TEXT)
        user.find('Start').click()
        await asyncio.wait_for(wait_started(button), timeout=10.0)
    profile = button.starter.started[0]
    assert profile.proxy_id == proxy_id
    assert profile.fingerprint_platform is FingerprintPlatform.WINDOWS
    assert state.manager.store.settings.one_time == OneTimeChoice(
        proxy_id=proxy_id,
        template='Germany',
    )


async def wait_started(button: OneTimeProfile):
    """Ждать, пока кнопка запустит профиль."""
    while not button.starter.started:
        await asyncio.sleep(0.01)


@needs_posix
@pytest.mark.parametrize('has_other_proxy', [True, False])
async def test_deleted_proxy_asks_again(state: GuiState, has_other_proxy: bool):
    """Запомненный прокси удалили, хоть бы и последний: свой IP вместо него сам не включается."""
    if has_other_proxy:
        add_proxy(state, 'socks5://203.0.113.10:1080')
    state.manager.store.update_settings({'one_time': OneTimeChoice(proxy_id='gone')})
    button = make_button(state)
    async with user_simulation(root=button.render) as user:
        await user.open('/')
        with user:
            await button.start()
        await user.should_see(ONE_TIME_TEXT)
        await user.should_see(ONE_TIME_PROXY_LOST_TEXT)
        assert 'your own IP' not in button.button.props['title']
        assert button.starter.started == []
        user.find('Start').click()
        await asyncio.wait_for(wait_started(button), timeout=10.0)
    assert button.starter.started[0].proxy_id is None


@needs_posix
async def test_own_ip_is_forbidden(state: GuiState):
    """Настройки не открывают профили со своим IP: кнопка спрашивает прокси, пустого профиля в списке не остаётся."""
    store = state.manager.store
    store.update_settings({'never_own_ip': True})
    button = make_button(state)
    async with user_simulation(root=button.render) as user:
        await user.open('/')
        assert 'your own IP' not in button.button.props['title']
        with user:
            await button.start()
        await user.should_see(ONE_TIME_TEXT)
        user.find('Start').click()
        await user.should_see(NO_PROXY_FORBIDDEN_TEXT, kind=ui.notification)
        await user.should_not_see('hrowaway')
    assert (store.list_profiles(), store.settings.one_time) == ([], None)


@needs_posix
async def test_deleted_template_is_no_obstacle(state: GuiState):
    """Шаблон удалили: профиль открывается с обычными настройками."""
    state.manager.store.update_settings({'one_time': OneTimeChoice(template='gone')})
    button = make_button(state)
    async with user_simulation(root=button.render) as user:
        await user.open('/')
        with user:
            await button.start()
    assert len(button.starter.started) == 1


@needs_posix
async def test_kept_profile(state: GuiState):
    """«Keep» в строке делает профиль обычным, пока он ещё открыт."""
    profile = state.manager.store.save_profile(Profile(name='One-time 1', throwaway=True))
    page = ProfilesPage(
        state=state,
        open_proxies=lambda: None,
        connect_script=lambda profile_id: None,
        open_run=partial(print),
        open_logins=print,
    )
    async with user_simulation(root=page.render) as user:
        await user.open('/')
        assert page.table.rows[0]['vanish_text'] == THROWAWAY_NOTE
        with user:
            page._keep_profile(profile.profile_id)
        await user.should_see('One-time 1 stays after you close it.')
    assert not state.manager.store.get_profile(profile.profile_id).throwaway
