<div align="center">

<img src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/antidetect/gui/favicon.svg" width="84" height="84" alt="">

# AntidetectBrowserSolution

**Browser profiles that look like separate, ordinary people.**<br>
An antidetect browser with a GUI and a Python library. abs, our own Chromium, gives each<br>
profile a device of its own, and your real Google Chrome works too.

[![abs](https://img.shields.io/github/v/release/MaestroOfAutomation/AntidetectBrowserSolution?filter=abs*&display_name=release&label=own%20Chromium&color=5b5bd6)](#abs-our-own-chromium)
[![PyPI](https://img.shields.io/pypi/v/antidetect?color=5b5bd6&label=pypi)](https://pypi.org/project/antidetect/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/downloads/)
[![Windows | macOS | Linux](https://img.shields.io/badge/runs%20on-Windows%20%7C%20macOS%20%7C%20Linux-5b5bd6)](#quick-start)
[![Tests](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/actions/workflows/ci.yml/badge.svg)](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-2ea44f)](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/LICENSE)
[![Telegram](https://img.shields.io/badge/Telegram-join-26A5E4?logo=telegram&logoColor=white)](https://t.me/maestroofautomation)

[abs](#abs-our-own-chromium) · [Quick start](#quick-start) · [Benchmarks](#benchmarks) · [Python library](#python-library) · [API and CDP](#local-api-and-cdp) · [Docker](#docker) · [Telegram](https://t.me/maestroofautomation)

<br>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-profiles-dark.png">
  <img alt="Profiles in the GUI" src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-profiles-light.png">
</picture>

</div>

<table align="center">
<tr>
<td align="center" width="25%"><h3>14 of 14</h3>bot detectors pass<br>on abs</td>
<td align="center" width="25%"><h3>28 devices</h3>of Windows, macOS<br>and Linux on abs</td>
<td align="center" width="25%"><h3>0 of 37</h3>consistency checks<br>fail</td>
<td align="center" width="25%"><h3>0.5 s</h3>to start<br>a profile</td>
</tr>
</table>

## Why abs

Most antidetect browsers inject a made-up fingerprint with JavaScript, and detectors catch the
seams: a Chrome 136 engine behind a Chrome 130 User-Agent, workers that report the real GPU,
Playwright's `__pwInitScripts`. AntidetectBrowserSolution puts no scripts on pages. Each profile
runs one of two browsers:

| | abs, our own Chromium | Google Chrome |
|---|---|---|
| **What runs** | Chromium with the patches of this project, downloaded by the app | The Google Chrome of your computer, through [patchright](https://github.com/Kaliiiiiiiiii-Vinyzu/patchright-python) |
| **Device that sites see** | Your computer with noise of its own, or a device of another OS: graphics card, CPU cores, memory and screen | Your computer as it is |
| **Operating system** | The one of your computer, or Windows, macOS or Linux per profile | The one of your computer |
| **IP, timezone, language, geolocation, WebRTC** | Follow the proxy, set inside the browser | Follow the proxy of the profile |
| **Runs on** | macOS on Apple silicon, for now | Windows, macOS and Linux |

Only abs gives a profile a device of its own. Google Chrome cannot report another graphics card,
canvas or audio, and a script that changes them in the page leaves the seams that detectors look
for. abs changes them in its C++ code, so pages, frames, workers and HTTP headers all report the
same device. Profiles on Google Chrome draw the canvas, audio and WebGL of your computer, and a
site that keeps device fingerprints can link them as one computer.

Google Chrome with this app still makes sense: on the device of your computer it passes the same
14 detectors as abs, and it changes only what a real person behind that proxy would have
different. Take it on Windows, Linux and servers, where abs has no build yet, and when sites may
see your profiles as one computer. A third browser, Chromium of patchright, is there for servers
and unpacked extensions.

Full results: [Benchmarks](#benchmarks).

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
`~/.antidetect-browser-solution`, and `ANTIDETECT_HOME` moves them. On a Mac with Apple silicon,
[get abs](#get-abs) next.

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

Once a day the app asks PyPI for a new version and then shows **Update to** in its header.
**Update and restart** there quits the app, updates it and opens it again; the output goes to
`logs/update.log` of the data folder. Or quit the app and run the install script again, or the
command of your install:

```bash
uv tool upgrade antidetect    # pipx upgrade antidetect, pip install -U antidetect
```

A checkout updates itself on start. The check is one request to `pypi.org/pypi/antidetect/json`
and one to the releases of this repository on GitHub, without your profiles or settings.
Settings → Updates turns it off.

## abs, our own Chromium

> **macOS on Apple silicon for now.** Builds for Windows and Linux come later. On other systems
> the app runs Google Chrome or Chromium as before.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-abs-device-dark.png">
  <img align="right" width="360" alt="Device of a profile on abs" src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-abs-device-light.png">
</picture>

abs is Chromium with the patches of this project, built from the source of a Google Chrome
release and named after it: abs 158.0.8127.108 is Google Chrome 158.0.8127.108. It sets the
device of a profile and the time zone, languages, position and WebRTC address of its proxy in the
C++ code of the browser. Pages, frames, workers and HTTP headers see the same values, and no
JavaScript is injected.

### Get abs

Pick abs as the browser of a profile and press **Download abs** under it. A profile on abs that
starts without it offers the download too. Settings → abs and the command line do the same:

```bash
antidetect abs install   # the newest build, 110 MB
antidetect abs           # the build in use, a newer one
```

Builds go to `~/.antidetect-browser-solution/abs/`. Once a day the app asks GitHub for a new build
and downloads it by itself. Profiles start on the new build; the ones that still run keep the
previous build.

### Pick a device

In the editor of a profile on abs, pick the operating system, then the device: 6 Windows PCs,
20 Macs and 2 Linux PCs. **Auto** draws one from the seed of the profile, and **New device** draws
another. Change the graphics card, cores, memory or screen of any of them.

- On the OS of your computer abs keeps its real hardware: your GPU draws the pixels, so the name of
  the GPU has to match them. Profiles then differ by their noise.
- Another OS than yours shows to some sites in the TCP/IP of the connection, and some detectors
  still see your computer under a device of another OS.

### Widevine

Google does not let others share its Widevine module and on-device AI library, so abs copies them
from your Google Chrome. Without them protected video does not play, and sites see a browser unlike
Chrome: install Google Chrome, then press **Add from Google Chrome** in the abs card of Settings.

### Own build

Settings → Browsers → Own build of abs takes a binary, abs.app or its folder. Install a downloaded
archive with `antidetect abs install ~/Downloads/abs-<version>-macos-arm64.tar.xz`. An archive
unpacked by a double click keeps the download mark of macOS, and macOS refuses to start abs until
you allow it in System Settings → Privacy & Security.

## Benchmarks

Each browser on the same Mac on Apple silicon on the same day, December 2026: no proxy, a new
profile per run, the bench of this repository. abs and Google Chrome are profiles of this app, the
other tools run with their defaults. ✅ passes, ⚠️ a warning, ❌ caught.

| Detector | abs | Google Chrome | Camoufox | SeleniumBase | Playwright |
|---|:-:|:-:|:-:|:-:|:-:|
| Own probe, 37 checks | ✅ 0 fail | ✅ 0 fail | ✅ 0 of 26 fail† | ✅ 0 fail | ❌ 3 fail |
| [bot.sannysoft.com](https://bot.sannysoft.com/) | ✅ | ✅ | ✅ | ✅ | ❌ webdriver |
| [CreepJS](https://abrahamjuliot.github.io/creepjs/) | ✅ | ✅ | ⚠️ canvas | ✅ | ❌ 33 % headless |
| [rebrowser bot-detector](https://bot-detector.rebrowser.net/) | ✅ | ✅ | ✅ | ❌ Runtime.enable | ❌ 4 red |
| [BrowserScan](https://www.browserscan.net/bot-detection) | ✅ normal | ✅ normal | ✅ normal | ✅ normal | ❌ robot |
| [Pixelscan](https://pixelscan.net/fingerprint-check) | ✅ consistent | ✅ consistent | ❌ masking | ✅ consistent | ❌ automation |
| [deviceandbrowserinfo.com](https://deviceandbrowserinfo.com/are_you_a_bot) | ✅ human | ✅ human | ✅ human | ❌ bot | ❌ bot |
| [Fingerprint Pro playground](https://demo.fingerprint.com/playground) | ✅ | ✅ | ✅ | ✅ | ❌ bad bot |
| [iphey.com](https://iphey.com/) | ✅ trustworthy | ✅ trustworthy | ✅ trustworthy | ❌ unreliable | ❌ unreliable |
| [bot.incolumitas.com](https://bot.incolumitas.com/) | ✅\* | ✅\* | ❌ 1 fail | ✅\* | ❌ 3 fail |
| [Brotector](https://ttlns.github.io/brotector/) | ✅ | ✅ | ✅ | ❌ runtime.enabled | ❌ tab crashed |
| [fingerprint-scan.com](https://fingerprint-scan.com/) | ✅ person, score 15 | ✅ person, score 15 | ✅ person, score 10 | ❌ bot, score 75 | ❌ bot, score 100 |
| [BrowserScan fingerprint](https://www.browserscan.net/) | ✅ 100 % | ✅ 100 % | ❌ 90 % | ✅ 100 % | ❌ 95 %, bot |
| [Pixelscan bot check](https://pixelscan.net/bot-check) | ✅ human | ✅ human | ✅ human | ❌ CDP | ❌ webdriver, CDP |
| [Selenium Detector](https://hmaker.github.io/selenium-detector/) | ✅ | ✅ | ✅ | ✅ | ✅ |
| **Passed** | **14 of 14** | **14 of 14** | **10 of 14** | **8 of 14** | **1 of 14** |

<sub>\* 35 of 36 tests pass. The 36th, the old fpscanner `WEBDRIVER`, checks whether
`navigator.webdriver` exists, and every Chrome has it, also without automation. † Firefox has no
Client Hints and no `window.chrome`: 11 checks do not apply. Passed does not count the own probe.
abs runs on the device of the Mac, as a new profile does. Camoufox 0.5.9 with its default
fingerprint, which reports a GPU it does not have; SeleniumBase 4.59.2 in its Stealthy Playwright
Mode; Playwright 1.65.3 with Google Chrome 158. The start time is the median of 7 headless starts
of an abs profile without a proxy, from the call to the local API until abs is ready.</sub>

abs and Google Chrome pass the same 14: each detector looks at one browser at a time. What only abs
gives, a device of its own per profile, shows when a site compares profiles: see
[Why abs](#why-abs).

### Run it yourself

In a checkout:

```bash
python -m bench --target current --browser abs --out bench/out/abs
python -m bench --target current --browser chrome --out bench/out/chrome
python -m bench.report abs chrome    # markdown table of the runs
```

`bench` opens a profile, visits the detector sites of
[bench/sites.py](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/bench/sites.py),
reads their verdicts from an isolated world the page cannot see, saves screenshots and runs its
own probe: 37 checks that the User-Agent, Client Hints, headers, workers, WebGL and `navigator`
agree. `--target camoufox`, `seleniumbase` or `playwright` runs that tool with its defaults from a
Python that has it installed, and
[bench/compare.Dockerfile](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/bench/compare.Dockerfile)
runs them all in one Linux image.

## What you get

- **A device per profile** on abs: the graphics card, CPU, memory and screen of a Windows, macOS
  or Linux computer. See [abs](#abs-our-own-chromium).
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
| <picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-editor-dark.png"><img alt="Editor" src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-editor-light.png"></picture> | <picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-proxies-dark.png"><img alt="Proxies" src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-proxies-light.png"></picture> | <picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-proxies-add-dark.png"><img alt="Add proxies" src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-proxies-add-light.png"></picture> |

## Python library

```bash
pip install antidetect
antidetect abs install          # abs, on a Mac with Apple silicon
antidetect browsers --install   # Chromium, only without Google Chrome
```

```python
import asyncio

from antidetect import AsyncAntidetect


async def main():
    async with AsyncAntidetect(profile='work', browser='abs', proxy='user:pass@1.2.3.4:8080') as context:
        page = await context.new_page()
        await page.goto('https://www.browserscan.net')


asyncio.run(main())
```

A profile on abs with a Windows device:

```python
async with AsyncAntidetect(profile='shop', browser='abs', fingerprint_platform='windows') as context:
    page = await context.new_page()
```

Google Chrome, here on a Linux server with a virtual screen:

```python
from antidetect import Antidetect

with Antidetect(browser='chrome', proxy='socks5://user:pass@1.2.3.4:1080', headless='virtual') as context:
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
| `browser` | `abs`, `chrome` or `chromium`. Default: Chrome when it is installed, else Chromium |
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

Browsers run with a window on a virtual display. The image has Google Chrome and Chromium; abs
has no Linux build yet. Google builds no Chrome for Linux arm64, so there new profiles use
Chromium, which detectors that look for the Google Chrome brand flag: run the image on amd64.
Without a GPU Chrome has no WebGL. Without a proxy the clock of the container is UTC: set `TZ` to
the zone of the server, or give profiles a proxy.

## More

<details>
<summary><b>Command line</b></summary>

```bash
antidetect                                   # GUI, same as: antidetect gui
antidetect gui --port 8188 --native          # own window, needs: antidetect[native]
antidetect abs install                       # download abs (macOS on Apple silicon)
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

<a id="proxy-formats"></a>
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
<summary><b>Good to know</b></summary>

- Profiles of earlier versions convert on the first start, and their files stay untouched
  ([details](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/antidetect/legacy/README.md)).
- Google Chrome ignores `--load-extension` since version 137. The app loads the `extensions`
  folder with a feature flag that Google may remove. Then install extensions from the Chrome Web
  Store inside a profile, or use Chromium.
- On macOS Chrome keeps the system UI language for `Intl`. `navigator.languages` and
  `Accept-Language` follow the proxy.
- On a Mac with Apple silicon, run the app on an arm64 Python, as the install script does. Google
  Chrome started from an Intel Python runs under Rosetta, and heavy pages time out.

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
