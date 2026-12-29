import asyncio
from collections.abc import Callable
from pathlib import Path
from time import monotonic
from types import SimpleNamespace

import pytest

from antidetect.ai.actions import ActionError, ActionRunner
from antidetect.ai.constants import (
    CLICK_POINT_JS,
    FIELD_STATE_JS,
    FIELD_TRAITS_JS,
    OUTER_LINES_JS,
    SCROLL_STATE_JS,
    WHEEL_PLACE_JS,
)
from antidetect.ai.page_reader import PageReader
from antidetect.ai.secret_guard import SecretGuard
from antidetect.ai.structures import AgentAction, PageElement, PageView, Point
from antidetect.ai.value_book import ValueBook

Line = tuple[str, str]
COUNTRY: Line = ('combobox', 'Country')


class LivePage:
    """Вкладка, где строки появляются после щелчка, набора или прокрутки. Первая строка: список или кнопка."""

    def __init__(self, lines: list[Line], opened: list[Line] | None = None, typed: list[Line] | None = None, kind: str = 'text'):
        self.url: str = 'https://shop.example/'
        self.lines: list[Line] = lines
        self.opened: list[Line] = opened or []
        self.typed: list[Line] = typed or []
        self.kind: str = kind
        self.outer_lines: list[Line] = []
        self.is_open: bool = False
        self.text: str = ''
        self.wheels: list[float] = []
        self.place: tuple[float, float] = (600.0, 400.0)
        self.can_move: bool = True
        self.is_deaf: bool = False
        self.lost_answers: list[bool] = []
        self.is_table: bool = False
        self.mouse = SimpleNamespace(wheel=self.roll_wheel, move=self.move_mouse)
        self.on_click: Callable[[], None] = lambda: None
        self.done: list[str] = []

    @property
    def elements(self) -> list[PageElement]:
        """Строки, которые сейчас видны."""
        shown = self.typed if self.text else self.opened
        lines = self.lines + (shown if self.is_open else [])

        return [
            PageElement(number, f'{role} {name}', role, name, '', '', (), (), (0.0, 30.0 * number, 200.0, 30.0))
            for number, (role, name) in enumerate(lines, 1)
        ]

    def locator(self, selector: str) -> SimpleNamespace:
        """Строка по номеру из снимка."""
        role, _, name = selector.removeprefix('aria-ref=').partition(' ')

        async def click(timeout: float):
            self.done.append(f'click {name}')
            self.is_open = name == self.lines[0][1] and not self.is_open
            self.on_click()

        async def fill(text: str, timeout: float):
            self.done.append(f'type {text}')
            self.text = text

        async def evaluate(script: str, timeout: float = 0.0) -> object:
            answer_by_script = {
                CLICK_POINT_JS: None,
                FIELD_TRAITS_JS: [self.kind, -1],
                FIELD_STATE_JS: None,
                OUTER_LINES_JS: self.outer_lines,
            }

            return answer_by_script.get(script, 'shop.example')

        async def show(timeout: float):
            self.done.append(f'show {name}')

        return SimpleNamespace(
            click=click,
            fill=fill,
            evaluate=evaluate,
            scroll_into_view_if_needed=show,
            count=lambda: asyncio.sleep(0, result=1),
            bounding_box=lambda timeout: asyncio.sleep(0, result=None),
        )

    async def evaluate(self, script: str, start: list | None = None) -> float | list[float]:
        """Где крутить колесо и докуда прокручена страница: дальше конца она не идёт."""
        if script == SCROLL_STATE_JS:
            return 0.0 if self.is_deaf else float(min(len(self.wheels), 3))

        assert script == WHEEL_PLACE_JS
        self.lost_answers.append(start[-1])
        can_move = self.can_move and (self.is_deaf or len(self.wheels) < 3)

        return [*self.place, 900.0, can_move]

    async def move_mouse(self, x: float, y: float):
        """Ставит мышь на место окна."""
        self.done.append(f'move {x:g} {y:g}')

    async def roll_wheel(self, delta_x: float, delta_y: float):
        """Прокрутка подгружает по строке, пока страница не кончилась. Таблица держит только строки у окна."""
        self.wheels.append(delta_y)
        if len(self.wheels) > 3:
            return

        if self.is_table:
            self.lines.clear()
        self.lines.append(('text', f'Offer {len(self.wheels)}'))
        self.lines.append(('text', f'${len(self.wheels)}0'))


def make_actions(page: LivePage, book: ValueBook | None = None, task_text: str = '') -> ActionRunner:
    """Действия над такой вкладкой."""
    reader = PageReader(context=None, page=None, book=book or ValueBook({}))
    reader.get_page = lambda: asyncio.sleep(0, result=page)
    reader.read_elements = lambda: asyncio.sleep(0, result=page.elements)
    reader.settle = reader.read_elements
    reader.wait_suggestions = lambda: asyncio.sleep(0)
    actions = ActionRunner(
        task_text=task_text,
        reader=reader,
        guard=SecretGuard(book=reader.book, find_trusted_hosts=list, on_trust=print, site_by_name={}),
        phone=None,
        ask_person=None,
        find_given_text=str,
    )
    actions.line_interval_s = 0.0
    actions.wheel_rest_s = 0.0
    reader.mouse.place = Point(600.0, 400.0)

    return actions


def make_view(page: LivePage) -> PageView:
    """Страница, какой её видела модель."""
    return PageView(url=page.url, text='', elements=page.elements)


ALBANIA: Line = ('option', 'Albania')
POLAND: Line = ('option', 'Poland')
PORTUGAL: Line = ('option', 'Portugal +351')


@pytest.mark.parametrize(('page', 'is_open', 'done'), [
    (LivePage([COUNTRY], opened=[POLAND, PORTUGAL]), False, ['click Country', 'click Portugal +351']),
    # Модель уже открыла список сама: второй щелчок закрыл бы его.
    (LivePage([COUNTRY], opened=[POLAND, PORTUGAL]), True, ['click Portugal +351']),
    # Длинный список показывает нужное после набора.
    (LivePage([COUNTRY], opened=[ALBANIA], typed=[PORTUGAL]), False, ['click Country', 'type Portugal', 'click Portugal +351']),
    # Строки без роли, а то же слово уже стоит на странице.
    (LivePage([COUNTRY, ('text', 'Portugal')], opened=[('clickable', 'Portugal +351')]), False, ['click Country', 'click Portugal +351']),
    # Над строками список повторяет выбранное.
    (LivePage([COUNTRY], opened=[('text', 'Portugal'), PORTUGAL]), False, ['click Country', 'click Portugal +351']),
])
async def test_drawn_list_is_chosen_in_one_go(page: LivePage, is_open: bool, done: list[str]):
    """Список нарисован страницей: модель называет слова, а приложение открывает его и нажимает строку."""
    page.is_open = is_open
    await make_actions(page).run(AgentAction(do='select', on=1, text='Portugal'), view=make_view(page))
    assert page.done == done


@pytest.mark.parametrize(('page', 'done', 'reason'), [
    (LivePage([COUNTRY], opened=[('option', 'Port, Spain'), ('option', 'Port, Wales')]), ['click Country'], 'several options have .Port.'),
    (LivePage([COUNTRY], opened=[ALBANIA], typed=[('text', 'No options')]), ['click Country', 'type Port'], 'no line of the list has .Port.'),
    # В список без поля для слов ничего не вводится.
    (LivePage([COUNTRY], opened=[ALBANIA], kind=''), ['click Country'], 'no line of the list has .Port.'),
])
async def test_doubtful_line_is_left_to_model(page: LivePage, done: list[str], reason: str):
    """Подходят несколько строк или ни одной: наугад приложение не жмёт, список остаётся открытым."""
    with pytest.raises(ActionError, match=reason):
        await make_actions(page).run(AgentAction(do='select', on=1, text='Port'), view=make_view(page))
    assert page.done == done
    assert page.is_open


async def test_line_of_list_outside_of_page():
    """Список `<datalist>` рисует сам Chrome, в снимке его строк нет: в поле идёт значение нужной строки."""
    page = LivePage([('combobox', 'Airport')])
    page.outer_lines = [('Lisbon', 'LIS'), ('London Heathrow', 'LHR')]
    await make_actions(page).run(AgentAction(do='select', on=1, text='Heathrow'), view=make_view(page))
    assert page.done == ['type LHR']


async def test_password_is_not_typed_into_list():
    """Список с поиском на чужом сайте: пароль в него без вопроса человеку не попадает."""
    page = LivePage([COUNTRY], opened=[ALBANIA])
    actions = make_actions(page, book=ValueBook({'password': 'Kq7-violet'}), task_text='Log in at bank.example')
    actions.ask_person = lambda question, answers: asyncio.sleep(0, result='No')
    with pytest.raises(ActionError, match='the person does not give {password}'):
        await actions.run(AgentAction(do='select', on=1, text='{password}'), view=make_view(page))
    assert page.done == ['click Country']


@pytest.mark.parametrize(('text', 'outcome', 'wheel_count', 'done'), [
    ('lamp  "Sol"', 'ok, found 1: Lamp "Sol", €42.00', 0, ['show Lamp "Sol"']),
    ('Offer 3', 'ok, found 1: Offer 3, $30', 3, ['show Offer 3']),
])
async def test_words_are_found_on_whole_page(text: str, outcome: str, wheel_count: int, done: list[str]):
    """Лента подгружается при прокрутке: приложение само листает до нужных слов и говорит, что рядом с ними."""
    page = LivePage([('heading', 'Lamp "Sol"'), ('text', '€42.00')])
    assert await make_actions(page).run(AgentAction(do='find', text=text), view=make_view(page)) == outcome
    assert (len(page.wheels), page.done) == (wheel_count, done)


@pytest.mark.parametrize(('text', 'found'), [
    ('Nadia Okafor, marathon', 'found 1: Nadia Okafor 58 h ago, I ran my first marathon, 41 likes, Ann Lee 2 h ago'),
    # Слова рядом в одной строке вернее, чем те же слова в соседних.
    ('Ann Lee marathon', 'found 1: Ann Lee marathon club'),
    # Автор одного поста и слова другого далеко друг от друга.
    ('Nadia Okafor kitchen', ''),
])
async def test_words_shared_by_near_lines(text: str, found: str):
    """Автор поста и его слова стоят в соседних строках: такой пост тоже найден."""
    page = LivePage([
        ('text', 'Ann Lee 9 h ago'),
        ('text', 'A marathon in the rain'),
        ('text', '3 likes'),
        ('text', 'Nadia Okafor 58 h ago'),
        ('text', 'I ran my first marathon'),
        ('button', '41 likes'),
        ('text', 'Ann Lee 2 h ago'),
        ('text', 'My new kitchen'),
        ('text', 'Ann Lee marathon club'),
    ])
    work = make_actions(page).run(AgentAction(do='find', text=text), view=make_view(page))
    if found:
        assert await work == f'ok, {found}'
        return

    with pytest.raises(ActionError, match=f"the whole page has no '{text}': try other or fewer words"):
        await work


@pytest.mark.parametrize(('is_table', 'wheels'), [
    (False, [810.0, 2700.0, 2700.0, 2700.0]),
    # Большой шаг перескочил бы через строки, которых в странице уже или ещё нет.
    (True, [810.0, 810.0, 810.0, 810.0]),
])
async def test_words_that_page_does_not_have(is_table: bool, wheels: list[float]):
    """Слов нет: приложение доходит до конца страницы и не листает дальше."""
    page = LivePage([('heading', 'Offers')])
    page.is_table = is_table
    with pytest.raises(ActionError, match="the whole page has no 'Lisbon'"):
        await make_actions(page).run(AgentAction(do='find', text='Lisbon'), view=make_view(page))
    assert page.wheels == wheels


async def test_search_stops_before_end_of_long_page():
    """Время вышло, а лента не кончилась: модель узнаёт, что дальше ещё есть где искать."""
    page = LivePage([('heading', 'Offers')])
    actions = make_actions(page)
    actions.max_find_s = 0.0
    with pytest.raises(ActionError, match="no 'Lisbon' so far and the page goes on"):
        await actions.run(AgentAction(do='find', text='Lisbon'), view=make_view(page))


@pytest.mark.parametrize(('place', 'text', 'done', 'wheels'), [
    ((600.0, 400.0), 'down', [], [720.0]),
    ((900.0, 300.0), 'up', ['move 900 300'], [-720.0]),
])
async def test_wheel_turns_over_lines(place: tuple[float, float], text: str, done: list[str], wheels: list[float]):
    """Страница листает свой блок, а мышь осталась на меню сбоку: сначала она встаёт на строки."""
    page = LivePage([('heading', 'Messages')])
    page.place = place
    await make_actions(page).run(AgentAction(do='scroll', text=text), view=make_view(page))
    assert (page.done, page.wheels) == (done, wheels)


async def test_search_leaves_place_that_takes_wheel():
    """Карта под мышью забирает колесо себе: второй раз поиск крутит в другом месте и только потом говорит, что слов нет."""
    page = LivePage([('heading', 'Offers')])
    page.is_deaf = True
    with pytest.raises(ActionError, match="the whole page has no 'Lisbon'"):
        await make_actions(page).run(AgentAction(do='find', text='Lisbon'), view=make_view(page))
    assert (page.lost_answers, len(page.wheels)) == ([False, True, True], 2)


async def test_wheel_rests_between_turns():
    """Новая сборка ABS, как Chrome с мышью, держит колесо у списка, пока оно не отдохнёт 500 мс: страница под ним стояла."""
    page = LivePage([('heading', 'Offers')])
    actions = make_actions(page)
    actions.wheel_rest_s = 0.05
    started_at = monotonic()
    for _ in range(3):
        await actions.run(AgentAction(do='scroll', text='down'), view=make_view(page))
    # Часы Windows до Python 3.13 идут шагом 16 мс.
    assert monotonic() - started_at >= 0.08


async def test_text_without_reference_is_shown():
    """У слов между двумя ссылками нет ссылки для браузера: их показывает соседняя строка, без неё колесо."""
    page = LivePage([('text', 'Lamp "Sol"'), ('link', 'Details')])
    lines = page.elements
    actions = make_actions(page)
    await actions._show_line(page=page, lines=[lines[0]._replace(ref=''), lines[1]])
    assert (page.done, page.wheels) == (['show Details'], [])
    await actions._show_line(page=page, lines=[lines[0]._replace(ref='', box=(0.0, 2000.0, 200.0, 30.0))])
    assert page.wheels == [1550.0]


async def test_many_scrolls_call_for_find():
    """Модель листает ленту шаг за шагом: со второго раза ей говорят про find, после другого действия счёт с начала."""
    page = LivePage([('button', 'Reply')])
    actions = make_actions(page)
    outcomes = [
        await actions.run(AgentAction(do=do, text=text, on=on), view=make_view(page))
        for do, text, on in (('scroll', 'down', None), ('wait', '0', None), ('scroll', 'down', None), ('click', '', 1), ('scroll', 'up', None))
    ]
    hint = 'ok, but to look for words use find: one find goes over the whole page'
    assert outcomes == ['ok', 'ok', hint, 'ok', 'ok']


@pytest.mark.parametrize('do', ['click', 'upload'])
@pytest.mark.parametrize('has_question', [True, False])
async def test_site_asks_for_file(tmp_path: Path, do: str, has_question: bool):
    """«Browse…» просит файл: щелчок говорит об этом модели, upload отдаёт файл, другая кнопка сразу названа не той."""
    page = LivePage([('button', 'Browse...')])
    photo = tmp_path / 'photo.png'
    photo.write_bytes(b'x')
    actions = make_actions(page, book=ValueBook({'photo': str(photo)}))
    actions.chooser_polls = 1
    given: list[Path] = []
    chooser = SimpleNamespace(set_files=lambda path: asyncio.sleep(0, result=given.append(path)))
    # Прошлый вопрос остался без ответа: к этой кнопке он не относится.
    actions.reader.chooser = SimpleNamespace(set_files=None)
    if has_question:
        page.on_click = lambda: actions.reader._receive_chooser(chooser)
    action = AgentAction(do=do, on=1, text='{photo}' if do == 'upload' else '')
    if do == 'upload' and not has_question:
        with pytest.raises(ActionError, match='this does not ask for a file'):
            await actions.run(action, view=make_view(page))
        return

    outcome = await actions.run(action, view=make_view(page))
    assert given == ([photo] if do == 'upload' else [])
    assert ('asks for a file' in outcome) is (do == 'click' and has_question)
