"""Коды 2FA в задачах: ключ и код не видит ни модель, ни файл, который уходит из приложения."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from nicegui import ui
from nicegui.testing.user_simulation import user_simulation

from antidetect.ai.actions import ActionError
from antidetect.ai.config_files import ConfigFiles
from antidetect.ai.result_files import ResultTable
from antidetect.ai.secret_guard import SecretGuard
from antidetect.ai.service import AiUnavailableError
from antidetect.ai.shared_tasks import TaskSharing
from antidetect.ai.structures import (
    AgentAction,
    AiRun,
    AiTask,
    EntryKind,
    LineFormat,
    PageElement,
    RunEntry,
    RunStatus,
    ValueKind,
    ValueSource,
)
from antidetect.ai.two_factor_values import TwoFactorValues
from antidetect.ai.value_book import ValueBook
from antidetect.gui.login_value import LoginValueFields
from antidetect.gui.run_results import RunResults
from antidetect.gui.state import GuiState
from antidetect.gui.tasks import TasksPage
from antidetect.manager import ProfileManager
from antidetect.structures import Profile, SiteLogin
from antidetect.two_factor import TwoFactorMaker
from tests.test_ai_agent import (
    DONE,
    LOGIN_VIEW,
    StubField,
    StubModel,
    make_agent,
    make_field_actions,
)

KEY = 'JBSWY3DPEHPK3PXP'
MAKER = TwoFactorMaker()
START_S = 1_800_000_000.0


class Clock:
    """Часы и сон компьютера: время идёт, только пока программа ждёт."""

    def __init__(self, now_s: float):
        self.now_s: float = now_s
        self.pauses: list[float] = []

    async def sleep(self, pause_s: float):
        """Проматывает время."""
        self.pauses.append(pause_s)
        self.now_s += pause_s


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    """Начало периода: до следующего кода 30 секунд."""
    clock = Clock(START_S)
    monkeypatch.setattr('antidetect.ai.two_factor_values.time', SimpleNamespace(time=lambda: clock.now_s))
    monkeypatch.setattr('antidetect.ai.two_factor_values.asyncio', SimpleNamespace(sleep=clock.sleep))

    return clock


def generate_code(at_s: float) -> str:
    """Код ключа в этот момент."""
    return MAKER.generate_code(MAKER.parse_key(KEY), at_s).text


def make_book() -> ValueBook:
    """Значения задачи с кодом под обычным именем {code}."""
    return ValueBook({'email': 'ann@mail.example'}, secret_names=['code'], two_factor_names=['code'])


def make_values(book: ValueBook) -> TwoFactorValues:
    """Коды по ключу аккаунта, который человек дал задаче."""
    return TwoFactorValues(book=book, key_by_name={'code': MAKER.parse_key(KEY)})


@pytest.mark.parametrize(('passed_s', 'pauses'), [(0.0, []), (20.0, []), (20.5, [10.0]), (29.75, [0.75])])
async def test_code_that_ends_soon_waits(clock: Clock, passed_s: float, pauses: list[float]):
    """Осталось меньше десяти секунд: берётся код следующего периода, а не тот, что сайт уже не примет."""
    book = make_book()
    clock.now_s = START_S + passed_s
    await make_values(book).prepare('{code}')
    assert clock.pauses == pauses
    assert book.fill('{code}') == generate_code(START_S if not pauses else START_S + 30.0)


async def test_code_is_typed_once(clock: Clock):
    """Сайт не берёт один код дважды: второй раз ждём следующий, а прежний скрыт до конца прогона."""
    book = make_book()
    values = make_values(book)
    await values.prepare('{code}')
    first = book.fill('{code}')
    await values.prepare('{code}')
    second = book.fill('{code}')
    assert (first, second) == (generate_code(START_S), generate_code(START_S + 30.0))
    page = f'Code {first[:3]} {first[3:]} was used, {second} is right. Key: jbsw y3dp ehpk 3pxp, {KEY}'
    assert book.hide(page) == 'Code {code} was used, {code} is right. Key: {code}, {code}'


async def test_other_text_needs_no_code(clock: Clock):
    """Почта печатается сразу: код не считается и его не ждут."""
    book = make_book()
    clock.now_s = START_S + 29.0
    await make_values(book).prepare('{email}')
    assert (book.text_by_name['code'], clock.pauses) == ('', [])


@pytest.mark.parametrize(('answers', 'is_typed'), [(['Yes, type it'], True), (['No'], False)])
async def test_other_site_gets_code_after_yes(clock: Clock, answers: list[str], is_typed: bool):
    """Сайта нет в задаче: сначала вопрос человеку, а до его «да» код даже не считается."""
    field = StubField(url='https://evil.example/', frame_host='evil.example')
    actions = make_field_actions(field, answers=answers, trusted_hosts=[], task_text='Log in at shop.example with {code}')
    actions.book = actions.guard.book = make_book()
    actions.two_factor = make_values(actions.book)
    typing = actions.run(AgentAction(do='type', on=1, text='{code}'), view=LOGIN_VIEW)
    if is_typed:
        assert await typing == 'ok'
        assert field.given == [generate_code(START_S)]
        return

    with pytest.raises(ActionError, match=r'the person does not give \{code\} to evil\.example'):
        await typing
    assert (field.given, actions.book.text_by_name['code']) == ([], '')


async def test_digits_in_own_fields_are_covered(clock: Clock):
    """Код по цифре в поле: эти поля закрыты и в тексте страницы, и на снимке, как поля пароля."""
    field = StubField(url='https://shop.example/', max_length=1)
    field.row_text = generate_code(START_S)
    actions = make_field_actions(field, answers=[], trusted_hosts=['shop.example'], task_text='')
    actions.book = actions.guard.book = make_book()
    actions.reader.password_refs = set()
    actions.two_factor = make_values(actions.book)
    view = LOGIN_VIEW._replace(elements=[
        PageElement(number, f'e{number}', 'textbox', f'Digit {number}', '', '', (), (), (0.0, 0.0, 9.0, 9.0))
        for number in range(1, 8)
    ])
    assert await actions.run(AgentAction(do='type', on=1, text='{code}'), view=view) == 'ok'
    assert field.given == ['click', f'keys {generate_code(START_S)}']
    assert actions.reader.password_refs == {f'e{number}' for number in range(1, 7)}


async def test_model_makes_up_password_beside_code():
    """Код 2FA не пароль: для нового аккаунта модель придумывает пароль сама, как и без него."""
    field = StubField(url='https://shop.example/', kind='password')
    actions = make_field_actions(field, answers=[], trusted_hosts=[], task_text='Make an account')
    actions.book = actions.guard.book = actions.origin.book = make_book()
    make_values(actions.book)
    assert await actions.run(AgentAction(do='type', on=2, text='Blue-Fjord-82'), view=LOGIN_VIEW) == 'ok'


async def test_model_and_log_never_see_code(tmp_path: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch):
    """Весь прогон: модель знает только имя значения, ни ключа, ни кода нет ни в вопросах к ней, ни в файлах прогона."""
    type_code = {'seen': 'A code', 'actions': [{'do': 'type', 'on': 1, 'text': '{code}'}]}
    code = generate_code(START_S)
    pages = [LOGIN_VIEW, LOGIN_VIEW._replace(text=f'You typed {code}')]
    model = StubModel([type_code, DONE])
    agent = make_agent(tmp_path, views=pages, model=model)
    field = StubField(url='https://shop.example/', frame_host='shop.example')
    book = make_book()
    agent.book = agent.reader.book = agent.actions.book = agent.actions.origin.book = book
    agent.actions.guard = SecretGuard(book=book, find_trusted_hosts=lambda: ['shop.example'], on_trust=print, site_by_name={})
    agent.actions.two_factor = make_values(book)
    agent.actions._locate = lambda **_: asyncio.sleep(0, result=field)
    agent.reader.get_page = lambda: asyncio.sleep(0, result=field)
    agent.reader.wait_suggestions = lambda: asyncio.sleep(0)

    async def read(reader=agent.reader) -> tuple:
        reader.shown = reader.views.pop(0) if len(reader.views) > 1 else reader.views[0]

        return reader.shown._replace(text=book.hide(reader.shown.text)), None

    monkeypatch.setattr(agent.reader, 'read', read)
    await agent.work()
    assert (agent.run.status, field.given) == (RunStatus.DONE, [code])
    assert '{code}: the browser keeps it, write {code} and it is typed' in model.questions[0] + model.prompts[0]
    written = [path.read_text(encoding='utf-8') for path in agent.run_folder.rglob('*') if path.is_file() and path.suffix in ('.json', '.jsonl')]
    for text in (*model.questions, *model.prompts, *written, agent.run.model_dump_json()):
        assert KEY not in text
        assert code not in text


@pytest.fixture
def state(tmp_path: Path) -> GuiState:
    """Приложение с профилями ann и bob, одним ключом в Logins и списком купленных аккаунтов."""
    state = GuiState(ProfileManager(tmp_path / 'data'))
    for name in ('ann', 'bob'):
        state.manager.store.save_profile(Profile(profile_id=name, name=name))
    state.manager.logins.save_login(
        SiteLogin(login_id='ann', site='shop.example', login='ann', two_factor=MAKER.parse_key(KEY)),
    )
    state.ai.lists.save('accounts', [f'eve@mail.example:Kq7-violet:{KEY}'])

    return state


def make_list_task(**changes) -> AiTask:
    """Задача, где почта, пароль и ключ 2FA стоят в одной строке списка."""
    source = ValueSource(kind=ValueKind.LIST, list_name='accounts', line_format=LineFormat(':', 3))

    return AiTask(**({
        'prompt': 'Log in at shop.example with {email}, {password} and {code}',
        'uses_new_profiles': True,
        'source_by_name': {
            'email': source.model_copy(update={'part': 1}),
            'password': source.model_copy(update={'part': 2}),
            'code': source.model_copy(update={'kind': ValueKind.TWO_FACTOR, 'part': 3}),
        },
    } | changes))


async def make_list_run(state: GuiState, task: AiTask) -> AiRun:
    """Прогон этой задачи, который взял свою строку."""
    run = AiRun(
        task_id=task.task_id,
        profile_id='bob',
        profile_name='bob',
        model='stub',
        source_by_name=task.source_by_name,
        entries=[RunEntry(kind=EntryKind.PERSON, text=task.prompt)],
    )
    await state.ai._prepare_values(run=run, model=None)

    return run


async def test_key_of_list_is_no_value(state: GuiState, clock: Clock):
    """Ключ из строки считает коды, но в значения, результаты, экспорт и подробности прогона не попадает."""
    task = make_list_task()
    state.ai.save_task(task)
    run = await make_list_run(state, task)
    assert run.text_by_name == {'email': 'eve@mail.example', 'password': 'Kq7-violet'}
    book = ValueBook(run.text_by_name, secret_names=run.secret_names, two_factor_names=['code'])
    values = state.ai._generate_two_factor(run=run, book=book, login_by_name={})
    await values.prepare('{code}')
    assert book.fill('{code}') == generate_code(START_S)
    assert KEY not in RunResults.generate_book(run).hide(run.line_by_list['accounts'])
    assert KEY not in str(ResultTable([run]).__dict__)


@pytest.mark.parametrize(('line', 'reason'), [
    (f'eve@mail.example:Kq7-violet:{KEY}0', r'\{code\} from the list accounts: This is not a 2FA key'),
    ('eve@mail.example:Kq7-violet:482193', r'\{code\} from the list accounts: This is a code, not a key'),
])
async def test_wrong_key_of_list_is_named(state: GuiState, line: str, reason: str):
    """Ключ в строке испорчен: сказано, какое значение и какой список править, самого ключа в тексте нет."""
    state.ai.lists.save('accounts', [line])
    task = make_list_task()
    run = await make_list_run(state, task)
    book = ValueBook(run.text_by_name, secret_names=run.secret_names, two_factor_names=['code'])
    with pytest.raises(AiUnavailableError, match=reason) as error:
        state.ai._generate_two_factor(run=run, book=book, login_by_name={})
    assert line.rpartition(':')[2] not in str(error.value)


async def test_files_leave_without_keys(state: GuiState):
    """Общая задача уходит без списка с ключами, и об этом сказано, а в файле под паролем для себя список есть."""
    task = make_list_task()
    state.ai.save_task(task)
    shared_tasks = TaskSharing(state.ai)
    shared = shared_tasks.share(task=task, has_experience=True, has_values=True)
    exported = await ConfigFiles(state.ai).export()
    for text in (shared_tasks.generate_file(shared), shared_tasks.describe(shared)):
        assert KEY not in text
    assert 'the 2FA key for {code}' in shared_tasks.list_missing(shared)
    assert exported.problems == []
    assert KEY in json.loads(exported.text)['lines_by_list']['accounts'][0]


async def test_form_takes_code_of_named_site(state: GuiState):
    """Задача назвала сайт с ключом: {code} сразу «2FA code» с этим аккаунтом, а список остаётся на выбор."""
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_form(page.form.generate_task())
        user.find(kind=ui.textarea).type('Log in at shop.example with {code}')
        with user:
            page.form.task.uses_new_profiles = False
            page.form.task.profile_ids = ['bob']
            page.form.values.refresh()
        source = page.form.task.source_by_name['code']
        assert (source.kind, source.login_ids) == (ValueKind.TWO_FACTOR, ['ann'])
        await user.should_see('The AI sees neither the code nor the key')
        with user:
            page.form.values._pick_list('code', SimpleNamespace(value='accounts'))
        await user.should_see(f'Each run takes the top line out: {KEY[0]}••••••••{KEY[-1]}')
    assert page.form.task.source_by_name['code'].part == 3


@pytest.mark.parametrize(('prompt', 'site', 'is_offered'), [
    ('Log in to Shop with {code}', 'shop.example', True),
    ('Log in at https://shop.example/login with {code}', 'shop.example', True),
    ('Log in at www.shop.com.au with {code}', 'shop.com.au', True),
    ('Log in at store.com with {code}', 'shop.com.au', False),
    ('Log in at dropbox.com with {code}', 'x.com', False),
    ('Log in at x.com with {code}', 'x.com', True),
    ('Log in at myshop.example with {code}', 'shop.example', False),
    ('Log in at shop.example, the phone gets {code}', 'shop.example', False),
])
async def test_code_is_offered_for_its_site(state: GuiState, prompt: str, site: str, is_offered: bool):
    """Ключ предлагается только для названного сайта, а не для похожего, и не вместо номера 5sim."""
    book = state.manager.logins
    book.save_login(book.get_login('ann').model_copy(update={'site': site}))
    fields = LoginValueFields(state=state, list_row_ids=list, on_change=list)
    has_phone = 'phone' in prompt
    fields.task = AiTask(
        prompt=prompt,
        source_by_name={'phone': ValueSource(kind=ValueKind.NUMBER)} if has_phone else {},
    )
    fields.offer_codes()
    assert ('code' in fields.task.source_by_name) is is_offered
