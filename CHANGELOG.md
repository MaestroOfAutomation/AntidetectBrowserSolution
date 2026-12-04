# Changelog

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [2.1.0] - 2026-12-04

### Added

- One command installs the app: `install.ps1` on Windows, `install.sh` on macOS and Linux. It sets
  up uv with Python 3.13, installs the app, downloads Chromium without Google Chrome and adds the
  app to the Start menu and the desktop, Applications or the app menu. Run it again to update.
- The package is on PyPI as `antidetect`: `uv tool install antidetect`, `pipx install antidetect`,
  `pip install antidetect`, or `uvx antidetect` without installing.
- `antidetect shortcut` adds the shortcuts, `--remove` deletes them. They start `antidetect-gui`:
  the GUI without a console, in its own window when pywebview is installed (`antidetect[native]`).
- Once a day the GUI asks PyPI for the latest version and shows a button with the update command
  in its header. Settings → Updates shows the command and turns the check off.
- Docker image `ghcr.io/maestroofautomation/antidetect-browser-solution`.

### Changed

- The package is `antidetect`, not `AntidetectBrowserSolution`. If you installed it from git, remove
  the old one first: `pip uninstall AntidetectBrowserSolution`.
- `run.sh` and `run.bat` stay for a git checkout and keep its `user_data/`.

## [2.0.0] - 2026-12-04

### Added

- Python library: `Antidetect` and `AsyncAntidetect` give a Playwright context of a profile.
- Local HTTP API and CDP relay with an OpenAPI contract: [docs/api.md](docs/api.md).
- Proxy pool. Each proxy is checked through itself: exit IP, country, city, timezone, latency.
  Mobile proxies take a rotation link. Timezone, language and geolocation of a profile follow
  its proxy.
- Bulk actions: start, stop, tag, give a proxy or delete many profiles at once; a profile per
  proxy in one click.
- Keys: `/` searches, `N` adds a profile or proxies, `Ctrl+S` or `⌘S` saves the editor.
- Download of the Chromium of patchright: the button in Settings or `antidetect browsers --install`.
- Docker image with a virtual display.
- `antidetect --version`.
- MIT license.

### Changed

- Profiles run in the installed Google Chrome through patchright, without a JavaScript
  fingerprint. Chromium is an option.
- New GUI with light and dark themes. `--native` opens it in its own window.
- A profile shows as stopped when you close its window, also on macOS, where Chrome keeps running
  without windows.
- The browser window has no warning bar about command-line flags.
- Proxy errors say what failed: the proxy does not answer, cannot be reached or refuses the
  password.
- `https://` proxies are used as HTTP proxies. `socks4` is refused with a message.
- Python 3.11 or newer. `run.sh` and `run.bat` make the venv again when it is from 1.x or has an
  older Python.
- Profiles, proxies, tabs and cookies of 1.x convert on the first start, and the 1.x files stay
  untouched. A proxy that 2.0 cannot use goes into the notes of its profile, and an unreadable
  `profiles.pkl` is skipped with an error in the log.

### Removed

- The BrowserForge fingerprint that 1.x injected with JavaScript.
