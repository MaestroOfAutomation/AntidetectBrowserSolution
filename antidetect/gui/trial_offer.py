from collections.abc import Callable
from datetime import timedelta

from nicegui import ui

from antidetect.ai.constants import ACTIVE_STATUSES
from antidetect.ai.forecast import RunForecast
from antidetect.ai.service import AiService
from antidetect.ai.structures import AiRun, RunStatus, Verdict
from antidetect.gui.ai_settings import ModelField
from antidetect.gui.constants import TRIAL_FAILED_TEXT
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say
from antidetect.gui.widgets import Buttons


class TrialOffer:
    """
    Offer to start the other runs of a start once the first one has ended.
    """

    def __init__(self, service: AiService, on_start: Callable[[], object]):
        self.service: AiService = service
        self.on_start: Callable[[], object] = on_start
        self.formatter: Formatter = Formatter()
        self.shown_texts: tuple[str, str] | None = None
        self.box: ui.element | None = None
        self.start_button: ui.button | None = None

    def _generate_title(self, run: AiRun, count: int) -> str:
        """
        Generate the title of the button: 'Start the other 29: about $0.03, 4 min'.
        """
        forecast: RunForecast = RunForecast([run])
        if not forecast.is_known:
            return say('Start the other {count}', count=count)

        parallel: int = self.service.task_by_id[run.task_id].parallel
        seconds: float = forecast.calculate_time(count=count, parallel=parallel)
        cost_usd: float = forecast.calculate_cost(count)
        if not cost_usd:
            return say(
                'Start the other {count}: {duration}',
                count=count,
                duration=self.formatter.about(seconds),
            )

        return say(
            'Start the other {count}: about {cost}, {duration}',
            count=count,
            cost=ModelField.format_cost(cost_usd),
            duration=Formatter.lower_start(
                self.formatter.duration(timedelta(seconds=seconds)),
            ),
        )

    @staticmethod
    def _generate_text(run: AiRun) -> str:
        """
        Generate what the first run has shown: 'It works: 23 s, $0.001.'.
        """
        is_checked: bool = bool(run.verdict) or run.status is not RunStatus.DONE
        if run.status in ACTIVE_STATUSES or not is_checked:
            return say('The others wait for this run.')

        if run.verdict is not Verdict.SUCCESS:
            return say(TRIAL_FAILED_TEXT)

        parts: list[str] = [say('{seconds} s', seconds=f'{run.duration_s:.0f}')]
        if run.cost_usd:
            parts.append(ModelField.format_cost(run.cost_usd))

        return say('It works: {items}.', items=Formatter.join(parts))

    def show(self, run: AiRun):
        """
        Show the offer while rows wait for the run.
        """
        count: int = len(self.service.list_waiting_rows(run))
        text: str = self._generate_text(run)
        title: str = self._generate_title(run=run, count=count)
        self.box.set_visibility(bool(count))
        # Trap: the click on a button that is drawn again between 'mousedown' and 'mouseup' is lost.
        if (text, title) == self.shown_texts:
            return

        self.shown_texts = (text, title)
        self.box.clear()
        add_button: Callable[..., ui.button] = Buttons.default
        if run.verdict is Verdict.SUCCESS:
            add_button = Buttons.primary
        with self.box:
            ui.label(text).classes('space')
            self.start_button = add_button(title, on_click=self.on_start)

    def render(self):
        """
        Add the offer to the current container.
        """
        self.shown_texts = None
        self.box = ui.element('div').classes('run-offer')
