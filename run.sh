#!/usr/bin/env bash
# Linux and macOS: creates venv, installs dependencies, opens the GUI. Arguments go to main.py (e.g. ./run.sh list).
set -euo pipefail
cd "$(dirname "$0")"

IS_NEW_ENOUGH='import sys; sys.exit(sys.version_info < (3, 11))'

if [ -d .git ] && [ "${NO_UPDATE:-0}" != "1" ]; then
    head_before="$(git rev-parse HEAD 2>/dev/null || true)"
    git pull --ff-only || echo "git pull skipped: local changes or no network"
    # bash goes on with the copy of this file it opened: start the one git pull wrote.
    if [ "$(git rev-parse HEAD 2>/dev/null || true)" != "$head_before" ]; then
        NO_UPDATE=1 exec bash "./$(basename "$0")" "$@"
    fi
fi

venv_problem=''
# 1.x marked its venv with venv/installed: its playwright 1.50 needs pyee 12, patchright 13+.
if [ -f venv/installed ]; then
    venv_problem="The venv is from 1.x"
# 1.x asked for Python 3.10: nicegui 4 needs 3.11.
elif [ -d venv ] && ! venv/bin/python -c "$IS_NEW_ENOUGH" 2>/dev/null; then
    venv_problem="The venv has Python older than 3.11"
fi

if [ ! -d venv ] || [ -n "$venv_problem" ]; then
    # run.sh of 1.x activated the venv: python3 is the one that goes away with it, the next may be older.
    PATH="${PATH#"${VIRTUAL_ENV:-venv}/bin:"}"
    python_command=''
    for candidate in "${PYTHON:-}" python3 python3.15 python3.14 python3.13 python3.12 python3.11; do
        if [ -n "$candidate" ] && command -v "$candidate" >/dev/null \
            && "$candidate" -c "$IS_NEW_ENOUGH" 2>/dev/null; then
            python_command="$candidate"
            break
        fi
    done
    if [ -z "$python_command" ]; then
        echo "Python 3.11 or newer is needed: https://www.python.org/downloads/"
        exit 1
    fi
    if [ -n "$venv_problem" ]; then
        echo "$venv_problem: creating it again..."
        rm -rf venv
    fi
    echo "Creating virtual environment..."
    "$python_command" -m venv venv
fi
source venv/bin/activate

echo "Installing dependencies..."
python -m pip install --quiet --upgrade pip
python -m pip install --quiet -r requirements.txt

if ! python main.py browsers | grep -q '^chrome  *ready'; then
    echo "Google Chrome not found: installing Chromium for the chromium browser..."
    python -m patchright install --no-shell chromium
fi

exec python main.py "$@"
