import multiprocessing
import os
import sys
from pathlib import Path

ROOT_PATH = Path(__file__).resolve().parent
LEGACY_VENV_PATH = ROOT_PATH / 'venv'

# run.sh of 1.x goes on with its old lines after git pull: pip install into its venv, then main.py.
if (
    os.name == 'posix'
    and (LEGACY_VENV_PATH / 'installed').exists()
    and Path(sys.prefix).resolve() == LEGACY_VENV_PATH.resolve()
):
    os.execvp('bash', ['bash', str(ROOT_PATH / 'run.sh'), *sys.argv[1:]])

# 1.x asked for Python 3.10.
if sys.version_info < (3, 11):  # noqa: UP036
    sys.exit(
        'AntidetectBrowserSolution 2.0 needs Python 3.11 or newer: install it from '
        'https://www.python.org/downloads/ and start run.sh or run.bat again.',
    )

# The Windows build without a console has 'sys.stdout = None', uvicorn calls 'sys.stdout.isatty()'.
if sys.stdout is None:
    sys.stdout = open(os.devnull, 'w', encoding='utf-8')  # noqa: SIM115
if sys.stderr is None:
    sys.stderr = open(os.devnull, 'w', encoding='utf-8')  # noqa: SIM115

from antidetect.cli import Cli  # noqa: E402

if __name__ in ('__main__', '__mp_main__'):
    # The window of a built app is a child: 'AntidetectBrowserSolution --multiprocessing-fork ...'.
    multiprocessing.freeze_support()
    Cli().run()
