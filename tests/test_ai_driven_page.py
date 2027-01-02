"""Человек забирает страницу у ИИ-задачи и отдаёт её назад: что делает прогон в это время."""
import asyncio
from pathlib import Path

import pytest

from antidetect.ai.actions import ActionRunner
from antidetect.ai.constants import (
    DRIVEN_ANSWERS,
    DRIVEN_LOG_TEXT,
    DRIVEN_TEXT,
    LEFT_CUT_TEXT,
)
from antidetect.ai.mouse_watch import MouseWatch
from antidetect.ai.structures import (
    AgentAction,
    EntryKind,
    ModelReply,
    PageView,
    RunStatus,
)
from tests.conftest import wait_until
from tests.test_ai_agent import (
    DONE,
    HOME_VIEW,
    LOG_IN,
    LOGIN_VIEW,
    StubModel,
    done_actions,  # noqa: F401
    make_agent,
)


def make_driven_agent(tmp_path: Path, model: StubModel, views: list[PageView] | None = None):
    """Агент, у чьей вкладки есть мышь."""
    agent = make_agent(tmp_path, views=views or [LOGIN_VIEW, HOME_VIEW], model=model)
    agent.reader.mouse = MouseWatch(context=None)
    agent.page_poll_s = 0.005

    return agent


class SlowModel(StubModel):
    """Модель, которая отвечает, когда ей скажут."""

    def __init__(self, answers: list[dict | str]):
        super().__init__(answers)
        self.is_asked: asyncio.Event = asyncio.Event()
        self.can_answer: asyncio.Event = asyncio.Event()

    async def ask(self, *args, **kwargs) -> ModelReply:
        """Думает до разрешения."""
        self.is_asked.set()
        await self.can_answer.wait()

        return await super().ask(*args, **kwargs)


@pytest.fixture
def slow_actions(monkeypatch: pytest.MonkeyPatch) -> dict[str, asyncio.Event]:
    """Действия, которые длятся до разрешения: started, can_end, ended."""
    events = {name: asyncio.Event() for name in ('started', 'can_end', 'ended')}

    async def run(self: ActionRunner, action: AgentAction, view: PageView) -> str:
        events['started'].set()
        await events['can_end'].wait()
        events['ended'].set()

        return 'ok'

    monkeypatch.setattr(ActionRunner, 'run', run)

    return events


async def test_person_gets_page_while_model_thinks(tmp_path: Path, done_actions: list[AgentAction]):  # noqa: F811
    """Ответ модели о странице до человека не исполняется, после возврата модель видит её заново и слышит записку."""
    model = SlowModel([LOG_IN, DONE])
    agent = make_driven_agent(tmp_path, model=model)
    work = asyncio.create_task(agent.work())
    await asyncio.wait_for(model.is_asked.wait(), timeout=5.0)
    await asyncio.wait_for(agent.give_page(), timeout=5.0)
    model.can_answer.set()
    await wait_until(lambda: agent.run.status is RunStatus.ASKING, 'прогон не ждёт человека')
    assert (agent.run.entries[-1].text, agent.run.entries[-1].answers) == (DRIVEN_TEXT, DRIVEN_ANSWERS)
    assert not done_actions
    agent.driven_s = 15.0
    agent.take_page('I have logged in')
    await asyncio.wait_for(work, timeout=5.0)
    assert [entry.driven_s for entry in agent.run.entries if entry.text == 'I have logged in'] == [15.0]
    assert agent.driven_s == 0.0
    assert not done_actions
    assert 'The person: I have logged in' in model.questions[1]
    assert DRIVEN_LOG_TEXT in model.questions[1]
    assert agent.is_led
    assert agent.run.status is RunStatus.DONE


async def test_driven_run_asks_no_model(tmp_path: Path, done_actions: list[AgentAction]):  # noqa: F811
    """Пока человек за рулём, модель не спрашивают, страницу не читают, а часы прогона стоят."""
    model = StubModel([DONE])
    agent = make_driven_agent(tmp_path, model=model)
    await agent.give_page()
    work = asyncio.create_task(agent.work())
    await wait_until(lambda: agent.run.status is RunStatus.ASKING, 'прогон не ждёт человека')
    views = list(agent.reader.views)
    await asyncio.sleep(0.2)
    assert not model.questions
    assert agent.reader.views == views
    agent.take_page('')
    await asyncio.wait_for(work, timeout=5.0)
    assert agent.waited_s >= 0.2
    assert agent.run.status is RunStatus.DONE


async def test_script_answer_does_not_take_page_away(tmp_path: Path, done_actions: list[AgentAction]):  # noqa: F811
    """Ответ из скрипта, пока человек за рулём, страницу у него не забирает."""
    model = StubModel([DONE])
    agent = make_driven_agent(tmp_path, model=model)
    await agent.give_page()
    work = asyncio.create_task(agent.work())
    await wait_until(lambda: bool(agent.answer), 'вопроса нет')
    agent.answer.set_result('Go on')
    await asyncio.sleep(0.05)
    assert not model.questions
    agent.take_page('')
    await asyncio.wait_for(work, timeout=5.0)
    assert agent.run.status is RunStatus.DONE


@pytest.mark.parametrize(('action', 'is_cut'), [
    ({'do': 'type', 'on': 1, 'text': 'a long letter'}, True),
    ({'do': 'wait', 'text': '60'}, True),
    ({'do': 'click', 'on': 3}, False),
])
async def test_step_of_ai_when_person_takes_page(
    tmp_path: Path, slow_actions: dict[str, asyncio.Event], action: dict, is_cut: bool,
):
    """Набор и пауза обрываются сразу, щелчок доводится до конца: половина щелчка может отправить заказ."""
    model = StubModel([{'seen': 'A form', 'actions': [action, {'do': 'click', 'on': 3}]}, DONE])
    agent = make_driven_agent(tmp_path, model=model)
    work = asyncio.create_task(agent.work())
    await asyncio.wait_for(slow_actions['started'].wait(), timeout=5.0)
    wanted = asyncio.create_task(agent.give_page())
    await asyncio.sleep(0.1)
    assert wanted.done() is is_cut
    slow_actions['can_end'].set()
    await asyncio.wait_for(wanted, timeout=5.0)
    assert slow_actions['ended'].is_set() is not is_cut
    await wait_until(lambda: agent.run.status is RunStatus.ASKING, 'прогон не ждёт человека')
    steps = [entry for entry in agent.run.entries if entry.kind is EntryKind.STEP]
    assert len(steps) == 1
    agent.take_page('')
    await asyncio.wait_for(work, timeout=5.0)


async def test_rented_number_is_not_cut(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Пока шаг ждёт оплаченный номер, человек за рулём сразу, номер не теряется, а печать в его страницу не идёт."""
    is_rented = asyncio.Event()
    typed: list[str] = []

    async def run(self: ActionRunner, action: AgentAction, view: PageView) -> str:
        with self._leave_page():
            await is_rented.wait()
        typed.append(action.text)

        return 'ok'

    monkeypatch.setattr(ActionRunner, 'run', run)
    model = StubModel([{'seen': 'A form', 'actions': [{'do': 'type', 'on': 1, 'text': '{phone}'}]}, DONE])
    agent = make_driven_agent(tmp_path, model=model)
    work = asyncio.create_task(agent.work())
    await wait_until(lambda: agent.actions.is_page_idle, 'шаг не ждёт номер')
    await asyncio.wait_for(agent.give_page(), timeout=5.0)
    is_rented.set()
    await wait_until(lambda: agent.run.status is RunStatus.ASKING, 'прогон не ждёт человека')
    assert not typed
    agent.take_page('')
    await asyncio.wait_for(work, timeout=5.0)


@pytest.mark.parametrize(('answers', 'is_answered'), [((), True), (('Yes, go on', 'No'), False)])
async def test_question_open_while_person_drives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answers: tuple[str, ...], is_answered: bool,
):
    """«Решите капчу» возврат страницы закрывает, «да или нет» о деньгах ждёт своей кнопки."""
    async def run(self: ActionRunner, action: AgentAction, view: PageView) -> str:
        with self._leave_page():
            return await self.ask_person(action.text, answers)

    monkeypatch.setattr(ActionRunner, 'run', run)
    model = StubModel([{'seen': 'A captcha', 'actions': [{'do': 'ask', 'text': 'Solve it, please'}]}, DONE])
    agent = make_driven_agent(tmp_path, model=model)
    work = asyncio.create_task(agent.work())
    await wait_until(lambda: agent.run.status is RunStatus.ASKING, 'вопроса нет')
    await asyncio.wait_for(agent.give_page(), timeout=5.0)
    agent.take_page('Solved by hand')
    await asyncio.sleep(0.05)
    assert (agent.run.status is not RunStatus.ASKING) is is_answered
    if not is_answered:
        agent.answer.set_result('Yes, go on')
    await asyncio.wait_for(work, timeout=5.0)
    assert 'The person: Solved by hand' in model.questions[1]
    assert agent.run.status is RunStatus.DONE


async def test_way_of_person_is_not_on_screenshot(tmp_path: Path):
    """Дорога мыши человека не дорисовывается на снимок, который видела модель."""
    agent = make_driven_agent(tmp_path, model=StubModel([DONE]))
    agent.reader.mouse.move(x=10.0, y=10.0)
    agent.reader.mouse.trail.is_drawn = True
    await agent.give_page()
    agent.reader.mouse.move(x=300.0, y=200.0)
    agent.reader.mouse.press()
    agent.reader.mouse.release_timer.cancel()
    assert len(agent.reader.mouse.trail.points) == 1
    assert not agent.reader.mouse.trail.presses
    assert agent.reader.mouse.trail.is_drawn


async def test_found_waits_for_person(tmp_path: Path, done_actions: list[AgentAction]):  # noqa: F811
    """Ответ, который модель писала до «Take control», не пополняет результаты, пока человек за рулём: экран обещает, что ИИ ничего не видит."""
    view = HOME_VIEW._replace(text='Order A-101')
    model = SlowModel([{'seen': 'An order', 'found': {'order': 'A-101'}, 'actions': [{'do': 'scroll'}]}, DONE])
    agent = make_driven_agent(tmp_path, model=model, views=[view, HOME_VIEW])
    work = asyncio.create_task(agent.work())
    await asyncio.wait_for(model.is_asked.wait(), timeout=5.0)
    await asyncio.wait_for(agent.give_page(), timeout=5.0)
    model.can_answer.set()
    await wait_until(lambda: agent.run.status is RunStatus.ASKING, 'прогон не ждёт человека')
    assert not agent.run.result_by_name
    agent.take_page('')
    await asyncio.wait_for(work, timeout=5.0)
    assert agent.run.result_by_name['order'] == 'A-101'


@pytest.mark.parametrize('is_asked', [True, False])
async def test_steps_say_how_typing_ended(tmp_path: Path, done_actions: list[AgentAction], is_asked: bool):  # noqa: F811
    """Человек ушёл посреди набора: это стоит у строки «You took control» и до, и после вопроса прогона, модель об этом знает."""
    model = SlowModel([LOG_IN, DONE])
    agent = make_driven_agent(tmp_path, model=model)
    work = asyncio.create_task(agent.work())
    await asyncio.wait_for(model.is_asked.wait(), timeout=5.0)
    await asyncio.wait_for(agent.give_page(), timeout=5.0)
    if not is_asked:
        agent.note_driving(LEFT_CUT_TEXT)
    model.can_answer.set()
    await wait_until(lambda: agent.run.status is RunStatus.ASKING, 'прогон не ждёт человека')
    if is_asked:
        agent.note_driving(LEFT_CUT_TEXT)
        agent.note_driving('')
    assert (agent.run.entries[-1].text, agent.run.entries[-1].outcome) == (DRIVEN_TEXT, LEFT_CUT_TEXT)
    agent.take_page('')
    await asyncio.wait_for(work, timeout=5.0)
    assert f'{DRIVEN_LOG_TEXT} {LEFT_CUT_TEXT}' in model.questions[1]


@pytest.mark.parametrize('is_back_first', [True, False])
async def test_clock_stands_while_person_drives(
    tmp_path: Path, done_actions: list[AgentAction], is_back_first: bool,  # noqa: F811
):
    """Время прогона стоит с той секунды, как человек сел за руль, даже если модель ещё отвечает."""
    model = SlowModel([LOG_IN, DONE])
    agent = make_driven_agent(tmp_path, model=model)
    work = asyncio.create_task(agent.work())
    await asyncio.wait_for(model.is_asked.wait(), timeout=5.0)
    await asyncio.wait_for(agent.give_page(), timeout=5.0)
    await asyncio.sleep(0.2)
    if is_back_first:
        agent.take_page('')
        assert 0.2 <= agent.waited_s < 1.0
    model.can_answer.set()
    if not is_back_first:
        await wait_until(lambda: agent.run.status is RunStatus.ASKING, 'прогон не ждёт человека')
        agent.take_page('')
    await asyncio.wait_for(work, timeout=5.0)
    assert 0.2 <= agent.waited_s < 1.0
