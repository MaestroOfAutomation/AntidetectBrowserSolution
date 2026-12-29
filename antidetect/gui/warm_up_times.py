from collections.abc import Callable
from datetime import datetime, time
from functools import partial

from nicegui import ui
from nicegui.events import ValueChangeEventArguments

from antidetect.ai.structures import StartPlan
from antidetect.gui.constants import WEEK_DAY_TITLES
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say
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
        on_change: Callable[[], object],
    ):
        self.on_change: Callable[[], object] = on_change
        self.is_planned: bool = schedule is not None
        self.plan: StartPlan = StartPlan(
            week_days=list(range(7)),
            max_delay_min=20,
        )
        if schedule:
            self.plan = schedule.plan
        self.box: ui.element | None = None
        self.next_label: ui.label | None = None

    def _show(self):
        """
        Show the next warm-up of the plan.
        """
        self.box.set_visibility(self.is_planned)
        next_at: datetime | None = self.plan.model_copy(
            update={'max_delay_min': 0},
        ).find_next(utc_now())
        text: str = say('Choose a day.')
        if next_at:
            text = say(
                'Next time: {moment} or up to {count} minutes later. ABS has to be open then.',
                moment=Formatter.at(next_at),
                count=self.plan.max_delay_min,
            )
        self.next_label.set_text(text)

    def _change(self):
        """
        Show the plan in the row and in the dialog.
        """
        self._show()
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
                self.next_label = ui.label().classes('hint')
        self._show()
