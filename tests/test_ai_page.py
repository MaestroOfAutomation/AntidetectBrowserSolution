import asyncio
import base64
import io
from collections.abc import Callable
from functools import partial
from pathlib import Path
from time import process_time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from patchright.async_api import Error as PlaywrightError
from PIL import Image

from antidetect.ai.actions import ActionRunner
from antidetect.ai.constants import EDITOR_TEXT_JS, ERROR_PAGE_URL
from antidetect.ai.page_reader import PageReader
from antidetect.ai.path import PathBook
from antidetect.ai.picture import PagePicture
from antidetect.ai.secret_guard import SecretGuard
from antidetect.ai.service import AiService
from antidetect.ai.snapshot import SnapshotParser
from antidetect.ai.structures import (
    ActionKind,
    AgentAction,
    AiRun,
    PageElement,
    PageView,
    TaskPath,
)
from antidetect.ai.value_book import ValueBook
from antidetect.manager import ProfileManager

# Снимок настоящей страницы из Chromium: page.aria_snapshot(mode='ai', boxes=True).
SNAPSHOT = """\
- generic [active] [ref=e1] [box=8,8,984,784]:
  - heading "Address" [level=1] [ref=e2] [box=8,8,984,37]
  - paragraph [ref=e3] [box=8,66,984,18]: Choose a place
  - generic [ref=e4] [box=8,100,984,22]:
    - generic [ref=e5] [box=8,102,191,18]:
      - text: Email
      - textbox "Email" [ref=e6] [box=46,101,153,21]: a@b.example
    - generic [ref=e9] [box=383,102,59,18]:
      - checkbox "Agree" [checked] [ref=e10] [box=387,103,13,13]
      - text: Agree
    - combobox "Time" [ref=e11] [box=442,102,79,19]:
      - option "Wed, 2.00" [box=0,0,0,0]
      - option "Thu, 1.00" [selected] [box=0,0,0,0]
    - button "Pay" [disabled] [ref=e12] [box=521,101,39,21]
  - iframe [ref=e14] [box=8,138,204,84]:
    - button "Inside" [ref=f1e2] [box=8,8,52,21]
"""
PROMPT = 'Sign up with {email} and {password}, take {delivery}'
ANN = {'email': 'ann@mail.example', 'password': 'Kq7-violet', 'delivery': 'express'}
BOB = {'email': 'bob@mail.example', 'password': 'Zx9-amber', 'delivery': 'express'}


@pytest.fixture
def element_by_name() -> dict[str, PageElement]:
    """Разобранный снимок."""
    return {element.name: element for element in SnapshotParser(SNAPSHOT, ValueBook({})).parse()}


def test_controls_of_a_page(element_by_name: dict[str, PageElement]):
    """Поля приходят со значением, списки с вариантами, выключенная кнопка с пометкой."""
    assert element_by_name['Email'].value == 'a@b.example'
    assert element_by_name['Time'].options == ('Wed, 2.00', 'Thu, 1.00')
    assert 'checked' in element_by_name['Agree'].marks
    assert 'disabled' in element_by_name['Pay'].marks


def test_label_of_a_field_is_not_repeated():
    """Подпись, которая уже есть в имени поля, второй строкой не идёт."""
    names = [element.name for element in SnapshotParser(SNAPSHOT, ValueBook({})).parse()]
    assert names.count('Email') == names.count('Agree') == 1


COUNTER = """
- button "Check-in" [ref=e2] [box=10,10,200,30]
- generic [ref=e3] [box=10,50,400,200]:
  - button "1" [ref=e4] [box=10,50,40,30]
  - button "2" [ref=e5] [box=50,50,40,30]
  - button "3" [ref=e6] [box=90,50,40,30]
  - button "4" [ref=e7] [box=130,50,40,30]
  - button "5" [ref=e8] [box=170,50,40,30]
- generic [ref=e9] [box=10,300,400,30]:
  - text: Adults
  - button "−" [ref=e10] [box=100,300,30,30]
  - generic [ref=e11] [box=140,300,20,30]: "2"
  - button "+" [ref=e12] [box=170,300,30,30]
""".strip()


def test_text_of_far_button_is_shown():
    """В календаре есть кнопка «2», а под ним «Adults − 2 +»: число гостей из текста страницы не пропадает."""
    names = [element.name for element in SnapshotParser(COUNTER, ValueBook({})).parse()]
    assert names[-4:] == ['Adults', '−', '2', '+']


SWITCHES = """
- generic [ref=e1] [box=8,8,916,50]:
  - text: Dark theme
  - generic [ref=e2] [box=856,16,60,34]:
    - checkbox [checked] [box=860,30,0,0]
- generic [ref=e3] [box=8,58,916,50]:
  - checkbox "Sound" [box=8,58,0,0]
""".strip()


def test_switch_without_size_is_shown():
    """Сайт прячет галочку и рисует свой переключатель: модель видит, включён ли он, и нажимает его подпись."""
    theme, sound = [
        element
        for element in SnapshotParser(SWITCHES, ValueBook({})).parse()
        if element.role == 'checkbox'
    ]
    assert (theme.ref, theme.marks, theme.nearby, theme.box) == ('e2', ('checked',), 'Dark theme', (856.0, 16.0, 60.0, 34.0))
    # Вокруг целая строка страницы: щелчок в её середину ничего не переключит.
    assert (sound.number, sound.marks) == (None, ('not checked',))


CALENDAR = """
- generic [ref=e1]:
  - generic [ref=e2]:
    - button [ref=e3]
    - text: December 2026
    - button [ref=e4]
  - table [ref=e5]:
    - caption [ref=e6]: December 2026
    - row [ref=e7]: Mo Tu
    - row [ref=e8]:
      - button "1" [ref=e9]
      - button "2" [ref=e10]
  - table [ref=e11]:
    - caption [ref=e12]: January 2027
    - row [ref=e13]:
      - button "1" [ref=e14]
      - button "2" [ref=e15]
""".strip()
SHOP = f"""
- generic [ref=e1]:
  - article [ref=e2]:
    - link "Desk lamp" [ref=e3]
    - paragraph [ref=e4]: {'It gives a warm light. ' * 6}
    - generic [ref=e5]:
      - text: $29.99
      - button "Add to cart" [ref=e6]
  - article [ref=e7]:
    - link "Floor lamp" [ref=e8]
    - generic [ref=e9]:
      - text: $9.99
      - button "Add to cart" [ref=e10]
""".strip()
SEARCH = """
- main [ref=e1]:
  - heading "Shop" [ref=e2]
  - generic [ref=e3]:
    - text: Search
    - button [ref=e4]
""".strip()


@pytest.mark.parametrize(('snapshot', 'nearby_by_ref'), [
    (CALENDAR, {'e3': 'December 2026', 'e4': 'December 2026', 'e9': 'December 2026, Mo Tu', 'e14': 'January 2027', 'e15': 'January 2027'}),
    # Описание длинное, но название товара у кнопки есть.
    (SHOP, {'e6': 'Desk lamp, $29.99', 'e10': 'Floor lamp, $9.99'}),
    (SEARCH, {'e4': 'Shop, Search'}),
])
def test_words_around_repeated_control(snapshot: str, nearby_by_ref: dict[str, str]):
    """Одинаковых кнопок много: рядом с каждой стоит то, чем она отличается, месяц или товар с ценой."""
    elements = SnapshotParser(snapshot, ValueBook({})).parse()
    nearby = {element.ref: element.nearby for element in elements if element.ref in nearby_by_ref}
    assert nearby == nearby_by_ref


def test_frame_moves_its_controls(element_by_name: dict[str, PageElement]):
    """Координаты внутри фрейма считаются от угла страницы."""
    assert element_by_name['Inside'].box[:2] == (16.0, 146.0)


PLACEHOLDER_SNAPSHOT = """
- generic [ref=e1] [box=0,0,1000,800]:
  - textbox "Date of birth" [ref=e2] [box=10,20,200,30]:
    - /placeholder: DD/MM/YYYY
    - text: 07/03/1991
  - textbox "Time" [ref=e3] [box=10,60,200,30]:
    - /placeholder: "e.g. 10:00 \\"am\\", not Kq7-violet"
""".strip()


def test_format_inside_field_is_shown():
    """Серая подсказка внутри поля доходит до модели и в строке страницы, и в журнале шагов, пароль в ней скрыт."""
    book = ValueBook({'password': 'Kq7-violet'})
    elements = SnapshotParser(PLACEHOLDER_SNAPSHOT, book).parse()
    text = PageReader(context=None, page=None, book=book)._generate_text(elements=elements, height=800.0)
    assert '[1] textbox "Date of birth" (DD/MM/YYYY) = "07/03/1991"' in text
    assert '[2] textbox "Time" (e.g. 10:00 "am", not {password})' in text
    action = AgentAction(do=ActionKind.TYPE, on=1, text='07/03/1991')
    step = ActionRunner.describe(action=action, view=PageView(url='', text='', elements=elements))
    assert step == 'type 07/03/1991 in textbox "Date of birth" (DD/MM/YYYY)'


def make_view(email: str = '', button: str = 'Continue', url: str = 'https://shop.example/signup') -> PageView:
    """Страница с полем почты и кнопкой."""
    elements = [
        PageElement(number, f'e{number}', role, name, value, '', (), (), (0.0, 0.0, 9.0, 9.0))
        for number, role, name, value in ((1, 'textbox', 'Email', email), (2, 'button', button, ''))
    ]

    return PageView(url=url, text='', elements=elements)


def make_path(actions: list[AgentAction], view: PageView, values: dict[str, str] = ANN) -> TaskPath:
    """Путь удачного прогона с одной страницей."""
    book = PathBook(path=TaskPath(), prompt=PROMPT, rules='', book=ValueBook(values))
    book.remember(view=view, actions=actions, has_found=False)

    return book.generate_path('r')


SIGN_UP = [
    AgentAction(do=ActionKind.TYPE, on=1, text='ann@mail.example'),
    AgentAction(do=ActionKind.TYPE, on=1, text='{password}'),
    AgentAction(do=ActionKind.CLICK, on=2),
]


def test_repeat_takes_the_values_of_its_profile():
    """Тот же экран у другого профиля: действия повторяются с его данными."""
    path = make_path(actions=SIGN_UP, view=make_view())
    turn = PathBook(path=path, prompt=PROMPT, rules='', book=ValueBook(BOB)).recall(make_view())
    assert [action.text for action in turn.actions] == ['{email}', '{password}', '']
    assert [action.on for action in turn.actions] == [1, 1, 2]


@pytest.mark.parametrize(('view', 'prompt', 'values'), [
    (make_view(button='Verify you are human'), PROMPT, BOB),
    (make_view(url='https://shop.example/login'), PROMPT, BOB),
    (make_view(), f'{PROMPT}. No newsletter', BOB),
    # express ни разу не печатался: он решал, какую кнопку нажать.
    (make_view(), PROMPT, BOB | {'delivery': 'standard'}),
])
def test_changed_case_goes_to_the_model(view: PageView, prompt: str, values: dict[str, str]):
    """Другая страница, другой промпт или другой выбор: вслепую ничего не нажимается."""
    path = make_path(actions=SIGN_UP, view=make_view())
    assert PathBook(path=path, prompt=prompt, rules='', book=ValueBook(values)).recall(view) is None


@pytest.mark.parametrize(('rules', 'is_repeated'), [('Never subscribe', True), ('Never subscribe. Ask me before every order', False), ('', False)])
def test_new_rules_go_to_model(rules: str, is_repeated: bool):
    """Человек дописал правило для всех задач или стёр его: прошлый путь о нём не знает и по памяти не повторяется."""
    first = PathBook(path=TaskPath(), prompt=PROMPT, rules='Never subscribe', book=ValueBook(ANN))
    first.remember(view=make_view(), actions=SIGN_UP, has_found=False)
    second = PathBook(path=first.generate_path('r'), prompt=PROMPT, rules=rules, book=ValueBook(ANN))
    assert bool(second.recall(make_view())) is is_repeated


def test_part_of_a_value_is_not_repeated():
    """Имя, набранное куском значения, для другого профиля неверно."""
    path = make_path(actions=[AgentAction(do=ActionKind.TYPE, on=1, text='ann')], view=make_view())
    assert PathBook(path=path, prompt=PROMPT, rules='', book=ValueBook(BOB)).recall(make_view()) is None


def test_click_by_a_value_is_not_repeated():
    """Кнопка со словом из значения выбрана ради него."""
    view = make_view(button='Express delivery')
    path = make_path(actions=[AgentAction(do=ActionKind.CLICK, on=2)], view=view)
    assert PathBook(path=path, prompt=PROMPT, rules='', book=ValueBook(BOB)).recall(view) is None


@pytest.mark.parametrize('role', ['radio', 'option', 'menuitemradio'])
@pytest.mark.parametrize(('values', 'is_repeated'), [(ANN, True), (BOB, False)])
def test_choice_is_repeated_for_same_person(role: str, values: dict[str, str], is_repeated: bool):
    """Почту печатают, а «Ms» или «Mr» выбирают по ней: для Боба выбор прошлого прогона не повторяется."""
    view = make_view()
    view.elements[1] = view.elements[1]._replace(role=role, name='Ms')
    path = make_path(actions=SIGN_UP, view=view)
    turn = PathBook(path=path, prompt=PROMPT, rules='', book=ValueBook(values)).recall(view)
    assert bool(turn) is is_repeated


def test_path_holds_no_values():
    """В памяти пути нет ни почты, ни пароля."""
    saved = make_path(actions=SIGN_UP, view=make_view(email='ann@mail.example')).model_dump_json()
    assert not any(value in saved for value in ANN.values())


@pytest.mark.parametrize('name', ['password', 'card', 'cvv', 'Shop password'])
def test_secret_by_its_name(name: str):
    """Пароли и карты узнаются по имени значения."""
    assert ValueBook.is_secret_name(name)


def test_card_with_spaces_is_hidden():
    """Сайт показывает номер карты с пробелами, наружу он всё равно не идёт."""
    book = ValueBook({'card': '4000001234567899', 'name': 'Ann Lee'})
    assert book.hide('Ann Lee, 4000 0012 3456 7899') == 'Ann Lee, {card}'


@pytest.mark.parametrize(('text', 'hidden'), [
    ('The latest offers, protest songs', 'The latest offers, protest songs'),
    ('Your password is test.', 'Your password is {password}.'),
    ('https://shop.example/?p=test&q=1', 'https://shop.example/?p={password}&q=1'),
])
def test_short_password_inside_word(text: str, hidden: str):
    """Пароль «test» не вырезается из слов страницы: иначе «la{password}» выдаёт его и портит текст."""
    assert ValueBook({'password': 'test'}).hide(text) == hidden


SECRET_SNAPSHOT = """\
- generic [ref=e1] [box=0,0,1000,800]:
  - paragraph [ref=e2] [box=10,20,400,30]: "Your new password is Kq7-violet"
  - button "Copy {long} Kq7-violet" [ref=e3] [box=10,60,200,30]
  - textbox "Code" [ref=e4] [box=10,100,200,30]: Kq7-violet
  - textbox "Password" [ref=e5] [box=10,140,200,30]: typed by hand
  - combobox "Token type" [ref=e6] [box=10,180,200,30]:
    - option "Bearer" [selected] [box=0,0,0,0]
  - paragraph [ref=e7] [box=10,220,400,30]: Hello Ann
""".replace('{long}', 'x' * 170)


class SnapshotPage:
    """Вкладка с готовым снимком, её открыл сайт другой вкладки или человек."""

    def __init__(self, snapshot: str = '', url: str = 'https://shop.example/', opener: 'SnapshotPage | None' = None):
        self.snapshot: str = snapshot
        self.url: str = url
        self.is_gone: bool = False
        self.is_drawn_again: bool = False
        self.type_by_ref: dict[str, str] = {}
        self.text_by_editor: dict[str, str] = {}
        self.bare_editors: list[list | None] = []
        self.asked_refs: list[str] = []
        self.handler_by_event: dict[str, Callable] = {}
        self._impl_obj: SnapshotPage = self
        # Вкладку, которая уже закрылась, patchright открывшей не называет.
        self._opener: SnapshotPage | None = opener if opener and not opener.is_gone else None
        self._antidetect_humanize = SimpleNamespace(host=SimpleNamespace(listener=None))

    def is_closed(self) -> bool:
        """Закрыта ли вкладка."""
        return self.is_gone

    async def close(self):
        """Закрывает вкладку."""
        self.is_gone = True

    def on(self, event: str, handler: Callable):
        """Подписывает на событие."""
        self.handler_by_event[event] = handler

    def remove_listener(self, event: str, handler: Callable):
        """Отписывает от события."""
        del self.handler_by_event[event]

    async def aria_snapshot(self, mode: str, boxes: bool, timeout: float) -> str:
        """Строки страницы."""
        return self.snapshot

    def locator(self, selector: str) -> SimpleNamespace:
        """Элемент по номеру из снимка."""
        return SimpleNamespace(
            evaluate=partial(self.read_type, selector.removeprefix('aria-ref=')),
            evaluate_all=lambda script: asyncio.sleep(0, result=self.bare_editors),
        )

    async def read_type(self, ref: str, script: str, timeout: float) -> str | None:
        """Вид поля, о каждом вопросе помнит."""
        if script == EDITOR_TEXT_JS:
            return self.text_by_editor.get(ref)

        self.asked_refs.append(ref)
        if self.is_drawn_again:
            raise PlaywrightError('Locator.evaluate: Timeout 1000ms exceeded.')

        return self.type_by_ref.get(ref, 'text')


@pytest.mark.parametrize('label', ['Contraseña', 'Mot de passe', 'Kennwort', 'Hasło', '密码', ''])
async def test_password_field_in_any_language(label: str):
    """Пароль ввёл человек или Chrome: по-испански и без подписи он модели тоже не виден, а остальное видно."""
    name = f' "{label}"' if label else ''
    page = SnapshotPage(
        f'- textbox{name} [ref=e1] [box=1,1,90,20]: Geheim-123\n'
        '- textbox "Email" [ref=e2] [box=1,40,90,20]: ann@mail.example',
    )
    page.type_by_ref = {'e1': 'password'}
    reader = PageReader(context=None, page=page, book=ValueBook({}))
    for _ in range(3):
        text = reader._generate_text(elements=await reader.read_elements(), height=900.0)
        assert 'Geheim-123' not in text
        assert '= "ann@mail.example"' in text
        # Глаз рядом с полем показал пароль человеку, модели он по-прежнему не виден.
        page.type_by_ref = {'e1': 'text'}
    assert [box[1] for box in reader.secret_boxes] == [1.0]
    assert page.asked_refs == ['e1', 'e2']


async def test_page_that_did_not_open_says_why():
    """Ссылка никуда не привела, потому что молчит прокси: модель и человек видят причину, а не «попробуй другой адрес»."""
    page = SnapshotPage(
        '- heading "This site can’t be reached" [ref=e1]\n- generic [ref=e2]: ERR_PROXY_CONNECTION_FAILED',
        url=ERROR_PAGE_URL,
    )
    view, _ = await make_reader(page).read()
    assert view.text.startswith(
        'The page did not open: the proxy of the profile does not connect to it (ERR_PROXY_CONNECTION_FAILED). ',
    )


async def test_message_before_sending_is_shown():
    """В Gmail и Telegram поле письма нарисовано блоками, снимок его текста не отдаёт: модель видит набранное, пароль нет."""
    page = SnapshotPage(
        '- textbox "Message" [ref=e1] [box=1,1,900,20]\n'
        '- textbox "Notes" [ref=e2] [box=1,40,900,20]\n'
        '- textbox "Email" [ref=e3] [box=1,80,900,20]',
    )
    page.text_by_editor = {'e1': 'Hi Ann,\nis it still here?', 'e2': 'My password is Kq7-violet'}
    reader = PageReader(context=None, page=page, book=ValueBook(ANN))
    lines = reader._generate_text(elements=await reader.read_elements(), height=900.0).splitlines()
    assert lines[1:] == [
        '[1] textbox "Message" = "Hi Ann, is it still here?"',
        '[2] textbox "Notes" = "My password is {password}"',
        '[3] textbox "Email"',
    ]
    assert [box[1] for box in reader.secret_boxes] == [40.0]


async def test_editor_without_role_is_shown():
    """Telegram Web не говорит, что это поле, и в снимке его нет: модель видит его и печатает в него по номеру."""
    page = SnapshotPage('- heading "Chat" [ref=e1] [box=1,1,900,20]\n- button "Send" [ref=e2] [box=1,40,90,20]')
    page.bare_editors = [None, ['Message', 'Hi', [1, 60, 900, 20]]]
    reader = PageReader(context=None, page=page, book=ValueBook({}))
    elements = await reader.read_elements()
    lines = reader._generate_text(elements=elements, height=900.0).splitlines()
    assert lines[1:] == ['[1] heading "Chat"', '[2] button "Send"', '[3] textbox "Message" = "Hi"']
    assert elements[2].selector.endswith(' >> nth=1')
    assert elements[1].selector == 'aria-ref=e2'


@pytest.mark.parametrize(('box', 'news'), [
    # Набранное в поле для сообщения страница показывает абзацем.
    ((1.0, 60.0, 900.0, 20.0), ''),
    # А это уже подсказка под полем.
    ((1.0, 90.0, 900.0, 20.0), 'Lisbon, Portugal'),
])
def test_typed_line_of_editor_is_no_news(box: tuple[float, ...], news: str):
    """После ввода в чат следующее действие, кнопка Send, не отменяется из-за самого набранного."""
    editor = PageElement(1, 'e1', 'textbox', 'Message', '', '', (), (), (0.0, 60.0, 901.0, 20.0))
    line = PageElement(2, 'e2', 'text', 'Lisbon, Portugal', '', '', (), (), box)
    found = ActionRunner._find_news(
        last_action=AgentAction(do='type', on=1, text='Lisbon'),
        view=PageView(url='', text='', elements=[editor]),
        elements=[editor, line],
    )
    assert (found.name if found else '') == news


async def test_form_drawn_again_hides_its_values():
    """Форму перерисовали между снимком и вопросом о полях: значения один раз скрыты, а не показаны наугад."""
    page = SnapshotPage(
        '- textbox "Kennwort" [ref=e1] [box=1,1,90,20]: Geheim-123\n'
        '- textbox "Email" [ref=e2] [box=1,40,90,20]: ann@mail.example',
    )
    page.type_by_ref = {'e1': 'password'}
    page.is_drawn_again = True
    reader = PageReader(context=None, page=page, book=ValueBook({}))
    text = reader._generate_text(elements=await reader.read_elements(), height=900.0)
    assert 'textbox "Kennwort" = "filled"' in text
    assert 'textbox "Email" = "filled"' in text
    assert page.asked_refs == ['e1']
    page.is_drawn_again = False
    text = reader._generate_text(elements=await reader.read_elements(), height=900.0)
    assert 'textbox "Kennwort" = "filled"' in text
    assert 'textbox "Email" = "ann@mail.example"' in text


async def test_hidden_check_box_is_shown():
    """Галочку сайт прячет и рисует свою: модель видит, стоит ли она. Поле-ловушку для роботов она не видит."""
    page = SnapshotPage(
        '- checkbox "I agree" [checked] [ref=e1] [box=-9988,40,13,13]\n'
        '- checkbox "Send me offers" [ref=e2] [box=40,80,1,1]\n'
        '- textbox "Leave this empty" [ref=e3] [box=-9988,120,90,20]',
    )
    reader = make_reader(page)
    text = reader._generate_text(elements=await reader.read_elements(), height=900.0)
    assert 'checkbox "I agree" (checked)' in text
    assert 'checkbox "Send me offers" (not checked)' in text
    assert 'Leave this empty' not in text


@pytest.mark.parametrize(('name', 'is_marked'), [('', True), (' "Next month"', False)])
async def test_button_without_words_has_number(name: str, is_marked: bool):
    """Кнопка-стрелка без подписи: на снимке у неё есть номер, а подписанную видно в строках."""
    reader = make_reader(SnapshotPage(f'- button{name} [ref=e1] [box=200,200,30,30]'))
    output = io.BytesIO()
    Image.new('RGB', (1000, 800), 'white').save(output, 'PNG')
    picture = PagePicture(screenshot=output.getvalue(), pixel_ratio=1.0)
    reader._mark_picture(picture=picture, elements=await reader.read_elements(), secret_boxes=[])
    is_white = picture.image.getextrema() == ((255, 255), (255, 255), (255, 255))
    assert is_white is not is_marked


async def test_long_page_does_not_hold_app():
    """Каталог на 4000 товаров: пока его разбирали, на 20 секунд вставали окно, прокси и другие прогоны."""
    rows = '\n'.join(
        f'  - listitem [ref=e{number}] [box=0,{number * 40},900,40]:\n'
        f'    - link "Sofa number {number}" [ref=l{number}] [box=0,{number * 40},300,20]\n'
        f'    - generic [ref=p{number}] [box=300,{number * 40},90,20]: £{number}.99\n'
        f'    - button [ref=b{number}] [box=500,{number * 40},20,20]'
        for number in range(4000)
    )
    reader = make_reader(SnapshotPage(f'- list [ref=list] [box=0,0,900,800]:\n{rows}'))
    output = io.BytesIO()
    Image.new('RGB', (1000, 800), 'white').save(output, 'PNG')
    picture = PagePicture(screenshot=output.getvalue(), pixel_ratio=1.0)
    started_at = process_time()
    elements = await reader.read_elements()
    reader._mark_picture(picture=picture, elements=elements, secret_boxes=[])
    # На медленной машине CI это 2 секунды, до исправления было 20 и на быстрой.
    assert process_time() - started_at < 6.0
    assert len(elements) == 12_000


def test_huge_text_of_page_is_cut():
    """Страница с журналом на 400 тысяч знаков: модель получает начало и длину, а не запрос на доллар."""
    log = PageElement(None, '', 'text', 'line of a log ' * 30_000, '', '', (), (), (0.0, 0.0, 900.0, 600.0))
    text = make_reader(SnapshotPage())._generate_text(elements=[log], height=900.0)
    assert len(text) < 5000
    assert text.endswith('and 416000 characters more')
    view = PageView(url='', text=text, elements=[log._replace(number=1)])
    assert len(ActionRunner.describe(action=AgentAction(do='click', on=1), view=view)) < 5000


class StuckSession:
    """Упавшая вкладка («Aw, Snap!»): ни снимок, ни отключение не отвечают никогда."""

    async def send(self, method: str, params: dict | None = None):
        """Не отвечает."""
        await asyncio.Event().wait()

    async def detach(self):
        """Не отвечает."""
        await asyncio.Event().wait()


class FakeContext:
    """Браузер, который сообщает о вкладках, окнах сайта и запросах."""

    def __init__(self, *pages: SnapshotPage):
        self.pages: list[SnapshotPage] = list(pages)
        self.handler_by_event: dict[str, Callable] = {}

    def on(self, event: str, handler: Callable):
        """Подписывает на событие."""
        self.handler_by_event[event] = handler

    def remove_listener(self, event: str, handler: Callable):
        """Отписывает от события."""
        del self.handler_by_event[event]

    def open(self, page: SnapshotPage) -> SnapshotPage:
        """Открывает вкладку."""
        self.pages.append(page)
        self.handler_by_event['page'](page)

        return page

    async def new_cdp_session(self, page: SnapshotPage) -> 'StuckSession':
        """Соединяет с упавшей вкладкой."""
        return StuckSession()

    async def new_page(self) -> SnapshotPage:
        """Открывает пустую вкладку по просьбе прогона."""
        return self.open(SnapshotPage(url='about:blank'))


def make_reader(*pages: SnapshotPage) -> PageReader:
    """Глаза прогона, который начал в первой вкладке окна."""
    reader = PageReader(context=FakeContext(*pages), page=pages[0], book=ValueBook({}))
    reader.attach()

    return reader


async def test_empty_tab_is_not_waited_for():
    """В пустую вкладку прогона ничего само не придёт, а вкладку, которую открыл сайт, он ещё заполнит."""
    own = SnapshotPage(url='about:blank')
    reader = make_reader(own)
    reader.settle_interval_s = 0.01
    assert not await asyncio.wait_for(reader.settle(), timeout=1.0)
    offer = reader.context.open(SnapshotPage(url='about:blank', opener=own))
    settling = asyncio.create_task(reader.settle())
    await asyncio.sleep(0.05)
    assert not settling.done()
    offer.snapshot = '- button "Buy" [ref=e1] [box=1,1,9,9]'
    assert [element.name for element in await asyncio.wait_for(settling, timeout=1.0)] == ['Buy']


@pytest.mark.parametrize(('text', 'is_waited'), [('Ends in 19:{:02}', False), ('Row {}', False), ('{}', True)])
async def test_clock_of_page_is_not_waited_for(text: str, is_waited: bool):
    """На странице идут часы или цена: каждый ход ждал её 8 секунд. Страницу, которая ещё рисуется, прогон ждёт."""
    page = SnapshotPage()
    reader = make_reader(page)
    reader.settle_interval_s = reader.clock_pause_s = 0.02
    count = 0

    async def draw(mode: str, boxes: bool, timeout: float) -> str:
        nonlocal count
        count += 1
        line = text.format('Sofa ' * count if is_waited else count)

        return f'- text: {line}'

    page.aria_snapshot = draw
    settling = asyncio.create_task(reader.settle())
    await asyncio.wait([settling], timeout=0.5)
    assert settling.done() is not is_waited
    settling.cancel()


@pytest.mark.parametrize('url', ['https://mail.example/inbox', 'chrome://new-tab-page/'])
async def test_tab_of_person_is_left_alone(url: str):
    """Человек открыл почту или пустую вкладку: прогон остаётся в своей и чужой не видит."""
    own = SnapshotPage()
    reader = make_reader(own, SnapshotPage(url='https://bank.example/'))
    person_page = reader.context.open(SnapshotPage(url=url))
    assert await reader.get_page() is own
    assert reader.list_pages() == [own]
    assert not reader._list_tabs()
    reader.context.handler_by_event['dialog'](SimpleNamespace(page=person_page))
    assert not reader.dialog


async def test_tab_of_site_is_followed():
    """Ссылка открыла вкладку, та открыла ещё одну и закрыла себя, как при оплате: прогон идёт за ними."""
    own = SnapshotPage()
    reader = make_reader(own)
    offer = reader.context.open(SnapshotPage(url='https://shop.example/offer', opener=own))
    assert await reader.get_page() is offer
    offer.is_gone = True
    payment = reader.context.open(SnapshotPage(url='https://pay.example/', opener=offer))
    assert await reader.get_page() is payment
    payment.is_gone = True
    assert await reader.get_page() is own


async def test_files_are_asked_from_run():
    """Вопрос сайта о файле идёт прогону, системное окно не открывается. Человек в своей вкладке и при вопросе к нему выбирает сам."""
    own, mailbox = SnapshotPage(), SnapshotPage(url='https://mail.example/')
    reader = make_reader(own, mailbox)
    offer = reader.context.open(SnapshotPage(url='https://shop.example/offer', opener=own))
    own.handler_by_event['filechooser']('passport')
    assert reader.chooser == 'passport'
    assert [bool(page.handler_by_event) for page in (own, offer, mailbox)] == [True, True, False]
    reader.release_choosers()
    assert [list(page.handler_by_event) for page in (own, offer)] == [['crash'], ['crash']]
    offer.is_gone = True
    # Человек сам открыл вкладку, где сайт просит файл.
    upload = reader.context.open(SnapshotPage(url='https://shop.example/upload', opener=own))
    assert 'filechooser' not in upload.handler_by_event
    reader.catch_choosers()
    assert 'filechooser' in own.handler_by_event
    assert 'filechooser' in upload.handler_by_event
    assert 'filechooser' not in offer.handler_by_event
    reader.detach()
    assert not own.handler_by_event


async def test_closed_tab_gets_new_one():
    """Человек закрыл вкладку прогона и открыл себе другую: прогон открывает новую и чужих не берёт."""
    own = SnapshotPage()
    mailbox = SnapshotPage(url='https://mail.example/')
    reader = make_reader(own, mailbox)
    own.is_gone = True
    empty = reader.context.open(SnapshotPage(url='chrome://new-tab-page/'))
    letter = reader.context.open(SnapshotPage(url='https://mail.example/1', opener=mailbox))
    page = await reader.get_page()
    assert page not in (mailbox, empty, letter)
    assert reader.list_pages() == [page]


async def is_ended(task: asyncio.Task, timeout_s: float) -> bool:
    """Ждёт задачу недолго, а зависшую добивает: второй отказ она уже не удержит."""
    done, _ = await asyncio.wait([task], timeout=timeout_s)
    while not task.done():
        task.cancel()
        await asyncio.sleep(0.01)

    return bool(done)


@pytest.mark.parametrize('is_stopped', [False, True])
async def test_crashed_tab_does_not_hold_run(is_stopped: bool):
    """Вкладка упала во время снимка: прогон узнаёт об этом сам, а Stop и выход из приложения не ждут её вечно."""
    reader = make_reader(SnapshotPage('- button "Buy" [ref=e1] [box=1,1,9,9]'))
    reader.settle_interval_s = 0.0
    reader.detach_timeout_s = 0.1
    reader.picture_timeout_s = 60.0 if is_stopped else 0.1
    reading = asyncio.create_task(reader.read())
    await asyncio.sleep(0.05)
    if is_stopped:
        reading.cancel()
    assert await is_ended(reading, timeout_s=2.0)
    if not is_stopped:
        with pytest.raises(PlaywrightError, match='has crashed'):
            reading.result()


async def test_crashed_tab_is_opened_again():
    """«Aw, Snap!» посреди прогона: страница открывается заново в новой вкладке, а падение за падением её не держит."""
    own = SnapshotPage(url='https://shop.example/cart')
    reader = make_reader(own)
    opened: list[SnapshotPage] = []

    async def new_page() -> SnapshotPage:
        page = SnapshotPage(url='about:blank')

        async def goto(url: str, wait_until: str):
            page.url = url

        page.goto = goto
        opened.append(page)

        return page

    reader.context.new_page = new_page
    own.handler_by_event['crash'](own)
    assert await reader.get_page() is opened[0]
    assert (opened[0].url, own.is_gone, reader.is_opened_again) == ('https://shop.example/cart', True, True)
    assert reader.list_pages() == opened
    reader.max_crashes = 2
    opened[0].handler_by_event['crash'](opened[0])
    with pytest.raises(PlaywrightError, match='crashed 2 times, the computer may have too little free memory'):
        await reader.get_page()
    assert await reader.get_page() is opened[1]


async def test_window_of_site_during_picture():
    """confirm() открылся, пока снимали страницу: снимок не придёт, а модель видит окно и отвечает."""
    page = SnapshotPage('- button "Buy" [ref=e1] [box=1,1,9,9]')
    reader = make_reader(page)
    reader.settle_interval_s = 0.0
    reader.detach_timeout_s = reader.picture_timeout_s = 0.1
    reading = asyncio.create_task(reader.read())
    await asyncio.sleep(0.05)
    reader.context.handler_by_event['dialog'](SimpleNamespace(page=page, type='confirm', message='Leave the page?'))
    assert await is_ended(reading, timeout_s=2.0)
    view, picture = reading.result()
    assert (view.text, picture) == ('The page shows a confirm window: Leave the page?', None)


@pytest.mark.parametrize(('kind', 'message', 'words'), [
    ('confirm', 'Delete the order?', 'Delete the order?'),
    ('prompt', 'Is Kq7-violet\nyour password?', 'Is {password} your password?'),
    ('beforeunload', '', 'Leave this page? What was typed here can be lost'),
])
async def test_step_names_window_of_site(kind: str, message: str, words: str):
    """Клик открыл окно сайта: в шаге видно, о чём оно, а не только что оно есть."""
    page = SnapshotPage('- button "Delete" [ref=e1] [box=1,1,9,9]')
    reader = PageReader(context=None, page=page, book=ValueBook(ANN))
    actions = ActionRunner(
        task_text='',
        reader=reader,
        guard=SecretGuard(book=reader.book, find_trusted_hosts=list, on_trust=print, site_by_name={}),
        phone=None,
        ask_person=None,
        find_given_text=str,
    )
    actions._run = lambda action, view: asyncio.Event().wait()
    reader.dialog = SimpleNamespace(type=kind, message=message)
    view = PageView(url=page.url, text='', elements=[])
    outcome = await actions.run(action=AgentAction(do='click', on=1), view=view)
    assert outcome == f'the browser shows a window: {words}'
    actions.stalled.cancel()


async def test_continued_run_takes_its_own_tab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Человек открыл почту и велел идти дальше: прогон берёт свою вкладку, а если её нет, свой адрес."""
    opened: list[str] = []

    async def goto(url: str, wait_until: str):
        opened.append(url)

    prepared: list[str] = []

    async def prepare(page: SnapshotPage):
        prepared.append(page.url)

    monkeypatch.setattr('antidetect.ai.service.TabCast.prepare', prepare)
    own = SnapshotPage(url='https://shop.example/cart')
    session = SimpleNamespace(
        context=FakeContext(own, SnapshotPage(url='https://mail.example/')),
        pages_by_run_id={'r1': [own]},
        plan=SimpleNamespace(headless=True),
    )
    service = AiService(ProfileManager(tmp_path))
    run = AiRun(
        run_id='r1',
        task_id='t1',
        profile_id='p1',
        profile_name='ann',
        model='m',
        last_url='https://shop.example/cart?user={email}',
    )
    book = ValueBook({'email': 'ann@mail.example'})
    reader = await service._open_reader(run=run, session=session, book=book)
    assert reader.page is own
    own.is_gone = True
    empty = SnapshotPage(url='about:blank')
    empty.goto = goto
    session.context.pages.append(empty)
    reader = await service._open_reader(run=run, session=session, book=book)
    assert reader.page is empty
    assert opened == ['https://shop.example/cart?user=ann@mail.example']
    # Первый кадр берут до сайта: на занятой вкладке он остановил бы её скрипты на 100 мс.
    assert prepared == ['about:blank']
    assert session.pages_by_run_id['r1'] == [empty]


class NewTabRequest:
    """Первый запрос новой вкладки: фрейма у него ещё нет."""

    url = 'https://shop.example/invoice'
    method = 'GET'
    resource_type = 'document'

    @property
    def frame(self) -> None:
        raise PlaywrightError('Frame for this navigation request is not available')


async def test_mail_of_person_does_not_hold_run():
    """Почта в соседней вкладке без конца опрашивает сервер: ход прогона и ответ на его нажатие её не ждут."""
    own = SnapshotPage('- button "Send" [ref=e1] [box=0,0,90,30]', url='https://mail.example/new')
    mail = SnapshotPage(url='https://mail.example/')
    reader = make_reader(own, mail)
    reader.settle_interval_s = 0.02
    reader.watch.poll_s = 0.01
    add_request = reader.context.handler_by_event['request']

    def ask(page: SnapshotPage):
        frame = SimpleNamespace(page=page, parent_frame=None)
        add_request(Mock(url='https://mail.example/sync', method='POST', resource_type='fetch', frame=frame))

    async def poll():
        while True:
            ask(mail)
            await asyncio.sleep(0.01)

    polling = asyncio.create_task(poll())
    reader.watch.start_press('mail.example')
    await asyncio.sleep(0.05)
    await asyncio.wait_for(reader.settle(), timeout=1.0)
    await asyncio.wait_for(reader.watch.wait_answer(), timeout=1.0)
    assert not reader.watch.is_loading()
    ask(own)
    assert reader.watch.is_sending()
    polling.cancel()


def test_first_request_of_new_tab_is_awaited():
    """Ссылка открывает вкладку: у первого её запроса фрейма ещё нет, но он от задачи."""
    reader = make_reader(SnapshotPage())
    reader.context.handler_by_event['request'](NewTabRequest())
    assert reader.watch.is_loading()


@pytest.mark.parametrize(('others', 'place'), [
    ([], (-1, 0)),
    ([(180.0, 200.0, 14.0, 14.0)], (0, -1)),
])
def test_number_stands_beside_its_check_box(others: list, place: tuple[int, int]):
    """Номер закрывал саму галочку: модель не видела, что она стоит, и снимала её."""
    output = io.BytesIO()
    Image.new('RGB', (1000, 800), 'white').save(output, 'PNG')
    picture = PagePicture(screenshot=output.getvalue(), pixel_ratio=1.0)
    box = (200.0, 200.0, 14.0, 14.0)
    picture.add_number(PageElement(29, 'e1', 'icon', '', '', '', (), (), box), others=others)
    pink = [
        (x, y)
        for x in range(150, 260)
        for y in range(150, 260)
        if picture.image.getpixel((x, y))[1] == 0
    ]
    assert pink
    assert not any(200 < x < 214 and 200 < y < 214 for x, y in pink)
    left, top = min(x for x, _ in pink), min(y for _, y in pink)
    assert (left < 200, top < 200) == (place[0] < 0, place[1] < 0)


@pytest.mark.parametrize(('title', 'line'), [
    ('Example Domain', 'Title: Example Domain\n'),
    ('Kq7-violet is your password', 'Title: {pw} is your password\n'),
    # Вкладка без заголовка, Chrome подставляет адрес.
    ('shop.example/item/3', ''),
    ('', ''),
])
async def test_title_of_tab_is_shown(title: str, line: str):
    """«Скажи заголовок страницы»: он есть у вкладки, а в тексте страницы его может не быть."""
    book = ValueBook({'pw': 'Kq7-violet'}, secret_names=['pw'])
    reader = PageReader(context=None, page=SnapshotPage(), book=book)
    target = {'targetInfo': {'title': title, 'url': 'https://shop.example/item/3'}}
    assert await reader._read_title(SimpleNamespace(send=AsyncMock(return_value=target))) == line


async def test_password_on_a_page_is_covered():
    """Пароль в тексте, кнопке и поле не виден модели ни в строках, ни на снимке, остальное видно."""
    book = ValueBook({'pw': 'Kq7-violet', 'name': 'Ann'}, secret_names=['pw'])
    reader = PageReader(context=None, page=SnapshotPage(SECRET_SNAPSHOT), book=book)
    elements = await reader.read_elements()
    text = reader._generate_text(elements=elements, height=800.0)
    assert 'Kq7' not in text
    assert 'typed by hand' not in text
    assert 'Your new password is {pw}' in text
    assert 'Hello Ann' in text
    assert 'combobox "Token type" = "Bearer"' in text
    assert sorted(box[1] for box in reader.secret_boxes) == [20.0, 60.0, 100.0, 140.0]

    output = io.BytesIO()
    Image.new('RGB', (1000, 800), 'white').save(output, 'PNG')
    picture = PagePicture(screenshot=output.getvalue(), pixel_ratio=1.0)
    reader._mark_picture(picture=picture, elements=elements, secret_boxes=reader.secret_boxes)
    colors = [picture.image.getpixel((15, y)) for y in (35, 75, 115, 155, 195, 235)]
    assert colors == [(128, 128, 128)] * 4 + [(255, 255, 255)] * 2


async def test_secret_beside_scroll_bar_is_covered():
    """Снимок шире страницы на полосу прокрутки: пароль у правого края закрашен весь, а не со второй буквы."""
    output = io.BytesIO()
    screen = Image.new('RGB', (1920, 950), 'white')
    screen.paste('black', (1655, 33, 1795, 57))
    screen.save(output, 'PNG')
    session = SimpleNamespace(
        send=AsyncMock(
            return_value={
                'visualViewport': {'clientWidth': 1897},
                'cssVisualViewport': {'clientWidth': 1264.67},
                'data': base64.b64encode(output.getvalue()).decode(),
            },
        ),
    )
    picture = await make_reader(SnapshotPage())._take_picture(session)
    assert picture.size == (1000, 495)
    picture.cover((1100.0, 20.0, 100.0, 20.0))
    darkest, _ = picture.image.convert('L').getextrema()
    assert darkest == 128
