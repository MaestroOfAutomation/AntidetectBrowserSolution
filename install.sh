#!/bin/sh
# macOS and Linux: installs uv, Python 3.13, AntidetectBrowserSolution and its shortcut. Run it again to update.
# curl -LsSf https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/releases/latest/download/install.sh | sh
set -eu

python='3.13'
# pywebview gives the app its own window on macOS; on Linux it needs GTK or Qt, so the GUI opens in the browser.
case "$(uname -s)" in
    Darwin) package='antidetect[native]' ;;
    *) package='antidetect' ;;
esac

# Trap: for '3.13' uv also takes a Python for Intel on Apple silicon, and Google Chrome then runs through Rosetta.
# An Intel Mac answers "unknown oid 'hw.optional.arm64'".
if [ "$(sysctl -n hw.optional.arm64 2>/dev/null)" = 1 ]; then
    python='cpython-3.13-macos-aarch64-none'
fi

if ! command -v uv >/dev/null 2>&1; then
    echo 'Installing uv, the Python package manager of Astral...'
    if command -v curl >/dev/null 2>&1; then
        curl -LsSf https://astral.sh/uv/install.sh | sh
    elif command -v wget >/dev/null 2>&1; then
        wget -qO- https://astral.sh/uv/install.sh | sh
    else
        echo 'curl or wget is needed to download uv' >&2
        exit 1
    fi
    # The uv installer adds its folder to PATH for new terminals only.
    PATH="${UV_INSTALL_DIR:-${XDG_BIN_HOME:-$HOME/.local/bin}}:$PATH"
fi

# update-shell writes the tool folder into the shell profile only while it is not on PATH yet.
uv tool update-shell
PATH="$(uv tool dir --bin):$PATH"
echo 'Installing AntidetectBrowserSolution with Python 3.13...'
uv tool install --upgrade --python "$python" "$package"

if ! antidetect browsers | grep -q '^chrome  *ready'; then
    echo 'Google Chrome not found: downloading Chromium for the chromium browser...'
    antidetect browsers --install
fi

antidetect shortcut
echo
echo 'AntidetectBrowserSolution is installed. Start it from Applications or the app menu,'
echo 'or run "antidetect" in a new terminal. Run this script again to update it.'
