<div align="center">

<img src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/antidetect/gui/favicon.svg" width="84" height="84" alt="">

# AntidetectBrowserSolution

**A free antidetect browser that sites take for Google Chrome on a real computer.**<br>
Its engine abs is Chromium built from a Google Chrome release, with the fingerprint changed in C++:<br>
160 real PCs and Macs, the location of your proxy and no scripts on the page.<br>
Start it from Python in one line, as with Playwright, or keep profiles in the GUI. Open source, no account.

[![abs](https://img.shields.io/github/v/release/MaestroOfAutomation/AntidetectBrowserSolution?filter=abs*&display_name=release&label=abs&color=5b5bd6)](#get-abs)
[![PyPI](https://img.shields.io/pypi/v/antidetect?color=5b5bd6&label=pypi)](https://pypi.org/project/antidetect/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/downloads/)
[![Tests](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/actions/workflows/ci.yml/badge.svg)](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-2ea44f)](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/LICENSE)
[![Telegram](https://img.shields.io/badge/Telegram-join-26A5E4?logo=telegram&logoColor=white)](https://t.me/maestroofautomation)

[Why abs](#why-abs) · [Start](#start) · [Benchmarks](#benchmarks) · [Python library](#python-library) · [Profiles and GUI](#profiles-and-the-gui) · [API and CDP](#local-api-and-cdp) · [Telegram](https://t.me/maestroofautomation)

</div>

<table align="center">
<tr>
<td align="center" width="25%"><h3>14 of 14</h3>bot detectors pass<br>on abs</td>
<td align="center" width="25%"><h3>160 devices</h3>of Windows, macOS<br>and Linux</td>
<td align="center" width="25%"><h3>0 of 37</h3>consistency checks<br>fail</td>
<td align="center" width="25%"><h3>0.5 s</h3>to start<br>a profile</td>
</tr>
</table>

## Why abs

abs is Chromium built from the source of a Google Chrome release, with the version number of that
release. It is the engine that sites expect behind a Chrome User-Agent, and it is built the way
Google builds Chrome, with ThinLTO and profile-guided optimization.

- **Google Chrome to every site.** The User-Agent, Client Hints and brand list of Google Chrome of
  the same version. Widevine and the on-device AI come from your own Google Chrome, so protected
  video plays and the AI APIs answer as in Chrome.
- **A device of its own.** The graphics card with its WebGL and WebGPU values, CPU cores, memory,
  screen, fonts, voices, audio, cameras, battery and noise on canvas, WebGL and audio. On the OS
  of your computer abs keeps the real hardware and changes the noise. Or it claims one of 160 real
  Windows PCs, Macs and Linux PCs, none older than seven years, with common ones coming as often
  as in the traffic of Chrome. WebGPU shows the features, limits and subgroup sizes that Chrome has
  on that graphics card under D3D12 or Vulkan. Text measures as on that OS: abs carries fonts with
  the widths and line heights of Calibri, Cambria, Consolas and Segoe UI. Pages, frames, workers
  and HTTP headers all report the same device.
- **The place of the proxy.** The time zone, languages, geolocation and WebRTC address follow
  the exit IP of the profile. abs logs in to a SOCKS5 proxy by itself and sends WebRTC through
  it, so a STUN server sees the exit IP and the page sees a network at the exit, not yours.
- **No scripts on pages.** Nothing is injected, so there are no seams for detectors to find: no
  changed `Function.prototype.toString`, no `__pwInitScripts`. `navigator.webdriver` is false, and
  the automation flags of Chrome are off. A script run over CDP is no click: `navigator.userActivation`
  changes only on real input.
- **Headless that looks like a window.** A page in headless mode sees the screen of the device and
  a window inside it, not the 800×600 screen of headless Chrome. The device of your Mac shows its
  real displays, and a machine without a display gets the screen of a similar Mac.
- **A new person per start.** `Antidetect(os='windows')` draws a new Windows PC on every start, and
  `seed=` brings one back. Profiles keep cookies, device and proxy between starts.

> **abs runs on macOS on Apple silicon for now.** Builds for Windows and Linux come later. On
> other systems the app runs Google Chrome or Chromium with the same profiles.

## Start

```bash
pip install antidetect
antidetect abs install          # abs, about 110 MB
```

```python
from antidetect import Antidetect

with Antidetect(browser='abs', headless=True) as context:
    page = context.new_page()
    page.goto('https://example.com')
```

Without `profile` every start is a new person with a new seed, and the profile is gone on exit. A
device of another OS, picked again on every start:

```python
launch = Antidetect(os='windows', proxy='socks5://user:pass@1.2.3.4:1080')
with launch as context:
    print(launch.identity)   # seed, OS, graphics card, cores, memory, screen
```

The context is a [patchright](https://github.com/Kaliiiiiiiiii-Vinyzu/patchright-python) one, so the
Playwright API works as is. More in [Python library](#python-library). The GUI app with profiles,
a proxy pool and bulk actions: [Profiles and the GUI](#profiles-and-the-gui).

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
[abs or Google Chrome](#abs-or-google-chrome).

### Bot protections of sites

The same Mac and connection, a new profile per run. These services judge the IP address as well as
the browser. abs passes them with the device of the Mac and with a Windows or a Linux device.

| Protection | abs | Google Chrome | Camoufox | SeleniumBase | Playwright |
|---|:-:|:-:|:-:|:-:|:-:|
| [Cloudflare challenge](https://www.scrapingcourse.com/cloudflare-challenge) | ✅ | ✅ | ✅ | ✅ | ❌ challenge |
| [Cloudflare Turnstile](https://peet.ws/turnstile-test/non-interactive.html) | ✅ token | ✅ token | ✅ token | ✅ token | ✅ token |
| [Akamai Bot Manager](https://www.fedex.com/en-us/home.html) | ✅ | ✅ | ✅ | ✅ | ✅ |
| [HUMAN](https://www.zillow.com/) | ✅ | ✅ | ✅ | ✅ | ✅ |
| [AWS WAF](https://www.imdb.com/) | ✅ | ✅ | ✅ | ✅ | ❌ 405 |

<sub>[DataDome](https://datadome.co/) let Google Chrome and Playwright through on the first visits
of the day and then showed its captcha to every browser on the address, Google Chrome included,
so the bench reports it but the table leaves it out.</sub>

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
agree. The bot protections above are sites of the bench too. `--target camoufox`, `seleniumbase`
or `playwright` runs that tool with its defaults from a Python that has it installed, and
[bench/compare.Dockerfile](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/bench/compare.Dockerfile)
runs them all in one Linux image.

## abs in detail

### Get abs

```bash
antidetect abs install   # the newest build
antidetect abs           # the build in use, a newer one
```

In the GUI pick abs as the browser of a profile and press **Download abs** under it, or use
Settings → abs. Builds go to `~/.antidetect-browser-solution/abs/`. Once a day the app asks GitHub
for a new build and downloads it by itself. Profiles start on the new build, and the ones that
still run keep the previous build.

### Pick a device

`os` picks the operating system and `device` one of its models: 101 Windows PCs, 20 Macs and 39
Linux PCs, all in
[antidetect/devices.json](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/antidetect/devices.json).
Each one is a PC that exists and is at most seven years old: the graphics card as Chrome names it,
with the CPU threads, memory and screen of a computer that has this card, such as
`windows-iris-xe-i5-1135g7` or `windows-rtx-4060-i5-12400f`. Without `device` the seed draws one,
and common devices come more often, by the share of their graphics card in the Chrome traffic that
[fingerprint-suite](https://github.com/apify/fingerprint-suite) collects. A profile keeps its
device when the list changes. In the GUI the editor of a profile shows what sites see: the device,
its graphics card, CPU cores, memory, screen and window, and the IP, timezone, languages and WebRTC
from the proxy. **New fingerprint** draws another device, **Customize device** has the same lists
and changes the graphics card, cores, memory or screen of any device. The menu of a profile row
gives it a new fingerprint or resets its browser data: cookies, logins, history, cache and saved
tabs.

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-abs-device-dark.png">
  <img width="600" alt="Device of a profile on abs" src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-abs-device-light.png">
</picture>
</p>

- On the OS of your computer abs keeps its real hardware: your GPU draws the pixels, so the name of
  the GPU has to match them. Profiles then differ by their noise. This is the safest choice.
- Another OS than yours shows to some sites in the TCP/IP of the connection, and some detectors
  still see your computer under a device of another OS. Behind a proxy, sites see the TCP/IP of
  the proxy server.

### Headless

`headless=True` on abs gives the page the screen of the device with its menu bar, Dock or taskbar
and a window that fits in it, also when maximized or in fullscreen. The device of your Mac shows
the displays of your Mac. On a Mac without a display, such as a session over SSH, it shows the
display of a Mac with the chip of yours. The User-Agent has no `HeadlessChrome`.

### Widevine

Google does not let others share its Widevine module and on-device AI library, so abs copies them
from your Google Chrome. Without them protected video does not play, and sites see a browser unlike
Chrome: install Google Chrome, then press **Add from Google Chrome** in the abs card of Settings.

### Own build

Settings → Browsers → Own build of abs takes a binary, abs.app or its folder. Install a downloaded
archive with `antidetect abs install ~/Downloads/abs-<version>-macos-arm64.tar.xz`. An archive
unpacked by a double click keeps the download mark of macOS, and macOS refuses to start abs until
you allow it in System Settings → Privacy & Security.

### abs or Google Chrome

| | abs | Google Chrome |
|---|---|---|
| **What runs** | Chromium with the patches of this project, downloaded by the app | The Google Chrome of your computer, through patchright |
| **Device that sites see** | Your computer with noise of its own, or a device of another OS | Your computer as it is |
| **Operating system** | The one of your computer, or Windows, macOS or Linux per profile | The one of your computer |
| **IP, timezone, language, geolocation, WebRTC** | Follow the proxy, set inside the browser | Follow the proxy of the profile |
| **Runs on** | macOS on Apple silicon, for now | Windows, macOS and Linux |

Only abs gives a profile a device of its own. Google Chrome cannot report another graphics card,
canvas or audio, and a script that changes them in the page leaves the seams that detectors look
for. Profiles on Google Chrome draw the canvas, audio and WebGL of your computer, and a site that
keeps device fingerprints can link them as one computer.

Google Chrome with this app still makes sense: on the device of your computer it passes the same
14 detectors as abs. Take it on Windows, Linux and servers, where abs has no build yet. A third
browser, Chromium of patchright, is there for servers and unpacked extensions.

## Python library

```bash
pip install antidetect
antidetect abs install          # abs, on a Mac with Apple silicon
antidetect browsers --install   # Chromium, only without Google Chrome
```

A saved profile on abs behind a proxy, async:

```python
import asyncio

from antidetect import AsyncAntidetect


async def main():
    async with AsyncAntidetect(profile='work', browser='abs', proxy='user:pass@1.2.3.4:8080') as context:
        page = await context.new_page()
        await page.goto('https://www.browserscan.net')


asyncio.run(main())
```

A Windows or Linux PC, a new one per start, or the same one again:

```python
with Antidetect(os=['windows', 'linux']) as context: ...
with Antidetect(device='windows-rtx-3060', seed=1234) as context: ...
```

Human input, after `pip install "antidetect[humanize]"`:

```python
with Antidetect(profile='shop', humanize=True) as context:
    page = context.new_page()
    page.goto('https://example.com')
    page.click('#buy')         # the wheel scrolls it into view, a path, a pause, a press with a hold
    page.fill('#q', 'Hello!')  # a click into the field, then keys with Shift and pauses
```

[myuri](https://github.com/JWriter20/Myuri) plans every move, click, wheel turn and key with the
mouse paths that [cursory](https://github.com/Vinyzu/cursory) took from people, for the OS of the
device and from the seed of the profile. abs gives each event the shape of a real device: moves
faster than the screen merge into one per frame, a press has the pressure of a mouse, a wheel turn
counts notches.

<p align="center">
  <img width="720" alt="humanize on abs: a test page draws the path of the mouse, a dot per event, the clicks with their hold, the wheel and the keys" src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/humanize-demo.gif">
</p>

The same person outside the browser, after `pip install "antidetect[http]"`: a
[curl_cffi](https://github.com/lexiforest/curl_cffi) session with the TLS of Chrome, the
User-Agent, Client Hints and languages of the browser, its cookies and its proxy:

```python
launch = Antidetect(profile='shop', proxy='socks5://user:pass@1.2.3.4:1080')
with launch as context:
    page = context.new_page()
    page.goto('https://example.com/login')  # log in, pass the check
    session = launch.http_identity().session()
    session.get('https://example.com/api/items')
```

`http_identity()` also gives the plain `headers`, `cookies` and `proxy` for another client, and
`async_session()` for asyncio; in `AsyncAntidetect` it is a coroutine.

Google Chrome, here on a Linux server with a virtual screen:

```python
with Antidetect(browser='chrome', proxy='socks5://user:pass@1.2.3.4:1080', headless='virtual') as context:
    page = context.new_page()
    page.goto('https://example.com')
```

Profiles are shared with the GUI: create one there, drive it from a script, open it again by hand.

The library runs patchright without the traces of Playwright that pages see, in every browser:

- `evaluate` and the other scripts of Playwright give the page no user activation.
- `wait_for_selector`, `locator.wait_for`, `locator.evaluate`, `element_handle`, `bounding_box` and
  actions inside iframes keep the helper script of Playwright in a world the page cannot see.
- `add_init_script` and `expose_function` leave the documents alone: the page keeps its
  `nextHopProtocol`, its iframes and WebSockets to local addresses work. abs from 159.0.8154.59-5
  keeps them for a document of your own `route.fulfill` too.
- Tabs have real focus without a window, see below.

A few calls run in the page world by design, because they must see the objects of the page. With
an identity of abs their first call warns with `PageWorldWarning` and names the replacement:

| Instead of | Use |
|---|---|
| `page.wait_for_function(js)` | `antidetect.wait_for_function(page, js)`: polls in the isolated world, sees the DOM and not the JavaScript objects of the page |
| `page.eval_on_selector(selector, js)` | `page.locator(selector).first.evaluate(js)` |
| `add_init_script`, `expose_function`, `add_script_tag` | `antidetect.add_content_script`, below |

`evaluate(..., isolated_context=False)` runs in the page world too, for when the page's own
objects are needed.

A content script reads the page from the inside without the page seeing it:

```python
from antidetect import AsyncAntidetect, add_content_script

async with AsyncAntidetect(profile='shop') as context:
    await add_content_script(context, """
        new MutationObserver(() => send(document.querySelectorAll('.price').length))
            .observe(document, {childList: true, subtree: true});
    """, lambda message: print(message.url, message.data))
    page = await context.new_page()
    await page.goto('https://example.com')
```

The script runs in every document of every page from its start, in a world of its own, as the
script of a browser extension does: it shares the DOM with the page and no JavaScript objects, so
the page sees neither the script nor `send()`. `send(value)` passes the value through JSON to the
callback as `message.data`, with `message.page` and the `message.url` of the document. Given a page
instead of the context, it runs in that page alone. Frames of other sites run in a process of their
own and do not get it. In the sync API the callback runs while the script calls the browser, for
example during `page.wait_for_timeout`.

Without a window tabs have real focus: a tab in the background is hidden and one tab has focus, with
`blur` and `visibilitychange` as for a person. An action on a background tab brings it to the front
first, as a person switches tabs, and keeps it there until it ends. The tabs of one browser take
turns, so tabs driven at once all get done; an action that waits for its element keeps its turn
meanwhile. `wait_for_function` polls by time and waits in the background. A covered or minimized
window hides all its tabs, so with a window or a CDP port Playwright keeps every tab focused and
visible unless `real_focus=True`.

<details>
<summary><b>All arguments</b></summary>

| Argument | Meaning |
|---|---|
| `profile` | Name of a saved profile, created on first use. The arguments below update it. Without `profile` the profile is thrown away on exit |
| `proxy` | Any [proxy format](#proxy-formats) or the dict of Playwright and Camoufox: `{'server': ..., 'username': ..., 'password': ...}`. The exit IP sets the timezone, languages and geolocation |
| `headless` | `True`: no window. abs shows the screen of its device, see [Headless](#headless). Google Chrome says `HeadlessChrome` in its User-Agent and has an 800×600 screen. `'virtual'`: a normal window on an Xvfb screen (Linux, `apt install xvfb`) |
| `browser` | `abs`, `chrome` or `chromium`. Default: abs when `os`, `device`, `seed` or `fingerprint_config` is given, else Chrome when it is installed, else Chromium |
| `os` | abs: `windows`, `macos` or `linux`, the OS of its device, or a list to draw one from on every start. Default: the OS of this computer |
| `device` | abs: a model, such as `windows-rtx-3060` or `macbook-air-136-m2-16`, or a list. It sets `os` too. Default: drawn from the seed |
| `seed` | abs: the number that draws the device and its noise. Default: a new one per throwaway profile, kept by a saved profile |
| `timezone`, `language` | Instead of the values of the exit IP: `'Europe/Paris'`, `'fr-FR'` |
| `webrtc` | `proxy_only` (default): no UDP past the proxy. abs sends WebRTC through a SOCKS5 proxy that carries UDP, else it shows candidates with the exit IP; Chrome shows none. `real`: as is. `disabled`: no candidates even without a proxy |
| `fingerprint_config` | abs: keys of its identity file over the device and the proxy, `{'device_memory': 32}`. `None` drops a key |
| `start_urls` | Pages to open when the profile has no saved tabs |
| `window` | Window size, `(1440, 900)`. Default: a common size, picked once per profile |
| `cdp` | Also open a CDP port. Its address is in `.cdp_url` (async) |
| `humanize` | `True`: human mouse paths, clicks, scrolling and typing, needs `antidetect[humanize]`. A dict turns channels off, pins the stream or tunes myuri: `{'scroll': False, 'seed': 7, 'settings': {'typing': {'wpm': 70}, 'mouse': {'speed_factor': 1.2}}}` |
| `real_focus` | Real focus and visibility of tabs, see above. Default: on without a window and CDP port, else off. With a window it must stay uncovered |
| `lean` | Save memory: tabs of one site share a process, and a new profile starts without the payment app of Google. About a fifth less memory with several tabs of a site, pages see no difference |
| `.identity` | After the start: the identity that abs got, `{'seed': 1234, 'platform': 'windows', ...}` |
| `user_data_dir` | Keep the browser data of a throwaway profile in this folder |
| `data_path` | Data folder of the profiles, by default the same as the app |

The library logs nothing until you ask: `from loguru import logger; logger.enable('antidetect')`.

</details>

## Profiles and the GUI

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-profiles-dark.png">
  <img alt="Profiles in the GUI" src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-profiles-light.png">
</picture>

- **A device per profile** on abs: the graphics card, CPU, memory and screen of a Windows, macOS
  or Linux computer. See [Why abs](#why-abs).
- **A profile is a person.** Own cookies, logins, history and tabs, own proxy, timezone,
  language, geolocation and WebRTC policy. Timezone, language and geolocation follow the exit IP
  unless you set them.
- **Proxy pool.** Paste a list in any format. Each proxy is checked through itself: exit IP,
  country, city, timezone, latency. Mobile proxies take a rotation link. A dead proxy stops the
  start with a plain error instead of leaking your real IP.
- **SOCKS5 with a password.** abs logs in by itself and sends WebRTC through the proxy when it
  carries UDP. Google Chrome cannot log in to one, so a small local relay does it.
- **Save memory.** A switch per profile: tabs of one site share a process and a new profile
  skips the payment app of Google, about a fifth less memory with several tabs of a site. Pages
  see no difference, unlike low-end or battery-saver modes.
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

### Install the app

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
