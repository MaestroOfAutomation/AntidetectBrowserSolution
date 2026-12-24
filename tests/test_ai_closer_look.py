"""Действие «посмотреть ближе»: кусок снимка в полном размере и ответ модели о нём словами."""
import io
from pathlib import Path

import pytest
from PIL import Image, ImageChops

from antidetect.ai.agent import Agent
from antidetect.ai.mouse_watch import MouseWatch
from antidetect.ai.picture import PagePicture
from antidetect.ai.structures import (
    AgentAction,
    AiTask,
    EntryKind,
    PageElement,
    PageView,
    PhotoDetail,
    RunEntry,
)
from tests.test_ai_agent import (  # noqa: F401
    DONE,
    HOME_VIEW,
    LOG_IN,
    LOGIN_VIEW,
    StubModel,
    done_actions,
    make_agent,
)
from tests.test_ai_page import SnapshotPage, make_reader

LOOKS = ['blue frame', 'flat handlebar']
PHOTO = PageElement(1, 'e1', 'img', 'Photo of the bike', '', '', (), (), (32.0, 100.0, 680.0, 440.0))
BUTTON = PageElement(2, 'e2', 'button', 'Message seller', '', '', (), (), (746.0, 300.0, 120.0, 36.0))
AD_VIEW = PageView(url='https://ads.example/1', text='Blue bike', elements=[PHOTO, BUTTON])
BLUE = {'detail': 'blue frame', 'kinds': ['blue', 'red'], 'shown': 'blue tubes', 'kind': 'blue', 'fits': 'yes'}
FLAT = {'detail': 'flat handlebar', 'kinds': ['flat', 'drop'], 'shown': 'a straight bar', 'kind': 'flat', 'fits': 'yes'}
HIDDEN = {'detail': 'flat handlebar', 'kinds': ['flat', 'drop'], 'shown': 'out of sight', 'kind': None, 'fits': 'no'}
ALL_SHOWN = {'details': [BLUE, FLAT]}
WRITE = {'seen': 'The ad of the bike', 'actions': [{'do': 'click', 'on': 2}]}


def make_screen() -> Image.Image:
    """Окно 1280×633 при масштабе 1,5: красного больше справа, зелёного больше внизу, одинаковых мест нет."""
    down = Image.linear_gradient('L')
    size = (1920, 950)

    return Image.merge('RGB', (
        down.transpose(Image.Transpose.ROTATE_90).resize(size),
        down.resize(size),
        Image.new('L', size),
    ))


def make_picture(screen: Image.Image) -> PagePicture:
    """Снимок этого окна."""
    output = io.BytesIO()
    screen.save(output, 'PNG')

    return PagePicture(screenshot=output.getvalue(), pixel_ratio=1.5)


def make_photo_agent(
    tmp_path: Path,
    views: list[PageView],
    model: StubModel,
    looks: list[str],
    task: AiTask | None = None,
) -> Agent:
    """Агент, который видит снимки страниц и ищет вещь с этими приметами."""
    agent = make_agent(tmp_path, views=views, model=model, task=task)
    agent.looks = looks
    agent.reader.mouse = MouseWatch(None)
    read_page = agent.reader.read

    async def read() -> tuple[PageView, PagePicture]:
        view, _ = await read_page()
        agent.reader.mouse.start_trail()

        return view, make_picture(make_screen())

    agent.reader.read = read

    return agent


def look_at(x: float, y: float, text: str = 'the year on the label') -> dict:
    """Ход модели: посмотреть ближе на это место снимка."""
    return {'seen': 'Small photos below', 'actions': [{'do': 'look', 'x': x, 'y': y, 'text': text}]}


def list_outcomes(agent: Agent) -> list[str]:
    """Чем кончился каждый шаг прогона."""
    return [entry.outcome for entry in agent.run.entries if entry.outcome]


@pytest.mark.parametrize(('box', 'place', 'size'), [
    (PHOTO.box, (48, 150, 1068, 810), (1000, 647)),
    # Точка у края окна: вокруг неё видно четверть ширины окна.
    ((60.0, 300.0, 0.0, 0.0), (0, 210, 480, 690), (1000, 1000)),
    # Фото уходит за нижний край окна.
    ((600.0, 500.0, 680.0, 440.0), (900, 470, 1920, 950), (1000, 471)),
])
def test_closer_look_is_cut_from_screenshot(box: tuple, place: tuple, size: tuple[int, int]):
    """Кусок берётся из снимка в пикселях экрана и растянут до 1000 по большей стороне."""
    screen = make_screen()
    close_up = Image.open(io.BytesIO(make_picture(screen).generate_close_up(box)))
    assert close_up.size == size
    difference = ImageChops.difference(close_up, screen.crop(place).resize(size))
    assert max(high for _, high in difference.getextrema()) < 12


def test_secret_is_covered_in_closer_look():
    """Пароль закрашен и на крупном куске, а номера кнопок стоят только на снимке всей страницы."""
    screen = Image.new('RGB', (1920, 950), 'white')
    screen.paste('black', (30, 30, 300, 60))
    picture = make_picture(screen)
    icon = PageElement(7, 'e7', 'icon', '', '', '', (), (), (60.0, 90.0, 20.0, 20.0))
    make_reader(SnapshotPage())._mark_picture(
        picture=picture,
        elements=[icon],
        secret_boxes=[(20.0, 20.0, 180.0, 20.0)],
    )
    close_up = Image.open(io.BytesIO(picture.generate_close_up((20.0, 20.0, 180.0, 90.0))))
    # У чёрных букв и у розовых номеров зелёного нет совсем, у серой краски его половина, 128.
    assert picture.image.getextrema()[1][0] == 0
    assert close_up.getextrema()[1][0] > 100


@pytest.mark.parametrize(('elements', 'found'), [
    ([PHOTO, BUTTON], PHOTO),
    ([PHOTO._replace(number=None)], None),
    ([PHOTO._replace(role='link')], None),
    # Реклама стоит во фрейме.
    ([PHOTO._replace(is_framed=True)], None),
    # Фото в списке объявлений маленькие, от большого в окне видна полоска.
    ([PHOTO._replace(box=(32.0, 100.0, 300.0, 200.0))], None),
    ([PHOTO._replace(box=(32.0, 560.0, 680.0, 440.0))], None),
    ([PHOTO._replace(box=(0.0, 0.0, 400.0, 300.0)), PHOTO], PHOTO),
])
def test_big_photo_of_page(elements: list[PageElement], found: PageElement | None):
    """Приложение само смотрит только на большое фото: самое большое из видимых."""
    assert make_picture(make_screen()).find_photo(elements) == found


@pytest.mark.parametrize(('answer', 'mark'), [
    ({'kind': 'flat', 'fits': 'yes'}, 'yes'),
    ({'kind': 'drop', 'fits': 'no'}, 'no'),
    ({'kind': 'drop', 'fits': False}, 'no'),
    ({'kind': None, 'fits': 'no'}, 'not seen'),
    ({'kind': None, 'fits': 'not seen'}, 'not seen'),
    ({}, 'not seen'),
])
def test_hidden_detail_is_no_refusal(answer: dict, mark: str):
    """Модель пишет «no» и о детали, которой на фото нет: это не другой вид, её ещё надо найти."""
    assert PhotoDetail.model_validate(answer).mark == mark


async def test_photo_is_seen_before_decision(tmp_path: Path, done_actions: list[AgentAction]):  # noqa: F811
    """Вещь ищут по приметам: приложение само показывает модели фото крупно, и только потом она решает, писать ли."""
    model = StubModel([ALL_SHOWN, WRITE, DONE])
    agent = make_photo_agent(tmp_path, views=[AD_VIEW, HOME_VIEW], model=model, looks=LOOKS)
    await agent.work()
    assert [Image.open(io.BytesIO(picture)).size for picture in model.pictures] == [(1000, 647), (1000, 1000), (1000, 1000)]
    assert model.temperatures == [0.0, None, None]
    assert model.questions[0].endswith('THE DETAILS:\n- blue frame\n- flat handlebar')
    assert 'THE RIGHT ONE HAS ALL OF THIS, photos show it:\n- blue frame\n- flat handlebar\n' in model.questions[1]
    assert (
        'look closer at img "Photo of the bike" -> blue frame: yes, blue tubes; flat handlebar: yes, a straight bar. '
        'The photos of this page have shown every detail'
    ) in model.questions[1]
    [step] = [entry for entry in agent.run.entries if entry.close_up]
    assert (step.close_up, step.picture) == ('001-closer.jpg', None)
    assert (agent.run_folder / step.close_up).read_bytes() == model.pictures[0]
    assert [action.do for action in done_actions] == ['click']


@pytest.mark.parametrize(('looks', 'can_see', 'is_offered'), [
    ([], True, True),
    (LOOKS, False, False),
])
async def test_photo_without_marks_is_left_alone(tmp_path, done_actions, looks: list[str], can_see: bool, is_offered: bool):  # noqa: F811
    """Примет в задаче нет или модель не видит картинок: лишнего вопроса нет. Слепой модели действие не предлагают."""
    model = StubModel([WRITE, DONE])
    model.can_see = can_see
    agent = make_photo_agent(tmp_path, views=[AD_VIEW, HOME_VIEW], model=model, looks=looks)
    await agent.work()
    assert ('{"do": "look"' in model.prompts[0]) is is_offered
    assert '{look_action}' not in model.prompts[0]
    assert 'THE RIGHT ONE HAS ALL OF THIS' not in model.questions[0]
    assert not list(agent.run_folder.glob('*-closer.jpg'))


async def test_other_photos_show_missing_marks(tmp_path: Path, done_actions: list[AgentAction]):  # noqa: F811
    """Руля на большом фото не видно: модель смотрит на маленькое, а о том же фото второй раз не спрашивают."""
    again = {'seen': 'The same photo', 'actions': [{'do': 'look', 'on': 1}]}
    model = StubModel([{'details': [BLUE, HIDDEN]}, again, look_at(90, 465), {'details': [FLAT]}, WRITE, DONE])
    agent = make_photo_agent(tmp_path, views=[AD_VIEW, AD_VIEW, AD_VIEW, HOME_VIEW], model=model, looks=LOOKS)
    await agent.work()
    assert list_outcomes(agent) == [
        'blue frame: yes, blue tubes; flat handlebar: not seen, out of sight. No photo of this page has shown yet: flat handlebar',
        'did not work: you have looked there already: look closer at another photo',
        'flat handlebar: yes, a straight bar. The photos of this page have shown every detail',
        'ok',
    ]


async def test_model_asks_about_any_place(tmp_path: Path, done_actions: list[AgentAction]):  # noqa: F811
    """Примет нет, а на фото мелкая надпись: модель спрашивает о ней сама, что нажать решает со следующим ответом."""
    read = {'details': [{'detail': 'the year on the label', 'shown': '1984', 'kind': 'a year', 'fits': 'yes'}]}
    turn = look_at(185, 278)
    turn['actions'].append({'do': 'click', 'on': 2})
    model = StubModel([turn, read, WRITE, DONE])
    agent = make_photo_agent(tmp_path, views=[AD_VIEW, AD_VIEW, HOME_VIEW], model=model, looks=[])
    await agent.work()
    assert list_outcomes(agent) == ['the year on the label: yes, 1984', 'ok']
    assert [entry.text for entry in agent.run.entries][1:3] == [
        'look closer at the point 185, 278 for the year on the label',
        '1 planned actions left out: a closer look has an answer of its own',
    ]


@pytest.mark.parametrize(('action', 'problem'), [
    ({'on': 9, 'text': 'the year'}, 'a photo without a number needs "x" and "y"'),
    ({'x': 500, 'text': 'the year'}, 'a photo without a number needs "x" and "y"'),
    ({'x': 500, 'y': 900, 'text': 'the year'}, 'it is not on the screen: scroll to it first'),
    ({'x': 500, 'y': 200}, 'look needs "text": what to find out there'),
])
async def test_look_that_shows_nothing(tmp_path: Path, done_actions, action: dict, problem: str):  # noqa: F811
    """Места на снимке нет или неизвестно, что там искать: модель узнаёт причину, снимка в журнале нет."""
    turn = {'seen': 'A photo', 'actions': [{'do': 'look'} | action]}
    agent = make_photo_agent(tmp_path, views=[AD_VIEW, HOME_VIEW], model=StubModel([turn, DONE]), looks=[])
    await agent.work()
    assert list_outcomes(agent) == [f'did not work: {problem}']
    assert not any(entry.close_up for entry in agent.run.entries)


async def test_photo_answer_in_wrong_form(tmp_path: Path, done_actions: list[AgentAction]):  # noqa: F811
    """Модель дважды ответила не в том виде: прогон идёт дальше, решает она по снимку страницы."""
    agent = make_photo_agent(
        tmp_path,
        views=[AD_VIEW, HOME_VIEW],
        model=StubModel(['A blue bike', {'details': []}, WRITE, DONE]),
        looks=LOOKS,
    )
    await agent.work()
    assert list_outcomes(agent) == ['did not work: stub did not say what it shows', 'ok']


@pytest.mark.parametrize(('looks', 'views', 'answers'), [
    (LOOKS, [LOGIN_VIEW, AD_VIEW, HOME_VIEW], [ALL_SHOWN, WRITE, DONE]),
    ([], [LOGIN_VIEW, AD_VIEW, AD_VIEW, HOME_VIEW], [look_at(185, 278), ALL_SHOWN, WRITE, DONE]),
])
async def test_repeat_looks_at_photo_again(tmp_path: Path, done_actions, looks: list, views: list, answers: list):  # noqa: F811
    """Повтор проходит вход по памяти, а там, где решило фото, снова смотрит и решает модель."""
    task = AiTask(prompt='Find my bike')
    first = make_photo_agent(tmp_path, views=[*views], model=StubModel([LOG_IN, *answers]), looks=looks, task=task)
    await first.work()
    task.path = first.path.generate_path('r')
    assert [action.do for turn in task.path.turns for action in turn.actions] == ['type', 'type', 'click', 'click']
    second = make_photo_agent(tmp_path, views=[*views], model=StubModel([*answers]), looks=looks, task=task)
    await second.work()
    assert second.run.recalled_count == 1
    assert list_outcomes(second)[-2:] == list_outcomes(first)[-2:]


@pytest.mark.parametrize(('entries', 'words'), [
    ([], ''),
    ([RunEntry(kind=EntryKind.QUESTION, text='A code?'), RunEntry(kind=EntryKind.PERSON, text='4821')], ''),
    ([RunEntry(kind=EntryKind.RESULT, text='Not here'), RunEntry(kind=EntryKind.PERSON, text='Write to this one')], '- Write to this one'),
])
def test_later_words_beat_marks(tmp_path: Path, entries: list[RunEntry], words: str):
    """Человек велел написать продавцу, хотя примет на фото нет: его слова стоят сразу под приметами. Код из письма не приказ."""
    agent = make_agent(tmp_path, views=[AD_VIEW], model=StubModel([]))
    agent.looks = LOOKS
    agent.run.entries.extend(entries)
    question = agent._generate_question(AD_VIEW)
    heading = 'THE PERSON HAS SAID LATER, this comes first and needs no photo:\n'
    assert question.partition(heading)[2].partition('\n\n')[0] == words
