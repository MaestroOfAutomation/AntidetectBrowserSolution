from collections.abc import Callable
from functools import partial

from nicegui import ui
from patchright.async_api import Error as PlaywrightError

from antidetect.ai.agent import Agent
from antidetect.ai.constants import DRIVEN_TEXT
from antidetect.ai.service import AiService
from antidetect.ai.structures import (
    AiRun,
    AiTask,
    EntryKind,
    ResultNames,
    RunEntry,
    RunStatus,
    ValueSource,
    Verdict,
)
from antidetect.ai.value_book import ValueBook
from antidetect.gui.ai_settings import ModelField
from antidetect.gui.constants import (
    OPENING_RUN_TITLE,
    REFRESH_INTERVAL_S,
    SECRET_DOTS,
    VERDICT_TITLES,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.live_pictures import LivePictures
from antidetect.gui.live_screen import LiveScreen
from antidetect.gui.message_field import MessageField
from antidetect.gui.next_try import TriesLine, TryAgainForm
from antidetect.gui.plan_fields import PlanLine
from antidetect.gui.profile_windows import ProfileWindows
from antidetect.gui.run_details import RunDetails
from antidetect.gui.run_pictures import RunPictures
from antidetect.gui.run_results import RunResults
from antidetect.gui.run_steps import StepList
from antidetect.gui.run_words import RunWords
from antidetect.gui.state import GuiState
from antidetect.gui.structures import RunActions, ScreenMode, ShownStep
from antidetect.gui.trial_offer import TrialOffer
from antidetect.gui.widgets import Buttons, Toast
from antidetect.launcher import BrowserSession


class RunPage:
    """
    Page of one run with its live browser, its results, its steps and the words to its AI.
    """

    def __init__(self, state: GuiState, actions: RunActions):
        self.state: GuiState = state
        self.service: AiService = state.ai
        self.actions: RunActions = actions
        self.words: RunWords = RunWords(state.ai)
        self.formatter: Formatter = Formatter()
        self.windows: ProfileWindows = ProfileWindows(state)
        self.run: AiRun | None = None
        self.has_details: bool = False
        self.screen: LiveScreen = LiveScreen(
            state=state,
            on_change=self._show_now,
        )
        self.steps: StepList = StepList(
            words=self.words,
            on_pick=self._pick_step,
        )
        self.details: RunDetails = RunDetails(state)
        self.trial_offer: TrialOffer = TrialOffer(
            service=self.service,
            on_start=actions.start_waiting,
        )
        self.plan_line: PlanLine = PlanLine(self.service)
        self.tries_line: TriesLine = TriesLine(
            service=self.service,
            on_open=actions.open_run,
        )
        self.message_field: MessageField | None = None
        self.shown_by_part: dict[str, object] = {}
        self.box: ui.element | None = None
        self.state_box: ui.element | None = None
        self.state_label: ui.label | None = None
        self.button_box: ui.element | None = None
        self.about_box: ui.element | None = None
        self.reason_box: ui.element | None = None
        self.found_box: ui.element | None = None
        self.more_box: ui.element | None = None
        self.others_box: ui.element | None = None
        self.talk_box: ui.element | None = None
        self.heading: ui.label | None = None
        self.switch_button: ui.button | None = None

    @property
    def agent(self) -> Agent | None:
        """
        Return the AI of the run while it works.
        """
        return self.service.agent_by_run_id.get(self.run.run_id)

    @property
    def is_driven(self) -> bool:
        """
        Check if the person of this window drives the page, or takes it now.
        """
        return self.screen.mode in (ScreenMode.DRIVEN, ScreenMode.TAKING)

    def _is_changed(self, part: str, state: object) -> bool:
        """
        Check if a part of the page shows something else than before, and remember what.
        """
        # Trap: the click on a button that is drawn again between 'mousedown' and 'mouseup' is lost.
        if part in self.shown_by_part and self.shown_by_part[part] == state:
            return False

        self.shown_by_part[part] = state

        return True

    def _describe_work(self, time_text: str) -> tuple[str, str]:
        """
        Describe a run that has no outcome yet and the colour of it.
        """
        wait: str = self.words.generate_wait(self.run)
        if wait:
            return wait, self.words.describe(self.run)[1]

        if self.run.status is RunStatus.DONE:
            return say('Checks its work'), 'go'

        if not self.agent:
            return say(OPENING_RUN_TITLE), 'go'

        return say('Works, {time}', time=time_text), 'go'

    def _describe_state(self) -> tuple[str, str]:
        """
        Describe how the run goes with its time and the colour of it: 'Works, 1:12'.
        """
        run: AiRun = self.run
        worked_s: float = self.agent.worked_s if self.agent else run.duration_s
        time_text: str = Formatter.clock(worked_s)
        mode: ScreenMode = self.screen.mode
        if mode is ScreenMode.TAKING:
            return say('The AI ends its step…'), 'go'

        if mode is ScreenMode.DRIVEN:
            return say('You drive, the AI waits'), 'go'

        if mode is ScreenMode.HELD:
            return say('Another window drives, the AI waits'), 'warn'

        if run.is_page_taken:
            return say('You took control'), 'warn'

        if run.status is RunStatus.ASKING:
            return say('Asks you, {time}', time=time_text), 'warn'

        if self.words.is_working(run):
            return self._describe_work(time_text)

        if run.is_cut_short or not run.duration_s:
            return self.words.describe(run)

        if run.verdict is Verdict.SUCCESS:
            return say('Success in {time}', time=time_text), 'ok'

        if run.verdict is Verdict.UNCLEAR:
            return say('Unclear after {time}', time=time_text), 'warn'

        return say('Failed after {time}', time=time_text), 'bad'

    def _show_clock(self):
        """
        Show how the run goes, its time goes on without other news.
        """
        text, look = self._describe_state()
        self.state_label.set_text(text)
        self.state_label.props['title'] = text
        self.state_box.classes(replace=f'run-state {look}')

    async def _give_back(self):
        """
        Give the page back with the words that the person has left for the AI.
        """
        text: str = self.state.draft_by_run.pop(self.run.run_id, '').strip()
        await self.screen.give_back(text)

    async def _stop(self):
        """
        Stop the run.
        """
        await self.service.stop(self.run)

    def _add_take_button(self, add_button: Callable[..., ui.button]):
        """
        Add the button that gives the page to the person.
        """
        add_button(
            say('Take control'),
            on_click=self.screen.take,
            icon='arrow_selector_tool',
        )

    def _add_give_button(self):
        """
        Add the button that gives the page back to the AI.
        """
        Buttons.primary(
            say('Give back to the AI'),
            on_click=self._give_back,
            icon='auto_awesome',
        )

    def _add_work_buttons(self):
        """
        Add the buttons of a run that has no outcome yet, one of them leads at most.
        """
        if self.screen.mode is ScreenMode.TAKING:
            return

        if self.screen.mode is ScreenMode.DRIVEN:
            self._add_give_button()
            return

        if self.screen.is_left:
            self._add_take_button(Buttons.default)
            self._add_give_button()
            return

        Buttons.default(say('Stop'), on_click=self._stop, icon='stop')
        if not self.screen.is_open or self.screen.mode is ScreenMode.HELD:
            return

        is_asking: bool = self.run.status is RunStatus.ASKING
        self._add_take_button(Buttons.default if is_asking else Buttons.primary)

    def _add_end_buttons(self):
        """
        Add the buttons of an ended run, a failed one has its next try beside the reason.
        """
        run: AiRun = self.run
        has_failed: bool = run.verdict is Verdict.FAILED
        if run.is_cut_short or (has_failed and self.service.can_try_again(run)):
            Buttons.quiet(say('Edit task'), on_click=self.actions.edit_task)
            return

        if not self.service.is_last_try(run):
            return

        try_again: Callable[[], object] = self.actions.start_again
        if self.service.can_try_again(run):
            try_again = partial(self.actions.try_again, run)
        Buttons.default(say('Try again'), on_click=try_again, icon='refresh')

    def _find_session(self) -> BrowserSession | None:
        """
        Return the open browser of the run when its window is on the screen of the person.
        """
        session: BrowserSession | None = self.state.manager.get_session(
            self.run.profile_id,
        )
        if (
            not session
            or not self.state.is_local
            or not self.windows.has_window(session)
        ):
            return None

        return session

    async def _show_window(self):
        """
        Bring the window of the browser over the others.
        """
        session: BrowserSession | None = self._find_session()
        if not session:
            return

        try:
            await self.windows.show(session)

        except (PlaywrightError, TimeoutError):
            Toast.error(
                say('The window of {name} does not answer.', name=self.run.profile_name),
            )

    def _add_neighbours(self):
        """
        Add the ways to the next and the previous run of the start, a single one has other starts.
        """
        runs: list[AiRun] = self.service.list_batch(self.run)[::-1]
        if len(runs) < 2:
            batches: list[list[AiRun]] = self.service.list_batches(
                self.run.task_id,
            )
            runs = [other for batch in reversed(batches) for other in batch]
        run_ids: list[str] = [other.run_id for other in runs]
        if self.run.run_id not in run_ids:
            return

        index: int = run_ids.index(self.run.run_id)
        for title, other_ids in (
            (say('Next run'), run_ids[index + 1:index + 2]),
            (say('Previous run'), run_ids[max(index - 1, 0):index]),
        ):
            for run_id in other_ids:
                ui.menu_item(
                    title,
                    on_click=partial(self.actions.open_run, run_id),
                )

    def _add_verdicts(self):
        """
        Add the choice of another outcome for an ended run.
        """
        if self.words.is_working(self.run):
            return

        with ui.menu_item(say('Mark as…'), auto_close=False):
            with ui.item_section().props('side'):
                ui.icon('sym_o_chevron_right')
            with ui.menu().props('anchor="top end" self="top start"'):
                for verdict in Verdict:
                    if verdict is not self.run.verdict:
                        ui.menu_item(
                            say(VERDICT_TITLES[verdict]),
                            on_click=partial(
                                self.service.set_verdict,
                                run=self.run,
                                verdict=verdict,
                            ),
                        )

    def _add_menu(self):
        """
        Add the menu with everything that the person seldom needs.
        """
        with Buttons.icon(icon='more_vert', label=say('More actions')), ui.menu():
            if self.is_driven or self.screen.is_left:
                ui.menu_item(say('Stop the run'), on_click=self._stop)
            if self._find_session():
                ui.menu_item(say('Show the window'), on_click=self._show_window)
            self._add_neighbours()
            ui.menu_item(say('Edit task'), on_click=self.actions.edit_task)
            self._add_verdicts()
            ui.menu_item(
                say('Files and pictures…'),
                on_click=partial(self.details.show_files, self.run),
            )
            ui.menu_item(say('Share the task…'), on_click=self.actions.share)
            ui.menu_item(say('Start from a script…'), on_click=self.actions.show_script)
            ui.separator()
            ui.menu_item(
                say('Delete this run…'),
                on_click=self.actions.delete_run,
            ).classes('bad')
            ui.menu_item(
                say('Delete the task…'),
                on_click=self.actions.delete_task,
            ).classes('bad')

    def _show_buttons(self):
        """
        Show the buttons and the menu of the run.
        """
        run: AiRun = self.run
        is_working: bool = self.words.is_working(run)
        state: tuple[object, ...] = (
            self.screen.mode,
            self.screen.is_left,
            run.status,
            run.verdict,
            is_working,
            self.service.can_try_again(run),
            self.service.is_last_try(run),
            self._find_session() is not None,
            len(self.service.list_batch(run)),
        )
        if not self._is_changed(part='buttons', state=state):
            return

        self.button_box.clear()
        with self.button_box:
            if is_working:
                self._add_work_buttons()
            else:
                self._add_end_buttons()
            self._add_menu()

    def _show_about(self):
        """
        Show the line with the task, the steps, the price and the place of the run.
        """
        run: AiRun = self.run
        task: AiTask | None = self.service.task_by_id.get(run.task_id)
        step_count: int = sum(
            entry.kind is EntryKind.STEP
            for entry in run.entries
        )
        facts: list[str] = [
            task.title if task else '',
            say('{count} steps', count=step_count) if step_count else '',
            ModelField.format_cost(run.cost_usd) if run.cost_usd else '',
            ', '.join(filter(None, [run.exit_place, run.exit_ip])),
            '' if self.words.is_working(run) else self.formatter.ago(run.created_at),
        ]
        if not self._is_changed(part='about', state=facts):
            return

        self.about_box.clear()
        with self.about_box:
            for text in filter(None, facts):
                ui.label(text).classes('cut').props['title'] = text

    def _add_verdict_buttons(self):
        """
        Add the two answers of the person to an AI that is not sure of its work.
        """
        answers: list[tuple[str, Verdict]] = [
            (say('It is right'), Verdict.SUCCESS),
            (say('It failed'), Verdict.FAILED),
        ]
        for title, verdict in answers:
            Buttons.default(
                title,
                on_click=partial(
                    self.service.set_verdict,
                    run=self.run,
                    verdict=verdict,
                ),
            )

    def _add_reason(self, reason: str):
        """
        Add why the run did not succeed with the way on from there.
        """
        run: AiRun = self.run
        if run.is_cut_short:
            ui.label(reason or say('The run was stopped.')).classes('reason-title')
            with ui.element('div').classes('reason-line'):
                Buttons.primary(
                    say('Go on'),
                    on_click=partial(self.message_field.say, 'Go on'),
                )
            return

        if run.is_verdict_by_person:
            reason = say('Marked by you')
        elif run.verdict is Verdict.UNCLEAR:
            reason = say('The AI is not sure: {reason}', reason=reason)
        ui.label(reason or say('The run did not succeed.')).classes('reason-title')
        if run.verdict is Verdict.UNCLEAR:
            with ui.element('div').classes('reason-line'):
                self._add_verdict_buttons()
        elif self.service.can_try_again(run):
            TryAgainForm(
                service=self.service,
                on_start=lambda next_run: self.actions.open_run(
                    next_run.run_id,
                ),
                on_new_profiles=self.actions.open_rows,
            ).render(run)

    def _show_reason(self):
        """
        Show why the run did not succeed over its last page.
        """
        run: AiRun = self.run
        reason: str = RunWords.generate_reason(run)
        is_shown: bool = (
            not self.words.is_working(run)
            and run.verdict is not Verdict.SUCCESS
        )
        state: tuple[object, ...] = (
            is_shown,
            run.verdict,
            run.is_verdict_by_person,
            run.is_cut_short,
            reason,
            self.service.can_try_again(run),
        )
        if not self._is_changed(part='reason', state=state):
            return

        look: str = 'failed' if run.verdict is Verdict.FAILED else 'unclear'
        if run.is_cut_short:
            look = 'stopped'
        self.reason_box.props['data-look'] = look
        self.reason_box.set_visibility(is_shown)
        self.reason_box.clear()
        if is_shown:
            with self.reason_box:
                self._add_reason(reason)

    def _list_found(self) -> list[tuple[str, str]]:
        """
        Return the values that the run was given and those that it has found or looks for.
        """
        run: AiRun = self.run
        book: ValueBook = RunResults.generate_book(run)
        cells: list[tuple[str, str]] = []
        for name, text in run.text_by_name.items():
            source: ValueSource = run.source_by_name.get(name, ValueSource())
            is_from_list: bool = (
                source.has_list
                and source.list_name in run.line_by_list
            )
            title: str = say('{name}, from the list', name=name) if is_from_list else name
            cells.append((title, SECRET_DOTS if book.is_secret(name) else text))
        task: AiTask | None = self.service.task_by_id.get(run.task_id)
        asked: ResultNames = task.result_names if task else ResultNames()
        names: list[str] = list(run.result_by_name)
        # The task can have another text by now.
        if run.entries and asked.prompt == run.entries[0].text:
            names = list(dict.fromkeys([*asked.names, *names]))

        return cells + [(name, run.result_by_name.get(name, '')) for name in names]

    def _add_value(self, title: str, text: str, missing: str):
        """
        Add a value under its name, a long one opens whole on a click.
        """
        with ui.element('div').classes('found-cell'):
            ui.label(title).classes('hint cut').props['title'] = title
            label: ui.label = ui.label(text or missing)
            label.classes('found-value' if text else 'found-value none')
            label.on(
                'click',
                js_handler='(event) => event.currentTarget.classList.toggle("whole")',
            )

    def _show_heading(self):
        """
        Show the title over the steps with the way to the details and back.
        """
        is_ended_badly: bool = (
            not self.words.is_working(self.run)
            and self.run.verdict is not Verdict.SUCCESS
        )
        title: str = say('Steps until then') if is_ended_badly else say('Steps')
        self.heading.set_text(say('Details') if self.has_details else title)
        self.switch_button.set_text(say('Steps') if self.has_details else say('Details'))
        self.steps.box.set_visibility(not self.has_details)
        self.details.box.set_visibility(self.has_details)

    def _show_details(self):
        """
        Show the details in place of the steps.
        """
        self.has_details = True
        self._show_heading()
        self.details.show(self.run)

    def _show_found(self):
        """
        Show the values under the page.
        """
        cells: list[tuple[str, str]] = self._list_found()
        missing: str = '—'
        if self.words.is_working(self.run):
            missing = say('not found yet') if self.run.is_page_taken else say('looks for it')
        made_up_count: int = len(self.run.made_up_values)
        file_count: int = len(self.run.files)
        state: tuple[object, ...] = (cells, missing, made_up_count, file_count)
        if not self._is_changed(part='found', state=state):
            return

        self.found_box.clear()
        with self.found_box:
            for title, text in cells:
                self._add_value(title=title, text=text, missing=missing)
        self.found_box.set_visibility(bool(cells))
        self.more_box.clear()
        self.more_box.set_visibility(bool(file_count or made_up_count))
        with self.more_box:
            if file_count:
                Buttons.link(
                    say('{count} files', count=file_count),
                    on_click=partial(self.details.show_files, self.run),
                )
            if made_up_count:
                Buttons.link(
                    say('{count} fields filled in by the AI itself', count=made_up_count),
                    on_click=self._show_details,
                )

    def _add_other(self, run: AiRun, text: str):
        """
        Add another run of the start with its page and its last words.
        """
        card: ui.element = ui.element('button').classes('other-run').props('type=button')
        card.on('click', partial(self.actions.open_run, run.run_id))
        picture: str | None = RunPictures.find_last(run)
        with card:
            image: ui.element = ui.element('img').props('alt=""')
            if run.run_id in self.service.agent_by_run_id:
                image.props['data-live'] = LivePictures.generate_url(
                    profile_id=run.profile_id,
                    size='small',
                )
            elif picture:
                image.props['src'] = RunPictures.generate_url(run=run, name=picture)
            with ui.element('span'):
                name_label: ui.label = ui.label(run.profile_name).classes('cut')
                if run.needs_person:
                    name_label.classes('warn')
                ui.label(text).classes('hint')

    def _show_others(self):
        """
        Show the other runs of the start that work or wait for the person.
        """
        runs: list[AiRun] = [
            other
            for other in reversed(self.service.list_batch(self.run))
            if other is not self.run
            and other.run_id in self.service.agent_by_run_id
        ]
        runs.sort(key=lambda other: not other.needs_person)
        text_by_id: dict[str, str] = {
            other.run_id: (
                self.words.describe(other)[0]
                if other.needs_person
                else self.words.generate_text(other)
            )
            for other in runs[:3]
        }
        if not self._is_changed(part='others', state=text_by_id):
            return

        self.others_box.clear()
        self.others_box.set_visibility(bool(text_by_id))
        with self.others_box:
            for other in runs[:3]:
                self._add_other(run=other, text=text_by_id[other.run_id])

    def _find_question(self) -> RunEntry | None:
        """
        Return the question that the AI waits for, the one about the taken page is none.
        """
        if self.run.status is not RunStatus.ASKING:
            return None

        question: RunEntry = self.run.entries[-1]

        return None if question.text == DRIVEN_TEXT else question

    def _add_question(self, question: RunEntry):
        """
        Add what the AI asks, a question of the program has buttons for its answers.
        """
        ui.label(say('It asks you')).classes('question-title')
        ui.label(RunWords.generate_line(question)).classes('question-text')
        if not question.answers:
            return

        with ui.element('div').classes('answer-line'):
            for answer in question.answers:
                Buttons.default(
                    say_finished(answer),
                    on_click=partial(
                        self.service.answer,
                        run=self.run,
                        question=question,
                        text=answer,
                    ),
                )

    def _add_driving(self, question: RunEntry | None):
        """
        Add what the AI does while the person drives and the field for what it should know then.
        """
        with ui.element('div').classes('driving'):
            if self.is_driven:
                ui.label(say('While you drive, the AI sees nothing')).classes('driving-title')
                for icon, text in (
                    ('article', say('When you give it back, it reads the page as you left it')),
                    ('schedule', say('The time stands still and the model is not asked')),
                    (
                        'arrow_selector_tool',
                        say('Sites see the usual mouse and typing of this profile'),
                    ),
                ):
                    with ui.element('div').classes('driving-line'):
                        ui.icon(f'sym_o_{icon}')
                        ui.label(text)
            else:
                ui.label(say('You took control')).classes('driving-title')
                ui.label(say('The AI waits until you give the browser back.'))
        if question:
            with ui.element('div').classes('question'):
                self._add_question(question)
        with ui.element('div').classes('know'):
            ui.label(say('What should it know?')).classes('know-title')
            self.message_field.render_note()
            ui.label(say('It reads this when you give the browser back.')).classes('hint')

    def _add_talk(self, question: RunEntry | None):
        """
        Add the field for the words to the AI that fits what the run does.
        """
        if self.run.is_page_taken or self.screen.is_taking:
            self._add_driving(question)
        elif question:
            with ui.element('div').classes('question'):
                self._add_question(question)
                self.message_field.render_answer()
        elif self.words.is_working(self.run):
            self.message_field.render_hint()
        elif self.run.verdict is Verdict.SUCCESS:
            self.message_field.render_next(say('Tell the AI what to do next'))
        else:
            self.message_field.render_next(say('Or tell the AI something and go on'))

    def _show_talk(self):
        """
        Show the field for the words to the AI, with its question or with what driving means.
        """
        run: AiRun = self.run
        question: RunEntry | None = self._find_question()
        mode: ScreenMode = self.screen.mode
        is_shown: bool = (
            self.service.is_last_try(run)
            and mode is not ScreenMode.HELD
        )
        state: tuple[object, ...] = (
            is_shown,
            self.is_driven,
            run.is_page_taken,
            question and question.created_at,
            self.words.is_working(run),
            run.verdict,
        )
        if not self._is_changed(part='talk', state=state):
            return

        self.talk_box.clear()
        self.talk_box.set_visibility(is_shown)
        if is_shown:
            with self.talk_box:
                self._add_talk(question)

    def _switch_details(self):
        """
        Show the details in place of the steps, or the steps again.
        """
        if not self.has_details:
            self._show_details()
            return

        self.has_details = False
        self._show_heading()

    def _pick_step(self, step: ShownStep | None):
        """
        Show the screenshot of a step in place of the live page.
        """
        if not self.is_driven:
            self.screen.show_step(step)

    def _show_now(self):
        """
        Show who works on the page after the person has taken it or given it back.
        """
        if not self.run or not self.box or self.box.is_deleted:
            return

        if not self.screen.step and self.steps.picked_index is not None:
            self.steps.pick(None)
        self._show_clock()
        self._show_buttons()
        self._show_talk()
        self._show_found()

    def _refresh_clock(self):
        """
        Show the time of a run that works.
        """
        if self.words.is_working(self.run):
            self._show_clock()

    def show(self, run: AiRun):
        """
        Show a run, call it again when something has changed there.
        """
        self.run = run
        self.screen.show(profile_id=run.profile_id, run=run)
        self.steps.show(run)
        self._show_now()
        self._show_about()
        self._show_reason()
        self._show_others()
        self._show_heading()
        self.plan_line.show(run.task_id)
        self.tries_line.show(run)
        self.trial_offer.show(run)
        if self.has_details:
            self.details.show(run)

    def _add_head(self, run: AiRun):
        """
        Add the title of the page with the state of the run and its buttons.
        """
        with ui.element('div').classes('page-header run-head'):
            Buttons.icon(
                icon='chevron_left',
                label=say('Back'),
                on_click=self.actions.go_back,
            )
            ui.label(run.profile_name).classes('page-title cut').props['title'] = run.profile_name
            with ui.element('div') as self.state_box:
                ui.element('span').classes('run-dot')
                self.state_label = ui.label().classes('cut')
            ui.element('div').classes('space')
            self.button_box = ui.element('div').classes('run-buttons')

    def _add_columns(self):
        """
        Add the page of the browser on the left and the words with the steps on the right.
        """
        with ui.element('div').classes('run-columns'):
            with ui.element('div').classes('run-left'):
                self.reason_box = ui.element('div').classes('run-reason')
                self.screen.render()
                self.found_box = ui.element('div').classes('run-found')
                self.more_box = ui.element('div').classes('run-more')
                self.others_box = ui.element('div').classes('run-others')
            with ui.element('div').classes('run-right'):
                self.talk_box = ui.element('div').classes('run-talk')
                with ui.element('div').classes('run-heading'):
                    self.heading = ui.label().classes('group-title')
                    self.switch_button = Buttons.link(
                        say('Details'),
                        on_click=self._switch_details,
                    )
                self.steps.render()
                self.details.render()

    def render(self, run: AiRun):
        """
        Add the page of a run to the current container.
        """
        self.shown_by_part = {}
        self.run = run
        self.message_field = MessageField(state=self.state, run=run)
        with ui.element('div').classes('run-sheet') as self.box:
            self._add_head(run)
            self.about_box = ui.element('div').classes('run-about')
            self.plan_line.render()
            self.tries_line.render()
            self.trial_offer.render()
            self._add_columns()
            ui.timer(REFRESH_INTERVAL_S, self._refresh_clock)
        self.show(run)
