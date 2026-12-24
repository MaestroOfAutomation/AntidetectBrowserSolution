import asyncio
import contextlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from antidetect.ai.actions import ActionError, ActionRunner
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
from tests.conftest import wait_until
from tests.test_ai_agent import (
    DONE,
    HOME_VIEW,
    LOGIN_VIEW,
    StubField,
    StubModel,
    make_agent,
    make_field_actions,
)
from tests.test_ai_fields import CodeRow

VALUES = {'email': 'ann@mail.example', 'mobile': '7700900123', 'mail password': 'Kq7-violet'}


def make_element(name: str, value: str = '', placeholder: str = '', role: str = 'textbox') -> PageElement:
    """Поле или надпись страницы."""
    return PageElement(1, 'e1', role, name, value, '', (), (), (0.0, 0.0, 90.0, 30.0), placeholder)


def find_refusal(
    check: OriginCheck,
    text: str,
    label: str = 'Email',
    kind: str = 'text',
    purpose: str = '',
) -> str | None:
    """Отказ печатать текст в поле."""
    return check.find_refusal(
        text=text,
        element=make_element(label),
        traits=FieldTraits(kind=kind, max_length=-1, purpose=purpose),
    )


@pytest.mark.parametrize(('text', 'orders', 'refusal'), [
    ('ines@mail.example', 'Sign up as Ines', 'this email is made up'),
    ('Write me at ines@mail.example', 'Send a message', 'this email is made up'),
    ('Ann@Mail.example', 'Sign up', None),
    ('ann+shop@mail.example', 'Sign up', None),
    ('bob@mail.example', 'Invite bob@mail.example.', None),
    ('x7@shop.example', 'Any address at @shop.example is mine', None),
    ('x7@shop.example', 'My address is ann@shop.example', 'this email is made up'),
    ('ines@mail.example', 'Sign up, make the rest up', None),
    ('ines@mail.example', 'Зарегистрируйся, почту придумай', None),
])
def test_email_comes_from_person(text: str, orders: str, refusal: str | None):
    """Выдуманный ящик чей-то: туда ушли бы письма и код. Без слов человека его не вводить."""
    check = OriginCheck(book=ValueBook(VALUES), find_given_text=lambda: orders)
    found = find_refusal(check, text=text)
    assert refusal is None if found is None else refusal in found and 'Write {email}, or ask the person' in found


@pytest.mark.parametrize(('text', 'label', 'kind', 'purpose', 'refusal'), [
    ('+49 151 23456789', 'Telefon', 'text', '', 'this phone number is made up'),
    ('+49 151 23456789', 'Contact', 'tel', 'tel-national', 'this phone number is made up'),
    ('+44 7700 900123', 'Phone', 'tel', '', None),
    # Цифровая клавиатура нужна и номеру заказа.
    ('4155550143', 'Order number', 'tel', '', None),
    ('Violet-42', 'Password', 'password', '', 'this password is made up'),
    ('Kq7-violet', 'Password', 'password', '', None),
    ('Violet-42', 'Nickname', 'text', '', None),
])
def test_phone_and_password_come_from_person(text: str, label: str, kind: str, purpose: str, refusal: str | None):
    """У задачи есть свой пароль и номер: выдуманные в эти поля не идут, другие поля модель заполняет сама."""
    check = OriginCheck(book=ValueBook(VALUES), find_given_text=str)
    found = find_refusal(check, text=text, label=label, kind=kind, purpose=purpose)
    assert refusal is None if found is None else refusal in found


@pytest.mark.parametrize(('purpose', 'is_refused'), [('new-password', False), ('current-password', True)])
def test_password_of_new_account(purpose: str, is_refused: bool):
    """Пароль новой учётке модель придумывает, а к старой не подбирает. Придуманный потом подходит и для входа."""
    check = OriginCheck(book=ValueBook({}), find_given_text=str)
    refusal = find_refusal(check, text='Violet-42', label='Password', kind='password', purpose=purpose)
    assert bool(refusal) is is_refused
    check.keep('Violet-42')
    assert not find_refusal(check, text='Violet-42', label='Password', kind='password', purpose='current-password')


def test_email_that_page_shows():
    """Адрес с открытой страницы не выдуман, а образец внутри пустого поля ничей."""
    check = OriginCheck(book=ValueBook({}), find_given_text=str)
    elements = [
        make_element('name@sample.example'),
        make_element('Email', value='kim@mail.example'),
        make_element('Demo login: demo@shop.example', role='text'),
    ]
    check.follow(PageView(url='https://shop.example/', text='', elements=elements))
    assert find_refusal(check, text='name@sample.example') == (
        'nothing is typed: this email is made up, the person has not given it. Ask the person for the right one'
    )
    assert not find_refusal(check, text='kim@mail.example')
    assert not find_refusal(check, text='demo@shop.example')


@pytest.mark.parametrize(('host', 'is_own'), [('account.mail.example', True), ('shop.example', False), ('notmail.example', False)])
async def test_login_of_new_mailbox(host: str, is_own: bool):
    """Модель завела ящик и входит в него: имя она там уже вводила. Имя «Ines» в анкете магазина ящика не даёт."""
    field = StubField(url=f'https://{host}/')
    actions = make_field_actions(field, answers=[], trusted_hosts=[], task_text='')
    view = LOGIN_VIEW._replace(url=field.url)
    email = AgentAction(do='type', on=1, text='ines@mail.example')
    with pytest.raises(ActionError, match='this email is made up'):
        await actions.run(email, view=view)
    await actions.run(AgentAction(do='type', on=1, text='Ines'), view=view)
    with contextlib.nullcontext() if is_own else pytest.raises(ActionError, match='this email is made up'):
        await actions.run(email, view=view)
    assert field.given == ['Ines', 'ines@mail.example'][:1 + is_own]


async def test_person_says_which_email():
    """После отказа модель спрашивает, и с любым ответом человека она идёт дальше: второй раз её не держат."""
    field = StubField(url='https://shop.example/')
    actions = make_field_actions(field, answers=[], trusted_hosts=[], task_text='')
    actions.ask_person = lambda question: asyncio.sleep(0, result='Whatever you like')
    action = AgentAction(do='type', on=1, text='ines@mail.example')
    # Вопрос о другом ничего не разрешает.
    await actions.run(AgentAction(do='ask', text='Solve the captcha, please'), view=LOGIN_VIEW)
    for _ in range(2):
        with pytest.raises(ActionError, match='this email is made up'):
            await actions.run(action, view=LOGIN_VIEW)
    assert not field.given
    await actions.run(AgentAction(do='ask', text='Which email?'), view=LOGIN_VIEW)
    await actions.run(action, view=LOGIN_VIEW)
    assert field.given == ['ines@mail.example']


def make_phone(actions: ActionRunner, code: str) -> SimpleNamespace:
    """Арендованный номер, SMS на который приходит при вводе {code}."""
    async def prepare(text: str, ask_person) -> str:
        if text == '{code}':
            actions.book.text_by_name['code'] = code

        return ''

    return SimpleNamespace(prepare=prepare, mark_number=str, mark_code=str, names={'code'}, code_names=['code'])


@pytest.mark.parametrize(('words', 'sent'), [('Your number', ['9214']), ('Your mail code is 48 21', ['4821'])])
async def test_made_up_code_by_digits(words: str, sent: list[str]):
    """SMS ещё не пришло, а модель набрала свой код по цифре: последняя цифра в поле не встала, и на сайт он не ушёл."""
    row = CodeRow('', is_led=True)
    actions = make_field_actions(row, answers=[], trusted_hosts=[], task_text='')
    actions.phone = make_phone(actions, code='9214')
    actions._locate = lambda action, **_: asyncio.sleep(0, result=row.get_field(action.on - 1))
    cells = [make_element('')._replace(number=number, ref=f'e{number}') for number in range(1, 5)]
    view = PageView(url=row.url, text='', elements=[*cells, make_element(words, role='text')._replace(number=None)])
    digits = [AgentAction(do='type', on=number, text=digit) for number, digit in enumerate('4821', 1)]
    for digit in digits[:3]:
        assert await actions.run(digit, view=view) == 'ok'
    is_known = sent == ['4821']
    with contextlib.nullcontext() if is_known else pytest.raises(ActionError, match='this code is made up. Type {code} into'):
        await actions.run(digits[3], view=view)
    if not is_known:
        assert not row.sent
        await actions.run(AgentAction(do='type', on=1, text='{code}'), view=view)
    assert row.sent == sent


@pytest.mark.parametrize(('label', 'purpose', 'text', 'is_stopped'), [
    ('Code from the text message', '', '4821', True),
    ('Код из SMS', '', '482193', True),
    ('', 'one-time-code', '4821', True),
    ('Postal code', '', '10115', False),
    ('Promo code', '', 'SPRING', False),
    ('Miles a year', '', '14500', False),
])
async def test_made_up_code_in_one_field(label: str, purpose: str, text: str, is_stopped: bool):
    """Код из SMS модель знать не может. Индекс, промокод и другие числа она вводит как раньше, а повтор значит, что так и надо."""
    field = StubField(url='https://shop.example/')
    field.traits = ['text', -1, purpose]
    actions = make_field_actions(field, answers=[], trusted_hosts=[], task_text='')
    actions.phone = make_phone(actions, code='9214')
    view = PageView(url=field.url, text='', elements=[make_element(label)])
    typing = AgentAction(do='type', on=1, text=text)
    with pytest.raises(ActionError, match='this code is made up') if is_stopped else contextlib.nullcontext():
        await actions.run(typing, view=view)
    assert field.given == [text] * (not is_stopped)
    if is_stopped:
        await actions.run(typing, view=view)
    assert field.given == [text]


async def test_name_that_task_does_not_have():
    """«+49{mobile}» в задаче без такого значения ушло бы на сайт буквами. Фигурные скобки самого текста пройдут."""
    field = StubField(url='https://shop.example/')
    actions = make_field_actions(field, answers=[], trusted_hosts=[], task_text='')
    action = AgentAction(do='type', on=1, text='+49{mobile}')
    with pytest.raises(ActionError, match=r'the task has \{email}, \{password}, not \{mobile}'):
        await actions.run(action, view=LOGIN_VIEW)
    assert not field.given
    await actions.run(action, view=LOGIN_VIEW)
    assert field.given == ['+49{mobile}']


async def test_question_about_known_password(tmp_path: Path):
    """Модель пароля не видит и спрашивает его у человека, а он в задаче: ответ она получает сама, человек спокоен."""
    question = {'seen': 'A login form', 'actions': [{'do': 'ask', 'text': 'What is the password?'}]}
    model = StubModel([question, question, DONE])
    agent = make_agent(tmp_path, views=[HOME_VIEW], model=model)
    work = asyncio.create_task(agent.work())
    await wait_until(lambda: agent.answer is not None, 'no question')
    # Второй такой же вопрос идёт к человеку: сайт мог не принять пароль.
    assert agent.run.turn_count == 2
    assert 'ask What is the password? -> did not work: the person is not asked: the browser keeps {password}' in model.questions[1]
    agent.answer.set_result('It is on the note')
    await asyncio.wait_for(work, timeout=5.0)
    assert [entry.kind for entry in agent.run.entries].count(EntryKind.QUESTION) == 1


async def test_secret_value_is_there_for_model(tmp_path: Path):
    """«{password} is secret» модели читали как «пароль не дали» и придумывали свой."""
    model = StubModel([DONE])
    agent = make_agent(tmp_path, views=[HOME_VIEW], model=model)
    await agent.work()
    assert '{password}: the browser keeps it, write {password} and it is typed' in model.questions[0]
    assert 'Write the name, such as {email}, for a field' in agent._generate_prompt()
    agent.book.text_by_name.clear()
    # Имени из примера в задаче без значений взяться неоткуда.
    assert '{email}' not in agent._generate_prompt()
    assert '{mobile}' not in agent._generate_prompt()


async def test_continued_run_knows_its_login(tmp_path: Path):
    """Прогон придумал пароль и записал его, человек велел войти снова: пароль свой, а не чужой."""
    run = AiRun(
        task_id='t',
        profile_id='p',
        profile_name='ann',
        model='stub',
        entries=[RunEntry(kind=EntryKind.PERSON, text='Sign up')],
        result_by_name={'password': 'Violet-42'},
    )
    agent = make_agent(tmp_path, views=[HOME_VIEW], model=StubModel([]), run=run)
    assert not find_refusal(agent.actions.origin, text='Violet-42', label='Password', kind='password')
