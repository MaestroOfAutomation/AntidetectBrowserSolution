import asyncio
import json
import sys
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from nicegui import ui
from nicegui.testing import User, user_simulation

from antidetect.ai.agent import RunSlot
from antidetect.ai.catalog import ModelCatalog
from antidetect.ai.constants import TASK_FILE
from antidetect.ai.five_sim import FiveSimClient, FiveSimError
from antidetect.ai.service import AiService, AiUnavailableError
from antidetect.ai.structures import (
    AfterRun,
    AiRun,
    AiTask,
    CountryOffer,
    EntryKind,
    ModelInfo,
    NewProfiles,
    NumberChoice,
    OperatorOffer,
    RunEntry,
    RunStatus,
    ServiceOffer,
    TalkEntry,
    TalkKind,
    TaskPath,
    ValueKind,
    ValueSource,
    Verdict,
)
from antidetect.browser import ChromeSetup
from antidetect.constants import HEADLESS_TRACE_WARNING
from antidetect.gui.ai_settings import AiSettings, SourceDialog
from antidetect.gui.app import GuiShell
from antidetect.gui.constants import CARD_WARNING, NUMBER_LIMIT_ROWS
from antidetect.gui.number_panel import NumberPanel
from antidetect.gui.run_results import RunResults
from antidetect.gui.state import GuiState
from antidetect.gui.tasks import TasksPage
from antidetect.manager import ProfileManager
from antidetect.structures import AiSource, BrowserKind, Profile
from tests.conftest import wait_until

VENICE_URL = 'https://api.venice.ai/api/v1'


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> GuiState:
    """Приложение с одним профилем и поставщиком, у которого две модели."""
    async def fetch(self: ModelCatalog, url: str, key: str) -> list[ModelInfo]:
        return [
            ModelInfo('qwen-4-35b-a3b', 'Qwen 4', task_cost_usd=0.00185, can_see=True, is_private=True),
            ModelInfo('dear', 'Dear', task_cost_usd=0.4, can_see=True, is_private=False),
        ]

    monkeypatch.setattr(ModelCatalog, 'fetch', fetch)
    state = GuiState(ProfileManager(tmp_path / 'data'))
    state.manager.store.save_profile(Profile(profile_id='p1', name='ann'))

    return state


def connect(state: GuiState, **changes) -> AiSource:
    """Подключённая нейросеть с ключом и моделью."""
    fields = {'source_id': 's1', 'name': 'Venice', 'url': VENICE_URL, 'key': 'k', 'model': 'dear'}
    source = AiSource(**(fields | changes))
    state.ai.save_source(source)

    return source


def make_task(**changes) -> AiTask:
    """Задача с одним значением для профиля."""
    fields = {
        'prompt': 'Log in with {email}',
        'source_id': 's1',
        'model': 'dear',
        'uses_new_profiles': False,
        'profile_ids': ['p1'],
        'text_by_name_by_profile': {'p1': {'email': 'ann@mail.example'}},
    }

    return AiTask(**(fields | changes))


@pytest.mark.parametrize(('changes', 'source', 'reason'), [
    ({}, {'key': ''}, 'its key'),
    ({'source_id': 'deleted'}, {}, 'Choose an AI'),
    ({'model': ''}, {}, 'Choose a model'),
    ({'prompt': ' '}, {}, 'what to do'),
    ({'profile_ids': []}, {}, 'Choose a profile'),
    ({'text_by_name_by_profile': {}}, {}, '{email} has no value'),
    ({'source_by_name': {'email': ValueSource(kind=ValueKind.LIST)}}, {}, 'Choose a list for {email}'),
    (
        {'source_by_name': {'email': ValueSource(kind=ValueKind.LIST, list_name='emails')}},
        {},
        'the list emails has 0 fitting lines for 1 runs',
    ),
    ({'uses_new_profiles': True, 'new_profiles': NewProfiles(browser='chrome', proxy='gone')}, {}, 'is deleted'),
])
async def test_task_that_cannot_start(state: GuiState, changes: dict, source: dict, reason: str):
    """Чего не хватает, сказано до запуска браузера: ни профилей, ни прогонов не появляется."""
    connect(state, **source)
    with pytest.raises(AiUnavailableError, match=reason):
        await state.ai.start(make_task(**changes))
    assert not state.ai.run_by_id
    assert list(state.manager.store.profile_by_id) == ['p1']


def save_run(state: GuiState, status: RunStatus) -> AiRun:
    """Прогон, который остался в папке данных."""
    task = make_task(notes='The code comes in a minute')
    state.ai.save_task(task)
    run = AiRun(
        task_id=task.task_id,
        profile_id='p1',
        profile_name='ann',
        model='dear',
        status=status,
        entries=[
            RunEntry(kind=EntryKind.PERSON, text=task.prompt),
            RunEntry(kind=EntryKind.STEP, text='click button "Log in"', seen='A login form', outcome='ok'),
        ],
    )
    state.ai._save_run(run)

    return run


def test_history_survives_a_restart(state: GuiState):
    """После перезапуска история на месте, а прерванный прогон не выглядит работающим."""
    run = save_run(state, status=RunStatus.RUNNING)
    reloaded = AiService(state.manager)
    assert reloaded.run_by_id[run.run_id].status is RunStatus.STOPPED
    assert reloaded.task_by_id[run.task_id].notes == 'The code comes in a minute'
    assert not reloaded.find_active_run('p1')


def test_fields_of_newer_version_survive(tmp_path: Path):
    """Поля, которые запишет следующая версия, остаются в файлах после правок этой, и во вложенных записях."""
    later = {'later': 'kept'}
    action = {'do': 'click'} | later
    number = {'order_id': 1, 'phone': '+447700900123', 'product': 'x', 'country': 'england', 'price': 0.1} | later
    records = {
        'ai/t1/task.json': {
            'task_id': 't1',
            'new_profiles': later,
            'source_by_name': {'email': later},
            'path': {'turns': [{'page_key': 'k', 'actions': [action]} | later]} | later,
        } | later,
        'ai/t1/r1/run.json': {
            'run_id': 'r1',
            'task_id': 't1',
            'profile_id': 'p1',
            'profile_name': 'ann',
            'model': 'dear',
            'entries': [{'kind': 'person', 'text': 'Log in'} | later],
            'numbers': [number],
        } | later,
        'ai/sites.json': [{'host': 'shop.example', 'text': 'Refuse cookies'} | later],
        'settings.json': {'ai_sources': [{'source_id': 's1', 'name': 'Venice', 'url': VENICE_URL} | later]},
    }
    for file_name, record in records.items():
        (tmp_path / file_name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / file_name).write_text(json.dumps(record), encoding='utf-8')
    service = AiService(ProfileManager(tmp_path))
    service.save_task(service.task_by_id['t1'])
    service._save_run(service.run_by_id['r1'])
    service.sites.save(host='bank.example', text='Slow')
    service.save_source(AiSource(source_id='s2', name='Home', url='http://127.0.0.1:1234/v1'))
    kept_counts = {name: (tmp_path / name).read_text(encoding='utf-8').count('"later"') for name in records}
    assert kept_counts == {name: json.dumps(record).count('"later"') for name, record in records.items()}


async def test_deleted_task_leaves_no_files(state: GuiState):
    """Вместе с задачей уходят значения и снимки."""
    run = save_run(state, status=RunStatus.DONE)
    await state.ai.delete_task(run.task_id)
    assert not list(state.ai.folder.rglob('*.json'))


async def test_field_for_each_value(state: GuiState):
    """Слово в скобках сразу даёт поле, модель выбирается с ценой."""
    connect(state, model='')
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            await page.form.show_sources()
        user.find(kind=ui.textarea).type('Log in with {email}')
        await user.should_see('email')
        await user.should_see('I type it')
        await user.should_see('Qwen 4 · about $0.002 a task · private · recommended', retries=10)
    assert page.form.task.model == 'qwen-4-35b-a3b'


@pytest.mark.parametrize(('name', 'is_warned'), [('card', True), ('password', False)])
async def test_card_is_marked_unsafe(state: GuiState, name: str, is_warned: bool):
    """Оплата картой не поддержана: форма говорит об этом у карты и молчит у других значений."""
    connect(state)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        user.find(kind=ui.textarea).type(f'Fill the form with {{{name}}}')
        await user.should_see('I type it')
        if is_warned:
            await user.should_see(CARD_WARNING)
        else:
            await user.should_not_see(CARD_WARNING)


async def test_unused_provider_is_not_called(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Человек без ключа открыл приложение и вкладку: к поставщику никто не обращается."""
    asked: list[str] = []

    async def fetch(self: ModelCatalog, url: str, key: str) -> list[ModelInfo]:
        asked.append(url)
        return []

    monkeypatch.setattr(ModelCatalog, 'fetch', fetch)
    connect(state, key='')
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            await page.form.show_sources()
        assert not asked
        with user:
            await page.form.model_field._load_opened()
        assert asked == [VENICE_URL]


async def test_failed_run_offers_another_model(state: GuiState):
    """Упавший прогон показывает шаги и путь дальше."""
    connect(state)
    run = save_run(state, status=RunStatus.FAILED)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        await user.should_see('Failed · Just now')
        with user:
            page.open_task(run.task_id)
        await user.should_see('A login form')
        await user.should_see('click button "Log in"')
        await user.should_see('repeat it with another model')
        user.find('Repeat…').click()
        await user.should_see('What the AI remembers')


def make_offers() -> list[CountryOffer]:
    """Две страны с операторами, как их даёт клиент 5sim: первыми стоят те, у кого доставка лучше."""
    def operator(name: str, price: float, rate: float | None = None) -> OperatorOffer:
        return OperatorOffer(name, price, count=200265, rate=rate, rate_by_period={'24 hours': rate} if rate else {})

    england = [operator('virtual66', 0.15, 38.09), operator('virtual51', 0.06, 1.54), operator('virtual63', 0.2194)]
    spain = [operator('virtual51', 0.3, 12.0)]

    return [
        CountryOffer('england', 'England', 'gb', '+44', total=operator('any', 0.06), operators=england),
        CountryOffer('spain', 'Spain', 'es', '+34', total=operator('any', 0.3), operators=spain),
    ]


@pytest.fixture
def shop(state: GuiState, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """5sim с двумя сервисами и счётом, тест может сменить его ответы."""
    shop = SimpleNamespace(balance=3.4, error='', countries=make_offers())

    async def answer(self: FiveSimClient, value):
        if shop.error:
            raise FiveSimError(shop.error)

        return value

    services = [ServiceOffer('openai', 'OpenAI / ChatGPT', 0.01), ServiceOffer('other', 'Other', 0.02)]
    monkeypatch.setattr(FiveSimClient, 'fetch_services', lambda self: answer(self, services))
    monkeypatch.setattr(FiveSimClient, 'fetch_countries', lambda self, product: answer(self, shop.countries))
    monkeypatch.setattr(FiveSimClient, 'fetch_balance', lambda self: answer(self, shop.balance))
    monkeypatch.setattr(
        FiveSimClient,
        'find_offer',
        lambda self, choice: answer(self, make_offers()[0].find_offer(choice.operator)),
    )
    store = state.manager.store
    store.save_settings(store.settings.model_copy(update={'five_sim_key': 'good'}))

    return shop


async def pick_number(user: User, panel: NumberPanel, operator: str = 'virtual66'):
    """Человек проходит панель слева направо и нажимает «Choose»."""
    with user:
        await panel._load()
        await panel._pick_service('openai')
        panel._pick_country('england')
        panel._pick_operator(operator)
        panel._choose()


async def test_number_and_its_code_are_chosen_by_hand(state: GuiState, shop: SimpleNamespace):
    """Телефон из 5sim сам забирает туда и код, в форме видны выбор, цена, доставка и на сколько хватит денег."""
    connect(state)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        user.find(kind=ui.textarea).type('Sign up with {mobile}, then type {code} and {promo code}')
        await user.should_see('I type it')
        with user:
            page.form.values._pick_kind('mobile', SimpleNamespace(value='number'))
        await user.should_see('Phone number from 5sim')
        await pick_number(user, panel=page.form.values.number_panel)
        await user.should_see('OpenAI / ChatGPT, England, operator virtual66')
        await user.should_see('$0.15 now, 38 % get their message, your $3.40 is enough for 22', retries=10)
        await user.should_see('The code that the site sends to {mobile}')
    task = page.form.task
    assert [task.source_by_name[name].kind.value for name in ('mobile', 'code', 'promo code')] == ['number', 'code', 'own']
    assert (task.number.product, task.number.prefix, task.number.max_price) == ('openai', '+44', 0.17)


async def test_typed_code_stays_typed(state: GuiState, shop: SimpleNamespace):
    """Код, который человек уже вписал, не переходит в 5sim вслед за номером."""
    connect(state)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page._open_new()
            page.form.task.prompt = 'Type {phone} and {code}'
            page.form.task.text_by_name_by_profile = {'p1': {'code': 'SALE'}}
            page.form.task.number = NumberChoice(product='other', country='spain', operator='any')
            page.form.values._pick_kind('phone', SimpleNamespace(value='number'))
        await user.should_not_see('Phone number from 5sim')
    assert page.form.task.source_by_name['code'].kind is ValueKind.OWN


async def test_code_without_a_number(state: GuiState):
    """Код из 5sim есть, а номера нет: форма говорит, чего не хватает."""
    connect(state)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        user.find(kind=ui.textarea).type('Type {code of the letter}')
        await user.should_see('I type it')
        with user:
            page.form.values._pick_kind('code of the letter', SimpleNamespace(value='code'))
        await user.should_see('Choose «5sim number» for the phone number too.')


async def test_new_service_keeps_the_country(state: GuiState, shop: SimpleNamespace):
    """Сервис сменили: страна и оператор остаются, если номера есть, иначе выбирать нечего."""
    chosen: list[NumberChoice] = []
    panel = NumberPanel(service=state.ai, on_choose=chosen.append)
    async with user_simulation(lambda: ui.label('page')) as user:
        await user.open('/')
        with user:
            panel.show(NumberChoice(product='openai', country='england', operator='virtual51', max_price=0.09))
        with user:
            await panel._load()
            assert (panel.choice.max_price, panel.choose_button.enabled) == (0.09, True)
            await panel._pick_service('other')
            assert (panel.choice.country, panel.choice.operator, panel.choice.max_price) == ('england', 'virtual51', 0.07)
            shop.countries = make_offers()[1:]
            await panel._pick_service('openai')
            assert not panel.choose_button.enabled


async def test_limits_of_a_number(state: GuiState, shop: SimpleNamespace):
    """Минуты хранятся секундами, пустое поле и число вне границ ничего не меняют."""
    chosen: list[NumberChoice] = []
    panel = NumberPanel(service=state.ai, on_choose=chosen.append)
    async with user_simulation(lambda: ui.label('page')) as user:
        await user.open('/')
        with user:
            panel.show(NumberChoice())
        for title, value in (('Cancel after', 10), ('Try numbers', 5.0), ('Send again after', 99), ('Pay at most', None)):
            row = next(row for row in NUMBER_LIMIT_ROWS if row.title == title)
            with user:
                panel._set_limit(row, SimpleNamespace(value=value))
        await user.should_see('After 10 min the app gives the number back')
        await pick_number(user, panel=panel, operator='any')
    (choice,) = chosen
    assert (choice.wait_s, choice.max_numbers, choice.resend_s, choice.max_price) == (600.0, 5, 60.0, 0.22)


@pytest.mark.parametrize(('balance', 'error', 'text'), [
    (3.4, '', 'Balance $3.40'),
    (0.0, '5sim does not answer', '5sim does not answer'),
])
async def test_key_of_5sim_shows_its_money(state, shop, balance: float, error: str, text: str):
    """Ключ вписан в настройках: баланс или причина видны сразу, без отдельной кнопки."""
    shop.balance, shop.error = balance, error
    settings_page = AiSettings(state)
    async with user_simulation(settings_page.render) as user:
        await user.open('/')
        with user:
            await settings_page.sim_account._set_key(SimpleNamespace(value=' other-key '))
        await user.should_see(text)
    assert state.manager.store.settings.five_sim_key == 'other-key'


@pytest.mark.parametrize(('balance', 'text'), [
    (0.05, 'your $0.05 is not enough'),
    (0.3, 'your $0.30 is enough for 2'),
    (None, 'no key of 5sim yet'),
])
def test_money_for_numbers(balance: float | None, text: str):
    """На сколько номеров хватит денег, сказано до запуска."""
    assert NumberPanel.generate_state(offer=make_offers()[0].operators[0], balance=balance).endswith(text)


async def test_password_has_a_range_and_symbols(state: GuiState):
    """Длина пароля от и до, символы только те, что вписал человек."""
    connect(state)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        user.find(kind=ui.textarea).type('Sign up with {password}')
        await user.should_see('I type it')
        values = page.form.values
        with user:
            values._pick_kind('password', SimpleNamespace(value='password'))
            values._set_length('password', 'length', SimpleNamespace(value=8))
            values._set_length('password', 'max_length', SimpleNamespace(value=100))
            values._set_symbols('password', SimpleNamespace(value='@ @a1$'))
        await user.should_see('Letters, digits and these symbols')
    source = page.form.task.source_by_name['password']
    assert (source.length, source.max_length, source.symbols) == (8, 16, '@$')


async def test_each_task_has_its_own_ai(state: GuiState):
    """Подключены две нейросети: новая задача берёт первую, выбор другой не меняет настройки."""
    connect(state)
    other = connect(state, source_id='s2', name='Home server', url='http://127.0.0.1:1234/v1', model='local')
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            await page.form.show_sources()
            assert (page.form.task.source_id, page.form.task.model) == ('s1', 'dear')
            await page.form._take_source(other)
        assert (page.form.task.source_id, page.form.task.model) == ('s2', 'local')
    assert [source.model for source in state.manager.store.settings.ai_sources] == ['dear', 'local']


async def test_connect_an_ai_in_settings(state: GuiState):
    """Ключ, модель, «Save» — и нейросеть в списке настроек."""
    settings_page = AiSettings(state)
    async with user_simulation(settings_page.render) as user:
        await user.open('/')
        await user.should_see('No AI yet.')
        user.find('Connect an AI…').click()
        await user.should_see('Create a key at Venice')
        dialog = settings_page.source_dialog
        with user:
            await dialog._set_key(SimpleNamespace(value=' k1 '))
        user.find('Save').click()
        await user.should_see('qwen-4-35b-a3b')
    source = state.manager.store.settings.ai_sources[0]
    assert (source.name, source.url, source.key, source.model) == ('Venice', VENICE_URL, 'k1', 'qwen-4-35b-a3b')


async def test_results_are_filtered_and_opened(state: GuiState):
    """Таблица считает исходы, ищет по найденному и открывает прогон."""
    connect(state)
    run = save_run(state, status=RunStatus.DONE)
    run.verdict = Verdict.SUCCESS
    run.result_by_name = {'order': 'FB-1'}
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page._open_tab('results')
            assert [row['outcome'] for row in page.results.table.rows] == ['Success']
            page.results._pick_verdict('failed')
            assert not page.results.table.rows
            page.results._pick_verdict('all')
            page.results._set_search(SimpleNamespace(value='fb-1'))
            page.results._open(SimpleNamespace(args={'run_id': page.results.table.rows[0]['run_id']}))
        await user.should_see('Found')
        await user.should_see('FB-1')
        with user:
            page.run_view._pick_view('details')
        await user.should_see('Answers of the AI')


def test_page_cannot_put_a_formula_into_the_table(state: GuiState):
    """Сайт подсунул формулу в найденное значение: в CSV она остаётся текстом, телефон не портится."""
    run = save_run(state, status=RunStatus.DONE)
    run.result_by_name = {'order': '=HYPERLINK("http://bad.example")', 'phone': '+44 7911 123456'}
    text = RunResults(service=state.ai, on_open=print).generate_csv([run])
    assert "\"'=HYPERLINK(" in text
    assert ',+44 7911 123456,' in text


def test_verdict_of_the_person_wins(state: GuiState):
    """Человек сказал «не вышло»: путь этого прогона больше не повторяется по памяти."""
    run = save_run(state, status=RunStatus.DONE)
    task = state.ai.task_by_id[run.task_id]
    task.path = TaskPath(run_id=run.run_id, prompt='x')
    state.ai.set_verdict(run=run, verdict=Verdict.FAILED)
    reloaded = AiService(state.manager)
    assert reloaded.run_by_id[run.run_id].is_verdict_by_person
    assert not reloaded.task_by_id[run.task_id].path.run_id


async def test_ai_connected_from_a_task_is_chosen(state: GuiState):
    """«Connect an AI…» прямо в задаче: после «Save» задача работает с ней, а не с прежней."""
    connect(state)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        user.find('Connect an AI…').click()
        await user.should_see('Create a key at Venice')
        dialog = page.form.source_dialog
        with user:
            await dialog._set_key(SimpleNamespace(value='k2'))
        user.find('Save').click()
        await wait_until(lambda: page.form.task.source_id == dialog.source.source_id, 'the old AI stays')
    assert page.form.task.model == 'qwen-4-35b-a3b'


async def test_email_from_a_list_comes_without_its_password(state: GuiState):
    """Строки «почта:пароль»: для {email} сразу часть 1, для пароля часть 2, следующая видна."""
    connect(state)
    state.ai.lists.save('emails', ['ann@mail.example:pw1', 'bob@mail.example:pw2'])
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        user.find(kind=ui.textarea).type('Log in with {email} and {mail pass}')
        await user.should_see('mail pass')
        with user:
            for name in ('email', 'mail pass'):
                page.form.values._pick_kind(name, SimpleNamespace(value='list'))
        await user.should_see('2 left, next: ann@mail.example')
        await user.should_see('2 left, next: pw1')
        fields = list(page.form.values.box.default_slot.children)
        with user:
            page.form.values.refresh()
        # Поля, нарисованные ещё раз через полсекунды, закрывали меню, которое человек уже открыл.
        assert page.form.values.box.default_slot.children == fields
    assert [source.part for source in page.form.task.source_by_name.values()] == [1, 2]


async def test_new_list_keeps_the_one_of_its_name(state: GuiState):
    """Новый список «emails» при живом «Emails»: для диска Мака и Windows это один файл, открывается он сам."""
    state.ai.lists.save('Emails', ['bob@mail.example'])
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page._open_tab('lists')
            page.lists._create(name_input=SimpleNamespace(value=' emails '), dialog=ui.dialog())
        await user.should_see('bob@mail.example')
    assert state.ai.lists.list_names() == ['Emails']


async def test_draft_stays_in_the_list(state: GuiState):
    """Задача не запущена, человек ушёл к новой: текст остаётся, опыт прогонов черновик не стирает."""
    connect(state)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        user.find(kind=ui.textarea).type('Buy bread')
        with user:
            page._open_new()
        await user.should_see('Not started')
        task = next(iter(state.ai.task_by_id.values()))
        with user:
            page.open_task(task.task_id)
            task.notes = 'The shop closes at 8'
            page.form.task.prompt = 'Buy bread and milk'
            page._save_form()
    saved = AiService(state.manager).task_by_id[task.task_id]
    assert (saved.prompt, saved.notes) == ('Buy bread and milk', 'The shop closes at 8')


async def test_runs_of_one_start_are_seen_together(state: GuiState):
    """Из трёх прогонов один ждёт человека: это видно в списке, а повторить можно только неудачные."""
    connect(state)
    runs = []
    for status, verdict in ((RunStatus.ASKING, None), (RunStatus.DONE, Verdict.SUCCESS), (RunStatus.FAILED, Verdict.FAILED)):
        run = save_run(state, status=status)
        run.verdict = verdict
        runs.append(run)
    task_id = runs[0].task_id
    for run in runs:
        run.task_id = task_id
        run.batch_id = 'b1'
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task(task_id)
            texts = page._generate_run_titles(runs).values()
            assert not page.repeat_button.visible
            runs[0].status = RunStatus.STOPPED
            page._show_buttons(runs[0])
            assert page.repeat_button.text == 'Repeat 2 unsuccessful…'
            page._repeat_unsuccessful()
        assert page.form.task.profile_ids == ['p1', 'p1']
    assert any('Needs you' in text for text in texts)


async def test_stopped_in_the_queue_is_no_failure(state: GuiState):
    """Прогон остановили до первого шага: в неудачи он не идёт, строка возвращается в список."""
    run = save_run(state, status=RunStatus.WAITING)
    run.entries = run.entries[:1]
    run.line_by_list = {'emails': 'ann@mail.example'}
    state.ai._fail(run=run, status=RunStatus.STOPPED, text='Stopped')
    assert run.verdict is None
    assert state.ai.lists.read('emails') == ['ann@mail.example']


async def test_second_click_on_stop_changes_nothing(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Stop нажали дважды: браузер всё равно закрывается до конца, а очередь идёт дальше."""
    connect(state)
    worked_ids: list[str] = []
    closed_ids: list[str] = []

    async def work(run: AiRun, slot: RunSlot, is_continued: bool):
        worked_ids.append(run.profile_id)
        await asyncio.sleep(60.0)

    async def close_browser(profile_id: str):
        await asyncio.sleep(0.05)
        closed_ids.append(profile_id)

    monkeypatch.setattr(state.ai, '_work', work)
    monkeypatch.setattr(state.ai, 'max_start_delay_s', 0.5)
    monkeypatch.setattr(state.manager, 'stop', close_browser)
    state.manager.store.save_profile(Profile(profile_id='p2', name='bob'))
    task = make_task(prompt='Log in', profile_ids=['p1', 'p2'], parallel=1, is_headless=True)
    runs = await state.ai.start(task)
    await wait_until(lambda: worked_ids == ['p1'], 'первый прогон не начался')
    first_stop = asyncio.create_task(state.ai.stop(runs[0]))
    await asyncio.sleep(0.01)
    await state.ai.stop(runs[0])
    await first_stop
    assert closed_ids == ['p1']
    await wait_until(lambda: worked_ids == ['p1', 'p2'], 'очередь встала')
    await state.ai.stop_all()


async def test_quit_stops_the_runs_first(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Выход называет прогоны и останавливает их до браузеров: очередь за это время не идёт дальше."""
    connect(state)
    worked_ids: list[str] = []
    busy_counts: list[int] = []

    async def work(run: AiRun, slot: RunSlot, is_continued: bool):
        worked_ids.append(run.run_id)
        await asyncio.sleep(60.0)

    async def stop_browsers():
        busy_counts.append(state.ai.count_busy())

    monkeypatch.setattr(state.ai, '_work', work)
    monkeypatch.setattr(state.manager, 'stop_all', stop_browsers)
    monkeypatch.setattr('antidetect.gui.app.app.shutdown', lambda: None)
    task = make_task(prompt='Log in', profile_ids=['p1', 'p2', 'p3'], parallel=1)
    for profile_id in task.profile_ids[1:]:
        state.manager.store.save_profile(Profile(profile_id=profile_id, name=profile_id))
    runs = await state.ai.start(task)
    await wait_until(lambda: worked_ids, 'первый прогон не начался')
    shell = GuiShell(state=state, api_port=8188, api_token=None)
    assert shell._generate_running_text() == 'AI automation works on 3 runs. Quitting stops them.'
    await shell._end_app(pause_s=0.0)
    assert (busy_counts, worked_ids) == ([0], [runs[0].run_id])
    assert [run.status for run in runs] == [RunStatus.STOPPED] * 3


@pytest.mark.parametrize(('headless', 'after_run', 'verdict', 'is_closed'), [
    (True, AfterRun.KEEP, Verdict.FAILED, True),
    (False, AfterRun.KEEP, Verdict.SUCCESS, False),
    (False, AfterRun.CLOSE, Verdict.FAILED, True),
    (False, AfterRun.KEEP_UNSUCCESSFUL, Verdict.SUCCESS, True),
    (False, AfterRun.KEEP_UNSUCCESSFUL, Verdict.UNCLEAR, False),
])
def test_browser_after_the_run(state: GuiState, headless: bool, after_run: AfterRun, verdict: Verdict, is_closed: bool):
    """Окна не копятся: удачный прогон закрывает своё, неудачный оставляет посмотреть."""
    run = save_run(state, status=RunStatus.DONE)
    run.verdict = verdict
    run.is_headless, run.after_run = headless, after_run
    assert state.ai._is_browser_closed(run) is is_closed


@pytest.mark.parametrize(('url', 'name'), [
    (VENICE_URL, 'venice'),
    ('http://127.0.0.1:1234/v1', 'local'),
    ('http://localhost:8000/v1', 'local'),
    ('http://host.docker.internal:11434/v1', 'local'),
    ('http://192.168.1.10:1234/v1', 'other'),
    ('https://api.example.com/v1', 'other'),
])
def test_provider_by_its_address(url: str, name: str):
    """Локальный сервер на любом порту открывается как «This computer»."""
    assert SourceDialog.determine_provider(url) == name


async def test_window_of_a_run_does_not_follow_the_task(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Окно включили в задаче, пока прогон шёл без окна: его браузер всё равно закрывается."""
    connect(state)
    monkeypatch.setattr(state.ai, '_work', AsyncMock())
    run = (await state.ai.start(make_task(is_headless=True, after_run=AfterRun.KEEP)))[0]
    state.ai.task_by_id[run.task_id].is_headless = False
    assert run.is_headless
    assert state.ai._is_browser_closed(run)
    await state.ai.stop(run)


@pytest.mark.skipif(sys.platform == 'win32', reason='у папок Windows нет таких прав')
def test_run_folder_is_closed_for_other_users(state: GuiState):
    """Снимки и переписка с адресами и телефонами: другой пользователь компьютера их не читает."""
    run = save_run(state, status=RunStatus.DONE)
    state.ai._save_run(run)
    assert state.ai.get_run_folder(run).stat().st_mode & 0o777 == 0o700


async def test_runs_of_one_task_are_compared_by_columns(state: GuiState):
    """Одна задача в двух профилях: цена и доставка своими колонками, у двух задач общая «Found»."""
    connect(state)
    first, second, other = [save_run(state, status=RunStatus.DONE) for _ in range(3)]
    second.task_id = first.task_id
    first.result_by_name = {'price': '£679', 'delivery cost': '£39'}
    second.result_by_name = {'delivery cost': '49 €', 'price': '749 €', 'colour': 'Green'}
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page._open_tab('results')
            assert 'Found' in [column['label'] for column in page.results.table.columns]
            page.results.task_select.set_value(first.task_id)
            labels = [column['label'] for column in page.results.table.columns]
            assert {'Price', 'Delivery cost', 'Colour'} < set(labels)
            assert 'Found' not in labels
            index = page.results.table.columns[labels.index('Price')]['field']
            assert {row[index] for row in page.results.table.rows} == {'£679', '749 €'}
            state.ai.task_by_id.pop(first.task_id)
            page.results.refresh()
        assert page.results.task_id == ''


async def test_key_does_not_go_to_a_changed_address(state: GuiState):
    """Человек правит адрес: пока он пишет, запросов нет, а ключ прежнего сервера новому не уходит."""
    source = AiSource(name='Own', url='https://api.foobar.example/v1', key='k1', model='m')
    page = AiSettings(state)
    asked: list[AiSource] = []

    async def fetch_models(source: AiSource) -> list:
        asked.append(source)

        return []

    async with user_simulation(page.render) as user:
        await user.open('/')
        state.ai.fetch_models = fetch_models
        dialog = page.source_dialog
        with user:
            dialog.show(source)
            await dialog._set_url(SimpleNamespace(value='https://api.foobar.example/v2'))
            assert [(other.url, other.key) for other in asked] == [('https://api.foobar.example/v2', 'k1')]
            await dialog._set_url(SimpleNamespace(value='https://api.foob.example/v2'))
        await user.should_see('The key was for api.foobar.example.')
        assert dialog.source.key == ''
        assert all(other.url.startswith('https://api.foobar.example') for other in asked)


def test_talk_with_half_a_line_is_read(state: GuiState):
    """Приложение убили на записи: переписка до оборванной строки видна."""
    run = save_run(state, status=RunStatus.STOPPED)
    folder = state.ai.get_run_folder(run)
    entry = TalkEntry(kind=TalkKind.STEP, question='q', answer='a')
    (folder / 'talk.jsonl').write_text(f'{entry.model_dump_json()}\n{entry.model_dump_json()[:20]}')
    assert [other.question for other in state.ai.read_talk(run)] == ['q']


def test_one_yes_answers_all_runs_of_a_task(state: GuiState):
    """Десять профилей упёрлись в один вопрос про сайт: человек отвечает один раз."""
    runs = [save_run(state, status=RunStatus.ASKING) for _ in range(3)]
    runs[1].task_id = runs[0].task_id
    loop = asyncio.new_event_loop()
    for run in runs:
        run.entries.append(RunEntry(kind=EntryKind.QUESTION, text='login.example asks for {password}.'))
        state.ai.agent_by_run_id[run.run_id] = SimpleNamespace(run=run, answer=loop.create_future())
    state.ai._trust_host(runs[0].task_id, 'login.example', 'login.example asks for {password}.')
    answers = [state.ai.agent_by_run_id[run.run_id].answer for run in runs]
    assert [answer.done() for answer in answers] == [True, True, False]
    assert AiService(state.manager).task_by_id[runs[0].task_id].trusted_hosts == ['login.example']
    state.ai.agent_by_run_id.clear()
    loop.close()


async def test_question_has_buttons(state: GuiState):
    """Ответ на вопрос о пароле — кнопкой, а не словами."""
    connect(state)
    run = save_run(state, status=RunStatus.ASKING)
    run.entries.append(RunEntry(kind=EntryKind.QUESTION, text='Type it there?', answers=('Yes, type it', 'No')))
    page = TasksPage(state)
    said: list[str] = []
    state.ai.say = lambda run, text, source_id, model: said.append(text)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task(run.task_id)
        user.find('Yes, type it').click()
    assert said == ['Yes, type it']


async def test_task_of_another_computer_gets_a_browser(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Задача с Мака открыта там, где сборки abs нет: в форме браузер этого компьютера, файл задачи не тронут."""
    task = make_task(prompt='Log in', uses_new_profiles=True, new_profiles=NewProfiles(browser=BrowserKind.ABS))
    state.ai.save_task(task)
    task_file = state.ai._get_task_folder(task.task_id) / TASK_FILE
    saved_text = task_file.read_text(encoding='utf-8')
    monkeypatch.setattr(GuiState, 'is_abs_available', lambda self: False)
    monkeypatch.setattr(GuiState, 'determine_default_browser', lambda self: BrowserKind.CHROMIUM)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        for open_task in (partial(page.open_task, task.task_id), page._open_new):
            with user:
                open_task()
            [browser_select] = [select for select in user.find(kind=ui.select).elements if 'chrome' in select.options]
            assert (browser_select.value, list(browser_select.options)) == ('chromium', ['chrome', 'chromium'])
    assert task_file.read_text(encoding='utf-8') == saved_text


@pytest.mark.parametrize(('changes', 'text'), [
    ({'profile_ids': ['p1']}, HEADLESS_TRACE_WARNING),
    ({'profile_ids': ['p1', 'p2', 'p3']}, 'ann, bob: sites can notice that their browser has no window. Start them with one.'),
    ({'profile_ids': ['p3']}, ''),
    ({'profile_ids': ['p1'], 'is_headless': False}, ''),
    ({'uses_new_profiles': True, 'new_profiles': NewProfiles(browser=BrowserKind.CHROME)}, HEADLESS_TRACE_WARNING),
    ({'uses_new_profiles': True, 'new_profiles': NewProfiles(browser=BrowserKind.ABS)}, ''),
])
def test_warning_about_work_without_a_window(state: GuiState, monkeypatch: pytest.MonkeyPatch, changes: dict, text: str):
    """Предупреждение только про профили, чей браузер без окна сайты замечают, и только когда окна нет."""
    monkeypatch.setattr(ChromeSetup, 'is_headless_hidden', lambda self, profile: profile.browser is BrowserKind.ABS)
    state.manager.store.save_profile(Profile(profile_id='p2', name='bob', browser=BrowserKind.CHROMIUM))
    state.manager.store.save_profile(Profile(profile_id='p3', name='eve', browser=BrowserKind.ABS))
    form = TasksPage(state).form
    form.task = make_task(**({'is_headless': True} | changes))
    assert form._generate_window_text() == text


def test_first_task_of_a_new_person(state: GuiState):
    """Есть свои профили — задача идёт в них, пусто — в новые."""
    form = TasksPage(state).form
    assert form.generate_task().uses_new_profiles is not bool(state.manager.store.list_profiles())
    for profile in state.manager.store.list_profiles():
        state.manager.store.delete_profile(profile.profile_id)
    assert form.generate_task().uses_new_profiles
