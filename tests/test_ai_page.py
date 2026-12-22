import io

import pytest
from PIL import Image

from antidetect.ai.page_reader import PageReader
from antidetect.ai.path import PathBook
from antidetect.ai.picture import PagePicture
from antidetect.ai.snapshot import SnapshotParser
from antidetect.ai.structures import ActionKind, AgentAction, PageElement, PageView, TaskPath
from antidetect.ai.value_book import ValueBook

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


def test_frame_moves_its_controls(element_by_name: dict[str, PageElement]):
    """Координаты внутри фрейма считаются от угла страницы."""
    assert element_by_name['Inside'].box[:2] == (16.0, 146.0)


def make_view(email: str = '', button: str = 'Continue', url: str = 'https://shop.example/signup') -> PageView:
    """Страница с полем почты и кнопкой."""
    elements = [
        PageElement(number, f'e{number}', role, name, value, '', (), (), (0.0, 0.0, 9.0, 9.0))
        for number, role, name, value in ((1, 'textbox', 'Email', email), (2, 'button', button, ''))
    ]

    return PageView(url=url, text='', elements=elements)


def make_path(actions: list[AgentAction], view: PageView, values: dict[str, str] = ANN) -> TaskPath:
    """Путь удачного прогона с одной страницей."""
    book = PathBook(path=TaskPath(), prompt=PROMPT, book=ValueBook(values))
    book.remember(view=view, actions=actions)

    return book.generate_path('r')


SIGN_UP = [
    AgentAction(do=ActionKind.TYPE, on=1, text='ann@mail.example'),
    AgentAction(do=ActionKind.TYPE, on=1, text='{password}'),
    AgentAction(do=ActionKind.CLICK, on=2),
]


def test_repeat_takes_the_values_of_its_profile():
    """Тот же экран у другого профиля: действия повторяются с его данными."""
    path = make_path(actions=SIGN_UP, view=make_view())
    turn = PathBook(path=path, prompt=PROMPT, book=ValueBook(BOB)).recall(make_view())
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
    assert PathBook(path=path, prompt=prompt, book=ValueBook(values)).recall(view) is None


def test_part_of_a_value_is_not_repeated():
    """Имя, набранное куском значения, для другого профиля неверно."""
    path = make_path(actions=[AgentAction(do=ActionKind.TYPE, on=1, text='ann')], view=make_view())
    assert PathBook(path=path, prompt=PROMPT, book=ValueBook(BOB)).recall(make_view()) is None


def test_click_by_a_value_is_not_repeated():
    """Кнопка со словом из значения выбрана ради него."""
    view = make_view(button='Express delivery')
    path = make_path(actions=[AgentAction(do=ActionKind.CLICK, on=2)], view=view)
    assert PathBook(path=path, prompt=PROMPT, book=ValueBook(BOB)).recall(view) is None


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
    """Вкладка с готовым снимком и серым экраном 1000 на 800."""

    url = 'https://shop.example/'

    def is_closed(self) -> bool:
        """Вкладка открыта."""
        return False

    async def aria_snapshot(self, mode: str, boxes: bool, timeout: float) -> str:
        """Строки страницы."""
        return SECRET_SNAPSHOT


@pytest.mark.parametrize(('others', 'place'), [
    ([], (-1, 0)),
    ([(180.0, 200.0, 14.0, 14.0)], (0, -1)),
])
def test_number_stands_beside_its_check_box(others: list, place: tuple[int, int]):
    """Номер закрывал саму галочку: модель не видела, что она стоит, и снимала её."""
    output = io.BytesIO()
    Image.new('RGB', (1000, 800), 'white').save(output, 'PNG')
    picture = PagePicture(screenshot=output.getvalue(), width=1000.0, height=800.0)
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


async def test_password_on_a_page_is_covered():
    """Пароль в тексте, кнопке и поле не виден модели ни в строках, ни на снимке, остальное видно."""
    book = ValueBook({'pw': 'Kq7-violet', 'name': 'Ann'}, secret_names=['pw'])
    reader = PageReader(context=None, page=SnapshotPage(), book=book)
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
    picture = PagePicture(screenshot=output.getvalue(), width=1000.0, height=800.0)
    reader._mark_picture(picture=picture, elements=elements, secret_boxes=reader.secret_boxes)
    colors = [picture.image.getpixel((15, y)) for y in (35, 75, 115, 155, 195, 235)]
    assert colors == [(128, 128, 128)] * 4 + [(255, 255, 255)] * 2
