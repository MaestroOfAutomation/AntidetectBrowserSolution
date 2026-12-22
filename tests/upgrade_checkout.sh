#!/usr/bin/env bash
# Папки git прошлых версий обновляются их же run.sh или run.bat до этого коммита: 1.x окном, остальные командой list.
# Только для CI и контейнеров, 1.x открывает приложение на порту 8188:
# bash tests/upgrade_checkout.sh 040fc68 v3.0.1 v2.10.0
set -euo pipefail

legacy_commit="$1"
shift
work_path="$(mktemp -d)"
remote_path="$work_path/remote.git"

# До выпуска у этого коммита номер прошлого: копию данных приложение делает, только когда номер новый.
git clone --quiet . "$work_path/next"
cd "$work_path/next"
sed -i.old "s/^__version__ = .*/__version__ = '99.0.0'/" antidetect/__init__.py
# После commit git сам убирает папку в фоне, и clone --bare падает на его maintenance.lock.
git config maintenance.auto false
git -c user.name=ci -c user.email=ci@example.com commit --quiet --message 'next version' antidetect/__init__.py
new_commit="$(git rev-parse HEAD)"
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

for tag in "$@"; do
    echo "== $tag: its script pulls this commit and keeps the profile"
    clone_old "$tag" "$work_path/$tag"
    NO_UPDATE=1 start create Shop
    start list | tee "$work_path/list.txt"
    grep --quiet Shop "$work_path/list.txt"
    test "$(git rev-parse HEAD)" = "$new_commit"
    test -d user_data/backups
done

echo "== $legacy_commit: the script of 1.x pulls this commit, makes a new venv and opens the app"
clone_old "$legacy_commit" "$work_path/legacy"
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
