from collections.abc import Callable
from datetime import timedelta
from functools import partial
from operator import attrgetter

from nicegui import ui

from antidetect.ai.structures import AiRun, AiTask
from antidetect.gui.formatter import Formatter
from antidetect.gui.history import HistoryWords
from antidetect.gui.language import say
from antidetect.gui.profile_states import ProfileStates
from antidetect.gui.run_words import RunWords
from antidetect.gui.state import GuiState
from antidetect.gui.structures import ProfileEvent
from antidetect.gui.widgets import Buttons
from antidetect.structures import (
    HistoryEvent,
    HistoryEventKind,
    Profile,
    utc_now,
)


class EventWords:
    """
    Words about the starts of a profile, the work of the AI in it, warm-ups and imports.
    """

    def __init__(self, state: GuiState, states: ProfileStates):
        self.state: GuiState = state
        self.states: ProfileStates = states
        self.run_words: RunWords = RunWords(state.ai)
        self.formatter: Formatter = Formatter()
        self.margin: timedelta = timedelta(minutes=2)
        self.limit: int = 40

    def _list_runs(self, profile: Profile) -> list[AiRun]:
        """
        Return the runs of the AI whose browser was open in a profile.
        """
        return [
            run
            for run in self.state.ai.run_by_id.values()
            if run.profile_id == profile.profile_id and run.entries
        ]

    def _generate_run(self, run: AiRun) -> ProfileEvent:
        """
        Generate the line of a run: 'Success · Compare prices'.
        """
        outcome, look = self.run_words.describe(run)
        task: AiTask | None = self.state.ai.task_by_id.get(run.task_id)
        title: str = task.title if task else say('AI task')

        return ProfileEvent(
            at=run.entries[-1].created_at,
            text=f'{outcome} · {title}',
            tone=look if look in {'bad', 'warn'} else '',
            run_id=run.run_id,
        )

    def _is_for_deed(
        self,
        event: HistoryEvent,
        events: list[HistoryEvent],
        runs: list[AiRun],
    ) -> bool:
        """
        Check if a browser was open only for a warm-up or for a run of the AI.
        """
        if not event.stopped_at:
            return False

        ends: list[HistoryEvent | AiRun] = [
            other
            for other in events
            if other.event is HistoryEventKind.WARMED_UP
            and event.at <= other.at <= event.stopped_at + self.margin
        ]
        ends += [
            run
            for run in runs
            if abs(run.entries[0].created_at - event.at) < self.margin
            and abs(run.entries[-1].created_at - event.stopped_at) < self.margin
        ]

        return bool(ends)

    def _generate_start(
        self,
        event: HistoryEvent,
        older_ip: str,
        is_open: bool,
    ) -> ProfileEvent:
        """
        Generate the line of a start: 'Open for 2 h 5 min, IP 203.0.113.7'.
        """
        text: str = say('profile|Opened')
        if event.stopped_at:
            length: timedelta = event.stopped_at - event.at
            text = say(
                'Open for {length}',
                length=Formatter.lower_start(self.formatter.duration(length)),
            )
        elif is_open:
            text = say('Open now')
        if event.has_proxy and not event.geo:
            return ProfileEvent(
                at=event.at,
                text=Formatter.join([
                    text,
                    Formatter.lower_start(say('The proxy did not answer')),
                ]),
                tone='bad',
            )

        if event.geo and event.geo.ip != older_ip:
            text = f'{text}, IP {Formatter.short_ip(event.geo.ip)}'

        return ProfileEvent(at=event.at, text=text)

    def _generate_event(self, event: HistoryEvent) -> ProfileEvent:
        """
        Generate the line of an event that is no start.
        """
        if event.event is HistoryEventKind.EXIT_CHANGED and event.geo:
            return ProfileEvent(
                at=event.at,
                text=say(
                    '{title}: {details}',
                    title=say('New IP'),
                    details=Formatter.short_ip(event.geo.ip),
                ),
            )

        return ProfileEvent(at=event.at, text=HistoryWords.describe(event))

    def _generate_failure(self, profile: Profile, problem: str) -> ProfileEvent:
        """
        Generate the line of a failed start: 'Did not open · Wrong login or password'.
        """
        reason: str = self.formatter.start_error(problem)
        if self.formatter.is_proxy_failure(problem):
            reason = Formatter.upper_start(self.formatter.proxy_error(problem))

        return ProfileEvent(
            at=self.states.find_failed_at(profile) or utc_now(),
            text=' · '.join((say('Did not open'), reason)),
            tone='bad',
        )

    def _list_starts(
        self,
        profile: Profile,
        events: list[HistoryEvent],
        runs: list[AiRun],
    ) -> list[ProfileEvent]:
        """
        Return the lines of the history, a start only for a warm-up or the AI has none.
        """
        lines: list[ProfileEvent] = []
        starts: list[HistoryEvent] = [
            event
            for event in events
            if event.event is HistoryEventKind.STARTED
        ]
        last_start: HistoryEvent | None = max(
            starts,
            key=attrgetter('at'),
            default=None,
        )
        is_running: bool = self.state.manager.is_running(profile.profile_id)
        older_ip: str = ''
        for event in sorted(events, key=attrgetter('at')):
            if event.event is not HistoryEventKind.STARTED:
                lines.append(self._generate_event(event))
            elif not self._is_for_deed(event=event, events=events, runs=runs):
                lines.append(self._generate_start(
                    event=event,
                    older_ip=older_ip,
                    is_open=is_running and event is last_start,
                ))
            if event.geo:
                older_ip = event.geo.ip

        return lines

    def list_lines(
        self,
        profile: Profile,
        events: list[HistoryEvent],
    ) -> list[ProfileEvent]:
        """
        Return the last lines of a profile, the newest first.
        """
        runs: list[AiRun] = self._list_runs(profile)
        problem: str = self.state.find_problem(profile.profile_id)
        lines: list[ProfileEvent] = []
        if problem:
            lines.append(self._generate_failure(
                profile=profile,
                problem=problem,
            ))
        lines += map(self._generate_run, runs)
        lines += self._list_starts(profile=profile, events=events, runs=runs)
        lines.append(ProfileEvent(at=profile.created_at, text=say('Created')))

        return sorted(lines, key=attrgetter('at'), reverse=True)[:self.limit]


class EventList:
    """
    List of what happened in a profile, as many lines as the window has room for.
    """

    def __init__(
        self,
        words: EventWords,
        open_run: Callable[[str], object],
        open_history: Callable[[], object],
    ):
        self.words: EventWords = words
        self.open_run: Callable[[str], object] = open_run
        self.open_history: Callable[[], object] = open_history
        self.formatter: Formatter = Formatter()
        self.lines: list[tuple[str, ProfileEvent]] = []
        self.box: ui.element | None = None
        self.all_button: ui.button | None = None

    def _add_line(self, moment: str, moments: str, event: ProfileEvent):
        """
        Add a line, a run of the AI opens from it.
        """
        with ui.element('li').classes('event-line'):
            moment_label: ui.label = ui.label(moment).classes('event-time')
            moment_label.props['data-moments'] = moments
            if not event.run_id:
                ui.label(event.text).classes(f'event-text {event.tone}'.strip())
                return

            with ui.element('div').classes('event-text'):
                button: ui.element = ui.element('button').props('type=button')
                button.classes(f'text-button {event.tone}'.strip())
                button.on('click', partial(self.open_run, event.run_id))
                with button:
                    ui.label(event.text)

    def show(self, profile: Profile, events: list[HistoryEvent]):
        """
        Show the events of a profile when a line or its time has changed.
        """
        lines: list[tuple[str, ProfileEvent]] = [
            (self.formatter.ago(event.at), event)
            for event in self.words.list_lines(profile=profile, events=events)
        ]
        start_count: int = sum(
            event.event is HistoryEventKind.STARTED
            for event in events
        )
        self.all_button.set_text(say('All {count} starts', count=start_count))
        self.all_button.set_visibility(bool(start_count))
        if lines == self.lines:
            return

        self.lines = lines
        self.box.clear()
        moments: str = '\n'.join({moment for moment, _ in lines})
        with self.box:
            for moment, event in lines:
                self._add_line(moment=moment, moments=moments, event=event)

    def render(self):
        """
        Add the title and the list to the current container.
        """
        self.lines = []
        with ui.element('div').classes('event-title'):
            ui.label(say('What happened')).classes('group-title')
            self.all_button = Buttons.link('', on_click=self.open_history)
        with ui.element('div').classes('event-list'):
            self.box = ui.element('ul').classes('event-lines')
