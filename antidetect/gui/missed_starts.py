from collections.abc import Callable

from nicegui import ui

from antidetect.ai.start_planner import StartPlanner
from antidetect.ai.structures import AiTask, PlannedStart
from antidetect.ai.value_book import ValueBook
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Buttons, Toast


class MissedStarts:
    """
    Line above the tasks about planned starts that did not happen.
    """

    def __init__(
        self,
        state: GuiState,
        on_open: Callable[[str], object],
        on_edit: Callable[[AiTask], object],
    ):
        self.state: GuiState = state
        self.planner: StartPlanner = state.planner
        self.on_open: Callable[[str], object] = on_open
        self.on_edit: Callable[[AiTask], object] = on_edit
        self.bar: ui.element | None = None
        self.label: ui.label | None = None
        self.start_button: ui.button | None = None
        self.edit_button: ui.button | None = None

    @staticmethod
    def _generate_text(tasks: list[AiTask]) -> str:
        """
        Generate which tasks did not start and why.
        """
        if len(tasks) > 1:
            names: str = Formatter.names([
                Formatter.cut(text=task.title, limit=40)
                for task in tasks
            ])
            return say(
                '{count} tasks did not start by their schedule: {names}.',
                count=len(tasks),
                names=names,
            )

        title: str = Formatter.cut(text=tasks[0].title, limit=60)
        planned: PlannedStart = tasks[0].planned
        moment: str = Formatter.at(planned.missed_at)
        problem: str = say_finished(planned.problem)

        return say(
            '“{title}” did not start {moment}: {problem}.',
            title=title,
            moment=moment,
            problem=problem,
        )

    def show(self):
        """
        Show the starts that did not happen, if there are any.
        """
        tasks: list[AiTask] = self.planner.list_missed()
        self.bar.set_visibility(bool(tasks))
        if not tasks:
            return

        self.label.set_text(self._generate_text(tasks))
        # Trap: 6.2 saved 'I type it' for {price}, the task starts only after a save in the form.
        old_names: list[str] = ValueBook.list_old_found(tasks[0])
        is_old: bool = len(tasks) == 1 and bool(old_names)
        self.start_button.set_visibility(not is_old)
        self.edit_button.set_visibility(is_old)

    def _edit(self):
        """
        Show the form of the task that did not start.
        """
        tasks: list[AiTask] = self.planner.list_missed()
        if tasks:
            self.on_edit(tasks[0])

    async def _start(self):
        """
        Start the tasks now and show the last one that works, or the form of one that does not.
        """
        tasks: list[AiTask] = self.planner.list_missed()
        self.start_button.props('loading')
        try:
            problems: list[str] = await self.planner.start_missed(tasks)

        finally:
            self.start_button.props(remove='loading')
        if problems:
            with self.bar:
                Toast.error(problems[0])
        started: list[AiTask] = [
            task
            for task in tasks
            if not task.planned.missed_at
        ]
        if started:
            self.state.mark_changed()
            self.on_open(started[0].task_id)
        elif tasks:
            self.on_edit(tasks[0])
        self.show()

    def _leave(self):
        """
        Leave the starts that did not happen.
        """
        self.planner.forget_missed(self.planner.list_missed())
        self.show()

    def render(self):
        """
        Add the line to the current container.
        """
        with ui.element('div').classes('page-notice') as self.bar:
            self.label = ui.label()
            self.start_button = Buttons.link(say('Start now'), on_click=self._start)
            self.edit_button = Buttons.link(say('Open the task'), on_click=self._edit)
            Buttons.link(say('Skip'), on_click=self._leave)
        self.show()
