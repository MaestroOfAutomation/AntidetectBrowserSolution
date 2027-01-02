from collections import defaultdict
from collections.abc import Callable
from functools import partial

from nicegui import ui

from antidetect.ai.service import AiService
from antidetect.ai.structures import AiRun
from antidetect.gui.ai_settings import ModelField
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say
from antidetect.gui.run_words import RunWords
from antidetect.gui.widgets import Buttons


class EarlierStarts:
    """
    List of all starts of a task with their outcomes, a press opens one.
    """

    def __init__(self, service: AiService, on_open: Callable[[AiRun], object]):
        self.service: AiService = service
        self.on_open: Callable[[AiRun], object] = on_open
        self.words: RunWords = RunWords(service)
        self.formatter: Formatter = Formatter()
        self.page_size: int = 50

    def _open(self, dialog: ui.dialog, run: AiRun):
        """
        Close the list and open the start of a run.
        """
        dialog.close()
        self.on_open(run)

    def _add_start(
        self,
        dialog: ui.dialog,
        runs: list[AiRun],
        cost_usd: float,
    ):
        """
        Add a start: '02.01.2027 09:00 · 8 success, 3 failed · $0.31'.
        """
        outcome: str = self.words.generate_outcomes(runs)
        look: str = self.words.determine_look(runs)
        if any(map(self.words.is_working, runs)):
            outcome = self.words.generate_progress(runs)
            look = 'muted'
        line: ui.element = ui.element('button').classes('start-line').props('type=button')
        line.on('click', partial(self._open, dialog, runs[0]))
        with line:
            ui.label(self.formatter.full_date(runs[0].created_at))
            ui.label(outcome).classes(f'cut {look}')
            cost: str = ModelField.format_cost(cost_usd) if cost_usd else ''
            ui.label(cost).classes('hint')

    def _add_page(
        self,
        dialog: ui.dialog,
        box: ui.element,
        batches: list[list[AiRun]],
        more_button: ui.button,
    ):
        """
        Add the next starts, a task with a schedule has thousands of them.
        """
        shown_count: int = len(box.default_slot.children)
        cost_by_batch: defaultdict[str, float] = defaultdict(float)
        for run in self.service.list_runs(batches[0][0].task_id):
            cost_by_batch[run.batch_id] += run.cost_usd
        with box:
            for runs in batches[shown_count:shown_count + self.page_size]:
                self._add_start(
                    dialog=dialog,
                    runs=runs,
                    cost_usd=cost_by_batch[runs[0].batch_id],
                )
        left_count: int = len(batches) - len(box.default_slot.children)
        more_button.set_visibility(left_count > 0)
        more_button.set_text(say('Show more, {count} left', count=left_count))

    def show(self, task_id: str):
        """
        Show the starts of a task, the newest first.
        """
        batches: list[list[AiRun]] = self.service.list_batches(task_id)
        if not batches:
            return

        with ui.dialog() as dialog, ui.card().props('flat').classes('dialog'):
            ui.label(say('Starts of the task')).classes('dialog-title')
            with ui.element('div').classes('start-lines'):
                box: ui.element = ui.element('div')
                more_button: ui.button = Buttons.link('')
            more_button.on_click(
                partial(self._add_page, dialog, box, batches, more_button),
            )
            with ui.element('div').classes('dialog-buttons'):
                Buttons.close(dialog.close)
        self._add_page(
            dialog=dialog,
            box=box,
            batches=batches,
            more_button=more_button,
        )
        dialog.on('hide', dialog.delete)
        dialog.open()
