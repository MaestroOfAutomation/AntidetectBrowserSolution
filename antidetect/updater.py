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
        self.timeout_s: float = 900.0

    @staticmethod
    def wait_for_gui():
        """
        Wait until the GUI quits: the pipe on the standard input closes with it.
        """
        sys.stdin.read()
        # The launcher of a Windows shortcut quits right after the GUI and holds its .exe till then.
        time.sleep(2.0)

    def run_update(self):
        """
        Run the update command and write its output and exit code to the log.
        """
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.log_path.open('w', encoding='utf-8') as log:
            log.write(f'$ {subprocess.list2cmdline(self.update_argv)}\n')
            log.flush()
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
