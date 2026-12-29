"""Стена запущенных профилей: карточки, живые картинки, окна на экране."""
import base64
import io
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from nicegui.testing import User, UserInteraction, user_simulation
from patchright.async_api import Error as PlaywrightError
from PIL import Image

from antidetect.ai.structures import AiRun, RunStatus
from antidetect.gui.live_pictures import LivePictures
from antidetect.gui.profile_windows import ProfileWindows, WindowPlanner
from antidetect.gui.profiles import ProfilesPage
from antidetect.gui.state import GuiState
from antidetect.gui.structures import PagePlace, WindowLayout, WindowPlace
from antidetect.launcher import BrowserSession
from antidetect.manager import ProfileManager
from antidetect.structures import Profile, ProfileStatus
from tests.test_manager import FakePage, make_session

SCREEN = WindowPlace(left=0, top=30, width=2560, height=1318)


def show_running(state: GuiState, session: BrowserSession):
    """Профиль сессии запущен."""
    runtime = state.manager.determine_state(session.profile.profile_id)
    runtime.status, runtime.session = ProfileStatus.RUNNING, session


def make_picture() -> bytes:
    """Снимок страницы 1600 на 900."""
    output = io.BytesIO()
    Image.new('RGB', (1600, 900), '#0f5c7a').save(output, 'JPEG')

    return output.getvalue()


class SitePage(FakePage):
    """Вкладка с DevTools: снимок, место окна и экран."""

    def __init__(self, url: str, place: tuple[int, int, int, int] = (0, 30, 1200, 800), window_state: str = 'normal'):
        super().__init__(url)
        self.context = self
        self.bounds = dict(zip(('left', 'top', 'width', 'height'), place, strict=True), windowState=window_state)
        self.commands: list[tuple[str, dict]] = []
        self.visibility = 'visible'
        self.error: Exception | None = None
        self.is_front = False
        self.is_gone = False

    def is_closed(self) -> bool:
        """Закрыли ли вкладку."""
        return self.is_gone

    async def new_cdp_session(self, page: 'SitePage') -> 'SitePage':
        """Сама себе DevTools."""
        return page

    async def detach(self):
        """Отпускать нечего."""

    async def evaluate(self, _script: str) -> str:
        """Видна ли вкладка."""
        return self.visibility

    async def bring_to_front(self):
        """Окно вышло вперёд."""
        self.is_front = True

    async def send(self, method: str, options: dict | None = None) -> dict | None:
        """Отвечает на команды DevTools."""
        self.commands.append((method, options or {}))
        if self.error:
            raise self.error

        if method == 'Page.captureScreenshot':
            return {'data': base64.b64encode(make_picture()).decode()}

        if method == 'Browser.getWindowForTarget':
            return {'windowId': 7, 'bounds': self.bounds}

        if method == 'Emulation.getScreenInfos':
            screens = [
                {'isPrimary': False, 'availLeft': 2560, 'availTop': 0, 'availWidth': 1000, 'availHeight': 1000},
                {'isPrimary': True, 'availLeft': 0, 'availTop': 30, 'availWidth': 2560, 'availHeight': 1318},
            ]
            return {'screenInfos': screens}

        return None

    def list_methods(self, method: str) -> list[dict]:
        """С чем вызывали команду."""
        return [options for name, options in self.commands if name == method]


@pytest.fixture
def state(tmp_path: Path) -> GuiState:
    """Приложение без профилей."""
    return GuiState(ProfileManager(tmp_path / 'data'))


@pytest.fixture
def run(state: GuiState, tmp_path: Path) -> Callable[..., tuple[Profile, BrowserSession]]:
    """Делает профиль запущенным с этими вкладками."""

    def add(name: str, *pages: SitePage, headless: bool = True) -> tuple[Profile, BrowserSession]:
        profile = state.manager.store.save_profile(Profile(name=name))
        session = make_session(tmp_path / name, profile, pages=list(pages), headless=headless)
        show_running(state, session)

        return profile, session

    return add


@asynccontextmanager
async def open_wall(state: GuiState) -> AsyncIterator[tuple[User, ProfilesPage]]:
    """Стена на странице профилей."""
    page = ProfilesPage(state=state, open_proxies=lambda: None, connect_script=lambda profile_id: None, open_run=print)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_place(PagePlace(view='wall'))
            page.refresh()
        yield user, page


async def test_wall_shows_running_profiles(state: GuiState, run: Callable):
    """На стене только запущенные, по имени. Карточка называет сайт и того, кто там работает."""
    state.manager.store.save_profile(Profile(name='Closed'))
    shop, _ = run('Shop', SitePage('https://www.shop.example/cart'), headless=False)
    mail, _ = run('Mail', SitePage('about:blank'))
    async with open_wall(state) as (user, page):
        assert list(page.wall.card_by_id) == [mail.profile_id, shop.profile_id]
        await user.should_see('shop.example')
        await user.should_see('Empty tab')
        await user.should_see('You')
        await user.should_see('No window')
        await user.should_not_see('Closed')
        assert page.read_place()['view'] == 'wall'
        del state.manager.state_by_id[mail.profile_id]
        with user:
            page.refresh()
        assert list(page.wall.card_by_id) == [shop.profile_id]


async def test_wall_follows_search(state: GuiState, run: Callable):
    """Поиск прячет карточки, пустая стена говорит почему и ведёт к списку."""
    run('Shop', SitePage('https://shop.example/'))
    async with open_wall(state) as (user, page):
        page.search_input.set_value('mail')
        with user:
            page.refresh()
        assert not page.wall.card_by_id
        await user.should_see('No running profile matches your search')
        user.find('Show the list').click()
        assert page.view == 'list'


async def test_click_opens_window_or_picture(state: GuiState, run: Callable):
    """Окно выходит вперёд, свёрнутое сначала разворачивается. Без окна открывается крупная картинка."""
    window_page = SitePage('https://shop.example/', window_state='minimized')
    shop, _ = run('Shop', window_page, headless=False)
    mail, _ = run('Mail', SitePage('https://mail.example/'))
    async with open_wall(state) as (user, page):
        for profile in (shop, mail):
            button = page.wall.card_by_id[profile.profile_id].picture_button
            UserInteraction(user=user, elements={button}, target=None).click()
        await user.should_see('Clicks do not reach the page.')
    assert window_page.is_front
    assert window_page.list_methods('Browser.setWindowBounds') == [{'windowId': 7, 'bounds': {'windowState': 'normal'}}]


async def test_picture_is_small_and_fresh(state: GuiState, run: Callable):
    """Картинка снята без обрезки и уменьшена здесь: от clip страница видит чужой размер окна. Следующие три секунды та же."""
    page = SitePage('https://shop.example/')
    profile, _ = run('Shop', page)
    pictures = LivePictures(state)
    answer = await pictures.serve(profile_id=profile.profile_id, size='small')
    assert Image.open(io.BytesIO(answer.body)).size == (720, 405)
    full = await pictures.serve(profile_id=profile.profile_id, size='full')
    assert Image.open(io.BytesIO(full.body)).size == (1600, 900)
    [options] = page.list_methods('Page.captureScreenshot')
    assert 'clip' not in options


async def test_no_picture_without_answer(state: GuiState, run: Callable):
    """Закрытый профиль и страница с открытым alert() остаются без картинки, прежняя не теряется."""
    page = SitePage('https://shop.example/')
    profile, _ = run('Shop', page)
    pictures = LivePictures(state)
    pictures.fresh_time_s = 0.0
    assert (await pictures.serve(profile_id='gone1234', size='small')).status_code == 204
    page.error = PlaywrightError('Target closed')
    assert (await pictures.serve(profile_id=profile.profile_id, size='small')).status_code == 204
    page.error = None
    assert (await pictures.serve(profile_id=profile.profile_id, size='small')).status_code == 200
    page.error = PlaywrightError('Target closed')
    assert (await pictures.serve(profile_id=profile.profile_id, size='small')).status_code == 200


async def test_hidden_tab_is_not_drawn(state: GuiState, run: Callable):
    """Браузер прячет вкладку по-настоящему: снимок заметен ей, снимается видимая, а без видимой никакая."""
    front, hidden = SitePage('https://shop.example/'), SitePage('https://mail.example/')
    hidden.visibility = 'hidden'
    profile, session = run('Shop', front, hidden)
    session.plan = session.plan._replace(real_focus=True)
    pictures = LivePictures(state)
    pictures.fresh_time_s = 0.0
    assert (await pictures.find(profile.profile_id)) is not None
    front.visibility = 'hidden'
    await pictures.find(profile.profile_id)
    assert (len(front.list_methods('Page.captureScreenshot')), len(hidden.list_methods('Page.captureScreenshot'))) == (1, 0)


async def test_ai_works_without_other_eyes(state: GuiState, run: Callable, monkeypatch: pytest.MonkeyPatch):
    """Пока в профиле работает ИИ, стена показывает его последний снимок и не трогает страницу."""
    page = SitePage('https://shop.example/')
    profile, _ = run('Shop', page)
    ai_run = AiRun(run_id='r1', task_id='t1', profile_id=profile.profile_id, profile_name='Shop', model='cheap', status=RunStatus.RUNNING)
    monkeypatch.setattr(state, 'find_working_run', lambda profile_id: ai_run)
    monkeypatch.setattr('antidetect.gui.live_pictures.RunPictures.find_last', lambda run: 'step-1.jpg')
    folder = state.ai.get_run_folder(ai_run)
    folder.mkdir(parents=True)
    (folder / 'step-1.jpg').write_bytes(b'picture of the run')
    answer = await LivePictures(state).serve(profile_id=profile.profile_id, size='small')
    assert answer.body == b'picture of the run'
    assert not page.commands


@pytest.mark.parametrize(
    ('sizes', 'layout', 'corners'),
    [
        # Помещаются рядом: зазор в восемь точек.
        ([(1200, 600)] * 4, WindowLayout.GRID, [(0, 30), (1208, 30), (0, 638), (1208, 638)]),
        ([(800, 600)] * 3, WindowLayout.ROW, [(0, 30), (808, 30), (1616, 30)]),
        # Не помещаются: окна заходят друг на друга, у каждого виден край.
        ([(1600, 900)] * 4, WindowLayout.GRID, [(0, 30), (960, 30), (0, 448), (960, 448)]),
        ([(1600, 900)] * 3, WindowLayout.ROW, [(0, 30), (480, 30), (960, 30)]),
        # Окно во весь экран: каскад, иначе последнее закрыло бы все.
        ([(2560, 1318)] * 3, WindowLayout.GRID, [(0, 30), (32, 62), (64, 94)]),
        ([(1200, 800)], WindowLayout.GRID, [(0, 30)]),
    ],
)
def test_windows_get_places(sizes: list[tuple[int, int]], layout: WindowLayout, corners: list[tuple[int, int]]):
    """Окна расходятся по экрану без смены размера."""
    assert WindowPlanner(SCREEN).plan(sizes=sizes, layout=layout) == corners


async def test_arrange_keeps_sizes(state: GuiState, run: Callable):
    """Двигаются только обычные окна, размера в команде нет: его видят сайты."""
    first, second, small = SitePage('a'), SitePage('b'), SitePage('c', window_state='minimized')
    hidden = SitePage('d')
    for name, page in (('A', first), ('B', second), ('C', small)):
        run(name, page, headless=False)
    run('D', hidden)
    assert await ProfileWindows(state).arrange(WindowLayout.ROW) == 2
    bounds = [page.list_methods('Browser.setWindowBounds') for page in (first, second, small, hidden)]
    assert bounds == [
        [{'windowId': 7, 'bounds': {'left': 0, 'top': 30}}],
        [{'windowId': 7, 'bounds': {'left': 1208, 'top': 30}}],
        [],
        [],
    ]


def test_last_page_is_remembered(tmp_path: Path):
    """Стена и показ окна берут вкладку, где открыли страницу последней, а не рамку внутри неё."""
    pages = [SitePage('https://shop.example/'), SitePage('https://mail.example/')]
    session = make_session(tmp_path, Profile(name='Shop'), pages=list(pages), headless=False)
    assert session.last_page is pages[1]
    session._take_navigation(SimpleNamespace(parent_frame=None, page=pages[0]))
    assert session.last_page is pages[0]
    session._take_navigation(SimpleNamespace(parent_frame=object(), page=pages[1]))
    assert session.last_page is pages[0]
