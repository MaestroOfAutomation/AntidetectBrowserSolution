"""Страница открытого профиля для программы снаружи: номера, короткие ответы, шаги и отказы, без браузера."""
import asyncio
from collections.abc import Callable
from pathlib import Path
from time import monotonic
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from patchright.async_api import (
    Error as PlaywrightError,
    TimeoutError as PlaywrightTimeoutError,
)

from antidetect.agents.constants import AGENT_FOLDER_HEADER
from antidetect.ai.actions import ActionError, ActionRunner
from antidetect.ai.api_structures import DoneSteps, PageDetail, PageStep
from antidetect.ai.constants import (
    MORE_LINES_TEXT,
    NETWORK_WINDOW_TEXT,
    OWN_WINDOW_TEXT,
    SAME_LINES_TEXT,
)
from antidetect.ai.handover import HandedOverError, Handover, HandoverBook
from antidetect.ai.page_desk import PageDesk, StableReader, StepRunner
from antidetect.ai.page_digest import PageDigest
from antidetect.ai.page_reader import PageReader
from antidetect.ai.service import AiService
from antidetect.ai.site_files import SiteFiles, StepError
from antidetect.ai.structures import AgentAction, PageElement, PageView
from antidetect.ai.value_book import ValueBook
from antidetect.gui.api import LocalApi
from antidetect.manager import ProfileManager
from antidetect.structures import Profile
from antidetect.warm_up.service import WarmUpService

SHOP = 'https://shop.example/order'
APP_PORT = 8188
STORE = SimpleNamespace(
    agent_files_path=Path('/nowhere/files'),
    settings=SimpleNamespace(agent_folders=[], agents_open_network=False),
    determine_profile_path=lambda profile: Path('/nowhere/profiles') / profile.profile_id,
)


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
        self.wait_site: AsyncMock = AsyncMock()
        self.is_site_silent: bool = False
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


def make_desk(reader: FakeReader, outcomes: list[str | Exception] | None = None, is_headless: bool = False) -> PageDesk:
    """Рабочее место с подставной вкладкой, шаги отвечают по списку."""
    new_page = SimpleNamespace(url='about:blank', close=AsyncMock())
    session = SimpleNamespace(
        context=SimpleNamespace(pages=reader.pages, new_page=AsyncMock(return_value=new_page), on=Mock()),
        downloads=SimpleNamespace(listen=AsyncMock(), leave=Mock()),
        profile=SimpleNamespace(profile_id='p1', name='shop-1'),
        plan=SimpleNamespace(headless=is_headless),
        display=None,
    )
    desk = PageDesk(session=session, app_port=APP_PORT, store=STORE, handovers=HandoverBook())
    desk.reader = reader
    desk.runner = StepRunner(reader=reader, app_port=APP_PORT, files=desk.files)
    desk.runner.run = AsyncMock(side_effect=outcomes or (lambda **_: 'ok'))
    desk.runner.find_change = AsyncMock(return_value=None)
    desk.max_search_s = 0.0
    desk.max_answer_s = 0.0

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
    first = await desk.read(PageDetail.CHANGES)
    assert not first.is_changes_only
    assert '[19] button "Lamp 19"' in first.text
    second = await desk.read(PageDetail.CHANGES)
    assert second.is_changes_only
    assert second.text.splitlines()[2:] == [
        '[1] button "Lamp 1, in the cart"',
        'text "Added"',
        'gone: [19] button "Lamp 19"',
    ]
    assert SAME_LINES_TEXT in (await desk.read(PageDetail.CHANGES)).text
    assert '[18] button "Lamp 18"' in (await desk.read(PageDetail.WHOLE)).text


async def test_steps_go_by_name_and_number():
    """Шаг называет элемент номером, как в строке, или словами."""
    desk = make_desk(FakeReader([make_element(4, 'Name', role='textbox'), make_element(5, 'Send order')]))
    await desk.read(PageDetail.WHOLE)
    done = await desk.do_steps(
        steps=make_steps({'do': 'type', 'on': '[4]', 'text': 'Ann'}, {'do': 'click', 'on': 'send  order'}),
        detail=PageDetail.WHOLE,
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
    done = await desk.do_steps(steps=make_steps({'do': 'click', 'on': words}), detail=PageDetail.WHOLE)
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
    done = await desk.do_steps(steps=make_steps({'do': do, 'on': words, 'text': 'ann'}), detail=PageDetail.WHOLE)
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
    await desk.read(PageDetail.WHOLE)

    async def run(action: object, view: PageView) -> str:
        if view.elements != redrawn:
            desk.reader.states = [redrawn]
            raise ActionError('the page has drawn it again')

        return 'ok'

    desk.runner.run = AsyncMock(side_effect=run)
    done = await desk.do_steps(steps=make_steps({'do': do, 'on': on, 'text': 'lamp'}), detail=PageDetail.WHOLE)
    assert desk.runner.run.await_count == run_count
    assert done.steps[0].is_done is (run_count == 2)
    assert done.steps[0].is_done or 'drawn it again' in done.steps[0].outcome


async def test_steps_stop_at_first_failure():
    """После неудачного шага остальные не идут, ответ говорит сколько их и почему."""
    desk = make_desk(FakeReader([make_element(1, 'Buy')]), outcomes=['ok', ActionError('a banner covers it')])
    done = await desk.do_steps(
        steps=make_steps(*({'do': 'click', 'on': 1} for _ in range(4))),
        detail=PageDetail.WHOLE,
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
    done = await desk.do_steps(steps=make_steps(last_step, {'do': 'click', 'on': 1}), detail=PageDetail.WHOLE)
    assert len(done.steps) == 1
    assert reason in done.left_out


async def test_window_of_page_comes_first():
    """Сайт спросил confirm(): следующий щелчок ждёт ответа, а сам ответ проходит."""
    reader = FakeReader([make_element(1, 'Buy')])
    reader.dialog = object()
    reader.describe_window = lambda: 'Really?'
    desk = make_desk(reader)
    steps = make_steps({'do': 'click', 'on': 1}, {'do': 'click', 'on': 'Buy'})
    assert 'the browser shows a window: Really?' in (await desk.do_steps(steps=steps, detail=PageDetail.WHOLE)).left_out
    steps = make_steps({'do': 'click', 'on': 1}, {'do': 'dialog', 'text': 'accept'})
    assert (await desk.do_steps(steps=steps, detail=PageDetail.WHOLE)).left_out is None


@pytest.mark.parametrize(('url', 'closed_text'), [
    ('http://127.0.0.1:8188/', OWN_WINDOW_TEXT),
    ('http://localhost:8188/api/profiles', OWN_WINDOW_TEXT),
    ('http://[::1]:8188/', OWN_WINDOW_TEXT),
    ('http://192.168.1.1/admin', NETWORK_WINDOW_TEXT),
    ('http://nas.local/', NETWORK_WINDOW_TEXT),
    ('http://router/', NETWORK_WINDOW_TEXT),
    ('http://127.1:8188/', NETWORK_WINDOW_TEXT),
    ('http://localhost:3000/', None),
    ('http://127.0.0.1:5173/', None),
    ('http://shop.localhost:3000/', None),
    ('https://shop.example:8188/', None),
    ('about:blank', None),
])
async def test_closed_addresses(url: str, closed_text: str | None):
    """Окно приложения и сеть человека закрыты для чтения и шагов, даже если туда привела ссылка. Сайт в разработке открыт."""
    desk = make_desk(FakeReader([make_element(1, 'Reboot')], url=url))
    assert desk.runner.find_closed_text(url) == closed_text
    page = await desk.read(PageDetail.WHOLE)
    assert ('Reboot' in page.text) is (closed_text is None)
    done = await desk.do_steps(steps=make_steps({'do': 'click', 'on': 1}), detail=PageDetail.WHOLE)
    assert done.steps[0].is_done is (closed_text is None)
    assert done.steps[0].refusal == ('address_closed' if closed_text else None)
    text = await desk.read_text(words='', has_links=False, offset=0, limit=100)
    assert ('Reboot' in text.text) is (closed_text is None)


async def test_person_opens_network(monkeypatch: pytest.MonkeyPatch):
    """Человек разрешил свою сеть в настройках: роутер открывается, окно приложения всё равно нет."""
    monkeypatch.setattr(STORE.settings, 'agents_open_network', True)
    runner = make_desk(FakeReader([])).runner
    assert runner.is_open_address('http://192.168.1.1/')
    assert not runner.is_open_address('http://127.0.0.1:8188/')


@pytest.mark.parametrize(('address', 'reason'), [
    ('http://localhost:8188/', OWN_WINDOW_TEXT),
    ('javascript:alert(1)', 'not open to tasks'),
    ('file:///etc/passwd', 'not open to tasks'),
    ('chrome://settings', 'not open to tasks'),
    ('http://192.168.1.1/', NETWORK_WINDOW_TEXT),
])
@pytest.mark.parametrize('do', ['open', 'new_tab'])
async def test_only_sites_open(address: str, reason: str, do: str):
    """Шаг открывает сайты, а не код, файлы компьютера и окно приложения. Пустая вкладка после отказа не остаётся."""
    desk = make_desk(FakeReader([]))
    desk.runner = StepRunner(reader=desk.reader, app_port=APP_PORT, files=desk.files)
    old_page = desk.reader.page
    done = await desk.do_steps(steps=make_steps({'do': do, 'text': address}), detail=PageDetail.WHOLE)
    assert reason in done.steps[0].outcome
    assert desk.reader.page is old_page


async def test_last_tab_stays():
    """Закрыть последнюю вкладку значит закрыть браузер, это другая команда."""
    desk = make_desk(FakeReader([]))
    done = await desk.do_steps(steps=make_steps({'do': 'close_tab'}), detail=PageDetail.WHOLE)
    assert 'stop the profile' in done.steps[0].outcome
    assert not desk.reader.page.close.await_count


@pytest.mark.parametrize(('options', 'text', 'next_offset'), [
    ({}, '# Lamps\nDesk lamp\n$24.90\nSofa\n$300\nTable\n$90', None),
    ({'has_links': True, 'limit': 26}, '# Lamps\nDesk lamp </item/3', 26),
    ({'words': 'desk'}, '# Lamps\nDesk lamp\n$24.90', None),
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


async def test_cut_emoji_leaves_api():
    """Сайт обрезал текст посреди эмодзи: страница приходит, а не ошибка 500."""
    desk = make_desk(FakeReader([make_element(1, 'Sale \ud83d')]))
    assert 'Sale ?' in (await desk.read(PageDetail.WHOLE)).model_dump_json()
    assert 'Sale ?' in (await desk.read_text(words='', has_links=False, offset=0, limit=100)).model_dump_json()


def make_digest(*rows: tuple[str, str, float, float], title: str = 'ON THE SCREEN:') -> PageDigest:
    """Короткая страница из элементов: вид, слова, место слева и сверху."""
    elements = [
        PageElement(number, f'e{number}', role, name, '', '', (), (), (x, y, 90.0, 20.0), '')
        for number, (role, name, x, y) in enumerate(rows, start=1)
    ]
    lines = [f'Address: {SHOP}', title, *(f'[{element.number}] {element.role} "{element.name}"' for element in elements)]

    return PageDigest(PageView(url=SHOP, text='\n'.join(lines), elements=elements))


def test_table_is_short():
    """Строка таблицы — одна строка ответа без номеров, в календаре номера остаются: без них день не нажать."""
    table = [('cell', 'Chair', 0.0, 40.0), ('cell', '$23', 100.0, 40.0), ('cell', 'Sofa', 0.0, 80.0), ('gridcell', '12', 0.0, 120.0), ('gridcell', '13', 100.0, 120.0)]
    assert make_digest(*table).lines[2:] == ['row: Chair | $23', 'row: Sofa', 'row: [4] 12 | [5] 13']


def test_far_places_are_short():
    """Из длинного места ниже экрана остаются заголовки, поля и кнопки, каждая один раз, и слова о том, что там ещё есть."""
    rows = [('button', 'Buy', 0.0, 900.0), *(('link', f'Lamp {number}', 0.0, 900.0) for number in range(30)), ('button', 'Buy', 0.0, 990.0)]
    digest = make_digest(*rows, title='BELOW THE SCREEN, first lines of 32:')
    assert digest.lines[1:] == ['BELOW THE SCREEN, 32 lines:', '[1] button "Buy"', MORE_LINES_TEXT]


def test_changes_name_what_is_gone():
    """В ответе с новыми строками есть и то, что пропало. Когда изменилось почти всё, приходит вся страница."""
    rows = [('button', f'Item {number}', 0.0, 40.0 * number) for number in range(8)]
    old_text = make_digest(*rows, ('text', 'Saving', 0.0, 400.0)).text
    changes = make_digest(*rows, ('text', 'Saved', 0.0, 400.0)).find_changes(old_text)
    assert changes.splitlines()[2:] == ['[9] text "Saved"']
    assert make_digest(*rows).find_changes(old_text).splitlines()[2:] == ['gone: [9] text "Saving"']
    assert make_digest(('heading', 'Thank you', 0.0, 0.0)).find_changes(old_text) is None


def test_words_of_one_line_are_joined():
    """Название, цена и кнопка одной строки сайта идут одной строкой, следующий товар с новой."""
    digest = make_digest(('link', 'Sofa', 0.0, 0.0), ('text', '$197', 95.0, 0.0), ('button', 'Buy', 300.0, 0.0), ('link', 'Desk', 0.0, 40.0))
    joined = digest.join_words([(element, element.name) for element in digest.view.elements])
    assert joined == ['Sofa $197 | Buy', 'Desk']


async def test_late_answer_is_waited_for():
    """Сайт ответил на нажатие через секунду: агент получает ответ сайта, а не «ничего не изменилось»."""
    button = make_element(1, 'Send', role='button')
    desk = make_desk(FakeReader([button], [button], [button, make_element(2, 'Thank you', role='heading')]))
    desk.max_answer_s = 5.0
    await desk.read(PageDetail.WHOLE)
    done = await desk.do_steps(steps=make_steps({'do': 'click', 'on': 1}), detail=PageDetail.WHOLE)
    assert 'Thank you' in done.page.text


async def test_cancelled_steps_stop():
    """Программа ушла посреди шагов: начатый шаг доходит до конца, следующих нет."""
    desk = make_desk(FakeReader([make_element(1, 'Send', role='button')]))
    done = await desk.do_steps(
        steps=make_steps(*[{'do': 'wait', 'text': 1}] * 3),
        detail=PageDetail.NONE,
        is_cancelled=lambda: True,
    )
    assert desk.runner.run.await_count == 1
    assert 'cancelled' in done.left_out


@pytest.mark.parametrize(('step', 'is_done', 'words'), [
    ({'do': 'wait_for', 'text': 'thank you'}, True, 'ok'),
    ({'do': 'wait_for', 'text': 'shop.example/order'}, True, 'ok'),
    ({'do': 'wait_for', 'text': 'Refused'}, False, 'the page has no "Refused"'),
    ({'do': 'wait_gone', 'text': 'Sending'}, True, 'ok'),
    ({'do': 'wait_gone', 'on': 1}, False, 'the page still has "1"'),
    ({'do': 'wait_for'}, False, 'say in text what to wait for'),
])
async def test_steps_wait_for_page(step: dict, is_done: bool, words: str):
    """Ждать можно слов, адреса и того, что исчезнет. Не дождались — отказ говорит, чего нет."""
    send = make_element(1, 'Send')
    sending = [send, make_element(None, 'Sending…')]
    desk = make_desk(FakeReader(sending, [send, make_element(None, 'Thank you, Ann')]))
    desk.max_wait_s = 0.0
    desk.view = PageView(url=SHOP, text='', elements=sending)
    desk.reader.states.pop(0)
    done = await desk.do_steps(steps=make_steps(step), detail=PageDetail.NONE)
    assert done.steps[0].is_done is is_done
    assert words in done.steps[0].outcome


async def test_person_gets_page():
    """Капча: шаг отдаёт страницу человеку, следующие шаги не идут, прежние номера больше не действуют."""
    desk = make_desk(FakeReader([make_element(1, 'Buy')]))
    await desk.read(PageDetail.WHOLE)
    steps = make_steps({'do': 'ask_person', 'text': 'Solve the captcha'}, {'do': 'click', 'on': 1})
    done = await desk.do_steps(steps=steps, detail=PageDetail.WHOLE)
    assert 'the person has the page now' in done.left_out
    assert desk.handovers.handover_by_profile['p1'].text == 'Solve the captcha'
    assert not desk.view.elements
    assert (await desk.handovers.wait_back(profile_id='p1', timeout_s=0.0)).profile_name == 'shop-1'
    desk.handovers.give_back('p1')
    assert await desk.handovers.wait_back(profile_id='p1', timeout_s=0.0) is None


async def test_nobody_sees_hidden_browser():
    """У браузера без окна человеку негде решать капчу: шаг отказывает и говорит, что сделать."""
    desk = make_desk(FakeReader([make_element(1, 'Buy')]), is_headless=True)
    done = await desk.do_steps(steps=make_steps({'do': 'ask_person', 'text': 'Solve it'}), detail=PageDetail.NONE)
    assert 'start it with a window' in done.steps[0].outcome
    assert not desk.handovers.handover_by_profile


async def test_silent_site_is_left(monkeypatch: pytest.MonkeyPatch):
    """Сайт молчит: загрузку останавливают, иначе вкладка не отвечает и на следующие шаги."""
    monkeypatch.setattr(ActionRunner, '_open', AsyncMock(side_effect=PlaywrightTimeoutError('Timeout 20000ms exceeded')))
    reader = FakeReader([make_element(1, 'Buy')])
    reader.stop_loading = AsyncMock()
    runner = StepRunner(reader=reader, app_port=APP_PORT, files=SiteFiles(store=STORE, profile=Profile(name='shop-1')))
    with pytest.raises(StepError, match='the site has not answered in 20 seconds') as caught:
        await runner._open(page=reader.page, action=AgentAction(do='open', text='https://shop.example/'))
    assert caught.value.code == 'site_silent'
    reader.stop_loading.assert_awaited_once_with(reader.page)


class FakeSession:
    """Вкладка по протоколу Chrome: отвечает или молчит, пока её загрузку не остановят."""

    def __init__(self, is_silent: bool, is_hung: bool = False):
        self.is_silent: bool = is_silent
        self.is_hung: bool = is_hung
        self.detach: AsyncMock = AsyncMock()

    async def send(self, method: str) -> dict:
        """Chrome держит команды вкладки, пока сайт не ответит, кроме остановки загрузки."""
        if method == 'Page.stopLoading':
            self.is_silent = self.is_hung
        elif self.is_silent:
            await asyncio.sleep(60)

        return {}


def make_stable_reader(session: FakeSession) -> StableReader:
    """Чтение вкладки с быстрыми сроками."""
    context = SimpleNamespace(new_cdp_session=AsyncMock(return_value=session))
    reader = StableReader(context=context, page=SimpleNamespace(url=SHOP), book=ValueBook({}))
    reader.get_page = AsyncMock(return_value=reader.page)
    reader.site_wait_s = reader.stop_timeout_s = 0.05
    reader.dialog_interval_s = 0.01

    return reader


@pytest.mark.parametrize('is_silent', [True, False])
async def test_silent_site_after_click(is_silent: bool):
    """Щелчок увёл на молчащий сайт: загрузка остановлена, прежняя страница снова читается. Сайт, который ответил, не трогают."""
    session = FakeSession(is_silent=is_silent)
    reader = make_stable_reader(session)
    await reader.wait_site()
    assert reader.is_site_silent is is_silent
    assert not session.is_silent


async def test_time_before_counts_for_silent_site():
    """Ответа уже ждали после щелчка: второй раз тот же срок не ждут."""
    session = FakeSession(is_silent=True)
    reader = make_stable_reader(session)
    reader.site_wait_s = 30.0
    started_at = monotonic()
    await reader.wait_site(waited_s=29.5)
    assert monotonic() - started_at < 5.0
    assert reader.is_site_silent


@pytest.mark.parametrize('second', [1, 'Buy'])
async def test_step_after_silent_site(second: int | str):
    """Щелчок увёл на молчащий сайт: следующий шаг по номеру и по имени не нажимает на прежней странице."""
    desk = make_desk(FakeReader([make_element(1, 'Buy')]))

    async def go_silent(**_):
        desk.reader.is_site_silent = True

    desk.runner.find_change = AsyncMock(side_effect=go_silent)
    desk.reader.wait_site = AsyncMock(side_effect=go_silent)
    done = await desk.do_steps(steps=make_steps({'do': 'click', 'on': 1}, {'do': 'click', 'on': second}), detail=PageDetail.NONE)
    assert desk.runner.run.await_count == 1
    assert done.steps[0].refusal == 'site_silent'
    assert 'the site has not answered' in done.left_out


async def test_silent_site_is_waited_once():
    """Шаг по номеру ждёт молчащий сайт один раз, хотя страницу перед ним читают ещё раз."""
    desk = make_desk(FakeReader([make_element(1, 'Buy')]))
    desk.runner.find_change = AsyncMock(return_value=None)

    async def go_silent(**_):
        desk.reader.is_site_silent = True

    desk.reader.wait_site = AsyncMock(side_effect=go_silent)
    steps = make_steps({'do': 'click', 'on': 1}, {'do': 'click', 'on': 1})
    await desk.do_steps(steps=steps, detail=PageDetail.NONE)
    assert desk.reader.wait_site.await_count == 1
    assert not desk.runner.find_change.await_count


async def test_window_of_site_needs_no_wait():
    """Окно confirm() держит вкладку: это не молчание сайта, загрузку не останавливают."""
    session = FakeSession(is_silent=True)
    reader = make_stable_reader(session)
    reader.site_wait_s = 5.0
    asyncio.get_running_loop().call_later(0.03, setattr, reader, 'dialog', object())
    await reader.wait_site()
    assert session.is_silent
    assert not reader.is_site_silent


async def test_hung_page_is_named():
    """Страница зависла в своём скрипте: отказ говорит, что делать, а не ждёт минуту."""
    with pytest.raises(PlaywrightError, match='Open the address again'):
        await make_stable_reader(FakeSession(is_silent=True, is_hung=True)).wait_site()


async def test_outcomes_survive_silent_site():
    """Сайт замолчал после второго шага: исходы первых двух на месте, третий не идёт по прежней странице."""
    desk = make_desk(FakeReader([make_element(1, 'Buy')]))
    clicks = iter((False, True))

    async def run(**_) -> str:
        desk.reader.is_site_silent = next(clicks)

        return 'ok'

    desk.runner.run = AsyncMock(side_effect=run)
    done = await desk.do_steps(steps=make_steps(*[{'do': 'click', 'on': 'Buy'}] * 3), detail=PageDetail.WHOLE)
    assert [step.is_done for step in done.steps] == [True, False]
    assert done.steps[1].refusal == 'site_silent'
    assert 'look before you send it again' in done.steps[1].outcome
    assert done.left_out.startswith('1 step did not run: the site has not answered')
    assert '[1] button "Buy"' in done.page.text


@pytest.fixture
def client(tmp_path) -> TestClient:
    """API приложения с профилем shop-1, браузеров нет."""
    manager = ProfileManager(tmp_path)
    app = FastAPI()
    ai = AiService(manager)
    LocalApi(manager=manager, ai=ai, warm_up=WarmUpService(manager)).register(app=app, token=None)
    client = TestClient(app, base_url='http://127.0.0.1:8188')
    client.post('/api/profiles', json={'name': 'shop-1'})
    client.manager = manager
    client.ai = ai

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


def test_person_has_page(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    """Пока страница у человека, программа получает отказ с его задачей, а не щёлкает рядом с ним."""
    profile = client.manager.store.get_profile('shop-1')
    client.ai.handovers.ask(profile_id=profile.profile_id, profile_name='shop-1', text='Solve the captcha')
    wait_back = HandoverBook.wait_back
    monkeypatch.setattr(HandoverBook, 'wait_back', lambda book, profile_id, timeout_s: wait_back(book, profile_id=profile_id, timeout_s=0.0))
    answer = client.post('/api/profiles/shop-1/page/steps', json={'steps': [{'do': 'back'}]})
    assert (answer.status_code, answer.json()['code']) == (409, 'person_has_page')
    assert '"Solve the captcha"' in answer.json()['detail']
    client.ai.handovers.give_back(profile.profile_id)
    assert client.get('/api/profiles/shop-1/page').json()['code'] == 'profile_not_running'


async def test_queued_step_waits_for_person():
    """Два вызова подряд: первый отдал страницу человеку, второй уже стоял в очереди и по ней не щёлкает."""
    desk = make_desk(FakeReader([make_element(1, 'Buy')]))
    ask = make_steps({'do': 'ask_person', 'text': 'Solve the captcha'})
    click = make_steps({'do': 'click', 'on': 'Buy'})
    first, second = await asyncio.gather(
        desk.do_steps(steps=ask, detail=PageDetail.NONE),
        desk.do_steps(steps=click, detail=PageDetail.NONE),
        return_exceptions=True,
    )
    assert first.steps[0].is_done
    assert isinstance(second, HandedOverError)
    assert second.handover.text == 'Solve the captcha'
    desk.runner.run.assert_not_awaited()
    desk.handovers.give_back('p1')
    assert (await desk.do_steps(steps=click, detail=PageDetail.NONE)).steps[0].is_done


def test_queued_call_gets_refusal(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    """Страницу отдали человеку, пока вызов ждал очереди: отказ тот же, что у вызова после этого."""
    session = SimpleNamespace(profile=client.manager.store.get_profile('shop-1'), context=Mock())
    monkeypatch.setattr(client.manager, 'get_session', lambda _: session)
    handover = Handover(profile_name='shop-1', text='Solve the captcha')
    monkeypatch.setattr(PageDesk, 'read', AsyncMock(side_effect=HandedOverError(handover)))
    answer = client.get('/api/profiles/shop-1/page')
    assert (answer.status_code, answer.json()['code']) == (409, 'person_has_page')
    assert '"Solve the captcha"' in answer.json()['detail']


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


@pytest.mark.parametrize(('host', 'folder'), [('127.0.0.1', '/home/ann/мой сайт'), ('::1', '/home/ann/мой сайт'), ('192.0.2.7', None)])
def test_folder_of_agent_is_taken(client: TestClient, monkeypatch: pytest.MonkeyPatch, host: str, folder: str | None):
    """Папку запуска называет только программа этого компьютера: у чужого она говорит о других файлах."""
    session = SimpleNamespace(profile=client.manager.store.get_profile('shop-1'), context=Mock())
    monkeypatch.setattr(client.manager, 'get_session', lambda _: session)
    page = {'url': SHOP, 'text': '', 'is_changes_only': False}
    do_steps = AsyncMock(return_value=DoneSteps.model_validate({'steps': [], 'left_out': None, 'page': page}))
    monkeypatch.setattr(PageDesk, 'do_steps', do_steps)
    near_client = TestClient(client.app, base_url='http://127.0.0.1:8188', client=(host, 5000))
    answer = near_client.post(
        '/api/profiles/shop-1/page/steps',
        json={'steps': [{'do': 'back'}]},
        headers={AGENT_FOLDER_HEADER: quote('/home/ann/мой сайт')},
    )
    assert answer.status_code == 200
    assert do_steps.await_args.kwargs['client_path'] == (Path(folder) if folder else None)


def test_steps_reach_page(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    """Одно рабочее место на один открытый браузер: номера живут между запросами."""
    profile = client.manager.store.get_profile('shop-1')
    monkeypatch.setattr(client.manager, 'get_session', lambda _: session)
    session = SimpleNamespace(profile=profile, context=Mock())
    desks: list[PageDesk] = []

    async def do_steps(desk: PageDesk, steps: list[PageStep], detail: PageDetail, client_path: Path | None, is_cancelled: Callable) -> DoneSteps:
        desks.append(desk)
        assert client_path is None
        page = {'url': SHOP, 'text': f'{len(steps)} {detail} {is_cancelled()}', 'is_changes_only': False}

        return DoneSteps.model_validate({'steps': [], 'left_out': None, 'page': page})

    monkeypatch.setattr(PageDesk, 'do_steps', do_steps)
    body = {'steps': [{'do': 'back'}, {'do': 'wait', 'text': 2}], 'detail': 'changes'}
    for _ in range(2):
        answer = client.post('/api/profiles/shop-1/page/steps', json=body)
        assert answer.json()['page']['text'] == '2 changes False'
    session = SimpleNamespace(profile=profile, context=Mock())
    client.post('/api/profiles/shop-1/page/steps', json=body)
    assert desks[0] is desks[1] is not desks[2]
