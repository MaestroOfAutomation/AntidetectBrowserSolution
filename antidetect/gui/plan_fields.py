import re
from datetime import datetime, time
from functools import partial

from nicegui import ui
from nicegui.events import ValueChangeEventArguments

from antidetect.ai.service import AiService, AiUnavailableError
from antidetect.ai.structures import AiTask, StartPlan
from antidetect.gui.constants import (
    CLOCK_TIME_PATTERN,
    INTERVAL_MIN_BY_PLAN,
    PLAN_HOURS_PROBLEM,
    PLAN_TIMES_PROBLEM,
    PLAN_TITLES,
    WEEK_DAY_TITLES,
    WEEK_DAYS_BY_PLAN,
    WHOLE_DAY_TEXT,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished, say_titles
from antidetect.gui.widgets import Buttons, PropertySheet
from antidetect.structures import utc_now


class PlanFields:
    """
    Days and times when a task starts by itself.
    """

    def __init__(self, service: AiService):
        self.service: AiService = service
        self.formatter: Formatter = Formatter()
        self.task: AiTask = AiTask()
        self.choice: str = 'daily'
        self.is_open: bool = False
        self.plan_switch: ui.switch | None = None
        self.words_label: ui.label | None = None
        self.change_button: ui.button | None = None
        self.fields_box: ui.element | None = None
        self.time_input: ui.input | None = None
        self.interval_input: ui.number | None = None
        self.delay_input: ui.number | None = None
        self.days_box: ui.element | None = None
        self.hours_input: ui.input | None = None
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
            return say(
                'It could not start now: {reason}.',
                reason=say_finished(str(error)),
            )

        return ''

    def _find_saved_start(self) -> datetime | None:
        """
        Return the next start of a saved plan with an interval, it is counted from the last one.
        """
        saved: AiTask | None = self.service.task_by_id.get(self.task.task_id)
        if not self.task.plan.interval_min or not saved:
            return None

        return saved.planned.next_at if saved.plan == self.task.plan else None

    def _generate_next_text(self) -> str:
        """
        Generate the next start: 'Next start: tomorrow at 09:00, up to 20 min later.'.
        """
        next_at: datetime | None = self._find_saved_start()
        delay_min: int = 0
        if not next_at:
            plan: StartPlan = self.task.plan.model_copy(update={'max_delay_min': 0})
            next_at = plan.find_next(utc_now())
            delay_min = self.task.plan.max_delay_min
        if not next_at:
            return say('Choose a day.')

        if delay_min:
            return say(
                'Next start: {moment} or up to {delay_min} min later. ABS has to be open then.',
                moment=Formatter.at(next_at),
                delay_min=delay_min,
            )

        return say(
            'Next start: {moment}. ABS has to be open then.',
            moment=Formatter.at(next_at),
        )

    def show(self):
        """
        Show when the task starts by itself and what would stop it.
        """
        plan: StartPlan = self.task.plan
        is_on: bool = self.plan_switch.value
        has_interval: bool = self.choice in INTERVAL_MIN_BY_PLAN
        self.words_label.set_text(
            self.formatter.plan(plan) if is_on else say('Starts by hand'),
        )
        self.change_button.set_visibility(is_on)
        self.change_button.set_text(say('Done') if self.is_open else say('Change'))
        self.change_button.props['aria-expanded'] = str(self.is_open).lower()
        self.fields_box.set_visibility(is_on and self.is_open)
        self.time_input.set_visibility(not has_interval)
        self.interval_input.set_visibility(has_interval)
        self.days_box.set_visibility(has_interval or self.choice == 'days')
        self.hours_input.set_visibility(has_interval)
        self.problem_label.set_text(self._find_problem() if is_on else '')
        self.next_label.set_text(self._generate_next_text() if is_on else '')

    def _change(self, changes: dict[str, object]):
        """
        Change when the task starts.
        """
        self.task.plan = self.task.plan.model_copy(update=changes)
        self.show()

    @staticmethod
    def _parse_time(text: str) -> time:
        """
        Parse a time of the day: '9 pm', '21', '21.00' and '2100' -> time(21, 0).
        """
        time_match: re.Match[str] | None = CLOCK_TIME_PATTERN.fullmatch(
            text.strip(),
        )
        if not time_match:
            raise ValueError(f'No time: {text}')

        hour: int = int(time_match['hour'])
        half: str = (time_match['half'] or '').lower()
        if half and not 1 <= hour <= 12:
            raise ValueError(f'No time: {text}')

        if half:
            hour = hour % 12 + (12 if half == 'p' else 0)

        return time(hour, int(time_match['minute'] or 0))

    def _parse_times(self, text: str) -> list[time]:
        """
        Parse the times of a day: '6:30 pm, 9:00' -> [time(9, 0), time(18, 30)].
        """
        parts: list[str] = re.split(r'\s*[,;]\s*|\s+(?=\d)', text.strip(' ,;'))

        return sorted(set(map(self._parse_time, parts)))

    def _find_times_problem(self, text: str | None) -> str | None:
        """
        Return why a text is no list of times.
        """
        try:
            self._parse_times(text or '')

        except ValueError:
            return say(PLAN_TIMES_PROBLEM)

        return None

    def _set_times(self, event: ValueChangeEventArguments):
        """
        Remember the times, an unclear one changes nothing.
        """
        if not self._find_times_problem(event.value):
            self._change({'clock_times': self._parse_times(event.value)})

    def _show_times(self):
        """
        Show the times that count once the person has typed them, unclear ones stay as they are.
        """
        if self.time_input.value and self.time_input.error:
            return

        self.time_input.set_value(
            ', '.join(f'{clock_time:%H:%M}' for clock_time in self.task.plan.clock_times),
        )

    def _set_interval(self, event: ValueChangeEventArguments):
        """
        Remember how many minutes or hours are between two starts.
        """
        if event.value is not None and 1 <= event.value <= 999:
            unit_min: int = 60 if self.choice == 'hours' else 1
            self._change({'interval_min': int(event.value) * unit_min})

    def _parse_hours(self, text: str) -> tuple[time, time]:
        """
        Parse the hours of a day: '9-24:00' -> (time(9, 0), time(23, 59)), '' is all of it.
        """
        text = re.sub(r'(?<![\d:.])24([:.]?00)?$', '23:59', text.strip())
        first_text, last_text = re.split(r'[-–—]', text or WHOLE_DAY_TEXT)

        return self._parse_time(first_text), self._parse_time(last_text)

    def _find_hours_problem(self, text: str | None) -> str | None:
        """
        Return why a text is no pair of times.
        """
        try:
            self._parse_hours(text or '')

        except ValueError:
            return say(PLAN_HOURS_PROBLEM)

        return None

    def _set_hours(self, event: ValueChangeEventArguments):
        """
        Remember the hours of a day for the starts, unclear ones change nothing.
        """
        if self._find_hours_problem(event.value):
            return

        first_time, last_time = self._parse_hours(event.value or '')
        self._change({'first_time': first_time, 'last_time': last_time})

    def _show_hours(self):
        """
        Show the hours that count once the person has typed them, unclear ones stay as they are.
        """
        if self.hours_input.error:
            return

        plan: StartPlan = self.task.plan
        text: str = f'{plan.first_time:%H:%M}–{plan.last_time:%H:%M}'
        self.hours_input.set_value('' if text == WHOLE_DAY_TEXT else text)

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
                    say(title),
                    value=week_day in self.task.plan.week_days,
                    on_change=partial(self._set_day, week_day),
                ).props('dense')

    def _show_interval(self):
        """
        Show the interval in minutes or in hours.
        """
        minutes: int = self.task.plan.interval_min
        is_in_hours: bool = self.choice == 'hours'
        self.interval_input.props['suffix'] = say('h') if is_in_hours else say('min')
        self.interval_input.set_value(minutes // 60 if is_in_hours else minutes)

    def _pick_plan(self, event: ValueChangeEventArguments):
        """
        Start the task after an interval, every day or on some days.
        """
        self.choice = event.value
        self._change({
            'week_days': list(WEEK_DAYS_BY_PLAN[self.choice]),
            'interval_min': INTERVAL_MIN_BY_PLAN.get(self.choice, 0),
        })
        self._show_interval()
        self._show_days()

    def _switch(self, event: ValueChangeEventArguments):
        """
        Turn the plan on or off, the days and times of the last one come back.
        """
        is_first: bool = not self.task.plan.is_set
        self.is_open = event.value and is_first
        self.task.plan = self.task.plan.switch(is_on=event.value)
        self._show_days()
        self.show()

    def _toggle(self):
        """
        Show or hide the fields of the days and times.
        """
        self.is_open = not self.is_open
        self.show()

    def _determine_choice(self, plan: StartPlan) -> str:
        """
        Return the kind of a plan: 90 minutes are 'minutes', 120 are 'hours'.
        """
        if plan.interval_min:
            return 'minutes' if plan.interval_min % 60 else 'hours'

        return 'days' if self.formatter.plan_days(plan) else 'daily'

    def render(self, task: AiTask):
        """
        Add the row of the plan to the current sheet.
        """
        self.task = task
        self.choice = self._determine_choice(task.plan)
        self.is_open = False
        with PropertySheet.add_row(say('Schedule')):
            with ui.element('div').classes('sheet-line words-line'):
                self.plan_switch = ui.switch(
                    value=task.plan.is_on,
                    on_change=self._switch,
                ).props('dense')
                PropertySheet.name_control(self.plan_switch, say('Starts by itself'))
                self.words_label = ui.label().classes('words')
                self.change_button = Buttons.link(
                    say('Change'),
                    on_click=self._toggle,
                )
            with ui.element('div').classes('plan-fields') as self.fields_box:
                with ui.element('div').classes('typed-line plan-line'):
                    plan_select: ui.select = ui.select(
                        say_titles(PLAN_TITLES),
                        value=self.choice,
                        on_change=self._pick_plan,
                    )
                    PropertySheet.name_control(plan_select, say('When the task starts'))
                    self.time_input = ui.input(
                        prefix=say('before a time|at'),
                        validation=self._find_times_problem,
                        on_change=self._set_times,
                    )
                    self.time_input.props('outlined dense autocomplete=off')
                    PropertySheet.name_control(self.time_input, say('Times of the day'))
                    self.time_input.on('blur', self._show_times)
                    self.interval_input = ui.number(
                        min=1,
                        max=999,
                        format='%d',
                        prefix=say('before a number of minutes|every'),
                        on_change=self._set_interval,
                    )
                    self.interval_input.props('outlined dense').classes('plan-interval')
                    PropertySheet.name_control(
                        self.interval_input,
                        say('Time between the starts'),
                    )
                    self.delay_input = ui.number(
                        value=task.plan.max_delay_min,
                        min=0,
                        max=180,
                        format='%d',
                        prefix=say('up to'),
                        suffix=say('min later'),
                        on_change=self._set_delay,
                    )
                    self.delay_input.props('outlined dense').classes('plan-delay')
                    PropertySheet.name_control(self.delay_input, say('Random delay in minutes'))
                with ui.element('div').classes('plan-days'):
                    self.days_box = ui.element('div').classes('sheet-line toggles')
                    self.hours_input = ui.input(
                        placeholder=say('All day, or 09:00–21:00'),
                        validation=self._find_hours_problem,
                        on_change=self._set_hours,
                    )
                    self.hours_input.props('outlined dense autocomplete=off')
                    PropertySheet.name_control(self.hours_input, say('Hours of the day'))
                    self.hours_input.on('blur', self._show_hours)
            self.next_label = ui.label().classes('hint')
            self.problem_label = ui.label().classes('hint warn')
        self._show_days()
        self._show_times()
        self._show_interval()
        self._show_hours()
        self.show()


class PlanLine:
    """
    Schedule of a task in one line with its switch, for the page of the task.
    """

    def __init__(self, service: AiService):
        self.service: AiService = service
        self.formatter: Formatter = Formatter()
        self.task_id: str = ''
        self.shown_plan: StartPlan | None = None
        self.box: ui.element | None = None
        self.label: ui.label | None = None
        self.plan_switch: ui.switch | None = None

    def _switch(self, event: ValueChangeEventArguments):
        """
        Turn the schedule of the task on or off.
        """
        task: AiTask | None = self.service.task_by_id.get(self.task_id)
        if task and task.plan.is_on is not event.value:
            self.service.switch_plan(task_id=self.task_id, is_on=event.value)

    def show(self, task_id: str):
        """
        Show when a task starts by itself, one that never did so has no line.
        """
        plan: StartPlan = self.service.task_by_id[task_id].plan
        self.box.set_visibility(plan.is_set)
        if task_id == self.task_id and plan == self.shown_plan:
            return

        self.task_id = task_id
        self.shown_plan = plan
        self.label.set_text(self.formatter.plan(plan) if plan.is_set else '')
        self.label.classes(replace='' if plan.is_on else 'muted')
        self.plan_switch.set_value(plan.is_on)

    def render(self):
        """
        Add the line to the current container.
        """
        self.task_id = ''
        with ui.element('div').classes('run-offer same plan-state') as self.box:
            self.label = ui.label()
            self.plan_switch = ui.switch(on_change=self._switch).props('dense')
            PropertySheet.name_control(self.plan_switch, say('Starts by itself'))
