from collections.abc import Callable
from datetime import timedelta

from nicegui import ui
from nicegui.events import ValueChangeEventArguments

from antidetect.ai.forecast import RunForecast
from antidetect.ai.service import AiService
from antidetect.ai.structures import AiRun, AiTask
from antidetect.gui.ai_settings import ModelField
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.run_words import RunWords
from antidetect.gui.widgets import Buttons, PropertySheet


class Fact:
    """
    Large words with a small explanation below them.
    """

    def __init__(self):
        self.box: ui.element | None = None
        self.title_label: ui.label | None = None
        self.words_line: ui.element | None = None
        self.text_label: ui.label | None = None

    def show(self, title: str, text: str, look: str = ''):
        """
        Show the words, a fact without them takes no place.
        """
        self.box.set_visibility(bool(title))
        self.title_label.set_text(title)
        self.title_label.classes(replace=f'fact-title {look}')
        self.text_label.set_text(text)

    def render(self) -> ui.element:
        """
        Add the fact to the current container and return the line of its large words.
        """
        with ui.element('div').classes('fact') as self.box:
            with ui.element('div').classes('fact-line') as line:
                self.title_label = ui.label().classes('fact-title')
            with ui.element('div').classes('fact-words hint') as self.words_line:
                self.text_label = ui.label()

        return line


class BatchFacts:
    """
    Counts, time and price of a start with the next start of its task.
    """

    def __init__(
        self,
        service: AiService,
        on_show_last: Callable[[], object],
        on_show_starts: Callable[[], object],
    ):
        self.service: AiService = service
        self.on_show_last: Callable[[], object] = on_show_last
        self.on_show_starts: Callable[[], object] = on_show_starts
        self.words: RunWords = RunWords(service)
        self.formatter: Formatter = Formatter()
        self.task_id: str = ''
        self.done_fact: Fact = Fact()
        self.time_fact: Fact = Fact()
        self.cost_fact: Fact = Fact()
        self.plan_fact: Fact = Fact()
        self.last_button: ui.button | None = None
        self.starts_button: ui.button | None = None
        self.plan_switch: ui.switch | None = None

    def _describe_left_time(self, runs: list[AiRun]) -> str:
        """
        Return how long the runs still take: 'About 6 min left', empty while nobody knows.
        """
        working_count: int = sum(
            self.words.is_working(run) and not run.needs_person
            for run in runs
        )
        is_paused: bool = any(self.service.find_pause(run) for run in runs)
        forecast: RunForecast = RunForecast(runs)
        if not forecast.is_known:
            forecast = RunForecast(self.service.list_runs(self.task_id))
        if not working_count or is_paused or not forecast.is_known:
            return ''

        left_s: float = forecast.calculate_time(
            count=working_count,
            parallel=self.service.task_by_id[self.task_id].parallel,
        )

        return Formatter.upper_start(
            say('{length} left', length=self.formatter.about(left_s)),
        )

    def _show_time(self, runs: list[AiRun], is_last: bool):
        """
        Show how long the runs still take or how long they took, an earlier start has its date.
        """
        if any(map(self.words.is_working, runs)):
            left: str = self._describe_left_time(runs)
            work: str = Formatter.upper_start(self.words.generate_work(runs))
            self.time_fact.show(
                title=left or work or say('Needs you'),
                text=work if left else '',
            )
            return

        length: timedelta = self.words.measure_work(runs)
        text: str = say(
            'started {moment}',
            moment=self.formatter.full_date(runs[0].created_at),
        )
        if is_last:
            text = say(
                'ended {moment}',
                moment=Formatter.lower_start(
                    self.formatter.ago(self.words.find_end(runs)),
                ),
            )
        self.time_fact.show(
            title=say(
                'Took {length}',
                length=Formatter.lower_start(self.formatter.duration(length)),
            ),
            text=text,
        )

    def _show_plan(self, task: AiTask):
        """
        Show when the task starts by itself, one that never did so has no such fact.
        """
        title: str = ''
        look: str = ''
        text: str = self.formatter.plan(task.plan) if task.plan.is_set else ''
        if task.planned.missed_at:
            look = 'warn'
            title = say(
                'Did not start {moment}',
                moment=self.formatter.at(task.planned.missed_at),
            )
        elif task.plan.is_set and not task.plan.is_on:
            look = 'muted'
            title = say('Schedule off')
        elif task.planned.next_at:
            title = Formatter.upper_start(
                self.formatter.at(task.planned.next_at),
            )
            text = say('next start · {plan}', plan=text)
        elif task.plan.is_on:
            title, text = text, ''
        refusal: str = ''
        if task.plan.is_on and not task.planned.missed_at:
            refusal = self.service.find_refusal(task)
        if refusal:
            look = 'warn'
            text = say(
                'It could not start now: {reason}.',
                reason=say_finished(refusal),
            )
        self.plan_fact.show(title=title, text=text, look=look)
        self.plan_switch.set_visibility(task.plan.is_set)
        if self.plan_switch.value is not task.plan.is_on:
            self.plan_switch.set_value(task.plan.is_on)

    def _switch_plan(self, event: ValueChangeEventArguments):
        """
        Turn the schedule of the task on or off.
        """
        task: AiTask | None = self.service.task_by_id.get(self.task_id)
        if task and task.plan.is_on is not event.value:
            self.service.switch_plan(task_id=self.task_id, is_on=event.value)

    def show(self, runs: list[AiRun], is_last: bool):
        """
        Show the facts about the runs of the last start or of an earlier one.
        """
        self.task_id = runs[0].task_id
        self.done_fact.show(
            title=self.words.generate_progress(runs),
            text=self.words.generate_outcomes(runs),
        )
        self._show_time(runs=runs, is_last=is_last)
        self.last_button.set_visibility(not is_last)
        start_count: int = len(self.service.list_batches(self.task_id))
        self.starts_button.set_visibility(start_count > 1)
        self.starts_button.set_text(say('task|{count} starts', count=start_count))
        cost_usd: float = self.service.calculate_cost(runs)
        self.cost_fact.show(
            title=ModelField.format_cost(cost_usd) if cost_usd else '',
            text=say('for the AI'),
        )
        self._show_plan(self.service.task_by_id[self.task_id])

    def render(self):
        """
        Add the facts to the current container.
        """
        with ui.element('div').classes('batch-facts'):
            self.done_fact.render()
            self.time_fact.render()
            with self.time_fact.words_line:
                self.last_button = Buttons.link(
                    say('Show the last one'),
                    on_click=self.on_show_last,
                )
                self.starts_button = Buttons.link('', on_click=self.on_show_starts)
            self.cost_fact.render()
            with self.plan_fact.render():
                self.plan_switch = ui.switch(on_change=self._switch_plan).props('dense')
                PropertySheet.name_control(self.plan_switch, say('Starts by itself'))
