from collections.abc import Callable
from functools import partial

from nicegui import ui
from nicegui.events import ValueChangeEventArguments

from antidetect.ai.structures import StartPlan
from antidetect.gui.constants import WEEK_DAY_TITLES
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say
from antidetect.gui.state import GuiState
from antidetect.gui.structures import ScheduleLine
from antidetect.gui.warm_up_costs import WarmUpCosts
from antidetect.gui.widgets import Buttons
from antidetect.store import Store
from antidetect.warm_up.planner import WarmUpPlanner
from antidetect.warm_up.structures import WarmUpSchedule


class WarmUpSchedules:
    """
    Dialog with every planned warm-up, where a person turns one off or changes it.
    """

    def __init__(
        self,
        state: GuiState,
        open_wishes: Callable[[list[str]], None],
    ):
        self.state: GuiState = state
        self.store: Store = state.manager.store
        self.planner: WarmUpPlanner = state.warm_up_planner
        self.open_wishes: Callable[[list[str]], None] = open_wishes
        self.lines: list[ScheduleLine] | None = None
        self.dialog: ui.dialog | None = None
        self.box: ui.element | None = None

    @staticmethod
    def _describe_days(plan: StartPlan) -> str:
        """
        Describe the days and the time of a plan: 'Mon, Wed, Fri at 09:00', 'Every day at 09:00'.
        """
        clock_time: str = f'{plan.clock_times[0]:%H:%M}'
        if len(plan.week_days) == len(WEEK_DAY_TITLES):
            return say('Every day at {time}', time=clock_time)

        days: str = Formatter.join(
            say(WEEK_DAY_TITLES[week_day])
            for week_day in plan.week_days
        )

        return say('{days} at {time}', days=days, time=clock_time)

    def _generate_line(self, schedule: WarmUpSchedule) -> ScheduleLine | None:
        """
        Generate the line of a schedule, None when its profiles are deleted.
        """
        profile_ids: list[str] = [
            profile_id
            for profile_id in schedule.profile_ids
            if profile_id in self.store.profile_by_id
        ]
        if not profile_ids:
            return None

        next_text: str = say('Off')
        if schedule.next_at:
            next_text = say('Next time: {moment}', moment=Formatter.at(schedule.next_at))

        return ScheduleLine(
            schedule_id=schedule.schedule_id,
            profile_ids=profile_ids,
            names=Formatter.names([
                self.store.get_profile(profile_id).name
                for profile_id in profile_ids
            ]),
            times_text=self._describe_days(schedule.plan),
            next_text=next_text,
            week_mb=WarmUpCosts(
                wishes=schedule.request,
                profile_count=len(profile_ids),
            ).estimate_week_mb(schedule.plan),
            is_on=schedule.is_on,
        )

    def _switch(self, schedule_id: str, event: ValueChangeEventArguments):
        """
        Turn a schedule on or off.
        """
        self.planner.switch(schedule_id=schedule_id, is_on=event.value)
        self.state.mark_changed()

    def _change(self, profile_ids: list[str]):
        """
        Open the form of a schedule.
        """
        # Trap: a dialog of a handler belongs to its line and goes with it: 'self.box.clear()'.
        with self.dialog:
            self.open_wishes(profile_ids)

    def _add_line(self, line: ScheduleLine):
        """
        Add a schedule with its switch and the way to its form.
        """
        with ui.element('div').classes('schedule-line'):
            on_switch: ui.switch = ui.switch(
                value=line.is_on,
                on_change=partial(self._switch, line.schedule_id),
            ).props('dense')
            on_switch.props['aria-label'] = say('Warm up {names} by itself', names=line.names)
            with ui.element('div').classes('schedule-text'):
                ui.label(line.names).classes('name cut')
                ui.label(say(
                    '{times}, about {traffic} a week',
                    times=line.times_text,
                    traffic=WarmUpCosts.describe_size(line.week_mb),
                )).classes('hint')
                ui.label(line.next_text).classes('hint')
            Buttons.default(
                say('Change…'),
                on_click=partial(self._change, line.profile_ids),
            )

    def _refresh(self):
        """
        Show the schedules again when one of them has changed.
        """
        lines: list[ScheduleLine] = list(filter(
            None,
            map(self._generate_line, self.planner.schedules),
        ))
        if lines == self.lines:
            return

        self.lines = lines
        self.box.clear()
        with self.box:
            for line in lines:
                self._add_line(line)
            if not lines:
                ui.label(say(
                    'No profile warms up by itself. Choose “Warm up…” in the menu of a profile, '
                    'then “By schedule”.',
                )).classes('hint')
            week_mb: float = sum(line.week_mb for line in lines if line.is_on)
            if len(lines) > 1 and week_mb:
                ui.label(say(
                    'All together: about {traffic} of traffic a week',
                    traffic=WarmUpCosts.describe_size(week_mb),
                ))

    def show(self):
        """
        Show the schedules in a new dialog.
        """
        self.lines = None
        with ui.dialog() as self.dialog, ui.card().props('flat').classes('dialog wide'):
            ui.label(say('Planned warm-ups')).classes('dialog-title')
            self.box = ui.element('div').classes('schedules')
            ui.timer(0.5, self._refresh)
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Close'), on_click=self.dialog.close)
        self.dialog.on('hide', self.dialog.delete)
        self._refresh()
        self.dialog.open()
