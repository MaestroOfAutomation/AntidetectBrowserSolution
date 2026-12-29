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
from antidetect.gui.run_results import RunResults
from antidetect.gui.state import GuiState
from antidetect.gui.tasks import TasksPage
from antidetect.manager import ProfileManager
from antidetect.structures import Profile, TwoFactorKey
from antidetect.two_factor import TwoFactorError, TwoFactorMaker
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


def make_values(book: ValueBook, hosts: list[str] | None = None) -> TwoFactorValues:
    """Коды по ключу профиля, спрошенные сайты копятся в hosts."""
    asked_hosts = hosts if hosts is not None else []

    def get_key(host: str) -> TwoFactorKey:
        asked_hosts.append(host)

        return MAKER.parse_key(KEY)

    return TwoFactorValues(book=book, key_by_name={}, get_key=get_key)


@pytest.mark.parametrize(('passed_s', 'pauses'), [(0.0, []), (20.0, []), (20.5, [10.0]), (29.75, [0.75])])
async def test_code_that_ends_soon_waits(clock: Clock, passed_s: float, pauses: list[float]):
    """Осталось меньше десяти секунд: берётся код следующего периода, а не тот, что сайт уже не примет."""
    book = make_book()
    clock.now_s = START_S + passed_s
    await make_values(book).prepare(text='{code}', host='shop.example')
    assert clock.pauses == pauses
    assert book.fill('{code}') == generate_code(START_S if not pauses else START_S + 30.0)


async def test_code_is_typed_once(clock: Clock):
    """Сайт не берёт один код дважды: второй раз ждём следующий, а прежний скрыт до конца прогона."""
    book = make_book()
    values = make_values(book)
    await values.prepare(text='{code}', host='shop.example')
    first = book.fill('{code}')
    await values.prepare(text='{code}', host='shop.example')
    second = book.fill('{code}')
    assert (first, second) == (generate_code(START_S), generate_code(START_S + 30.0))
    page = f'Code {first[:3]} {first[3:]} was used, {second} is right. Key: jbsw y3dp ehpk 3pxp, {KEY}'
    assert book.hide(page) == 'Code {code} was used, {code} is right. Key: {code}, {code}'


async def test_other_text_needs_no_code(clock: Clock):
    """Почта печатается без ключа: его не ищут и не ждут."""
    hosts: list[str] = []
    await make_values(make_book(), hosts).prepare(text='{email}', host='shop.example')
    assert (hosts, clock.pauses) == ([], [])


@pytest.mark.parametrize(('answers', 'is_typed'), [(['Yes, type it'], True), (['No'], False)])
async def test_other_site_gets_code_after_yes(clock: Clock, answers: list[str], is_typed: bool):
    """Сайта нет в задаче: сначала вопрос человеку, а до его «да» код даже не считается."""
    field = StubField(url='https://evil.example/', frame_host='evil.example')
    actions = make_field_actions(field, answers=answers, trusted_hosts=[], task_text='Log in at shop.example with {code}')
    actions.book = actions.guard.book = make_book()
    hosts: list[str] = []
    actions.two_factor = make_values(actions.book, hosts)
    typing = actions.run(AgentAction(do='type', on=1, text='{code}'), view=LOGIN_VIEW)
    if is_typed:
        assert await typing == 'ok'
        assert (field.given, hosts) == ([generate_code(START_S)], ['evil.example'])
        return

    with pytest.raises(ActionError, match=r'the person does not give \{code\} to evil\.example'):
        await typing
    assert (field.given, hosts) == ([], [])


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
    agent.actions.guard = SecretGuard(book=book, find_trusted_hosts=lambda: ['shop.example'], on_trust=print)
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
    """Приложение с профилями ann (с ключом) и bob (без ключа) и списком купленных аккаунтов."""
    state = GuiState(ProfileManager(tmp_path / 'data'))
    for name in ('ann', 'bob'):
        state.manager.store.save_profile(Profile(profile_id=name, name=name))
    state.ai.two_factor.add_key('ann', MAKER.parse_key(KEY, site='shop.example'))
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
    values = state.ai._generate_two_factor(run=run, book=book)
    await values.prepare(text='{code}', host='shop.example')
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
        state.ai._generate_two_factor(run=run, book=book)
    assert line.rpartition(':')[2] not in str(error.value)


@pytest.mark.parametrize(('changes', 'reason'), [
    ({'profile_ids': ['ann']}, None),
    ({'profile_ids': ['ann', 'bob']}, 'bob has no 2FA key, add it with 2FA codes'),
    ({'uses_new_profiles': True}, 'new profiles have no 2FA keys, take the keys from a list'),
])
def test_missing_key_is_named_before_start(state: GuiState, changes: dict, reason: str | None):
    """Нет ключа: об этом сказано до запуска браузеров, с профилем, которому его добавить."""
    task = AiTask(**({
        'prompt': 'Type {code}',
        'uses_new_profiles': False,
        'source_by_name': {'code': ValueSource(kind=ValueKind.TWO_FACTOR)},
    } | changes))
    if not reason:
        state.ai._raise_if_empty(task=task, name='code', row_ids=task.row_ids)
        return

    with pytest.raises(AiUnavailableError, match=reason):
        state.ai._raise_if_empty(task=task, name='code', row_ids=task.row_ids)


async def test_key_of_another_site_goes_nowhere(state: GuiState):
    """Ключ профиля от shop.example на другом сайте не берётся, даже если человек разрешил там ввод."""
    task = AiTask(prompt='Type {code}', profile_ids=['ann'], source_by_name={'code': ValueSource(kind=ValueKind.TWO_FACTOR)})
    run = AiRun(
        task_id=task.task_id,
        profile_id='ann',
        profile_name='ann',
        model='stub',
        source_by_name=task.source_by_name,
        entries=[RunEntry(kind=EntryKind.PERSON, text=task.prompt)],
    )
    values = state.ai._generate_two_factor(run=run, book=ValueBook({}, two_factor_names=['code']))
    with pytest.raises(TwoFactorError, match='no 2FA key for other.example'):
        await values.prepare(text='{code}', host='other.example')


async def test_files_leave_without_keys(state: GuiState):
    """Общая задача и файл для другого компьютера уходят без списка с ключами, и об этом сказано."""
    task = make_list_task()
    state.ai.save_task(task)
    shared_tasks = TaskSharing(state.ai)
    shared = shared_tasks.share(task=task, has_experience=True, has_values=True)
    exported = await ConfigFiles(state.ai).export()
    for text in (shared_tasks.generate_file(shared), shared_tasks.describe(shared), exported.text):
        assert KEY not in text
    assert 'the 2FA key for {code}' in shared_tasks.list_missing(shared)
    assert exported.problems == ['The list accounts is left out: it has 2FA keys and this file has no password.']
    assert json.loads(exported.text)['lines_by_list'] == {}


async def test_form_offers_profile_or_list(state: GuiState):
    """В форме: ключ профиля с кнопкой там, где его нет, или последняя часть строки списка, сам ключ не показан."""
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        user.find(kind=ui.textarea).type('Log in at shop.example with {code}')
        with user:
            page.form.task.uses_new_profiles = False
            page.form.task.profile_ids = ['bob']
            page.form.values._pick_kind('code', SimpleNamespace(value='two_factor'))
        await user.should_see('No 2FA key yet: bob')
        user.find('Add a key…').click()
        await user.should_see('2FA codes of bob')
        with user:
            page.form.values._pick_list('code', SimpleNamespace(value='accounts'))
        await user.should_see(f'1 left, next: {KEY[0]}••••••••{KEY[-1]}')
    assert page.form.task.source_by_name['code'].part == 3
