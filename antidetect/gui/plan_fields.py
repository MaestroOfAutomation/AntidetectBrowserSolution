import re
from datetime import datetime, time
from functools import partial

from nicegui import ui
from nicegui.events import ValueChangeEventArguments

from antidetect.ai.service import AiService, AiUnavailableError
from antidetect.ai.structures import AiTask, StartPlan
from antidetect.gui.constants import (
    PLAN_TIMES_PROBLEM,
    PLAN_TITLES,
    WEEK_DAY_TITLES,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.widgets import PropertySheet
from antidetect.structures import utc_now


class PlanFields:
    """
    Days and times when a task starts by itself.
    """

    def __init__(self, service: AiService):
        self.service: AiService = service
        self.task: AiTask = AiTask()
        self.time_input: ui.input | None = None
        self.delay_input: ui.number | None = None
        self.days_box: ui.element | None = None
        self.next_label: ui.label | None = None
        self.problem_label: ui.label | None = None

    def _find_problem(self) -> str:
        """
        Return why the task could not start now.
        """
        try:
            self.service.raise_if_unready(
                task=self.task,
                row_ids=self.task.row_ids,
            )

        except AiUnavailableError as error:
            return f'It could not start now: {error}.'

        return ''

    def _generate_next_text(self) -> str:
        """
        Generate the next start: 'Next start: tomorrow at 09:00, up to 20 min later.'.
        """
        plan: StartPlan = self.task.plan.model_copy(update={'max_delay_min': 0})
        next_at: datetime | None = plan.find_next(utc_now())
        if not next_at:
            return 'Choose a day.'

        delay: str = ''
        if self.task.plan.max_delay_min:
            delay = f' or up to {self.task.plan.max_delay_min} min later'

        return f'Next start: {Formatter.at(next_at)}{delay}. ABS has to be open then.'

    def show(self):
        """
        Show when the task starts by itself and what would stop it.
        """
        has_plan: bool = bool(self.task.plan.week_days) or self.days_box.visible
        self.time_input.set_visibility(has_plan)
        self.delay_input.set_visibility(has_plan)
        self.next_label.set_text(self._generate_next_text() if has_plan else '')
        self.problem_label.set_text(self._find_problem() if has_plan else '')

    def _change(self, changes: dict[str, object]):
        """
        Change when the task starts.
        """
        self.task.plan = self.task.plan.model_copy(update=changes)
        self.show()

    @staticmethod
    def _parse_times(text: str) -> list[time]:
        """
        Parse the times of a day: '18.30, 9:00' -> [time(9, 0), time(18, 30)].
        """
        times: set[time] = {
            datetime.strptime(part.replace('.', ':'), '%H:%M').time()
            for part in re.split(r'[\s,;]+', text.strip(' ,;'))
        }

        return sorted(times)

    def _find_times_problem(self, text: str | None) -> str | None:
        """
        Return why a text is no list of times.
        """
        try:
            self._parse_times(text or '')

        except ValueError:
            return PLAN_TIMES_PROBLEM

        return None

    def _set_times(self, event: ValueChangeEventArguments):
        """
        Remember the times, a half typed one changes nothing.
        """
        if not self._find_times_problem(event.value):
            self._change({'clock_times': self._parse_times(event.value)})

    def _show_times(self):
        """
        Show the times that count once the person has typed them.
        """
        self.time_input.set_value(
            ', '.join(f'{clock_time:%H:%M}' for clock_time in self.task.plan.clock_times),
        )

    def _set_delay(self, event: ValueChangeEventArguments):
        """
        Remember how much later than its time a start can come.
        """
        if event.value is not None and 0 <= event.value <= 180:
            self._change({'max_delay_min': int(event.value)})

    def _set_day(self, week_day: int, event: ValueChangeEventArguments):
        """
        Add a day of the week or take it away.
        """
        week_days: set[int] = set(self.task.plan.week_days) - {week_day}
        if event.value:
            week_days.add(week_day)
        self._change({'week_days': sorted(week_days)})

    def _show_days(self):
        """
        Show the days of the week to choose from.
        """
        self.days_box.clear()
        with self.days_box:
            for week_day, title in enumerate(WEEK_DAY_TITLES):
                ui.checkbox(
                    title,
                    value=week_day in self.task.plan.week_days,
                    on_change=partial(self._set_day, week_day),
                ).props('dense')

    def _pick_plan(self, event: ValueChangeEventArguments):
        """
        Start the task by hand only, every day or on some days.
        """
        week_days_by_choice: dict[str, list[int]] = {
            'never': [],
            'daily': list(range(7)),
            'days': list(range(5)),
        }
        self._change({'week_days': week_days_by_choice[event.value]})
        self.days_box.set_visibility(event.value == 'days')
        self._show_days()

    def render(self, task: AiTask):
        """
        Add the row of the plan to the current sheet.
        """
        self.task = task
        choice: str = 'never'
        if task.plan.week_days:
            choice = 'daily' if len(task.plan.week_days) == 7 else 'days'
        with PropertySheet.add_row('Schedule'):
            with ui.element('div').classes('typed-line plan-line'):
                plan_select: ui.select = ui.select(
                    PLAN_TITLES,
                    value=choice,
                    on_change=self._pick_plan,
                )
                PropertySheet.name_control(plan_select, 'When the task starts')
                self.time_input = ui.input(
                    prefix='at',
                    validation=self._find_times_problem,
                    on_change=self._set_times,
                )
                self.time_input.props('outlined dense autocomplete=off')
                PropertySheet.name_control(self.time_input, 'Times of the day')
                self.time_input.on('blur', self._show_times)
                self.delay_input = ui.number(
                    value=task.plan.max_delay_min,
                    min=0,
                    max=180,
                    format='%d',
                    prefix='up to',
                    suffix='min later',
                    on_change=self._set_delay,
                )
                self.delay_input.props('outlined dense').classes('plan-delay')
                PropertySheet.name_control(self.delay_input, 'Random delay in minutes')
            self.days_box = ui.element('div').classes('sheet-line toggles')
            self.days_box.set_visibility(choice == 'days')
            self.next_label = ui.label().classes('hint')
            self.problem_label = ui.label().classes('hint warn')
        self._show_days()
        self._show_times()
        self.show()
