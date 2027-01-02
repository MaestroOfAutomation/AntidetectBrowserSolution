from collections.abc import Callable
from functools import partial

from nicegui import ui

from antidetect.ai.service import AiService
from antidetect.ai.structures import AiRun, AiTask, Verdict
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say
from antidetect.gui.run_words import RunWords
from antidetect.gui.structures import TaskActions
from antidetect.gui.widgets import Buttons


class TaskHeader:
    """
    Name of a task with the one button that fits its start now, the rest is in the menu.
    """

    def __init__(self, service: AiService, actions: TaskActions):
        self.service: AiService = service
        self.actions: TaskActions = actions
        self.words: RunWords = RunWords(service)
        self.formatter: Formatter = Formatter()
        self.main_action: Callable[[], object] = actions.start_all
        self.title_label: ui.label | None = None
        self.earlier_label: ui.label | None = None
        self.last_button: ui.button | None = None
        self.stop_button: ui.button | None = None
        self.main_button: ui.button | None = None
        self.item_by_name: dict[str, ui.menu_item] = {}
        self.section_by_name: dict[str, ui.item_section] = {}

    @staticmethod
    def _generate_start_title(task: AiTask) -> str:
        """
        Generate the words that start the whole task: 'Start 12 runs'.
        """
        count: int = len(task.row_ids)

        return say('Start {count} runs', count=count) if count > 1 else say('Start')

    def _list_retries(self, runs: list[AiRun]) -> list[AiRun]:
        """
        Return the failed and the stopped runs that can try again, the unclear ones are others.
        """
        return [
            run
            for run in filter(self.service.can_try_again, runs)
            if run.verdict is not Verdict.UNCLEAR or run.is_cut_short
        ]

    def _choose_main(
        self,
        task: AiTask,
        runs: list[AiRun],
    ) -> tuple[str, Callable[[], object]]:
        """
        Choose between the other runs of a trial, another try and a new start.
        """
        waiting_count: int = len(self.service.list_waiting_rows(runs[0]))
        if waiting_count:
            return (
                say('Start the other {count}', count=waiting_count),
                self.actions.start_waiting,
            )

        retry_runs: list[AiRun] = self._list_retries(runs)
        if not retry_runs:
            return self._generate_start_title(task), self.actions.start_all

        title: str = say('Try {count} again', count=len(retry_runs))
        if len(retry_runs) == 1:
            title = say('Try again')
        elif all(run.verdict is Verdict.FAILED for run in retry_runs):
            title = say('Try {count} failed again', count=len(retry_runs))

        return title, partial(self.actions.try_again, retry_runs)

    def _press_main(self) -> object:
        """
        Do what the main button says now.
        """
        return self.main_action()

    def show(self, runs: list[AiRun], is_last: bool):
        """
        Show the buttons that fit the runs of a start.
        """
        task: AiTask = self.service.task_by_id[runs[0].task_id]
        title: str = Formatter.cut(text=task.title, limit=200)
        self.title_label.set_text(title)
        self.earlier_label.set_visibility(not is_last)
        self.earlier_label.set_text(
            say(
                'started {moment}',
                moment=self.formatter.full_date(runs[0].created_at),
            ),
        )
        self.last_button.set_visibility(not is_last)
        is_working: bool = any(map(self.words.is_working, runs))
        main_title, self.main_action = self._choose_main(task=task, runs=runs)
        is_start: bool = self.main_action == self.actions.start_all
        self.stop_button.set_visibility(is_working)
        self.main_button.set_text(main_title)
        has_main: bool = is_last or not is_start
        self.main_button.set_visibility(has_main and not is_working)
        row_count: int = len(task.row_ids)
        unclear_count: int = sum(
            run.verdict is Verdict.UNCLEAR and not run.is_cut_short
            for run in filter(self.service.can_try_again, runs)
        )
        is_shown_by_name: dict[str, bool] = {
            'start': not (is_last and is_start and not is_working),
            'trial': row_count > 1,
            'unclear': not is_working and unclear_count > 0,
            'export': not all(map(self.words.is_working, runs)),
        }
        for name, is_shown in is_shown_by_name.items():
            self.item_by_name[name].set_visibility(is_shown)
        self.section_by_name['start'].set_text(self._generate_start_title(task))
        self.section_by_name['unclear'].set_text(
            say('Try {count} unclear again…', count=unclear_count),
        )

    def render(self):
        """
        Add the header to the current container.
        """
        items: list[tuple[str, str, Callable[[], object]] | None] = [
            ('start', say('Start'), self.actions.start_all),
            ('trial', say('Try one first'), self.actions.start_trial),
            ('unclear', '', self.actions.try_unclear),
            None,
            ('starts', say('Earlier starts…'), self.actions.show_starts),
            ('results', say('Results'), self.actions.show_results),
            ('export', say('Export the results…'), self.actions.export),
            None,
            ('share', say('Share…'), self.actions.share),
            ('script', say('Start from a script…'), self.actions.show_script),
            None,
            ('delete_runs', say('Delete these runs…'), self.actions.delete_runs),
            ('delete_task', say('Delete the task…'), self.actions.delete_task),
        ]
        with ui.element('div').classes('page-header'):
            back_button: ui.button = Buttons.icon(
                icon='chevron_left',
                label=say('All tasks'),
                on_click=self.actions.go_back,
            )
            back_button.classes('back')
            self.title_label = ui.label().classes('page-title cut')
            self.earlier_label = ui.label().classes('hint')
            self.last_button = Buttons.link(
                say('Show the last one'),
                on_click=self.actions.show_last,
            )
            ui.element('div').classes('space')
            self.stop_button = Buttons.default(
                say('Stop all'),
                on_click=self.actions.stop_all,
                icon='stop',
            )
            self.main_button = Buttons.primary('', on_click=self._press_main)
            Buttons.quiet(say('Edit task'), on_click=self.actions.edit)
            with Buttons.icon(icon='more_vert', label=say('More actions')), ui.menu():
                for item in items:
                    if not item:
                        ui.separator()
                        continue

                    name, title, on_click = item
                    self.item_by_name[name] = ui.menu_item(on_click=on_click)
                    with self.item_by_name[name]:
                        self.section_by_name[name] = ui.item_section(title)
            for name in ('delete_runs', 'delete_task'):
                self.item_by_name[name].classes('bad')
