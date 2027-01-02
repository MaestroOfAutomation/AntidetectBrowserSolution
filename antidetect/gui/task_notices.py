import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime
from functools import partial

from nicegui import ui

from antidetect.ai.pause_book import SourcePause
from antidetect.ai.service import AiService, AiUnavailableError
from antidetect.ai.structures import AiRun, AiTask, TroubleKind
from antidetect.gui.ai_settings import ModelField, SourceDialog, SourceField
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.missed_starts import MissedStarts
from antidetect.gui.run_words import RunWords
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Buttons, PropertySheet, Toast
from antidetect.structures import AiSource, utc_now


class ChangeAiDialog:
    """
    Dialog that gives the runs of a pause another AI.
    """

    def __init__(
        self,
        service: AiService,
        on_change: Callable[[], Awaitable[None]],
    ):
        self.service: AiService = service
        self.on_change: Callable[[], Awaitable[None]] = on_change
        self.source_field: SourceField = SourceField(
            service=service,
            on_change=self._set_ai,
        )
        self.source_id: str = ''
        self.model: str = ''
        self.problem_label: ui.label | None = None

    def _set_ai(self, source_id: str, model: str):
        """
        Remember the chosen AI, what was wrong with the last one is over.
        """
        self.source_id = source_id
        self.model = model
        self.problem_label.set_text('')

    async def _change(
        self,
        pause: SourcePause,
        dialog: ui.dialog,
        tasks_switch: ui.switch,
    ):
        """
        Let the runs go on with the chosen AI, and the tasks if the person says so.
        """
        runs: list[AiRun] = self.service.list_ai_runs(pause)
        try:
            self.service.change_ai(
                runs=runs,
                source_id=self.source_id,
                model=self.model,
            )

        except AiUnavailableError as error:
            self.problem_label.set_text(say_finished(str(error)))
            return

        dialog.close()
        if not tasks_switch.value:
            return

        for task_id in {run.task_id for run in runs}:
            task: AiTask = self.service.task_by_id[task_id]
            changes: dict[str, str] = {'source_id': self.source_id, 'model': self.model}
            self.service.save_task(task.model_copy(update=changes))
        await self.on_change()

    async def show(self, pause: SourcePause):
        """
        Show the other connected AIs for the runs of a pause.
        """
        runs: list[AiRun] = self.service.list_ai_runs(pause)
        task_count: int = len({run.task_id for run in runs})
        with ui.dialog() as dialog, ui.card().props('flat').classes('dialog wide'):
            title: str = say('Choose another AI for this run')
            if len(runs) > 1:
                title = say('Choose another AI for these {count} runs', count=len(runs))
            ui.label(title).classes('dialog-title')
            with ui.element('div').classes('sheet'):
                self.source_field.render()
                with PropertySheet.add_row(''):
                    switch_title: str = say('Also for the next starts of the task')
                    if task_count > 1:
                        switch_title = say(
                            'Also for the next starts of their {count} tasks',
                            count=task_count,
                        )
                    tasks_switch: ui.switch = ui.switch(switch_title).props('dense')
                    self.problem_label = ui.label().classes('hint bad')
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Cancel'), on_click=dialog.close)
                Buttons.primary(
                    say('Go on'),
                    on_click=partial(
                        self._change,
                        pause=pause,
                        dialog=dialog,
                        tasks_switch=tasks_switch,
                    ),
                )
        dialog.on('hide', dialog.delete)
        dialog.open()
        sources: list[AiSource] = self.service.manager.store.settings.ai_sources
        others: list[AiSource] = [
            source
            for source in sources
            if source.source_id != pause.source_id
        ]
        if others:
            await self.source_field.take(others[0])
            return

        self._set_ai(source_id=pause.source_id, model='')
        if pause.needs_person:
            with dialog:
                self.source_field.source_dialog.show(None)
        await self.source_field.show(source_id=pause.source_id, model='')


class PauseLine:
    """
    Line about an AI that answers nobody now, with the runs that wait for it.
    """

    def __init__(self, service: AiService, pause: SourcePause):
        self.service: AiService = service
        self.pause: SourcePause = pause
        self.formatter: Formatter = Formatter()
        self.was_trying: bool = False
        self.tried_at: datetime | None = None
        self.bar: ui.element | None = None
        self.text_label: ui.label | None = None
        self.reason_label: ui.label | None = None
        self.retry_button: ui.button | None = None
        self.key_button: ui.button | None = None

    @property
    def is_trying(self) -> bool:
        """
        Check if the AI is asked again now.
        """
        return self.pause.is_trying or self.pause.is_called.is_set()

    def _generate_text(self) -> str:
        """
        Generate what stands and for how long: 'AI does not answer. 3 runs wait. Next try in 9 s.'.
        """
        count: int = len(self.service.list_paused_runs(self.pause))
        parts: list[str] = [
            say_finished(self.pause.text),
            say('{count} runs wait.', count=count),
        ]
        left_s: float | None = self.pause.left_s
        if left_s is not None and not self.is_trying:
            wait: str = say('{seconds} s', seconds=f'{left_s:.0f}')
            if left_s >= 100:
                wait = self.formatter.about(left_s)
            parts.append(say('Next try in {wait}.', wait=wait))

        return Formatter.sentences(parts)

    def _generate_reason(self) -> str:
        """
        Generate the words of the provider: 'Tried just now. gpt-7: Insufficient credits'.
        """
        reason: str = f'{self.pause.model}: {self.pause.reason}'
        if not self.tried_at or self.is_trying:
            return reason

        ago: str = Formatter.lower_start(self.formatter.ago(self.tried_at))

        return Formatter.sentences([say('Tried {ago}.', ago=ago), reason])

    def show(self, pause: SourcePause):
        """
        Show how the pause goes, the buttons stay the same ones under a click.
        """
        self.pause = pause
        # A provider can refuse in 0.2 s: without this line 'Go on' seems to do nothing.
        if self.was_trying and not self.is_trying:
            self.tried_at = utc_now()
        self.was_trying = self.is_trying
        self.bar.classes(replace='page-notice urgent' if pause.needs_person else 'page-notice')
        self.text_label.set_text(self._generate_text())
        self.reason_label.set_text(self._generate_reason())
        title: str = say('Go on') if pause.needs_person else say('Try now')
        self.retry_button.set_text(say('Trying…') if self.is_trying else title)
        self.retry_button.set_enabled(not self.is_trying)
        self.retry_button.set_visibility(pause.kind is not TroubleKind.DELETED)
        self.key_button.set_visibility(pause.kind is TroubleKind.KEY)

    def _retry(self):
        """
        Ask the AI again, the second click of a double one changes nothing.
        """
        if self.is_trying:
            return

        self.service.retry_source(self.pause.source_id)
        self.show(self.pause)

    def render(
        self,
        on_change_ai: Callable[[SourcePause], Awaitable[None]],
        on_change_key: Callable[[SourcePause], object],
    ):
        """
        Add the line to the current container.
        """
        with ui.element('div') as self.bar:
            with ui.element('div').classes('notice-text'):
                self.text_label = ui.label()
                self.reason_label = ui.label().classes('hint cut')
            self.retry_button = Buttons.link(say('Go on'), on_click=self._retry)
            self.key_button = Buttons.link(
                say('Change the key…'),
                on_click=lambda: on_change_key(self.pause),
            )
            Buttons.link(
                say('Choose another AI…'),
                on_click=lambda: on_change_ai(self.pause),
            )


class FullStart:
    """
    Line about the first start that has cost as much as the person allows, its next runs wait.
    """

    def __init__(self, service: AiService):
        self.service: AiService = service
        self.words: RunWords = RunWords(service)
        self.run: AiRun | None = None
        self.bar: ui.element | None = None
        self.title_label: ui.label | None = None
        self.text_label: ui.label | None = None
        self.more_button: ui.button | None = None

    def show(self):
        """
        Show how much is spent and how many runs wait for the word of the person.
        """
        starts: list[list[AiRun]] = self.service.list_stopped_starts()
        self.bar.set_visibility(bool(starts))
        if not starts:
            return

        self.run = starts[0][0]
        task: AiTask = self.service.task_by_id[self.run.task_id]
        self.title_label.set_text(Formatter.cut(text=task.title, limit=100))
        self.text_label.set_text(
            Formatter.sentences([
                self.words.generate_limit(self.run),
                say('{count} runs wait.', count=len(starts[0])),
            ]),
        )
        step_usd: float = self.service.get_limit_step(self.run)
        step: str = ModelField.format_cost(step_usd)
        self.more_button.set_text(say('Allow {cost} more', cost=step))

    def _allow(self):
        """
        Let the next runs begin.
        """
        self.service.allow_more(self.run)
        self.show()

    async def _stop(self):
        """
        Stop the runs that wait, those that work go on to their end.
        """
        runs: list[AiRun] = next(
            (
                runs
                for runs in self.service.list_stopped_starts()
                if runs[0].batch_id == self.run.batch_id
            ),
            [],
        )
        await asyncio.gather(*map(self.service.stop, runs))
        self.show()

    def render(self):
        """
        Add the line to the current container.
        """
        with ui.element('div').classes('page-notice urgent') as self.bar:
            with ui.element('div').classes('notice-text'):
                self.title_label = ui.label().classes('name cut')
                self.text_label = ui.label()
            self.more_button = Buttons.link('', on_click=self._allow)
            Buttons.link(say('Stop them'), on_click=self._stop)


class BrokenOffRuns:
    """
    Line about the runs that the end of the app has broken off.
    """

    def __init__(self, state: GuiState, on_open: Callable[[AiRun], object]):
        self.state: GuiState = state
        self.service: AiService = state.ai
        self.on_open: Callable[[AiRun], object] = on_open
        self.bar: ui.element | None = None
        self.label: ui.label | None = None

    def show(self):
        """
        Show how many runs have broken off, if there are any.
        """
        count: int = len(self.service.list_broken_off())
        self.bar.set_visibility(count > 0)
        self.label.set_text(
            say('ABS was closed in the middle of {count} runs.', count=count),
        )

    def _go_on(self):
        """
        Go on with the runs and show the last start of them.
        """
        runs: list[AiRun] = self.service.list_broken_off()
        problems: list[str] = self.service.go_on(runs)
        if problems:
            text: str = Formatter.sentence(say_finished(problems[0]))
            if len(problems) > 1:
                text += f' {say("{count} more do not go on.", count=len(problems) - 1)}'
            Toast.error(text)
        if len(problems) < len(runs):
            self.state.mark_changed()
            self.on_open(runs[-1])

    def _leave(self):
        """
        Leave the runs as they have ended.
        """
        self.service.leave(self.service.list_broken_off())
        self.show()

    def render(self):
        """
        Add the line to the current container.
        """
        with ui.element('div').classes('page-notice') as self.bar:
            self.label = ui.label()
            Buttons.link(say('Go on'), on_click=self._go_on)
            Buttons.link(say('Leave as is'), on_click=self._leave)


class TaskNotices:
    """
    Lines above the tasks about what stands, two at once and those that need the person first.
    """

    def __init__(
        self,
        state: GuiState,
        on_open_task: Callable[[str], object],
        on_open_form: Callable[[AiTask], object],
        on_open_start: Callable[[AiRun], object],
        on_change_ai: Callable[[], Awaitable[None]],
    ):
        self.service: AiService = state.ai
        self.missed_starts: MissedStarts = MissedStarts(
            state=state,
            on_open=on_open_task,
            on_edit=on_open_form,
        )
        self.full_start: FullStart = FullStart(state.ai)
        self.broken_off: BrokenOffRuns = BrokenOffRuns(
            state=state,
            on_open=on_open_start,
        )
        self.change_dialog: ChangeAiDialog = ChangeAiDialog(
            service=state.ai,
            on_change=on_change_ai,
        )
        self.source_dialog: SourceDialog = SourceDialog(
            service=state.ai,
            on_save=self._show_saved,
        )
        self.line_by_key: dict[tuple[str, str], PauseLine] = {}
        self.line_limit: int = 2
        self.box: ui.element | None = None

    async def _change_ai(self, pause: SourcePause):
        """
        Ask which AI goes on, the dialog stays when the line of the pause goes.
        """
        with self.box:
            await self.change_dialog.show(pause)

    def _change_key(self, pause: SourcePause):
        """
        Ask for the key that the AI accepts.
        """
        with self.box:
            self.source_dialog.show(self.service.find_source(pause.source_id))

    def _show_pauses(self) -> list[PauseLine]:
        """
        Show a line for each pause with standing runs.
        """
        pause_by_key: dict[tuple[str, str], SourcePause] = {
            pause.key: pause
            for pause in self.service.list_pauses()
            if self.service.list_paused_runs(pause)
        }
        for key in self.line_by_key.keys() - pause_by_key.keys():
            self.line_by_key.pop(key).bar.delete()
        for key, pause in pause_by_key.items():
            if key not in self.line_by_key:
                line: PauseLine = PauseLine(service=self.service, pause=pause)
                with self.box:
                    line.render(
                        on_change_ai=self._change_ai,
                        on_change_key=self._change_key,
                    )
                self.line_by_key[key] = line
            self.line_by_key[key].bar.set_visibility(True)
            self.line_by_key[key].show(pause)

        return [self.line_by_key[key] for key in pause_by_key]

    def show(self):
        """
        Show the first lines, the next ones come when these are done.
        """
        lines: list[PauseLine] = self._show_pauses()
        self.full_start.show()
        self.missed_starts.show()
        self.broken_off.show()
        bars: list[ui.element] = [
            *(line.bar for line in lines if line.pause.needs_person),
            self.full_start.bar,
            self.missed_starts.bar,
            self.broken_off.bar,
            *(line.bar for line in lines if not line.pause.needs_person),
        ]
        for index, bar in enumerate(bars):
            if self.box.default_slot.children[index] is not bar:
                bar.move(target_index=index)
        needed_bars: list[ui.element] = [bar for bar in bars if bar.visible]
        for bar in needed_bars[self.line_limit:]:
            bar.set_visibility(False)

    async def _show_saved(self, source: AiSource):
        """
        Show that the AI is asked with its new key.
        """
        self.show()

    def render(self):
        """
        Add the lines to the current container.
        """
        self.line_by_key = {}
        with ui.element('div').classes('page-notices') as self.box:
            self.full_start.render()
            self.missed_starts.render()
            self.broken_off.render()
        self.show()
