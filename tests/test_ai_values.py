import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from antidetect.abs_install import AbsInstallation
from antidetect.ai.model import ModelError
from antidetect.ai.profile_maker import NewProfilesError, ProfileMaker
from antidetect.ai.service import AiService, AiUnavailableError
from antidetect.ai.structures import (
    AiRun,
    AiTask,
    EntryKind,
    LineFormat,
    ModelReply,
    NewProfiles,
    RunEntry,
    RunStatus,
    ValueKind,
    ValueSource,
)
from antidetect.ai.typing_check import TypingCheck
from antidetect.ai.value_book import ValueBook
from antidetect.ai.value_lists import ValueListError, ValueLists
from antidetect.ai.value_maker import PasswordMaker, ValueMaker
from antidetect.browser import ChromeSetup
from antidetect.manager import ProfileManager
from antidetect.proxy_family import ProxyFamilies
from antidetect.structures import (
    AiSource,
    BrowserKind,
    FingerprintPlatform,
    Profile,
)
from tests.family_tools import add_children, add_parent

WHOLE = LineFormat(separator='', part_count=1)


class StubModel:
    """Модель с записанными ответами."""

    def __init__(self, answers: list[str]):
        self.model: str = 'stub'
        self.answers: list[str] = answers
        self.questions: list[str] = []

    async def ask(self, prompt: str, text: str, picture: bytes | None = None) -> ModelReply:
        """Отдаёт следующий ответ."""
        self.questions.append(text)

        return ModelReply(text=self.answers.pop(0), cost_usd=0.001)


def make_answer(*addresses: str) -> str:
    """Ответ с наборами значений."""
    return json.dumps({'sets': [{'address': address} for address in addresses]})


@pytest.fixture
def service(tmp_path: Path) -> AiService:
    """Служба с пустой папкой данных."""
    return AiService(ProfileManager(tmp_path / 'data'))


def test_line_is_taken_once(tmp_path: Path):
    """Взятая строка уходит из файла, ненужная возвращается наверх один раз."""
    lists = ValueLists(tmp_path)
    (tmp_path / 'emails.txt').write_text('\ufeffann@mail.example\r\n\r\nbob@mail.example\r\n', encoding='utf-8')
    assert lists.take('emails', parts=[0], line_format=WHOLE) == 'ann@mail.example'
    assert lists.read('emails') == ['bob@mail.example']
    lists.put_back('emails', 'ann@mail.example')
    lists.put_back('emails', 'ann@mail.example')
    assert lists.read('emails') == ['ann@mail.example', 'bob@mail.example']
    lists.save('emails', [])
    with pytest.raises(ValueListError, match='no fitting line left'):
        lists.take('emails', parts=[0], line_format=WHOLE)


@pytest.mark.parametrize('name', ['../profiles', 'a/b', '', '.hidden', 'x' * 61, 'emails ', 'emails.', 'nul', 'Com1'])
def test_list_name_works_on_every_system(tmp_path: Path, name: str):
    """Имя списка не уводит из папки, не совпадает с устройством Windows и не теряет там свой конец."""
    with pytest.raises(ValueListError):
        ValueLists(tmp_path).save(name, ['x'])
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(('file_name', 'name'), [
    ('Emails.txt', 'emails'),
    ('Й.txt', '\u0438\u0306'),
    ('emails (1).txt', 'emails (1)'),
])
def test_list_of_another_program_is_found(tmp_path: Path, file_name: str, name: str):
    """Файл положила другая программа: Мак и Windows не различают регистр и вид буквы «й», строки целы."""
    lists = ValueLists(tmp_path)
    (tmp_path / file_name).write_text('ann@mail.example\n', encoding='utf-8')
    assert lists.read(lists.find_name(name)) == lists.read(name) == ['ann@mail.example']
    assert lists.take(name, parts=[0], line_format=WHOLE) == 'ann@mail.example'
    assert [path.name for path in tmp_path.iterdir()] == [file_name]


@pytest.mark.parametrize('encoding', ['utf-8', 'utf-8-sig', 'utf-16', 'cp1251'])
def test_list_of_windows_notepad(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, encoding: str):
    """Блокнот сохранил список в ANSI, в «Юникоде» или с меткой: строки читаются такими, какие они есть."""
    monkeypatch.setattr('locale.getencoding', lambda: 'cp1251')
    lists = ValueLists(tmp_path)
    (tmp_path / 'names.txt').write_bytes('Анна\r\nБорис\r\n'.encode(encoding))
    assert lists.find_problem('names') is None
    assert lists.take('names', parts=[0], line_format=WHOLE) == 'Анна'
    assert (tmp_path / 'names.txt').read_text(encoding='utf-8') == 'Борис\n'


def test_list_in_foreign_letters_stays_as_it_is(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Файл из Windows на Маке: букв не угадать, поэтому строк нет, а сам файл не затирается."""
    monkeypatch.setattr('locale.getencoding', lambda: 'utf-8')
    lists = ValueLists(tmp_path)
    content = 'Анна\r\n'.encode('cp1251')
    (tmp_path / 'names.txt').write_bytes(content)
    assert lists.read('names') == []
    assert lists.find_problem('names') == 'The letters of the list names cannot be read: save its file as UTF-8'
    with pytest.raises(ValueListError, match='save its file as UTF-8'):
        lists.save('names', ['Ann'])
    assert (tmp_path / 'names.txt').read_bytes() == content


@pytest.mark.parametrize(('lines', 'line_format'), [
    ([], WHOLE),
    (['ann@mail.example', 'bob@mail.example'], WHOLE),
    (['ann@mail.example:pw', 'bob@mail.example:p:w', 'eve@mail.example:pw'], LineFormat(':', 2)),
    (['ann@mail.example;pass:word', 'bob@mail.example;word'], LineFormat(';', 2)),
    (['ann@mail.example:pw:rec@mail.example', 'bob@mail.example:pw:rec2@mail.example'], LineFormat(':', 3)),
    (['https://shop.example/a:b'], WHOLE),
])
def test_format_of_a_list(lines: list[str], line_format: LineFormat):
    """Формат берётся по большинству строк: двоеточие внутри пароля его не меняет."""
    assert ValueLists.determine_format(lines) == line_format


def test_last_line_keeps_the_format_of_the_list(tmp_path: Path):
    """Осталась одна строка с двоеточием в пароле и одна без пароля: первая цела, вторая не берётся."""
    lists = ValueLists(tmp_path)
    lists.save('emails', ['bob@mail.example', 'ann@mail.example:p:w1'])
    line = lists.take('emails', parts=[1, 2], line_format=LineFormat(':', 2))
    assert [lists.get_part(line, part, LineFormat(':', 2)) for part in (1, 2)] == ['ann@mail.example', 'p:w1']
    with pytest.raises(ValueListError):
        lists.take('emails', parts=[1, 2], line_format=LineFormat(':', 2))
    assert lists.read('emails') == ['bob@mail.example']


@pytest.mark.parametrize(('name', 'is_secret'), [
    ('pass', True),
    ('mail pass', True),
    ('mail_pass', True),
    ('pwd', True),
    ('passcode', True),
    ('пароль', True),
    ('pass1', True),
    ('pw', True),
    ('pin1', True),
    ('2fa', True),
    ('private key', True),
    ('seed phrase', True),
    ('пин', True),
    ('ключ', True),
    ('passport', False),
    ('key words', False),
    ('ключевые слова', False),
    ('compass', False),
    ('shipping', False),
])
def test_names_of_secrets(name: str, is_secret: bool):
    """Пароль под любым обычным именем не уходит модели, а паспорт и адрес ей нужны."""
    assert ValueBook.is_secret_name(name) is is_secret


def test_made_password_is_secret_under_any_name():
    """Пароль, который сделала программа, не уходит модели и под именем {login2}."""
    book = ValueBook({'login2': 'Kq7-violet', 'city': 'London'}, secret_names=['login2'])
    assert book.hide('Kq7-violet in London') == '{login2} in London'


def test_pin_is_no_part_of_a_number():
    """PIN закрывается сам по себе, но не внутри цены или номера заказа."""
    book = ValueBook({'pin': '1234', 'a\\pin2': '98 76'})
    assert book.hide('PIN 1234, 12-34, order 551234, $1234567') == 'PIN {pin}, {pin}, order 551234, $1234567'
    assert book.hide('9876') == '{a\\pin2}'


def test_mail_copy_is_no_secret_field():
    """Поле «Cc» письма видно модели, значение {cc} нет."""
    assert not ValueBook.is_secret_field('Cc')
    assert ValueBook.is_secret_name('cc')
    assert ValueBook.is_card_name('cc')


@pytest.mark.parametrize(('shortest', 'longest', 'symbols'), [(16, 16, '!#%*-_.'), (8, 10, ''), (20, 6, '€')])
def test_password_fits_strict_sites(shortest: int, longest: int, symbols: str):
    """Есть строчная, заглавная и цифра, длина в границах при любом их порядке, символы только из выбранных."""
    source = ValueSource(kind=ValueKind.PASSWORD, length=shortest, max_length=longest, symbols=symbols)
    passwords = [PasswordMaker.make(source) for _ in range(200)]
    assert {len(password) for password in passwords} == set(range(min(shortest, longest), max(shortest, longest) + 1))
    for password in passwords:
        assert any(letter.islower() for letter in password)
        assert any(letter.isupper() for letter in password)
        assert any(letter.isdigit() for letter in password)
        assert password[0].isalpha()
        assert bool(set(password) & set(symbols)) is bool(symbols)
        assert all((letter.isascii() and letter.isalnum()) or letter in symbols for letter in password)


@pytest.mark.parametrize(('raw_source', 'expected'), [
    ({'length': 14, 'has_symbols': True}, (14, 14, '!#%*-_.')),
    ({'length': 20, 'has_symbols': False}, (20, 20, '')),
    ({'length': 8, 'max_length': 12, 'symbols': '@', 'has_symbols': False}, (8, 12, '@')),
    ({}, (12, 16, '!#%*-_.')),
])
def test_password_of_3_1_0_stays_the_same(raw_source: dict, expected: tuple):
    """Задача из 3.1.0 с точной длиной и выключателем символов делает такие же пароли, как раньше."""
    source = ValueSource.model_validate(raw_source)
    assert (source.length, source.max_length, source.symbols) == expected


async def test_used_value_is_not_made_again():
    """Модель повторила старый адрес: берётся другой, а пароль в вопрос не попадает."""
    model = StubModel(['no json', make_answer('1 Old Road'), make_answer('1 Old Road', '7 New Lane')])
    maker = ValueMaker(model)
    made = await maker.make(
        wish_by_name={'address': 'A home in London'},
        book=ValueBook({'name': 'Ann Lee', 'password': 'Kq7-violet'}),
        list_used_texts=lambda: ['1 Old Road'],
    )
    assert made == {'address': '7 New Lane'}
    assert len(maker.talk) == 3
    assert 'Ann Lee' in model.questions[0]
    assert 'Kq7-violet' not in ''.join(model.questions)


async def test_made_number_is_value():
    """Модель придумала возраст числом, а не строкой: прогон с ним начинается."""
    model = StubModel([json.dumps({'sets': [{'age': 25}, {'age': 31}]})])
    made = await ValueMaker(model).make({'age': 'an age from 20 to 40'}, book=ValueBook({}), list_used_texts=list)
    assert made['age'] in ('25', '31')


async def test_half_of_emoji_in_made_value():
    """Модель оборвала придуманное значение посреди эмодзи: прогон с ним не записывался на диск."""
    model = StubModel([make_answer('1 Old Road \ud83d')])
    made = await ValueMaker(model).make({'address': 'A home'}, book=ValueBook({}), list_used_texts=list)
    assert made == {'address': '1 Old Road ?'}


async def test_wish_with_few_values_goes_on():
    """«Лондон или Лидс» на третьем профиле: новых нет, берётся тот, что был реже."""
    answer = make_answer('London', 'Leeds')
    made = await ValueMaker(StubModel([answer] * 3)).make(
        wish_by_name={'address': 'London or Leeds'},
        book=ValueBook({}),
        list_used_texts=lambda: ['London', 'Leeds', 'London'],
    )
    assert made == {'address': 'Leeds'}


async def test_model_without_values():
    """Модель так и не дала значения: прогон не начинается с пустым полем."""
    with pytest.raises(ModelError, match='made no values for address'):
        await ValueMaker(StubModel(['sorry'] * 3)).make({'address': 'x'}, ValueBook({}), list)


async def test_money_of_values_that_were_not_made(service: AiService, monkeypatch: pytest.MonkeyPatch):
    """Модель думала над адресом и промолчала: прогон не начался, а потраченное в нём видно."""
    task = AiTask(prompt='{address}', source_by_name={'address': ValueSource(kind=ValueKind.MADE)})
    service.save_task(task)
    run = AiRun(
        task_id=task.task_id,
        profile_id='p',
        profile_name='ann',
        model='m',
        source_by_name=task.source_by_name,
        entries=[RunEntry(kind=EntryKind.PERSON, text=task.prompt)],
    )
    model = StubModel([])
    monkeypatch.setattr(model, 'ask', AsyncMock(side_effect=ModelError('m: an empty answer', cost_usd=0.02)))
    with pytest.raises(ModelError):
        await service._prepare_values(run=run, model=model)
    assert run.cost_usd == 0.02


async def test_runs_of_one_start_get_own_values(service: AiService):
    """Два прогона спросили адрес разом и получили один и тот же: занят он у первого, второй спрашивает ещё раз."""
    task = AiTask(prompt='{address}', source_by_name={'address': ValueSource(kind=ValueKind.MADE)})
    service.save_task(task)
    runs = [
        AiRun(
            task_id=task.task_id,
            profile_id=profile_id,
            profile_name=profile_id,
            model='m',
            source_by_name=task.source_by_name,
            entries=[RunEntry(kind=EntryKind.PERSON, text=task.prompt)],
        )
        for profile_id in ('p1', 'p2')
    ]
    models = [StubModel([make_answer('1 Old Road'), make_answer('7 New Lane')]) for _ in runs]
    await asyncio.gather(*(
        service._prepare_values(run=run, model=model)
        for run, model in zip(runs, models, strict=True)
    ))
    assert [run.text_by_name['address'] for run in runs] == ['1 Old Road', '7 New Lane']


async def test_values_come_from_their_sources(service: AiService):
    """Почта и её пароль берутся из одной строки, строка возвращается, если прогон ничего не сделал."""
    service.lists.save('emails', ['ann@mail.example:pw1', 'bob@mail.example:pw2'])
    pairs = LineFormat(':', 2)
    task = AiTask(
        prompt='{email} {mail password} {password} {address} {city}',
        source_by_name={
            'email': ValueSource(kind=ValueKind.LIST, list_name='emails', part=1, line_format=pairs),
            'mail password': ValueSource(kind=ValueKind.LIST, list_name='emails', part=2, line_format=pairs),
            'password': ValueSource(kind=ValueKind.PASSWORD, length=20, max_length=20, symbols=''),
            'address': ValueSource(kind=ValueKind.MADE, wish='A home in London'),
        },
    )
    service.save_task(task)
    run = AiRun(
        task_id=task.task_id,
        profile_id='p',
        profile_name='ann',
        model='m',
        source_by_name=task.source_by_name,
        text_by_name={'city': 'London'},
        entries=[RunEntry(kind=EntryKind.PERSON, text=task.prompt)],
    )
    await service._prepare_values(run=run, model=StubModel([make_answer('7 New Lane')]))
    assert len(run.text_by_name.pop('password')) == 20
    assert run.text_by_name == {
        'city': 'London',
        'email': 'ann@mail.example',
        'mail password': 'pw1',
        'address': '7 New Lane',
    }
    assert service.lists.read('emails') == ['bob@mail.example:pw2']
    service._fail(run=run, status=RunStatus.FAILED, text='The proxy does not work')
    assert service.lists.read('emails')[0] == 'ann@mail.example:pw1'


async def test_new_profiles_get_own_ports(tmp_path: Path):
    """Каждый новый профиль получает свой порт прокси, занятый не берётся, лишнего профиля не остаётся."""
    manager = ProfileManager(tmp_path / 'data')
    families = ProxyFamilies(manager)
    store = manager.store
    entry = add_parent(families, '203.0.113.9:10000-10002:user:pass')
    old = add_children(families, entry=entry, count=1)[0]
    maker = ProfileMaker(manager)
    plan = NewProfiles(
        count=2,
        name='Shopper',
        browser=BrowserKind.ABS,
        proxy=entry.proxy_id,
        platform=FingerprintPlatform.WINDOWS,
    )
    made_ids = await maker.make(plan)
    made = [store.get_profile(profile_id) for profile_id in made_ids]
    assert {profile.proxy_port for profile in [old, *made]} == {10000, 10001, 10002}
    assert {profile.browser for profile in made} == {BrowserKind.ABS}
    assert {profile.fingerprint_platform for profile in made} == {FingerprintPlatform.WINDOWS}
    assert len({profile.seed for profile in made}) == 2
    with pytest.raises(NewProfilesError, match='0 free ports for 2'):
        await maker.make(plan)
    assert len(store.profile_by_id) == 3


@pytest.mark.parametrize(('template', 'text_by_name', 'name'), [
    ('testreg {email}', {'email': 'ann@mail.example'}, 'testreg ann@mail.example'),
    ('testreg-{email}', {}, 'testreg'),
    ('{city} / {phone}', {'city': 'Berlin'}, 'Berlin'),
    ('{city}', {}, 'Profile'),
    ('  Shop  (test). ', {'city': 'Berlin'}, 'Shop (test).'),
    ('{address}', {'address': '7 New Lane\nLondon'}, '7 New Lane London'),
    ('{story}', {'story': 'word ' * 40}, ('word ' * 16).strip()),
])
def test_name_takes_known_values(template: str, text_by_name: dict[str, str], name: str):
    """Значения встают в имя профиля, вместо неизвестных не остаётся ни скобок, ни висячего дефиса."""
    assert ProfileMaker.fill_name(template=template, text_by_name=text_by_name) == name


@pytest.mark.parametrize(('template', 'problem'), [
    ('Shop', None),
    ('testreg {email} {phone}', None),
    ('testreg {mail}', 'The name of the profiles has {mail}, the text of the task does not'),
    ('testreg {password}', '{password} cannot be in the name'),
    ('testreg {pin}', '{pin} cannot be in the name'),
    ('testreg {code}', '{code} cannot be in the name'),
])
def test_name_shows_no_secret(service: AiService, template: str, problem: str | None):
    """Пароля, PIN и кода из сообщения в имени профиля не бывает: имя видно в таблице и в журнале."""
    task = AiTask(
        prompt='Sign up with {email}, {phone}, {code}, {password} and {pin}',
        source_by_name={
            'phone': ValueSource(kind=ValueKind.NUMBER),
            'code': ValueSource(kind=ValueKind.CODE),
            'password': ValueSource(kind=ValueKind.PASSWORD),
        },
        new_profiles=NewProfiles(name=template),
    )
    assert service.profile_maker.list_name_values(task) == ['email', 'phone']
    found = service.profile_maker.find_name_problem(task)
    assert found == problem if problem is None else problem in found


async def test_new_profile_is_named_by_values(service: AiService):
    """До своей очереди имя короткое, потом с почтой. Прогон ничего не сделал: почта ушла и из имени."""
    store = service.manager.store
    plan = NewProfiles(count=3, name='testreg {email}', browser=BrowserKind.CHROMIUM)
    task = AiTask(prompt='Sign up with {email}', uses_new_profiles=True, new_profiles=plan)
    service.save_task(task)
    runs = [
        AiRun(
            task_id=task.task_id,
            profile_id=profile_id,
            profile_name=store.get_profile(profile_id).name,
            name_template=plan.name,
            model='m',
            source_by_name={'email': ValueSource(kind=ValueKind.LIST, list_name='emails')},
            entries=[RunEntry(kind=EntryKind.PERSON, text=task.prompt)],
        )
        for profile_id in await service.profile_maker.make(plan)
    ]

    def list_names() -> list[str]:
        assert all(run.profile_name == store.get_profile(run.profile_id).name for run in runs[:2])

        return [store.get_profile(run.profile_id).name for run in runs]

    assert list_names() == ['testreg 1', 'testreg 2', 'testreg 3']
    store.update_profile(profile_id=runs[2].profile_id, changes={'name': 'Mine'})
    for _ in range(2):
        for run in runs:
            run.text_by_name = {'email': 'ann@mail.example'}
            service.profile_maker.rename(run)
        assert list_names() == ['testreg ann@mail.example', 'testreg ann@mail.example 2', 'Mine']
    service._fail(run=runs[0], status=RunStatus.FAILED, text='The proxy does not work')
    assert list_names() == ['testreg 4', 'testreg ann@mail.example 2', 'Mine']


def test_own_profile_keeps_its_name(service: AiService):
    """Прогон в профиле человека не трогает его имя, прогоны прошлых версий тоже."""
    profile = service.manager.store.save_profile(Profile(name='ann'))
    run = AiRun(
        task_id='t',
        profile_id=profile.profile_id,
        profile_name='ann',
        model='m',
        text_by_name={'email': 'ann@mail.example'},
    )
    service.profile_maker.rename(run)
    assert service.manager.store.get_profile(profile.profile_id).name == run.profile_name == 'ann'


@pytest.mark.parametrize(('browser', 'reason'), [
    (BrowserKind.CHROME, 'Google Chrome is not installed'),
    (BrowserKind.CHROMIUM, 'Chromium is not downloaded'),
    (BrowserKind.ABS, 'ABS has no build for this computer'),
])
async def test_new_profiles_need_their_browser(tmp_path: Path, monkeypatch, browser: BrowserKind, reason: str):
    """Браузера новых профилей на компьютере нет: сказано до их создания и про него, а не всегда про abs."""
    monkeypatch.setattr(ChromeSetup, 'find_chrome_path', lambda self: None)
    monkeypatch.setattr(ChromeSetup, 'is_chromium_ready', lambda self: False)
    monkeypatch.setattr(ChromeSetup, 'find_abs_path', lambda self: None)
    monkeypatch.setattr(AbsInstallation, 'determine_target', lambda self: None)
    manager = ProfileManager(tmp_path)
    service = AiService(manager)
    service.save_source(AiSource(source_id='s1', name='Home', url='http://127.0.0.1:1234/v1', model='m'))
    task = AiTask(
        prompt='Log in',
        source_id='s1',
        model='m',
        uses_new_profiles=True,
        new_profiles=NewProfiles(browser=browser),
    )
    with pytest.raises(AiUnavailableError, match=reason):
        await service.start(task)
    assert not manager.store.profile_by_id


PEOPLE_VALUES = {
    'mobile': '7700900123',
    'home': '+447911123456',
    'work': '+375291234567',
    'email': 'ann.smith@mail.example',
    'login': 'annsmith',
    'birth': '11.12.1990',
    'address': '10 Green Street, London',
}


@pytest.mark.parametrize(('text', 'name'), [
    ('770900123', 'mobile'),
    ('700900123', 'mobile'),
    ('77009001233', 'mobile'),
    ('7700900132', 'mobile'),
    ('791112345', 'home'),
    ('+44791112356', 'home'),
    ('29123567', 'work'),
    ('annsmith@mail.example', 'email'),
    ('annsmth', 'login'),
])
def test_slip_of_a_model_is_found(text: str, name: str):
    """Модель переписала значение руками и потеряла цифру или букву: видно, какое это значение."""
    assert TypingCheck.find_slip(text=text, text_by_name=PEOPLE_VALUES) == name


@pytest.mark.parametrize('text', [
    '7700900123',
    '07700 900123',
    '+447700900123',
    '7911123456',
    '80291234567',
    '900123',
    '7123456789',
    'ann.smith',
    'annsmith1',
    '12/11/1990',
    '1990-12-11',
    '10 Green St, London',
    'London',
    '{mobile}',
])
def test_other_form_is_no_slip(text: str):
    """Номер с кодом страны и без, часть адреса, дата в другом порядке: это не ошибки."""
    assert TypingCheck.find_slip(text=text, text_by_name=PEOPLE_VALUES) is None


@pytest.mark.parametrize(('text', 'kept', 'is_kept'), [
    ('7700900123', '+44 7700 900123', True),
    ('+447700900123', '07700 900123', True),
    ('7700900123', '770090012', False),
    ('+44 7700 900123', '+44 7700 90012', False),
    ('7700900123', '', False),
    ('52797', '5279', False),
    ('Lon', 'London', True),
    ('sw1a1aa', 'SW1A 1AA', True),
    ('1000', '1,000.00', True),
    ('1000000', '1,000,000.00', True),
    ('12345.67', '$12,345.67', True),
    ('1.234,50', '1234.5 €', True),
    ('99.99', '99,99', True),
    ('25.00', '25.00', True),
    ('25.00', '25', True),
    ('99.99', '9999', False),
    ('1,234.56', '123456', False),
    ('-73.985656', '73.985656', False),
    ('5', '05', True),
    ('02134', '2134', False),
    ('7700900123', '+', False),
    ('1/2/1990', '01/02/1990', True),
    ('1/2/1990', '12/19/90', False),
    ('Kq7-violet!', 'Kq7-violet', False),
    ('ann.smith@mail.example', 'annsmith@mail.example', False),
])
def test_field_holds_what_was_typed(text: str, kept: str, is_kept: bool):
    """Поле показывает текст по-своему, но потерянная цифра, точка или знак видны."""
    assert TypingCheck.is_kept(text=text, kept=kept) is is_kept
