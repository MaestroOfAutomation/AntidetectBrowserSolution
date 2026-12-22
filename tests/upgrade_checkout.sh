#!/usr/bin/env bash
# Папки git прошлых версий обновляются их же run.sh или run.bat до текущего коммита: 2.x командой list, 1.x окном.
# Только для CI и контейнеров, 1.x открывает приложение на порту 8188: bash tests/upgrade_checkout.sh v2.10.0 040fc68
set -euo pipefail

new_commit="$(git rev-parse HEAD)"
work_path="$(mktemp -d)"
remote_path="$work_path/remote.git"
git clone --quiet --bare . "$remote_path"

start() {
    if [ "${OS:-}" = Windows_NT ]; then
        # Без ввода pause в конце run.bat не ждёт клавишу.
        cmd //c "run.bat $* < NUL"
    else
        bash run.sh "$@"
    fi
}

clone_old() {
    git -C "$remote_path" branch --force main "$1"
    git clone --quiet --branch main "$remote_path" "$2"
    git -C "$remote_path" branch --force main "$new_commit"
    cd "$2"
}

echo "== $1: its script pulls this commit and keeps the profile"
clone_old "$1" "$work_path/current"
NO_UPDATE=1 start create Shop
start list | tee "$work_path/list.txt"
grep --quiet Shop "$work_path/list.txt"
test "$(git rev-parse HEAD)" = "$new_commit"
test -d user_data/backups

echo "== $2: the script of 1.x pulls this commit, makes a new venv and opens the app"
clone_old "$2" "$work_path/legacy"
python -m venv venv
if [ "${OS:-}" = Windows_NT ]; then
    touch venv/Lib/site-packages/installed
else
    touch venv/installed
fi
start > "$work_path/legacy.log" 2>&1 &
if ! curl --silent --fail --retry 300 --retry-delay 2 --retry-all-errors http://127.0.0.1:8188/api/profiles; then
    tail -50 "$work_path/legacy.log"
    exit 1
fi
test "$(git rev-parse HEAD)" = "$new_commit"
test ! -e venv/installed
test ! -e venv/Lib/site-packages/installed
