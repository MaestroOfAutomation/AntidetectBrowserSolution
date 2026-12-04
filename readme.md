<div align="center">

<img src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/antidetect/gui/favicon.svg" width="84" height="84" alt="">

# AntidetectBrowserSolution

**Browser profiles that look like separate, ordinary people.**<br>
An antidetect browser with a GUI and a Python library, built on your real Google Chrome.

[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/downloads/)
[![Windows | macOS | Linux](https://img.shields.io/badge/runs%20on-Windows%20%7C%20macOS%20%7C%20Linux-5b5bd6)](#quick-start)
[![Tests](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/actions/workflows/ci.yml/badge.svg)](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-2ea44f)](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/LICENSE)
[![Telegram](https://img.shields.io/badge/Telegram-join-26A5E4?logo=telegram&logoColor=white)](https://t.me/maestroofautomation)

[Quick start](#quick-start) · [Python library](#python-library) · [API and CDP](#local-api-and-cdp) · [Docker](#docker) · [Telegram](https://t.me/maestroofautomation)

<br>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-profiles-dark.png">
  <img alt="Profiles in the GUI" src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-profiles-light.png">
</picture>

</div>

<table>
<tr>
<td align="center" width="33%"><h3>9 of 10</h3>public bot detectors pass</td>
<td align="center" width="33%"><h3>0 of 37</h3>consistency checks fail</td>
<td align="center" width="33%"><h3>0.6 s</h3>to start a profile</td>
</tr>
</table>

## Why it passes

Most antidetect browsers inject a made-up fingerprint with JavaScript, and detectors catch the
seams: a Chrome 136 engine behind a Chrome 130 User-Agent, workers that report the real GPU,
Playwright's `__pwInitScripts`. AntidetectBrowserSolution starts your real Google Chrome through
[patchright](https://github.com/Kaliiiiiiiiii-Vinyzu/patchright-python) and changes only what
a real person behind that proxy would have different: IP, timezone, language, geolocation and
WebRTC.

The same computer on the same day, version 1.x against 2.0
([bench](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/tree/main/bench)):

| Detector | 1.x, injected fingerprint | 2.0, real Chrome |
|---|---|---|
| Own probe: User-Agent, Client Hints, headers, workers, WebGL | ❌ 11 of 37 checks fail | ✅ 0 fail |
| [bot.sannysoft.com](https://bot.sannysoft.com/) | ✅ | ✅ |
| [CreepJS](https://abrahamjuliot.github.io/creepjs/) | ❌ stealth 20 %, 4 red sections | ✅ headless 0 %, stealth 0 % |
| [rebrowser bot-detector](https://bot-detector.rebrowser.net/) | ❌ 3 red | ✅ 0 red |
| [BrowserScan](https://www.browserscan.net/bot-detection) | ✅ Normal | ✅ Normal |
| [Pixelscan](https://pixelscan.net/fingerprint-check) | ❌ masking detected | ✅ consistent |
| [deviceandbrowserinfo.com](https://deviceandbrowserinfo.com/are_you_a_bot) | ❌ you are a bot | ✅ you are human |
| [Fingerprint Pro playground](https://demo.fingerprint.com/playground) | ❌ bad bot, tampering | ✅ not detected, suspect score 0 |
| [iphey.com](https://iphey.com/) | ❌ unreliable | ✅ trustworthy |
| [bot.incolumitas.com](https://bot.incolumitas.com/) | ❌ 4 fail | ⚠️ 1 fail\* |
| [Brotector](https://ttlns.github.io/brotector/) | ❌ crashes the tab | ✅ 0 detections, a Playwright click too |
| **Total** | **2 of 11** | **10 of 11** |

<sub>\* The old fpscanner `WEBDRIVER` test, which 1.x fails too. The start time is a headless
profile without a proxy, from the call to the local API until Chrome is ready.</sub>

## What you get

- **A profile is a person.** Own cookies, logins, history and tabs, own proxy, timezone,
  language, geolocation and WebRTC policy. Timezone, language and geolocation follow the exit IP
  unless you set them.
- **Proxy pool.** Paste a list in any format. Each proxy is checked through itself: exit IP,
  country, city, timezone, latency. Mobile proxies take a rotation link. A dead proxy stops the
  start with a plain error instead of leaking your real IP.
- **SOCKS5 with a password.** Chrome cannot log in to one, so a small local relay does it.
- **Bulk work.** Select many profiles to start, stop, tag, give a proxy or delete. One click
  makes a profile per proxy.
- **Automation.** A Playwright context from Python, a local REST API and a CDP address for every
  profile.
- **Clean window.** No warning bar about command-line flags. Close the window and the profile
  shows as stopped.
- **Light and dark theme**, keys `/` to search, `N` for a new item and `Ctrl+S` to save, its own
  window with `--native`.

| Editor | Proxy pool | Paste a list |
|---|---|---|
| ![Editor](https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-editor-light.png) | ![Proxies](https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-proxies-light.png) | ![Add proxies](https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-proxies-add-light.png) |

## Quick start

You need Python 3.11+ and Google Chrome. Without Chrome the script installs Chromium.

```bash
git clone https://github.com/MaestroOfAutomation/AntidetectBrowserSolution.git
cd AntidetectBrowserSolution
./run.sh      # macOS, Linux
run.bat       # Windows
```

The GUI opens at http://127.0.0.1:8188. Each start pulls updates with `git pull` and installs
what changed in `venv`. Profiles live in `user_data/`, and `ANTIDETECT_HOME` moves them.

Coming from 1.x? Run your old `run.sh` or `run.bat` as always. Profiles, proxies, tabs, cookies
and logins convert on the first start, and the 1.x files stay untouched
([details](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/antidetect/legacy/README.md)).

## Python library

```bash
pip install git+https://github.com/MaestroOfAutomation/AntidetectBrowserSolution.git
patchright install --no-shell chromium   # only without Google Chrome
```

```python
import asyncio

from antidetect import AsyncAntidetect


async def main():
    async with AsyncAntidetect(profile='work', proxy='user:pass@1.2.3.4:8080') as context:
        page = await context.new_page()
        await page.goto('https://www.browserscan.net')


asyncio.run(main())
```

```python
from antidetect import Antidetect

with Antidetect(proxy='socks5://user:pass@1.2.3.4:1080', headless='virtual') as context:
    page = context.new_page()
    page.goto('https://example.com')
```

The context is a patchright one, so the Playwright API you know works as is. Profiles are shared
with the GUI: create one there, drive it from a script, open it again by hand.

<details>
<summary><b>All arguments</b></summary>

| Argument | Meaning |
|---|---|
| `profile` | Name of a saved profile, created on first use. The arguments below update it. Without `profile` the profile is thrown away on exit |
| `proxy` | Any [proxy format](#proxy-formats) or the dict of Playwright and Camoufox: `{'server': ..., 'username': ..., 'password': ...}`. The exit IP sets the timezone, languages and geolocation |
| `headless` | `True`: headless Chrome, which says `HeadlessChrome` in its User-Agent and has an 800×600 screen. `'virtual'`: a normal window on an Xvfb screen (Linux, `apt install xvfb`), the way to run on a server |
| `browser` | `chrome` or `chromium`. Default: Chrome when it is installed, else Chromium |
| `timezone`, `language` | Instead of the values of the exit IP: `'Europe/Paris'`, `'fr-FR'` |
| `webrtc` | `proxy_only` (default): no UDP past the proxy, a page sees no ICE candidates. `real`: as is. `disabled`: no candidates even without a proxy |
| `start_urls` | Pages to open when the profile has no saved tabs |
| `window` | Window size, `(1440, 900)`. Default: a common size, picked once per profile |
| `cdp` | Also open a CDP port. Its address is in `.cdp_url` (async) |
| `user_data_dir` | Keep the browser data of a throwaway profile in this folder |
| `data_path` | Data folder of the profiles, by default the same as the app |

The library logs nothing until you ask: `from loguru import logger; logger.enable('antidetect')`.

</details>

## Local API and CDP

The running app serves an API on the same port:

```bash
curl -X POST localhost:8188/api/profiles -H 'content-type: application/json' \
     -d '{"name": "shop-2", "proxy": "http://user:pass@1.2.3.4:8080"}'
curl -X POST 'localhost:8188/api/profiles/shop-2/start?headless=true'
curl -X POST localhost:8188/api/profiles/shop-2/stop
```

```python
browser = await playwright.chromium.connect_over_cdp('ws://localhost:8188/cdp/shop-2')
page = await browser.contexts[0].new_page()
```

Connect with patchright, [rebrowser-puppeteer](https://github.com/rebrowser/rebrowser-patches)
or another client that does not call `Runtime.enable`: plain Playwright and Puppeteer give
themselves away through it. Without `--token` the API answers only `localhost` and refuses
requests from web pages of other sites. With `--token` or `ANTIDETECT_TOKEN`, every request needs
the `X-Token` header.

Guide: [docs/api.md](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/api.md).
Contract: [docs/openapi.json](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/openapi.json),
also served at `GET /api/openapi.json`.

## Docker

```bash
docker compose up --build    # GUI and API at http://127.0.0.1:8188, profiles in ./docker-data
```

Browsers run with a window on a virtual display. Google builds no Chrome for Linux arm64, so
there new profiles use Chromium, which detectors that look for the Google Chrome brand flag: run
the image on amd64. Without a GPU Chrome has no WebGL. Without a proxy the clock of the
container is UTC: set `TZ` to the zone of the server, or give profiles a proxy.

<details>
<summary><b>Command line</b></summary>

```bash
python main.py                                   # GUI, same as: python main.py gui
python main.py gui --port 8188 --native          # own window, needs: pip install pywebview
python main.py browsers                          # which browsers are ready
python main.py proxies add proxies.txt --tag mobile
python main.py proxies check                     # exit IP, country, timezone of every proxy
python main.py create shop-1 --proxy socks5://user:pass@1.2.3.4:1080 --tag shop
python main.py start shop-1 --cdp                # print a CDP address for automation
python main.py list
python main.py delete shop-1
```

After `pip install` the same commands run as `antidetect ...`.

</details>

<details>
<summary><b>Proxy formats</b></summary>

`http`, `https` and `socks5`, with or without a password:

```text
socks5://user:pass@host:port      http://host:port        host:port (http)
host:port:user:pass               user:pass@host:port     user:pass:host:port
socks5:host:port:user:pass        socks5h://...           # comments and blank lines are skipped
```

Before a start the proxy is checked through itself. A dead proxy stops the start.

</details>

<details>
<summary><b>Check a profile against detectors</b></summary>

```bash
python -m bench --target current --browser chrome --out bench/out/chrome
python -m bench.report chrome    # markdown table of one or more runs
```

`bench` opens a profile, visits the detector sites of
[bench/sites.py](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/bench/sites.py),
reads their verdicts from an isolated world the page cannot see, saves screenshots and runs its
own probe: 37 checks that the User-Agent, Client Hints, headers, workers, WebGL and `navigator`
agree.

</details>

<details>
<summary><b>Good to know</b></summary>

- Profiles on one computer share its GPU, screen and fonts: they differ by storage, IP,
  timezone and language.
- Google Chrome ignores `--load-extension` since version 137. The app loads the `extensions`
  folder with a feature flag that Google may remove. Then install extensions from the Chrome Web
  Store inside a profile, or use Chromium.
- On macOS Chrome keeps the system UI language for `Intl`. `navigator.languages` and
  `Accept-Language` follow the proxy.

</details>

## Community

Questions, ideas and news: [Telegram](https://t.me/maestroofautomation).

## Development

```bash
pip install -e ".[dev]"
pytest -q && ruff check .
```

Every pull request runs the tests on Windows, macOS and Linux. Changes:
[CHANGELOG.md](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/CHANGELOG.md).

## License

[MIT](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/LICENSE)
