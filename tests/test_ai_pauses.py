import asyncio
import contextlib
import time
from collections.abc import AsyncIterator, Callable
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from antidetect.ai.agent import Agent
from antidetect.ai.constants import EXIT_ANSWERS, START_ANSWERS
from antidetect.ai.model import ModelClient, ProviderError
from antidetect.ai.pause_book import PauseBook, SourcePause
from antidetect.ai.run_model import RunModel
from antidetect.ai.run_queue import RunSlot
from antidetect.ai.service import AiService, AiUnavailableError
from antidetect.ai.structures import (
    AiRun,
    AiTask,
    EntryKind,
    ResultNames,
    RunEntry,
    RunStatus,
    TroubleKind,
    ValueKind,
    ValueSource,
    Verdict,
)
from antidetect.ai.value_book import ValueBook
from antidetect.downloads import SiteDownloads
from antidetect.geo import GeoLookupError
from antidetect.launcher import ExitMovedError
from antidetect.manager import ProfileManager
from antidetect.structures import (
    AiSource,
    ExitFailure,
    GeoInfo,
    Profile,
    ProfileStatus,
    ProxyCheck,
    StickyExit,
)
from tests.conftest import wait_until
from tests.download_tools import FileBrowser, make_tab

Trouble = tuple[int, dict, float]

NO_MONEY: Trouble = (402, {'error': {'message': 'Insufficient credits'}}, 0.0)
WRONG_KEY: Trouble = (401, {'error': {'message': 'User not found.'}}, 0.0)
LIMIT: Trouble = (429, {'error': {'message': 'Rate limit exceeded'}}, 0.0)
BROKEN: Trouble = (503, {'error': {'message': 'Overloaded'}}, 0.0)
SHORT_QUESTION = 'Are you there?'


class StubAgent(Agent):
    """Агент, у которого вся работа и вся проверка — по одному вопросу модели."""

    async def name_results(self) -> ResultNames:
        """Записывать задача ничего не просит."""
        return ResultNames(prompt=self.run.entries[0].text, looks=[])

    async def work(self):
        """Один вопрос, и задача сделана."""
        self.run.status = RunStatus.RUNNING
        await self.check_exit()
        await self.model.ask(prompt='', text='work')
        self.run.entries.append(RunEntry(kind=EntryKind.RESULT, text='Done'))
        self.run.status = RunStatus.DONE

    async def judge(self):
        """Проверка тоже спрашивает модель."""
        await self.model.ask(prompt='', text='check')
        self.run.verdict = Verdict.SUCCESS

    async def learn(self) -> None:
        """Заметок нет."""


class NamingAgent(StubAgent):
    """Агент, который помнит, с какими именами итогов и приметами он начал работу."""
    texts: list[str]
    names: list[tuple[list[str], list[str]]]

    async def name_results(self) -> ResultNames:
        """Имена придумываются не сразу: остальные прогоны успевают дойти до этого места."""
        self.texts.append(self.run.entries[0].text)
        await asyncio.sleep(0.01)
        if len(self.texts) == 1:
            raise ValueError('no JSON object')

        return ResultNames(
            prompt=self.run.entries[0].text,
            names=['price', 'delivery cost'],
            looks=['round case'],
        )

    async def work(self):
        """Работа начинается, когда имена уже есть."""
        self.names.append((self.asked_names, self.looks))
        await super().work()


def make_geo(ip: str, city: str) -> GeoInfo:
    """Место выхода прокси."""
    return GeoInfo(ip=ip, country_code='DE', city=city, timezone='Europe/Berlin', source='test')


class StoppedExit:
    """Наблюдатель за IP профиля: провайдер сменил адрес, страницы стоят."""

    def __init__(self):
        self.known_geo = make_geo(ip='203.0.113.7', city='Berlin')
        self.geo = make_geo(ip='192.0.2.8', city='Munich')
        self.pages_stopped = True
        self.report = SimpleNamespace(warnings=['WebRTC still shows the old IP 203.0.113.7.'])


class Stand:
    """Служба с четырьмя профилями и двумя нейросетями, у которых можно вызвать сбой."""

    def __init__(self, folder: Path):
        self.service = AiService(ProfileManager(folder))
        self.fail: Callable[[str, str], Trouble | None] = lambda key, text: None
        self.questions: list[tuple[str, str]] = []
        self.opened_ids: list[str] = []
        self.start_delay_s: float = 0.0
        self.exit_geo: GeoInfo = make_geo(ip='203.0.113.7', city='Berlin')
        self.proxy_check: ProxyCheck | None = None
        self.browser = FileBrowser(folder / 'Downloads')
        self.downloads = SiteDownloads(self.browser)
        self.connect(source_id='s1', name='Venice', key='k1')
        self.connect(source_id='s2', name='OpenRouter', key='k2')
        for number in range(1, 5):
            self.service.manager.store.save_profile(Profile(profile_id=f'p{number}', name=f'ann {number}'))

    def connect(self, source_id: str, name: str, key: str):
        """Подключает нейросеть или меняет ей ключ."""
        source = AiSource(source_id=source_id, name=name, url=f'https://{name.lower()}.example/v1', key=key)
        self.service.save_source(source)

    async def answer(self, client: ModelClient, body: dict) -> tuple[int, dict, float]:
        """Ответ модели или сбой, который ей придумал тест."""
        text = body['messages'][1]['content']
        self.questions.append((client.key, text))
        await asyncio.sleep(0)

        return self.fail(client.key, text) or (200, {'choices': [{'message': {'content': 'ok'}}]}, 0.0)

    async def open_browser(self, run: AiRun, known_geo: GeoInfo | None, allow_own_ip: bool) -> SimpleNamespace:
        """Записывает, чей браузер открылся. Прокси, который вышел в другой стране, его не открывает."""
        manager = self.service.manager
        if not manager.get_session(run.profile_id):
            manager.own_ip.check(profile=manager.store.get_profile(run.profile_id), allow_own_ip=allow_own_ip)
        if known_geo and self.exit_geo.is_moved_from(known_geo):
            raise ExitMovedError(known_geo=known_geo, geo=self.exit_geo)

        self.opened_ids.append(run.profile_id)

        return SimpleNamespace(
            proxy_check=self.proxy_check,
            plan=SimpleNamespace(proxy='proxy'),
            login_ids_by_run_id={},
            downloads=self.downloads,
        )

    def stop_pages(self, profile_id: str) -> StoppedExit:
        """Меняет IP профиля, страницы ждут человека."""
        watcher = StoppedExit()
        self.service.manager.sticky.watcher_by_id[profile_id] = watcher

        return watcher

    def tell_news(self, profile_id: str):
        """Наблюдатель за IP сообщает приложению новость."""
        self.service.manager._emit(profile_id=profile_id, status=ProfileStatus.RUNNING, message='Exit IP news')

    async def load_pages(self, profile_id: str):
        """Страницы снова идут: человек принял новый IP."""
        self.service.manager.sticky.watcher_by_id[profile_id].pages_stopped = False
        self.tell_news(profile_id)

    async def start(self, profile_ids: list[str], source_id: str = 's1', parallel: int = 3, **fields) -> list[AiRun]:
        """Запускает новую задачу в этих профилях."""
        fields = {'prompt': 'Log in', 'source_id': source_id, 'model': 'm', 'parallel': parallel} | fields

        return await self.service.start(AiTask(profile_ids=profile_ids, **fields))

    async def wait_for_pause(self, count: int) -> SourcePause:
        """Ждёт, пока встанут столько прогонов, и возвращает их паузу."""
        def is_standing() -> bool:
            pauses = self.service.list_pauses()

            return len(pauses) == 1 and len(self.service.list_paused_runs(pauses[0])) == count

        await wait_until(is_standing, 'прогоны не встали')
        # Прогоны, которые спрашивали в этот миг, тоже успевают отдать свои места.
        await asyncio.sleep(0.02)

        return self.service.list_pauses()[0]

    async def finish(self, runs: list[AiRun]) -> list[tuple[RunStatus, Verdict | None]]:
        """Ждёт конца прогонов и возвращает, чем они кончились."""
        async with asyncio.timeout(5.0):
            await asyncio.wait([self.service.job_by_run_id[run.run_id] for run in runs])

        return [(run.status, run.verdict) for run in runs]


@pytest.fixture
async def stand(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Stand]:
    """Прогоны без браузеров, с задержкой перед началом, которую выбрал тест."""
    stand = Stand(tmp_path / 'data')
    service = stand.service
    generate_run_model = service._generate_run_model

    def generate_hasty_model(run: AiRun, slot: RunSlot) -> RunModel:
        model = generate_run_model(run=run, slot=slot)
        model.retry_pauses_s = ()

        return model

    async def open_reader(book: ValueBook, **_) -> SimpleNamespace:
        return SimpleNamespace(
            book=book,
            own_pages=[make_tab('own')],
            attach=Mock(),
            detach=Mock(),
            catch_choosers=Mock(),
            release_choosers=Mock(),
            mouse=AsyncMock(),
        )

    monkeypatch.setattr(ModelClient, '_post', lambda client, body: stand.answer(client=client, body=body))
    monkeypatch.setattr('antidetect.ai.service.random.uniform', lambda *_: stand.start_delay_s)
    monkeypatch.setattr('antidetect.ai.service.Agent', StubAgent)
    monkeypatch.setattr(service, '_generate_run_model', generate_hasty_model)
    monkeypatch.setattr(service, '_open_browser', stand.open_browser)
    monkeypatch.setattr(service, '_open_reader', open_reader)
    monkeypatch.setattr(service, '_describe_browser', lambda **_: None)
    monkeypatch.setattr(service.manager, 'accept_exit', stand.load_pages)
    yield stand
    await service.stop_all()


GOOD = (RunStatus.DONE, Verdict.SUCCESS)


@pytest.mark.parametrize(('failure', 'question_count'), [
    (None, 2),
    (ExitFailure.DOWN, 0),
    (ExitFailure.BAD_LOGIN, 0),
    # Прокси не пускает на сайты, которые называют IP, а сайт задачи может открыть.
    (ExitFailure.DEAD, 2),
])
async def test_silent_proxy_costs_no_question(
    stand: Stand,
    monkeypatch: pytest.MonkeyPatch,
    failure: ExitFailure | None,
    question_count: int,
):
    """Прокси молчал при запуске и молчит до сих пор: прогон кончается сразу и говорит о прокси. Ожил через миг: работает."""
    stand.proxy_check = ProxyCheck(is_ok=False, error='cannot connect to the proxy')
    error = GeoLookupError('cannot connect to the proxy', failure=failure) if failure else None
    monkeypatch.setattr(stand.service.manager.locator, 'get_exit_ip', AsyncMock(return_value='203.0.113.7', side_effect=error))
    [run] = await stand.start(['p1'])
    assert await stand.finish([run]) == [GOOD if question_count else (RunStatus.FAILED, Verdict.FAILED)]
    assert len(stand.questions) == question_count
    if not question_count:
        assert run.entries[-1].text == (
            'The proxy of ann 1 does not work: cannot connect to the proxy. Check it or give the profile another one.'
        )


@pytest.mark.parametrize(('silent_count', 'is_ok'), [(2, True), (9, False)])
async def test_proxy_silent_in_middle_of_run(stand: Stand, monkeypatch: pytest.MonkeyPatch, silent_count: int, is_ok: bool):
    """Прокси замолчал посреди прогона: его ждут, и если он вернулся, прогон идёт дальше, а не кончается."""
    error = GeoLookupError('cannot connect to the proxy', failure=ExitFailure.DOWN)
    answers = [error] * silent_count + ['203.0.113.7']
    monkeypatch.setattr(stand.service.manager.locator, 'get_exit_ip', AsyncMock(side_effect=answers))
    stand.service.proxy_pause_s = 0.0
    run = AiRun(task_id='t1', profile_id='p1', profile_name='ann 1', model='m')
    session = SimpleNamespace(plan=SimpleNamespace(proxy='proxy'))
    with contextlib.nullcontext() if is_ok else pytest.raises(AiUnavailableError, match='The proxy of ann 1 does not'):
        await stand.service._wait_proxy(run=run, session=session)


async def test_one_run_names_results(stand: Stand, monkeypatch: pytest.MonkeyPatch):
    """Четыре прогона начались разом: столбцы таблицы по тексту задачи называет один, у остальных те же. Кривой ответ никого не роняет."""
    monkeypatch.setattr('antidetect.ai.service.Agent', NamingAgent)
    NamingAgent.texts, NamingAgent.names = [], []
    runs = await stand.start(['p1', 'p2', 'p3', 'p4'], parallel=4, prompt='Write down the price')
    assert await stand.finish(runs) == [GOOD] * 4
    assert NamingAgent.texts == ['Write down the price'] * 2
    assert NamingAgent.names == [([], []), *[(['price', 'delivery cost'], ['round case'])] * 3]
    task = stand.service.task_by_id[runs[0].task_id]
    again = await stand.service.start(task)
    assert await stand.finish(again) == [GOOD] * 4
    assert len(NamingAgent.texts) == 2
    task.prompt = 'Write down the price of the lamp'
    [run, *_] = await stand.service.start(task)
    await stand.finish([run])
    assert NamingAgent.texts[2:] == ['Write down the price of the lamp']
    # Имена остались от версии до 5.1, примет в задаче ещё нет.
    task.result_names.looks = None
    [run, *_] = await stand.service.start(task)
    await stand.finish([run])
    assert len(NamingAgent.texts) == 4


async def test_runs_wait_for_money(stand: Stand):
    """Деньги кончились на первом прогоне: ни один не упал, новые браузеры не открываются, после «Go on» все доходят до конца."""
    stand.start_delay_s = 0.05
    stand.fail = lambda key, text: NO_MONEY
    runs = await stand.start(['p1', 'p2', 'p3', 'p4'], parallel=2)
    pause = await stand.wait_for_pause(count=4)
    # Второй прогон уже получил место и ждал своей секунды.
    await asyncio.sleep(0.1)
    assert pause.text == 'Venice has no money left. Add money and press Go on.'
    assert (pause.reason, pause.needs_person, pause.left_s) == ('Insufficient credits', True, None)
    assert {run.status for run in runs} == {RunStatus.WAITING}
    assert stand.opened_ids == ['p1']
    # Окно говорит «открывает браузер» о прогоне с is_opening.
    assert not any(run.is_opening for run in runs)

    stand.questions.clear()
    stand.service.retry_source('s1')
    await wait_until(lambda: stand.questions, 'её не спросили снова')
    await asyncio.sleep(0.02)
    assert stand.questions == [('k1', SHORT_QUESTION)]
    assert stand.service.list_pauses() == [pause]
    assert not pause.is_trying

    stand.fail = lambda key, text: None
    stand.service.retry_source('s1')
    assert await stand.finish(runs) == [GOOD] * 4
    assert not stand.service.list_pauses()


async def test_run_stands_only_at_its_question(stand: Stand, monkeypatch: pytest.MonkeyPatch):
    """Деньги кончились, а второй прогон ещё заполняет форму: ждущим он становится у следующего вопроса, и окно это узнаёт."""
    has_typed = asyncio.Event()
    work = StubAgent.work

    async def type_first(agent: StubAgent):
        agent.run.status = RunStatus.RUNNING
        if agent.run.profile_id == 'p2':
            await has_typed.wait()
        await work(agent)

    monkeypatch.setattr(StubAgent, 'work', type_first)
    stand.fail = lambda key, text: NO_MONEY
    runs = await stand.start(['p1', 'p2'])
    pause = await stand.wait_for_pause(count=1)
    assert stand.service.find_pause(runs[1]) is None
    version = stand.service.version
    has_typed.set()
    await wait_until(lambda: stand.service.find_pause(runs[1]) is pause, 'второй прогон не встал')
    assert stand.service.version > version


async def test_standing_runs_give_their_places(stand: Stand):
    """У одного ИИ нет денег: задача с другим идёт, хотя места заняли прогоны первого."""
    stand.fail = lambda key, text: NO_MONEY if key == 'k1' else None
    await stand.start(['p1', 'p2'], parallel=1)
    await stand.wait_for_pause(count=2)
    others = await stand.start(['p3', 'p4'], source_id='s2', parallel=1)
    assert await stand.finish(others) == [GOOD] * 2


async def test_limit_passes_by_itself(stand: Stand):
    """Предел вопросов в минуту: человек ничего не нажимает, прогоны сами идут дальше, стоявшее время в работу не входит."""
    limits = iter([LIMIT] * 3)
    stand.service.pauses.first_pause_s = 0.3
    stand.fail = lambda key, text: next(limits, None)
    started_at = time.monotonic()
    [run] = await stand.start(['p1'])
    pause = await stand.wait_for_pause(count=1)
    assert pause.text == 'Venice takes no more questions for now. The runs go on by themselves.'
    assert not pause.needs_person
    assert await stand.finish([run]) == [GOOD]
    assert run.duration_s < (time.monotonic() - started_at) / 2
    assert not stand.service.pauses.trouble_counts


async def test_check_waits_for_money_too(stand: Stand):
    """Деньги кончились перед проверкой итога: он ждёт её, а не остаётся «Unclear»."""
    stand.fail = lambda key, text: NO_MONEY if text != 'work' else None
    [run] = await stand.start(['p1'])
    await stand.wait_for_pause(count=1)
    assert (run.status, run.verdict) == (RunStatus.DONE, None)
    stand.fail = lambda key, text: None
    stand.service.retry_source('s1')
    assert await stand.finish([run]) == [GOOD]


async def test_new_key_is_tried_at_once(stand: Stand):
    """Человек вписал в Settings другой ключ: прогоны идут с ним, «Go on» нажимать не надо."""
    stand.fail = lambda key, text: WRONG_KEY if key == 'k1' else None
    runs = await stand.start(['p1', 'p2'])
    pause = await stand.wait_for_pause(count=2)
    assert pause.text == 'Venice does not accept the API key. Check it in Settings and press Go on.'
    stand.connect(source_id='s1', name='Venice', key='k3')
    assert await stand.finish(runs) == [GOOD] * 2


async def test_deleted_ai_is_changed(stand: Stand):
    """Нейросеть удалили посреди работы: прогоны ждут, пока человек выберет им другую."""
    stand.fail = lambda key, text: NO_MONEY if key == 'k1' else None
    runs = await stand.start(['p1', 'p2'], parallel=1)
    await stand.wait_for_pause(count=2)
    stand.service.delete_source('s1')
    await wait_until(lambda: stand.service.list_pauses()[0].kind is TroubleKind.DELETED, 'удаление не видно')
    assert stand.service.list_pauses()[0].text == 'Venice is not connected any more. Choose another AI for these runs.'
    stand.service.change_ai(runs, source_id='s2', model='other')
    assert not stand.service.list_pauses()
    saved_runs = AiService(stand.service.manager).run_by_id.values()
    assert {(run.source_name, run.model) for run in saved_runs} == {('OpenRouter', 'other')}
    assert await stand.finish(runs) == [GOOD] * 2
    assert set(stand.questions[-4:]) == {('k2', 'work'), ('k2', 'check')}


async def test_question_without_answer(stand: Stand):
    """На короткий вопрос модель отвечает, на длинный никогда: прогон не стоит вечно, а кончается словами поставщика."""
    stand.service.pauses.first_pause_s = 0.0
    stand.fail = lambda key, text: BROKEN if text != SHORT_QUESTION else None
    [run] = await stand.start(['p1'])
    assert await stand.finish([run]) == [(RunStatus.FAILED, Verdict.FAILED)]
    assert run.verdict_reason == 'venice.example does not answer: Overloaded'
    assert stand.questions.count(('k1', 'work')) == 5


async def test_stop_ends_pause(stand: Stand):
    """Стоящие прогоны остановили: паузы больше нет, и поставщика никто не спрашивает."""
    stand.fail = lambda key, text: LIMIT
    runs = await stand.start(['p1', 'p2'])
    pause = await stand.wait_for_pause(count=2)
    await stand.service.stop_batch(runs[0])
    assert {run.status for run in runs} == {RunStatus.STOPPED}
    assert not stand.service.list_pauses()
    await wait_until(pause.worker.done, 'проверка поставщика идёт дальше')


@pytest.mark.parametrize(('kind', 'asked_s', 'pauses_s'), [
    (TroubleKind.LIMIT, 0.0, [15, 30, 60, 120, 240, 480, 600, 600]),
    # «Приходите через два часа»: раньше спрашивать незачем.
    (TroubleKind.LIMIT, 7200.0, [7200] * 8),
    # Запустили Ollama или вернулся Wi-Fi: ждать после этого десять минут обидно.
    (TroubleKind.NETWORK, 0.0, [15, 30, 60, 60]),
])
async def test_pauses_grow(kind: TroubleKind, asked_s: float, pauses_s: list[int]):
    """Поставщик молчит: спрашивают его всё реже, до своего предела, и не раньше, чем он просил."""
    book = PauseBook(try_model=Mock(), on_change=Mock())
    error = ProviderError(kind=kind, name='venice', reason='busy', pause_s=asked_s)
    pause = SourcePause(run=AiRun(task_id='t', profile_id='p', profile_name='ann', model='m'), error=error)
    planned_s = []
    for _ in pauses_s:
        book._plan_try(pause=pause, error=error)
        planned_s.append(round(pause.left_s))
    assert planned_s == pauses_s


async def test_busy_profile_is_waited_for(stand: Stand):
    """В профиле работает другая задача: новая встаёт за ней и начинается, когда та кончилась."""
    stand.fail = lambda key, text: NO_MONEY if key == 'k1' else None
    [first] = await stand.start(['p1'])
    await stand.wait_for_pause(count=1)
    seconds = await stand.start(['p1', 'p2'], source_id='s2')
    await stand.finish(seconds[1:])
    assert seconds[0].status is RunStatus.WAITING
    assert stand.service.find_blocking_run(seconds[0]) is first
    await stand.service.stop(first)
    assert await stand.finish(seconds) == [GOOD] * 2


async def ask_about_new_ip(stand: Stand) -> AiRun:
    """Прогон, который спросил о новом IP."""
    stand.stop_pages('p1')
    [run] = await stand.start(['p1'])
    await wait_until(lambda: run.status is RunStatus.ASKING, 'вопроса нет')
    assert run.entries[-1].text == (
        'The IP of ann 1 has changed: 203.0.113.7 (DE) → 192.0.2.8 (DE). Its pages are stopped. '
        'WebRTC still shows the old IP 203.0.113.7. Go on with the new one?'
    )
    assert run.entries[-1].answers == EXIT_ANSWERS
    assert not stand.questions

    return run


async def test_new_ip_needs_word_of_person(stand: Stand):
    """IP сменился посреди работы: прогон спрашивает сам, непонятный ответ не согласие, после «Yes» в итоге новый адрес."""
    run = await ask_about_new_ip(stand)
    stand.service.say(run=run, text='What is it?', source_id='s1', model='m')
    await wait_until(lambda: [entry.kind for entry in run.entries].count(EntryKind.QUESTION) == 2, 'второго вопроса нет')
    stand.service.say(run=run, text=EXIT_ANSWERS[0], source_id='s1', model='m')
    assert await stand.finish([run]) == [GOOD]
    assert (run.exit_ip, run.exit_place) == ('192.0.2.8', 'DE Munich')


async def test_refused_ip_ends_run(stand: Stand):
    """«No»: прогон кончается понятными словами, успехом его никто не назовёт, модель больше не спрашивают."""
    run = await ask_about_new_ip(stand)
    stand.service.say(run=run, text='No', source_id='s1', model='m')
    [(status, verdict)] = await stand.finish([run])
    assert (status, verdict) == (RunStatus.STOPPED, None)
    assert (run.verdict_reason, stand.questions) == ('The IP of ann 1 has changed', [])


async def test_ip_taken_in_row_of_profile(stand: Stand):
    """Новый IP приняли кнопкой в строке профиля: вопрос в прогоне снимается сам, раньше этого нет."""
    run = await ask_about_new_ip(stand)
    stand.tell_news('p1')
    await asyncio.sleep(0.01)
    assert (run.status, len(run.entries)) == (RunStatus.ASKING, 2)
    await stand.load_pages('p1')
    assert await stand.finish([run]) == [GOOD]
    assert run.entries[2].text == 'The pages load again'


@pytest.mark.parametrize(('is_opened_by_person', 'stops_pages_on_new_ip', 'is_guarded'), [
    (False, True, True),
    (False, False, False),
    # Своё окно человек открыл из списка профилей, там остановку включает оно само.
    (True, True, False),
])
async def test_own_browser_stops_on_new_ip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    is_opened_by_person: bool,
    stops_pages_on_new_ip: bool,
    is_guarded: bool,
):
    """Настройка останавливает и страницы браузера, который прогон открыл сам."""
    service = Stand(tmp_path / 'data').service
    store = service.manager.store
    store.save_settings(store.settings.model_copy(update={'stops_pages_on_new_ip': stops_pages_on_new_ip}))
    session = SimpleNamespace(
        profile=store.get_profile('p1'),
        plan=SimpleNamespace(display_language='de-CH', languages=['de-DE']),
        context=None,
        run_id=None,
    )
    guard_pages, attach_humanize = Mock(), Mock()
    monkeypatch.setattr('antidetect.ai.service.attach_humanize', attach_humanize)
    monkeypatch.setattr(service.manager, 'get_session', lambda profile_id: session if is_opened_by_person else None)
    monkeypatch.setattr(service.manager, 'start', AsyncMock(return_value=session))
    monkeypatch.setattr(service.manager.sticky, 'guard_pages', guard_pages)
    await service._open_browser(AiRun(task_id='t', profile_id='p1', profile_name='ann', model='m'), known_geo=None, allow_own_ip=False)
    assert guard_pages.called is is_guarded
    assert attach_humanize.call_args.kwargs['languages'] == ['de-CH', 'de-DE']
    assert attach_humanize.call_args.kwargs['seed'] == store.get_profile('p1').seed


def give_known_exit(stand: Stand, monkeypatch: pytest.MonkeyPatch, proxy_id: str | None):
    """Профиль, который сайты знают по адресу в Берлине."""
    store = stand.service.manager.store
    known_exit = StickyExit(login_id='ann', geo=make_geo(ip='203.0.113.7', city='Berlin'))
    store.save_profile(Profile(profile_id='p1', name='ann 1', proxy_id=proxy_id, sticky_exit=known_exit))
    monkeypatch.setattr(store, 'has_browser_data', lambda profile: True)


async def wait_for_question(run: AiRun, count: int):
    """Ждёт, пока прогон спросит столько раз."""
    await wait_until(lambda: [entry.kind for entry in run.entries].count(EntryKind.QUESTION) == count, 'вопроса нет')


async def test_other_country_needs_word_of_person(stand: Stand, monkeypatch: pytest.MonkeyPatch):
    """Прокси вышел в другой стране: до «Yes» браузер не открыт, а третья страна это новый вопрос."""
    give_known_exit(stand, monkeypatch=monkeypatch, proxy_id='home')
    stand.exit_geo = make_geo(ip='198.51.100.9', city='Warsaw').model_copy(update={'country_code': 'PL'})
    [run] = await stand.start(['p1'])
    await wait_for_question(run, count=1)
    assert run.entries[-1].text == (
        'The IP of ann 1 is in another country now: 203.0.113.7 (DE) → 198.51.100.9 (PL). '
        'No site has seen it yet. Start with the new one?'
    )
    assert (run.status, run.entries[-1].answers, run.is_opening) == (RunStatus.ASKING, START_ANSWERS, False)
    stand.service.say(run=run, text='Why?', source_id='s1', model='m')
    await wait_for_question(run, count=2)
    stand.exit_geo = make_geo(ip='192.0.2.8', city='Rome').model_copy(update={'country_code': 'IT'})
    stand.service.say(run=run, text=START_ANSWERS[0], source_id='s1', model='m')
    await wait_for_question(run, count=3)
    assert '198.51.100.9 (PL) → 192.0.2.8 (IT)' in run.entries[-1].text
    assert not stand.opened_ids
    stand.service.say(run=run, text=START_ANSWERS[0], source_id='s1', model='m')
    assert await stand.finish([run]) == [GOOD]
    assert stand.opened_ids == ['p1']


@pytest.mark.parametrize('is_stopped', [False, True])
async def test_refused_country_opens_nothing(stand: Stand, monkeypatch: pytest.MonkeyPatch, is_stopped: bool):
    """«No» и Stop на этом вопросе: браузера не было, это не неудача, а профиль свободен для другого прогона."""
    give_known_exit(stand, monkeypatch=monkeypatch, proxy_id='home')
    stand.exit_geo = make_geo(ip='198.51.100.9', city='Warsaw').model_copy(update={'country_code': 'PL'})
    [run] = await stand.start(['p1'])
    await wait_for_question(run, count=1)
    if is_stopped:
        await stand.service.stop(run)
    else:
        stand.service.say(run=run, text='No', source_id='s1', model='m')
        assert await stand.finish([run]) == [(RunStatus.STOPPED, None)]
        assert run.verdict_reason == 'ann 1 was not started with another IP'
    assert (run.status, stand.opened_ids, stand.questions) == (RunStatus.STOPPED, [], [])
    stand.exit_geo = make_geo(ip='203.0.113.7', city='Berlin')
    assert await stand.finish(await stand.start(['p1'])) == [GOOD]


@pytest.mark.parametrize('is_slow', [False, True])
async def test_second_click_agrees_to_nothing(stand: Stand, monkeypatch: pytest.MonkeyPatch, is_slow: bool):
    """Двойной щелчок по «Yes»: на следующую страну человек ещё не соглашался. Быстрый второй щелчок приходит раньше, чем прогон взял ответ."""
    give_known_exit(stand, monkeypatch=monkeypatch, proxy_id='home')
    stand.exit_geo = make_geo(ip='198.51.100.9', city='Warsaw').model_copy(update={'country_code': 'PL'})
    [run] = await stand.start(['p1'])
    await wait_for_question(run, count=1)
    click = partial(stand.service.answer, run=run, question=run.entries[-1], text=START_ANSWERS[0])
    stand.exit_geo = make_geo(ip='192.0.2.8', city='Rome').model_copy(update={'country_code': 'IT'})
    click()
    if is_slow:
        await wait_for_question(run, count=2)
    click()
    await wait_for_question(run, count=2)
    await asyncio.sleep(0.01)
    assert (run.status, stand.opened_ids) == (RunStatus.ASKING, [])
    await stand.service.stop(run)


async def test_second_no_starts_nothing(stand: Stand, monkeypatch: pytest.MonkeyPatch):
    """Двойной щелчок по «No»: прогон уже остановлен, второй щелчок его не продолжает."""
    give_known_exit(stand, monkeypatch=monkeypatch, proxy_id='home')
    stand.exit_geo = make_geo(ip='198.51.100.9', city='Warsaw').model_copy(update={'country_code': 'PL'})
    [run] = await stand.start(['p1'])
    await wait_for_question(run, count=1)
    click = partial(stand.service.answer, run=run, question=run.entries[-1], text='No')
    click()
    await stand.finish([run])
    click()
    assert (run.status, stand.service.is_busy(run)) == (RunStatus.STOPPED, False)


@pytest.mark.parametrize(('is_open', 'question_count'), [(False, 1), (True, 0)])
async def test_lost_proxy_needs_word_of_person(
    stand: Stand,
    monkeypatch: pytest.MonkeyPatch,
    is_open: bool,
    question_count: int,
):
    """У профиля сняли прокси: сайты увидели бы свой адрес человека. В окне, которое он открыл сам, вопроса нет."""
    give_known_exit(stand, monkeypatch=monkeypatch, proxy_id=None)
    session = SimpleNamespace(run_id=None)
    monkeypatch.setattr(stand.service.manager, 'get_session', lambda profile_id: session if is_open else None)
    [run] = await stand.start(['p1'])
    if question_count:
        await wait_for_question(run, count=1)
        assert run.entries[-1].text == (
            'ann 1 has no proxy now: sites would see your own IP, at the last start it was 203.0.113.7 (DE). '
            'Start with your own?'
        )
        assert not stand.opened_ids
        stand.service.say(run=run, text='Yes', source_id='s1', model='m')
    assert await stand.finish([run]) == [GOOD]
    assert [entry.kind for entry in run.entries].count(EntryKind.QUESTION) == question_count


async def test_old_proxy_without_place(stand: Stand, monkeypatch: pytest.MonkeyPatch):
    """Профиль пришёл из другой программы без своего прокси: место неизвестно, вопрос тот же, по часам он пропущен."""
    give_known_exit(stand, monkeypatch=monkeypatch, proxy_id=None)
    guard = stand.service.manager.own_ip
    monkeypatch.setattr(guard, 'find_known_geo', lambda profile: None)
    monkeypatch.setattr(guard, 'has_lost_proxy', lambda profile: True)
    task = AiTask(profile_ids=['p1'], prompt='Log in', source_id='s1', model='m')
    [planned] = await stand.service.start(task=task, is_planned=True)
    await stand.finish([planned])
    assert planned.verdict_reason.startswith('ann 1 has no proxy now, and it had one before. A start by the clock')
    [run] = await stand.start(['p1'])
    await wait_for_question(run, count=1)
    assert run.entries[-1].text == (
        'ann 1 has no proxy now, and it had one before: sites would see your own IP. Start with your own?'
    )
    await stand.service.stop(run)
    assert not stand.opened_ids


async def test_planned_start_skips_lost_proxy(stand: Stand, monkeypatch: pytest.MonkeyPatch):
    """Запуск по часам никого не спрашивает: профиль без прокси пропущен с причиной, соседний работает. Продолжит человек: вопрос есть."""
    give_known_exit(stand, monkeypatch=monkeypatch, proxy_id=None)
    task = AiTask(profile_ids=['p1', 'p2'], prompt='Log in', source_id='s1', model='m')
    runs = await stand.service.start(task=task, is_planned=True)
    assert await stand.finish(runs) == [(RunStatus.FAILED, Verdict.FAILED), GOOD]
    assert runs[0].verdict_reason == (
        'ann 1 has no proxy now, at the last start it was 203.0.113.7 (DE). A start by the clock does not show '
        'sites your own IP: give it a proxy or start the task yourself.'
    )
    assert stand.opened_ids == ['p2']
    stand.service.say(run=runs[0], text='Go on', source_id='s1', model='m')
    await wait_for_question(runs[0], count=1)
    await stand.service.stop(runs[0])


async def test_forbidden_own_ip_asks_nothing(stand: Stand, monkeypatch: pytest.MonkeyPatch):
    """Настройки не пускают профиль со своим IP: спрашивать нечего, прогон говорит причину."""
    give_known_exit(stand, monkeypatch=monkeypatch, proxy_id=None)
    stand.service.manager.store.update_settings({'never_own_ip': True})
    [run] = await stand.start(['p1'])
    [ending] = await stand.finish([run])
    assert (ending[0], stand.opened_ids) == (RunStatus.FAILED, [])
    assert run.verdict_reason.startswith('ann 1 has no proxy, and Settings never open a profile with your own IP')


async def test_waiting_run_keeps_its_task(stand: Stand):
    """Пока прогоны ждали, задачу переделали под другой сайт: почта у них из того списка, с которым их запустили."""
    stand.service.lists.save('shop', ['ann@shop.example', 'bob@shop.example'])
    stand.service.lists.save('bank', ['ann@bank.example', 'bob@bank.example'])
    stand.fail = lambda key, text: NO_MONEY
    runs = await stand.start(
        profile_ids=['p1', 'p2'],
        parallel=1,
        prompt='Log in with {email}',
        source_by_name={'email': ValueSource(kind=ValueKind.LIST, list_name='shop')},
    )
    await stand.wait_for_pause(count=2)
    task = stand.service.task_by_id[runs[0].task_id].model_copy(deep=True)
    task.source_by_name['email'].list_name = 'bank'
    stand.service.save_form(task)
    stand.fail = lambda key, text: None
    stand.service.retry_source('s1')
    assert await stand.finish(runs) == [GOOD, GOOD]
    assert [run.text_by_name for run in runs] == [{'email': 'ann@shop.example'}, {'email': 'bob@shop.example'}]


async def test_last_file_of_run_is_awaited(stand: Stand):
    """Файл пошёл на последнем шаге: прогон дожидается его раньше, чем закроет браузер, и больше тот не слушает."""
    def send_file(key: str, text: str):
        if text == 'work':
            guid = stand.browser.begin('report.pdf')
            asyncio.get_running_loop().call_later(0.03, stand.browser.finish, guid)

    stand.fail = send_file
    [run] = await stand.start(['p1'])
    assert await stand.finish([run]) == [GOOD]
    assert run.files == ['report.pdf']
    assert (stand.service.get_files_folder(run) / 'report.pdf').is_file()
    assert not stand.downloads.listeners
