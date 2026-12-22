#!/usr/bin/env bash
# Приложение после install.sh или install.ps1: файлы этого коммита, браузеры, cookies, страница и
# ярлыки. Только для CI: ярлыки удаляет.
set -euo pipefail

PATH="$HOME/.local/bin:$PATH"
version="$(sed -n "s/^__version__ = '\(.*\)'$/\1/p" antidetect/__init__.py)"
test "$(antidetect --version)" = "AntidetectBrowserSolution $version"

# Номер у выпуска на PyPI бывает тот же, а файлы нет.
python="$(uv tool dir)/antidetect/bin/python"
if [ "${OS:-}" = Windows_NT ]; then
    python="$(uv tool dir)/antidetect/Scripts/python.exe"
fi
package_path="$("$python" -I -c 'import antidetect, pathlib; print(pathlib.Path(antidetect.__file__).parent.as_posix())')"
diff --recursive --brief --strip-trailing-cr --exclude __pycache__ antidetect "$package_path"

antidetect browsers
"$python" tests/cookies_check.py chrome
antidetect gui --no-show --port 8199 &
gui_pid=$!
curl --silent --fail --retry 30 --retry-delay 2 --retry-all-errors http://127.0.0.1:8199/ > /dev/null
kill "$gui_pid"

if [ "$(uname -s)" = Darwin ] && [ "${CI:-}" = true ]; then
    # Приложение-скрипт macOS 15 открывает через Rosetta, Python с python.org там не загрузит пакеты для ARM.
    # На своём Маке open взял бы настоящую папку данных.
    open -n --env BROWSER=true "$HOME/Applications/AntidetectBrowserSolution.app"
    curl --silent --fail --retry 30 --retry-delay 2 --retry-all-errors http://127.0.0.1:8188/ > /dev/null
    pkill -f antidetect-gui
fi

removed="$(antidetect shortcut --remove)"
echo "$removed"
test "$(echo "$removed" | wc -l)" -eq "$([ "${OS:-}" = Windows_NT ] && echo 2 || echo 1)"
