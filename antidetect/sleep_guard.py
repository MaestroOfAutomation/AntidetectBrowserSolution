import ctypes
import subprocess
import sys
from threading import Thread

from antidetect.constants import (
    AWAKE_COMMANDS_BY_PLATFORM,
    ES_CONTINUOUS,
    ES_SYSTEM_REQUIRED,
)


class SleepGuard:
    """
    Request to the system not to fall asleep by itself while the app works, the screen can go off.
    """

    def __init__(self):
        self.reasons: set[str] = set()
        self.programs: list[subprocess.Popen] = []

    @staticmethod
    def _request_windows(is_awake: bool):
        """
        Set whether this thread needs the computer, Windows forgets it with the end of the thread.
        """
        state: int = ES_CONTINUOUS
        if is_awake:
            state |= ES_SYSTEM_REQUIRED
        ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(state))

    def _start_programs(self):
        """
        Start the programs of the system that keep it awake as long as their 'cat' runs.
        """
        for command in AWAKE_COMMANDS_BY_PLATFORM.get(sys.platform, ()):
            try:
                program: subprocess.Popen = subprocess.Popen(
                    command,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )

            except OSError:
                # A server has no GNOME and a container no systemd: nobody puts them to sleep.
                continue

            self.programs.append(program)

    def _end_programs(self):
        """
        End the programs, as the death of the app does: 'cat' reads to the end of its input.
        """
        for program in self.programs:
            program.stdin.close()
            Thread(target=program.wait, daemon=True).start()
        self.programs = []

    def keep(self, is_needed: bool, reason: str):
        """
        Keep the computer awake for a kind of work, or no more.
        """
        was_awake: bool = bool(self.reasons)
        if is_needed:
            self.reasons.add(reason)
        else:
            self.reasons.discard(reason)
        is_awake: bool = bool(self.reasons)
        if is_awake is was_awake:
            return

        if sys.platform == 'win32':
            self._request_windows(is_awake)
        elif is_awake:
            self._start_programs()
        else:
            self._end_programs()
