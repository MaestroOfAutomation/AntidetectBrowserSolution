from collections.abc import Callable
from datetime import datetime, time, timedelta
from functools import partial
from math import ceil

from nicegui import ui
from nicegui.events import ValueChangeEventArguments

from antidetect.ai.structures import StartPlan
from antidetect.gui.constants import WEEK_DAY_TITLES
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say
from antidetect.gui.warm_up_costs import WarmUpCosts
from antidetect.gui.widgets import PropertySheet, Segments
from antidetect.structures import utc_now
from antidetect.warm_up.structures import WarmUpSchedule


class WarmUpTimes:
    """
    Row of the warm-up dialog with the days and the time of a schedule.
    """

    def __init__(
        self,
        schedule: WarmUpSchedule | None,
        costs: WarmUpCosts,
        on_change: Callable[[], object],
    ):
        self.costs: WarmUpCosts = costs
        self.on_change: Callable[[], object] = on_change
        self.is_planned: bool = schedule is not None
        self.plan: StartPlan = StartPlan(
            week_days=[0, 2, 4],
            max_delay_min=20,
        )
        if schedule:
            self.plan = schedule.plan
        self.box: ui.element | None = None
        self.week_label: ui.label | None = None
        self.next_label: ui.label | None = None

    def _describe_next(self) -> str:
        """
        Describe the next warm-up, for a group also when its last profile is done.
        """
        next_at: datetime | None = self.plan.model_copy(
            update={'max_delay_min': 0},
        ).find_next(utc_now())
        if not next_at:
            return say('Choose a day.')

        if self.costs.profile_count == 1:
            return say(
                'Next time: {moment} or up to {count} minutes later. ABS has to be open then.',
                moment=Formatter.at(next_at),
                count=self.plan.max_delay_min,
            )

        max_delay: timedelta = timedelta(minutes=self.plan.max_delay_min)

        return say(
            'Next time: {moment}, all are done within {count} hours. ABS has to be open then.',
            moment=Formatter.at(next_at),
            count=ceil((max_delay + self.costs.length) / timedelta(hours=1)),
        )

    def show(self):
        """
        Show the next warm-up of the plan and what a week of it costs.
        """
        self.box.set_visibility(self.is_planned)
        week_mb: float = self.costs.estimate_week_mb(self.plan)
        self.week_label.set_text(say(
            'About {traffic} of traffic a week',
            traffic=self.costs.describe_size(week_mb),
        ))
        self.week_label.set_visibility(week_mb > 0.0)
        self.next_label.set_text(self._describe_next())

    def _change(self):
        """
        Show the plan in the row and in the dialog.
        """
        self.show()
        self.on_change()

    def _pick(self, value: str):
        """
        Take a warm-up now or one by a plan.
        """
        self.is_planned = value == 'planned'
        self._change()

    def _set_day(self, week_day: int, event: ValueChangeEventArguments):
        """
        Add a day of the week or take it away.
        """
        week_days: set[int] = set(self.plan.week_days) - {week_day}
        if event.value:
            week_days.add(week_day)
        self.plan = self.plan.model_copy(update={'week_days': sorted(week_days)})
        self._change()

    def _set_time(self, event: ValueChangeEventArguments):
        """
        Take a time of the day, an empty field changes nothing.
        """
        if event.value:
            self.plan = self.plan.model_copy(
                update={'clock_times': [time.fromisoformat(event.value)]},
            )
            self._change()

    def render(self):
        """
        Add the row to the current sheet.
        """
        with PropertySheet.add_row(say('When')):
            Segments(
                titles={'now': say('Now'), 'planned': say('By schedule')},
                on_pick=self._pick,
                label=say('When'),
            ).render('planned' if self.is_planned else 'now')
            with ui.element('div').classes('warm-up-times') as self.box:
                with ui.element('div').classes('sheet-line toggles long'):
                    for week_day, title in enumerate(WEEK_DAY_TITLES):
                        ui.checkbox(
                            say(title),
                            value=week_day in self.plan.week_days,
                            on_change=partial(self._set_day, week_day),
                        ).props('dense')
                time_input: ui.input = ui.input(
                    value=f'{self.plan.clock_times[0]:%H:%M}',
                    on_change=self._set_time,
                )
                time_input.props('type=time outlined dense').classes('warm-up-clock')
                PropertySheet.name_control(control=time_input, title=say('Time of the day'))
                self.week_label = ui.label()
                self.next_label = ui.label().classes('hint')
        self.show()
