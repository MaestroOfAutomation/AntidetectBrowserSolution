"""Страница открытого профиля для программы снаружи: номера, короткие ответы, шаги и отказы, без браузера."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from patchright.async_api import Error as PlaywrightError

from antidetect.ai.actions import ActionError
from antidetect.ai.api_structures import DoneSteps, PageStep
from antidetect.ai.constants import OWN_WINDOW_TEXT, SAME_LINES_TEXT
from antidetect.ai.page_desk import PageDesk, StableReader, StepRunner
from antidetect.ai.page_reader import PageReader
from antidetect.ai.service import AiService
from antidetect.ai.structures import PageElement, PageView
from antidetect.ai.value_book import ValueBook
from antidetect.gui.api import LocalApi
from antidetect.manager import ProfileManager
from antidetect.warm_up.service import WarmUpService

SHOP = 'https://shop.example/order'
APP_PORT = 8188


def make_element(number: int | None, name: str, role: str = 'button', ref: str = '', value: str = '', url: str = '') -> PageElement:
    """Элемент страницы, у текста номера нет."""
    return PageElement(number, ref or f'e{number}', role, name, value, '', (), (), (10.0, 10.0, 90.0, 20.0), url=url)


class FakeReader:
    """Чтение вкладки: страницы идут по очереди, последняя остаётся."""

    def __init__(self, *states: list[PageElement], url: str = SHOP):
        self.states: list[list[PageElement]] = list(states)
        self.page: SimpleNamespace = SimpleNamespace(url=url, close=AsyncMock())
        self.pages: list[SimpleNamespace] = [self.page]
        self.book: ValueBook = ValueBook({})
        self.dialog: object = None
        self.mouse: AsyncMock = AsyncMock()
        self.watch: SimpleNamespace = SimpleNamespace(wait_answer=AsyncMock())
        self.attach: Mock = Mock()
        self.detach: Mock = Mock()
        self.describe_field = PageReader.describe_field

    async def get_page(self) -> SimpleNamespace:
        """Вкладка, с которой работают."""
        return self.page

    def list_pages(self) -> list[SimpleNamespace]:
        """Все вкладки."""
        return self.pages

    def take(self, page: SimpleNamespace):
        """Переходит в другую вкладку."""
        self.page = page

    async def settle(self) -> list[PageElement]:
        """Элементы страницы, как она стоит сейчас."""
        return self.states[0]

    async def read(self) -> tuple[PageView, None]:
        """Страница с её строками, следующее чтение увидит следующую."""
        elements = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        lines = [
            f'[{element.number}] {element.title}' if element.number else f'text "{element.name}"'
            for element in elements
        ]
        text = '\n'.join((f'Address: {self.page.url}', 'ON THE SCREEN:', *lines))

        return PageView(url=self.page.url, text=text, elements=elements), None


def make_desk(reader: FakeReader, outcomes: list[str | Exception] | None = None) -> PageDesk:
    """Рабочее место с подставной вкладкой, шаги отвечают по списку."""
    context = SimpleNamespace(pages=reader.pages, new_page=AsyncMock(return_value=SimpleNamespace(url='about:blank')))
    desk = PageDesk(session=SimpleNamespace(context=context), app_port=APP_PORT)
    desk.reader = reader
    desk.runner = StepRunner(reader=reader, app_port=APP_PORT)
    desk.runner.run = AsyncMock(side_effect=outcomes or (lambda **_: 'ok'))
    desk.runner.find_change = AsyncMock(return_value=None)
    desk.max_search_s = 0.0

    return desk


def make_steps(*steps: dict) -> list[PageStep]:
    """Шаги из тела запроса."""
    return [PageStep.model_validate(step) for step in steps]


async def test_number_stays_with_its_element(monkeypatch: pytest.MonkeyPatch):
    """На странице появилось сообщение: кнопка под ним не меняет номер, иначе агенту пришлось бы слать страницу заново."""
    send, note, more = (make_element(None, name, ref=ref) for name, ref in (('Send', 'e5'), ('Sent', 'e9'), ('More', 'e6')))
    states = [
        [send._replace(number=1), more._replace(number=2)],
        [note._replace(number=1), send._replace(number=2), more._replace(number=3)],
        [more._replace(number=1)],
    ]
    monkeypatch.setattr(PageReader, 'settle', AsyncMock(side_effect=states))
    page = SimpleNamespace(url=SHOP)
    reader = StableReader(context=None, page=page, book=ValueBook({}))
    numbers = [{element.name: element.number for element in await reader.settle()} for _ in range(2)]
    assert numbers == [{'Send': 1, 'More': 2}, {'Sent': 3, 'Send': 1, 'More': 2}]
    page.url = 'https://shop.example/thanks'
    assert [element.number for element in await reader.settle()] == [1]


async def test_answer_has_only_news():
    """Та же страница приходит одними новыми строками, без просьбы об этом — целиком."""
    lines = [make_element(number, f'Lamp {number}') for number in range(1, 20)]
    filled = [lines[0]._replace(name='Lamp 1, in the cart'), *lines[1:-1], make_element(None, 'Added')]
    desk = make_desk(FakeReader(lines, filled, filled, filled))
    first = await desk.read(changes_only=True)
    assert not first.is_changes_only
    assert '[19] button "Lamp 19"' in first.text
    second = await desk.read(changes_only=True)
    assert second.is_changes_only
    assert second.text.splitlines()[2:] == [
        '[1] button "Lamp 1, in the cart"',
        'text "Added"',
        'gone: [19] button "Lamp 19"',
    ]
    assert SAME_LINES_TEXT in (await desk.read(changes_only=True)).text
    assert '[18] button "Lamp 18"' in (await desk.read(changes_only=False)).text


async def test_steps_go_by_name_and_number():
    """Шаг называет элемент номером, как в строке, или словами."""
    desk = make_desk(FakeReader([make_element(4, 'Name', role='textbox'), make_element(5, 'Send order')]))
    await desk.read(changes_only=False)
    done = await desk.do_steps(
        steps=make_steps({'do': 'type', 'on': '[4]', 'text': 'Ann'}, {'do': 'click', 'on': 'send  order'}),
        changes_only=False,
    )
    actions = [call.kwargs['action'] for call in desk.runner.run.await_args_list]
    assert [(action.do.value, action.on, action.text) for action in actions] == [('type', 4, 'Ann'), ('click', 5, '')]
    assert [step.is_done for step in done.steps] == [True, True]
    # Набранный текст может быть паролем, в ответе его нет.
    assert 'Ann' not in done.steps[0].step


@pytest.mark.parametrize(('names', 'words', 'answer'), [
    (['Buy', 'Buy now'], 'buy', 1),
    (['Buy now', 'Back'], 'Buy', 1),
    (['Buy', 'Buy'], 'Buy', '2 of "Buy", name the number: [1], [2]'),
    (['Back'], 'Buy', 'nothing with the name "Buy"'),
])
async def test_name_has_to_be_clear(names: list[str], words: str, answer: int | str):
    """Полное имя важнее части. Два одинаковых или ни одного — отказ, а не случайный щелчок."""
    desk = make_desk(FakeReader([make_element(number, name) for number, name in enumerate(names, 1)]))
    done = await desk.do_steps(steps=make_steps({'do': 'click', 'on': words}), changes_only=False)
    if isinstance(answer, int):
        assert desk.runner.run.await_args.kwargs['action'].on == answer
    else:
        assert answer in done.steps[0].outcome
        assert not desk.runner.run.await_count


@pytest.mark.parametrize(('do', 'words', 'number'), [
    ('click', 'Login', 3),
    ('type', 'username', 2),
    ('type', 'login', None),
])
async def test_right_kind_is_taken(do: str, words: str, number: int | None):
    """Нажимают кнопку, а не заголовок с теми же словами. Вводят в поле без имени рядом с подписью, а не в подпись."""
    elements = [
        make_element(1, 'username:', role='cell'),
        make_element(2, '', role='textbox')._replace(nearby='username:'),
        make_element(3, 'login'),
        make_element(4, 'Login', role='heading'),
    ]
    desk = make_desk(FakeReader(elements))
    done = await desk.do_steps(steps=make_steps({'do': do, 'on': words, 'text': 'ann'}), changes_only=False)
    assert done.steps[0].is_done is (number is not None)
    if number:
        assert desk.runner.run.await_args.kwargs['action'].on == number


@pytest.mark.parametrize('on', [1, 'Search'])
@pytest.mark.parametrize(('do', 'new_ref', 'run_count'), [('type', 'e9', 2), ('type', 'e1', 1), ('click', 'e9', 1)])
async def test_field_drawn_again_gets_text(on: int | str, do: str, new_ref: str, run_count: int):
    """Сайт подменил поле в миг щелчка: текст идёт в новое. Щелчок второй раз не делают, он мог сработать."""
    field = make_element(1, 'Search', role='searchbox')
    redrawn = [make_element(7, 'Search', role='combobox', ref=new_ref)]
    desk = make_desk(FakeReader([field]))
    await desk.read(changes_only=False)

    async def run(action: object, view: PageView) -> str:
        if view.elements != redrawn:
            desk.reader.states = [redrawn]
            raise ActionError('the page has drawn it again')

        return 'ok'

    desk.runner.run = AsyncMock(side_effect=run)
    done = await desk.do_steps(steps=make_steps({'do': do, 'on': on, 'text': 'lamp'}), changes_only=False)
    assert desk.runner.run.await_count == run_count
    assert done.steps[0].is_done is (run_count == 2)
    assert done.steps[0].is_done or 'drawn it again' in done.steps[0].outcome


async def test_steps_stop_at_first_failure():
    """После неудачного шага остальные не идут, ответ говорит сколько их и почему."""
    desk = make_desk(FakeReader([make_element(1, 'Buy')]), outcomes=['ok', ActionError('a banner covers it')])
    done = await desk.do_steps(
        steps=make_steps(*({'do': 'click', 'on': 1} for _ in range(4))),
        changes_only=False,
    )
    assert [step.outcome for step in done.steps] == ['ok', 'did not work: a banner covers it']
    assert done.left_out == '2 steps did not run: the one before did not work'


@pytest.mark.parametrize(('last_step', 'change', 'reason'), [
    ({'do': 'click', 'on': 1}, 'the page has changed', 'the page has changed'),
    ({'do': 'open', 'text': SHOP}, None, 'its numbers are new'),
])
async def test_number_of_old_page_is_refused(last_step: dict, change: str | None, reason: str):
    """Страница сменилась посреди шагов: номер с прежней не нажимает чужую кнопку."""
    desk = make_desk(FakeReader([make_element(1, 'Buy')]))
    desk.runner.find_change.return_value = change
    done = await desk.do_steps(steps=make_steps(last_step, {'do': 'click', 'on': 1}), changes_only=False)
    assert len(done.steps) == 1
    assert reason in done.left_out


async def test_window_of_page_comes_first():
    """Сайт спросил confirm(): следующий щелчок ждёт ответа, а сам ответ проходит."""
    reader = FakeReader([make_element(1, 'Buy')])
    reader.dialog = object()
    reader.describe_window = lambda: 'Really?'
    desk = make_desk(reader)
    steps = make_steps({'do': 'click', 'on': 1}, {'do': 'click', 'on': 'Buy'})
    assert 'the browser shows a window: Really?' in (await desk.do_steps(steps=steps, changes_only=False)).left_out
    steps = make_steps({'do': 'click', 'on': 1}, {'do': 'dialog', 'text': 'accept'})
    assert (await desk.do_steps(steps=steps, changes_only=False)).left_out is None


@pytest.mark.parametrize(('url', 'is_own'), [
    ('http://127.0.0.1:8188/', True),
    ('http://localhost:8188/api/profiles', True),
    ('http://[::1]:8188/', True),
    ('http://localhost:3000/', False),
    ('https://shop.example:8188/', False),
    ('http://[', False),
])
async def test_window_of_app_is_closed(url: str, is_own: bool):
    """Окно приложения показывает пароли прокси и ключи: агент не читает его и не нажимает в нём."""
    desk = make_desk(FakeReader([make_element(1, 'Settings')], url=url))
    assert desk.runner.is_own_window(url) is is_own
    page = await desk.read(changes_only=False)
    assert (page.text == OWN_WINDOW_TEXT) is is_own
    done = await desk.do_steps(steps=make_steps({'do': 'click', 'on': 1}), changes_only=False)
    assert done.steps[0].is_done is not is_own
    text = await desk.read_text(words='', has_links=False, offset=0, limit=100)
    assert ('Settings' in text.text) is not is_own


@pytest.mark.parametrize(('address', 'reason'), [
    ('http://localhost:8188/', OWN_WINDOW_TEXT),
    ('javascript:alert(1)', 'not open to tasks'),
    ('file:///etc/passwd', 'not open to tasks'),
    ('chrome://settings', 'not open to tasks'),
])
async def test_only_sites_open(address: str, reason: str):
    """Шаг open открывает сайты, а не код, файлы компьютера и окно приложения."""
    desk = make_desk(FakeReader([]))
    desk.runner = StepRunner(reader=desk.reader, app_port=APP_PORT)
    done = await desk.do_steps(steps=make_steps({'do': 'open', 'text': address}), changes_only=False)
    assert reason in done.steps[0].outcome


async def test_last_tab_stays():
    """Закрыть последнюю вкладку значит закрыть браузер, это другая команда."""
    desk = make_desk(FakeReader([]))
    done = await desk.do_steps(steps=make_steps({'do': 'close_tab'}), changes_only=False)
    assert 'stop the profile' in done.steps[0].outcome
    assert not desk.reader.page.close.await_count


@pytest.mark.parametrize(('options', 'text', 'next_offset'), [
    ({}, '# Lamps\nDesk lamp\n$24.90\nSofa\n$300\nTable\n$90', None),
    ({'has_links': True, 'limit': 26}, '# Lamps\nDesk lamp </item/3', 26),
    ({'words': 'desk'}, '# Lamps\nDesk lamp\n$24.90\nSofa', None),
    ({'words': 'chair'}, '', None),
])
async def test_text_of_page(options: dict, text: str, next_offset: int | None):
    """Данные идут простыми строками: по просьбе с адресами, только места со словами или по частям."""
    names = ['Lamps', 'Desk lamp', '$24.90', 'Sofa', '$300', 'Table', '$90']
    elements = [make_element(None, name, role='text') for name in names]
    elements[0] = elements[0]._replace(role='heading')
    elements[1] = elements[1]._replace(role='link', url='/item/3')
    desk = make_desk(FakeReader(elements))
    part = await desk.read_text(**{'words': '', 'has_links': False, 'offset': 0, 'limit': 1000} | options)
    assert (part.text, part.next_offset) == (text, next_offset)


@pytest.fixture
def client(tmp_path) -> TestClient:
    """API приложения с профилем shop-1, браузеров нет."""
    manager = ProfileManager(tmp_path)
    app = FastAPI()
    LocalApi(manager=manager, ai=AiService(manager), warm_up=WarmUpService(manager)).register(app=app, token=None)
    client = TestClient(app, base_url='http://127.0.0.1:8188')
    client.post('/api/profiles', json={'name': 'shop-1'})
    client.manager = manager

    return client


@pytest.mark.parametrize(('path', 'method'), [
    ('', 'GET'),
    ('/steps', 'POST'),
    ('/text', 'GET'),
    ('/picture', 'GET'),
])
def test_closed_profile_has_no_page(client: TestClient, path: str, method: str):
    """У закрытого профиля страницы нет, у неизвестного нет ничего."""
    body = {'steps': [{'do': 'back'}]} if method == 'POST' else None
    answer = client.request(method, f'/api/profiles/shop-1/page{path}', json=body)
    assert (answer.status_code, answer.json()['code']) == (409, 'profile_not_running')
    answer = client.request(method, f'/api/profiles/none/page{path}', json=body)
    assert (answer.status_code, answer.json()['code']) == (404, 'profile_not_found')


@pytest.mark.parametrize(('owner', 'method'), [(AiService, 'has_run'), (WarmUpService, 'is_busy')])
def test_working_profile_is_left_alone(client: TestClient, monkeypatch: pytest.MonkeyPatch, owner: type, method: str):
    """Пока в профиле работает задача или прогрев, чужие шаги туда не идут."""
    monkeypatch.setattr(owner, method, lambda *_: True)
    answer = client.get('/api/profiles/shop-1/page')
    assert (answer.status_code, answer.json()['code']) == (409, 'profile_busy')


@pytest.mark.parametrize('steps', [
    [],
    [{'do': 'fly'}],
    [{'do': 'click', 'selector': '#buy'}],
    [{'do': 'back'}] * 21,
])
def test_wrong_steps_are_refused(client: TestClient, steps: list[dict]):
    """Неизвестный шаг, лишнее поле, пустой или слишком длинный список — ошибка запроса."""
    answer = client.post('/api/profiles/shop-1/page/steps', json={'steps': steps})
    assert (answer.status_code, answer.json()['code']) == (422, 'invalid_request')


@pytest.mark.parametrize(('is_closed', 'code'), [(True, 'profile_not_running'), (False, 'launch_failed')])
def test_browser_dies_in_middle(client: TestClient, monkeypatch: pytest.MonkeyPatch, is_closed: bool, code: str):
    """Человек закрыл браузер посреди шагов: ответ говорит об этом, а не о драйвере."""
    profile = client.manager.store.get_profile('shop-1')
    session = SimpleNamespace(
        profile=profile,
        context=Mock(),
        closed=SimpleNamespace(is_set=lambda: is_closed),
    )
    monkeypatch.setattr(client.manager, 'get_session', lambda _: session)
    monkeypatch.setattr(PageDesk, 'do_steps', AsyncMock(side_effect=PlaywrightError('Target closed')))
    answer = client.post('/api/profiles/shop-1/page/steps', json={'steps': [{'do': 'back'}]})
    assert answer.json()['code'] == code


def test_steps_reach_page(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    """Одно рабочее место на один открытый браузер: номера живут между запросами."""
    profile = client.manager.store.get_profile('shop-1')
    monkeypatch.setattr(client.manager, 'get_session', lambda _: session)
    session = SimpleNamespace(profile=profile, context=Mock())
    desks: list[PageDesk] = []

    async def do_steps(desk: PageDesk, steps: list[PageStep], changes_only: bool) -> DoneSteps:
        desks.append(desk)
        page = {'url': SHOP, 'text': f'{len(steps)} {changes_only}', 'is_changes_only': False}

        return DoneSteps.model_validate({'steps': [], 'left_out': None, 'page': page})

    monkeypatch.setattr(PageDesk, 'do_steps', do_steps)
    body = {'steps': [{'do': 'back'}, {'do': 'wait', 'text': 2}], 'changes_only': True}
    for _ in range(2):
        answer = client.post('/api/profiles/shop-1/page/steps', json=body)
        assert answer.json()['page']['text'] == '2 True'
    session = SimpleNamespace(profile=profile, context=Mock())
    client.post('/api/profiles/shop-1/page/steps', json=body)
    assert desks[0] is desks[1] is not desks[2]
