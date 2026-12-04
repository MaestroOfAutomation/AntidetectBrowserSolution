# Changelog

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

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
