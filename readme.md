<p>
<picture>
  <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/brand/header-narrow-dark.svg">
  <source media="(max-width: 600px)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/brand/header-narrow-light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/brand/header-dark.svg">
  <img alt="AntidetectBrowserSolution" src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/brand/header-light.svg">
</picture>
</p>

### An antidetect browser and Python library on our own build of Chromium

Every profile on it shows sites a computer other than yours: graphics card, screen, fonts, time zone. The
changes are in the C++ code of that Chromium, called abs, so a page finds no injected script.

[Install](#install) · [What a page reads](#what-a-page-reads) · [Results](#results) · [App](#the-app) · [Playwright and Puppeteer](#playwright-and-puppeteer) · [Limits](#limits) · [Telegram](https://t.me/maestroofautomation)

[![abs](https://img.shields.io/github/v/release/MaestroOfAutomation/AntidetectBrowserSolution?filter=abs*&display_name=release&label=engine&style=flat-square&labelColor=566067&color=0f5c7a)](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/abs.md)
[![PyPI](https://img.shields.io/pypi/v/antidetect?label=pypi&style=flat-square&labelColor=566067&color=0f5c7a)](https://pypi.org/project/antidetect/)
[![App and library: MIT license](https://img.shields.io/badge/app%20and%20library-MIT-0f5c7a?style=flat-square&labelColor=566067)](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/LICENSE)

<p>
<picture>
  <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/brand/computers-narrow-dark.svg">
  <source media="(max-width: 600px)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/brand/computers-narrow-light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/brand/computers-dark.svg">
  <img alt="Ten profiles on one computer, as a page sees them. abs with Windows devices: ten different computers with the graphics cards RTX 3050, RTX 3070, UHD, Arc 130V, Radeon 840M, Iris Xe, Radeon, UHD 770, Iris Xe, Iris Xe. Google Chrome: the same computer ten times" src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/brand/computers-light.svg">
</picture>
</p>

<sub>Ten profiles on one computer, as one page reads them. abs with Windows devices.</sub>

## Install

The app on macOS and Linux:

```bash
curl -LsSf https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/releases/latest/download/install.sh | sh
```

The app on Windows, in PowerShell:

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/releases/latest/download/install.ps1 | iex"
```

abs runs on macOS with Apple silicon today; builds for Windows and Linux are planned. Until then the app and
the library start Google Chrome or Chromium there, and sites see your real hardware.

## Python

```bash
pip install antidetect
antidetect abs install   # about 110 MB
```

```python
from antidetect import Antidetect

with Antidetect(os='windows', proxy='user:pass@host:port') as context:
    page = context.new_page()
    page.goto('https://example.com')
```

Each start draws a new Windows PC, with the time zone and language of the proxy. `seed=1234` brings the same
PC back, `profile='shop'` also keeps its cookies and logins. `os` needs abs. `context` comes from
[patchright](https://github.com/Kaliiiiiiiiii-Vinyzu/patchright-python), so the Playwright API works as is.

`headless=True` gives the page the screen of that PC, not 800×600, and a User-Agent without
`HeadlessChrome`. `humanize=True` plans mouse paths, clicks, scrolling and typing
(`pip install "antidetect[humanize]"`).
All arguments: [docs/library.md](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/library.md).

## What a page reads

| | With `os='windows'` |
|---|---|
| **Graphics card, cores, memory, screen** | One of over 19 000 PCs, none older than seven years: a graphics card with a processor, memory, screen and Windows version that PCs with this card have |
| **WebGL and WebGPU** | The limits and extensions that Chrome on Windows has with this card, and shader source in HLSL |
| **How long a shader takes to compile** | Nothing about your other profiles. macOS normally caches shaders for a whole browser: 13 ms if another profile has used this one, 368 ms if not. Here each profile has a cache of its own: 371 and 372 ms |
| **Time since the last boot** | A boot time of the profile's own, days away from yours. Page events count from it |
| **Fonts** | The text widths of Calibri, Cambria, Consolas and Segoe UI. `local()` finds Segoe UI and no Helvetica Neue, and the German flag emoji is the letters DE |
| **Audio, voices, microphone** | 124.04347776696522 in the audio test of FingerprintJS, the sum of an x86 processor. In a German profile the voice Microsoft Hedda and, once the page may use it, `Mikrofon (Realtek(R) Audio)` |
| **IP, DNS, WebRTC** | The exit IP of the proxy. Host names are looked up there too, and WebRTC goes through a SOCKS5 proxy that carries UDP |
| **Traces of a script** | `navigator.webdriver` is false, `toString` of a native function is the one of Chrome, `__pwInitScripts` does not exist |

There are over 700 Linux PCs too. A macOS profile shows another Mac: chip, cores, memory and macOS version.
The chip is yours or one of the same GPU generation, because your GPU draws the pixels. The canvas has no noise:
real Macs with one chip draw the same picture, and a hash that nobody else has would mark the profile.

Codecs, keyboard, picked files and the other details: [docs/abs.md](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/abs.md).

## Results

Detectors are test pages that look for automation and faked devices, such as sannysoft, CreepJS and Fingerprint
Pro. Protections are the bot checks that sites put in front of their pages, such as Cloudflare, Akamai and AWS WAF.

| Passed | abs as a Mac | abs as Windows | abs as Linux | Google Chrome | Camoufox | SeleniumBase | Playwright |
|---|:-:|:-:|:-:|:-:|:-:|:-:|:-:|
| Detectors, of&nbsp;14 | **14** | **14** | **14** | 14 | 10 | 8 | 1 |
| Protections, of&nbsp;5 | **5** | **5** | **5** | 5 | 5 | 5 | 3 |

<sub>December 2026, all on one Mac, no proxy. abs 159.0.8154.113 without a window, with a device of each OS. The others
ran earlier in the month: Google Chrome as a profile of this app, the rest with their defaults. Every verdict, and how to run the bench:
[docs/benchmarks.md](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/benchmarks.md).</sub>

As a Linux PC abs failed bot.incolumitas.com in one of five runs. The OS of your own computer is the safest choice.

Google Chrome passes all 14 too: a detector looks at one browser at a time. To a site that compares profiles,
ten Chrome profiles are one computer.

## The app

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-profiles-dark.png">
  <img width="760" alt="The table of profiles with their tags, location and last start" src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-profiles-light.png">
</picture>
</p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-sites-dark.png">
  <img align="right" width="420" alt="What sites see of a profile: a Windows desktop with a GeForce RTX 4060, 12 cores and 16 GB in New York" src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-sites-light.png">
</picture>

The app needs no account. Paste proxies as `host:port:user:pass`, `socks5://user:pass@host:port` or in [another format](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#proxy-formats).
The app checks the exit IP, country, time zone and latency of each. Behind a proxy that has never answered a
profile does not start.

Profiles keep their tabs, cookies and logins, also the logins that Chrome drops at a restart. The editor
shows what sites see of a profile: **New fingerprint** draws the computer anew, **Change device** picks its model.
**Check** opens a copy of the profile, reads what a page sees and links each problem to the setting that fixes it.
Select many profiles to start, stop, tag or reset them, or to give each a proxy.

A window opens with the way through the proxy to the exit IP, the local time and the device that sites see, and
**History…** lists all starts with what changed for sites since the one before. **Cookies…** takes the cookies out
and brings them in as a file of Cookie-Editor, Playwright or cookies.txt, also while the profile is closed. Each
profile loads its own unpacked
[extensions](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#extensions):
a `.crx`, a `.zip` or a folder.

Paste the address of a proxy provider once, and every profile gets its own exit IP and keeps it.
This needs [a range of ports or a login with sessions](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#one-proxy-for-many-profiles), sessions are experimental.

## Playwright and Puppeteer

One address opens a profile of the app, connects the Playwright or Puppeteer that you have, and closes
the profile after the script:

```python
browser = await playwright.chromium.connect_over_cdp('ws://localhost:8188/cdp/shop-2?start=true&stop=true')
page = await browser.contexts[0].new_page()
```

```js
const browser = await puppeteer.connect({
  browserWSEndpoint: 'ws://localhost:8188/cdp/shop-2?start=true&stop=true',
  defaultViewport: null,
});
```

`/cdp?os=windows` gives a new PC for one visit, `&headless=true` runs without a window on abs. The REST API on the
same port makes, copies, checks and resets profiles.

Ready scripts for each task are in
[examples](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/tree/main/examples). For an agent that writes
yours there is [one page](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/agents.md), the app
serves it at `http://127.0.0.1:8188/llms.txt`.

Playwright and Puppeteer send commands that a page can notice, such as `Runtime.enable`. The app filters them. A page
that sets five traps in its console messages counts one read, the same as in a Chrome that nobody drives.

With the filter `evaluate` does not see the JavaScript variables of the page, and console events have only
text. `?raw=true` turns it off. All differences and recipes:
[docs/api.md](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/api.md).

## Limits

- Bot protections judge the IP address too. abs does not repair a bad proxy.
- Without a proxy, a device of another OS shows in the TCP/IP of the connection. Behind one, sites see the TCP/IP of
  the proxy server.
- On one IP Fingerprint Pro usually takes macOS profiles with the same number of CPU cores for one visitor. New
  profiles take another number first, but a MacBook with M1, M2 or M5 has only one: choose Windows or Linux
  devices there.
- In a window all macOS profiles share your real display.
- Protected video needs the Widevine module of your own Google Chrome.
- A profile on Google Chrome or Chromium shows your real hardware.

## Docs

- [abs](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/abs.md): devices, details, Widevine, updates
- [The app](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md): other ways to install, command line, Docker, proxies
- [Python library](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/library.md): arguments, content scripts, HTTP sessions with the cookies and TLS of the browser
- [Local API](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/api.md) and its [OpenAPI contract](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/openapi.json)
- [Guide for scripts and agents](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/agents.md) and [examples](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/tree/main/examples) for Playwright, Patchright, Puppeteer and curl
- [Benchmarks](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/benchmarks.md) and [changes](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/CHANGELOG.md)

Questions: [Telegram](https://t.me/maestroofautomation). Tests: `pip install -e ".[dev]"`, then `pytest -q && ruff check .`

## License

[MIT](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/LICENSE), for the code of this repository: the app and the library.

abs is free for any use, commercial work too. Its patches are not published. Do not distribute copies of it
yourself: link to the [releases](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/releases) of this project. These terms cover the changes of this project.
Chromium and the libraries inside it keep their own licenses, listed at `chrome://credits` in the browser.
