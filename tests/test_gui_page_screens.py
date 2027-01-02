"""Живой экран прогона: кадры вкладки, где работает ИИ, адрес для окна и сам экран в окне."""
import asyncio
import base64
import contextlib
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from loguru import logger
from nicegui import ui
from nicegui.events import GenericEventArguments
from nicegui.testing import User, UserInteraction, user_simulation
from patchright.async_api import Error as PlaywrightError

from antidetect.ai.constants import ERROR_PAGE_URL, GIVEN_CUT_TEXT
from antidetect.ai.page_drivers import PageNotGivenError
from antidetect.ai.structures import (
    AiRun,
    AiTask,
    EntryKind,
    HandStep,
    ListLine,
    Point,
    RunEntry,
    RunStatus,
)
from antidetect.ai.tab_cast import TabCast
from antidetect.ai.value_book import ValueBook
from antidetect.gui.live_pictures import LivePictures
from antidetect.gui.live_screen import LiveScreen
from antidetect.gui.page_screens import PageScreen, PageScreens
from antidetect.gui.state import GuiState
from antidetect.gui.structures import ScreenMode, ScreenSize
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


class Driver(SimpleNamespace):
    """Человек за рулём."""

    def __init__(self, holder: str = 'tab', has_window: bool = False):
        super().__init__(
            holder=holder,
            has_window=has_window,
            is_lost=False,
            is_silent=False,
            is_working=False,
            is_ending=False,
            had_typing=False,
            dialog=None,
            chooser=None,
            lines=[],
            list_place=None,
            on_copy=None,
            taken=[],
        )
        for name in ('open_address', 'show_tab', 'add_tab', 'close_tab', 'go_back', 'choose_line', 'answer_dialog', 'give_files'):
            setattr(self, name, AsyncMock())
        self.take = self.taken.append

    def close(self):
        """Рука больше ничего не берёт."""
        self.is_ending = True


class Drivers:
    """Страницы одного открытого профиля."""

    def __init__(self, tab: Tab, secrets: dict[str, str] | None = None):
        mouse = SimpleNamespace(is_shown=False, page=tab, place=None, press_count=0)
        self.reader: SimpleNamespace | None = SimpleNamespace(page=tab, mouse=mouse, book=ValueBook(secrets or {}))
        self.agent: object | None = SimpleNamespace(run=SimpleNamespace(run_id='r1'))
        self.driver: Driver | None = None
        self.is_left = False
        self.front: Tab | None = None
        self.agent_by_run_id: dict[str, object] = {'r1': self.agent}
        self.error: PageNotGivenError | None = None
        self.given: list[str] = []
        self.is_whole = True
        self.is_typed = asyncio.Event()

    def find_reader(self, profile_id: str) -> SimpleNamespace | None:
        """Глаза на страницу."""
        return self.reader

    def find_agent(self, profile_id: str) -> object | None:
        """ИИ профиля."""
        return self.agent

    def find_driver(self, profile_id: str) -> Driver | None:
        """Кто за рулём."""
        return self.driver

    def is_given_to_person(self, profile_id: str) -> bool:
        """Ждёт ли ИИ человека."""
        return self.is_left or self.driver is not None

    def list_tabs(self, profile_id: str) -> list[Tab]:
        """Вкладки."""
        return [self.reader.page]

    async def find_front_page(self, profile_id: str) -> Tab | None:
        """Вкладка спереди."""
        return self.front

    async def take(self, profile_id: str, holder: str) -> Driver:
        """Сесть за руль."""
        if self.error:
            raise self.error

        self.driver = Driver(holder)

        return self.driver

    async def give_back(self, profile_id: str, text: str = ''):
        """Отдать страницу ИИ."""
        self.driver, self.is_left = None, False
        self.given.append(text)

    async def leave(self, profile_id: str) -> bool:
        """Встать из-за руля, когда рука допечатает."""
        if self.driver and self.driver.is_working:
            await self.is_typed.wait()
        self.driver, self.is_left = None, True

        return self.is_whole

    def leave_soon(self, profile_id: str):
        """Окно закрыли."""
        self.driver, self.is_left = None, True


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


async def watch(screen: PageScreen, tab: Tab, name: str = 'first') -> PageScreen:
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
    drivers = Drivers(first)
    screen = await watch(PageScreen(drivers, 'p1'), first)
    assert screen.generate_mark() == '1 1000 500'
    drivers.reader.page = second
    await wait_until(lambda: first.count('Page.stopScreencast') == 1, 'прежняя вкладка не отпущена')
    await wait_until(lambda: second.count('Page.startScreencast') == 1, 'кадры новой вкладки не начались')
    assert screen.generate_mark() == '1 1000 500'
    second.draw('second', width=800)
    screen.look(960)
    assert (screen.generate_mark(), screen.frame.picture) == ('2 800 500', b'second')


async def test_screen_of_plain_profile_shows_tab_in_front():
    """В профиле без задачи видна та вкладка, что спереди, а за рулём вкладку выбирает человек."""
    first, second = Tab(), Tab('https://other.example/')
    drivers = Drivers(first)
    drivers.agent = None
    screen = PageScreen(drivers, 'p1')
    screen.front_interval_s = 0.0
    await watch(screen, first)
    drivers.driver, drivers.front = Driver(), second
    await asyncio.sleep(0.3)
    assert drivers.reader.page is first
    drivers.driver = None
    await wait_until(lambda: second.count('Page.startScreencast') == 1, 'кадры вкладки спереди не начались')


async def test_driven_page_answers_faster():
    """За рулём следующий кадр просят почти сразу, иначе щелчок виден с опозданием."""
    tab = Tab()
    drivers = Drivers(tab)
    screen = await watch(PageScreen(drivers, 'p1'), tab)
    assert screen.cast.interval_s == screen.watch_pause_s
    drivers.driver = Driver()
    await wait_until(lambda: screen.cast.interval_s == screen.drive_pause_s, 'кадры идут по-прежнему редко')
    assert tab.count('Page.startScreencast') == 1


async def test_stream_ends_when_nobody_looks():
    """Окно закрыли: кадры кончились, следующий взгляд начинает их снова."""
    tab = Tab()
    screen = await watch(PageScreen(Drivers(tab), 'p1'), tab)
    screen.look_time_s = 0.2
    await wait_until(lambda: tab.count('Page.stopScreencast') == 1, 'кадры не кончились')
    assert (screen.cast, screen.frame, screen.generate_mark()) == (None, None, '')
    screen.look(960)
    await wait_until(lambda: tab.count('Page.startScreencast') == 2, 'кадры не начались снова')


async def test_large_window_sharpens_picture():
    """Смотрят и мелко, и крупно: вкладка шлёт один поток, крупный."""
    tab = Tab()
    screen = await watch(PageScreen(Drivers(tab), 'p1'), tab)
    screen.look(1600)
    await wait_until(lambda: tab.count('Page.startScreencast') == 2, 'кадры не начались снова')
    assert [options['maxWidth'] for name, options in tab.commands if name == 'Page.startScreencast'] == [960, 1600]


async def test_mark_tells_place_of_mouse():
    """Место мыши в долях кадра. В браузере с окном кружок рисует он сам, в чужой вкладке мыши нет, скрытая вкладка не видна."""
    tab = Tab()
    drivers = Drivers(tab)
    screen = await watch(PageScreen(drivers, 'p1'), tab)
    mouse = drivers.reader.mouse
    mouse.place, mouse.press_count = Point(250, 400), 3
    assert screen.generate_mark() == '1 1000 500 0.2500 0.8000 3'
    mouse.is_shown = True
    assert screen.generate_mark() == '1 1000 500'
    mouse.is_shown, mouse.page = False, Tab()
    assert screen.generate_mark() == '1 1000 500'
    tab.hide()
    assert screen.generate_mark() == ''


async def test_window_gets_only_news():
    """Новый кадр приходит картинкой, сдвиг мыши только заголовком, без новостей ответ ждёт news_time_s."""
    tab = Tab()
    drivers = Drivers(tab)
    screens = PageScreens(drivers)

    async def is_disconnected() -> bool:
        return False

    request = SimpleNamespace(headers={'sec-fetch-site': 'same-origin'}, is_disconnected=is_disconnected)

    async def ask(seen: str) -> tuple[int, str, bytes]:
        answer = await screens.serve(request=request, profile_id='p1', size=ScreenSize.SMALL, seen=seen)

        return answer.status_code, answer.headers.get('x-screen', ''), answer.body

    assert not screens.is_watched('p1')
    first = asyncio.create_task(ask(''))
    await wait_until(lambda: tab.count('Page.startScreencast') == 1, 'кадры не начались')
    tab.draw('first')
    assert await first == (200, '1 1000 500', b'first')
    assert screens.is_watched('p1')
    screens.news_time_s = 0.1
    assert await ask('1 1000 500') == (204, '1 1000 500', b'')
    drivers.reader.mouse.place = Point(500, 250)
    assert await ask('1 1000 500') == (204, '1 1000 500 0.5000 0.5000 0', b'')
    assert screens.find_share('p1', Point(250, 125)) == (0.25, 0.25)
    drivers.reader = None
    assert await ask('1 1000 500') == (204, '', b'')
    assert not screens.screen_by_profile


@pytest.mark.parametrize(('site', 'status'), [(None, 204), ('same-origin', 204), ('same-site', 403), ('cross-site', 403)])
def test_other_pages_do_not_see_screen(state: GuiState, site: str | None, status: int):
    """Страница другой программы на этом компьютере картинку к себе не вставит."""
    app = FastAPI()
    state.screens.register(app)
    headers = {'Sec-Fetch-Site': site} if site else {}
    assert TestClient(app).get('/page-screens/p1/small', headers=headers).status_code == status
    assert TestClient(app).get('/page-screens/p1/huge', headers=headers).status_code == 422
    assert '/page-screens' not in str(app.openapi())


@contextlib.asynccontextmanager
async def open_screen(state: GuiState, drivers: Drivers, run: AiRun | None = None) -> AsyncIterator[tuple[User, LiveScreen]]:
    """Экран профиля p1 в окне приложения."""
    state.ai.drivers = drivers
    screen = LiveScreen(state=state, is_alone=True)
    async with user_simulation(screen.render) as user:
        await user.open('/')
        with user:
            screen.show(profile_id='p1', run=run)
            yield user, screen


def send(user: User, screen: LiveScreen, *steps: dict):
    """Скрипт окна прислал шаги."""
    event = GenericEventArguments(sender=screen.page_box, client=screen.client, args={'detail': list(steps)})
    with user:
        screen._take_steps(event)


async def test_screen_shows_page_then_last_screenshot(state: GuiState):
    """Пока ИИ работает, идут живые кадры и адрес без секретов, потом последний снимок."""
    run = make_run(state)
    drivers = Drivers(Tab('https://shop.example/?key=s3cret-key'), {'api key': 's3cret-key'})
    async with open_screen(state, drivers, run) as (user, screen):
        assert screen.canvas.props['data-screen'] == '/page-screens/p1/small'
        assert screen.address_label.text == 'shop.example/?key={api key}'
        await user.should_see('Live')
        screen._switch_size()
        assert screen.canvas.props['data-screen'] == '/page-screens/p1/full'
        drivers.agent_by_run_id.clear()
        run.status = RunStatus.DONE
        screen.show(profile_id='p1', run=run)
        assert 'data-screen' not in screen.canvas.props
        assert screen.image.props['src'] == '/run-pictures/r1/001.jpg'
        await user.should_see('The last page')
        await user.should_not_see(kind=ui.button, content='Take control')


async def test_person_takes_page_and_gives_it_back(state: GuiState):
    """«Take control» сажает человека за руль, его шаги идут руке, после возврата их никто не берёт."""
    drivers = Drivers(Tab())
    async with open_screen(state, drivers, make_run(state)) as (user, screen):
        send(user, screen, {'kind': 'down', 'x': 1, 'y': 1})
        user.find(kind=ui.button, content='Take control').click()
        await user.should_see('You drive')
        driver = drivers.driver
        assert driver.taken == []
        assert (driver.holder, screen.box.props['data-mode']) == (screen.client.id, 'driven')
        send(user, screen, {'kind': 'down', 'x': 5, 'y': 6}, {'kind': 'bite'}, {'kind': 'text', 'text': 'hi'})
        assert driver.taken == [HandStep(kind='down', x=5, y=6), HandStep(kind='text', text='hi')]
        user.find(kind=ui.button, content='Give back to the AI').click()
        await user.should_see('Live')
        send(user, screen, {'kind': 'text', 'text': 'late'})
        assert (drivers.given, len(driver.taken)) == ([''], 2)


@pytest.mark.parametrize(('had_typing', 'text'), [(True, 'Finishing your typing…'), (False, 'One moment…')])
async def test_window_says_that_typing_ends(state: GuiState, had_typing: bool, text: str):
    """После «Give back» рука ещё допечатывает: это сказано, кнопок нет, новые нажатия и адрес никто не берёт."""
    drivers = Drivers(Tab())
    async with open_screen(state, drivers, make_run(state)) as (user, screen):
        await screen.take()
        driver = drivers.driver
        driver.is_working, driver.had_typing = True, had_typing
        user.find(kind=ui.button, content='Give back to the AI').click()
        await user.should_see(text)
        assert (screen.mode, screen.box.props['data-mode']) == (ScreenMode.FINISHING, 'finishing')
        await user.should_not_see(kind=ui.button, content='Give back to the AI')
        await user.should_not_see(kind=ui.button, content='Take control')
        send(user, screen, {'kind': 'text', 'text': 'late'})
        screen.address_input.set_value('other.example')
        await screen._open_address()
        assert (driver.taken, drivers.given) == ([], [])
        driver.open_address.assert_not_awaited()
        drivers.is_typed.set()
        await user.should_see('Live')
        assert drivers.given == ['']


@pytest.mark.parametrize('has_agent', [True, False])
async def test_page_that_has_not_taken_typing(state: GuiState, has_agent: bool):
    """Страница зависла посреди набора: человек узнаёт, что набрано не всё, и с задачей, и без неё."""
    drivers = Drivers(Tab())
    drivers.is_whole = False
    if not has_agent:
        drivers.agent = None
    async with open_screen(state, drivers, make_run(state) if has_agent else None) as (user, screen):
        screen.state.manager.is_running = lambda profile_id: True
        screen.show(profile_id='p1', run=screen.run)
        await screen.take()
        user.find(kind=ui.button, content='Give back to the AI' if has_agent else 'Done').click()
        await user.should_see(GIVEN_CUT_TEXT)


async def test_note_goes_with_page(state: GuiState):
    """Записка для ИИ уходит и с большого экрана, где её поля не видно, и второй раз не уходит."""
    run = make_run(state)
    state.draft_by_run[run.run_id] = ' I signed in \n'
    drivers = Drivers(Tab())
    async with open_screen(state, drivers, run) as (user, screen):
        for _ in range(2):
            await screen.take()
            screen._switch_size()
            user.find(kind=ui.button, content='Give back to the AI').click()
            await user.should_see('Live')
        assert drivers.given == ['I signed in', '']


async def test_address_that_did_not_open(state: GuiState):
    """Сайт не открылся, Chrome называет страницу chrome-error://: в адресе и на вкладке то, что набрали, и для следующего адреса тоже."""
    tab = Tab(ERROR_PAGE_URL)
    tab.title = AsyncMock(return_value='')
    history = {'currentIndex': 1, 'entries': [{'url': 'about:blank'}, {'url': 'https://nope.example/a?key=s3cret-key'}]}

    async def answer(method: str, options: dict | None = None) -> dict:
        return history if method == 'Page.getNavigationHistory' else {}

    tab.send = answer
    drivers = Drivers(tab, {'api key': 's3cret-key'})
    async with open_screen(state, drivers, make_run(state)) as (_, screen):
        state.screens.is_watched = lambda profile_id: True
        screen.watch_interval_s = screen.drive_interval_s = 0.05
        await wait_until(lambda: screen.address_label.text == 'nope.example/a?key={api key}', 'адрес не тот')
        assert [shown.title for shown in screen._list_tabs()] == ['nope.example']
        await screen.take()
        assert screen.address_input.value == 'nope.example/a?key=s3cret-key'
        history['entries'][1] = {'url': 'https://also-no.example/'}
        await wait_until(lambda: screen.address_input.value == 'also-no.example/', 'адрес прежний')


async def test_second_window_only_looks(state: GuiState):
    """За рулём другое окно: это видно, а щелчки отсюда до страницы не доходят."""
    drivers = Drivers(Tab())
    drivers.driver = Driver(holder='another tab')
    async with open_screen(state, drivers, make_run(state)) as (user, screen):
        await user.should_see('Another window drives')
        await user.should_not_see(kind=ui.button, content='Take control')
        send(user, screen, {'kind': 'down', 'x': 1, 'y': 1}, {'kind': 'text', 'text': 'mine'})
        await screen._open_address()
        assert drivers.driver.taken == []


async def test_page_that_is_not_given_says_why(state: GuiState):
    """Сесть за руль нельзя: причина словами, экран снова живой."""
    drivers = Drivers(Tab())
    drivers.error = PageNotGivenError('The profile warms up now: stop the warm-up first')
    async with open_screen(state, drivers) as (user, screen):
        screen.state.manager.is_running = lambda profile_id: True
        screen.show(profile_id='p1')
        user.find(kind=ui.button, content='Take control').click()
        await user.should_see('The profile warms up now')
        assert screen.mode is ScreenMode.LIVE


async def test_lost_window_leaves_page(state: GuiState):
    """Руль отпустили без этого окна, оно молчало: экран узнал сам, «Take control» снова на месте."""
    drivers = Drivers(Tab())
    async with open_screen(state, drivers, make_run(state)) as (user, screen):
        await screen.take()
        drivers.driver = None
        await wait_until(lambda: screen.known_mode is ScreenMode.LIVE, 'экран не узнал')
        await user.should_see(kind=ui.button, content='Take control')


async def test_closed_window_leaves_page(state: GuiState):
    """Вкладку приложения закрыли посреди управления: страница ни у кого."""
    drivers = Drivers(Tab())
    async with open_screen(state, drivers, make_run(state)) as (_, screen):
        await screen.take()
        screen.client.delete()
        assert drivers.driver is None
        assert drivers.is_left


async def test_windows_of_browser_stand_over_page(state: GuiState):
    """Список, окно сайта и вопрос о файле Chrome рисует вне страницы: их показывает экран."""
    drivers = Drivers(Tab())
    async with open_screen(state, drivers, make_run(state)) as (user, screen):
        await screen.take()
        driver = drivers.driver
        driver.lines = [ListLine(text=name, is_chosen=name == 'Germany', is_locked=False) for name in ('Germany', 'France')]
        driver.list_place = Point(10, 20)
        await user.should_see('France')
        [france] = user.find('France').elements
        line_button = france.parent_slot.parent
        UserInteraction(user=user, elements={line_button}, target=None).trigger('click')
        await wait_until(lambda: driver.choose_line.await_count, 'строка не выбрана')
        driver.choose_line.assert_awaited_once_with(1)
        driver.lines = []
        driver.dialog = SimpleNamespace(type='prompt', message='Your city?', default_value='')
        await user.should_see('Your city?')
        user.find('OK').click()
        await wait_until(lambda: driver.answer_dialog.await_count, 'окно сайта без ответа')
        driver.answer_dialog.assert_awaited_once_with(is_yes=True, text='')
        driver.dialog = None
        driver.chooser = SimpleNamespace(is_multiple=lambda: False)
        await user.should_see('The site asks for a file')


async def test_address_opens_in_tab_of_person(state: GuiState):
    """Адрес открывается без «https://», файлы компьютера через него не открыть."""
    drivers = Drivers(Tab())
    async with open_screen(state, drivers, make_run(state)) as (user, screen):
        screen.address_input.set_value('other.example')
        await screen._open_address()
        await screen.take()
        screen.address_input.set_value('file:///etc/passwd')
        await screen._open_address()
        await user.should_see('Only the addresses of sites open here.')
        drivers.driver.open_address.assert_not_awaited()
        screen.address_input.set_value('other.example')
        await screen._open_address()
        drivers.driver.open_address.assert_awaited_once_with('https://other.example')


async def test_address_of_empty_tab_is_empty(state: GuiState):
    """В поле пустой вкладки нет слов «Empty tab»: адрес дописывали бы к ним, и он уходил в поиск."""
    async with open_screen(state, Drivers(Tab(url='about:blank')), make_run(state)) as (_, screen):
        await screen.take()
        assert screen.address_input.value == ''
        assert screen.address_label.text == 'Empty tab'


async def test_typed_text_stays_out_of_log(state: GuiState):
    """Пароль, который человек печатает на странице, не попадает в журнал, даже если шаг не разобрать."""
    lines: list[str] = []
    sink = logger.add(lines.append, level='TRACE')
    try:
        async with open_screen(state, Drivers(Tab()), make_run(state)) as (user, screen):
            await screen.take()
            send(user, screen, {'kind': 'text', 'text': 'pa55-w0rd'}, {'kind': 'text', 'text': ['pa55-w0rd']})

    finally:
        logger.remove(sink)

    assert 'pa55-w0rd' not in ''.join(lines)


def make_agent(tab: Tab) -> SimpleNamespace:
    """ИИ, который работает во вкладке."""
    run = SimpleNamespace(profile_id='p1', status=RunStatus.RUNNING)

    return SimpleNamespace(reader=Drivers(tab).reader, worked_s=1.0, run=run)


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
        screens = {name: tile.screen for name, tile in page.batch_view.live_row.tile_by_run_id.items()}
        assert screens['r1'].canvas.props['data-screen'] == PageScreens.generate_url('p1', size=ScreenSize.SMALL)
        assert (screens['r1'].canvas.visible, screens['r2'].canvas.visible) == (True, False)
        state.ai.agent_by_run_id.clear()
        with user:
            page._show_batch()
        assert (screens['r1'].canvas.visible, screens['r1'].canvas.props.get('data-screen')) == (False, None)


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
