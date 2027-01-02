"""Страница одного прогона: кто ведёт, какие кнопки есть, что нашлось и шаги от последнего."""
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from nicegui import ui
from nicegui.testing import User, UserInteraction, user_simulation

from antidetect.ai.catalog import ModelCatalog
from antidetect.ai.constants import (
    DRIVEN_ANSWERS,
    DRIVEN_LOG_TEXT,
    DRIVEN_TEXT,
    LEFT_TYPED_TEXT,
)
from antidetect.ai.structures import (
    AiRun,
    AiTask,
    EntryKind,
    MadeUpValue,
    RunEntry,
    RunStatus,
    ValueSource,
    Verdict,
)
from antidetect.gui.constants import SECRET_DOTS
from antidetect.gui.formatter import Formatter
from antidetect.gui.run_words import RunWords
from antidetect.gui.state import GuiState
from antidetect.gui.step_words import StepWords
from antidetect.gui.structures import ScreenMode
from antidetect.gui.tasks import TasksPage
from antidetect.manager import ProfileManager
from antidetect.structures import AiSource, Profile
from tests.test_gui_page_screens import Driver, Drivers, Tab


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> GuiState:
    """Приложение с нейросетью, профилем и задачей, у которой есть пароль."""
    monkeypatch.setattr(ModelCatalog, 'fetch', AsyncMock(return_value=[]))
    state = GuiState(ProfileManager(tmp_path / 'data'))
    state.manager.store.save_profile(Profile(profile_id='ann', name='ann'))
    state.ai.save_source(AiSource(source_id='s1', name='Venice', url='https://ai.example/v1', key='k', model='cheap'))
    state.ai.save_task(AiTask(
        task_id='t1',
        prompt='Log in with {email} and {password}, tell the order number',
        profile_ids=['ann'],
        source_id='s1',
        model='cheap',
    ))

    return state


def save_run(state: GuiState, run_id: str = 'r1', **changes) -> AiRun:
    """Прогон с двумя шагами, у каждого свой снимок."""
    fields = {
        'run_id': run_id,
        'task_id': 't1',
        'batch_id': 'b1',
        'profile_id': 'ann',
        'profile_name': 'ann',
        'row_id': run_id,
        'source_id': 's1',
        'model': 'cheap',
        'status': RunStatus.RUNNING,
        'cost_usd': 0.01,
        'duration_s': 72.4,
        'source_by_name': {'email': ValueSource(), 'password': ValueSource()},
        'text_by_name': {'email': 'ann@mail.example', 'password': 'Secret-1'},
        'entries': [
            RunEntry(kind=EntryKind.PERSON, text=state.ai.task_by_id['t1'].prompt),
            RunEntry(
                kind=EntryKind.STEP,
                text='open https://shop.example/login',
                outcome='ok',
                seen='An empty tab',
                picture='001.jpg',
                page_url='about:blank',
                at_s=2.0,
            ),
            RunEntry(
                kind=EntryKind.STEP,
                text='click button "Log in"',
                outcome='ok',
                seen='A login form',
                picture='002.jpg',
                page_url='https://shop.example/login',
                at_s=8.0,
            ),
        ],
    }
    run = AiRun(**(fields | changes))
    state.ai._save_run(run)

    return run


def start(state: GuiState, run: AiRun) -> Drivers:
    """ИИ прогона работает в открытом браузере."""
    drivers = Drivers(Tab())
    drivers.agent = SimpleNamespace(run=run, worked_s=72.4)
    drivers.agent_by_run_id = state.ai.agent_by_run_id
    state.ai.agent_by_run_id[run.run_id] = drivers.agent
    state.ai.drivers = drivers

    return drivers


@asynccontextmanager
async def open_run(state: GuiState, run: AiRun) -> AsyncIterator[tuple[User, TasksPage]]:
    """Открытая страница прогона."""
    page = TasksPage(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.open_task('t1', run_id=run.run_id)
            yield user, page


def list_buttons(page: TasksPage) -> list[str]:
    """Кнопки со словами в шапке прогона."""
    return [
        button.text
        for button in page.run_page.button_box.default_slot.children
        if isinstance(button, ui.button) and button.text
    ]


def list_menu(page: TasksPage) -> list[str]:
    """Что есть в меню «⋮»."""
    return [
        element.text
        for element in page.run_page.button_box.descendants()
        if isinstance(element, ui.item_section) and element.text
    ]


def list_steps(page: TasksPage) -> list[list[str]]:
    """Видимые строки шагов сверху вниз, слова каждой."""
    return [
        [part.text for part in row.default_slot.children if isinstance(part, ui.label)]
        for row in page.run_page.steps.box.default_slot.children
        if row.visible
    ]


def refresh(page: TasksPage):
    """Прогон изменился."""
    page.service.version += 1
    page._refresh()


async def test_page_is_taken_and_given_back(state: GuiState):
    """За рулём в шапке одна кнопка, «Stop the run» ушёл в меню. Записка уходит к ИИ вместе с браузером."""
    run = save_run(state)
    drivers = start(state, run)
    async with open_run(state, run) as (user, page):
        assert (page.run_page.state_label.text, list_buttons(page)) == ('Working, 1:12', ['Stop', 'Take control'])
        assert 'Stop the run' not in list_menu(page)
        run.is_page_taken = True
        await page.run_page.screen.take()
        assert page.run_page.state_label.text == 'You drive, the AI waits'
        assert list_buttons(page) == ['Give back to the AI']
        assert list_menu(page)[0] == 'Stop the run'
        await user.should_see('While you drive, the AI sees nothing')
        await user.should_see('The time stands still and the model is not asked')
        user.find(kind=ui.textarea).type('I have signed in')
        run.is_page_taken = False
        await page.run_page.screen.give_back()
        assert (drivers.given, state.draft_by_run.get(run.run_id)) == (['I have signed in'], None)
        refresh(page)
        assert list_buttons(page) == ['Stop', 'Take control']


async def test_run_says_that_typing_ends(state: GuiState):
    """Рука ещё допечатывает за человеком: в шапке это сказано, кнопки нет, остановить можно из меню, поле записки не мигает."""
    run = save_run(state, is_page_taken=True)
    drivers = start(state, run)
    async with open_run(state, run) as (_, page):
        await page.run_page.screen.take()
        note = page.run_page.talk_box.default_slot.children[0]
        drivers.driver.had_typing = drivers.driver.is_ending = True
        refresh(page)
        assert page.run_page.state_label.text == 'Finishing your typing…'
        assert (list_buttons(page), list_menu(page)[0]) == ([], 'Stop the run')
        assert page.run_page.talk_box.default_slot.children[0] is note


async def test_returned_run_looks_at_page(state: GuiState):
    """Сразу после «Give back» плитка и строка пачки говорят о прогоне, а не о человеке за рулём и не об очереди задачи."""
    run = save_run(state)
    words = RunWords(state.ai)
    driven = RunEntry(kind=EntryKind.QUESTION, text=DRIVEN_TEXT, answers=DRIVEN_ANSWERS, at_s=8.0)
    run.entries.append(driven)
    start(state, run)
    assert words.generate_text(run) == 'Looks at the page'
    run.status = RunStatus.WAITING
    assert words.generate_text(run) == 'Waits for its turn'
    run.status = RunStatus.RUNNING
    run.entries.append(RunEntry(kind=EntryKind.PERSON, text=DRIVEN_ANSWERS[0], at_s=8.0))
    assert words.generate_text(run) == 'Looks at the page'
    run.entries.append(RunEntry(kind=EntryKind.NOTE, text=DRIVEN_LOG_TEXT, at_s=8.0))
    assert words.generate_text(run) == 'Looks at the page'
    run.entries.append(RunEntry(kind=EntryKind.STEP, text='click button "Buy"', seen='A cart', at_s=9.0))
    assert words.generate_text(run) == 'A cart'


async def test_left_page_offers_to_give_it_back(state: GuiState):
    """Человек ушёл со страницы, не вернув браузер: видно, что ИИ ждёт, главная кнопка одна."""
    run = save_run(state, is_page_taken=True, status=RunStatus.ASKING)
    run.entries.append(RunEntry(kind=EntryKind.QUESTION, text=DRIVEN_TEXT, answers=DRIVEN_ANSWERS, at_s=8.0))
    drivers = start(state, run)
    drivers.is_left = True
    async with open_run(state, run) as (user, page):
        assert page.run_page.state_label.text == 'You took control'
        assert list_buttons(page) == ['Take control', 'Give back to the AI']
        await user.should_see('The AI waits until you give the browser back.')
        await user.should_not_see('While you drive, the AI sees nothing')
        await user.should_not_see('Yes, go on')


async def test_other_window_drives(state: GuiState):
    """За рулём другое окно приложения: отсюда прогон можно только остановить."""
    run = save_run(state, is_page_taken=True)
    drivers = start(state, run)
    drivers.driver = Driver(holder='another tab')
    async with open_run(state, run) as (_, page):
        assert page.run_page.screen.mode is ScreenMode.HELD
        assert page.run_page.state_label.text == 'Another window drives, the AI waits'
        assert list_buttons(page) == ['Stop']
        assert not page.run_page.talk_box.visible


async def test_question_stays_while_person_drives(state: GuiState):
    """Вопрос ИИ, заданный до «Take control», остаётся на виду над запиской."""
    run = save_run(state, status=RunStatus.ASKING)
    run.entries.append(RunEntry(kind=EntryKind.QUESTION, text='Which size?', at_s=8.0))
    start(state, run)
    async with open_run(state, run) as (user, page):
        assert page.run_page.state_label.text == 'Needs you, 1:12'
        await user.should_see(kind=ui.button, content='Send')
        run.is_page_taken = True
        await page.run_page.screen.take()
        await user.should_see('Which size?')
        await user.should_see('What should it know?')
        await user.should_not_see(kind=ui.button, content='Send')


@pytest.mark.parametrize('box_name', ['reason_box', 'talk_box'])
@pytest.mark.parametrize(('draft', 'said'), [('Buy it now', 'Buy it now'), ('', 'Go on')])
async def test_go_on_takes_words_of_field(state: GuiState, box_name: str, draft: str, said: str):
    """У остановленного прогона две кнопки «Go on»: обе отправляют слова из поля, а не теряют их."""
    run = save_run(state, status=RunStatus.STOPPED)
    texts: list[str] = []
    state.ai.say = lambda run, text, source_id, model: texts.append(text)
    state.draft_by_run[run.run_id] = draft
    async with open_run(state, run) as (user, page):
        box = getattr(page.run_page, box_name)
        [button] = [element for element in box.descendants() if isinstance(element, ui.button) and element.text == 'Go on']
        UserInteraction(user=user, elements={button}, target=None).click()
    assert (texts, state.draft_by_run.get(run.run_id)) == ([said], None)


async def test_taking_page_shows_at_once(state: GuiState):
    """ИИ ещё заканчивает шаг: это сказано сразу, нажать больше нечего."""
    run = save_run(state)
    start(state, run)
    async with open_run(state, run) as (_, page):
        page.run_page.screen.is_taking = True
        refresh(page)
        assert page.run_page.state_label.text == 'The AI ends its step…'
        assert list_buttons(page) == []


async def test_steps_go_from_last_one(state: GuiState):
    """Сверху последний шаг словами человека, щелчок ставит его снимок на место живой картинки, второй её возвращает."""
    run = save_run(state)
    start(state, run)
    async with open_run(state, run) as (_, page):
        run_page = page.run_page
        assert list_steps(page) == [
            ['', 'Looks at the page'],
            ['0:08', 'Clicked “Log in”', 'A login form'],
            ['0:02', 'Opened shop.example/login', 'An empty tab'],
        ]
        run_page.steps._press(2)
        step = run_page.screen.step
        assert (step.picture_url, step.address, step.time_text) == ('/run-pictures/r1/002.jpg', 'shop.example/login', '0:08')
        assert run_page.screen.mode is ScreenMode.STEP
        run_page.steps._move(-1)
        assert run_page.screen.step.picture_url == '/run-pictures/r1/001.jpg'
        run_page.steps._press(1)
        assert run_page.screen.mode is ScreenMode.LIVE


async def test_steps_say_how_long_person_drove(state: GuiState):
    """Часы прогона за рулём стоят, поэтому время человека стоит отдельной строкой."""
    run = save_run(state)
    run.entries += [
        RunEntry(kind=EntryKind.QUESTION, text=DRIVEN_TEXT, outcome=LEFT_TYPED_TEXT, answers=DRIVEN_ANSWERS, at_s=8.0),
        RunEntry(kind=EntryKind.PERSON, text='I searched for it myself', at_s=8.0, driven_s=15.3),
        RunEntry(kind=EntryKind.NOTE, text=DRIVEN_LOG_TEXT, at_s=9.0, driven_s=4.0),
        RunEntry(kind=EntryKind.QUESTION, text=DRIVEN_TEXT, answers=DRIVEN_ANSWERS, at_s=10.0),
        RunEntry(kind=EntryKind.PERSON, text=DRIVEN_ANSWERS[0], at_s=10.0, driven_s=61.0),
        RunEntry(kind=EntryKind.QUESTION, text='The shop wants a login', at_s=12.0),
        RunEntry(kind=EntryKind.PERSON, text=DRIVEN_ANSWERS[0], at_s=12.0, driven_s=9.0),
    ]
    start(state, run)
    async with open_run(state, run) as (_, page):
        assert list_steps(page)[1:8] == [
            ['0:12', 'You gave the browser back', 'You drove for 0:09'],
            ['0:12', 'The shop wants a login'],
            ['0:10', 'You gave the browser back', 'You drove for 1:01'],
            ['0:10', 'You took control'],
            ['0:09', DRIVEN_LOG_TEXT, 'You drove for 0:04'],
            ['0:08', 'You: I searched for it myself', 'You drove for 0:15'],
            ['0:08', 'You took control', LEFT_TYPED_TEXT],
        ]


async def test_steps_of_old_run_stand_in_order(state: GuiState):
    """Прогон начат до 7.0 и продолжен: у старых строк есть только время суток, у одной новой его нет совсем, часы назад не идут."""
    run = save_run(state)
    begun_at = run.entries[0].created_at
    for minutes, entry in enumerate(run.entries):
        entry.at_s, entry.created_at = None, begun_at + timedelta(minutes=minutes)
    run.entries += [
        RunEntry(kind=EntryKind.NOTE, text='Stopped', at_s=72.4, created_at=begun_at + timedelta(hours=5)),
        RunEntry(kind=EntryKind.NOTE, text='The tab has crashed', created_at=begun_at + timedelta(hours=6)),
    ]
    start(state, run)
    async with open_run(state, run) as (_, page):
        assert [line[0] for line in list_steps(page)[1:]] == ['1:12', '1:12', '1:12', '1:00']


async def test_ended_run_has_its_results(state: GuiState):
    """Под страницей значения задачи и найденное, пароль точками, остальное в подробностях."""
    run = save_run(
        state,
        status=RunStatus.DONE,
        verdict=Verdict.SUCCESS,
        verdict_reason='The order is there',
        result_by_name={'order number': 'A-101'},
        files=['receipt.pdf'],
        made_up_values=[MadeUpValue(field_name='City', text='Berlin'), MadeUpValue(field_name='Street', text='Main St')],
    )
    async with open_run(state, run) as (user, page):
        assert page.run_page.state_label.text == 'Success in 1:12'
        assert list_buttons(page) == ['Try again']
        assert page.run_page._list_found() == [
            ('email', 'ann@mail.example'),
            ('password', SECRET_DOTS),
            ('order number', 'A-101'),
        ]
        assert list_steps(page)[0] == ['', 'Checked its work', 'The order is there']
        assert not page.run_page.reason_box.visible
        for text in ('2 steps', '1 file', '2 fields filled in by the AI itself', 'Tell the AI what to do next'):
            await user.should_see(text)
        with user:
            page.run_page._show_details()
        await user.should_see('Berlin')


@pytest.mark.parametrize(('status', 'verdict', 'reason', 'buttons', 'answers'), [
    (RunStatus.DONE, Verdict.FAILED, 'The site is closed', ['Edit task'], ['Try again']),
    (RunStatus.DONE, Verdict.UNCLEAR, 'The AI is not sure: The site is closed', ['Try again'], ['It is right', 'It failed']),
    (RunStatus.STOPPED, Verdict.UNCLEAR, 'The site is closed', ['Edit task'], ['Go on']),
])
async def test_unsuccessful_run_says_what_to_do(
    state: GuiState,
    status: RunStatus,
    verdict: Verdict,
    reason: str,
    buttons: list[str],
    answers: list[str],
):
    """Причина словами и выход рядом с ней: повторить, решить самому или продолжить прерванное."""
    run = save_run(state, status=status, verdict=verdict, verdict_reason='The site is closed', is_reason_by_ai=True)
    async with open_run(state, run) as (user, page):
        await user.should_see(reason)
        assert list_buttons(page) == buttons
        shown = [element.text for element in page.run_page.reason_box.descendants() if isinstance(element, ui.button)]
        assert [text for text in shown if text in answers] == answers


async def test_reason_of_program_is_not_from_ai(state: GuiState):
    """Приложение закрыли посреди прогона: ИИ тут ни при чём, его сомнений не показывают."""
    run = save_run(state, status=RunStatus.DONE, verdict=Verdict.UNCLEAR, verdict_reason='The app was closed before the run ended')
    async with open_run(state, run) as (user, _page):
        await user.should_see('The app was closed before the run ended')
        await user.should_not_see('The AI is not sure')


async def test_long_find_opens_under_mouse(state: GuiState):
    """Найденное целиком лежит в карточке под мышью, с «Copy», строки текста на месте."""
    text = 'https://market.example/listing/' + 'seiko-presage-' * 12 + '\nsecond line'
    run = save_run(state, status=RunStatus.DONE, verdict=Verdict.SUCCESS, result_by_name={'link': text})
    async with open_run(state, run) as (_user, page):
        [label] = [element for element in page.run_page.found_box.descendants() if getattr(element, 'text', '') == text]
        assert label.props['data-full'] == text
        assert {'cut', 'clamped'} <= set(label.classes)


@pytest.mark.parametrize(('status', 'verdict', 'has_screen'), [
    (RunStatus.WAITING, None, True),
    (RunStatus.STOPPED, None, False),
    (RunStatus.FAILED, Verdict.FAILED, False),
])
async def test_run_without_page_has_no_last_page(
    state: GuiState,
    status: RunStatus,
    verdict: Verdict | None,
    has_screen: bool,
):
    """Прогон ещё ждёт очереди: экран говорит, что страница появится. Кончился без неё: пустого экрана нет."""
    run = save_run(state, status=status, verdict=verdict, entries=[])
    async with open_run(state, run) as (user, page):
        screen = page.run_page.screen
        assert screen.box.visible is has_screen
        assert screen.soon_label.visible
        await user.should_not_see('The last page')


@pytest.mark.parametrize('name', ['It is right', 'It failed'])
async def test_person_decides_for_unsure_ai(state: GuiState, name: str):
    """ИИ не уверен: ответ человека становится исходом прогона."""
    run = save_run(state, status=RunStatus.DONE, verdict=Verdict.UNCLEAR, verdict_reason='No number is shown')
    async with open_run(state, run) as (user, page):
        user.find(kind=ui.button, content=name).click()
        assert run.verdict is (Verdict.SUCCESS if name == 'It is right' else Verdict.FAILED)
        refresh(page)
        await user.should_not_see('The AI is not sure')


async def test_neighbours_are_in_menu(state: GuiState):
    """Соседи по запуску под рукой, работающие ещё и карточками под страницей, ждущий человека первым."""
    runs = [save_run(state, run_id=f'r{index}', profile_name=f'Shop {index}') for index in range(1, 4)]
    for run in runs:
        start(state, run)
    runs[2].status = RunStatus.ASKING
    runs[2].entries.append(RunEntry(kind=EntryKind.QUESTION, text='Which size?'))
    async with open_run(state, runs[1]) as (_, page):
        assert list_menu(page)[:2] == ['Next run', 'Previous run']
        names = [label.text for label in page.run_page.others_box.descendants() if isinstance(label, ui.label)]
        assert names == ['Shop 3', 'Needs you', 'Shop 1', 'A login form']
        page._open_run('r1')
        assert list_menu(page)[0] == 'Next run'
        assert 'Previous run' not in list_menu(page)


@pytest.mark.parametrize(('text', 'words'), [
    ('click button "Log in"', 'Clicked “Log in”'),
    ('click link "Blue "lamp"" near: Shop', 'Clicked “Blue "lamp"”'),
    ('click 120, 80', 'Clicked on the page'),
    ('type blue lamp in textbox "Search" (Name)', 'Typed “blue lamp” into “Search”'),
    ('type 12 in 120, 80', 'Typed “12”'),
    ('open https://shop.example/cart', 'Opened shop.example/cart'),
    ('scroll down', 'Scrolled down'),
    ('tab 2', 'Went to another tab'),
    ('ask the site nicely', 'ask the site nicely'),
])
def test_step_reads_as_words(text: str, words: str):
    """Шаг ИИ словами человека, незнакомый остаётся как есть."""
    assert StepWords.describe(text) == words


@pytest.mark.parametrize(('seconds', 'text'), [(0.4, '0:00'), (72.4, '1:12'), (3725.0, '1:02:05')])
def test_clock_of_run(seconds: float, text: str):
    """Время прогона как на часах."""
    assert Formatter.clock(seconds) == text
