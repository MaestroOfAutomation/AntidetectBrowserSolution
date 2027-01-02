from datetime import datetime, timedelta

from antidetect.abs_install import AbsInstallation
from antidetect.ai.pause_book import SourcePause
from antidetect.ai.service import AiService
from antidetect.ai.structures import AiRun, AiTask, RunStatus
from antidetect.browser import ChromeSetup
from antidetect.constants import BROWSER_CRASHED_TEXT
from antidetect.gui.constants import OLD_ABS_TITLE, WARM_UP_STARTS_TEXT
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.run_words import RunWords
from antidetect.gui.state import GuiState
from antidetect.gui.warm_up_words import WarmUpWords
from antidetect.launcher import BrowserSession
from antidetect.manager import RuntimeState
from antidetect.structures import BrowserKind, HistoryEvent, Profile, utc_now
from antidetect.warm_up.structures import WarmUpRun, WarmUpStatus


class ProfileStates:
    """
    State of a profile in two lines of its row, with the button for it.
    """

    def __init__(self, state: GuiState, warm_up_words: WarmUpWords):
        self.state: GuiState = state
        self.ai: AiService = state.ai
        self.warm_up_words: WarmUpWords = warm_up_words
        self.run_words: RunWords = RunWords(state.ai)
        self.formatter: Formatter = Formatter()

    def _generate_busy_cells(self, profile: Profile) -> dict[str, str]:
        """
        Generate the step of a start, 'Waiting', 'Restarting' or 'Starting', with its download.
        """
        profile_id: str = profile.profile_id
        text: str = say('Starting')
        if profile_id in self.state.queued_profile_ids:
            text = say('Waiting')
        elif profile_id in self.state.restarting_profile_ids:
            text = say('Restarting')
        note: str = ''
        if profile_id in self.state.waiting_profile_ids:
            note = self.state.generate_wait_text(profile)
        elif profile_id in self.state.manager.warm_up_stop_by_id:
            note = say(WARM_UP_STARTS_TEXT)

        return {'state_text': text, 'state_look': 'wait', 'state_note': note}

    def _find_task_title(self, run: AiRun) -> str:
        """
        Return the title of the task of a run, empty when the task is gone.
        """
        task: AiTask | None = self.ai.task_by_id.get(run.task_id)

        return task.title if task else ''

    def _generate_run_cells(self, run: AiRun) -> dict[str, str]:
        """
        Generate what the AI does in a profile, a question is for the person.
        """
        pause: SourcePause | None = self.ai.find_pause(run)
        cells: dict[str, str] = {
            'state_text': say('AI task'),
            'state_look': 'go',
            'state_note': self._find_task_title(run),
            'state_event': 'open_run',
            'action': 'watch',
        }
        if run.is_page_taken:
            outcome, _ = self.run_words.describe(run)
            cells |= {
                'state_text': outcome,
                'state_look': 'asks',
                'action': 'give_back',
            }
            if not self.run_words.is_driven(run):
                cells['state_note'] = self.run_words.generate_text(run)

            return cells

        if run.status is RunStatus.ASKING:
            return cells | {
                'state_text': say('Needs you'),
                'state_look': 'asks',
                'state_note': self.run_words.generate_text(run),
                'action': 'answer',
            }

        if pause:
            cells['state_note'] = say_finished(pause.text)
            cells['state_look'] = 'asks' if pause.needs_person else 'go'

        return cells

    def find_new_version(self, session: BrowserSession) -> str:
        """
        Return the installed version of abs when an open one is older: '160.0.8201.77-1'.
        """
        old_numbers: tuple[int, ...] | None = AbsInstallation.parse_version(
            session.plan.abs_build or '',
        )
        if not old_numbers:
            return ''

        setup: ChromeSetup = ChromeSetup(self.state.manager.store.settings)
        new_version: str = setup.find_browser_version(BrowserKind.ABS) or ''
        new_numbers: tuple[int, ...] | None = AbsInstallation.parse_version(
            new_version,
        )
        is_old: bool = bool(new_numbers and new_numbers > old_numbers)

        return new_version if is_old else ''

    def _generate_open_cells(self, session: BrowserSession) -> dict[str, str]:
        """
        Generate how long a browser is open and who else works in it.
        """
        open_time: timedelta = utc_now() - session.started_at
        length: str = Formatter.lower_start(self.formatter.duration(open_time))
        is_long: bool = open_time >= timedelta(minutes=1)
        parts: list[str] = [
            say('for {length}', length=length)
            if is_long
            else Formatter.lower_start(say('Just now')),
        ]
        if session.plan.headless or session.display:
            parts.append(say('no window'))
        cells: dict[str, str] = {
            'state_text': say('profile|Open'),
            'state_look': 'ok',
            'state_note': Formatter.join(parts),
        }
        agent_text: str = self.state.find_agent_text(session.profile.profile_id)
        if agent_text:
            return cells | {'state_note': agent_text, 'state_note_look': 'go'}

        new_version: str = self.find_new_version(session)
        if new_version:
            return cells | {
                'state_note': say('Restart to update'),
                'state_note_look': 'link',
                'state_title': say(
                    OLD_ABS_TITLE,
                    old_version=session.plan.abs_build,
                    new_version=new_version,
                ),
                'state_event': 'restart',
            }

        return cells

    def _generate_last_cells(
        self,
        profile: Profile,
        last_run: AiRun | None,
    ) -> dict[str, str]:
        """
        Generate when a profile was open the last time and what for.
        """
        started_at: datetime | None = profile.last_started_at
        if not started_at:
            return {'state_text': say('Never started'), 'state_look': 'muted'}

        cells: dict[str, str] = {'state_text': self.formatter.ago(started_at)}
        if last_run and last_run.entries[-1].created_at > started_at:
            outcome, _ = self.run_words.describe(last_run)
            title: str = self._find_task_title(last_run)

            return cells | {
                'state_note': ' · '.join(filter(None, (outcome, title))),
                'state_event': 'open_run',
            }

        event: HistoryEvent | None = self.state.manager.history.find_last_open(
            profile.profile_id,
        )
        if event and event.stopped_at:
            length: timedelta = event.stopped_at - event.at
            cells['state_note'] = say(
                'Open for {length}',
                length=Formatter.lower_start(self.formatter.duration(length)),
            )

        return cells

    def _generate_warm_up_cells(self, run: WarmUpRun) -> dict[str, str]:
        """
        Generate the news about a warm-up, its journal opens from them.
        """
        cells: dict[str, str] = {
            'state_note': self.warm_up_words.generate_details(run),
            'state_event': 'warm_up_journal',
        }
        if run.status is WarmUpStatus.WORKING:
            return cells | {'state_text': say('Warming up'), 'state_look': 'go'}

        if run.status is WarmUpStatus.FAILED and any(run.counts):
            return cells | {'state_text': say('Warm-up ended early'), 'state_look': 'asks'}

        if run.status is WarmUpStatus.FAILED:
            return cells | {'state_text': say('Not warmed up'), 'state_look': 'bad'}

        return cells

    def find_failed_at(self, profile: Profile) -> datetime | None:
        """
        Return when a profile did not open, None when its last start went well.
        """
        if not self.state.find_problem(profile.profile_id):
            return None

        runtime: RuntimeState = self.state.manager.determine_state(
            profile.profile_id,
        )

        return (
            runtime.changed_at
            or profile.last_started_at
            or profile.created_at
        )

    def _generate_failed_cells(
        self,
        profile: Profile,
        problem: str,
    ) -> dict[str, str]:
        """
        Generate why a browser did not open or that it has crashed.
        """
        ago: str = self.formatter.ago(self.find_failed_at(profile))
        error: str = self.state.find_problem(profile.profile_id)
        if error == BROWSER_CRASHED_TEXT:
            return {
                'state_text': say(BROWSER_CRASHED_TEXT),
                'state_look': 'bad',
                'state_note': ago,
            }

        return {
            'state_text': say('Did not open'),
            'state_look': 'bad',
            'state_note': problem or ago,
        }

    def generate_cells(
        self,
        profile: Profile,
        problem: str,
        run: AiRun | None,
        last_run: AiRun | None,
    ) -> dict[str, str]:
        """
        Generate both lines and the button of a row, the reason of a failed start among them.
        """
        profile_id: str = profile.profile_id
        if self.state.is_stopping(profile_id):
            return {
                'state_text': say('Stopping'),
                'state_look': 'wait',
                'action': 'stopping',
            }

        if self.state.is_busy(profile_id):
            return self._generate_busy_cells(profile) | {'action': 'cancel'}

        if run:
            return self._generate_run_cells(run)

        session: BrowserSession | None = self.state.manager.get_session(
            profile_id,
        )
        cells: dict[str, str]
        if session:
            cells = self._generate_open_cells(session) | {'action': 'stop'}
        elif self.find_failed_at(profile):
            cells = self._generate_failed_cells(
                profile=profile,
                problem=problem,
            )
            cells['action'] = 'start'
        else:
            cells = self._generate_last_cells(
                profile=profile,
                last_run=last_run,
            )
            cells['action'] = 'start'
        warm_up: WarmUpRun | None = self.state.find_warm_up(profile_id)
        if warm_up and (warm_up.status is WarmUpStatus.FAILED or not problem):
            cells |= self._generate_warm_up_cells(warm_up)

        return cells
