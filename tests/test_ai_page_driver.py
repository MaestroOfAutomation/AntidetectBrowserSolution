"""Человек за рулём: его щелчки и клавиши идут через руку профиля, страница с человеком одна."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from antidetect.ai.handover import HandoverBook
from antidetect.ai.page_driver import PageDriver
from antidetect.ai.page_drivers import PageDrivers, PageNotGivenError
from antidetect.ai.structures import HandStep, ListLine, Point, RunStatus
from antidetect.ai.value_book import ValueBook
from antidetect.humanize import PAGE_ATTRIBUTE
from antidetect.structures import Profile
from tests.conftest import wait_until


class Hand:
    """Мышь и клавиатура страницы: что они сделали, по порядку."""

    def __init__(self):
        self.deeds: list[tuple] = []
        self.hung: set[str] = set()

    def __getattr__(self, name: str):
        """Любое движение руки."""
        async def do(*args, **kwargs):
            self.deeds.append((name, *args, *(value for value in kwargs.values() if value != 'left')))
            while name in self.hung:
                await asyncio.sleep(0.005)

        return do


class StubPage:
    """Страница без браузера, в одном её месте список."""

    def __init__(self, notch_px: float = 100.0):
        self.hand = Hand()
        self.mouse = self.keyboard = self.hand
        self.url = 'https://shop.example/'
        self.frames: list = []
        self.focused: list[str] | None = None
        self.element: SimpleNamespace | None = None
        self.goto = AsyncMock()
        self.bring_to_front = AsyncMock()
        setattr(self, PAGE_ATTRIBUTE, SimpleNamespace(notch_px=notch_px))

    async def evaluate_handle(self, script: str, place: list[float]) -> SimpleNamespace:
        """Что стоит под точкой."""
        return SimpleNamespace(as_element=lambda: self.element)


class StubReader:
    """Глаза на одну вкладку."""

    def __init__(self, page: StubPage):
        self.page = page
        self.context = SimpleNamespace(pages=[page])
        self.book = ValueBook({})
        self.mouse = SimpleNamespace(place=None, follow=AsyncMock(), leave=AsyncMock(), press=Mock())
        self.dialog = None
        self.chooser = None
        self.is_attached: bool = False
        self.catch_choosers = Mock()
        self.release_choosers = Mock()

    async def get_page(self) -> StubPage:
        """Вкладка, где человек."""
        return self.page

    def list_pages(self) -> list[StubPage]:
        """Все вкладки."""
        return [self.page]

    def adopt(self, page: StubPage):
        """Вкладка уже своя."""

    def detach(self):
        """Вкладки снова ничьи."""
        self.is_attached = False


@pytest.fixture
async def page() -> StubPage:
    """Страница для рук."""
    return StubPage()


@pytest.fixture
async def driver(page: StubPage):
    """Человек за рулём без окна браузера, профиль показывает Windows."""
    driver = PageDriver(reader=StubReader(page), is_mac=False, has_window=False, holder='tab')
    driver.long_press_s = 0.1
    driver.double_click_s = 0.0
    driver.start()
    yield driver
    page.hand.hung.clear()
    await driver.stop()


async def finish(driver: PageDriver):
    """Ждёт, пока рука сделает всё."""
    await wait_until(lambda: not driver.steps and not driver.job_step, 'рука не закончила')


def press(driver: PageDriver, x: float, y: float, **more):
    """Короткий щелчок человека."""
    driver.take(HandStep(kind='down', x=x, y=y, **more))
    driver.take(HandStep(kind='up', x=x, y=y))


async def test_click_goes_through_hand(driver: PageDriver, page: StubPage):
    """Рука сначала ведёт мышь в точку, потом нажимает там."""
    press(driver, 300.5, 200.0)
    await finish(driver)
    assert page.hand.deeds == [('move', 300.5, 200.0), ('click', 300.5, 200.0)]


async def test_second_press_stays_in_place(driver: PageDriver, page: StubPage):
    """Второе нажатие двойного щелчка попадает туда же, хотя указатель человека дрогнул."""
    press(driver, 300.0, 200.0)
    press(driver, 302.0, 201.0, count=2)
    press(driver, 340.0, 201.0, count=2)
    await finish(driver)
    assert [deed[1:3] for deed in page.hand.deeds if deed[0] == 'click'] == [(300.0, 200.0), (300.0, 200.0), (340.0, 201.0)]


async def test_button_is_held_as_long_as_person_holds(driver: PageDriver, page: StubPage):
    """«Нажмите и держите» держится, пока держит человек, и не становится щелчком."""
    driver.take(HandStep(kind='down', x=10.0, y=10.0))
    await wait_until(lambda: ('down',) in page.hand.deeds, 'кнопка не нажата')
    assert ('up',) not in page.hand.deeds
    driver.take(HandStep(kind='up', x=10.0, y=10.0))
    await finish(driver)
    assert [deed[0] for deed in page.hand.deeds] == ['move', 'down', 'up']


async def test_drag_follows_person(driver: PageDriver, page: StubPage):
    """Протягивание: мышь с нажатой кнопкой приходит туда, где человек отпустил."""
    driver.take(HandStep(kind='down', x=10.0, y=10.0))
    for x in (40.0, 80.0, 120.0):
        driver.take(HandStep(kind='drag', x=x, y=10.0))
    driver.take(HandStep(kind='up', x=120.0, y=10.0))
    await finish(driver)
    assert [deed[0] for deed in page.hand.deeds] == ['move', 'down', 'move', 'up']
    assert page.hand.deeds[2] == ('move', 120.0, 10.0)


@pytest.mark.parametrize('is_left', [True, False])
async def test_button_is_not_left_pressed(driver: PageDriver, page: StubPage, is_left: bool):
    """Человек закрыл окно или связь пропала посреди протягивания: кнопка отпущена."""
    driver.hold_limit_s = 0.0 if not is_left else 100.0
    driver.take(HandStep(kind='down', x=10.0, y=10.0))
    driver.take(HandStep(kind='drag', x=50.0, y=10.0))
    await wait_until(lambda: ('move', 50.0, 10.0) in page.hand.deeds, 'не тянет')
    if is_left:
        await driver.stop()
    else:
        await finish(driver)
    assert page.hand.deeds[-1] == ('up',)


async def test_click_with_held_keys(driver: PageDriver, page: StubPage):
    """Cmd и Shift человека с Mac в профиле Windows это Ctrl и Shift, после щелчка они отпущены."""
    press(driver, 10.0, 10.0, modifiers=('Shift', 'Meta'), is_mac=True)
    await finish(driver)
    assert page.hand.deeds == [
        ('down', 'Shift'), ('down', 'Control'), ('move', 10.0, 10.0), ('click', 10.0, 10.0), ('up', 'Control'), ('up', 'Shift'),
    ]


@pytest.mark.parametrize(('has_window', 'is_pressed'), [(True, False), (False, True)])
async def test_right_button_opens_no_menu_of_chrome(driver: PageDriver, page: StubPage, has_window: bool, is_pressed: bool):
    """В профиле с окном правая кнопка открыла бы меню Chrome поверх чужих окон."""
    driver.has_window = has_window
    press(driver, 10.0, 10.0, button='right')
    await finish(driver)
    assert any(deed[0] == 'click' for deed in page.hand.deeds) is is_pressed


async def test_rest_of_pointer_gives_way_to_click(driver: PageDriver, page: StubPage):
    """Рука ещё едет туда, где постоял указатель, а человек уже нажал в другом месте."""
    page.hand.hung.add('move')
    driver.take(HandStep(kind='rest', x=10.0, y=10.0))
    await wait_until(lambda: page.hand.deeds, 'рука не поехала')
    page.hand.hung.clear()
    press(driver, 500.0, 10.0)
    await finish(driver)
    assert page.hand.deeds[-1] == ('click', 500.0, 10.0)


async def test_letters_are_typed_together(driver: PageDriver, page: StubPage):
    """Буквы, которые пришли, пока рука занята, набираются одним куском, Enter после них."""
    for letter in 'hi €':
        driver.take(HandStep(kind='text', text=letter))
    driver.take(HandStep(kind='key', key='Enter'))
    await finish(driver)
    assert page.hand.deeds == [('type', 'hi €'), ('press', 'Enter')]


@pytest.mark.parametrize(('is_mac_person', 'is_mac_profile', 'modifiers', 'key', 'chord'), [
    (True, False, ('Meta',), 'a', 'Control+a'),
    (False, True, ('Control',), 'a', 'Meta+a'),
    (True, True, ('Meta',), 'a', 'Meta+a'),
    (True, False, ('Meta',), 'ArrowLeft', 'Home'),
    (True, False, ('Shift', 'Alt'), 'ArrowRight', 'Shift+Control+ArrowRight'),
    (False, True, ('Control',), 'Backspace', 'Alt+Backspace'),
    (False, True, (), 'Home', 'Meta+ArrowLeft'),
    (True, False, ('Shift',), 'Tab', 'Shift+Tab'),
])
async def test_chord_of_other_system(
    driver: PageDriver, is_mac_person: bool, is_mac_profile: bool, modifiers: tuple[str, ...], key: str, chord: str,
):
    """Сочетание человека становится сочетанием системы профиля."""
    driver.is_mac = is_mac_profile
    assert driver._generate_chord(HandStep(kind='key', key=key, modifiers=modifiers, is_mac=is_mac_person)) == chord


@pytest.mark.parametrize('key', ['F12', 'MediaPlay', 'a', 'Meta+Tab'])
async def test_other_keys_are_not_pressed(driver: PageDriver, page: StubPage, key: str):
    """Клавиши не из списка до страницы не доходят."""
    driver.take(HandStep(kind='key', key=key))
    await finish(driver)
    assert not page.hand.deeds


async def test_small_turns_become_notches(driver: PageDriver, page: StubPage):
    """Тачпад человека шлёт по три точки, мышь Windows крутит колесо целыми щелчками."""
    for _ in range(66):
        driver.take(HandStep(kind='wheel', x=10.0, y=10.0, dy=3.0))
        await asyncio.sleep(0)
    await finish(driver)
    turns = [deed for deed in page.hand.deeds if deed[0] == 'wheel']
    assert sum(deed[2] for deed in turns) == 200.0
    assert all(deed[2] % 100.0 == 0 for deed in turns)


async def test_list_is_shown_by_window(driver: PageDriver, page: StubPage):
    """Список Chrome рисует вне страницы: его строки уходят в окно, выбор делает страница."""
    lines = [{'text': 'One', 'is_chosen': True, 'is_locked': False}, {'text': 'Two', 'is_chosen': False, 'is_locked': False}]
    page.element = SimpleNamespace(
        content_frame=AsyncMock(return_value=None),
        evaluate=AsyncMock(return_value=lines),
        select_option=AsyncMock(),
    )
    press(driver, 10.0, 10.0)
    await finish(driver)
    assert driver.lines == [ListLine(**line) for line in lines]
    assert not any(deed[0] == 'click' for deed in page.hand.deeds)
    await driver.choose_line(1)
    assert page.element.select_option.await_args.kwargs['index'] == 1
    assert not driver.lines


async def test_page_that_hangs_loses_one_step(driver: PageDriver, page: StubPage):
    """Страница не отвечает на щелчок: шаг брошен, следующий идёт, человек видит, что она молчит."""
    driver.step_limit_s = 0.05
    page.hand.hung.add('click')
    press(driver, 10.0, 10.0)
    await wait_until(lambda: driver.is_silent, 'страница не названа молчащей')
    page.hand.hung.clear()
    driver.take(HandStep(kind='key', key='Enter'))
    await finish(driver)
    assert page.hand.deeds[-1] == ('press', 'Enter')
    assert not driver.is_silent


@pytest.mark.parametrize(('focused', 'is_kept'), [
    (['password', 'current-password pass', 'Kq7-violet'], True),
    (['text', 'one-time-code', 'Kq7-violet'], True),
    (['text', 'otp_code', 'Kq7-violet'], True),
    (['text', 'search q', 'Kq7-violet'], False),
])
async def test_typed_password_stays_secret(
    driver: PageDriver, page: StubPage, logs: list[str], focused: list[str], is_kept: bool,
):
    """Пароль и код человека модель потом не увидит, даже открытые глазом поля, и в журнале их нет."""
    page.frames = [SimpleNamespace(evaluate=AsyncMock(side_effect=lambda script, *_: focused if 'activeElement' in script else True), url='https://shop.example/')]
    driver.take(HandStep(kind='text', text='Kq7-violet'))
    await finish(driver)
    await driver.stop()
    assert ('Kq7-violet' not in driver.reader.book.hide('value: Kq7-violet')) is is_kept
    assert not any('Kq7' in line for line in logs)


async def test_failed_step_hides_its_text(driver: PageDriver, page: StubPage, logs: list[str]):
    """Ошибка шага может нести букву пароля: в журнал идёт только её вид."""
    page.keyboard = SimpleNamespace(type=AsyncMock(side_effect=ValueError('Unknown key: "Kq7-violet"')))
    driver.take(HandStep(kind='text', text='Kq7-violet'))
    await finish(driver)
    assert any('ValueError' in line for line in logs)
    assert not any('Kq7' in line for line in logs)


@pytest.mark.parametrize(('text', 'address'), [
    ('shop.example/cart', 'https://shop.example/cart'),
    ('http://shop.example', 'http://shop.example'),
    ('localhost:8080/a', 'https://localhost:8080/a'),
    ('round steel watch', 'https://www.google.com/search?q=round+steel+watch'),
    ('price 9.99', 'https://www.google.com/search?q=price+9.99'),
    ('watch', 'https://www.google.com/search?q=watch'),
    ('chrome://settings', None),
    ('file:///etc/passwd', None),
    ('javascript:alert(1)', None),
    ('  ', None),
])
def test_words_of_address_bar(text: str, address: str | None):
    """Строка адреса: сайт, поиск или отказ."""
    assert PageDriver.generate_address(text) == address


class Stand:
    """Открытый профиль, в нём может работать ИИ."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, has_agent: bool):
        self.profile = Profile(name='Shop DE 1')
        self.page = StubPage()
        self.page.is_closed = lambda: False
        self.page.evaluate = AsyncMock(return_value='visible')
        self.reader = StubReader(self.page)
        self.agent = SimpleNamespace(
            run=SimpleNamespace(profile_id=self.profile.profile_id, status=RunStatus.RUNNING),
            reader=self.reader,
            actions=SimpleNamespace(is_page_taken=False),
            driven_s=0.0,
            give_page=AsyncMock(side_effect=self._give),
            take_page=Mock(side_effect=self._take),
        )
        session = SimpleNamespace(
            profile=self.profile,
            context=SimpleNamespace(pages=[self.page]),
            last_page=self.page,
            plan=SimpleNamespace(headless=True, display_language=None, languages=[]),
            display=None,
        )
        self.reader.context = session.context
        self.manager = SimpleNamespace(get_session=lambda profile_id: session, warm_up_stop_by_id={})
        self.handovers = HandoverBook()
        self.drivers = PageDrivers(
            manager=self.manager,
            handovers=self.handovers,
            agent_by_run_id={'r': self.agent} if has_agent else {},
        )
        monkeypatch.setattr('antidetect.ai.page_drivers.attach_humanize', Mock())
        monkeypatch.setattr('antidetect.ai.page_drivers.PageReader', lambda **_: self.reader)
        self.reader.attach = Mock()

    async def _give(self):
        """ИИ отпустил страницу."""
        self.agent.actions.is_page_taken = True

    def _take(self, text: str):
        """ИИ пошёл дальше."""
        self.agent.actions.is_page_taken = False

    async def take(self, holder: str = 'tab') -> PageDriver:
        """Человек садится за руль."""
        return await self.drivers.take(profile_id=self.profile.profile_id, holder=holder)


async def test_ai_waits_after_window_is_gone(monkeypatch: pytest.MonkeyPatch):
    """Закрытая вкладка приложения не отдаёт страницу ИИ: он ждёт, пока её вернут словами. В прогон идёт время за рулём."""
    stand = Stand(monkeypatch, has_agent=True)
    driver = await stand.take()
    stand.agent.give_page.assert_awaited_once()
    driver.started_at -= 15.0
    await stand.drivers.leave(stand.profile.profile_id)
    assert round(stand.agent.driven_s) == 15
    assert stand.drivers.is_given_to_person(stand.profile.profile_id)
    stand.agent.take_page.assert_not_called()
    await stand.drivers.give_back(stand.profile.profile_id, 'I have logged in')
    stand.agent.take_page.assert_called_once_with('I have logged in')
    assert not stand.drivers.is_given_to_person(stand.profile.profile_id)


@pytest.mark.parametrize(('field_name', 'is_given'), [('', False), ('heard_at', True), ('used_at', True)])
async def test_one_person_drives(monkeypatch: pytest.MonkeyPatch, field_name: str, is_given: bool):
    """Второе окно получает страницу, только когда первое пропало или давно ничего не делает."""
    stand = Stand(monkeypatch, has_agent=True)
    first = await stand.take()
    if field_name:
        setattr(first, field_name, -1000.0)
    if not is_given:
        with pytest.raises(PageNotGivenError, match='Another window'):
            await stand.take(holder='other')
        assert stand.drivers.find_driver(stand.profile.profile_id) is first
    else:
        second = await stand.take(holder='other')
        assert stand.drivers.find_driver(stand.profile.profile_id) is second
        assert first.worker.cancelled() or first.worker.done()
    await stand.drivers.leave(stand.profile.profile_id)


async def test_silent_window_loses_page(monkeypatch: pytest.MonkeyPatch):
    """Окно замолчало, связь пропала: руль отпущен, даже если экран больше никто не смотрит, ИИ ждёт слов человека."""
    stand = Stand(monkeypatch, has_agent=True)
    stand.drivers.watch_interval_s = 0.01
    driver = await stand.take()
    driver.heard_at -= 60.0
    profile_id = stand.profile.profile_id
    await wait_until(lambda: not stand.drivers.find_driver(profile_id), 'руль не отпущен')
    assert stand.agent.actions.is_page_taken
    assert not stand.agent.take_page.called


async def test_programs_wait_for_person(monkeypatch: pytest.MonkeyPatch):
    """В профиле без задачи программы MCP не трогают страницу, пока за рулём человек."""
    stand = Stand(monkeypatch, has_agent=False)
    await stand.take()
    assert stand.profile.profile_id in stand.handovers.handover_by_profile
    await stand.drivers.leave(stand.profile.profile_id)
    assert not stand.handovers.handover_by_profile


async def test_request_of_program_stays_open(monkeypatch: pytest.MonkeyPatch):
    """Программа попросила человека о капче: руль не снимает её просьбу, на неё отвечает «Done, go on»."""
    stand = Stand(monkeypatch, has_agent=False)
    stand.handovers.ask(profile_id=stand.profile.profile_id, profile_name='Shop DE 1', text='Solve the captcha')
    await stand.take()
    await stand.drivers.leave(stand.profile.profile_id)
    assert stand.handovers.handover_by_profile[stand.profile.profile_id].text == 'Solve the captcha'


async def test_warm_up_keeps_its_page(monkeypatch: pytest.MonkeyPatch):
    """Прогрев водит мышь сам, двух рук на одной странице не бывает."""
    stand = Stand(monkeypatch, has_agent=False)
    stand.manager.warm_up_stop_by_id[stand.profile.profile_id] = AsyncMock()
    with pytest.raises(PageNotGivenError, match='warms up'):
        await stand.take()


async def test_task_that_ends_meanwhile(monkeypatch: pytest.MonkeyPatch):
    """Прогон кончился, пока человек ждал его шага: за руль никто не сел."""
    stand = Stand(monkeypatch, has_agent=True)

    async def end():
        stand.agent.run.status = RunStatus.DONE

    stand.agent.give_page = AsyncMock(side_effect=end)
    with pytest.raises(PageNotGivenError, match='not free'):
        await stand.take()
    assert stand.drivers.find_driver(stand.profile.profile_id) is None


def test_near_places():
    """Пять точек для руки одно место."""
    assert PageDriver._is_near(Point(1.0, 1.0), Point(4.0, 5.0), distance_px=5.0)
    assert not PageDriver._is_near(Point(1.0, 1.0), Point(7.0, 1.0), distance_px=5.0)
