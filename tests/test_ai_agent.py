import asyncio
import contextlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from patchright.async_api import (
    Error as PlaywrightError,
    TimeoutError as PlaywrightTimeoutError,
)

from antidetect.ai.actions import ActionError, ActionRunner
from antidetect.ai.agent import Agent, RunSlot
from antidetect.ai.constants import ERROR_PAGE_URL, FIELD_STATE_JS, FIELD_TRAITS_JS
from antidetect.ai.model import ModelError
from antidetect.ai.secret_guard import SecretGuard
from antidetect.ai.site_book import SiteBook
from antidetect.ai.structures import (
    AgentAction,
    AiRun,
    AiTask,
    EntryKind,
    ModelReply,
    PageElement,
    PageView,
    RunEntry,
    RunStatus,
    TalkEntry,
    TalkKind,
    Verdict,
)
from antidetect.ai.value_book import ValueBook
from tests.conftest import wait_until

PROMPT = 'Log in at https://shop.example/ with {email} and {password}'
VALUES = {'email': 'ann@mail.example', 'password': 'Kq7-violet'}
LOG_IN = {
    'seen': 'A login form',
    'actions': [
        {'do': 'type', 'on': 1, 'text': '{email}'},
        {'do': 'type', 'on': 2, 'text': '{password}'},
        {'do': 'click', 'on': 3},
    ],
}
DONE = {'seen': 'Logged in', 'actions': [{'do': 'done', 'text': 'Logged in', 'values': {'user': 'Ann'}}]}


def make_view(names: tuple[str, ...], url: str = 'https://shop.example/', text: str = '') -> PageView:
    """Страница из полей и кнопок с этими именами."""
    elements = [
        PageElement(number, f'e{number}', 'button', name, '', '', (), (), (0.0, 0.0, 9.0, 9.0))
        for number, name in enumerate(names, start=1)
    ]

    return PageView(url=url, text=text or '\n'.join(names), elements=elements)


LOGIN_VIEW = make_view(('Email', 'Password', 'Log in'))
HOME_VIEW = make_view(('Log out',))


class StubReader:
    """Вкладка, в которой страницы идут одна за другой."""

    def __init__(self, views: list[PageView]):
        self.views: list[PageView] = views
        self.book: ValueBook = ValueBook(VALUES)
        self.dialog = None
        self.shown: PageView = views[0]

    async def read(self) -> tuple[PageView, None]:
        """Показывает следующую страницу, последняя остаётся."""
        self.shown = self.views.pop(0) if len(self.views) > 1 else self.views[0]

        return self.shown, None

    async def get_page(self) -> SimpleNamespace:
        """Вкладка с адресом страницы."""
        return SimpleNamespace(url=self.shown.url)

    async def read_elements(self) -> list[PageElement]:
        """Пока действия идут, страница не меняется."""
        return self.shown.elements


class StubModel:
    """Модель с записанными ответами."""

    def __init__(self, answers: list[dict | str], cost_usd: float = 0.001):
        self.model: str = 'stub'
        self.answers: list[dict | str] = answers
        self.cost_usd: float = cost_usd
        self.questions: list[str] = []

    async def ask(self, prompt: str, text: str, picture: bytes | None = None) -> ModelReply:
        """Отдаёт следующий ответ."""
        self.questions.append(text)
        answer = self.answers.pop(0)

        return ModelReply(text=answer if isinstance(answer, str) else json.dumps(answer), cost_usd=self.cost_usd)


@pytest.fixture
def done_actions(monkeypatch: pytest.MonkeyPatch) -> list[AgentAction]:
    """Действия, которые дошли до браузера."""
    actions: list[AgentAction] = []

    async def run(self: ActionRunner, action: AgentAction, view: PageView) -> str:
        actions.append(action)
        if action.do == 'ask':
            return f'the person: {await self.ask_person(action.text)}'

        return 'ok'

    monkeypatch.setattr(ActionRunner, 'run', run)

    return actions


def make_agent(
    tmp_path: Path,
    views: list[PageView],
    model: StubModel,
    task: AiTask | None = None,
    sites: SiteBook | None = None,
    slot: RunSlot | None = None,
) -> Agent:
    """Агент с этими страницами и ответами."""
    task = task or AiTask(prompt=PROMPT)
    reader = StubReader(views)

    return Agent(
        run=AiRun(
            task_id=task.task_id,
            profile_id='p',
            profile_name='ann',
            model='stub',
            entries=[RunEntry(kind=EntryKind.PERSON, text=PROMPT)],
        ),
        task=task,
        model=model,
        reader=reader,
        guard=SecretGuard(book=reader.book, find_trusted_hosts=list, on_trust=print),
        phone=None,
        max_cost_usd=0.5,
        rules='Refuse newsletters',
        sites=sites or SiteBook(tmp_path / 'sites.json'),
        find_result_names=lambda: ['price'],
        run_folder=tmp_path / 'run',
        slot=slot or RunSlot(asyncio.Semaphore(1)),
        on_change=lambda: None,
    )


def make_actions(
    reader: StubReader,
    trusted_hosts: list[str] | None = None,
    ask_person=None,
    task_text: str = '',
) -> ActionRunner:
    """Действия без номеров, сайты задачи помнит trusted_hosts."""
    trusted_hosts = trusted_hosts if trusted_hosts is not None else []

    return ActionRunner(
        task_text=task_text,
        reader=reader,
        guard=SecretGuard(
            book=reader.book,
            find_trusted_hosts=lambda: trusted_hosts,
            on_trust=lambda host, question: trusted_hosts.append(host),
        ),
        phone=None,
        ask_person=ask_person,
    )


async def test_task_ends_with_its_values(tmp_path: Path, done_actions: list[AgentAction]):
    """Модель заполнила форму, увидела результат и назвала найденное."""
    agent = make_agent(tmp_path, views=[LOGIN_VIEW, HOME_VIEW], model=StubModel([LOG_IN, DONE]))
    await agent.work()
    assert agent.run.status is RunStatus.DONE
    assert agent.run.result_by_name == {'user': 'Ann'}
    assert [action.do for action in done_actions] == ['type', 'type', 'click']


async def test_password_never_reaches_the_model(tmp_path: Path, done_actions: list[AgentAction]):
    """Сайт показал пароль на странице: модель и история получают только его имя."""
    shown = make_view(('Log out',), text='Your password is Kq7-violet')
    model = StubModel([LOG_IN, DONE])
    agent = make_agent(tmp_path, views=[LOGIN_VIEW, shown], model=model)
    await agent.work()
    assert 'Your password is {password}' in model.questions[1]
    assert not any(VALUES['password'] in question for question in model.questions)
    assert VALUES['password'] not in agent.run.model_dump_json()


async def test_repeat_asks_the_model_less(tmp_path: Path, done_actions: list[AgentAction]):
    """Знакомая страница во втором прогоне проходится без вопроса к модели."""
    task = AiTask(prompt=PROMPT)
    first = make_agent(tmp_path, views=[LOGIN_VIEW, HOME_VIEW], model=StubModel([LOG_IN, DONE]), task=task)
    await first.work()
    task.path = first.path.generate_path('r')
    model = StubModel([DONE])
    second = make_agent(tmp_path, views=[LOGIN_VIEW, HOME_VIEW], model=model, task=task)
    await second.work()
    assert (second.run.turn_count, second.run.recalled_count) == (1, 1)
    assert done_actions[:3] == done_actions[3:]


async def test_words_in_the_middle_of_a_run(tmp_path: Path, done_actions: list[AgentAction]):
    """Слова человека отменяют повтор по памяти и попадают в следующий вопрос."""
    task = AiTask(prompt=PROMPT)
    first = make_agent(tmp_path, views=[LOGIN_VIEW, HOME_VIEW], model=StubModel([LOG_IN, DONE]), task=task)
    await first.work()
    task.path = first.path.generate_path('r')
    model = StubModel([LOG_IN, DONE])
    second = make_agent(tmp_path, views=[LOGIN_VIEW, HOME_VIEW], model=model, task=task)
    second.hear('Use the other account')
    await second.work()
    assert 'The person: Use the other account' in model.questions[0]
    assert second.run.recalled_count == 0
    assert second.is_led


async def test_question_waits_for_the_person(tmp_path: Path, done_actions: list[AgentAction]):
    """Вопрос модели останавливает прогон до ответа."""
    question = {'seen': 'A captcha', 'actions': [{'do': 'ask', 'text': 'Solve the captcha, please'}]}
    agent = make_agent(tmp_path, views=[HOME_VIEW], model=StubModel([question, DONE]))
    work = asyncio.create_task(agent.work())
    await wait_until(lambda: agent.run.status is RunStatus.ASKING, 'no question')
    agent.answer.set_result('Solved')
    await asyncio.wait_for(work, timeout=5.0)
    assert [entry.text for entry in agent.run.entries if entry.kind is EntryKind.PERSON] == [PROMPT, 'Solved']
    assert agent.run.status is RunStatus.DONE


async def test_dear_run_asks_first(tmp_path: Path, done_actions: list[AgentAction]):
    """Прогон дороже лимита сам дальше не идёт."""
    agent = make_agent(tmp_path, views=[LOGIN_VIEW, HOME_VIEW], model=StubModel([LOG_IN, DONE], cost_usd=0.6))
    work = asyncio.create_task(agent.work())
    await wait_until(lambda: agent.run.status is RunStatus.ASKING, 'no question')
    assert agent.run.turn_count == 1
    work.cancel()


async def test_refusal_is_shown_as_it_is(tmp_path: Path):
    """Модель отказалась: человек видит её слова и может взять другую модель."""
    agent = make_agent(tmp_path, views=[HOME_VIEW], model=StubModel(['I cannot help with that.'] * 3))
    with pytest.raises(ModelError, match='stub gave no actions: I cannot help with that'):
        await agent.work()


async def test_answer_in_a_block_of_code():
    """JSON внутри пояснений и блока кода всё равно читается."""
    turn = Agent.parse_turn(f'Sure!\n```json\n{json.dumps(DONE)}\n```')
    assert turn.actions[0].values == {'user': 'Ann'}


@pytest.mark.parametrize('url', [
    'http://127.0.0.1:8188/api/profiles',
    'http://localhost:8188/',
    'http://192.168.1.1/',
    'http://[::1]:8188/',
    'http://localhost.:8188/',
    'http://127.1:8188/',
    'http://host.docker.internal:11434/',
    'http://router/',
    'http://127.0.0.1\\@shop.example/',
])
async def test_site_cannot_lead_to_this_computer(tmp_path: Path, url: str):
    """Страница увела агента на локальный API: прогон останавливается до вопроса к модели."""
    model = StubModel([DONE])
    agent = make_agent(tmp_path, views=[make_view(('Start',), url=url)], model=model)
    with pytest.raises(ActionError, match='not open to tasks'):
        await agent.work()
    assert not model.questions


def test_named_local_address_is_open():
    """Адрес из задания открыт, соседний порт того же компьютера нет."""
    actions = make_actions(StubReader([HOME_VIEW]), task_text='Open http://127.0.0.1:3000/')
    assert actions.is_open_address('http://127.0.0.1:3000/a')
    for url in ('http://127.0.0.1:8188/api/profiles', 'http://127.0.0.1:300/', 'http://127.0.0.1/'):
        assert not actions.is_open_address(url)


@pytest.mark.parametrize(('answer', 'is_open'), [('No, 192.168.1.1 is my router', False), ('Yes, open it', True)])
async def test_local_address_needs_a_yes(answer: str, is_open: bool):
    """Отказ с этим же адресом его не открывает, ответ действует до конца прогона."""
    field = StubField(url='https://shop.example/')
    questions: list[str] = []

    async def ask_person(question: str, answers: tuple[str, ...]) -> str:
        questions.append(question)

        return answer

    reader = StubReader([HOME_VIEW])
    reader.get_page = lambda: asyncio.sleep(0, result=field)
    actions = make_actions(reader, ask_person=ask_person)
    action = AgentAction(do='open', text='http://192.168.1.1/')
    for _ in range(2):
        with contextlib.nullcontext() if is_open else pytest.raises(ActionError, match='does not open'):
            await actions.run(action=action, view=HOME_VIEW)
    assert len(field.given) == (2 if is_open else 0)
    assert questions == ['192.168.1.1 is on this computer or in its network. Open it?']


async def test_file_of_the_computer_never_opens():
    """Файл и внутренняя страница Chrome не открываются и с согласия."""
    reader = StubReader([HOME_VIEW])
    reader.get_page = lambda: asyncio.sleep(0, result=StubField(url='https://shop.example/'))
    actions = make_actions(reader)
    for url in ('file:///etc/passwd', 'chrome://settings/'):
        with pytest.raises(ActionError, match='not open to tasks'):
            await actions.run(action=AgentAction(do='open', text=url), view=HOME_VIEW)


async def test_changed_page_stops_the_plan(tmp_path: Path, done_actions: list[AgentAction], monkeypatch):
    """Посреди пачки страница сменилась: остаток плана не нажимается вслепую."""
    agent = make_agent(tmp_path, views=[LOGIN_VIEW, HOME_VIEW], model=StubModel([LOG_IN, DONE]))
    monkeypatch.setattr(agent.reader, 'read_elements', lambda: asyncio.sleep(0, result=HOME_VIEW.elements))
    await agent.work()
    assert [action.do for action in done_actions] == ['type']
    assert '2 planned actions left out: the page has no button "Password" any more' in [
        entry.text
        for entry in agent.run.entries
    ]


async def test_action_on_a_missing_number(tmp_path: Path, done_actions: list[AgentAction]):
    """Модель назвала номер, которого на странице нет: прогон идёт дальше, а не падает."""
    wrong = {'seen': 'A form', 'actions': [LOG_IN['actions'][0], {'do': 'click', 'on': 77}]}
    agent = make_agent(tmp_path, views=[LOGIN_VIEW, HOME_VIEW], model=StubModel([wrong, DONE]))
    await agent.work()
    assert agent.run.status is RunStatus.DONE
    assert '1 planned actions left out: the page has no [77]' in [entry.text for entry in agent.run.entries]


@pytest.mark.parametrize(('text', 'answers', 'is_open'), [
    ('{photo}', [], True),
    ('named', [], True),
    ('{named}', [], True),
    ('secret', ['No, not secret.png'], False),
    ('secret', ['Yes, give it'], True),
    ('{missing}', [], False),
])
async def test_only_named_files_leave_the_computer(tmp_path: Path, text: str, answers: list[str], is_open: bool):
    """Сайт просит чужой файл: без вопроса уходит только тот, который назван в задании."""
    path_by_name = {name: tmp_path / f'{name}.png' for name in ('photo', 'named', 'secret')}
    for path in path_by_name.values():
        path.write_bytes(b'x')
    reader = StubReader([HOME_VIEW])
    reader.book = ValueBook({'photo': str(path_by_name['photo'])})
    given: list[Path] = []

    async def ask_person(question: str, answers_shown: tuple[str, ...]) -> str:
        assert answers_shown == ('Yes, give it', 'No')

        return answers.pop(0)

    class Page:
        """Кнопка выбора файла."""

        url = 'https://shop.example/'

        async def click(self, timeout: float):
            """Открывает окно выбора."""

        async def set_files(self, path: Path):
            """Получает файл."""
            given.append(path)

        @contextlib.asynccontextmanager
        async def expect_file_chooser(self, timeout: float):
            """Ждёт окно выбора."""
            yield SimpleNamespace(value=asyncio.sleep(0, result=self))

    page = Page()
    name = text.strip('{}')
    actions = make_actions(reader, ask_person=ask_person, task_text=f'Send {path_by_name["named"]}')
    actions._locate = lambda **_: asyncio.sleep(0, result=page)
    action = AgentAction(do='upload', on=1, text=text.replace(name, str(path_by_name[name])) if text != '{photo}' and name in path_by_name else text)
    for _ in range(2):
        with contextlib.nullcontext() if is_open else pytest.raises(ActionError, match='has given no|does not give'):
            await actions._upload(page=page, action=action, view=HOME_VIEW)
    assert given == ([path_by_name[name]] * 2 if is_open else [])
    assert not answers


async def test_talk_is_kept_without_the_password(tmp_path: Path, done_actions: list[AgentAction]):
    """Вся переписка с моделью лежит в файле прогона, пароля в ней нет."""
    agent = make_agent(tmp_path, views=[LOGIN_VIEW, HOME_VIEW], model=StubModel([LOG_IN, DONE]))
    await agent.work()
    lines = (tmp_path / 'run' / 'talk.jsonl').read_text().splitlines()
    talk = [TalkEntry.model_validate_json(line) for line in lines]
    assert [entry.kind for entry in talk] == [TalkKind.STEP, TalkKind.STEP]
    assert 'Refuse newsletters' in talk[0].question
    assert VALUES['password'] not in ''.join(lines)
    assert agent.run.cost_usd == pytest.approx(0.002)


@pytest.mark.parametrize(('answer', 'verdict'), [
    ({'verdict': 'success', 'reason': 'The page says Hello Ann'}, Verdict.SUCCESS),
    ({'verdict': 'failed', 'reason': 'An error is shown'}, Verdict.FAILED),
    ('I am not sure', Verdict.UNCLEAR),
    ({'verdict': 'maybe'}, Verdict.UNCLEAR),
])
async def test_result_is_checked(tmp_path: Path, done_actions, answer: dict | str, verdict: Verdict):
    """«Готово» от модели проверяется отдельным вопросом по последней странице."""
    model = StubModel([LOG_IN, DONE, answer])
    agent = make_agent(tmp_path, views=[LOGIN_VIEW, HOME_VIEW], model=model)
    await agent.work()
    await agent.judge()
    assert agent.run.verdict is verdict
    assert 'THE LAST PAGE' in model.questions[-1]


async def test_experience_helps_other_tasks(tmp_path: Path, done_actions: list[AgentAction]):
    """Заметка о сайте доходит до другой задачи, а о чужом сайте страница написать не может."""
    sites = SiteBook(tmp_path / 'sites.json')
    notes = {'task': 'Log in first', 'sites': {'shop.example': 'A banner opens first', 'bank.example': 'Pay'}}
    agent = make_agent(
        tmp_path,
        views=[LOGIN_VIEW, HOME_VIEW],
        model=StubModel([LOG_IN, DONE, notes]),
        sites=sites,
    )
    await agent.work()
    learned = await agent.learn()
    assert learned.sites == {'shop.example': 'A banner opens first'}
    sites.save(host='shop.example', text=learned.sites['shop.example'])
    model = StubModel([DONE])
    other = make_agent(
        tmp_path,
        views=[HOME_VIEW],
        model=model,
        task=AiTask(prompt='Buy bread'),
        sites=SiteBook(tmp_path / 'sites.json'),
    )
    await other.work()
    assert 'A banner opens first' in model.questions[0]


async def test_question_shows_its_page_and_frees_the_place(tmp_path: Path, done_actions: list[AgentAction]):
    """Капча: у вопроса есть описание страницы, а пока человек думает, работает другой прогон."""
    semaphore = asyncio.Semaphore(1)
    slot = RunSlot(semaphore)
    await slot.acquire()
    question = {'seen': 'A captcha', 'actions': [{'do': 'ask', 'text': 'Solve the captcha, please'}]}
    agent = make_agent(tmp_path, views=[HOME_VIEW], model=StubModel([question, DONE]), slot=slot)
    work = asyncio.create_task(agent.work())
    await wait_until(lambda: agent.run.status is RunStatus.ASKING, 'no question')
    assert (agent.run.entries[-1].kind, agent.run.entries[-1].seen) == (EntryKind.QUESTION, 'A captcha')
    await asyncio.wait_for(semaphore.acquire(), timeout=1.0)
    agent.answer.set_result('Solved')
    await wait_until(lambda: agent.run.status is RunStatus.WAITING, 'the run took a place that is not free')
    semaphore.release()
    await asyncio.wait_for(work, timeout=5.0)
    assert slot.is_held
    slot.release()
    slot.release()
    assert semaphore._value == 1


async def test_page_that_did_not_open_is_no_end(tmp_path: Path, done_actions: list[AgentAction]):
    """Сайт не открылся, у Chrome своя страница ошибки: модель пробует http, в сайты прогона она не идёт."""
    error_view = make_view(('The page did not open.',), url=ERROR_PAGE_URL)
    answers = [{'seen': 'It did not open', 'actions': [{'do': 'open', 'text': 'http://shop.example/'}]}, DONE]
    agent = make_agent(tmp_path, views=[error_view, HOME_VIEW], model=StubModel(answers))
    await agent.work()
    assert agent.run.status is RunStatus.DONE
    assert agent.run.hosts == [SiteBook.determine_host(HOME_VIEW.url)]


async def test_model_knows_the_names_of_other_runs(tmp_path: Path, done_actions: list[AgentAction]):
    """Четыре профиля ищут цену: у найденного одно имя, иначе в таблице по колонке на профиль."""
    model = StubModel([DONE])
    await make_agent(tmp_path, views=[HOME_VIEW], model=model).work()
    assert 'use the same ones:\nprice' in model.questions[0]


@pytest.mark.parametrize(('name', 'general_name'), [
    ('delivery cost to Berlin', 'delivery cost'),
    ('цена в Berlin', 'цена'),
    ('price', 'price'),
    ('Berlin', 'Berlin'),
    ('to Berlin', 'to Berlin'),
    ('hotel Berlin', 'hotel Berlin'),
    ('delivery to EastBerlin', 'delivery to EastBerlin'),
])
def test_names_of_what_is_found_fit_all_profiles(tmp_path: Path, name: str, general_name: str):
    """Город профиля в имени дал бы в таблице по колонке на каждый профиль."""
    agent = make_agent(tmp_path, views=[HOME_VIEW], model=StubModel([]))
    agent.book.text_by_name['city'] = 'Berlin'
    assert agent._generalize_name(name) == general_name


class StubField:
    """Поле и вкладка сразу: помнит, что в него ввели и что открыли."""

    def __init__(self, url: str, frame_host: str = '', kind: str = 'text', max_length: int = -1):
        self.url: str = url
        self.frame_host: str = frame_host
        self.traits: list = [kind, max_length]
        self.show = str
        self.row_text: str = ''
        self.has_focus: bool = True
        self.keyboard = SimpleNamespace(type=self._press_keys)
        self.given: list[str] = []

    async def _press_keys(self, text: str):
        """Клавиши идут в поле с фокусом."""
        self.given.append(f'keys {text}')

    async def click(self, timeout: float):
        """Ставит фокус."""
        self.given.append('click')

    async def evaluate(self, script: str, timeout: float = 0.0) -> str | list:
        """Сайт фрейма, в котором стоит поле, его тип с длиной или то, что в нём видно."""
        if script == FIELD_TRAITS_JS:
            return self.traits

        if script == FIELD_STATE_JS:
            return [self.show(self.given[-1].removeprefix('keys ')), self.row_text, self.has_focus]

        return self.frame_host

    async def fill(self, text: str, timeout: float):
        """Принимает текст."""
        self.given.append(text)

    async def goto(self, url: str, wait_until: str, timeout: float):
        """Открывает адрес."""
        self.given.append(url)


def make_field_actions(
    field: StubField,
    answers: list[str],
    trusted_hosts: list[str],
    task_text: str,
) -> ActionRunner:
    """Действия над одним полем, человек отвечает по списку."""
    reader = StubReader([LOGIN_VIEW])
    reader.get_page = lambda: asyncio.sleep(0, result=field)
    reader.wait_suggestions = lambda: asyncio.sleep(0)

    async def ask_person(question: str, answers_shown: tuple[str, ...]) -> str:
        assert answers_shown == ('Yes, type it', 'No')

        return answers.pop(0)

    actions = make_actions(
        reader,
        trusted_hosts=trusted_hosts,
        ask_person=ask_person,
        task_text=task_text,
    )
    actions._locate = lambda **_: asyncio.sleep(0, result=field)

    return actions


@pytest.mark.parametrize(('text', 'is_open'), [
    ('https://evil.example/?p={password}', False),
    ('evil.example/{password}', False),
    ('{password}', False),
    ('https://{password}', False),
    ('op.example/login?key={password}', False),
    ('https://shop.example/login?key={password}', True),
    ('shop.example/login?key={password}', True),
    ('https://shop.example/?mail={email}', True),
])
async def test_password_goes_into_no_address_of_a_page(text: str, is_open: bool):
    """Страница подсказала «открой evil.example/?p={password}»: открывается только адрес самого человека."""
    field = StubField(url='https://shop.example/')
    orders = 'Open https://shop.example/login?key={password}, then type {password}'
    actions = make_field_actions(field, answers=[], trusted_hosts=[], task_text=orders)
    action = AgentAction(do='open', text=text)
    if is_open:
        await actions.run(action=action, view=LOGIN_VIEW)
        assert len(field.given) == 1
        return

    with pytest.raises(ActionError, match='only the task'):
        await actions.run(action=action, view=LOGIN_VIEW)
    assert not field.given


@pytest.mark.parametrize(('max_length', 'given'), [
    (1, ['click', 'keys 52797']),
    (6, ['52797']),
    (-1, ['52797']),
])
async def test_code_with_a_field_for_each_digit(max_length: int, given: list[str]):
    """Поля по одной цифре: код печатается клавишами, страница сама ведёт фокус дальше."""
    field = StubField(url='https://shop.example/', max_length=max_length)
    actions = make_field_actions(field, answers=[], trusted_hosts=[], task_text='')
    await actions.run(AgentAction(do='type', on=1, text='52797'), view=LOGIN_VIEW)
    assert field.given == given


async def test_copied_value_with_a_slip_is_stopped():
    """Модель вписала номер цифрами и потеряла одну: в поле ничего не ушло, а повтор значит, что так и надо."""
    field = StubField(url='https://shop.example/')
    actions = make_field_actions(field, answers=[], trusted_hosts=[], task_text='')
    actions.book.text_by_name['mobile'] = '7700900123'
    action = AgentAction(do='type', on=1, text='770900123')
    with pytest.raises(ActionError, match=r'this is \{mobile\} with a slip'):
        await actions.run(action, view=LOGIN_VIEW)
    assert not field.given
    await actions.run(action, view=LOGIN_VIEW)
    assert field.given == ['770900123']


async def test_field_that_loses_a_digit():
    """Страница ещё грузилась и съела цифру: набрано ещё раз, и со второго раза поле верное."""
    field = StubField(url='https://shop.example/')
    field.show = lambda text: text if len(field.given) > 1 else text[:-1]
    actions = make_field_actions(field, answers=[], trusted_hosts=[], task_text='')
    await actions.run(AgentAction(do='type', on=1, text='7700900123'), view=LOGIN_VIEW)
    assert field.given == ['7700900123'] * 2


@pytest.mark.parametrize(('text', 'kept', 'has_focus', 'question'), [
    ('ls', '', True, 'the field is empty after it'),
    ('ann@mail.example, bob@mail.example', 'bob@mail.example', True, 'the field holds "bob@mail.example"'),
    ('52797', '5', False, 'one character a field'),
])
async def test_page_that_takes_the_text_out(text: str, kept: str, has_focus: bool, question: str):
    """Терминал, метки через запятую, код по цифре: второй ввод удвоил бы текст, решает модель."""
    field = StubField(url='https://shop.example/')
    field.show, field.has_focus = lambda given: kept, has_focus
    actions = make_field_actions(field, answers=[], trusted_hosts=[], task_text='')
    with pytest.raises(ActionError, match=question):
        await actions.run(AgentAction(do='type', on=1, text=text), view=LOGIN_VIEW)
    assert field.given == [text]


@pytest.mark.parametrize(('row_text', 'is_whole'), [('52797', True), ('52797ann@mail.example', True), ('5279', False)])
@pytest.mark.parametrize('max_length', [1, -1])
async def test_digits_of_a_code_are_counted(max_length: int, row_text: str, is_whole: bool):
    """Код по цифре сверяется по всем полям сразу, есть у них maxlength или нет."""
    field = StubField(url='https://shop.example/', max_length=max_length)
    field.show, field.row_text, field.has_focus = lambda given: '5', row_text, False
    actions = make_field_actions(field, answers=[], trusted_hosts=[], task_text='')
    with contextlib.nullcontext() if is_whole else pytest.raises(ActionError, match='one character a field'):
        await actions.run(AgentAction(do='type', on=1, text='52797'), view=LOGIN_VIEW)
    assert field.given == (['click', 'keys 52797'] if max_length == 1 else ['52797'])


async def test_drawn_editor_gets_the_text_once():
    """Редактор, который страница рисует сама, берёт только клавиши: читать в нём нечего."""
    async def refuse(text: str, timeout: float):
        raise PlaywrightError('Element is not an <input>, <textarea> or [contenteditable] element')

    field = StubField(url='https://shop.example/')
    field.fill, field.show = refuse, lambda given: ''
    actions = make_field_actions(field, answers=[], trusted_hosts=[], task_text='')
    await actions.run(AgentAction(do='type', on=1, text='hello'), view=LOGIN_VIEW)
    assert field.given == ['click', 'keys hello']


@pytest.mark.parametrize(('text', 'shown'), [
    ('ann@mail.example', '"ann@mail.exampl"'),
    ('{password}', '9 characters of 10'),
])
async def test_field_that_shows_another_text(text: str, shown: str):
    """Поле держит не то: модель узнаёт об этом один раз, а пароль ей не показан."""
    field = StubField(url='https://shop.example/')
    field.show = lambda given: given[:-1]
    actions = make_field_actions(field, answers=[], trusted_hosts=['shop.example'], task_text='')
    action = AgentAction(do='type', on=1, text=text)
    with pytest.raises(ActionError, match=f'the field holds {shown} after it'):
        await actions.run(action, view=LOGIN_VIEW)
    assert await actions.run(action, view=LOGIN_VIEW) == 'ok'


@pytest.mark.parametrize(('kind', 'max_length', 'text', 'given'), [
    ('tel', -1, '+44 7700 900123', '+44 7700 900123'),
    ('tel', 12, '+44 7700 900123', '447700900123'),
    ('number', -1, '7700 900123', '7700900123'),
    ('number', -1, '12345.67', '12345.67'),
    ('number', -1, '-73.985656', '-73.985656'),
    ('text', 20, 'ann@mail.example', 'ann@mail.example'),
])
async def test_text_fits_its_field(kind: str, max_length: int, text: str, given: str):
    """Пробелы и плюс уходят из номера только там, где полю для них нет места."""
    field = StubField(url='https://shop.example/', kind=kind, max_length=max_length)
    actions = make_field_actions(field, answers=[], trusted_hosts=[], task_text='')
    await actions.run(AgentAction(do='type', on=1, text=text), view=LOGIN_VIEW)
    assert field.given == [given]


@pytest.mark.parametrize(('text', 'length'), [('+447700900123', 12), ('123456789.50', 12)])
async def test_text_longer_than_its_field(text: str, length: int):
    """Номер с кодом страны или сумма не влезает: обрезанным ничего не вводится, модель берёт другую форму."""
    field = StubField(url='https://shop.example/', kind='tel', max_length=10)
    actions = make_field_actions(field, answers=[], trusted_hosts=[], task_text='')
    with pytest.raises(ActionError, match=f'the field takes 10 characters, the text has {length}'):
        await actions.run(AgentAction(do='type', on=1, text=text), view=LOGIN_VIEW)
    assert not field.given


@pytest.mark.parametrize(('role', 'point', 'is_clicked'), [
    ('icon', [17.0, 22.0], True),
    ('checkbox', [17.0, 22.0], True),
    ('checkbox', None, False),
    ('button', [17.0, 22.0], False),
])
async def test_layer_over_a_drawn_check_box(role: str, point: list[float] | None, is_clicked: bool):
    """Галочку закрывает её же слой: щелчок идёт в него. Под чужим баннером и на кнопке вслепую не жмут."""
    points: list[tuple[float, float]] = []

    async def refuse(timeout: float):
        raise PlaywrightTimeoutError('element is covered')

    async def click(x: float, y: float):
        points.append((x, y))

    target = SimpleNamespace(
        click=refuse,
        evaluate=lambda script, timeout: asyncio.sleep(0, result=point),
    )
    page = SimpleNamespace(mouse=SimpleNamespace(click=click))
    view = PageView(
        url='https://shop.example/',
        text='',
        elements=[PageElement(1, 'e1', role, '', '', '', (), (), (10.0, 20.0, 14.0, 4.0))],
    )
    reader = StubReader([view])
    reader.get_page = lambda: asyncio.sleep(0, result=page)
    actions = make_actions(reader)
    actions._locate = lambda **_: asyncio.sleep(0, result=target)
    with contextlib.nullcontext() if is_clicked else pytest.raises(PlaywrightTimeoutError):
        await actions.run(AgentAction(do='click', on=1), view=view)
    assert points == ([(17.0, 22.0)] if is_clicked else [])


async def test_code_comes_while_the_page_waits():
    """Код пришёл через минуту, страница за это время нарисовала форму заново: поле ищется ещё раз."""
    fields = [StubField(url='https://shop.example/'), StubField(url='https://shop.example/')]
    actions = make_field_actions(fields[0], answers=[], trusted_hosts=[], task_text='')
    typed: list[str] = []

    async def prepare(text: str, ask_person) -> str:
        actions._locate = lambda **_: asyncio.sleep(0, result=fields[1])
        actions.book.text_by_name['code'] = '52797'

        return 'the message: 52797 is your code'

    actions.phone = SimpleNamespace(prepare=prepare, mark_typed=typed.append)
    outcome = await actions.run(AgentAction(do='type', on=1, text='{code}'), view=LOGIN_VIEW)
    assert outcome == 'ok, the message: 52797 is your code'
    assert ([field.given for field in fields], typed) == ([[], ['52797']], ['52797'])


async def test_doubted_number_is_with_the_site():
    """Поле показало номер не так: модель узнаёт и это, и цену, а код после такого ввода уже ждут."""
    field = StubField(url='https://shop.example/')
    field.show = lambda given: given[:-1]
    actions = make_field_actions(field, answers=[], trusted_hosts=[], task_text='')
    typed: list[str] = []

    async def prepare(text: str, ask_person) -> str:
        actions.book.text_by_name['mobile'] = '7700900123'

        return 'rented 7700900123 for $0.07'

    actions.phone = SimpleNamespace(prepare=prepare, mark_typed=typed.append)
    with pytest.raises(ActionError, match=r'^rented 7700900123 for \$0\.07, but the field holds "770090012"'):
        await actions.run(AgentAction(do='type', on=1, text='{mobile}'), view=LOGIN_VIEW)
    assert typed == ['7700900123']


async def test_new_number_needs_a_number():
    """В задаче без номера 5sim менять нечего: модель просит номер у человека."""
    reader = StubReader([HOME_VIEW])
    reader.get_page = lambda: asyncio.sleep(0)
    with pytest.raises(ActionError, match='ask the person'):
        await make_actions(reader).run(AgentAction(do='new_number'), view=HOME_VIEW)


@pytest.mark.parametrize(('url', 'frame_host', 'orders'), [
    ('https://shop.example/login', 'shop.example', 'Log in at shop.example'),
    ('https://accounts.shop.example/', 'accounts.shop.example', 'Log in at https://www.shop.example/a'),
    ('https://shop.example/', '', 'Log in at my.shop.example'),
    ('http://127.0.0.1:3000/', '127.0.0.1', 'Log in at http://127.0.0.1:3000'),
])
async def test_named_site_gets_the_password(url: str, frame_host: str, orders: str):
    """Сайт из задания и его поддомены получают пароль без вопроса."""
    field = StubField(url=url, frame_host=frame_host)
    actions = make_field_actions(field, answers=[], trusted_hosts=[], task_text=orders)
    await actions.run(AgentAction(do='type', on=2, text='{password}'), view=LOGIN_VIEW)
    assert field.given == [VALUES['password']]


@pytest.mark.parametrize(('url', 'frame_host', 'orders'), [
    ('https://evil.example/', 'evil.example', 'Log in at shop.example'),
    ('https://shop.example/', 'ads.example', 'Log in at shop.example'),
    ('https://shop.example.evil.example/', '', 'Log in at shop.example'),
    ('https://notshop.example/', '', 'Log in at shop.example'),
    ('https://mail.example/', '', 'Log in with ann@mail.example'),
])
async def test_other_site_gets_the_password_after_a_yes(url: str, frame_host: str, orders: str):
    """Чужой сайт или фрейм: пароль уходит только после «Yes», второй раз вопроса нет."""
    field = StubField(url=url, frame_host=frame_host)
    trusted_hosts: list[str] = []
    actions = make_field_actions(
        field,
        answers=['Yes, type it'],
        trusted_hosts=trusted_hosts,
        task_text=orders,
    )
    for _ in range(2):
        await actions.run(AgentAction(do='type', on=2, text='{password}'), view=LOGIN_VIEW)
    assert field.given == [VALUES['password']] * 2
    assert len(trusted_hosts) == 1


@pytest.mark.parametrize('answer', ['No', 'No, evil.example is not our site'])
async def test_refused_site_stays_refused(answer: str):
    """Отказ, в котором назван сайт, его не открывает: ни сразу, ни со второй попытки."""
    field = StubField(url='https://evil.example/')
    trusted_hosts: list[str] = []
    orders = f'Log in at shop.example\n{answer}'
    actions = make_field_actions(
        field,
        answers=[answer],
        trusted_hosts=trusted_hosts,
        task_text='Log in at shop.example',
    )
    for _ in range(3):
        with pytest.raises(ActionError, match='does not give {password}'):
            await actions.run(AgentAction(do='type', on=2, text='{password}'), view=LOGIN_VIEW)
    assert not field.given
    assert not trusted_hosts


async def test_words_after_the_task_give_no_trust(tmp_path: Path):
    """«Stop, not on evil.example» посреди прогона не разрешает этому сайту пароль."""
    agent = make_agent(tmp_path, views=[LOGIN_VIEW], model=StubModel([]))
    agent.hear('Stop, never type it on evil.example')
    assert 'evil.example' in agent._list_orders()
    assert not agent.actions.guard.is_trusted(host='evil.example', task_text=agent.actions.task_text)


def test_password_in_the_address_of_a_form_is_hidden():
    """Форма с method="get" кладёт пароль в адрес страницы в кодировке адреса."""
    book = ValueBook({'password': 'K7&q /ю'})
    for coded in ('K7%26q%20%2F%D1%8E', 'K7%26q+%2F%D1%8E'):
        assert book.hide(f'https://shop.example/?p={coded}') == 'https://shop.example/?p={password}'
