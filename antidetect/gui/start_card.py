from collections.abc import Callable, Sequence
from functools import partial

from nicegui import ui

from antidetect.ai.forecast import RunForecast
from antidetect.ai.service import AiService
from antidetect.ai.structures import AiTask
from antidetect.constants import NEW_PROFILE_ID
from antidetect.gui.ai_settings import ModelField
from antidetect.gui.batch_facts import Fact
from antidetect.gui.constants import SHOWN_RUN_COUNT, TRIAL_HINT
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.state import GuiState
from antidetect.gui.structures import StartRow
from antidetect.gui.widgets import Buttons
from antidetect.profile_color import ProfileColors
from antidetect.store import Store
from antidetect.structures import Profile, Settings, utc_now


class StartCard:
    """
    Card of a start with its runs, the price, the time and the buttons.
    """

    def __init__(
        self,
        state: GuiState,
        on_start: Callable[..., object],
        on_include: Callable[[], object],
        on_choose_ai: Callable[[], object],
        on_stop_download: Callable[[], object],
    ):
        self.service: AiService = state.ai
        self.on_start: Callable[..., object] = on_start
        self.on_include: Callable[[], object] = on_include
        self.on_choose_ai: Callable[[], object] = on_choose_ai
        self.on_stop_download: Callable[[], object] = on_stop_download
        self.formatter: Formatter = Formatter()
        self.colors: ProfileColors = ProfileColors()
        self.price_fact: Fact = Fact()
        self.time_fact: Fact = Fact()
        self.limit_fact: Fact = Fact()
        self.short_count: int = 10
        self.is_whole: bool = False
        self.shown_rows: list[StartRow] | None = None
        self.title_label: ui.label | None = None
        self.who_label: ui.label | None = None
        self.rows_box: ui.element | None = None
        self.rest_button: ui.button | None = None
        self.forecast_label: ui.label | None = None
        self.start_button: ui.button | None = None
        self.trial_button: ui.button | None = None
        self.plan_label: ui.label | None = None
        self.ai_label: ui.label | None = None
        self.refusal_label: ui.label | None = None
        self.left_out_box: ui.element | None = None
        self.left_out_label: ui.label | None = None
        self.download_box: ui.element | None = None
        self.download_label: ui.label | None = None

    def _generate_rows(
        self,
        row_ids: Sequence[str],
        texts: Sequence[str],
    ) -> list[StartRow]:
        """
        Generate a line for each run: 'Shop DE 1' gets 'Round steel watch'.
        """
        store: Store = self.service.manager.store
        rows: list[StartRow] = []
        for row_id, text in zip(row_ids, texts, strict=True):
            profile: Profile | None = store.profile_by_id.get(row_id)
            number: str = row_id.removeprefix(f'{NEW_PROFILE_ID}-')
            rows.append(
                StartRow(
                    name=profile.name if profile else say('New {number}', number=number),
                    color=self.colors.determine_hex(profile) if profile else '',
                    text=text,
                ),
            )

        return rows

    def _show_rows(self, rows: list[StartRow]):
        """
        Show which profile gets what, the rest of many lines waits under its number.
        """
        if rows == self.shown_rows:
            return

        self.shown_rows = rows
        count: int = len(rows)
        # Workaround: Chrome on macOS shows no scrollbar until the list moves.
        is_short: bool = not self.is_whole and count > self.short_count + 2
        self.rest_button.set_visibility(is_short)
        self.rest_button.set_text(
            say('and {count} more', count=count - self.short_count),
        )
        self.title_label.set_text(
            say('{count} runs', count=count) if count else say('No profiles chosen'),
        )
        has_texts: bool = any(row.text for row in rows)
        self.who_label.set_visibility(has_texts)
        self.rows_box.classes(
            add='' if has_texts else 'only-names',
            remove='only-names' if has_texts else '',
        )
        self.rows_box.clear()
        self.rows_box.set_visibility(count > 0)
        with self.rows_box:
            for row in rows[:self.short_count if is_short else SHOWN_RUN_COUNT]:
                with ui.element('div').classes('start-row'):
                    ui.element('i').classes('run-color').style(
                        f'background: {row.color or "var(--line-control)"}',
                    )
                    ui.label(row.name).classes('cut')
                    if has_texts:
                        ui.label(row.text).classes('cut muted')
            if count > SHOWN_RUN_COUNT and not is_short:
                ui.label(
                    say('and {count} more', count=count - SHOWN_RUN_COUNT),
                ).classes('hint')

    def _show_rest(self):
        """
        Show the lines of all runs.
        """
        rows: list[StartRow] = self.shown_rows or []
        self.is_whole = True
        self.shown_rows = None
        self._show_rows(rows)

    def _show_price(self, forecast: RunForecast, count: int):
        """
        Show what the start costs about, by the earlier runs with the same model.
        """
        cost_usd: float = forecast.calculate_cost(count)
        if not cost_usd:
            self.price_fact.show(
                title=say('Price unknown'),
                text=say('this AI does not tell it'),
            )
            return

        each: str = ModelField.format_cost(forecast.calculate_cost(1))
        self.price_fact.show(
            title=say('About {cost}', cost=ModelField.format_cost(cost_usd)),
            text=say('{cost} a run so far', cost=each),
        )

    def _show_facts(self, task: AiTask, count: int):
        """
        Show the price, the time and the limit of the start, nothing is made up without runs.
        """
        forecast: RunForecast = RunForecast([
            run
            for run in self.service.list_runs(task.task_id)
            if run.model == task.model
        ])
        is_known: bool = forecast.is_known and count > 0
        self.forecast_label.set_visibility(not is_known)
        self.price_fact.box.set_visibility(is_known)
        self.time_fact.box.set_visibility(is_known)
        if is_known:
            self._show_price(forecast=forecast, count=count)
            length_s: float = forecast.calculate_time(
                count=count,
                parallel=task.parallel,
            )
            self.time_fact.show(
                title=Formatter.upper_start(self.formatter.about(length_s)),
                text=say('{count} at once', count=min(task.parallel, count)),
            )
        if task.start_limit_usd:
            cost: str = ModelField.format_cost(task.start_limit_usd)
            self.limit_fact.show(
                title=say('Stops at {cost}', cost=cost),
                text=say('the whole start'),
            )
            return

        settings: Settings = self.service.manager.store.settings
        run_cost: str = ModelField.format_cost(settings.ai_max_cost_usd)
        self.limit_fact.show(
            title=say('Asks after {cost}', cost=run_cost),
            text=say('each run'),
        )

    def _generate_plan_text(self, task: AiTask) -> str:
        """
        Generate what the schedule does besides the button, empty without a schedule.
        """
        saved: AiTask | None = self.service.task_by_id.get(task.task_id)
        next_at = task.plan.find_next(utc_now())
        if saved and saved.plan == task.plan:
            next_at = saved.planned.next_at or next_at
        if not task.plan.is_on or not next_at:
            return ''

        return say(
            'Starts now. The next one by itself: {moment}',
            moment=Formatter.at(next_at),
        )

    def show(
        self,
        task: AiTask,
        row_ids: Sequence[str],
        texts: Sequence[str],
        start_title: str,
    ):
        """
        Show what the next start of a task does.
        """
        count: int = len(row_ids)
        self._show_rows(self._generate_rows(row_ids=row_ids, texts=texts))
        self._show_facts(task=task, count=count)
        self.start_button.set_text(start_title)
        self.trial_button.set_visibility(count > 1)
        plan_text: str = self._generate_plan_text(task)
        self.plan_label.set_text(plan_text)
        self.plan_label.set_visibility(bool(plan_text))
        total: int = len(task.row_ids)
        self.left_out_box.set_visibility(count < total)
        self.left_out_label.set_text(
            say('Left out: {count} of {run_count}.', count=total - count, run_count=total),
        )

    def show_refusal(self, text: str):
        """
        Show beside the button why the task does not start.
        """
        self.refusal_label.set_text(say_finished(text))
        self.refusal_label.set_visibility(bool(text))

    def show_download(self, text: str):
        """
        Show how far the browser is that the start waits for, an empty text hides the line.
        """
        self.download_box.set_visibility(bool(text))
        self.download_label.set_text(text)

    def show_starting(self, pressed_button: ui.button | None):
        """
        Show that a start goes on, a second click would start the task twice.
        """
        for button in (self.start_button, self.trial_button):
            button.set_enabled(pressed_button is None)
            if button is pressed_button:
                button.props('loading')
            else:
                button.props(remove='loading')

    def render(self):
        """
        Add the card to the current container.
        """
        self.shown_rows = None
        self.is_whole = False
        with ui.element('div').classes('start-card'):
            with ui.element('div').classes('start-head'):
                self.title_label = ui.label().classes('section-title')
                self.who_label = ui.label(say('who gets what')).classes('hint')
            self.rows_box = ui.element('div').classes('start-rows')
            self.rest_button = Buttons.link('', on_click=self._show_rest)
            with ui.element('div').classes('start-facts'):
                for fact in (self.price_fact, self.time_fact, self.limit_fact):
                    fact.render()
                self.forecast_label = ui.label(
                    say('The price and the time show after the first run'),
                ).classes('hint')
            with ui.element('div').classes('sheet-line hint') as ai_box:
                self.ai_label = ui.label().classes('bad')
                Buttons.link(
                    say('Choose another AI…'),
                    on_click=self.on_choose_ai,
                )
            ai_box.bind_visibility_from(self.ai_label, 'text', backward=bool)
            self.refusal_label = ui.label().classes('hint bad').props('role=alert')
            self.refusal_label.set_visibility(False)
            with ui.element('div').classes('sheet-line hint') as self.left_out_box:
                self.left_out_label = ui.label()
                Buttons.link(say('Include them'), on_click=self.on_include)
            with ui.element('div').classes('sheet-line hint') as self.download_box:
                self.download_label = ui.label().props('role=status')
                Buttons.link(say('Stop'), on_click=self.on_stop_download)
            self.start_button = Buttons.primary(
                say('task|Start'),
                on_click=partial(self.on_start, is_trial=False),
                icon='play_arrow',
            )
            self.trial_button = Buttons.default(
                say('Try one first'),
                on_click=partial(self.on_start, is_trial=True),
            )
            self.trial_button.props['title'] = say(TRIAL_HINT)
            self.plan_label = ui.label().classes('hint')
        self.show_download('')
