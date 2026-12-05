<div align="center">

<img src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/antidetect/gui/favicon.svg" width="84" height="84" alt="">

# AntidetectBrowserSolution

**Browser profiles that look like separate, ordinary people.**<br>
An antidetect browser with a GUI and a Python library, built on your real Google Chrome.

[![PyPI](https://img.shields.io/pypi/v/antidetect?color=5b5bd6&label=pypi)](https://pypi.org/project/antidetect/)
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
<td align="center" width="33%"><h3>12 of 14</h3>public bot detectors pass</td>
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

On a desktop with Google Chrome ([bench](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/tree/main/bench/)):

| Detector | Result |
|---|---|
| Own probe: User-Agent, Client Hints, headers, workers, WebGL | ✅ 0 of 37 checks fail |
| [bot.sannysoft.com](https://bot.sannysoft.com/) | ✅ |
| [CreepJS](https://abrahamjuliot.github.io/creepjs/) | ✅ headless 0 %, stealth 0 % |
| [rebrowser bot-detector](https://bot-detector.rebrowser.net/) | ✅ 0 red |
| [BrowserScan](https://www.browserscan.net/bot-detection) | ✅ Normal |
| [Pixelscan](https://pixelscan.net/fingerprint-check) | ✅ consistent |
| [deviceandbrowserinfo.com](https://deviceandbrowserinfo.com/are_you_a_bot) | ✅ you are human |
| [Fingerprint Pro playground](https://demo.fingerprint.com/playground) | ✅ no bot, no tampering |
| [iphey.com](https://iphey.com/) | ✅ trustworthy |
| [bot.incolumitas.com](https://bot.incolumitas.com/) | ⚠️ 1 fail\* |
| [Brotector](https://ttlns.github.io/brotector/) | ✅ 0 detections, a Playwright click too |
| [fingerprint-scan.com](https://fingerprint-scan.com/) | ⚠️ bot score 15 of 100 |
| [BrowserScan fingerprint](https://www.browserscan.net/) | ✅ authenticity 100 % |
| [Pixelscan bot check](https://pixelscan.net/bot-check) | ✅ definitely a human |
| [Selenium Detector](https://hmaker.github.io/selenium-detector/) | ✅ 0 detections |

<sub>\* Only the old fpscanner `WEBDRIVER` test fails. The start time is a headless profile
without a proxy, from the call to the local API until Chrome is ready.</sub>

### Next to other tools

The same bench for each tool in one Linux container on the same day: the same IP, timezone,
screen and fonts, no proxy. The container has no GPU, so Chrome turns WebGL off there.

| Detector | AntidetectBrowserSolution | Camoufox | SeleniumBase | Playwright |
|---|---|---|---|---|
| Own probe | ✅ 0 of 37 fail | ✅ 0 of 26 fail\* | ✅ 0 of 37 fail | ❌ 3 of 37 fail |
| bot.sannysoft.com | ❌ no WebGL | ✅ | ❌ no WebGL | ❌ webdriver, SwiftShader |
| CreepJS | ✅ | ⚠️ canvas | ✅ | ❌ 33 % headless |
| rebrowser bot-detector | ✅ | ✅ | ❌ Runtime.enable | ❌ 4 red |
| BrowserScan | ✅ | ✅ | ✅ | ❌ robot |
| Pixelscan | ❌ masking | ❌ masking | ❌ masking | ❌ masking, automation |
| deviceandbrowserinfo.com | ✅ | ✅ | ❌ bot | ❌ bot |
| Fingerprint Pro playground | ✅ | ✅ | ✅ | ❌ bad bot |
| iphey.com | ⚠️ no verdict | ✅ | ⚠️ no verdict | ❌ unreliable |
| bot.incolumitas.com | ⚠️ 1 fail† | ❌ 1 fail | ⚠️ 1 fail† | ❌ 3 fail |
| Brotector | ✅ | ✅ | ❌ runtime.enabled | ❌ tab crashed |
| fingerprint-scan.com | ⚠️ bot score 39 | ⚠️ bot score 6 | ❌ bot score 99 | ❌ bot score 100 |
| BrowserScan fingerprint | ✅ 100 % | ✅ 100 % | ✅ 100 % | ❌ 95 %, bot |
| Pixelscan bot check | ✅ human | ✅ human | ❌ CDP | ❌ webdriver, CDP |
| Selenium Detector | ✅ | ✅ | ✅ | ✅ |
| **Passed** | **10 of 15** | **11 of 15** | **6 of 15** | **1 of 15** |

<sub>\* Firefox has no Client Hints and no `window.chrome`: 11 checks do not apply. † The old
fpscanner `WEBDRIVER` test. Camoufox 0.5.9 with its default fingerprint, which reports a GPU it
does not have; SeleniumBase 4.59.2 in its Stealthy Playwright Mode; Playwright 1.65.3 with Google
Chrome 158. December 2026, repeat it with [bench/compare.Dockerfile](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/bench/compare.Dockerfile).</sub>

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
- **abs, our own Chromium.** A profile gets the graphics card, CPU, memory and screen of a
  Windows, macOS or Linux computer, set inside the browser with no scripts on the pages. See
  [abs](#abs-our-own-chromium).
- **Clean window.** No warning bar about command-line flags. Close the window and the profile
  shows as stopped.
- **Light and dark theme**, keys `/` to search, `N` for a new item and `Ctrl+S` to save, its own
  window with `--native`.

| Editor | Proxy pool | Paste a list |
|---|---|---|
| <picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-editor-dark.png"><img alt="Editor" src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-editor-light.png"></picture> | <picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-proxies-dark.png"><img alt="Proxies" src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-proxies-light.png"></picture> | <picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-proxies-add-dark.png"><img alt="Add proxies" src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-proxies-add-light.png"></picture> |

## Quick start

Windows, in PowerShell:

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/releases/latest/download/install.ps1 | iex"
```

macOS and Linux:

```bash
curl -LsSf https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/releases/latest/download/install.sh | sh
```

The script installs [uv](https://docs.astral.sh/uv/) with a Python 3.13 of its own, then the app,
and adds it to the Start menu and the desktop, Applications or the app menu. Without Google Chrome
it downloads Chromium. Start the app from there or with `antidetect`: the GUI opens in its own
window on Windows and macOS, and at http://127.0.0.1:8188 on Linux. Profiles live in
`~/.antidetect-browser-solution`, and `ANTIDETECT_HOME` moves them.

<details>
<summary><b>Other ways to install</b></summary>

The package is [antidetect on PyPI](https://pypi.org/project/antidetect/):

```bash
uv tool install "antidetect[native]"   # or: pipx install "antidetect[native]"
antidetect shortcut                    # Start menu, Applications or app menu
uvx antidetect                         # run without installing
```

`[native]` adds pywebview for the window of its own on Windows and macOS. Without Google Chrome
run `antidetect browsers --install` once.

From the source, with `git pull` on every start:

```bash
git clone https://github.com/MaestroOfAutomation/AntidetectBrowserSolution.git
cd AntidetectBrowserSolution
./run.sh      # macOS, Linux
run.bat       # Windows
```

A checkout keeps profiles in `user_data/` and extensions in `extensions/`. To switch to the
installed app, move them to `~/.antidetect-browser-solution/` and
`~/.antidetect-browser-solution/extensions/`.

</details>

### Updates

Once a day the app asks PyPI for the latest version and then shows **Update to** in its header.
**Update and restart** there quits the app, updates it and opens it again; the output is in
`logs/update.log` of the data folder. Or quit the app and run the install script again, or the
command of your install:

```bash
uv tool upgrade antidetect    # pipx upgrade antidetect, pip install -U antidetect
```

A checkout updates itself on start. The check is one request to `pypi.org/pypi/antidetect/json`
and one to the releases of this repository on GitHub, without your profiles or settings.
Settings → Updates turns it off.

## abs, our own Chromium

abs is Chromium 158 built by this project. Each profile gets a device of its own: graphics card,
CPU cores, memory and screen, plus the time zone, languages, position and WebRTC address of its
proxy. Windows, frames, workers and HTTP headers report the same values, and no JavaScript is
injected. Builds exist for macOS on Apple silicon so far. abs has the version of its Chromium:
abs 158.0.8127.108 is Chromium 158.0.8127.108, the version of Google Chrome 158.0.8127.108.

Pick abs as the browser of a profile and press **Download abs** under it; a profile on abs that
starts without it offers the download too. Settings → abs and the command line do the same:

```bash
antidetect abs install    # the newest build from GitHub Releases, about 110 MB
antidetect abs            # which abs runs and whether a newer build is out
```

Builds go to `~/.antidetect-browser-solution/abs/`. Once a day the app asks GitHub for a new
build and downloads it by itself. Profiles start on the new build, and the ones that still run
keep the previous build.

**Widevine.** Google does not let others share its Widevine module and on-device AI library, so
abs copies them from your Google Chrome. Without them protected video does not play and sites see
a browser unlike Chrome: install Google Chrome, then press **Add from Google Chrome** in the abs
card.

**Device.** Pick abs in the editor of a profile, then the operating system and the device. Auto
draws one from the seed of the profile: **New device** draws another. Or pick a model from the
list and change its graphics card, cores, memory or screen. On the OS of your computer abs keeps
its real hardware: your GPU draws the pixels, so its name has to match them. Another OS than yours
shows to some sites in the TCP/IP of the connection.

**Own build.** Settings → Browsers → Own build of abs takes a binary, abs.app or its folder.
Install a downloaded archive with `antidetect abs install ~/Downloads/abs-<version>-macos-arm64.tar.xz`:
unpacked by a double click, abs keeps the download mark of macOS, and macOS refuses to start it
until you allow it in System Settings → Privacy & Security.

## Python library

```bash
pip install antidetect
antidetect browsers --install   # only without Google Chrome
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
| `browser` | `chrome`, `chromium` or `abs`. Default: Chrome when it is installed, else Chromium |
| `timezone`, `language` | Instead of the values of the exit IP: `'Europe/Paris'`, `'fr-FR'` |
| `webrtc` | `proxy_only` (default): no UDP past the proxy, a page sees no ICE candidates. `real`: as is. `disabled`: no candidates even without a proxy |
| `fingerprint_platform` | abs: `windows`, `macos` or `linux`, the OS of its device. Default: the OS of this computer |
| `device` | abs on another OS: a model of the editor list, such as `windows-rtx-3060` or `macbook-air-136-m2-16` (all in `antidetect.constants.DEVICE_PRESETS_BY_PLATFORM`). Default: Auto, drawn from the seed |
| `fingerprint_config` | abs: keys of its identity file over the device and the proxy, `{'device_memory': 32}`. `None` drops a key |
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
docker run -d --name antidetect -p 127.0.0.1:8188:8188 --shm-size 2g \
  -v antidetect-data:/data ghcr.io/maestroofautomation/antidetect-browser-solution
```

The GUI and the API are at http://127.0.0.1:8188, profiles stay in the volume `antidetect-data`.
To update, pull the image, remove the container and run it again. In a checkout
`docker compose up --build` builds the image and keeps profiles in `./docker-data`.

Browsers run with a window on a virtual display. Google builds no Chrome for Linux arm64, so
there new profiles use Chromium, which detectors that look for the Google Chrome brand flag: run
the image on amd64. Without a GPU Chrome has no WebGL. Without a proxy the clock of the
container is UTC: set `TZ` to the zone of the server, or give profiles a proxy.

<details>
<summary><b>Command line</b></summary>

```bash
antidetect                                   # GUI, same as: antidetect gui
antidetect gui --port 8188 --native          # own window, needs: antidetect[native]
antidetect browsers                          # which browsers are ready
antidetect proxies add proxies.txt --tag mobile
antidetect proxies check                     # exit IP, country, timezone of every proxy
antidetect create shop-1 --proxy socks5://user:pass@1.2.3.4:1080 --tag shop
antidetect start shop-1 --cdp                # print a CDP address for automation
antidetect list
antidetect delete shop-1
antidetect shortcut --remove                 # delete the shortcuts
```

In a checkout the same commands run as `python main.py ...`.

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
agree. [bench/compare.Dockerfile](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/bench/compare.Dockerfile) runs the same bench for other tools,
all in one Linux image.

</details>

<details>
<summary><b>Good to know</b></summary>

- Profiles of earlier versions convert on the first start, and their files stay untouched
  ([details](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/antidetect/legacy/README.md)).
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
