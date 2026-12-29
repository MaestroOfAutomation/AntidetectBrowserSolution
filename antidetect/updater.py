"""
Update the app after its GUI quits, then start the GUI again.

Trap: Windows cannot replace a running program or a loaded module, so this script runs with
python -I and imports only the standard library, nothing of the app.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

# A console Python gets a hidden console of its own, out of the terminal that may close.
CREATION_FLAGS: int = (
    subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    if sys.platform == 'win32'
    else 0
)


class Updater:
    """
    Update command that runs once the GUI has quit, then the start of the GUI.
    """

    def __init__(self, plan: dict):
        self.update_argv: list[str] = plan['update']
        self.start_argv: list[str] = plan['start']
        self.cwd: str = plan['cwd']
        self.log_path: Path = Path(plan['log_path'])
        self.env: dict[str, str] = plan['env']
        self.program_paths: list[Path] = [Path(path) for path in plan['program_paths']]
        self.timeout_s: float = 900.0
        self.wait_count: int = 30

    @staticmethod
    def wait_for_gui():
        """
        Wait until the GUI quits: the pipe on the standard input closes with it.
        """
        sys.stdin.read()
        # The launcher of a Windows shortcut quits right after the GUI and holds its .exe till then.
        time.sleep(2.0)

    @staticmethod
    def is_in_use(program_path: Path) -> bool:
        """
        Check if a program runs, Windows does not open the file of a running one to write.
        """
        try:
            with program_path.open('r+b'):
                return False

        except FileNotFoundError:
            return False

        except PermissionError:
            return True

    def _wait_for_programs(self) -> list[Path]:
        """
        Return the programs of the app that still run after a wait.
        """
        used_paths: list[Path] = []
        for _ in range(self.wait_count):
            used_paths = [path for path in self.program_paths if self.is_in_use(path)]
            if not used_paths:
                break

            time.sleep(0.5)

        return used_paths

    def run_update(self):
        """
        Run the update command and write its output and exit code to the log.
        """
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.log_path.open('w', encoding='utf-8') as log:
            log.write(f'$ {subprocess.list2cmdline(self.update_argv)}\n')
            log.flush()
            # Trap: uv deletes some packages, stops at a program that runs, and the app is broken.
            used_paths: list[Path] = self._wait_for_programs()
            if used_paths:
                log.write(f'Another program runs {used_paths[0]}\n')
                return

            try:
                completed: subprocess.CompletedProcess = subprocess.run(
                    self.update_argv,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    timeout=self.timeout_s,
                    creationflags=CREATION_FLAGS,
                    check=False,
                )

            except (OSError, subprocess.TimeoutExpired) as error:
                log.write(f'{error}\n')
                return

            log.write(f'Exit code: {completed.returncode}\n')

    def start_gui(self):
        """
        Start the GUI the way it was started, with the version it updated to in its environment.
        """
        env: dict[str, str] = {**os.environ, **self.env}
        subprocess.Popen(
            self.start_argv,
            cwd=self.cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            creationflags=CREATION_FLAGS,
        )


def main():
    """
    Wait for the GUI to quit, update the app and start the GUI again.
    """
    updater: Updater = Updater(json.loads(sys.argv[1]))
    updater.wait_for_gui()
    updater.run_update()
    updater.start_gui()


if __name__ == '__main__':
    main()
