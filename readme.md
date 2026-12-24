<p>
<picture>
  <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/brand/header-narrow-dark.svg">
  <source media="(max-width: 600px)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/brand/header-narrow-light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/brand/header-dark.svg">
  <img alt="AntidetectBrowserSolution" src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/brand/header-light.svg">
</picture>
</p>

### An antidetect browser with AI automation, on our own build of Chromium

Write a task in plain words, and an AI of your choice does it in the browser: in one profile or in many, each
with its own proxy and cookies. It clicks and types with human input, asks when it needs you, and puts what it found
into one table.

[Install](#install) · [AI automation](#ai-automation) · [What a page reads](#what-a-page-reads) · [Results](#results) · [App](#the-app) · [Playwright and Puppeteer](#playwright-and-puppeteer) · [Limits](#limits) · [Telegram](https://t.me/maestroofautomation)

[![abs](https://img.shields.io/github/v/release/MaestroOfAutomation/AntidetectBrowserSolution?filter=abs*&display_name=release&label=engine&style=flat-square&labelColor=566067&color=0f5c7a)](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/abs.md)
[![PyPI](https://img.shields.io/pypi/v/antidetect?label=pypi&style=flat-square&labelColor=566067&color=0f5c7a)](https://pypi.org/project/antidetect/)
[![App and library: MIT license](https://img.shields.io/badge/app%20and%20library-MIT-0f5c7a?style=flat-square&labelColor=566067)](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/LICENSE)

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/ai-demo-dark.gif">
  <img alt="The task: open a furniture shop, find a green sofa, write down its price, the cost of delivery and the first day. The AI closes the cookie banner, opens the sofa, picks the colour, types the city and reads the answer. Then a table with the prices of four profiles in London, Berlin, Warsaw and New York" src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/ai-demo-light.gif">
</picture>
</p>

<sub>A small model on a shop that we made up, three times as fast. Four profiles, a tenth of a cent each.</sub>

Every profile shows sites a computer other than yours: graphics card, screen, fonts, time zone. The
changes are in the C++ code of that Chromium, called abs, so a page finds no injected script. Your own scripts work
in the same profiles, from [Playwright and Puppeteer](#playwright-and-puppeteer) or [Python](#python).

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

abs runs on macOS with Apple silicon, on Windows 11 and on Linux with an x64 processor, and the Docker image has it. On
other systems the app and the library start Google Chrome or Chromium, and sites see your real hardware.

## AI automation

```text
Open nordhaus.example and find the Arno two-seat sofa in green. Write down its price, the cost of
delivery to {city} and the first delivery day.
```

One task, four profiles with a proxy in their country, one table:

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-ai-results-dark.png">
  <img width="760" alt="The results of the task: New York $899, Warsaw 2 989 zł, Berlin 749 €, London £679, with the cost of delivery and the first day of each" src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-ai-results-light.png">
</picture>
</p>

`{city}` is a value. Type it for each profile, take it from a list, or let the AI make it up, such as an ordinary
address in London. More tasks to start from:

- *Go through the checkout of our shop as a new customer in {city} and write down what is broken or not translated.
  Stop before the payment.*
- *Log in at {site} with {email} and {password}, open the last invoice and write down its number, date and total.*
- *Find a table for two on Friday at 19:00 near {address} and ask me before you book it.*

**Many at once.** A board shows the last page of every run, and the ones that wait for you come first. Paste the values
from Excel, try one run before the others, and let the task start every morning or every 30 minutes by itself.

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-ai-board-dark.png">
  <img width="760" alt="Six runs of one task side by side with their last pages. New York asks: green is sold out, which colour to take instead? The answer goes into the field below. Others are a success with their price, delivery cost and first day" src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-ai-board-light.png">
</picture>
</p>

**Your AI, not ours.** OpenRouter, Venice, a model on your own computer with Ollama or LM Studio, or any provider with
the chat API of OpenAI. Connect several and pick one for each task. When the money of one runs out, its runs wait until
you add some or choose another.

**It learns.** A repeat follows the last good run and asks the AI only where the page is new. What it learns about a
site helps your other tasks there, and you can read and correct it.

**You stay in charge.** It asks you at a captcha, before a payment that the task does not name, and when a run
costs more than you allow. Answer, or tell it what to do next, and it goes on.

**It checks itself.** After a run a second look compares each thing that you asked for with what was typed, chosen and
pressed, and says success, failed or unclear with the reason. Every step keeps its screenshot and its words. We ran
22 test tasks with forms, calendars, shops and lists twice each: 43 of 44 runs ended right, and no failure was called a
success. A small Qwen model did it for $0.001 a run.

**Passwords stay with you.** The AI gets the name of `{password}`, and the browser types the value, only on the site
that your task names. The rest of the page goes to the provider that you chose, and to nobody with a model on your
computer. Paying by card is [not safe yet](#limits).

**Share it.** One button gives a task to a colleague with all that it has learned, without your keys, proxies and
accounts. The results go into Excel, CSV or JSON with the fields that you pick.

**From your scripts too.** Playwright does what never changes, the AI does the rest in the same profile:

```python
import asyncio

from antidetect import AiTasks


async def main():
    async with AiTasks() as ai:  # the open app, any language can call its API
        run = await ai.run(
            profile='shop-1',
            prompt='Open https://shop.example and tell the price of {product}',
            values={'product': 'desk lamp'},
        )
        print(run.status, run.result)  # success {'price': '24.90 €'}


asyncio.run(main())
```

How to start many, answer questions and get files:
[docs/library.md](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/library.md#ai-tasks).

New profiles for a task, lists of emails, codes by SMS and costs:
[docs/app.md](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#ai-automation).

## Python

```bash
pip install antidetect
antidetect abs install   # 116 MB on a Mac, 149 MB on Windows, 139 MB on Linux
```

```python
from antidetect import Antidetect

with Antidetect(os='windows', proxy='user:pass@host:port') as context:
    page = context.new_page()
    page.goto('https://example.com')
```

Each start draws a Windows PC, with the time zone and language of the proxy. `seed=1234` brings the same
PC back, `profile='shop'` also keeps its cookies and logins. `os` needs abs. `context` comes from
[patchright](https://github.com/Kaliiiiiiiiii-Vinyzu/patchright-python), so the Playwright API works as is.

`headless=True` gives the page the screen of that PC, not 800×600, and a User-Agent without
`HeadlessChrome`. `humanize=True` plans mouse paths, clicks, scrolling and typing.
All arguments: [docs/library.md](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/library.md).

## What a page reads

| | With `os='windows'` on a Mac |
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

On Windows 11 a profile shows another Windows PC close to yours: a graphics card of the same vendor and not a newer
one, another processor and memory. On a PC with an RTX 4060 there are 17 of them. The screen, fonts and version of
Windows stay yours. macOS and Linux profiles are for a Mac: on Windows sites see through them.

On Linux and in Docker a profile shows a Windows or a Linux PC of its own in place of the server.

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

The OS of your own computer is the safest choice.

On a Windows 11 PC with an RTX 4060, abs as this PC, abs as a PC with an RTX 3060 and Google Chrome got the same
verdicts from 21 detectors and protections, one visit each: [docs/benchmarks.md](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/benchmarks.md#on-windows).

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

- AI automation is unsafe for payment cards: a number can be typed wrong or reach the AI. Leave cards out of tasks and
  pay by hand.
- Bot protections judge the IP address too. abs does not repair a bad proxy.
- Without a proxy, a device of another OS shows in the TCP/IP of the connection. Behind one, sites see the TCP/IP of
  the proxy server.
- On one IP Fingerprint Pro usually takes profiles with the same number of CPU cores for one visitor. New
  profiles take another number first, but a MacBook with M1, M2 or M5 has only one: choose Windows or Linux
  devices there. A PC with an RTX 4060 has five. For more profiles give each one a proxy of its own.
- The app and abs have no signature. Windows 11 with Smart App Control on can refuse to start them.
- In a window all macOS profiles share your real display, and on Windows all profiles do.
- Protected video needs the Widevine module of your own Google Chrome, and on Linux a Linux profile.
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
