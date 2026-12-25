import asyncio
import base64
import io
from pathlib import Path
from types import SimpleNamespace

import pytest
from patchright.async_api import Error as PlaywrightError
from PIL import Image

from antidetect.ai.actions import ActionError
from antidetect.ai.constants import (
    EDITOR_TEXT_JS,
    FIELD_NOTE_JS,
    FIELD_TRAITS_JS,
    ROW_CODE_JS,
    SLIDER_STEP_JS,
)
from antidetect.ai.page_reader import PageReader
from antidetect.ai.snapshot import SnapshotParser
from antidetect.ai.structures import AgentAction, AgentTurn, PageView
from antidetect.ai.value_book import ValueBook
from tests.test_ai_agent import (
    LOGIN_VIEW,
    StubField,
    StubModel,
    make_agent,
    make_field_actions,
)

FORM_SNAPSHOT = """
- generic [ref=e1] [box=0,0,1000,800]:
  - textbox "Email" [ref=e2] [box=10,20,200,30]: ines@mail.example
  - textbox "Arrival" [ref=e3] [box=10,60,200,30]
  - checkbox "I agree" [ref=e4] [box=10,100,14,14]
  - textbox "City" [invalid] [ref=e5] [box=10,140,200,30]
  - button "Submit" [ref=e6] [box=10,180,90,30]
  - slider "Guests" [ref=e8] [box=10,220,200,30]: "2"
  - iframe [ref=e7] [box=0,400,1000,300]:
    - link "{ad}" [ref=f1e2] [box=10,10,90,30]
    - button "Next" [ref=f1e3] [box=10,60,90,30]
""".strip()
NOTE_BY_REF = {
    'e2': 'REFUSED: Please match the requested format. Without spaces',
    'e3': 'cannot be typed into, click it',
    'e5': '',
}


class FormTab:
    """Вкладка с формой, которая красит неверное поле и ничего не пишет словами."""

    url = 'https://shop.example/form'
    _antidetect_humanize = SimpleNamespace(host=SimpleNamespace(listener=None))

    def is_closed(self) -> bool:
        """Вкладка открыта."""
        return False

    async def aria_snapshot(self, mode: str, boxes: bool, timeout: float) -> str:
        """Строки страницы."""
        return FORM_SNAPSHOT

    def locator(self, selector: str) -> SimpleNamespace:
        """Поле по его метке в снимке."""
        async def evaluate(script: str, forms: dict | None = None, timeout: float = 0.0) -> str | None:
            if script == EDITOR_TEXT_JS:
                return None

            if script != FIELD_NOTE_JS:
                return 'text'

            ref = selector.removeprefix('aria-ref=')
            if ref not in NOTE_BY_REF:
                # Страница успела нарисовать это поле заново.
                raise PlaywrightError('Timeout 1000ms exceeded')

            return NOTE_BY_REF[ref]

        return SimpleNamespace(
            evaluate=evaluate,
            evaluate_all=lambda script: asyncio.sleep(0, result=[]),
        )

    async def send(self, method: str, params: dict | None = None) -> dict:
        """Размер окна, его снимок и заголовок вкладки."""
        output = io.BytesIO()
        Image.new('RGB', (1000, 800), 'white').save(output, 'PNG')

        return {
            'visualViewport': {'clientWidth': 1000, 'clientHeight': 800},
            'cssVisualViewport': {'clientWidth': 1000, 'clientHeight': 800},
            'data': base64.b64encode(output.getvalue()).decode(),
            'targetInfo': {'title': 'Registration', 'url': self.url},
        }

    async def detach(self):
        """Отпускает вкладку."""


async def test_refused_field_says_so():
    """Форма только красит поле: причину отказа и поле без ввода модель видит в строках страницы."""
    tab = FormTab()
    context = SimpleNamespace(pages=[tab], new_cdp_session=lambda page: asyncio.sleep(0, result=tab))
    reader = PageReader(context=context, page=tab, book=ValueBook({}))
    reader.settle_interval_s = 0.0
    view, _ = await reader.read()
    lines = view.text.splitlines()
    assert lines[:2] == [f'Address: {tab.url}', 'Title: Registration']
    assert '[1] textbox "Email" = "ines@mail.example" (REFUSED: Please match the requested format. Without spaces)' in lines
    assert '[2] textbox "Arrival" (cannot be typed into, click it)' in lines
    assert '[3] checkbox "I agree" (not checked)' in lines
    assert '[4] textbox "City" (invalid)' in lines


async def test_locked_field_is_not_waited_for():
    """Дату выбирают в календаре, печатать в поле нельзя: модель узнаёт это сразу, а не через 10 секунд."""
    field = StubField(url='https://shop.example/')
    field.traits = ['text', -1, '', True]
    actions = make_field_actions(field, answers=[], trusted_hosts=[], task_text='')
    with pytest.raises(ActionError, match='this field takes no typing. Click it'):
        await actions.run(AgentAction(do='type', on=1, text='14 March'), view=LOGIN_VIEW)
    assert not field.given


async def test_old_error_of_corrected_field():
    """Сайт проверяет поле, когда курсор из него ушёл: при втором вводе в то же поле модель об этом узнаёт, после щелчка счёт с начала."""
    field = StubField(url='https://shop.example/')
    first = LOGIN_VIEW.elements[0]
    subjects = first._replace(number=2, ref='e2', role='combobox')
    view = LOGIN_VIEW._replace(elements=[first, subjects])
    actions = make_field_actions(field, answers=[], trusted_hosts=[], task_text='')
    outcomes = [
        await actions.run(action, view=view)
        for action in (
            AgentAction(do='type', on=1, text='151 234'),
            AgentAction(do='type', on=2, text='Maths'),
            AgentAction(do='type', on=2, text='Physics'),
            AgentAction(do='type', on=1, text='151234'),
            AgentAction(do='click', on=2),
            AgentAction(do='type', on=1, text='51234'),
        )
    ]
    hint = 'ok, but an old error can stay until you leave the field: click an empty place and look again'
    assert outcomes == ['ok', 'ok', 'ok', hint, 'ok', 'ok']


class CodeRow:
    """Код по полю на цифру: полное поле новой цифры не берёт, полный ряд страница отправляет сама."""

    url = 'https://shop.example/'

    def __init__(self, old_code: str, is_led: bool):
        self.digits: list[str] = [old_code[index:index + 1] for index in range(4)]
        self.is_led: bool = is_led
        self.focus: int = 0
        self.sent: list[str] = []
        self.keyboard = SimpleNamespace(type=self.press_keys)

    async def press_keys(self, text: str):
        """Цифры идут в поле с фокусом, дальше его ведёт страница, если умеет."""
        for digit in text:
            if self.digits[self.focus]:
                continue

            self.digits[self.focus] = digit
            if all(self.digits):
                self.sent.append(''.join(self.digits))
            self.focus = min(self.focus + self.is_led, 3)

    def get_field(self, index: int) -> SimpleNamespace:
        """Поле ряда по его месту."""
        async def click(timeout: float):
            self.focus = index

        async def fill(text: str, timeout: float):
            self.focus = index
            self.digits[index] = ''
            await self.press_keys(text)

        async def evaluate(script: str, letter: str = '', timeout: float = 0.0) -> str | list:
            if script == FIELD_TRAITS_JS:
                return ['text', 1]

            if script == ROW_CODE_JS:
                row = [*self.digits[:index], letter, *self.digits[index + 1:]]
                return ''.join(digit or ' ' for digit in row)

            return [self.digits[index], ''.join(self.digits[index:]), self.focus == index]

        def locator(selector: str) -> SimpleNamespace:
            others = [self.get_field(other) for other in range(index + 1, 4)]

            return SimpleNamespace(all=lambda: asyncio.sleep(0, result=others))

        return SimpleNamespace(click=click, fill=fill, evaluate=evaluate, locator=locator)


@pytest.mark.parametrize(('old_code', 'is_led'), [('', True), ('4821', True), ('482', True), ('4821', False), ('', False)])
async def test_code_in_place_of_old_one(old_code: str, is_led: bool):
    """В полях остался неверный код: новый встаёт целиком и уходит на сайт один раз, без смеси старых цифр с новыми."""
    row = CodeRow(old_code, is_led=is_led)
    actions = make_field_actions(row, answers=[], trusted_hosts=[], task_text='')
    actions._locate = lambda **_: asyncio.sleep(0, result=row.get_field(0))
    assert await actions.run(AgentAction(do='type', on=1, text='9214'), view=LOGIN_VIEW) == 'ok'
    assert (row.digits, row.sent) == (list('9214'), ['9214'])


async def test_code_goes_into_row_once():
    """Модель одним ответом пишет код в первое поле и ещё раз или нули в остальные: код уже стоит, его не портят и второго не ждут."""
    row = CodeRow('', is_led=True)
    actions = make_field_actions(row, answers=[], trusted_hosts=[], task_text='')
    actions._locate = lambda action, **_: asyncio.sleep(0, result=row.get_field(action.on - 1))
    cells = [LOGIN_VIEW.elements[0]._replace(number=number, ref=f'e{number}') for number in range(1, 6)]
    view = LOGIN_VIEW._replace(elements=cells)
    texts = ['9214', '9214', '0', '0']
    outcomes = [
        await actions.run(AgentAction(do='type', on=number, text=text), view=view)
        for number, text in enumerate(texts, start=1)
    ]
    assert outcomes == ['ok', *['ok, the text before has filled this field too'] * 3]
    assert (row.digits, row.sent) == (list('9214'), ['9214'])
    # Следующий ответ видит страницу заново и может исправить цифру.
    row.digits[1] = ''
    assert await actions.run(AgentAction(do='type', on=2, text='2'), view=view._replace(text='again')) == 'ok'
    assert row.digits == list('9214')


class Slider(StubField):
    """Ползунок от 0 до 30000 с шагом 500 или нарисованный страницей."""

    async def evaluate(self, script: str, wanted: str = '', timeout: float = 0.0) -> str | list:
        """Тип поля или ближайший к числу шаг."""
        if script == SLIDER_STEP_JS:
            return f'{min(round(float(wanted) / 500) * 500, 30000)}'

        return await super().evaluate(script, timeout)


SLIDER_VIEW = LOGIN_VIEW._replace(elements=[LOGIN_VIEW.elements[0]._replace(role='slider', name='Miles a year')])


@pytest.mark.parametrize('do', ['type', 'select'])
@pytest.mark.parametrize(('text', 'value'), [('8000', '8000'), ('8,000 miles', '8000'), ('8200', '8000'), ('{miles}', '12500')])
async def test_slider_takes_number(do: str, text: str, value: str):
    """Ползунок встаёт на ближайший шаг сразу, и select его не щёлкает: щелчок ставит его куда попало."""
    slider = Slider(url='https://shop.example/', kind='range')
    actions = make_field_actions(slider, answers=[], trusted_hosts=[], task_text='')
    actions.book.text_by_name['miles'] = '12,500'
    assert await actions.run(AgentAction(do=do, on=1, text=text), view=SLIDER_VIEW) == f'ok, it stands at {value}'
    assert slider.given == [value]


@pytest.mark.parametrize(('kind', 'text', 'reason'), [
    ('range', 'a lot', "a slider takes one number, not 'a lot'"),
    ('', '8000', 'this slider takes no typing. Click it, then press ArrowRight or ArrowLeft'),
])
@pytest.mark.parametrize('do', ['type', 'select'])
async def test_slider_stays_where_it_is(do: str, kind: str, text: str, reason: str):
    """Слова вместо числа или ползунок, который страница рисует сама: он не сдвинут, модель знает, что делать."""
    slider = Slider(url='https://shop.example/', kind=kind)
    actions = make_field_actions(slider, answers=[], trusted_hosts=[], task_text='')
    with pytest.raises(ActionError, match=reason):
        await actions.run(AgentAction(do=do, on=1, text=text), view=SLIDER_VIEW)
    assert not slider.given


def make_form_view(ad: str) -> PageView:
    """Форма с рекламой под ней: с каждой новой рекламой текст страницы другой."""
    elements = SnapshotParser(FORM_SNAPSHOT.replace('{ad}', ad), ValueBook({})).parse()

    return PageView(url=FormTab.url, text=ad, elements=elements)


@pytest.mark.parametrize(('action', 'counts'), [
    (AgentAction(do='click', on=5), [1, 2, 3]),
    # Кнопка в самом фрейме: там важно всё, что в нём видно.
    (AgentAction(do='click', on=7), [1, 1, 1]),
    # Прокрутка меняет только то, какие строки на экране.
    (AgentAction(do='scroll', text='down'), [1, 1, 1]),
])
def test_ad_does_not_hide_repeated_press(tmp_path: Path, action: AgentAction, counts: list[int]):
    """Реклама меняла текст страницы, и «ты сделал то же самое» приходило после десятого нажатия."""
    agent = make_agent(tmp_path, views=[LOGIN_VIEW], model=StubModel([]))
    turn = AgentTurn(actions=[action])
    assert [agent._count_same(turn=turn, view=make_form_view(ad)) for ad in ('Buy a car', 'Buy a bike', 'Buy a boat')] == counts


def test_changed_page_is_no_repeat(tmp_path: Path):
    """Та же кнопка «+» шесть раз: число в поле растёт, это не топтание на месте."""
    agent = make_agent(tmp_path, views=[LOGIN_VIEW], model=StubModel([]))
    turn = AgentTurn(actions=[AgentAction(do='click', on=5)])
    view = make_form_view('Buy a car')
    counted = [view._replace(elements=[view.elements[0]._replace(value=str(count)), *view.elements[1:]]) for count in range(6)]
    assert [agent._count_same(turn=turn, view=state) for state in counted] == [1] * 6
