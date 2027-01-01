from collections.abc import Callable
from functools import partial

from nicegui import ui

from antidetect.ai.constants import ACTIVE_STATUSES
from antidetect.ai.forecast import RunForecast
from antidetect.ai.structures import AiRun, RunEntry, RunStatus
from antidetect.gui.ai_settings import ModelField
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.live_pictures import LivePictures
from antidetect.gui.run_pictures import RunPictures
from antidetect.gui.run_results import RunFilter
from antidetect.gui.run_view import MessageField
from antidetect.gui.run_words import RunWords
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Buttons


class RunCard:
    """
    Card of a run with its last screenshot, its last words and a field for an answer.
    """

    def __init__(
        self,
        state: GuiState,
        run: AiRun,
        on_open: Callable[[str], object],
        on_answer: Callable[[AiRun, str, str], object],
        on_retry: Callable[[AiRun], object],
    ):
        self.run: AiRun = run
        self.words: RunWords = RunWords(state.ai)
        self.on_open: Callable[[str], object] = on_open
        self.on_retry: Callable[[AiRun], object] = on_retry
        self.message_field: MessageField = MessageField(
            state=state,
            run=run,
            on_answer=on_answer,
        )
        self.shown_state: tuple[object, ...] = ()
        self.box: ui.element | None = None
        self.image: ui.image | None = None
        self.live_image: ui.element | None = None
        self.empty_label: ui.label | None = None
        self.outcome_label: ui.label | None = None
        self.text_label: ui.label | None = None
        self.answer_box: ui.element | None = None
        self.retry_button: ui.button | None = None

    def _show_answers(self):
        """
        Show the buttons and the field under a question.
        """
        self.answer_box.clear()
        if self.run.status is not RunStatus.ASKING:
            return

        question: RunEntry = self.run.entries[-1]
        with self.answer_box:
            if question.answers:
                with ui.element('div').classes('sheet-line'):
                    for answer in question.answers:
                        Buttons.default(
                            say_finished(answer),
                            on_click=partial(
                                self.message_field.service.answer,
                                run=self.run,
                                question=question,
                                text=answer,
                            ),
                        )
            self.message_field.render_short()

    def _show_live(self, is_live: bool):
        """
        Show the page over the last screenshot while the AI works there.
        """
        self.live_image.set_visibility(is_live)
        if is_live:
            self.live_image.props['data-live'] = LivePictures.generate_url(
                profile_id=self.run.profile_id,
                size='small',
            )
        else:
            self.live_image.props.pop('data-live', None)

    def refresh(self):
        """
        Show what has changed in the run.
        """
        run: AiRun = self.run
        outcome, look = self.words.describe(run)
        text: str = self.words.generate_text(run)
        is_live: bool = run.run_id in self.message_field.service.agent_by_run_id
        can_try_again: bool = self.words.service.can_try_again(run)
        state: tuple[object, ...] = (
            is_live,
            run.status,
            outcome,
            look,
            text,
            len(run.entries),
            can_try_again,
        )
        if state == self.shown_state:
            return

        self.shown_state = state
        is_active: bool = run.status in ACTIVE_STATUSES
        picture: str | None = RunPictures.find_last(run)
        self.image.set_visibility(bool(picture))
        self.empty_label.set_visibility(not picture)
        self.empty_label.set_text(
            say('No screenshot yet') if is_active else say('No screenshot'),
        )
        if picture:
            url: str = RunPictures.generate_url(run=run, name=picture)
            self.image.set_source(url)
        self._show_live(is_live)
        self.outcome_label.set_text(outcome)
        self.outcome_label.classes(replace=f'hint {look}')
        self.text_label.set_text(text)
        is_asking: bool = run.status is RunStatus.ASKING
        self.text_label.classes(replace='run-question' if is_asking else 'hint picture-words')
        self.retry_button.set_visibility(can_try_again)
        self._show_answers()

    def render(self):
        """
        Add the card to the current container.
        """
        with ui.element('div').classes('run-card') as self.box:
            picture_button: ui.element = ui.element('button').classes('run-card-picture')
            picture_button.on('click', partial(self.on_open, self.run.run_id))
            picture_button.props['aria-label'] = say(
                'Open the run of {name}',
                name=self.run.profile_name,
            )
            with picture_button:
                self.image = ui.image().props('loading=lazy ratio=1.9 fit=contain')
                self.empty_label = ui.label().classes('hint')
                self.live_image = ui.element('img').props('alt=""').classes('run-card-live')
                ui.label(say('Live')).classes('screen-mark now')
            with ui.element('div').classes('run-card-head'):
                name_button: ui.element = ui.element('button').classes('text-button name cut')
                name_button.on('click', partial(self.on_open, self.run.run_id))
                with name_button:
                    name_label: ui.label = ui.label(self.run.profile_name).classes('cut')
                    name_label.props['title'] = self.run.profile_name
                self.outcome_label = ui.label()
            self.text_label = ui.label()
            self.answer_box = ui.element('div').classes('run-answer')
            self.retry_button = Buttons.link(
                say('Try again'),
                on_click=partial(self.on_retry, self.run),
            )
            self.retry_button.classes('run-retry')
        self.refresh()


class BatchView:
    """
    Runs of one start side by side, those that wait for an answer first.
    """

    def __init__(
        self,
        state: GuiState,
        on_open: Callable[[str], object],
        on_retry: Callable[[AiRun], object],
    ):
        self.state: GuiState = state
        self.on_open: Callable[[str], object] = on_open
        self.on_retry: Callable[[AiRun], object] = on_retry
        self.words: RunWords = RunWords(state.ai)
        self.formatter: Formatter = Formatter()
        self.filter: RunFilter = RunFilter(
            service=state.ai,
            on_pick=self._show_cards,
        )
        self.runs: list[AiRun] = []
        self.card_by_run_id: dict[str, RunCard] = {}
        self.card_limit: int = 60
        self.shown_limit: int = self.card_limit
        self.last_answer: tuple[str, str] = ('', '')
        self.answered_ids: set[str] = set()
        self.same_box: ui.element | None = None
        self.same_label: ui.label | None = None
        self.grid: ui.element | None = None
        self.queue_label: ui.label | None = None
        self.more_button: ui.button | None = None
        self.empty_label: ui.label | None = None

    @staticmethod
    def _sort(runs: list[AiRun]) -> list[AiRun]:
        """
        Return the runs with the oldest question first, the others as they were started.
        """
        asking_runs: list[AiRun] = []
        other_runs: list[AiRun] = []
        for run in runs:
            if run.status is RunStatus.ASKING:
                asking_runs.append(run)
            else:
                other_runs.append(run)
        asking_runs.sort(key=lambda run: run.entries[-1].created_at)

        return asking_runs + other_runs

    def generate_summary(
        self,
        runs: list[AiRun],
        forecast: RunForecast,
        parallel: int,
    ) -> str:
        """
        Generate what the runs cost and how long they still take: '$0.008 · about 2 min left'.
        """
        parts: list[str] = []
        cost_usd: float = self.state.ai.calculate_cost(runs)
        if cost_usd:
            parts.append(ModelField.format_cost(cost_usd))
        count: int = sum(
            run.status in ACTIVE_STATUSES and run.status is not RunStatus.ASKING
            for run in runs
        )
        is_paused: bool = any(self.state.ai.find_pause(run) for run in runs)
        if count and forecast.is_known and not is_paused:
            left_s: float = forecast.calculate_time(
                count=count,
                parallel=parallel,
            )
            parts.append(say('{length} left', length=self.formatter.about(left_s)))

        return ' · '.join(parts)

    def _generate_queue_text(self, runs: list[AiRun]) -> str:
        """
        Generate a line for each thing that runs wait for: 'Waits for its turn: Shop 4, Shop 5'.
        """
        names_by_wait: dict[str, list[str]] = {}
        for run in runs:
            if run.is_queued:
                wait: str = self.words.generate_wait(run)
                names_by_wait.setdefault(wait, []).append(run.profile_name)

        return '\n'.join(
            f'{wait}: {self.formatter.names(names)}'
            for wait, names in names_by_wait.items()
        )

    def _place_cards(self, runs: list[AiRun]):
        """
        Show a card for each of these runs in their order.
        """
        for run_id in self.card_by_run_id.keys() - {run.run_id for run in runs}:
            self.card_by_run_id.pop(run_id).box.delete()
        for index, run in enumerate(runs):
            card: RunCard | None = self.card_by_run_id.get(run.run_id)
            if not card:
                card = RunCard(
                    state=self.state,
                    run=run,
                    on_open=self.on_open,
                    on_answer=self._offer_answer,
                    on_retry=self.on_retry,
                )
                self.card_by_run_id[run.run_id] = card
                with self.grid:
                    card.render()
            card.refresh()
            if self.grid.default_slot.children[index] is not card.box:
                card.box.move(target_index=index)

    def _show_cards(self):
        """
        Show the runs of the pressed button, those in the queue only by their names.
        """
        picked_runs: list[AiRun] = self._sort(
            self.filter.list_picked(self.runs),
        )
        runs: list[AiRun] = [run for run in picked_runs if not run.is_queued]
        self._place_cards(runs[:self.shown_limit])
        left_count: int = max(len(runs) - self.shown_limit, 0)
        self.more_button.set_text(
            say(
                'Show {shown_count} more of {left_count}',
                shown_count=min(left_count, self.card_limit),
                left_count=left_count,
            ),
        )
        self.more_button.set_visibility(left_count > 0)
        self.queue_label.set_text(self._generate_queue_text(picked_runs))
        self.empty_label.set_visibility(not picked_runs)

    def _show_more(self):
        """
        Show the cards that did not fit.
        """
        self.shown_limit += self.card_limit
        self._show_cards()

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

    def show(self, runs: list[AiRun]):
        """
        Show the runs of a start.
        """
        self.runs = runs
        self._show_same()
        self.filter.show(runs)
        self._show_cards()

    def render(self):
        """
        Add the view to the current container.
        """
        self.card_by_run_id = {}
        self.shown_limit = self.card_limit
        self.last_answer = ('', '')
        with ui.element('div').classes('run-tabs'):
            self.filter.render()
        with ui.element('div').classes('run-offer same') as self.same_box:
            self.same_label = ui.label()
            Buttons.default(say('Send your answer there too'), on_click=self._answer_same)
        with ui.element('div').classes('run-lines board'):
            self.grid = ui.element('div').classes('picture-grid')
            self.more_button = Buttons.link('', on_click=self._show_more)
            self.queue_label = ui.label().classes('hint whitespace-pre-line')
            self.empty_label = ui.label(say('No runs here now.')).classes('muted')
