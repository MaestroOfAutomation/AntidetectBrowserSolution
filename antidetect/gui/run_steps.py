from collections.abc import Callable
from datetime import timedelta
from functools import partial
from typing import NamedTuple

from nicegui import ui

from antidetect.ai.constants import DRIVEN_ANSWERS, DRIVEN_LOG_TEXT, DRIVEN_TEXT
from antidetect.ai.structures import (
    AiRun,
    EntryKind,
    RunEntry,
    RunStatus,
    Verdict,
)
from antidetect.gui.constants import DRIVEN_STEP_HINT, OPENING_RUN_TITLE
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.run_pictures import RunPictures
from antidetect.gui.run_words import RunWords
from antidetect.gui.step_words import StepWords
from antidetect.gui.structures import ShownStep


class StepLine(NamedTuple):
    """
    Line of the steps with its time, the deed and what the AI saw before it.
    """
    time_text: str
    done: str
    seen: str
    look: str = ''
    close_up_url: str = ''


class StepList:
    """
    Steps of a run from the last one down, a pressed one shows its screenshot over the page.
    """

    def __init__(
        self,
        words: RunWords,
        on_pick: Callable[[ShownStep | None], object],
    ):
        self.words: RunWords = words
        self.on_pick: Callable[[ShownStep | None], object] = on_pick
        self.run: AiRun | None = None
        self.picked_index: int | None = None
        self.shown_lines: list[StepLine] = []
        self.rows: list[ui.element] = []
        self.top_line: StepLine | None = None
        self.top_row: ui.element | None = None
        self.box: ui.element | None = None

    def _calculate_time(self, index: int) -> float:
        """
        Return the time of the run at an entry, runs before 7.0 have only the time of the day.
        """
        entries: list[RunEntry] = self.run.entries
        for entry in reversed(entries[:index + 1]):
            if entry.at_s is not None:
                return entry.at_s

        length: timedelta = entries[index].created_at - entries[0].created_at
        later_times: list[float] = [
            entry.at_s
            for entry in entries[index + 1:]
            if entry.at_s is not None
        ]

        return min([length.total_seconds(), *later_times[:1]])

    def _is_taken_now(self, index: int) -> bool:
        """
        Check if an entry says that the person has the page, and they still have it.
        """
        is_last: bool = index == len(self.run.entries) - 1

        return (
            is_last
            and self.run.is_page_taken
            and self.run.entries[index].text == DRIVEN_TEXT
        )

    def _describe_question(self, index: int) -> str:
        """
        Describe a question that the run has asked.
        """
        if self.run.entries[index].text == DRIVEN_TEXT:
            return say('You took control')

        return RunWords.generate_line(self.run.entries[index])

    def _describe_person(self, index: int) -> str:
        """
        Describe the words of the person, a pressed answer in the language of its button.
        """
        entry: RunEntry = self.run.entries[index]
        question: RunEntry = self.run.entries[index - 1]
        is_go_on: bool = entry.text in DRIVEN_ANSWERS
        if is_go_on and (question.text == DRIVEN_TEXT or entry.driven_s):
            return say('You gave the browser back')

        if not is_go_on and entry.text not in question.answers:
            return say('You: {text}', text=entry.text)

        return say('You: {text}', text=say_finished(entry.text))

    def _generate_line(self, index: int) -> StepLine:
        """
        Generate the line of an entry.
        """
        entry: RunEntry = self.run.entries[index]
        done: str = RunWords.generate_line(entry)
        look: str = ''
        if entry.kind is EntryKind.STEP:
            done = StepWords.describe(done)
            outcome: str = Formatter.hide_advice(entry.outcome)
            if outcome not in ('', 'ok'):
                done = f'{done} — {outcome.removeprefix("ok, ")}'
        elif entry.kind is EntryKind.PERSON:
            done = self._describe_person(index)
            look = 'person'
        elif entry.kind is EntryKind.QUESTION:
            done = self._describe_question(index)
            look = 'now' if self._is_taken_now(index) else ''
        elif entry.kind is EntryKind.NOTE:
            look = 'note'
        seen: str = entry.seen
        if self._is_taken_now(index):
            seen = say(DRIVEN_STEP_HINT)
        elif entry.driven_s >= 1.0:
            seen = say('You drove for {time}', time=Formatter.clock(entry.driven_s))
        if entry.text in (DRIVEN_TEXT, DRIVEN_LOG_TEXT) and entry.outcome:
            seen = say(entry.outcome)
        close_up_url: str = ''
        if entry.close_up:
            close_up_url = RunPictures.generate_url(
                run=self.run,
                name=entry.close_up,
            )

        return StepLine(
            time_text=Formatter.clock(self._calculate_time(index)),
            done=done,
            seen=seen,
            look=look,
            close_up_url=close_up_url,
        )

    def _generate_top_line(self) -> StepLine | None:
        """
        Generate the line over the steps with what the run does now or how its work was checked.
        """
        run: AiRun = self.run
        if run.entries and self._is_taken_now(len(run.entries) - 1):
            return None

        if run.is_page_taken:
            return StepLine(
                time_text='',
                done=say('You took control'),
                seen=say(DRIVEN_STEP_HINT),
                look='now',
            )

        if run.status is RunStatus.ASKING:
            return StepLine(
                time_text='',
                done=say('Needs you'),
                seen='',
                look='now',
            )

        if run.verdict is Verdict.SUCCESS:
            return StepLine(
                time_text='',
                done=say('Marked by you') if run.is_verdict_by_person else say('Checked its work'),
                seen=self.words.generate_reason(run),
                look='ok',
            )

        if run.verdict or not self.words.is_working(run):
            return None

        wait: str = self.words.generate_wait(run)
        if wait:
            return StepLine(time_text='', done=wait, seen='', look='now')

        if run.status is RunStatus.DONE:
            return StepLine(time_text='', done=say('Checks its work'), seen='', look='now')

        if run.is_opening or len(run.entries) < 2:
            return StepLine(time_text='', done=say(OPENING_RUN_TITLE), seen='', look='now')

        last_entry: RunEntry = run.entries[-1]
        if last_entry.kind is EntryKind.STEP and not last_entry.outcome:
            return None

        return StepLine(time_text='', done=say('Looks at the page'), seen='', look='now')

    def _find_picture(self, index: int) -> RunEntry | None:
        """
        Return the entry with the screenshot of a step, the nearest one before it.
        """
        for entry in reversed(self.run.entries[:index + 1]):
            if entry.picture or entry.close_up:
                return entry

        return None

    def _mark_picked(self, index: int | None):
        """
        Show which step stands in place of the live page.
        """
        for row_index in {self.picked_index, index} - {None}:
            is_picked: bool = row_index == index
            row: ui.element = self.rows[row_index]
            row.classes(add='picked') if is_picked else row.classes(remove='picked')
            row.props['aria-pressed'] = str(is_picked).lower()
        self.picked_index = index

    def pick(self, index: int | None):
        """
        Show the screenshot of a step, None leaves the live page there.
        """
        entry: RunEntry | None = None
        if index is not None:
            entry = self._find_picture(index)
        if not entry:
            self._mark_picked(None)
            self.on_pick(None)
            return

        self._mark_picked(index)
        close_up: str | None = self.run.entries[index].close_up
        self.on_pick(
            ShownStep(
                number=index,
                picture_url=RunPictures.generate_url(
                    run=self.run,
                    name=close_up or entry.picture or entry.close_up,
                ),
                address=entry.page_url.partition('://')[2],
                time_text=self.shown_lines[index].time_text,
            ),
        )

    def _press(self, index: int):
        """
        Show a step, the second press on it returns to the live page.
        """
        self.pick(None if index == self.picked_index else index)

    def _move(self, step: int):
        """
        Show the step above or below the picked one.
        """
        last_index: int = len(self.rows) - 1
        index: int = (
            last_index
            if self.picked_index is None
            else self.picked_index + step
        )
        if not 1 <= index <= last_index:
            return

        self.pick(index)
        if self.picked_index is not None:
            self.rows[index].run_method('focus')

    def _add_row(self, line: StepLine) -> ui.element:
        """
        Add a line with its time, what was done and what was seen.
        """
        row: ui.element = ui.element('button').classes(f'step-row {line.look}')
        row.props('type=button')
        with row:
            ui.label(line.time_text).classes('step-time')
            ui.label(line.done).classes('step-done')
            if line.seen:
                ui.label(line.seen).classes('step-seen')
            if line.close_up_url:
                ui.element('img').props('alt=""').classes('step-close-up').props['src'] = (
                    line.close_up_url
                )

        return row

    def _show_top_line(self):
        """
        Show the line over the steps.
        """
        line: StepLine | None = self._generate_top_line()
        if line == self.top_line and self.top_row:
            return

        self.top_line = line
        if self.top_row:
            self.top_row.delete()
        self.top_row = None
        if not line:
            return

        with self.box:
            self.top_row = self._add_row(line)
            self.top_row.on('click', partial(self.pick, None))
        self.top_row.move(target_index=0)

    def show(self, run: AiRun):
        """
        Show the steps of a run, those that have not changed stay as they are.
        """
        if run is not self.run:
            self.box.clear()
            self.rows = []
            self.shown_lines = []
            self.top_row = None
            self.top_line = None
            self.picked_index = None
        self.run = run
        lines: list[StepLine] = list(
            map(self._generate_line, range(len(run.entries))),
        )
        # Trap: Chrome drops the words that the person has selected in a line that is drawn again.
        for index, line in enumerate(lines):
            if (
                index < len(self.shown_lines)
                and line == self.shown_lines[index]
            ):
                continue

            with self.box:
                row: ui.element = self._add_row(line)
            row.on('click', partial(self._press, index))
            row.set_visibility(index > 0)
            if index < len(self.rows):
                self.rows[index].delete()
                self.rows[index] = row
            else:
                self.rows.append(row)
            row.move(
                target_index=len(self.rows) - 1 - index + bool(self.top_row),
            )
        self.shown_lines = lines
        self._show_top_line()
        if self.picked_index is not None:
            self._mark_picked(self.picked_index)

    def render(self):
        """
        Add the list to the current container.
        """
        self.rows = []
        self.shown_lines = []
        self.top_row = None
        self.top_line = None
        self.picked_index = None
        self.run = None
        self.box = ui.element('div').classes('steps')
        self.box.props['aria-label'] = say('Steps')
        self.box.on('keydown.up.prevent', partial(self._move, 1))
        self.box.on('keydown.down.prevent', partial(self._move, -1))
