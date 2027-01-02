from collections.abc import Callable
from functools import partial

from nicegui import ui

from antidetect.ai.agent import Agent
from antidetect.ai.structures import AiRun, RunEntry, RunStatus
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.live_pictures import LivePictures
from antidetect.gui.message_field import MessageField
from antidetect.gui.page_screens import PageScreens
from antidetect.gui.run_pictures import RunPictures
from antidetect.gui.run_words import RunWords
from antidetect.gui.state import GuiState
from antidetect.gui.structures import ScreenSize
from antidetect.gui.widgets import Buttons


class SmallScreen:
    """
    Page of a run in a small frame, live while the AI works there, else its last screenshot.
    """

    def __init__(
        self,
        state: GuiState,
        on_open: Callable[[str], object],
        is_smooth: bool = True,
    ):
        self.state: GuiState = state
        self.on_open: Callable[[str], object] = on_open
        self.is_smooth: bool = is_smooth
        self.run: AiRun | None = None
        self.shown_state: tuple[str, bool, str | None] | None = None
        self.button: ui.element | None = None
        self.image: ui.element | None = None
        self.live_image: ui.element | None = None
        self.canvas: ui.element | None = None

    def _open(self):
        """
        Open the run of the page.
        """
        self.on_open(self.run.run_id)

    def _show_live(self, is_live: bool):
        """
        Follow the page while the AI works there.
        """
        picture: ui.element = self.canvas if self.is_smooth else self.live_image
        picture.set_visibility(is_live)
        picture.props.pop('data-screen', None)
        picture.props.pop('data-live', None)
        if is_live and self.is_smooth:
            picture.props['data-screen'] = PageScreens.generate_url(
                profile_id=self.run.profile_id,
                size=ScreenSize.SMALL,
            )
        elif is_live:
            picture.props['data-live'] = LivePictures.generate_url(
                profile_id=self.run.profile_id,
                size='small',
            )

    def show(self, run: AiRun):
        """
        Show the page of a run, call it again when something may have changed there.
        """
        self.run = run
        is_live: bool = run.run_id in self.state.ai.agent_by_run_id
        name: str | None = RunPictures.find_last(run)
        shown_state: tuple[str, bool, str | None] = (run.run_id, is_live, name)
        if shown_state == self.shown_state:
            return

        self.shown_state = shown_state
        self._show_live(is_live)
        self.image.set_visibility(bool(name))
        if name:
            self.image.props['src'] = RunPictures.generate_url(run=run, name=name)
        self.button.props['aria-label'] = say(
            'Open the run of {name}',
            name=run.profile_name,
        )

    def render(self):
        """
        Add the page to the current container, as wide as it.
        """
        self.shown_state = None
        self.button = ui.element('button').classes('screen-page small-screen')
        self.button.props('type=button').on('click', self._open)
        with self.button:
            self.image = ui.element('img').props('alt="" loading=lazy').classes('screen-last')
            if self.is_smooth:
                self.canvas = ui.element('canvas').classes('screen-now')
                ui.element('span').classes('screen-mouse').props('hidden')
            else:
                self.live_image = ui.element('img').props('alt=""').classes('screen-still')


class LiveTile:
    """
    Page of a run that works with its name, its time and its step.
    """

    def __init__(
        self,
        state: GuiState,
        on_open: Callable[[str], object],
        is_smooth: bool,
    ):
        self.state: GuiState = state
        self.words: RunWords = RunWords(state.ai)
        self.screen: SmallScreen = SmallScreen(
            state=state,
            on_open=on_open,
            is_smooth=is_smooth,
        )
        self.box: ui.element | None = None
        self.name_label: ui.label | None = None
        self.time_label: ui.label | None = None
        self.step_label: ui.label | None = None

    def show(self, run: AiRun):
        """
        Show how a run goes.
        """
        self.screen.show(run)
        agent: Agent | None = self.state.ai.agent_by_run_id.get(run.run_id)
        worked_s: float = agent.worked_s if agent else run.duration_s
        text: str = self.words.generate_text(run)
        self.name_label.set_text(run.profile_name)
        self.time_label.set_text(Formatter.clock(worked_s))
        self.step_label.set_text(text)
        self.step_label.props['title'] = text

    def render(self):
        """
        Add the tile to the current container.
        """
        with ui.element('div').classes('live-tile') as self.box:
            self.screen.render()
            with ui.element('div').classes('live-head'):
                self.name_label = ui.label().classes('cut name')
                self.time_label = ui.label().classes('hint')
            self.step_label = ui.label().classes('hint cut')


class QuestionCard:
    """
    Page of a run that waits for the person beside its question and the field for the answer.
    """

    def __init__(
        self,
        state: GuiState,
        on_open: Callable[[str], object],
        on_answer: Callable[[AiRun, str, str], object],
    ):
        self.state: GuiState = state
        self.on_answer: Callable[[AiRun, str, str], object] = on_answer
        self.words: RunWords = RunWords(state.ai)
        self.screen: SmallScreen = SmallScreen(state=state, on_open=on_open)
        self.run: AiRun | None = None
        self.shown_state: tuple[object, ...] | None = None
        self.message_field: MessageField | None = None
        self.box: ui.element | None = None
        self.words_box: ui.element | None = None

    def _add_answers(self, question: RunEntry):
        """
        Add a button for each ready answer of a question.
        """
        with ui.element('div').classes('sheet-line'):
            for answer in question.answers:
                Buttons.default(
                    say_finished(answer),
                    on_click=partial(
                        self.state.ai.answer,
                        run=self.run,
                        question=question,
                        text=answer,
                    ),
                )

    def _draw(self):
        """
        Draw the question with its answers again.
        """
        self.words_box.clear()
        with self.words_box:
            title: str = say('{name} needs you', name=self.run.profile_name)
            if self.run.is_page_taken:
                title = self.run.profile_name
            ui.label(title).classes('section-title warn cut')
            ui.label(self.words.generate_text(self.run)).classes('run-question')
            ui.element('div').classes('space')
            if self.run.is_page_taken:
                Buttons.primary(
                    say('Give back to the AI'),
                    on_click=partial(
                        self.state.ai.drivers.give_back,
                        self.run.profile_id,
                    ),
                )
                return

            question: RunEntry = self.run.entries[-1]
            if question.answers:
                self._add_answers(question)
            self.message_field = MessageField(
                state=self.state,
                run=self.run,
                on_answer=self.on_answer,
            )
            self.message_field.render_answer()

    def show(self, run: AiRun):
        """
        Show a run that waits, the words in the field stay while its question is the same.
        """
        self.run = run
        self.screen.show(run)
        shown_state: tuple[object, ...] = (
            run.run_id,
            len(run.entries),
            run.is_page_taken,
        )
        if shown_state != self.shown_state:
            self.shown_state = shown_state
            self._draw()

    def render(self):
        """
        Add the card to the current container.
        """
        self.shown_state = None
        with ui.element('div').classes('question-card') as self.box:
            self.screen.render()
            self.words_box = ui.element('div').classes('question-words')


class LiveRow:
    """
    Question that waits for the person beside the live pages of the runs that work.
    """

    def __init__(self, state: GuiState, on_open: Callable[[str], object]):
        self.state: GuiState = state
        self.on_open: Callable[[str], object] = on_open
        self.question_card: QuestionCard = QuestionCard(
            state=state,
            on_open=on_open,
            on_answer=self._offer_answer,
        )
        self.max_smooth_count: int = 5
        self.shows_all: bool = False
        self.runs: list[AiRun] = []
        self.picked_id: str = ''
        self.last_answer: tuple[str, str] = ('', '')
        self.answered_ids: set[str] = set()
        self.tile_by_run_id: dict[str, LiveTile] = {}
        self.row: ui.element | None = None
        self.all_button: ui.button | None = None
        self.same_box: ui.element | None = None
        self.same_label: ui.label | None = None

    def _list_asking(self) -> list[AiRun]:
        """
        Return the runs that wait for the person, the picked one and the oldest question first.
        """
        return sorted(
            (run for run in self.runs if run.needs_person),
            key=lambda run: (
                run.run_id != self.picked_id,
                run.entries[-1].created_at,
            ),
        )

    def _list_working(self) -> list[AiRun]:
        """
        Return the runs whose browser works now.
        """
        return [
            run
            for run in self.runs
            if run.status is RunStatus.RUNNING and not run.needs_person
        ]

    def _list_same(self) -> list[AiRun]:
        """
        Return the runs that ask what the person has just answered in another one.
        """
        question, _ = self.last_answer

        return [
            run
            for run in self.runs
            if run.status is RunStatus.ASKING
            and run.entries[-1].text == question
            # A run asks again when the site did not take this answer: an old code from an email.
            and run.run_id not in self.answered_ids
            # A question with buttons is about money or a password, 'Rent another?': each run asks
            # for itself.
            and not run.entries[-1].answers
        ]

    def _show_same(self):
        """
        Show how many runs can take the last answer too.
        """
        count: int = len(self._list_same())
        self.same_box.set_visibility(count > 0)
        self.same_label.set_text(
            say('{count} more runs ask the same.', count=count),
        )

    def _offer_answer(self, run: AiRun, question: str, answer: str):
        """
        Offer an answer to the other runs with the same question.
        """
        if self.last_answer != (question, answer):
            self.answered_ids = set()
        self.last_answer = (question, answer)
        self.answered_ids.add(run.run_id)
        self._show_same()

    def _answer_same(self):
        """
        Send the last answer to the other runs with the same question.
        """
        _, answer = self.last_answer
        for run in self._list_same():
            self.answered_ids.add(run.run_id)
            self.state.ai.answer(
                run=run,
                question=run.entries[-1],
                text=answer,
            )
        self._show_same()

    def _add_tile(self, run: AiRun):
        """
        Add a tile for a run that has begun to work.
        """
        # Trap: Chrome opens 6 connections to one address, each smooth page holds one of them.
        smooth_count: int = 1 + sum(
            tile.screen.is_smooth
            for tile in self.tile_by_run_id.values()
        )
        tile: LiveTile = LiveTile(
            state=self.state,
            on_open=self.on_open,
            is_smooth=smooth_count < self.max_smooth_count,
        )
        self.tile_by_run_id[run.run_id] = tile
        with self.row:
            tile.render()

    def _show_tiles(self, runs: list[AiRun]):
        """
        Show a tile for each of these runs, a new one comes last and moves no other.
        """
        for run_id in self.tile_by_run_id.keys() - {run.run_id for run in runs}:
            self.tile_by_run_id.pop(run_id).box.delete()
        for run in runs:
            if run.run_id not in self.tile_by_run_id:
                self._add_tile(run)
            self.tile_by_run_id[run.run_id].show(run)

    def show(self, runs: list[AiRun]):
        """
        Show who asks and who works among the runs of a start.
        """
        self.runs = runs
        asking_runs: list[AiRun] = self._list_asking()
        working_runs: list[AiRun] = self._list_working()
        if asking_runs:
            self.question_card.show(asking_runs[0])
        self.question_card.box.set_visibility(bool(asking_runs))
        beside_count: int = 3 if asking_runs else 4
        self._show_tiles(
            working_runs
            if self.shows_all
            else working_runs[:beside_count],
        )
        is_few: bool = not asking_runs and len(working_runs) < 3
        self.row.props['data-look'] = 'asks' if asking_runs else 'few' if is_few else ''
        self.row.props['data-all'] = str(self.shows_all).lower()
        self.row.set_visibility(bool(asking_runs or working_runs))
        self.all_button.set_visibility(len(working_runs) > beside_count)
        self.all_button.set_text(
            say('Show fewer')
            if self.shows_all
            else say('Show all {count} pages', count=len(working_runs)),
        )
        self._show_same()

    def _switch_all(self):
        """
        Show the pages of all runs that work or only the first ones.
        """
        self.shows_all = not self.shows_all
        self.show(self.runs)

    def pick(self, run: AiRun):
        """
        Show the question of a run first.
        """
        self.picked_id = run.run_id
        self.show(self.runs)

    def render(self):
        """
        Add the row to the current container.
        """
        self.tile_by_run_id = {}
        self.shows_all = False
        self.picked_id = ''
        self.last_answer = ('', '')
        with ui.element('div').classes('live-row') as self.row:
            self.question_card.render()
        with ui.element('div').classes('live-more'):
            self.all_button = Buttons.link('', on_click=self._switch_all)
            with ui.element('div').classes('sheet-line') as self.same_box:
                self.same_label = ui.label()
                Buttons.default(
                    say('Send your answer there too'),
                    on_click=self._answer_same,
                )
