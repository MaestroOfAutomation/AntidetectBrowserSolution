import asyncio
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from antidetect.ai.actions import ActionRunner
from antidetect.ai.made_up import MadeUpBook
from antidetect.ai.origin_check import OriginCheck
from antidetect.ai.structures import (
    AgentAction,
    AiRun,
    EntryKind,
    FieldTraits,
    PageElement,
    PageView,
    RunEntry,
)
from antidetect.ai.value_book import ValueBook
from tests.test_ai_agent import (
    LOGIN_VIEW,
    StubField,
    StubModel,
    make_agent,
    make_field_actions,
)

TASK = (
    'Join the club at lollyland.example as Nora Lindqvist, born on 9 June 1996 in Köln. '
    'The company is Müller & Sons, 7 years without a claim, 8,000 miles a year. '
    'A table for two at 7 pm tomorrow, my phone is +49 151 23456789, the passport is AB 123456.'
)
SHORT_TASK = 'Join the club and name the company, a table for me and my family on Friday evening'
PAGE_TEXTS = ('Join the club', 'Name and phone', 'Born on', 'The company', 'Sizes: Small, Large')


def make_element(
    name: str,
    value: str = '',
    placeholder: str = '',
    role: str = 'textbox',
) -> PageElement:
    """Поле или надпись страницы."""
    return PageElement(1, 'e1', role, name, value, '', (), (), (0.0, 0.0, 90.0, 30.0), placeholder)


def make_view(
    *elements: PageElement,
    url: str = 'https://lollyland.example/join',
    texts: tuple[str, ...] = PAGE_TEXTS,
) -> PageView:
    """Страница с надписями и полями."""
    labels = [make_element(text, role='text') for text in texts]

    return PageView(url=url, text='', elements=[*labels, *elements])


class FormFiller:
    """
    Набор текстов в поля, как его видит книга выдуманного.
    """

    def __init__(self, task: str = TASK, notes: str = '', values: dict[str, str] | None = None):
        self.origin = OriginCheck(book=ValueBook(values or {}), find_given_text=lambda: task)
        self.book = MadeUpBook(self.origin)
        self.book.find_shown_text = lambda: notes

    def see(self, view: PageView):
        """Показать страницу."""
        self.origin.follow(view)
        self.book.follow(view)

    def type_text(
        self,
        text: str,
        element: PageElement,
        view: PageView | None = None,
        **traits: str | bool | int,
    ):
        """Набрать текст в поле страницы."""
        view = view or make_view(element)
        self.see(view)
        self.book.keep(
            text=text,
            element=element,
            traits=FieldTraits(**{'kind': 'text', 'max_length': -1} | traits),
            view=view,
        )
        self.origin.keep(text)

    @property
    def answers(self) -> list[tuple[str, str]]:
        """Поля и тексты, которых нет в задаче."""
        return [(value.field_name, value.text) for value in self.book.values]


@pytest.mark.parametrize('text', [
    'Nora', 'LINDQVIST', 'nora lindqvist', 'Lindqvist, Nora', 'N. Lindqvist',
    '09.06.1996', '9.06', '06/09', '1996-06-09', '9 Jun 1996', '09/06/96', '1996', 'June', '9. Juni 1996',
    '+4915123456789', '0151 23456789', '15123456789', '151',
    '8000', '8.000', '8,000 miles', '8000 miles per year',
    'Koeln', 'KÖLN', 'Mueller', 'Muller and Sons', 'AB123456', 'ab-123456',
    '2', '19:00', '7:00 PM', '7 years, no claims',
    f'{datetime.now().astimezone() + timedelta(days=1):%d.%m.%Y}',
    str(datetime.now().astimezone().year - 1996),
    'Large',
])
def test_given_text_in_another_form(text: str):
    """Имя, дата, телефон, число из задачи в другой записи и слово со страницы выдумкой не считаются."""
    form = FormFiller()
    form.type_text(text, make_element('Answer'))
    assert not form.answers


@pytest.mark.parametrize(('task', 'text'), [
    ('Зарегистрируй Алексея Щербакова из Москвы, 5 марта 1990', 'Aleksey Shcherbakov'),
    ('Зарегистрируй: Алексей Щербаков, Москва, 5 марта 1990', 'Alexey'),
    ('Зарегистрируй: Алексей Щербаков, Москва, 5 марта 1990', 'Moskva'),
    ('Зарегистрируй: Алексей Щербаков, Москва, 5 марта 1990', '05.03.1990'),
    ('Зарегистрируй: Алексей Щербаков, Москва, 5 марта 1990', 'March 5, 1990'),
    ('Register Dmitri Orlov', 'Дмитрий Орлов'),
    ('Напиши, что приду сегодня в семь', '19:00'),
    ('订一张去北京的机票', '北京'),
    ('Call me at +447700900123', '+44'),
    ('Born on 9 June 1996', '09061996'),
    ('Born on 9 June 1996', '960609'),
])
def test_given_text_in_other_letters(task: str, text: str):
    """Имя кириллицей в задаче и латиницей в форме: это слова человека."""
    form = FormFiller(task=task)
    form.type_text(text, make_element('Answer'))
    assert not form.answers


@pytest.mark.parametrize(('text', 'label', 'traits'), [
    ('Strawberry', 'Favourite flavour*', {}),
    ('M', 'Size', {}),
    ('A3', 'Seat', {}),
    ('250', 'Voluntary excess', {}),
    ('01/02/1985', 'Date of birth', {}),
    ('Nora Smith', 'Name', {}),
    ('50667', 'Postcode', {}),
    ('SAVE10', 'Promo code', {}),
    ('nora.lindqvist', 'User name', {}),
    ('noralindqvist96', 'Name on the site', {'purpose': 'username'}),
    ('Nora-1996!', 'Password', {'kind': 'password'}),
    ('nora7@club.example', 'Email', {}),
    ('I love sweets and I am a member of three other clubs.', 'Why do you want to join?', {}),
])
def test_answer_of_ai_is_kept(text: str, label: str, traits: dict[str, str]):
    """Чего человек не говорил, он видит вместе с полем, логин из своего имени и пароль тоже."""
    form = FormFiller()
    form.type_text(text, make_element(label), **traits)
    value = form.book.values[0]
    assert (value.field_name, value.text) == (label.strip('*'), text)
    assert value.host == 'lollyland.example'
    assert not value.is_maybe_given


@pytest.mark.parametrize(('element', 'traits'), [
    (make_element('', role='searchbox'), {}),
    (make_element('Products'), {'is_search': True}),
    (make_element('Search the shop'), {}),
    (make_element('', placeholder='What are you looking for?'), {}),
    (make_element('Was suchst du?'), {}),
    (make_element('Найти товар'), {}),
    (make_element('Code from the text message'), {}),
    (make_element('Digit 1'), {'max_length': 1}),
    (make_element('Type the characters you see in the picture'), {}),
])
def test_search_and_code_are_no_answers(element: PageElement, traits: dict[str, bool | int]):
    """Поисковый запрос, код из сообщения и буквы с картинки ИИ набирает сам по праву."""
    form = FormFiller()
    form.type_text('red sofa', element, **traits)
    assert not form.answers


def test_search_is_known_by_address():
    """Поле поиска ничем себя не выдало, но адрес следующей страницы назвал его текст запросом."""
    form = FormFiller()
    form.type_text('red sofa', make_element('Goods'))
    assert form.answers == [('Goods', 'red sofa')]

    form.see(make_view(url='https://lollyland.example/list?page=1&q=red+sofa'))
    assert not form.answers


@pytest.mark.parametrize(('task', 'text', 'texts'), [
    ('Buy a green lamp on laden.example', 'Grün', ('Farbe', 'Weiter', 'In den Warenkorb')),
    ('Купи синий iPhone 17 Pro Max Plus на laden.example', 'Blue', ('iPhone 17 Pro', 'Max', 'Plus', 'Colour')),
    (SHORT_TASK, '3', PAGE_TEXTS),
    (SHORT_TASK, '20:30', PAGE_TEXTS),
    (SHORT_TASK, f'{datetime.now().astimezone() + timedelta(days=9):%Y-%m-%d}', PAGE_TEXTS),
    ('Join the club and name the company: I am from the United Kingdom', 'UK', PAGE_TEXTS),
    ('Join the club and name the company, I am 165 cm tall', '1.65 m', PAGE_TEXTS),
])
def test_text_can_be_words_of_person(task: str, text: str, texts: tuple[str, ...]):
    """Перевод, «я с женой и сыном», «в следующую пятницу»: код не знает точно и говорит об этом."""
    form = FormFiller(task=task)
    element = make_element('Answer')
    form.type_text(text, element, view=make_view(element, url='https://laden.example/', texts=texts))
    assert [value.is_maybe_given for value in form.book.values] == [True]


@pytest.mark.parametrize(('notes', 'answers'), [
    ('Flavour is always Strawberry', []),
    ('1. Open the form. 2. The date is D.M.', [('Flavour', 'Strawberry')]),
])
def test_notes_of_task_are_known(notes: str, answers: list[tuple[str, str]]):
    """Записка, что вкус всегда клубничный, это слова, которые человек видел."""
    form = FormFiller(notes=notes)
    form.type_text('Strawberry', make_element('Flavour'))
    assert form.answers == answers


def test_corrected_answer_replaces_old_one():
    """Поле набрали заново: в итогах последнее, а слово из задачи убирает выдумку."""
    form = FormFiller()
    form.type_text('Pink', make_element('Colour'))
    form.type_text('Blue', make_element('Colour', value='Pink'))
    form.type_text('Pink', make_element('Colour', value='Blue'))
    form.type_text('Kq7-violet', make_element('Password'), kind='password')
    form.type_text('Kq7-violet!', make_element('Password', value='••••'), kind='password')
    assert form.answers == [('Colour', 'Pink'), ('Password', 'Kq7-violet!')]

    form.type_text('Nora', make_element('Colour', value='Pink'))
    assert form.answers == [('Password', 'Kq7-violet!')]


def test_same_field_of_another_person_stays():
    """Два ребёнка в анкете, у обоих поле «Name»: видны оба имени."""
    form = FormFiller()
    form.type_text('Mia', make_element('Name'))
    form.type_text('Leo', make_element('Name'))
    assert form.answers == [('Name', 'Mia'), ('Name', 'Leo')]


def test_page_repeats_answer_of_ai():
    """Сайт благодарит за Strawberry: на другом сайте это слово всё ещё выдумано."""
    form = FormFiller()
    form.type_text('Strawberry', make_element('Flavour'))
    form.see(make_view(texts=('Thank you, Strawberry it is!',)))
    other = make_element('Taste')
    form.type_text('strawberry', other, view=make_view(other, url='https://sweets.example/'))
    assert form.answers == [('Flavour', 'Strawberry'), ('Taste', 'strawberry')]


@pytest.mark.parametrize(('text', 'line', 'answers'), [
    ('Lon', 'London, United Kingdom', [('City', 'London, United Kingdom')]),
    ('Koe', 'Köln, Germany', []),
    ('Lon', 'Next', [('City', 'Lon')]),
    ('M', 'My account', [('City', 'M')]),
])
def test_line_of_list_takes_place(text: str, line: str, answers: list[tuple[str, str]]):
    """Начало слова набрано ради подсказки: в итогах город целиком, город из задачи не помечен."""
    form = FormFiller()
    form.type_text(text, make_element('City'))
    button = make_element(line, role='button')
    form.book.pick(button, view=make_view(button))
    assert form.answers == answers


@pytest.mark.parametrize(('role', 'url', 'answers'), [
    ('option', 'https://lollyland.example/join', [('City', 'Greater London')]),
    ('button', 'https://lollyland.example/join', [('City', 'Lon')]),
    ('button', 'https://lollyland.example/next', [('City', 'Lon')]),
])
def test_only_line_of_list_takes_place(role: str, url: str, answers: list[tuple[str, str]]):
    """У списка слово бывает и в середине строки. Кнопка следующей страницы с тем же словом не подсказка."""
    form = FormFiller()
    form.type_text('Lon', make_element('City'))
    line = make_element('Greater London', role=role)
    form.book.pick(line, view=make_view(line, url=url))
    assert form.answers == answers


@pytest.mark.parametrize(('kind', 'do', 'answers'), [
    ('text', 'type', [('Password', 'Strawberry')]),
    ('text', 'select', []),
])
async def test_typing_keeps_answers(kind: str, do: str, answers: list[tuple[str, str]]):
    """Действие «набрать» отмечает выдумку, «выбрать из списка» с тем же набором нет."""
    field = StubField(url='https://lollyland.example/')
    actions: ActionRunner = make_field_actions(field, answers=[], trusted_hosts=[], task_text=TASK)
    element = LOGIN_VIEW.element_by_number[2]
    traits = FieldTraits(kind=kind, max_length=-1)
    actions._fill_surely = lambda **_: asyncio.sleep(0, result=None)
    await actions._type_text(
        page=field,
        action=AgentAction(do=do, on=2, text='Strawberry'),
        view=LOGIN_VIEW,
        traits=traits,
    )
    assert element.name == 'Password'
    assert [(value.field_name, value.text) for value in actions.made_up.values] == answers


def test_run_keeps_answers_of_ai(tmp_path: Path):
    """Выдуманное лежит в файле прогона. Что ИИ предложил в вопросе, человек уже видел. Старый файл читается."""
    agent = make_agent(tmp_path, views=[LOGIN_VIEW], model=StubModel([]))
    agent.last_view = LOGIN_VIEW
    agent.add_entry(RunEntry(kind=EntryKind.QUESTION, text='Is Strawberry fine?', answers=('Yes', 'Take Lemon')))
    agent.add_entry(RunEntry(kind=EntryKind.PERSON, text='Yes'))
    for name, text in (('Flavour', 'Strawberry'), ('Taste', 'Lemon'), ('Colour', 'Pink')):
        agent.actions.made_up.keep(
            text=text,
            element=make_element(name),
            traits=FieldTraits(kind='text', max_length=-1),
            view=LOGIN_VIEW,
        )
    saved = agent.run.model_dump(mode='json')
    assert [value['text'] for value in saved['made_up_values']] == ['Pink']
    assert AiRun.model_validate(saved).made_up_values == agent.run.made_up_values

    del saved['made_up_values']
    assert AiRun.model_validate(saved).made_up_values == []


def test_answer_stays_in_run_that_goes_on(tmp_path: Path):
    """Прогон продолжен после остановки, страница показывает прежнюю клубнику: она всё ещё выдумана, пока её не назвал человек."""
    run = make_agent(tmp_path, views=[LOGIN_VIEW], model=StubModel([])).run
    form = FormFiller()
    form.type_text('Strawberry', make_element('Flavour'))
    run.made_up_values = form.book.values
    agent = make_agent(tmp_path, views=[LOGIN_VIEW], model=StubModel([]), run=run)
    agent.last_view = view = make_view(make_element('Flavour', value='Strawberry'))
    book = agent.actions.made_up
    traits = FieldTraits(kind='text', max_length=-1)
    agent.actions.origin.follow(view)
    for _ in range(2):
        book.keep(text='Strawberry', element=view.elements[-1], traits=traits, view=view)
        assert [value.text for value in agent.run.made_up_values] == ['Strawberry']

    agent.add_entry(RunEntry(kind=EntryKind.PERSON, text='Strawberry is right'))
    book.keep(text='Strawberry', element=view.elements[-1], traits=traits, view=view)
    assert not agent.run.made_up_values
