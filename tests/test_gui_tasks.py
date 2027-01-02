import asyncio
import json
import re
import sys
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from time import monotonic
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from urllib.parse import urlsplit

import pytest
from nicegui import app, ui
from nicegui.testing import User, UserInteraction, user_simulation
from patchright._impl._errors import TargetClosedError

from antidetect.abs_install import AbsInstallError
from antidetect.ai.actions import ActionError
from antidetect.ai.agent import RefusedError
from antidetect.ai.catalog import ModelCatalog
from antidetect.ai.constants import (
    ASK_FILE_TEXT,
    BROKEN_OFF_TEXT,
    FILE_ANSWERS,
    NO_CHECK_TEXT,
    TALK_FILE,
    TASK_FILE,
)
from antidetect.ai.five_sim import FiveSimClient, FiveSimError
from antidetect.ai.model import ModelError
from antidetect.ai.path import PathBook
from antidetect.ai.run_queue import RunSlot
from antidetect.ai.service import AiService, AiUnavailableError
from antidetect.ai.structures import (
    AfterRun,
    AiRun,
    AiTask,
    CountryOffer,
    EntryKind,
    LearnedNotes,
    MadeUpValue,
    ModelInfo,
    NewProfiles,
    NumberChoice,
    OperatorOffer,
    RentedNumber,
    ResultNames,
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
from antidetect.ai.value_book import ValueBook
from antidetect.browser import BrowserUnavailableError, ChromeSetup
from antidetect.constants import HEADLESS_TRACE_WARNING
from antidetect.gui.ai_settings import AiSettings, ModelField, SourceDialog
from antidetect.gui.app import GuiShell
from antidetect.gui.constants import (
    AFTER_RUN_HINT,
    CARD_WARNING,
    LIST_FILE_HINT,
    NUMBER_LIMIT_ROWS,
    TASK_EXAMPLES,
    TRIAL_FAILED_TEXT,
)
from antidetect.gui.experience import ExperienceView
from antidetect.gui.language import LANGUAGE
from antidetect.gui.number_panel import NumberPanel
from antidetect.gui.profiles import ProfilesPage
from antidetect.gui.run_words import RunWords
from antidetect.gui.state import GuiState
from antidetect.gui.structures import TaskExample
from antidetect.gui.tasks import TasksPage
from antidetect.gui.widgets import FolderOpener, Toast
from antidetect.manager import (
    ProfileManager,
    ProfileOpenElsewhereError,
    ProfileStartCancelledError,
)
from antidetect.structures import AiSource, BrowserKind, GeoInfo, Profile, utc_now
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
    ({'profile_ids': ['p1', 'gone']}, {}, 'profile of this task is deleted'),
    ({'text_by_name_by_profile': {}}, {}, '{email} has no value$'),
    (
        {'uses_new_profiles': True, 'new_profiles': NewProfiles(count=3), 'text_by_name_by_profile': {'new-2': {'email': 'bob@mail.example'}}},
        {},
        '{email} has no value in 2 of 3 runs',
    ),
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


def save_run(state: GuiState, status: RunStatus, **changes) -> AiRun:
    """Прогон, который остался в папке данных."""
    task = make_task(notes='The code comes in a minute')
    state.ai.save_task(task)
    fields = {
        'task_id': task.task_id,
        'profile_id': 'p1',
        'profile_name': 'ann',
        'model': 'dear',
        'status': status,
        'entries': [
            RunEntry(kind=EntryKind.PERSON, text=task.prompt),
            RunEntry(kind=EntryKind.STEP, text='click button "Log in"', seen='A login form', outcome='ok'),
        ],
        # Часы Windows в Python 3.11 стоят по 16 мс, а порядок прогонов видно по времени.
        'created_at': utc_now() + timedelta(microseconds=len(state.ai.run_by_id)),
    }
    run = AiRun(**(fields | changes))
    state.ai._save_run(run)

    return run


def open_browser(
    state: GuiState,
    run_id: str | None = None,
    tabs: tuple[str, ...] = (),
    is_headless: bool = False,
) -> SimpleNamespace:
    """Открытый браузер профиля p1: чей он, есть ли у него окно и какие вкладки в нём открыл человек."""
    session = SimpleNamespace(
        profile=state.manager.store.get_profile('p1'),
        run_id=run_id,
        list_tabs=lambda: [*tabs],
        plan=SimpleNamespace(display_language=None, languages=[], headless=is_headless),
        context=None,
    )
    state.manager.determine_state('p1').session = session

    return session


def find_area(user: User, name: str) -> ui.textarea:
    """Многострочное поле по имени, которое говорит программа чтения с экрана."""
    [area] = [area for area in user.find(ui.textarea).elements if area.props.get('aria-label') == name]

    return area


def find_icon(user: User, label: str) -> ui.button:
    """Кнопка со значком, её имя знает только программа чтения с экрана."""
    [button] = [button for button in user.find(ui.button).elements if button.props.get('aria-label') == label]

    return button


def test_history_survives_a_restart(state: GuiState):
    """После перезапуска история на месте, а прерванный прогон не выглядит работающим."""
    run = save_run(state, status=RunStatus.RUNNING)
    reloaded = AiService(state.manager)
    assert reloaded.run_by_id[run.run_id].status is RunStatus.STOPPED
    assert reloaded.task_by_id[run.task_id].notes == 'The code comes in a minute'
    assert not reloaded.count_busy()


@pytest.mark.parametrize('file_name', ['ai/t1/task.json', 'ai/t1/r1/run.json'])
def test_file_cut_inside_letter_is_left_out(tmp_path: Path, file_name: str):
    """
    Питание пропало во время записи, файл кончился половиной русской буквы: приложение запускается без этой записи.

    Молча задача не пропадает: окно назовёт её файл.
    """
    path = tmp_path / file_name
    path.parent.mkdir(parents=True)
    path.write_bytes('{"prompt": "Войди'.encode()[:-1])
    service = AiService(ProfileManager(tmp_path))
    assert (service.task_by_id, service.run_by_id, service.lost_runs) == ({}, {}, [])
    assert service.manager.store.broken_paths == {path}


@pytest.mark.parametrize('file_name', ['ai/t1/task.json', 'ai/t1/r1/run.json'])
def test_file_with_wrong_value_is_left_out(tmp_path: Path, file_name: str):
    """Файл правили руками или его записала версия новее этой: приложение запускается без этой записи."""
    path = tmp_path / file_name
    path.parent.mkdir(parents=True)
    path.write_text('{"source_by_name": {"email": "typed"}}', encoding='utf-8')
    service = AiService(ProfileManager(tmp_path))
    assert (service.task_by_id, service.run_by_id) == ({}, {})


def test_talk_cut_inside_letter_opens(state: GuiState):
    """
    Приложение убили во время записи разговора с моделью: целые строки видны, половины последней нет.

    U+2028 из текста страницы строку не делит.
    """
    run = save_run(state, status=RunStatus.STOPPED)
    entry = TalkEntry(kind=TalkKind.STEP, question='Цена\u2028100', answer='Вход')
    lines = '\n'.join([entry.model_dump_json()] * 2)
    talk_path = state.ai.get_run_folder(run) / TALK_FILE
    talk_path.write_bytes(lines[:lines.rindex('Вход') + 1].encode()[:-1])
    assert state.ai.read_talk(run) == [entry]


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
            'source_by_name': {'email': later},
            'number': later,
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


async def test_task_deleted_forever_leaves_no_files(state: GuiState):
    """Мимо корзины вместе с задачей уходят значения и снимки."""
    run = save_run(state, status=RunStatus.DONE)
    await state.ai.delete_task(run.task_id, is_forever=True)
    assert not list(state.ai.folder.rglob('*.json'))


async def test_field_for_each_value(state: GuiState):
    """Слово в скобках сразу даёт поле, модель выбирается с ценой."""
    connect(state, model='')
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(page.form.generate_task())
            page.form.runs._toggle()
            await page.form.runs.show_sources()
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
        with user:
            page.open_form(page.form.generate_task())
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
            page.open_form(page.form.generate_task())
        with user:
            await page.form.runs.show_sources()
        assert not asked
        with user:
            await page.form.runs.source_field.model_field._load_opened()
        assert asked == [VENICE_URL]


async def test_failed_run_offers_another_model(state: GuiState):
    """Упавший прогон показывает шаги и путь дальше."""
    connect(state)
    run = save_run(state, status=RunStatus.FAILED)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        assert [row['now'] for row in page.task_list.table.rows] == ['Failed']
        with user:
            page.open_task(run.task_id)
        await user.should_see('A login form')
        await user.should_see('Clicked “Log in”')
        await user.should_see('Or tell the AI something and go on')
        with user:
            page.run_page.actions.edit_task()
        await user.should_see('Experience of this task')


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
        with user:
            page.open_form(page.form.generate_task())
        user.find(kind=ui.textarea).type('Sign up with {mobile}, then type {code} and {promo code}')
        await user.should_see('I type it')
        with user:
            page.form.values.pick_kind('mobile', ValueKind('number'))
        await user.should_see('Phone number from 5sim')
        assert find_icon(user, 'Number for mobile: Choose a number…').text == 'Choose a number…'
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
            page.form.values.pick_kind('phone', ValueKind('number'))
        await user.should_not_see('Phone number from 5sim')
    assert page.form.task.source_by_name['code'].kind is ValueKind.OWN


async def test_code_without_a_number(state: GuiState):
    """Код из 5sim есть, а номера нет: форма говорит, чего не хватает."""
    connect(state)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(page.form.generate_task())
        user.find(kind=ui.textarea).type('Type {code of the letter}')
        await user.should_see('I type it')
        with user:
            page.form.values.pick_kind('code of the letter', ValueKind('code'))
        await user.should_see('Choose “5sim number” for the phone number too.')


async def test_new_service_keeps_the_country(state: GuiState, shop: SimpleNamespace):
    """Сервис сменили: страна и оператор остаются, если номера есть, иначе выбирать нечего."""
    chosen: list[NumberChoice] = []
    panel = NumberPanel(state=state, on_choose=chosen.append)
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
    panel = NumberPanel(state=state, on_choose=chosen.append)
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
            settings_page.sim_account._save_key(' other-key ')
        await user.should_see(text)
    assert state.manager.store.settings.five_sim_key == 'other-key'


async def test_empty_limit_keeps_money(state: GuiState):
    """Поле «Ask me after» очистили или вписали минус: прежняя сумма остаётся, и пустое поле показывает её снова."""
    store = state.manager.store
    store.save_settings(store.settings.model_copy(update={'ai_max_cost_usd': 5.0}))
    settings_page = AiSettings(state)
    async with user_simulation(settings_page.render) as user:
        await user.open('/')
        for value in (-5, None):
            settings_page.limit_input.set_value(value)
            state.typed_saves.flush()
            assert store.settings.ai_max_cost_usd == 5.0
        UserInteraction(user=user, elements={settings_page.limit_input}, target=None).trigger('blur')
        assert settings_page.limit_input.value == 5.0
        settings_page.limit_input.set_value(7)
        state.typed_saves.flush()
    assert store.settings.ai_max_cost_usd == 7.0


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
        with user:
            page.open_form(page.form.generate_task())
        user.find(kind=ui.textarea).type('Sign up with {password}')
        await user.should_see('I type it')
        values = page.form.values
        with user:
            values.pick_kind('password', ValueKind('password'))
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
            page.open_form(page.form.generate_task())
        with user:
            await page.form.runs.show_sources()
            assert (page.form.task.source_id, page.form.task.model) == ('s1', 'dear')
            await page.form.runs.source_field.take(other)
        assert (page.form.task.source_id, page.form.task.model) == ('s2', 'local')
    assert [source.model for source in state.manager.store.settings.ai_sources] == ['dear', 'local']


async def test_connect_an_ai_in_settings(state: GuiState):
    """Ключ, модель, «Save» — и нейросеть в списке настроек."""
    settings_page = AiSettings(state)
    async with user_simulation(settings_page.render) as user:
        await user.open('/')
        await user.should_see('No AI yet')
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
    run.numbers = [RentedNumber(order_id=1, phone='+491510000', product='amazon', country='germany', price=0.48, is_open=False)]
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_tab('results')
            assert [row['outcome'] for row in page.results.table.rows] == ['Success']
            page.results.filters._pick('failed')
            assert not page.results.table.rows
            page.results.filters._pick('all')
            page.results._set_search(SimpleNamespace(value='fb-1'))
            page.results._open(SimpleNamespace(args={'run_id': page.results.table.rows[0]['run_id']}))
        await user.should_see('FB-1')
        with user:
            page.run_page._show_details()
        await user.should_see('Found')
        await user.should_see('Answers of the AI')
        await user.should_see('germany, amazon, $0.48: cancelled, money returned')


async def test_answers_of_ai_are_shown(state: GuiState):
    """Вкус и цвет ИИ выбрал сам: ответы в столбце Remark и в прогоне. Сомнительный ответ там не стоит."""
    connect(state)
    run = save_run(state, status=RunStatus.DONE, verdict=Verdict.SUCCESS)
    run.made_up_values = [
        MadeUpValue(field_name='Flavour', text='Strawberry', host='sweets.example'),
        MadeUpValue(field_name='Colour', text='Pink', host='shop.example'),
        MadeUpValue(field_name='Guests', text='2', host='shop.example', is_maybe_given=True),
    ]
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_tab('results')
            [row] = page.results.table.rows
            assert row['remark'] == 'Filled in by the AI itself: Flavour: Strawberry, Colour: Pink'
            page.show_run(run)
            page.run_page._show_details()
        for text in ('Filled in by the AI itself', 'Flavour, sweets.example', 'Strawberry', 'Guests, shop.example'):
            await user.should_see(text)
        await user.should_see('Maybe your words in another form')
        with user:
            page.run_page.show(save_run(state, status=RunStatus.DONE))
        await user.should_not_see('Filled in by the AI itself')


async def test_many_results_come_in_pages(state: GuiState):
    """Строк больше сотни: таблица делит их на страницы. Все разом браузер рисует секундами, и окно теряет связь с приложением."""
    run = save_run(state, status=RunStatus.DONE)
    for index in range(119):
        state.ai.run_by_id[f'r{index}'] = run.model_copy(update={'run_id': f'r{index}'})
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_tab('results')
            table = page.results.table
            assert (len(table.rows), table.pagination['rowsPerPage'], 'hide-pagination' in table.props) == (120, 100, False)
            page.results.filters._pick('failed')
            assert 'hide-pagination' in table.props


async def test_files_of_run_are_listed(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Сайт отдал файлы: в прогоне их имена, пароль в имени скрыт, кнопка открывает их папку. Без файлов нет ни того, ни другого."""
    connect(state)
    open_folder = Mock()
    monkeypatch.setattr(FolderOpener, 'open_folder', open_folder)
    run = save_run(state, status=RunStatus.DONE, verdict=Verdict.SUCCESS, text_by_name={'password': 'Sofa-771'})
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.show_run(run)
            page.run_page._show_details()
        await user.should_not_see('Open the folder')
        run.files = ['report.pdf', 'orders Sofa-771.csv']
        with user:
            page.run_page.show(run)
        await user.should_see('2 files')
        await user.should_see('report.pdf\norders {password}.csv')
        user.find('Open the folder').click()
    open_folder.assert_called_once_with(state.ai.get_files_folder(run))


async def test_folder_opens_only_on_this_computer(state: GuiState):
    """Окно открыто с другого компьютера или из Docker: кнопок «Open the folder» нет, открывать папку там нечем."""
    connect(state)
    state.is_local = False
    state.ai.lists.save(list_name='emails', lines=['ann@mail.example'])
    run = save_run(state, status=RunStatus.DONE, verdict=Verdict.SUCCESS, files=['report.pdf'])
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.show_run(run)
            page.run_page._show_details()
        await user.should_see('report.pdf')
        await user.should_not_see('Open the folder')
        for list_name in (None, 'emails'):
            with user:
                page.open_tab('lists')
                page.lists.open_list(list_name)
            await user.should_not_see('Open the folder')
            await user.should_not_see(LIST_FILE_HINT)


async def test_list_says_who_needs_it(state: GuiState):
    """Пустой список красный, только когда его ждёт задача, и говорит какая. Ничей пустой список никого не держит."""
    connect(state)
    state.ai.lists.save(list_name='emails', lines=['ann@mail.example'])
    state.ai.lists.save(list_name='old', lines=[])
    task = AiTask(
        task_id='t9',
        name='Accounts',
        prompt='Sign up with {email}',
        profile_ids=['p1', 'p2'],
        source_by_name={'email': ValueSource(kind=ValueKind.LIST, list_name='emails')},
    )
    state.ai.save_task(task)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_tab('lists')
            page.lists.open_list('emails')
        labels = {label.text: 'bad' in label.classes for label in page.lists.names_box.descendants() if isinstance(label, ui.label)}
        assert labels == {'emails': False, '1 line': True, 'old': False, '0 lines': False}
        await user.should_see('takes 2 lines for each start')
        with user:
            state.ai.lists.save(list_name='emails', lines=['ann@mail.example', 'bob@mail.example'])
            page.lists.refresh()
        assert not any('bad' in element.classes for element in page.lists.view_box.descendants() if element.visible)
        user.find(kind=ui.button, content='Accounts').click()
        assert (page.tabs.value, page.form.task.task_id) == ('tasks', 't9')


async def test_start_that_cannot_be_asks_nothing(state: GuiState):
    """Список кончился: сначала форма с причиной, вопроса «Start 2 runs?» перед ней нет. Строк хватает, и вопрос есть."""
    connect(state)
    for profile_id in ('p1', 'p2'):
        state.manager.store.save_profile(Profile(profile_id=profile_id, name=profile_id))
    state.ai.lists.save(list_name='emails', lines=[])
    state.ai.save_task(AiTask(
        task_id='t9',
        prompt='Sign up with {email}',
        profile_ids=['p1', 'p2'],
        source_id='s1',
        model='dear',
        source_by_name={'email': ValueSource(kind=ValueKind.LIST, list_name='emails')},
    ))
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            await page._ask_start('t9')
        await user.should_not_see('Start 2 runs?')
        assert (page.is_form_open, 'fitting lines' in page.form.card.refusal_label.text) == (True, True)
        state.ai.lists.save(list_name='emails', lines=['ann@mail.example', 'bob@mail.example'])
        with user:
            await page._ask_start('t9')
        await user.should_see('Start 2 runs?')


async def test_results_add_up_money(state: GuiState):
    """Сумма считается по показанным прогонам, прогоны запуска стоят по порядку."""
    connect(state)
    save_run(state, status=RunStatus.DONE, profile_name='Old', verdict=Verdict.FAILED, cost_usd=0.4)
    for number in range(1, 4):
        run = save_run(state, status=RunStatus.DONE, profile_name=f'Shop {number}', verdict=Verdict.UNCLEAR, cost_usd=0.02)
        run.batch_id = 'new'
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_tab('results')
            rows = sorted(page.results.table.rows, key=lambda row: row['started'], reverse=True)
            assert [row['profile'] for row in rows] == ['Shop 1', 'Shop 2', 'Shop 3', 'Old']
            assert page.results.total_label.text == '2 starts, $0.46 for the AI'
            page.results.filters._pick('unclear')
            assert page.results.total_label.text == '1 start, $0.060 for the AI'
            page.results.filters._pick('success')
            assert page.results.total_label.text == ''


async def test_working_run_comes_after_its_end(state: GuiState):
    """Прогон ещё идёт: его место на странице задачи, в Results он приходит, когда закончит."""
    connect(state)
    runs = [save_run(state, status=RunStatus.RUNNING, profile_name=name) for name in ('works', 'opens')]
    runs[1].is_opening = True
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_tab('results')
        await user.should_see('What the AI finds comes here as soon as a run ends.')
        runs[1].status, runs[1].result_by_name = RunStatus.DONE, {'order': 'FB-1', 'price': '9 EUR'}
        runs[1].is_opening = False
        with user:
            page.results.refresh()
        cells = [(row['profile'], row['found_0'], row['found_1']) for row in page.results.table.rows]
        assert cells == [('opens', 'FB-1', '9 EUR')]


async def test_runs_go_on_after_restart(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Приложение убито посреди запуска: прогоны идут дальше по два, удалённый профиль назван, свои остановки не в счёт."""
    connect(state)
    names = ['a', 'b', 'c', 'gone']
    for name in names[:3]:
        state.manager.store.save_profile(Profile(profile_id=name, name=name))
    task = make_task(prompt='Log in', parallel=2)
    state.ai.save_task(task)
    for name, status in zip(names, (RunStatus.RUNNING, RunStatus.ASKING, RunStatus.WAITING, RunStatus.RUNNING), strict=True):
        fields = {'profile_id': name, 'profile_name': name, 'batch_id': 'b1', 'source_id': 's1'}
        save_run(state, status=status, task_id=task.task_id, **fields)
    save_run(state, status=RunStatus.STOPPED, task_id=task.task_id, batch_id='b0', profile_name='by hand')
    state.ai = AiService(state.manager)
    state.ai.max_start_delay_s = 0.5
    names_at_work: list[str] = []
    site = asyncio.Event()

    async def work(run: AiRun, slot: RunSlot, is_continued: bool):
        names_at_work.append(run.profile_name)
        await site.wait()
        run.status = RunStatus.DONE

    monkeypatch.setattr(state.ai, '_work', work)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        await user.should_see('ABS was closed in the middle of 4 runs.')
        user.find('Go on').click()
        await user.should_see('The profile gone is deleted: start the task in another one.')
        assert (page.task_id, page.batch_id, page.run_id) == (task.task_id, 'b1', None)
        await wait_until(lambda: len(names_at_work) > 1, 'два прогона не начались')
        await asyncio.sleep(0.1)
        assert names_at_work == ['a', 'b']
        site.set()
        await wait_until(lambda: not state.ai.count_busy(), 'прогоны не кончились')
        assert names_at_work == ['a', 'b', 'c']
        await user.should_see('ABS was closed in the middle of 1 run.')
        user.find('Leave as is').click()
        await user.should_not_see('ABS was closed')
    assert not AiService(state.manager).list_broken_off()


def test_old_broken_off_run_is_left(state: GuiState):
    """Прогон, оборванный позавчера, продолжить не предлагают: 3.1 оставляла такие в папке."""
    old_run = save_run(state, status=RunStatus.RUNNING)
    before = datetime.now(UTC) - timedelta(days=2)
    old_run.created_at = before
    for entry in old_run.entries:
        entry.created_at = before
    state.ai._save_run(old_run)
    new_run = save_run(state, status=RunStatus.RUNNING)
    service = AiService(state.manager)
    assert service.run_by_id[old_run.run_id].status is RunStatus.STOPPED
    assert [run.run_id for run in service.list_broken_off()] == [new_run.run_id]


async def test_quit_breaks_off_but_stop_does_not(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Выход из приложения обрывает прогоны, их предложат продолжить. Остановленный человеком прогон не предлагают."""
    connect(state)
    state.manager.store.save_profile(Profile(profile_id='p2', name='bob'))
    monkeypatch.setattr(ChromeSetup, 'check_browser', lambda self, browser: None)

    async def work(run: AiRun, slot: RunSlot, is_continued: bool):
        await asyncio.sleep(60.0)

    monkeypatch.setattr(state.ai, '_work', work)
    stopped, broken = await state.ai.start(make_task(prompt='Log in', profile_ids=['p1', 'p2']))
    await state.ai.stop(stopped)
    await state.ai.stop_all()
    assert [run.entries[-1].text for run in (stopped, broken)] == ['Stopped', BROKEN_OFF_TEXT]
    assert [run.run_id for run in AiService(state.manager).list_broken_off()] == [broken.run_id]


async def test_profile_where_ai_works(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """На странице профилей видно, где работает нейросеть. Stop там спрашивает, и прогон остановлен, а не упал."""
    connect(state)
    monkeypatch.setattr(ChromeSetup, 'check_browser', lambda self, browser: None)

    async def work(run: AiRun, slot: RunSlot, is_continued: bool):
        run.status = RunStatus.RUNNING
        await asyncio.sleep(60.0)

    monkeypatch.setattr(state.ai, '_work', work)
    closed_ids: list[str] = []
    monkeypatch.setattr(state.manager, 'stop', AsyncMock(side_effect=closed_ids.append))
    shown_runs: list[AiRun] = []
    page = ProfilesPage(
        state=state,
        open_proxies=lambda: None,
        connect_script=lambda profile_id: None,
        open_run=shown_runs.append,
        open_logins=print,
    )
    event = SimpleNamespace(args={'profile_id': 'p1'})
    async with user_simulation(page.render) as user:
        await user.open('/')
        assert page.table.rows[0]['action'] == 'start'
        [run] = await state.ai.start(make_task(prompt='Log in'))
        await wait_until(lambda: page.table.rows[0]['state_text'] == 'AI task', 'пометки нет')
        with user:
            await page._handle_row_event('open_run', event)
            await page._handle_row_event('stop', event)
        await user.should_see('The AI works in ann')
        assert (run.status, closed_ids, shown_runs) == (RunStatus.RUNNING, [], [run])
        user.find(kind=ui.button, content='Stop').click()
        await wait_until(lambda: closed_ids == ['p1'], 'браузер не закрыт')
        assert (run.status, run.verdict_reason) == (RunStatus.STOPPED, 'Stopped')
        await wait_until(lambda: page.table.rows[0]['state_text'] != 'AI task', 'пометка осталась')


async def test_repeat_in_profiles_of_runs(state: GuiState):
    """Прогоны создали профили: повтор предлагает работать в них же, с тем, что было вписано. Удалённый профиль не в счёт."""
    connect(state)
    password = ValueSource(kind=ValueKind.PASSWORD)
    task = make_task(
        prompt='Sign up with {email} and {password}',
        uses_new_profiles=True,
        new_profiles=NewProfiles(count=3),
        source_by_name={'password': password},
    )
    state.ai.save_task(task)
    for index in (1, 2, 3):
        save_run(
            state,
            status=RunStatus.DONE,
            task_id=task.task_id,
            batch_id='b1',
            profile_id=f'made-{index}',
            row_id=f'new-{index}',
            text_by_name={'email': f'{index}@mail.example', 'password': 'Old-1'},
        )
        if index < 3:
            state.manager.store.save_profile(Profile(profile_id=f'made-{index}', name=f'Shop {index}'))
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task(task.task_id)
        user.find('Edit').click()
        await user.should_see('The 2 profiles of these runs are still there.')
        user.find('Run in them again').click()
        await user.should_see('Start 2 runs')
    repeat = page.form.task
    assert (repeat.uses_new_profiles, repeat.profile_ids) == (False, ['made-1', 'made-2'])
    assert [repeat.text_by_name_by_profile[row_id] for row_id in repeat.row_ids] == [
        {'email': '1@mail.example'},
        {'email': '2@mail.example'},
    ]
    assert repeat.source_by_name['password'] == password


async def test_start_stays_in_view(state: GuiState):
    """Start стоит под полями, а не в конце их прокрутки, и считает прогоны этих полей."""
    connect(state)
    state.manager.store.save_profile(Profile(profile_id='p2', name='bob'))
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(make_task(profile_ids=['p1', 'p2']))
        [fields] = [box for box in page.view_box.descendants() if 'form-fields' in box.classes]
        assert page.form.card.start_button not in list(fields.descendants())
        assert page.form.card.start_button.text == 'Start 2 runs'


async def test_form_names_windows_that_stay(state: GuiState):
    """Прогон не закрывает чужое окно, форма говорит об этом, когда окна вообще есть."""
    connect(state)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        for is_headless in (True, False):
            with user:
                page.open_form(make_task(prompt='Log in', profile_ids=['p1'], is_headless=is_headless))
                page.form.runs._toggle()
            await (user.should_not_see if is_headless else user.should_see)(AFTER_RUN_HINT)


async def test_passwords_are_shown_as_dots(state: GuiState):
    """Пароль закрыт точками в таблице, в подробностях и в строке списка, глаз открывает его до другого прогона."""
    connect(state)
    run, other_run = [
        save_run(
            state,
            status=RunStatus.DONE,
            text_by_name={'email': 'kim@mail.example', 'door': 'Made-By-App-7', 'password': f'Sofa-{number}'},
            secret_names=['door'],
            line_by_list={'accounts': f'kim@mail.example;Sofa-{number}'},
        )
        for number in (1, 2)
    ]
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_tab('results')
            assert page.results.table.rows[0]['used'] == 'email: kim@mail.example, door: ••••••••, password: ••••••••'
            page.show_run(run)
            page.run_page._show_details()
        await user.should_see('kim@mail.example;{password}')
        await user.should_not_see('Made-By-App-7')
        assert find_icon(user, 'Copy password').props['data-copy'] == 'Sofa-1'
        for is_shown in (True, False, True):
            UserInteraction(user=user, elements={find_icon(user, 'Show or hide password')}, target=None).click()
            await (user.should_see if is_shown else user.should_not_see)('Sofa-1')
        run.entries.append(RunEntry(kind=EntryKind.STEP, text='click button "Next"', outcome='ok'))
        with user:
            page.run_page.show(run)
        await user.should_see('Sofa-1')
        with user:
            page.run_page.show(other_run)
        await user.should_not_see('Sofa-2')


async def test_outcome_is_marked_by_person(state: GuiState):
    """«Mark as…» предлагает другие итоги. Отмеченный успехом прогон успешен сразу, и путь к цели остаётся."""
    connect(state)
    run = save_run(state, status=RunStatus.DONE, verdict=Verdict.UNCLEAR, verdict_reason='No answer', is_reason_by_ai=True)
    task = state.ai.task_by_id[run.task_id]
    task.path = TaskPath(run_id=run.run_id)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task(run.task_id)
        await user.should_see('The AI is not sure: No answer')
        titles = [part.text for part in page.run_page.button_box.descendants() if isinstance(part, ui.item_section)]
        assert titles[titles.index('Mark as…') + 2:][:2] == ['Success', 'Failed']
        user.find(kind=ui.button, content='It is right').click()
        await user.should_see('Marked by you')
    assert (run.verdict is Verdict.SUCCESS, run.is_verdict_by_person) == (True, True)
    assert task.path.run_id == run.run_id


def test_verdict_of_the_person_wins(state: GuiState):
    """Человек сказал «не вышло»: путь этого прогона больше не повторяется по памяти."""
    run = save_run(state, status=RunStatus.DONE)
    task = state.ai.task_by_id[run.task_id]
    task.path = TaskPath(run_id=run.run_id, prompt='x')
    state.ai.set_verdict(run=run, verdict=Verdict.FAILED)
    reloaded = AiService(state.manager)
    assert reloaded.run_by_id[run.run_id].is_verdict_by_person
    assert not reloaded.task_by_id[run.task_id].path.run_id


async def test_way_is_kept_without_notes(state: GuiState):
    """Прогон удался, а запрос заметок сорвался: путь всё равно запомнен, следующий прогон дешевле."""
    run = save_run(state, status=RunStatus.DONE)

    async def judge():
        run.verdict = Verdict.SUCCESS

    agent = SimpleNamespace(
        judge=judge,
        learn=AsyncMock(side_effect=ModelError('openrouter.ai does not answer')),
        path=PathBook(path=TaskPath(), prompt='x', rules='', book=ValueBook({})),
        is_led=False,
    )
    with pytest.raises(ModelError):
        await state.ai._learn(run=run, agent=agent, is_new=True)
    assert AiService(state.manager).task_by_id[run.task_id].path.run_id == run.run_id


async def test_ai_connected_from_a_task_is_chosen(state: GuiState):
    """«Connect an AI…» прямо в задаче: после «Save» задача работает с ней, а не с прежней."""
    connect(state)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(page.form.generate_task())
            page.form.runs._toggle()
        user.find('Connect an AI…').click()
        await user.should_see('Create a key at Venice')
        dialog = page.form.runs.source_field.source_dialog
        with user:
            await dialog._set_key(SimpleNamespace(value='k2'))
        user.find('Save').click()
        await wait_until(lambda: page.form.task.source_id == dialog.source.source_id, 'the old AI stays')
    assert page.form.task.model == 'qwen-4-35b-a3b'


@pytest.mark.parametrize(('typed_url', 'url'), [
    ('api.example.com/v1', 'https://api.example.com/v1'),
    ('https://api.example.com/v1', 'https://api.example.com/v1'),
    ('192.168.1.10:1234/v1', 'http://192.168.1.10:1234/v1'),
])
async def test_address_is_taken_by_save(state: GuiState, typed_url: str, url: str):
    """
    Ключ введён раньше адреса, адрес без «https://», и сразу «Save»: AI сохранён с ключом и зовётся именем сервера.

    Chrome сообщает, что человек ушёл с адреса, уже после щелчка по «Save».
    """
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(page.form.generate_task())
        user.find('Connect an AI…').click()
        await user.should_see('Create a key at Venice')
        dialog = page.form.runs.source_field.source_dialog
        user.find('Other').click()
        await user.should_see('Address')
        with user:
            await dialog._set_key(SimpleNamespace(value='k2'))
            dialog.url_input.set_value(typed_url)
        user.find('Save').click()
        await wait_until(lambda: state.manager.store.settings.ai_sources, 'the AI is not saved')
    [source] = state.manager.store.settings.ai_sources
    assert (source.url, source.key, source.model) == (url, 'k2', 'qwen-4-35b-a3b')
    assert source.name == urlsplit(url).hostname


async def test_missing_part_of_ai_is_named(state: GuiState):
    """«Check» без ключа и без адреса говорит, чего не хватает, а не молчит."""
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        user.find('Connect an AI…').click()
        await user.should_see('Create a key at Venice')
        [check_button] = [button for button in user.find(ui.button).elements if button.text == 'Check']
        UserInteraction(user=user, elements={check_button}, target=None).click()
        await user.should_see('Add the key first.')
        user.find('Other').click()
        await user.should_see('Address')
        UserInteraction(user=user, elements={check_button}, target=None).click()
        await user.should_see('Type the address first.')


async def test_key_of_own_server_can_be_changed(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Свой сервер не принял ключ: форма даёт кнопку, а в окне есть и адрес, и поле ключа."""
    connect(state, name='LiteLLM', url='http://127.0.0.1:4000/v1', model='')
    monkeypatch.setattr(ModelCatalog, 'fetch', AsyncMock(side_effect=ModelError('LiteLLM does not accept the API key')))
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(page.form.generate_task())
        await user.should_see('does not accept the API key')
        with user:
            page.form.runs._toggle()
        user.find('Change this AI…').click()
        await user.should_see('API key')
        dialog = page.form.runs.source_field.source_dialog
        assert dialog.url_input.value == 'http://127.0.0.1:4000/v1'
        with user:
            await dialog._pick_provider('local')
            dialog.url_input.set_value('http://127.0.0.1:4000/v1')
            await dialog._take_url()
            await dialog._pick_provider('other')
        assert dialog.url_input.value == 'http://127.0.0.1:4000/v1'


async def test_email_from_list_comes_without_password(state: GuiState):
    """Строки «почта:пароль»: для {email} сразу часть 1, для пароля часть 2, следующая видна, пароль только по краям."""
    connect(state)
    state.ai.lists.save('emails', ['ann@mail.example:first-1', 'bob@mail.example:second-2'])
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(page.form.generate_task())
        user.find(kind=ui.textarea).type('Log in with {email} and {mail pass}')
        await user.should_see('mail pass')
        with user:
            for name in ('email', 'mail pass'):
                page.form.values.pick_kind(name, ValueKind('list'))
        await user.should_see('Each run takes the top line out: ann@mail.example, bob@mail.example')
        await user.should_see('Each run takes the top line out: f••••••••1, s••••••••2')
        fields = list(page.form.values.box.default_slot.children)
        with user:
            page.form.values.refresh()
        # Поля, нарисованные ещё раз через полсекунды, закрывали меню, которое человек уже открыл.
        assert page.form.values.box.default_slot.children == fields
    assert [source.part for source in page.form.task.source_by_name.values()] == [1, 2]


async def test_typing_goes_on_while_runs_take_lines(state: GuiState):
    """Прогон взял строку списка: поле, в котором печатает человек, то же самое, а надпись под списком новая."""
    connect(state)
    state.ai.lists.save('emails', ['ann@mail.example', 'bob@mail.example'])
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            email = ValueSource(kind=ValueKind.LIST, list_name='emails')
            page.open_form(make_task(prompt='Send {email} to {city}', source_by_name={'email': email}))
        await user.should_see('Each run takes the top line out: ann@mail.example, bob@mail.example')
        [city_input] = [field for field in page.form.values.box.descendants() if isinstance(field, ui.input)]
        state.ai.lists.take(list_name='emails', parts=[0], line_format=email.line_format)
        with user:
            page.form.refresh()
        await user.should_see('Each run takes the top line out: bob@mail.example')
        assert not city_input.is_deleted


async def test_empty_list_of_task_without_profiles(state: GuiState):
    """Пустой список и ни одного профиля: форма открывается, а строки «почта:пароль» потом сами делятся на части."""
    connect(state)
    state.ai.lists.save('emails', [])
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            email = ValueSource(kind=ValueKind.LIST, list_name='emails')
            page.open_form(make_task(prompt='Send {email}', profile_ids=[], source_by_name={'email': email}))
        await user.should_see('0 left, 1 needed.')
        state.ai.lists.save('emails', ['ann@mail.example:pw1'])
        with user:
            page.form.refresh()
        await user.should_see('Each run takes the top line out: ann@mail.example')


@pytest.mark.parametrize('kind', [ValueKind.LIST, ValueKind.TWO_FACTOR])
async def test_deleted_list_is_not_replaced(state: GuiState, kind: ValueKind):
    """
    Список задачи удалили, а рядом лежит чужой: форма говорит, что строк нет, и чужие не берёт. Вернули список, и задача
    прежняя. Строки, вставленные в форме, заводят его заново.
    """
    connect(state)
    state.ai.lists.save('emails', ['ann@mail.example:pw1'])
    state.ai.lists.save('watches', ['diver', 'chrono'])
    source = ValueSource(kind=kind, list_name='watches')
    task = make_task(prompt='Find {product}', profile_ids=['p1'], source_by_name={'product': source})
    state.ai.save_task(task)
    trash_id = state.ai.list_trash.put('watches')
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(state.ai.task_by_id[task.task_id])
        await user.should_see('0 left, 1 needed.')
        page.form.save()
        assert state.ai.task_by_id[task.task_id].source_by_name['product'].list_name == 'watches'
        state.ai.list_trash.restore(trash_id)
        with user:
            page.form.refresh()
        await user.should_see('Each run takes the top line out:')
        state.ai.list_trash.put('watches')
        with user:
            page.form.values._open_lines('product')
            page.form.values.text_by_pasted_name['product'] = 'gmt'
            page.form.values._add_lines('product')
    assert (state.ai.lists.read('watches'), state.ai.lists.read('emails')) == (['gmt'], ['ann@mail.example:pw1'])


async def test_new_list_keeps_the_one_of_its_name(state: GuiState):
    """Новый список «emails» при живом «Emails»: для диска Мака и Windows это один файл, открывается он сам."""
    state.ai.lists.save('Emails', ['bob@mail.example'])
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_tab('lists')
            page.lists._create(name_input=SimpleNamespace(value=' emails '), dialog=ui.dialog())
        await user.should_see('bob@mail.example')
    assert state.ai.lists.list_names() == ['Emails']


async def test_list_changed_in_another_tab(state: GuiState):
    """Список открыт в двух вкладках: строка, удалённая в первой, пропадает и во второй, а с ним самим вторая его закрывает."""
    state.ai.lists.save('emails', ['ann@mail.example', 'bob@mail.example'])
    first, second = TasksPage(state), TasksPage(state)

    def render():
        for page in (first, second):
            page.render()
            page.open_tab('lists')
            page.lists.open_list('emails')

    async with user_simulation(render) as user:
        await user.open('/')
        with user:
            second._refresh()
            first.lists._delete_line('ann@mail.example')
            second._refresh()
            assert second.lists.count_label.text == '1 left, the top one goes first'
            first.lists._delete('emails')
            second._refresh()
    assert second.lists.list_name is None


async def test_rules_changed_in_another_tab(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Правила из первой вкладки видны во второй, и буква там их не стирает. Не записались на диск: текст остаётся в поле."""
    first, second = TasksPage(state), TasksPage(state)

    def render():
        for page in (first, second):
            page.render()
            page.open_tab('experience')

    async with user_simulation(render) as user:
        await user.open('/')
        with user:
            second._refresh()
            first.experience.rules_input.set_value('Never subscribe')
            state.typed_saves.flush()
            second._refresh()
            assert second.experience.rules_input.value == 'Never subscribe'
            first.experience.rules_input.set_value('Never subscribe or pay')
            state.typed_saves.flush()
            assert state.manager.store.settings.ai_rules == 'Never subscribe or pay'
            second._refresh()
            monkeypatch.setattr(state.manager.store, 'save_settings', Mock(side_effect=OSError(28, 'No space')))
            second.experience.rules_input.set_value('Never subscribe or buy')
            state.ai.mark_changed()
            second._refresh()
            assert second.experience.rules_input.value == 'Never subscribe or buy'


async def test_learned_site_keeps_typed_notes(state: GuiState):
    """Прогон узнал о других сайтах, пока человек правит заметку: его поле то же самое, а сайты стоят по алфавиту."""
    for host in ('maps.example', 'shop.example'):
        state.ai.sites.save(host=host, text='Slow')
    page = TasksPage(state)

    def render():
        page.render()
        page.open_tab('experience')

    async with user_simulation(render) as user:
        await user.open('/')
        with user:
            page._refresh()
            typed_input = find_area(user, 'Notes about shop.example')
            state.ai.sites.save(host='bank.example', text='Asks for a code')
            state.ai.sites.save(host='maps.example', text='Fast')
            state.ai.mark_changed()
            typed_input.set_value('Slow. Takes no cards')
            page._refresh()
            assert find_area(user, 'Notes about shop.example') is typed_input
            assert find_area(user, 'Notes about maps.example').value == 'Fast'
            assert [box.default_slot.children[1].value for box in page.experience.sites_box] == [
                'Asks for a code',
                'Fast',
                'Slow. Takes no cards',
            ]


async def test_corrected_site_reaches_other_tab(state: GuiState):
    """Человек поправил заметку о сайте в другой вкладке: эта показывает её сразу, а не через минуту."""
    state.ai.sites.save(host='shop.example', text='Slow')
    page = TasksPage(state)

    def render():
        page.render()
        page.open_tab('experience')

    async with user_simulation(render) as user:
        await user.open('/')
        with user:
            page._refresh()
            state.ai.correct_site_notes(host='shop.example', text='Fast')
            page._refresh()
            assert find_area(user, 'Notes about shop.example').value == 'Fast'


async def test_emptied_site_can_be_forgotten(state: GuiState):
    """Человек стёр заметку о сайте: поле остаётся для новых слов, корзина его убирает, и видно, что заметок нет."""
    state.ai.sites.save(host='shop.example', text='Slow')
    view = ExperienceView(state)
    async with user_simulation(view.render) as user:
        await user.open('/')
        await user.should_not_see('Nothing yet')
        with user:
            find_area(user, 'Notes about shop.example').set_value('')
            view.refresh()
            assert find_area(user, 'Notes about shop.example').value == ''
        UserInteraction(user=user, elements={find_icon(user, 'Forget shop.example')}, target=None).click()
        await user.should_not_see('shop.example')
        await user.should_see('Nothing yet')


async def test_long_paste_keeps_window_alive(state: GuiState):
    """К списку из 20 тысяч строк добавили ещё 20 тысяч: это доли секунды, а не десять секунд, когда окно и скрипты ждут."""
    state.ai.lists.save('emails', [f'old-{index}@mail.example' for index in range(20_000)])
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_tab('lists')
            page.lists.open_list('emails')
            started_at = monotonic()
            pasted = '\n'.join(f'new-{index}@mail.example' for index in range(20_000))
            page.lists._add_lines(ui.textarea(value=pasted))
        assert monotonic() - started_at < 3.0
    assert len(state.ai.lists.read('emails')) == 40_000


async def test_list_in_foreign_letters_is_explained(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Список из Windows на Маке: вкладка не падает, говорит, что сделать, и файл не трогает, а запуск не начинается."""
    monkeypatch.setattr('locale.getencoding', lambda: 'utf-8')
    connect(state)
    state.ai.lists.save('names', [])
    path = state.ai.lists.folder / 'names.txt'
    path.write_bytes('Анна\r\n'.encode('cp1251'))
    problem = 'The letters of the list names cannot be read: save its file as UTF-8'
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_tab('lists')
            page.lists.open_list('names')
        await user.should_see(problem)
        with user:
            page.lists._add_lines(SimpleNamespace(value='Ann'))
        assert path.read_bytes() == 'Анна\r\n'.encode('cp1251')
        path.write_text('Анна\n', encoding='utf-8')
        with user:
            page.lists.refresh()
        await user.should_see('1 left, the top one goes first')
    path.write_bytes('Анна\r\n'.encode('cp1251'))
    source = ValueSource(kind=ValueKind.LIST, list_name='names')
    with pytest.raises(AiUnavailableError, match=problem):
        await state.ai.start(make_task(source_by_name={'email': source}))


async def test_form_follows_profiles_page(state: GuiState):
    """Профиль задачи удалён, другой создан: форма открывается целиком, без первого и с выбором второго."""
    connect(state)
    store = state.manager.store
    for profile_id in ('p2', 'p3'):
        store.save_profile(Profile(profile_id=profile_id, name=profile_id))
    task = make_task(prompt='Deliver to {city}', profile_ids=['p1', 'p2', 'p3'])
    state.ai.save_task(task)
    store.delete_profile('p2')
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task(task.task_id)
        await user.should_see('Start 2 runs')
        store.delete_profile('p3')
        store.save_profile(Profile(profile_id='p4', name='new one'))
        with user:
            await page.show_opened()
        assert page.form.card.start_button.text == 'Start'
        [profile_select] = [select for select in user.find(kind=ui.select).elements if 'p1' in select.options]
        assert (profile_select.value, set(profile_select.options)) == (['p1'], {'p1', 'p4'})
    assert page.form.task.profile_ids == ['p1']


async def test_form_follows_profile_deleted_elsewhere(state: GuiState):
    """Профиль удалили в другой вкладке, форма задачи открыта: она сама убирает его, и её переключатели работают."""
    connect(state)
    state.manager.store.save_profile(Profile(profile_id='p2', name='bob'))
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(make_task(profile_ids=['p1', 'p2'], is_headless=True))
            page._refresh()
            state.manager.store.delete_profile('p2')
            state.mark_changed()
            page._refresh()
            assert page.form.task.profile_ids == ['p1']
            page.form.runs.show(run_count=1)


async def test_profiles_stand_by_their_names(state: GuiState):
    """Поля значений, список и метки идут по именам с числами, а не в порядке создания или щелчков."""
    connect(state)
    names = ['Shop 10', 'Shop 2', 'Ads 1', 'Shop 1']
    for name in names:
        state.manager.store.save_profile(Profile(profile_id=name, name=name, tags=[name.split()[0]]))
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(make_task(prompt='Deliver to {city}', profile_ids=names))
        [profile_select] = [select for select in user.find(kind=ui.select).elements if 'p1' in select.options]
        assert list(profile_select.options) == ['Ads 1', 'p1', 'Shop 1', 'Shop 2', 'Shop 10']
        user.find('Shop 3').click()
        assert profile_select.value == ['Shop 1', 'Shop 2', 'Shop 10']
        with user:
            profile_select.set_value(['Shop 10', 'Shop 1', 'Ads 1'])
        assert [row['title'] for row in page.form.values.table.table.rows] == ['Ads 1', 'Shop 1', 'Shop 10']


async def test_draft_stays_in_the_list(state: GuiState):
    """Задача не запущена, человек ушёл к новой: текст остаётся, опыт прогонов черновик не стирает."""
    connect(state)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(page.form.generate_task())
        user.find(kind=ui.textarea).type('Buy bread')
        with user:
            page.open_list()
        [row] = page.task_list.table.rows
        assert (row['title'], row['now'], row['button']) == ('Buy bread', 'Not started yet', 'start')
        task = next(iter(state.ai.task_by_id.values()))
        with user:
            page.open_task(task.task_id)
            task.notes = 'The shop closes at 8'
            page.form.task.prompt = 'Buy bread and milk'
            page._save_form()
    saved = AiService(state.manager).task_by_id[task.task_id]
    assert (saved.prompt, saved.notes) == ('Buy bread and milk', 'The shop closes at 8')


async def test_form_follows_another_tab(state: GuiState):
    """Задача открыта в двух вкладках: правка первой видна во второй, и следующая правка второй её не стирает."""
    connect(state)
    task = make_task(prompt='Buy bread')
    state.ai.save_task(task)
    first, second = TasksPage(state), TasksPage(state)

    def render():
        for page in (first, second):
            page.render()
            page.open_form(task)

    async with user_simulation(render) as user:
        await user.open('/')
        with user:
            first.form.prompt.input.set_value('Buy milk')
            first._refresh()
            second._refresh()
            assert second.form.prompt.input.value == 'Buy milk'
            second.form.task.name = 'Shopping'
            second._refresh()
            first._refresh()
    saved = state.ai.task_by_id[task.task_id]
    assert (saved.prompt, saved.name) == ('Buy milk', 'Shopping')
    assert (first.form.task.prompt, first.form.task.name) == ('Buy milk', 'Shopping')


async def test_last_letters_of_task_are_saved(state: GuiState):
    """Приложение или вкладку закрыли раньше, чем форма записалась сама: последние буквы задачи на диске."""
    connect(state)
    task = make_task(prompt='Buy bread')
    state.ai.save_task(task)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(task)
            page.form.prompt.input.set_value('Buy milk')
            state.save_forms()
            assert AiService(state.manager).task_by_id[task.task_id].prompt == 'Buy milk'
            page.form.prompt.input.set_value('Buy milk and tea')
            user.client.delete()
    assert AiService(state.manager).task_by_id[task.task_id].prompt == 'Buy milk and tea'
    assert not state.task_saves


@pytest.mark.parametrize('is_app_closed', [True, False])
async def test_last_letters_of_fields_are_saved(state: GuiState, shop: SimpleNamespace, is_app_closed: bool):
    """Правила, заметки, сумма и ключ 5sim: приложение или вкладку закрыли сразу после набора, а последние буквы на диске."""
    state.ai.sites.save(host='shop.example', text='Slow')
    task = make_task(prompt='Buy bread', notes='The shop closes at 8')
    state.ai.save_task(task)
    state.typed_saves.pause_s = 0.05
    page, settings_page = TasksPage(state), AiSettings(state)

    def render():
        settings_page.render()
        page.render()
        page.open_form(task)
        page._show_notes()

    async with user_simulation(render) as user:
        await user.open('/')
        with user:
            field_by_name = {field.props.get('aria-label'): field for field in user.client.elements.values()}
            for name, value in {
                'Rules for all tasks': 'Never subscribe',
                'Notes about shop.example': 'Fast',
                'Experience of this task': 'It closes at 9',
                'Money for one run': 7.5,
                '5sim key': 'other-key',
            }.items():
                # Поле с 'debounce' держит буквы в браузере, и приложение о них не знает.
                assert 'debounce' not in field_by_name[name].props
                field_by_name[name].set_value(value)
            if is_app_closed:
                state.save_forms()
            else:
                user.client.delete()
        if not is_app_closed:
            await wait_until(lambda: not state.typed_saves.value_by_save, 'буквы не записались')
    saved = AiService(ProfileManager(state.manager.store.data_path))
    settings = saved.manager.store.settings
    assert (settings.ai_rules, settings.ai_max_cost_usd, settings.five_sim_key) == ('Never subscribe', 7.5, 'other-key')
    assert saved.sites.find_text('shop.example') == 'Fast'
    assert saved.task_by_id[task.task_id].notes == 'It closes at 9'


async def test_full_disk_does_not_stop_quit(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Диск полон: задача не записалась, а приложение закрывается и помнит только открытые вкладки."""
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(page.form.generate_task())
        with user:
            page.form.prompt.input.set_value('Buy milk')
            monkeypatch.setattr(state.ai, 'save_form', Mock(side_effect=OSError(28, 'No space')))
            state.save_forms()
            page.form.prompt.input.set_value('Buy milk and tea')
            user.client.delete()
    assert not state.ai.task_by_id
    assert not state.task_saves


async def test_step_shows_no_advice_for_model(state: GuiState):
    """В шаге видно, что вышло, а совет, который дописан для модели, человеку не показан."""
    connect(state)
    run = save_run(state, status=RunStatus.DONE)
    outcome = 'ok, the site asks for a file here: give it with upload on the same thing'
    run.entries.append(RunEntry(kind=EntryKind.STEP, text='click button "Add a photo"', outcome=outcome))
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task(run.task_id)
        await user.should_see('Clicked “Add a photo” — the site asks for a file here')
        await user.should_not_see('give it with upload')


async def test_form_stays_while_runs_work(state: GuiState):
    """Прогон дописал в задачу свой опыт: открытая форма не рисуется заново, курсор остаётся в поле."""
    connect(state)
    task = make_task(prompt='Buy bread')
    state.ai.save_task(task)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(task)
            prompt_input = page.form.prompt.input
            task.notes = 'The shop closes at 8'
            state.ai.save_task(task)
            page._refresh()
        assert page.form.prompt.input is prompt_input


@pytest.mark.parametrize('has_runs', [False, True])
async def test_task_deleted_in_another_tab(state: GuiState, has_runs: bool):
    """Задачу удалили в другой вкладке: здесь вместо её формы или прогонов страница первой задачи, и удалённая не записывается снова."""
    connect(state)
    if has_runs:
        task_id = save_run(state, status=RunStatus.DONE).task_id
    else:
        task_id = make_task().task_id
        state.ai.save_task(make_task(task_id=task_id))
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task(task_id)
            assert page.is_form_open is not has_runs
            page._refresh()
            await state.ai.delete_task(task_id)
            page._refresh()
        await user.should_see('The task was deleted.')
        assert (page.is_list_open, page.first_box.visible) == (True, True)
    assert not state.ai.task_by_id


async def test_run_deleted_in_another_tab(state: GuiState):
    """Прогон удалили в другой вкладке: здесь вместо пустой страницы запуск перед ним, а без него форма задачи."""
    connect(state)
    runs = [save_run(state, status=RunStatus.DONE, batch_id=batch_id) for batch_id in ('b1', 'b2')]
    task_id = runs[0].task_id
    runs[1].task_id = task_id
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task(task_id)
            assert page.run_id == runs[1].run_id
            await state.ai.delete_runs([runs[1]])
            page._refresh()
            assert (page.run_id, page.batch_id) == (None, 'b1')
            await state.ai.delete_runs([runs[0]])
            page._refresh()
        assert (page.is_form_open, page.task_id) == (True, task_id)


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
        [row] = [row for row in page.task_list.table.rows if row['task_id'] == task_id]
        assert (row['now'], row['detail'], row['button']) == ('1 needs you', '2 of 3 done', 'answer')
        with user:
            page.open_task(task_id)
        header = page.task_header
        assert (header.stop_button.visible, header.main_button.visible) == (True, False)
        with user:
            runs[0].status = RunStatus.STOPPED
            page._show_batch()
        assert (header.stop_button.visible, header.main_button.text) == (False, 'Try 2 again')
        with user:
            page.open_list()
        [row] = [row for row in page.task_list.table.rows if row['task_id'] == task_id]
        assert row['now'] == '1\u00a0failed, 1\u00a0stopped'
        assert row['outcomes'] == '1\u00a0failed, 1\u00a0stopped, 1\u00a0success'


async def test_row_says_two_outcomes(state: GuiState):
    """Из четырёх итогов в строке два важных, неудачи и неясные, все четыре под мышью. Двум карточка ни к чему."""
    first_run = save_run(state, status=RunStatus.DONE)
    runs = [first_run, *(save_run(state, status=RunStatus.DONE) for _ in range(2)), save_run(state, status=RunStatus.STOPPED)]
    for run, verdict in zip(runs, (Verdict.SUCCESS, Verdict.FAILED, Verdict.UNCLEAR, None), strict=True):
        run.task_id, run.batch_id, run.verdict = first_run.task_id, 'b1', verdict
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        [row] = [row for row in page.task_list.table.rows if row['task_id'] == first_run.task_id]
        assert row['now'] == '1\u00a0failed, 1\u00a0unclear'
        assert row['outcomes'] == '1\u00a0failed, 1\u00a0unclear, 1\u00a0stopped, 1\u00a0success'
        runs[2].verdict = Verdict.FAILED
        runs[3].status, runs[3].verdict = RunStatus.DONE, Verdict.SUCCESS
        with user:
            page.task_list.show()
        [row] = [row for row in page.task_list.table.rows if row['task_id'] == first_run.task_id]
        assert (row['now'], row['outcomes']) == ('2\u00a0failed, 2\u00a0success', '')


async def test_new_step_leaves_earlier_ones(state: GuiState):
    """Новый шаг не рисует прежние заново: выделенный текст и нажатая кнопка остаются."""
    run = save_run(state, status=RunStatus.RUNNING)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task(run.task_id)
            rows = page.run_page.steps.rows
            first_ids = [row.id for row in rows]
            run.entries[-1].outcome = 'the button is grey'
            run.entries.append(RunEntry(kind=EntryKind.QUESTION, text='Which size?', answers=['Small', 'Medium']))
            run.status = RunStatus.ASKING
            page._show_run()
        await user.should_see('the button is grey')
        await user.should_see('Which size?')
        await user.should_see(kind=ui.button, content='Medium')
        assert [row.id for row in rows][:1] == first_ids[:1]
        kept_ids = [row.id for row in rows][:2]
        with user:
            run.entries.append(RunEntry(kind=EntryKind.PERSON, text='The small one'))
            run.status = RunStatus.FAILED
            run.verdict = Verdict.FAILED
            page._show_run()
        await user.should_not_see('Medium')
        await user.should_see(kind=ui.button, content='Go on')
        assert [row.id for row in rows][:2] == kept_ids
        assert [row.default_slot.children[1].text for row in page.run_page.steps.box.default_slot.children][0] == 'You: The small one'


async def test_run_in_check_is_no_failure(state: GuiState):
    """Один прогон кончился, ИИ ещё проверяет второй: повторять нечего, «Stop all» на месте."""
    connect(state)
    first_run = save_run(state, status=RunStatus.DONE, batch_id='b1', verdict=Verdict.SUCCESS)
    second_run = save_run(state, status=RunStatus.DONE, batch_id='b1', task_id=first_run.task_id)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task(first_run.task_id)
        header = page.task_header
        assert (header.stop_button.visible, header.main_button.visible) == (True, False)
        with user:
            page._open_run(second_run.run_id)
        await user.should_see(kind=ui.button, content='Stop')
        second_run.verdict = Verdict.UNCLEAR
        with user:
            page._show_run()
            await user.should_not_see(kind=ui.button, content='Stop')
            page.open_task(first_run.task_id)
        assert (header.stop_button.visible, header.main_button.visible) == (False, True)


async def test_runs_of_start_keep_order_on_slow_clock(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Часы стоят на месте, как в Windows: прогоны одного запуска идут в своём порядке и после перезапуска."""
    connect(state)
    names = ['c', 'a', 'd', 'b']
    for name in names:
        state.manager.store.save_profile(Profile(profile_id=name, name=name))
    monkeypatch.setattr('antidetect.ai.service.utc_now', lambda: datetime(2026, 12, 23, tzinfo=UTC))
    monkeypatch.setattr(state.ai, '_work', AsyncMock())
    runs = await state.ai.start(make_task(prompt='Log in', profile_ids=names))
    await asyncio.gather(*state.ai.job_by_run_id.values())
    for service in (state.ai, AiService(state.manager)):
        [batch] = service.list_batches(runs[0].task_id)
        assert [run.profile_name for run in batch] == names


async def test_name_of_new_profile_in_form(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Поля текста предлагаются для имени профиля, пароль нет. Опечатка в поле видна сразу, и с ней ничего не начинается."""
    connect(state)
    toasts: list[str] = []
    monkeypatch.setattr(Toast, 'error', toasts.append)
    monkeypatch.setattr(ChromeSetup, 'check_browser', lambda self, browser: None)
    monkeypatch.setattr(state.ai, '_work', AsyncMock())
    state.ai.save_task(make_task(prompt='', uses_new_profiles=True, new_profiles=NewProfiles(name='testreg')))
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(next(iter(state.ai.task_by_id.values())))
        await user.should_not_see('Add to the name:')
        user.find(kind=ui.textarea).type('Sign up with {email} and {password}')
        await user.should_see('Add to the name:')
        assert {link.text for link in user.find(content='{').elements if isinstance(link, ui.button)} == {'{email}'}
        user.find(kind=ui.button, content='{email}').click()
        assert page.form.task.new_profiles.name == 'testreg {email}'
        await user.should_not_see('Add to the name:')
        page.form.places.name_input.set_value('testreg {mail}')
        await user.should_see('The name of the profiles has {mail}, the text of the task does not')
        for name, text in {'email': 'ann@mail.example', 'password': 'k7-plum-river'}.items():
            page.form.task.set_typed_text(row_id='new-1', name=name, text=text)
        user.find(kind=ui.button, content='Start').click()
        await wait_until(lambda: page.form.card.refusal_label.text, 'отказа нет')
        assert page.form.card.refusal_label.text == 'The name of the profiles has {mail}, the text of the task does not'
        assert not state.ai.run_by_id
        page.form.places.name_input.set_value('testreg {email}')
        with user:
            page._refresh()
        assert not page.form.card.refusal_label.text
        await user.should_not_see('the text of the task does not')
        user.find(kind=ui.button, content='Start').click()
        await wait_until(lambda: page.run_id, 'прогон не открылся')
        run = state.ai.run_by_id[page.run_id]
        assert run.profile_name == state.manager.store.get_profile(run.profile_id).name == 'testreg ann@mail.example'
        assert page.form.generate_task().new_profiles.name == 'testreg'
    assert not toasts


async def test_line_of_list_names_profile(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Почта из списка известна только в очереди прогона: браузер открывается уже с ней в имени профиля."""
    connect(state)
    state.ai.lists.save('emails', ['ann@mail.example'])
    opened_names: list[str] = []

    async def start(profile_id: str, **_: object):
        opened_names.append(state.manager.store.get_profile(profile_id).name)
        raise BrowserUnavailableError('No browser')

    monkeypatch.setattr(ChromeSetup, 'check_browser', lambda self, browser: None)
    monkeypatch.setattr(state.manager, 'start', start)
    [run] = await state.ai.start(make_task(
        uses_new_profiles=True,
        new_profiles=NewProfiles(name='testreg {email}'),
        source_by_name={'email': ValueSource(kind=ValueKind.LIST, list_name='emails')},
    ))
    assert run.profile_name == 'testreg 2'
    await asyncio.wait([state.ai.job_by_run_id[run.run_id]])
    assert opened_names == ['testreg ann@mail.example']
    assert state.ai.lists.read('emails') == ['ann@mail.example']
    [saved_run] = AiService(state.manager).run_by_id.values()
    assert saved_run.profile_name == state.manager.store.get_profile(run.profile_id).name == 'testreg 3'


@pytest.mark.parametrize('has_message', [False, True])
def test_rented_number_names_profile(state: GuiState, has_message: bool):
    """Номер 5sim встаёт в имя, когда арендован, и уходит из него, если сообщение не пришло."""
    task = make_task(
        prompt='Sign up with {phone}',
        uses_new_profiles=True,
        source_by_name={'phone': ValueSource(kind=ValueKind.NUMBER)},
    )
    state.ai.save_task(task)
    state.manager.store.update_profile(profile_id='p1', changes={'name': 'testreg 1'})
    run = AiRun(
        task_id=task.task_id,
        profile_id='p1',
        profile_name='testreg 1',
        name_template='testreg {phone}',
        model='dear',
        source_by_name=task.source_by_name,
        entries=[RunEntry(kind=EntryKind.PERSON, text=task.prompt)],
    )
    number = RentedNumber(order_id=1, phone='+447700900123', product='x', country='england', price=0.1)
    state.ai._keep_number(run=run, number=number)
    assert run.profile_name == 'testreg +447700900123'
    number = number.model_copy(update={'is_open': False, 'has_message': has_message})
    state.ai._keep_number(run=run, number=number)
    assert run.profile_name == ('testreg +447700900123' if has_message else 'testreg 2')
    assert state.manager.store.get_profile('p1').name == run.profile_name


@pytest.mark.parametrize('error', ['', 'GitHub has no build of ABS'])
async def test_start_downloads_browser(state: GuiState, monkeypatch: pytest.MonkeyPatch, error: str):
    """abs ещё не скачан: Start качает его сам, показывает ход и начинает, а без него профилей не создаёт."""
    connect(state)
    download_end = asyncio.Event()
    loaded_browsers: list[BrowserKind] = []

    async def download(self: GuiState):
        await download_end.wait()
        if error:
            raise AbsInstallError(error)
        loaded_browsers.append(BrowserKind.ABS)

    monkeypatch.setattr(GuiState, 'install_latest_abs', download)
    monkeypatch.setattr(GuiState, 'is_abs_available', lambda self: True)
    monkeypatch.setattr(GuiState, 'can_download', lambda self, browser: True)
    monkeypatch.setattr(ChromeSetup, 'check_browser', lambda self, browser: '' if loaded_browsers else 'ABS is not downloaded')
    monkeypatch.setattr(state.ai, '_work', AsyncMock())
    state.ai.save_task(make_task(prompt='', uses_new_profiles=True, new_profiles=NewProfiles(browser=BrowserKind.ABS)))
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(next(iter(state.ai.task_by_id.values())))
        user.find('Download ABS, then start').click()
        await user.should_see('Write what to do first')
        assert not state.download_by_browser
        user.find(kind=ui.textarea).type('Log in')
        user.find('Download ABS, then start').click()
        await user.should_see('Downloading ABS')
        download_end.set()
        if error:
            await user.should_see(f'ABS did not download: {error}')
            assert list(state.manager.store.profile_by_id) == ['p1']
        else:
            await wait_until(lambda: page.run_id, 'прогон не открылся')
            assert len(state.manager.store.profile_by_id) == 2
        await state.ai.stop_all()


@pytest.mark.parametrize(('uses_new_profiles', 'row_ids'), [
    (False, ['p1', 'p2', 'p3']),
    (True, ['new-1', 'new-2', 'new-3']),
])
async def test_repeat_of_unsuccessful_keeps_task(state: GuiState, monkeypatch, uses_new_profiles: bool, row_ids: list[str]):
    """Из трёх прогонов удался один: форма начинает два других, а в задаче остаются все три."""
    connect(state)
    monkeypatch.setattr(state.ai, '_work', AsyncMock())
    monkeypatch.setattr(ChromeSetup, 'check_browser', lambda self, browser: None)
    for profile_id in ('p2', 'p3'):
        state.manager.store.save_profile(Profile(profile_id=profile_id, name=profile_id))
    task = make_task(
        prompt='Log in',
        profile_ids=['p1', 'p2', 'p3'],
        uses_new_profiles=uses_new_profiles,
        new_profiles=NewProfiles(count=3, browser=BrowserKind.CHROMIUM),
        is_headless=True,
    )
    runs = await state.ai.start(task)
    await state.ai.stop_all()
    assert [run.row_id for run in runs] == row_ids
    runs[1].verdict = Verdict.SUCCESS
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task(task.task_id)
            page._open_rows([runs[0], runs[2]])
        await user.should_see('Start 2 runs')
        await user.should_see('Left out: 1 of 3.')
        with user:
            await page._start(is_trial=False)
            await state.ai.stop_all()
            page._save_form()
        repeated = [run for run in state.ai.run_by_id.values() if run not in runs]
        assert sorted(run.row_id for run in repeated) == [row_ids[0], row_ids[2]]
        assert AiService(state.manager).task_by_id[task.task_id].row_ids == row_ids
        with user:
            page._open_edit()
        await user.should_see('Start 3 runs')


@pytest.mark.parametrize(('uses_new_profiles', 'row_ids'), [
    (False, ['p1', 'p2', 'p3']),
    (True, ['new-1', 'new-2', 'new-3']),
])
async def test_one_run_goes_before_others(state: GuiState, monkeypatch, uses_new_profiles: bool, row_ids: list[str]):
    """«Try one first» начинает первую строку, кнопка с ценой и временем после успеха — остальные, запуск один."""
    connect(state)
    monkeypatch.setattr(state.ai, '_work', AsyncMock())
    monkeypatch.setattr(ChromeSetup, 'check_browser', lambda self, browser: None)
    for profile_id in ('p2', 'p3'):
        state.manager.store.save_profile(Profile(profile_id=profile_id, name=profile_id))
    task = make_task(
        prompt='Log in',
        profile_ids=['p1', 'p2', 'p3'],
        uses_new_profiles=uses_new_profiles,
        new_profiles=NewProfiles(count=3, browser=BrowserKind.CHROMIUM),
        parallel=1,
    )
    state.ai.save_task(task)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task(task.task_id)
        user.find('Try one first').click()
        await user.should_see('The others wait for this run.')
        [trial] = state.ai.run_by_id.values()
        assert trial.row_id == row_ids[0]
        trial.status, trial.duration_s, trial.cost_usd = RunStatus.STOPPED, 90.0, 0.01
        for verdict, words in ((None, TRIAL_FAILED_TEXT), (Verdict.SUCCESS, 'It works: 1:30, $0.010.')):
            trial.verdict = verdict
            state.ai.mark_changed()
            with user:
                page._refresh()
            await user.should_see(words)
        with user:
            page.open_list()
        [row] = page.task_list.table.rows
        assert (row['detail'], row['button_title']) == ('2 more wait for your word', 'Start 2')
        with user:
            page.open_task(task.task_id)
        user.find('Start the other 2: about $0.020, 3 min').click()
        await user.should_see('1 of 3 done')
        await state.ai.stop_all()
    runs = state.ai.list_batch(trial)
    assert sorted(run.row_id for run in runs) == row_ids
    assert not any(run.waiting_row_ids for run in runs)


async def test_waiting_rows_that_need_no_offer(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Удалённый профиль и строка, которую начали из формы, первого прогона больше не ждут."""
    connect(state)
    monkeypatch.setattr(state.ai, '_work', AsyncMock())
    monkeypatch.setattr(ChromeSetup, 'check_browser', lambda self, browser: None)
    for profile_id in ('p2', 'p3', 'p4'):
        state.manager.store.save_profile(Profile(profile_id=profile_id, name=profile_id))
    task = make_task(prompt='Log in', profile_ids=['p1', 'p2', 'p3', 'p4'])
    [trial] = await state.ai.start(task, row_ids=['p1'], waiting_row_ids=['p2', 'p3', 'p4'])
    await state.ai.start(task, row_ids=['p2'])
    state.manager.store.delete_profile('p3')
    assert AiService(state.manager).list_waiting_rows(trial) == ['p4']
    await state.ai.stop_all()


@pytest.mark.parametrize(('status', 'verdict', 'word', 'state_text', 'look'), [
    (RunStatus.DONE, None, 'Checking', 'Checks its work', 'go'),
    (RunStatus.DONE, Verdict.SUCCESS, 'Success', 'Success in 1:12', 'ok'),
    (RunStatus.DONE, Verdict.FAILED, 'Failed', 'Failed after 1:12', 'bad'),
    (RunStatus.FAILED, Verdict.UNCLEAR, 'Unclear', 'Unclear after 1:12', 'warn'),
    (RunStatus.STOPPED, None, 'Stopped', 'Stopped', 'muted'),
])
async def test_run_has_one_outcome(state: GuiState, status: RunStatus, verdict: Verdict | None, word: str, state_text: str, look: str):
    """Список и заголовок говорят об одном прогоне одно и то же, одним цветом."""
    connect(state)
    run = save_run(state, status=status, verdict=verdict, duration_s=72.4)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task(run.task_id)
        assert page.run_page.state_label.text == state_text
        assert look in page.run_page.state_box.classes
        with user:
            page.open_list()
        [row] = page.task_list.table.rows
        assert (row['now'], row['look']) == (word, look)


async def test_closed_browser_goes_on(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Браузер закрыли посреди работы: сказано по-человечески, кнопка «Go on» открывает его и продолжает."""
    run = save_run(state, status=RunStatus.FAILED)
    run.source_id = connect(state).source_id
    is_continued_by_start: list[bool] = []

    async def work(run: AiRun, slot: RunSlot, is_continued: bool):
        is_continued_by_start.append(is_continued)
        raise TargetClosedError('Page.goto: Target page, context or browser has been closed\nCall log:')

    monkeypatch.setattr(state.ai, '_work', work)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task(run.task_id)
        user.find('Go on').click()
        await user.should_see('The browser of ann was closed')
        assert is_continued_by_start == [True]
        assert run.verdict_reason == 'The browser of ann was closed'
        del state.manager.store.profile_by_id['p1']
        user.find(kind=ui.button, content='Go on').click()
        await user.should_see('The profile ann is deleted: start the task in another one')
        assert is_continued_by_start == [True]


@pytest.mark.parametrize(('error', 'status', 'text'), [
    (ProfileOpenElsewhereError('ann is open elsewhere, close it there'), RunStatus.FAILED, 'ann is open elsewhere, close it there'),
    (ProfileStartCancelledError('Profile ann was stopped while it started'), RunStatus.STOPPED, 'Profile ann was stopped while it started'),
])
async def test_browser_that_did_not_open(
    state: GuiState,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    status: RunStatus,
    text: str,
):
    """Профиль занят другой программой или остановлен на странице Profiles: в прогоне слова, а не имя класса ошибки."""
    connect(state)
    monkeypatch.setattr(state.manager, 'start', AsyncMock(side_effect=error))
    [run] = await state.ai.start(make_task(prompt='Log in'))
    await asyncio.wait([state.ai.job_by_run_id[run.run_id]])
    assert (run.status, run.entries[-1].text) == (status, text)


async def test_continued_run_keeps_its_line(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Модель отказалась первым ответом, человек просит ещё раз: прогон идёт с той же почтой, вторая остаётся в списке."""
    connect(state)
    state.ai.lists.save('emails', ['ann@mail.example', 'bob@mail.example'])
    source = ValueSource(kind=ValueKind.LIST, list_name='emails')
    task = make_task(prompt='Log in with {email}', source_by_name={'email': source})
    monkeypatch.setattr(state.manager, 'start', AsyncMock(side_effect=BrowserUnavailableError('No browser')))
    state.ai.save_task(task)
    run = AiRun(
        task_id=task.task_id,
        profile_id='p1',
        profile_name='ann',
        model='dear',
        source_by_name=task.source_by_name,
        entries=[RunEntry(kind=EntryKind.PERSON, text=task.prompt)],
    )
    await state.ai._prepare_values(run=run, model=None)
    run.status = RunStatus.FAILED
    run.entries.append(RunEntry(kind=EntryKind.RESULT, text='I cannot create accounts'))
    state.ai.say(run=run, text='Try again', source_id='s1', model='dear')
    await asyncio.wait([state.ai.job_by_run_id[run.run_id]])
    left = [*state.ai.lists.read('emails'), *run.line_by_list.values()]
    assert sorted(left) == ['ann@mail.example', 'bob@mail.example']


async def test_stopped_in_the_queue_is_no_failure(state: GuiState):
    """Прогон остановили до первого шага: в неудачи он не идёт, строка возвращается в список."""
    run = save_run(state, status=RunStatus.WAITING)
    run.entries = run.entries[:1]
    run.line_by_list = {'emails': 'ann@mail.example'}
    state.ai._fail(run=run, status=RunStatus.STOPPED, text='Stopped')
    assert run.verdict is None
    assert state.ai.lists.read('emails') == ['ann@mail.example']


@pytest.mark.parametrize('is_opened_by_person', [False, True])
async def test_run_closes_only_its_own_browser(state: GuiState, monkeypatch, is_opened_by_person: bool):
    """Пока модель придумывала значения, человек сам открыл профиль: его окно прогон не закрывает."""
    async def prepare_values(**_):
        if is_opened_by_person:
            open_browser(state)

    async def start(
        profile_id: str,
        headless: bool,
        opens_pages: bool,
        known_geo: GeoInfo | None,
        allow_own_ip: bool,
        is_task: bool,
    ) -> SimpleNamespace:
        assert (profile_id, headless, opens_pages, known_geo, allow_own_ip, is_task) == ('p1', False, False, None, False, True)

        return open_browser(state)

    connect(state)
    stop = AsyncMock()
    monkeypatch.setattr('antidetect.ai.service.attach_humanize', lambda **_: None)
    monkeypatch.setattr(state.ai, '_prepare_values', prepare_values)
    # Дальше прогон падает: важно только, чей браузер он за собой закроет.
    monkeypatch.setattr(state.ai, '_describe_browser', Mock(side_effect=ActionError('no page')))
    monkeypatch.setattr(state.manager, 'start', start)
    monkeypatch.setattr(state.manager, 'stop', stop)
    [run] = await state.ai.start(make_task(prompt='Log in', after_run=AfterRun.CLOSE))
    await asyncio.wait([state.ai.job_by_run_id[run.run_id]])
    assert run.entries[-1].text == 'no page'
    assert stop.await_count == (not is_opened_by_person)


async def test_full_disk_closes_browser(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Диск кончился посреди прогона, записать его некуда: браузер без окна всё равно закрывается, его никто не видит."""
    async def work(run: AiRun, **_):
        open_browser(state, run_id=run.run_id, is_headless=True)
        full_disk = Mock(side_effect=OSError(28, 'No space left on device'))
        monkeypatch.setattr(state.manager.store, 'write_atomic', full_disk)
        raise ActionError('no page')

    connect(state)
    stop = AsyncMock()
    monkeypatch.setattr(state.ai, '_work', work)
    monkeypatch.setattr(state.manager, 'stop', stop)
    [run] = await state.ai.start(make_task(prompt='Log in', is_headless=True))
    job = state.ai.job_by_run_id[run.run_id]
    await asyncio.wait([job])
    assert isinstance(job.exception(), OSError)
    stop.assert_awaited_once_with('p1')


async def test_refused_run_is_stopped(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """После «No» на вопрос о деньгах прогон остановлен человеком, а не упал сам."""
    connect(state)
    monkeypatch.setattr(state.ai, '_work', AsyncMock(side_effect=RefusedError('Stopped by you after $0.60')))
    [run] = await state.ai.start(make_task(prompt='Log in'))
    await asyncio.wait([state.ai.job_by_run_id[run.run_id]])
    assert (run.status, run.entries[-1].text) == (RunStatus.STOPPED, 'Stopped by you after $0.60')


@pytest.mark.parametrize('is_tab_closed', [False, True])
async def test_second_click_on_stop_changes_nothing(
    state: GuiState,
    monkeypatch: pytest.MonkeyPatch,
    is_tab_closed: bool,
):
    """
    Stop нажали дважды: браузер всё равно закрывается до конца, а очередь идёт дальше.

    Вкладку окна закрыли, пока первый Stop ждал: второй и тогда ничего не обрывает.
    """
    connect(state)
    worked_ids: list[str] = []
    closed_ids: list[str] = []

    async def work(run: AiRun, slot: RunSlot, is_continued: bool):
        worked_ids.append(run.profile_id)
        if run.profile_id == 'p1':
            open_browser(state, run_id=run.run_id, is_headless=True)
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
    if is_tab_closed:
        first_stop.cancel()
        await asyncio.wait([first_stop])
    await state.ai.stop(runs[0])
    await asyncio.wait([first_stop])
    assert (closed_ids, state.ai.stopping_ids) == (['p1'], set())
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
    run.after_run = after_run
    open_browser(state, run_id=run.run_id, is_headless=headless)
    assert state.ai._is_browser_closed(run) is is_closed


@pytest.mark.parametrize(('headless', 'tabs', 'is_closed'), [
    (False, (), True),
    (False, ('https://mail.example/',), False),
    # Расширение после первого запуска открывает страницу своего сайта.
    (True, ('https://extension.example/welcome',), True),
])
def test_browser_with_tab_of_person_stays(state: GuiState, headless: bool, tabs: tuple[str, ...], is_closed: bool):
    """Прогон закрыл бы за собой окно, но человек открыл в нём почту: оно остаётся открытым."""
    run = save_run(state, status=RunStatus.DONE)
    run.after_run = AfterRun.CLOSE
    open_browser(state, run_id=run.run_id, tabs=tabs, is_headless=headless)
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
    open_browser(state, run_id=run.run_id, is_headless=True)
    assert run.is_headless
    assert state.ai._is_browser_closed(run)
    await state.ai.stop(run)


async def test_open_window_outlives_new_setting(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Прогон оставил окно, человек открыл в нём почту, выключил в задаче окна и продолжил прогон: почта не закрывается."""
    connect(state)
    monkeypatch.setattr(state.ai, '_work', AsyncMock())
    stop_browser = AsyncMock()
    monkeypatch.setattr(state.manager, 'stop', stop_browser)
    run = save_run(state, status=RunStatus.DONE)
    open_browser(state, run_id=run.run_id, tabs=('https://mail.example/',))
    state.ai.task_by_id[run.task_id].is_headless = True
    state.ai.say(run=run, text='Go on', source_id='s1', model='dear')
    await state.ai.job_by_run_id[run.run_id]
    stop_browser.assert_not_awaited()


@pytest.mark.skipif(sys.platform == 'win32', reason='у папок Windows нет таких прав')
def test_run_folder_is_closed_for_other_users(state: GuiState):
    """Снимки и переписка с адресами и телефонами: другой пользователь компьютера их не читает."""
    run = save_run(state, status=RunStatus.DONE)
    state.ai._save_run(run)
    assert state.ai.get_run_folder(run).stat().st_mode & 0o777 == 0o700


async def test_runs_of_one_task_are_compared_by_columns(state: GuiState):
    """Одна задача в двух профилях: цена и доставка своими колонками в порядке её текста, у двух задач общая «Found»."""
    connect(state)
    first, second, other = [save_run(state, status=RunStatus.DONE) for _ in range(3)]
    second.task_id = first.task_id
    first.result_by_name = {'price': '£679', 'delivery cost': '£39'}
    second.result_by_name = {'colour': 'Green', 'delivery cost': '49 €', 'price': '749 €'}
    names = ['price', 'first day', 'delivery cost']
    state.ai.task_by_id[first.task_id].result_names = ResultNames(names=names)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_tab('results')
            assert 'Found' in [column['label'] for column in page.results.table.columns]
            page.results.task_select.set_value(first.task_id)
            labels = [column['label'] for column in page.results.table.columns]
            assert labels[2:5] == ['Price', 'Delivery cost', 'Colour']
            assert 'Found' not in labels
            name = page.results.table.columns[labels.index('Price')]['name']
            assert {row[name] for row in page.results.table.rows} == {'£679', '749 €'}
            state.ai.task_by_id.pop(first.task_id)
            page.results.refresh()
        assert page.results.task_id == ''


async def test_late_error_of_other_ai_is_dropped(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Прежний AI ответил ошибкой, когда выбран уже другой: под моделями нового её нет."""
    slow = AiSource(name='Slow', url='http://127.0.0.1:1/v1')
    is_answered = asyncio.Event()

    async def fetch_models(source: AiSource) -> list:
        if source is slow:
            await is_answered.wait()
            raise ModelError('Slow does not answer')

        return []

    monkeypatch.setattr(state.ai, 'fetch_models', fetch_models)
    model_field = ModelField(service=state.ai, on_pick=print)
    async with user_simulation(model_field.render) as user:
        await user.open('/')
        with user:
            model_field.source = slow
            loading = asyncio.create_task(model_field.load())
            await asyncio.sleep(0.01)
            await model_field.show(AiSource(name='Quick', url='http://127.0.0.1:2/v1'), model='m')
            is_answered.set()
            await loading
        assert model_field.problem_label.text == ''


async def test_known_problem_of_ai_stays_shown(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Человек вернулся к форме, AI по-прежнему молчит: причина не пропадает на миг, и форма под ней не прыгает."""
    seen: list[str] = []
    model_field = ModelField(service=state.ai, on_pick=print)

    async def fetch_models(source: AiSource) -> list:
        seen.append(model_field.problem_label.text)
        raise ModelError(f'{source.name} does not answer')

    monkeypatch.setattr(state.ai, 'fetch_models', fetch_models)
    async with user_simulation(model_field.render) as user:
        await user.open('/')
        with user:
            for name in ('Slow', 'Slow', 'Quick'):
                await model_field.show(AiSource(source_id=name, name=name, url='http://127.0.0.1:1/v1'), model='m')
    assert seen == ['', 'Slow does not answer', '']


@pytest.mark.parametrize('has_ai', [False, True])
async def test_form_without_ai_does_not_jump(state: GuiState, has_ai: bool):
    """Без подключённого AI поля «AI» и «Model» рисовались на один кадр, и всё под ними прыгало."""
    if has_ai:
        connect(state)
    page = TasksPage(state)
    seen: list[bool] = []

    def render():
        page.render()
        page.open_form(page.form.generate_task())
        seen.extend([page.form.runs.source_field.select.visible, page.form.runs.source_field.model_box.visible])

    async with user_simulation(render) as user:
        await user.open('/')
    assert seen == [has_ai, has_ai]


async def test_left_form_asks_no_ai(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Страница открылась сразу на запуске: форма ушла раньше, чем спросили модели, и в журнале была ошибка."""
    connect(state)
    run = save_run(state, status=RunStatus.DONE)
    errors: list[Exception] = []
    page = TasksPage(state)

    def render():
        page.render()
        page.show_run(run)

    async with user_simulation(render) as user:
        monkeypatch.setattr(app, 'handle_exception', errors.append)
        await user.open('/')
        await asyncio.sleep(0.2)
    assert errors == []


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
            dialog.url_input.set_value('https://api.foobar.example/v2')
            await dialog._take_url()
            assert [(other.url, other.key) for other in asked] == [('https://api.foobar.example/v2', 'k1')]
            dialog.url_input.set_value('https://api.foob.example/v2')
            await dialog._take_url()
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


@pytest.fixture
def russian_window() -> Iterator[None]:
    """Окно на русском до конца теста."""
    LANGUAGE.choose('ru')
    yield

    LANGUAGE.choose('en')


async def test_question_of_program_speaks_language_of_window(state: GuiState, russian_window: None):
    """Вопрос программы и нажатый ответ на языке окна, в прогоне и у модели они английские. Слова модели и свои не меняются."""
    question = ASK_FILE_TEXT.format(host='shop.example', path='price.pdf')
    run = save_run(state, status=RunStatus.DONE, verdict=Verdict.UNCLEAR, verdict_reason='No answer', is_reason_by_ai=True)
    run.entries += [
        RunEntry(kind=EntryKind.QUESTION, text=question, answers=FILE_ANSWERS),
        RunEntry(kind=EntryKind.PERSON, text='Yes, give it'),
        RunEntry(kind=EntryKind.QUESTION, text='Settings'),
        RunEntry(kind=EntryKind.PERSON, text='No'),
    ]
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task(run.task_id)
        for text in ('shop.example просит файл price.pdf. Отдать?', 'Да, отдать', 'Settings', 'No', 'No answer'):
            await user.should_see(text)
        await user.should_not_see(question)
    assert [entry.text for entry in run.entries[-4:]] == [question, 'Yes, give it', 'Settings', 'No']


@pytest.mark.parametrize(('is_reason_by_ai', 'text'), [(True, 'The check gave no answer'), (False, 'Проверка не дала ответа')])
def test_reason_of_run_speaks_language_of_window(
    state: GuiState,
    russian_window: None,
    is_reason_by_ai: bool,
    text: str,
):
    """Причину, которую написала программа, окно переводит, а слова модели показывает как есть."""
    run = save_run(
        state,
        status=RunStatus.DONE,
        verdict=Verdict.UNCLEAR,
        verdict_reason=NO_CHECK_TEXT,
        is_reason_by_ai=is_reason_by_ai,
    )
    assert RunWords(state.ai).generate_text(run) == text


async def test_answer_waits_for_person(state: GuiState):
    """Ответ набран наполовину, человек ушёл в другую задачу и вернулся: слова на месте, Enter их отправляет."""
    connect(state)
    run, other = [save_run(state, status=RunStatus.ASKING) for _ in range(2)]
    said: list[tuple[str, str]] = []
    state.ai.say = lambda run, text, source_id, model: said.append((run.run_id, text))
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task(run.task_id)
        user.find(kind=ui.textarea).type('The code is 482')
        with user:
            page.open_task(other.task_id)
            page.open_task(run.task_id)
        user.find(kind=ui.textarea).type('913').trigger('keydown.enter')
        assert said == [(run.run_id, 'The code is 482913')]
        [text_input] = user.find(kind=ui.textarea).elements
        assert text_input.value == ''
        with user:
            page.open_task(other.task_id)
            page.open_task(run.task_id)
        [text_input] = user.find(kind=ui.textarea).elements
        assert text_input.value == ''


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
    form.runs.task = make_task(**({'is_headless': True} | changes))
    assert form.runs.generate_window_text() == text


def test_first_task_of_a_new_person(state: GuiState):
    """Есть свои профили — задача идёт в них, пусто — в новые."""
    form = TasksPage(state).form
    assert form.generate_task().uses_new_profiles is not bool(state.manager.store.list_profiles())
    for profile in state.manager.store.list_profiles():
        state.manager.store.delete_profile(profile.profile_id)
    assert form.generate_task().uses_new_profiles


async def test_page_without_tasks_offers_first_one(state: GuiState):
    """Без задач и нейросети страница просит задачу своими словами и нейросеть, текст уходит в форму, потом её нет."""
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        assert (page.title_label.text, page.new_button.visible, page.list_box.visible) == (
            'What shall the AI do for you?', False, False,
        )
        assert page.first_task.source_box.visible
        connect(state)
        with user:
            page._refresh()
        assert not page.first_task.source_box.visible
        page.first_task.text_input.set_value('Buy bread')
        user.find('Next').click()
        assert (page.is_form_open, page.form.task.prompt) == (True, 'Buy bread')
        with user:
            page.open_list()
        assert (page.title_label.text, page.new_button.visible, page.first_box.visible) == ('Tasks', True, False)


@pytest.mark.parametrize('is_changed', [False, True])
async def test_first_example_brings_its_values(state: GuiState, is_changed: bool):
    """Пример на странице без задач приносит в форму и значения, а переписанный человеком уходит просто текстом."""
    [example] = [one for one in TASK_EXAMPLES if one.title == 'Create an account']
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.first_task._take_example(example)
        text = page.first_task.text_input.value
        assert text.startswith('Open shop.example')
        if is_changed:
            page.first_task.text_input.set_value(f'{text} Be quick.')
        user.find('Next').click()
        kind = ValueKind.OWN if is_changed else ValueKind.PASSWORD
        assert page.form.task.source_by_name['password'].kind is kind


async def test_start_without_ai_connects_it(state: GuiState):
    """Start без нейросети открывает окно подключения и ничего не запускает."""
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(make_task(prompt='Buy bread'))
        user.find(kind=ui.button, content='Start').click()
        await user.should_see('Create a key at Venice')
    assert not state.ai.run_by_id


@pytest.mark.parametrize('example', TASK_EXAMPLES, ids=[example.title for example in TASK_EXAMPLES])
async def test_example_fills_task(state: GuiState, example: TaskExample):
    """Щелчок по примеру после другого: текст, откуда берутся значения, набранные строки и профили."""
    connect(state)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(AiTask(uses_new_profiles=True, new_profiles=NewProfiles(count=2)))
        user.find('Fill in a form').click()
        user.find(example.title).click()
        task = page.form.task
        assert (task.prompt, task.uses_new_profiles) == (example.prompt, not example.needs_own_profiles)
        kinds = {name: task.source_by_name[name].kind for name in ValueBook.list_names(task.prompt)}
        assert kinds == {name: example.kind_by_name.get(name, ValueKind.OWN) for name in kinds}
        for row_id in task.row_ids:
            typed = {name: task.get_typed_text(row_id=row_id, name=name) for name in kinds}
            assert typed == {name: example.text_by_name.get(name, '') for name in kinds}
        assert page.form.prompt.example_box.visible


async def test_examples_leave_once_person_writes(state: GuiState):
    """Примеры видны до первого своего слова, выдуманный адрес назван, пока он в тексте."""
    connect(state)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(page.form.generate_task())
        user.find('Create an account').click()
        await user.should_see('shop.example is made up: write the address of a real site.')
        with user:
            page.form.prompt.input.set_value('Open books.toscrape.com and write to ann@mail.example')
        await user.should_not_see('is made up')
        assert not page.form.prompt.example_box.visible


async def test_example_of_logins_needs_profiles(state: GuiState):
    """Проверять вход негде, пока профилей нет."""
    state.manager.store.delete_profile('p1')
    async with user_simulation(TasksPage(state).render) as user:
        await user.open('/')
        await user.should_see('Read a page')
        await user.should_not_see('Check logins')


def test_example_makes_one_account():
    """Массовой регистрации в примерах нет: почту человек вписывает сам, случайный только пароль."""
    [example] = [example for example in TASK_EXAMPLES if 'create an account' in example.prompt]
    assert (example.title, example.kind_by_name) == ('Create an account', {'password': ValueKind.PASSWORD})


def test_examples_name_no_real_site():
    """В примерах только адреса, которые никому не принадлежат."""
    texts = [text for example in TASK_EXAMPLES for text in (example.prompt, *example.text_by_name.values())]
    hosts = re.findall(r'[\w-]+(?:\.[\w-]+)+', ' '.join(texts))
    assert hosts
    assert all(host == 'example.com' or host.endswith('.example') for host in hosts)


@pytest.mark.parametrize(('has_failed', 'failure_count', 'is_kept'), [
    # «Wrong password»: дело в аккаунте, а не в пути.
    (False, 0, True),
    (True, 0, False),
    (False, 2, False),
])
def test_way_outlives_failure_of_account(state: GuiState, has_failed: bool, failure_count: int, is_kept: bool):
    """Повтор прошёл, а прогон не удался: путь стирается, только если не сработал он сам или это третья неудача подряд."""
    run = save_run(state, status=RunStatus.DONE, verdict=Verdict.FAILED, recalled_count=2)
    state.ai.task_by_id[run.task_id].path = TaskPath(run_id='r0', failure_count=failure_count)
    agent = SimpleNamespace(path=SimpleNamespace(has_failed=has_failed), is_led=False)
    state.ai._keep_path(run=run, agent=agent, is_new=True)
    assert bool(AiService(state.manager).task_by_id[run.task_id].path.run_id) is is_kept


@pytest.mark.parametrize('is_early', [True, False])
async def test_notes_of_person_win(state: GuiState, is_early: bool):
    """Человек поправил заметки до вопроса о них или во время него: ИИ видит новые и не пишет поверх."""
    run = save_run(state, status=RunStatus.FAILED, hosts=['shop.example', 'bank.example'])
    task = state.ai.task_by_id[run.task_id]
    state.ai.sites.save(host='shop.example', text='Slow')
    seen_notes: list[str] = []

    def correct():
        task.notes = 'Never pay'
        state.ai.sites.save(host='shop.example', text='Fast')

    async def learn() -> LearnedNotes:
        seen_notes.append(agent.notes)
        if not is_early:
            correct()

        return LearnedNotes(task='Pay at once', sites={'shop.example': 'Very slow', 'bank.example': 'Asks for a code'})

    agent = SimpleNamespace(learn=learn, notes=task.notes, path=None, is_led=False)
    if is_early:
        correct()
    await state.ai._learn(run=run, agent=agent, is_new=True)
    assert seen_notes == ['Never pay' if is_early else 'The code comes in a minute']
    assert task.notes == ('Pay at once' if is_early else 'Never pay')
    assert state.ai.sites.find_text('shop.example') == ('Very slow' if is_early else 'Fast')
    assert state.ai.sites.find_text('bank.example') == 'Asks for a code'


@pytest.mark.parametrize(('text', 'is_kept'), [('The code comes in a minute\n', True), ('It comes by email', False), ('', False)])
async def test_corrected_notes_forget_way(state: GuiState, text: str, is_kept: bool):
    """Человек поправил или стёр заметки задачи: путь, найденный без них, забыт. Перевод строки в конце не правка."""
    run = save_run(state, status=RunStatus.DONE)
    task = state.ai.task_by_id[run.task_id]
    task.path = TaskPath(run_id=run.run_id)
    state.ai.save_task(task)
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(task)
            page._show_notes()
        with user:
            find_area(user, 'Experience of this task').set_value(text)
            state.typed_saves.flush()
    saved = AiService(state.manager).task_by_id[run.task_id]
    assert (saved.notes.strip(), bool(saved.path.run_id)) == (text.strip(), is_kept)


@pytest.mark.parametrize('is_deleted', [False, True])
async def test_corrected_site_notes_forget_ways(state: GuiState, is_deleted: bool):
    """Заметки о сайте поправлены или удалены: путь забывают задачи, которые его называют или на нём были."""
    named, visited, other = [
        make_task(prompt=prompt, path=TaskPath(run_id='r0'))
        for prompt in ('Buy bread on www.Shop.example', 'Buy bread', 'Read the news on news.example')
    ]
    for task in (named, visited, other):
        state.ai.save_task(task)
    save_run(state, status=RunStatus.DONE, task_id=visited.task_id, hosts=['shop.example'])
    state.ai.sites.save(host='shop.example', text='Slow')
    view = ExperienceView(state)
    async with user_simulation(view.render) as user:
        await user.open('/')
        with user:
            find_area(user, 'Notes about shop.example').set_value('Slow ')
            state.typed_saves.flush()
        assert named.path.run_id == visited.path.run_id == 'r0'
        if is_deleted:
            UserInteraction(user=user, elements={find_icon(user, 'Forget shop.example')}, target=None).click()
        else:
            with user:
                find_area(user, 'Notes about shop.example').set_value('Slow, but never reload')
                state.typed_saves.flush()
    saved = AiService(state.manager)
    assert saved.sites.find_text('shop.example') == ('' if is_deleted else 'Slow, but never reload')
    assert [saved.task_by_id[task.task_id].path.run_id for task in (named, visited, other)] == ['', '', 'r0']


@pytest.mark.parametrize(('start_shift_s', 'is_kept'), [(-1.0, False), (1.0, True)])
def test_run_during_correction_keeps_no_way(state: GuiState, start_shift_s: float, is_kept: bool):
    """Заметки поправлены, пока прогон работал: его путь о них не знает. Прогон, начатый после правки, свой путь запоминает."""
    run = save_run(state, status=RunStatus.DONE, verdict=Verdict.SUCCESS)
    agent = SimpleNamespace(path=PathBook(path=TaskPath(), prompt='x', rules='', book=ValueBook({})), is_led=False)
    agent.path.started_at += start_shift_s
    state.ai.correct_notes(task_id=run.task_id, text='Never pay')
    state.ai._keep_path(run=run, agent=agent, is_new=True)
    assert bool(state.ai.task_by_id[run.task_id].path.run_id) is is_kept


async def test_rewritten_task_learns_nothing(state: GuiState):
    """Пока прогон работал, задачу переписали: его путь и заметки ей чужие, а о сайте он узнал полезное."""
    run = save_run(state, status=RunStatus.DONE)
    task = state.ai.task_by_id[run.task_id]
    task.prompt = 'Cancel the order'
    task.path = TaskPath(run_id='r0')

    async def judge():
        run.verdict = Verdict.SUCCESS

    agent = SimpleNamespace(
        judge=judge,
        learn=AsyncMock(return_value=LearnedNotes(task='Pay at once', sites={'shop.example': 'Slow'})),
        path=PathBook(path=TaskPath(), prompt='x', rules='', book=ValueBook({})),
        is_led=False,
    )
    run.hosts = ['shop.example']
    await state.ai._learn(run=run, agent=agent, is_new=True)
    assert (task.path.run_id, task.notes) == ('r0', 'The code comes in a minute')
    assert state.ai.sites.find_text('shop.example') == 'Slow'
