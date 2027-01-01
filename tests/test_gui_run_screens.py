"""Живой экран прогона: кадры вкладки, где работает ИИ, адрес для окна и сам экран в окне."""
import asyncio
import base64
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from nicegui.testing import UserInteraction, user_simulation
from patchright.async_api import Error as PlaywrightError

from antidetect.ai.structures import AiRun, AiTask, EntryKind, Point, RunEntry, RunStatus
from antidetect.ai.tab_cast import TabCast
from antidetect.ai.value_book import ValueBook
from antidetect.gui.batch_view import RunCard
from antidetect.gui.live_pictures import LivePictures
from antidetect.gui.live_screen import LiveScreen
from antidetect.gui.run_screens import RunScreen, RunScreens
from antidetect.gui.state import GuiState
from antidetect.gui.structures import ScreenSize
from antidetect.gui.tasks import TasksPage
from antidetect.manager import ProfileManager
from antidetect.structures import Profile
from tests.conftest import wait_until


class Tab:
    """Вкладка, которая шлёт кадры как Chrome: следующий только после ответа на прежний."""

    def __init__(self, url: str = 'https://shop.example/'):
        self.url = url
        self.context = self
        self.commands: list[tuple[str, dict]] = []
        self.handlers: dict[str, Callable] = {}
        self.error: Exception | None = None
        self.is_stuck = False
        self.is_gone = False

    def is_closed(self) -> bool:
        """Закрыли ли вкладку."""
        return self.is_gone

    async def new_cdp_session(self, page: 'Tab') -> 'Tab':
        """Сама себе DevTools."""
        return page

    def on(self, event: str, handler: Callable):
        """Кто ждёт кадров."""
        self.handlers[event] = handler

    async def send(self, method: str, options: dict | None = None):
        """Запоминает команду."""
        self.commands.append((method, options or {}))
        if self.error:
            raise self.error

    async def detach(self):
        """Страница с открытым alert() не отпускает."""
        if self.is_stuck:
            await asyncio.Event().wait()

    def draw(self, name: str, width: int = 1000, height: int = 500):
        """Страница перерисовалась."""
        self.handlers['Page.screencastFrame']({
            'data': base64.b64encode(name.encode()).decode(),
            'metadata': {'deviceWidth': width, 'deviceHeight': height},
            'sessionId': len(self.commands),
        })

    def hide(self, is_hidden: bool = True):
        """Вкладку закрыла другая."""
        self.handlers['Page.screencastVisibilityChanged']({'visible': not is_hidden})

    def count(self, method: str) -> int:
        """Сколько раз вызвали команду."""
        return [name for name, _ in self.commands].count(method)


def make_agent(tab: Tab, secrets: dict[str, str] | None = None) -> SimpleNamespace:
    """ИИ, который работает во вкладке."""
    mouse = SimpleNamespace(is_shown=False, page=tab, place=None, press_count=0)

    return SimpleNamespace(reader=SimpleNamespace(page=tab, mouse=mouse, book=ValueBook(secrets or {})))


@pytest.fixture
def state(tmp_path: Path) -> GuiState:
    """Общее состояние приложения с одним профилем."""
    state = GuiState(ProfileManager(tmp_path / 'data'))
    state.manager.store.save_profile(Profile(profile_id='p1', name='ann'))

    return state


def make_run(state: GuiState, run_id: str = 'r1', status: RunStatus = RunStatus.RUNNING) -> AiRun:
    """Прогон с одним снимком."""
    run = AiRun(
        run_id=run_id,
        task_id='t1',
        profile_id='p1',
        profile_name='ann',
        batch_id='b1',
        model='cheap',
        status=status,
        entries=[RunEntry(kind=EntryKind.STEP, text='open shop.example', picture='001.jpg')],
    )
    state.ai._save_run(run)

    return run


async def watch(screen: RunScreen, tab: Tab, name: str = 'first') -> RunScreen:
    """Кто-то посмотрел, и вкладка прислала кадр."""
    screen.look(960)
    await wait_until(lambda: tab.count('Page.startScreencast') == 1, 'кадры не начались')
    tab.draw(name)
    screen.look(960)

    return screen


async def test_next_frame_waits_for_pause():
    """Chrome шлёт следующий кадр только после ответа, а отвечаем мы раз в interval_s: лишние кадры бросает он сам."""
    tab = Tab()
    cast = TabCast(page=tab, side=960)
    cast.interval_s = 0.05
    await cast.start()
    [(_, options)] = tab.commands
    assert (options['maxWidth'], options['maxHeight'], options['maxFramesInFlight'], options['sendLastFrame']) == (960, 960, 1, True)
    tab.draw('first', width=1280, height=640)
    assert cast.frame == (b'first', 1280, 640)
    assert tab.count('Page.screencastFrameAck') == 0
    await wait_until(lambda: tab.count('Page.screencastFrameAck') == 1, 'следующий кадр не попросили')
    await cast.stop()
    assert tab.count('Page.stopScreencast') == 1


async def test_hidden_tab_has_no_frame():
    """Вкладку закрыла другая: кадра не будет, ждать нечего."""
    tab = Tab()
    cast = TabCast(page=tab, side=960)
    await cast.start()
    waiter = asyncio.create_task(cast.wait_frame())
    await asyncio.sleep(0)
    tab.hide()
    assert await waiter is None
    await cast.stop()


@pytest.mark.parametrize('error', [None, PlaywrightError('Target closed')])
async def test_tab_is_left_without_waiting(error: Exception | None):
    """Открытый alert() не отпускает вкладку, закрытая отвечает ошибкой: прогону это не мешает."""
    tab = Tab()
    cast = TabCast(page=tab, side=960)
    cast.leave_timeout_s = 0.05
    await cast.start()
    tab.is_stuck, tab.error = True, error
    async with asyncio.timeout(2.0):
        await cast.stop()


@pytest.mark.parametrize('error', [None, PlaywrightError('Target closed')])
async def test_prepare_never_stops_run(error: Exception | None):
    """Первый кадр до сайта не пришёл или вкладка закрылась: прогон идёт дальше."""
    tab = Tab()
    tab.error = error
    async with asyncio.timeout(3.0):
        await TabCast.prepare(tab)


async def test_screen_goes_with_ai_to_another_tab():
    """ИИ перешёл в другую вкладку: прежняя отпущена, кадры идут из новой."""
    first, second = Tab(), Tab('https://other.example/')
    agent = make_agent(first)
    screen = await watch(RunScreen(agent), first)
    assert screen.generate_mark() == '1'
    agent.reader.page = second
    await wait_until(lambda: first.count('Page.stopScreencast') == 1, 'прежняя вкладка не отпущена')
    await wait_until(lambda: second.count('Page.startScreencast') == 1, 'кадры новой вкладки не начались')
    assert screen.generate_mark() == '1'
    second.draw('second')
    screen.look(960)
    assert (screen.generate_mark(), screen.frame.picture) == ('2', b'second')


async def test_stream_ends_when_nobody_looks():
    """Окно закрыли: кадры кончились, следующий взгляд начинает их снова."""
    tab = Tab()
    screen = await watch(RunScreen(make_agent(tab)), tab)
    screen.look_time_s = 0.2
    await wait_until(lambda: tab.count('Page.stopScreencast') == 1, 'кадры не кончились')
    assert (screen.cast, screen.frame, screen.generate_mark()) == (None, None, '')
    screen.look(960)
    await wait_until(lambda: tab.count('Page.startScreencast') == 2, 'кадры не начались снова')


async def test_large_window_sharpens_picture():
    """Смотрят и мелко, и крупно: вкладка шлёт один поток, крупный."""
    tab = Tab()
    screen = await watch(RunScreen(make_agent(tab)), tab)
    screen.look(1600)
    await wait_until(lambda: tab.count('Page.startScreencast') == 2, 'кадры не начались снова')
    assert [options['maxWidth'] for name, options in tab.commands if name == 'Page.startScreencast'] == [960, 1600]


async def test_mark_tells_place_of_mouse():
    """Место мыши в долях кадра. В браузере с окном кружок рисует он сам, в чужой вкладке мыши нет, скрытая вкладка не видна."""
    tab = Tab()
    agent = make_agent(tab)
    screen = await watch(RunScreen(agent), tab)
    mouse = agent.reader.mouse
    mouse.place, mouse.press_count = Point(250, 400), 3
    assert screen.generate_mark() == '1 0.2500 0.8000 3'
    mouse.is_shown = True
    assert screen.generate_mark() == '1'
    mouse.is_shown, mouse.page = False, Tab()
    assert screen.generate_mark() == '1'
    tab.hide()
    assert screen.generate_mark() == ''


async def test_window_gets_only_news(state: GuiState):
    """Новый кадр приходит картинкой, сдвиг мыши только заголовком, без новостей ответ ждёт news_time_s."""
    run, tab = make_run(state), Tab()
    agent = state.ai.agent_by_run_id[run.run_id] = make_agent(tab)
    screens = RunScreens(state.ai)

    async def is_disconnected() -> bool:
        return False

    request = SimpleNamespace(headers={'sec-fetch-site': 'same-origin'}, is_disconnected=is_disconnected)

    async def ask(seen: str) -> tuple[int, str, bytes]:
        answer = await screens.serve(request=request, run_id=run.run_id, size=ScreenSize.SMALL, seen=seen)

        return answer.status_code, answer.headers.get('x-screen', ''), answer.body

    first = asyncio.create_task(ask(''))
    await wait_until(lambda: tab.count('Page.startScreencast') == 1, 'кадры не начались')
    tab.draw('first')
    assert await first == (200, '1', b'first')
    screens.news_time_s = 0.1
    assert await ask('1') == (204, '1', b'')
    agent.reader.mouse.place = Point(500, 250)
    assert await ask('1') == (204, '1 0.5000 0.5000 0', b'')
    state.ai.agent_by_run_id.clear()
    assert await ask('1') == (204, '', b'')
    assert not screens.screen_by_run_id


@pytest.mark.parametrize(('site', 'status'), [(None, 204), ('same-origin', 204), ('same-site', 403), ('cross-site', 403)])
def test_other_pages_do_not_see_screen(state: GuiState, site: str | None, status: int):
    """Страница другой программы на этом компьютере картинку к себе не вставит."""
    app = FastAPI()
    RunScreens(state.ai).register(app)
    headers = {'Sec-Fetch-Site': site} if site else {}
    assert TestClient(app).get('/run-screens/r1/small', headers=headers).status_code == status
    assert TestClient(app).get('/run-screens/r1/huge', headers=headers).status_code == 422
    assert '/run-screens' not in str(app.openapi())


async def test_screen_shows_page_then_last_screenshot(state: GuiState):
    """Пока ИИ работает, идут живые кадры и адрес без секретов, потом последний снимок."""
    run = make_run(state)
    state.ai.agent_by_run_id['r1'] = make_agent(Tab('https://shop.example/?key=s3cret-key'), {'api key': 's3cret-key'})
    opened: list[str] = []
    screen = LiveScreen(service=state.ai, on_open=lambda: opened.append('last'))
    async with user_simulation(screen.render) as user:
        await user.open('/')
        with user:
            screen.show(run)
        assert screen.canvas.props['data-screen'] == '/run-screens/r1/small'
        assert screen.address_label.text == 'shop.example/?key={api key}'
        assert not screen.last_label.visible
        UserInteraction(user=user, elements={screen.view}, target=None).trigger('click')
        await user.should_see('Clicks do not reach the page')
        assert screen.large_screen.canvas.props['data-screen'] == '/run-screens/r1/full'
        state.ai.agent_by_run_id.clear()
        run.status = RunStatus.DONE
        with user:
            screen.show(run)
        for shown in (screen, screen.large_screen):
            assert 'data-screen' not in shown.canvas.props
            assert shown.last_label.visible
            assert shown.image.props['src'] == '/run-pictures/r1/001.jpg'
        UserInteraction(user=user, elements={screen.view}, target=None).trigger('click')
        assert opened == ['last']


async def test_card_is_live_while_ai_works(state: GuiState):
    """Карточка пачки живая, пока в прогоне работает ИИ, потом на ней последний снимок."""
    state.ai.save_task(AiTask(task_id='t1', prompt='Buy bread', profile_ids=['p1']))
    for name in ('r1', 'r2'):
        make_run(state, name)
    state.ai.agent_by_run_id['r1'] = make_agent(Tab())
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task('t1')
        cards: dict[str, RunCard] = page.batch_view.card_by_run_id
        assert cards['r1'].live_image.props['data-live'] == '/live-pictures/p1/small'
        assert 'data-live' not in cards['r2'].live_image.props
        state.ai.agent_by_run_id.clear()
        with user:
            cards['r1'].refresh()
        assert 'data-live' not in cards['r1'].live_image.props
        assert not cards['r1'].live_image.visible


async def test_wall_takes_tab_of_ai(state: GuiState):
    """Картинка прогона для стены и карточки: один кадр вкладки ИИ, страницу перерисовать не просят."""
    run, tab = make_run(state), Tab()
    state.ai.agent_by_run_id[run.run_id] = make_agent(tab)
    shot = asyncio.create_task(LivePictures(state)._shoot_run(run))
    await wait_until(lambda: tab.count('Page.startScreencast') == 1, 'кадры не начались')
    tab.draw('now')
    assert await shot == b'now'
    await wait_until(lambda: tab.count('Page.stopScreencast') == 1, 'кадры не кончились')
    assert tab.count('Page.captureScreenshot') == 0
