<p>
<picture>
  <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/brand/header-narrow-dark.svg">
  <source media="(max-width: 600px)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/brand/header-narrow-light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/brand/header-dark.svg">
  <img alt="AntidetectBrowserSolution" src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/brand/header-light.svg">
</picture>
</p>

### Free antidetect browser with AI automation

To a site every profile is another computer: its own graphics card, processor and memory. It keeps its logins and can
use its own proxy. Write a task in one sentence. The AI that you choose does it in every profile and fills one table.

Use it to keep client accounts apart, see the prices and ads of other countries, test your own site or drive a browser
from Python. ABS, our own Chromium, passed [14 of 14 detector sites](#tests-against-detectors) in December 2026.

**No account, no paid plan. macOS, Windows, Linux, Docker.**

<p>
<img alt="An animated story: five Instagram accounts on one computer look like one computer. With ABS each account has its own profile and looks like another computer, and one sentence makes the AI reply to every comment in all five" src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/media/five.webp">
</p>

<sub>An animated story, not a recording. The accounts, the places and the IPs are made up. What a site sees of a profile
we measured with FingerprintJS, see below, not at Instagram, which belongs to Meta and has nothing to do with this
project.</sub>

[Install](#install) · [What it does](#what-it-does) · [Devices](#every-profile-is-another-computer) · [Tests](#tests-against-detectors) · [AI automation](#ai-automation-one-sentence-runs-them-all) · [Proxies](#an-ip-for-each-profile) · [Profiles](#work-with-many-profiles) · [Scripts](#your-scripts-the-same-profiles) · [Limits](#limits) · [Telegram](https://t.me/maestroofautomation)

[![ABS](https://img.shields.io/github/v/release/MaestroOfAutomation/AntidetectBrowserSolution?filter=abs*&display_name=release&label=engine&style=flat-square&labelColor=566067&color=0f5c7a)](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/abs.md)
[![PyPI](https://img.shields.io/pypi/v/antidetect?label=pypi&style=flat-square&labelColor=566067&color=0f5c7a)](https://pypi.org/project/antidetect/)
[![App and library: MIT license](https://img.shields.io/badge/app%20and%20library-MIT-0f5c7a?style=flat-square&labelColor=566067)](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/LICENSE)

## Install

macOS and Linux:

```bash
curl -LsSf https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/releases/latest/download/install.sh | sh
```

Windows, in PowerShell:

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/releases/latest/download/install.ps1 | iex"
```

Docker, on your computer or a server:

```bash
docker run -d --name antidetect -p 127.0.0.1:8188:8188 --shm-size 2g -v antidetect-data:/data ghcr.io/maestroofautomation/antidetect-browser-solution
```

Then open http://127.0.0.1:8188. For a server run `ssh -L 8188:127.0.0.1:8188 you@server` on your own computer first.

For scripts without the app: `pip install antidetect`, then `antidetect abs install`.

The browser of the profiles is ABS, our own build of Chromium. It runs on Macs with Apple silicon, on Windows 11 and on
Linux with an x64 processor. Ubuntu since 23.10 needs [one file](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/abs.md#install-on-linux) first, the Docker image
does not. On other systems the app starts Google Chrome or Chromium, and sites see your real hardware.

## What it does

<p>
<picture>
  <source media="(max-width: 600px)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/media/features-narrow.webp">
  <img alt="All that the app does, in moving tiles: six profiles that are six computers, one sentence that runs in six countries, an IP for each profile, a phone number and its code, a schedule, results in a file, cookies, extensions, a script that drives a profile, the check of a profile" src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/media/features.webp">
</picture>
</p>

[Devices](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/abs.md#devices) · [AI tasks](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#ai-automation) · [What it learns](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#what-it-learns) · [Schedule](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#start-by-a-schedule) · [SMS codes](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#codes-by-sms) · [Results](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#compare-the-results) · [Share a task](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#share-an-automation) · [An IP for each profile](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#one-proxy-for-many-profiles) · [New IP](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#new-ip) · [Check](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#check-a-profile) · [History](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#history-of-a-profile) · [Cookies](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#move-cookies) · [Extensions](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#extensions) · [No window](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#start-without-a-window) · [A new computer](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#move-to-another-computer) · [Scripts](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/library.md) · [API](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/api.md)

## Every profile is another computer

Sites recognise your computer without cookies: by its graphics card, screen, fonts and sound. Ten accounts in ten
Chrome profiles are one computer to them.

<p>
<img alt="A page with open source FingerprintJS gives Chrome and its incognito window one visitor number, and ten ABS profiles ten different ones" src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/media/ten.webp">
</p>

<sub>Measured with the open source FingerprintJS 5.3 on one Mac, 24 December 2026. The real numbers are hidden: they would
name our Mac to every site. The paid Fingerprint Pro also looks at the IP, see [Limits](#limits).</sub>

A day earlier 100 Windows profiles on the same Mac got 100 different numbers from FingerprintJS, ThumbmarkJS, fpscanner
and CreepJS.

The changes are in the C++ code of ABS, so a page finds no injected script. Time zone, language and place follow the
proxy.

| A page reads | It gets, with a Windows profile on a Mac |
|---|---|
| **Graphics card, cores, memory, screen** | One of over 19 000 PCs, none older than seven years: a card with a processor, memory, screen and version of Windows that PCs with this card have |
| **WebGL, WebGPU, canvas** | The limits and extensions that Chrome on Windows has with this card, shader source in HLSL, a picture of its own |
| **Fonts and voices** | The text widths of Calibri and Segoe UI, no Helvetica Neue, the voices of Windows in the language of the profile |
| **Sound and math functions** | The same last digits as on a PC, not those of a Mac |
| **IP, DNS, WebRTC** | The exit IP of the proxy |
| **Links to your other profiles** | No shared shader cache, a boot time of its own |
| **Traces of a script** | `navigator.webdriver` is false, native functions are the ones of Chrome |

- **On a Mac** a profile can be a Windows PC, a Linux PC or another Mac. **On Linux and in Docker** it is a Windows or a
  Linux PC. **On Windows 11** it is another PC close to yours: another card, cores and memory, your own screen and fonts.
- **New fingerprint** gives the profile another computer. **Change device** lets you pick the card, cores, memory and
  screen. **Bring it back** returns the old computer. **Alike** lists profiles that show the same one.
- **Without a window** a page sees the same screen as with one. A graphics card is not needed, but a site can measure
  that drawing is slower.

What each device answers: [docs/abs.md](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/abs.md#devices).

## Tests against detectors

Detectors are test pages that look for automation and faked devices, such as sannysoft, CreepJS and Fingerprint
Pro. Protections are the bot checks that sites put in front of their pages, such as Cloudflare, Akamai and AWS WAF.

| Passed | ABS as a Mac | ABS as Windows | ABS as Linux | Google Chrome | Camoufox | SeleniumBase | Playwright |
|---|:-:|:-:|:-:|:-:|:-:|:-:|:-:|
| Detectors, of&nbsp;14 | **14** | **14** | **14** | 14 | 10 | 8 | 1 |
| Protections, of&nbsp;5 | **5** | **5** | **5** | 5 | 5 | 5 | 3 |

<sub>December 2026, all on one Mac, no proxy. ABS 159.0.8154.113 without a window, with a device of each OS. The others
ran earlier in the month: Google Chrome as a profile of this app, the rest with their defaults. Camoufox is Camoucat
now. As a Linux PC ABS passed bot.incolumitas.com in four of five runs. On a Windows 11 PC with an RTX 4060 it got the same
verdicts as Google Chrome. Every verdict, and how to run the bench: [docs/benchmarks.md](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/benchmarks.md).</sub>

Google Chrome passes all 14 too: a detector looks at one browser at a time and does not compare your profiles.

## AI automation: one sentence runs them all

```text
Find a new iPhone 17 with 256 GB at {shop} and write down its price.
If the shop does not sell it, say so.
```

`{shop}` is a value, another one for each profile. Type it, paste a column from Excel or take it from a list. The AI can
also make up a value, such as a name. It looks at the page, moves the mouse and types like a person.

<p>
<img alt="One sentence sends the AI to phone shops of 15 countries. It writes down 20 prices of one iPhone, from 912 euros in Australia to 1614 in Turkey" src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/media/prices.webp">
</p>

<sub>A real run on 24 December 2026 from one home IP, without a proxy: 20 prices from shops of 15 countries in 8 minutes for
7 cents. Of 31 shops ABS opened 27, Google Chrome in this app 26, plain Playwright 5. The pages that refuse are drawn.</sub>

**Start**

- **Your AI, not ours.** OpenRouter, Venice, a model on your own computer with Ollama or LM Studio, or any provider with
  the chat API of OpenAI. The model has to see pictures. We tested with models of OpenRouter: a small one does a test
  task for about a tenth of a cent, a long task can cost a few cents.
- **In your profiles or in new ones.** A CSV makes up to 500 of them. Each gets a device, a name such as
  `prices {shop}`, and an IP of its own if your proxy has ports or sessions.
- **Try one first.** One run goes alone, then a button starts the rest: *Start the other 29: about $0.03, 4 min*.
- **Works while you sleep.** A task starts every 10 minutes or every morning at nine, on the days that you tick, with a
  random delay if you like. The app has to be open and the computer awake.

**Stay in charge**

- **It asks you** at a captcha, before a payment that the task does not name, and when a run costs more than you allow. A
  message tells you, and the runs that wait for you come first on the board.
- **Phone numbers and codes.** Write `{phone}` and `{code}` into the task. The app rents a number at 5sim with your key,
  types it, waits for the message and types the code. You pick the service, the country, the operator and the highest
  price. In several profiles it asks you before each number.
- **Passwords stay with you.** The AI gets the name of `{password}`, the browser types the value, and only on the site
  that your task names. The rest of the page goes to the AI provider that you chose. With a model on your own computer it
  goes to nobody.
- **Rules for all tasks**, such as *Never subscribe to newsletters*.

**Get the answer**

- **It checks itself.** A second look compares the last page with your task and says success, failed or unclear, with the
  reason. Each page that the AI looked at stays as a screenshot. On 24 December 2026 we ran 22 test tasks twice each, and
  all 44 runs ended right. Earlier runs of the same tasks got 40 and 43.
- **Results in a file.** Excel, CSV, JSON or lines, with the fields that you pick. *Repeat 3 unsuccessful* takes only the
  runs without success. Files that a site gives stay in the folder of the run.
- **Share it.** One button gives the task to a colleague with all that it has learned, without your keys and accounts.

### It learns

<p>
<img alt="The same task twice: 9 questions to the AI and 37.4 seconds in the first run, 4 questions and 25.6 seconds in the next one" src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/media/learns.webp">
</p>

<sub>One real run and its repeat on our test site. We did five such pairs on 24 December 2026. On average the first run took
9.4 questions to the AI and 35 seconds, the second 4 and 26.</sub>

The next run follows the last good one and asks the AI only where the page is new. What it learns about a site helps your
other tasks there, and you can read and correct it.

All of it: [docs/app.md](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#ai-automation).

## An IP for each profile

Paste proxies as `host:port:user:pass`, `socks5://user:pass@host:port` or in
[another format](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#proxy-formats). The app opens each proxy and shows its exit IP, country, city, time zone and
latency, and whether the IP belongs to a data center.

- **One address, many IPs.** Paste the address of a provider once: every profile gets a port or a session of its own and
  keeps its IP. This needs [a range of ports or a login with sessions](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#one-proxy-for-many-profiles). The app
  knows the logins of [36 providers](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#keep-one-ip). Sessions are experimental.
- **New IP** with one click, the cookies stay. A mobile proxy changes its IP with its link.
- **Your own IP stays hidden.** Host names are looked up at the proxy, WebRTC never shows your address, and a profile does
  not start behind a proxy that has never answered.
- **HTTP/3, as at home.** Through a SOCKS5 proxy that carries UDP, ABS opens sites over HTTP/3 like Chrome does. Behind
  other proxies they come over HTTP/2.
- **The IP is watched** while a profile is open, and the app says when it has changed. A switch stops the pages until you
  agree, it is off at first.

## Work with many profiles

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-profiles-dark.png">
  <img width="760" alt="The table of profiles with their tags, location and last start" src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-profiles-light.png">
</picture>
</p>

- **Every profile keeps** its cookies, logins, tabs and device, also the logins that Chrome drops at a restart.
- **The first tab** says whether a profile is ready to use: its place, IP, local time, device and saved cookies.
- **Check** opens a copy of a profile, reads what a page sees, and links each problem to the setting that repairs it.
- **History** says what changed for sites since the last start: country, device, browser. The app asks before an account
  opens from another country.
- **Cookies** go in and out as a file of Cookie-Editor, Playwright or cookies.txt, also for a closed profile.
- **Extensions** are a `.crx`, a `.zip` or a folder, for one profile or for all.
- **Without a window**: start one profile or all that you have selected.
- **Many at once**: tag, start, stop, reset, give a proxy. **Save memory** takes about a fifth less memory with several
  tabs of one site.
- **A new computer**: one file takes your tasks, proxies and settings along, with the passwords in plain text. The
  profiles with their logins stay on the old one.
- **Updates**: the app with one click, ABS by itself, in Docker pull the image again. Before each new version the app
  copies profiles, proxies, settings and tasks.

## Your scripts, the same profiles

A script opens a profile of the app by one address and closes it at the end:

```python
browser = await playwright.chromium.connect_over_cdp(
    'ws://127.0.0.1:8188/cdp/shop-2?start=true&stop=true', timeout=120_000,
)
page = await browser.contexts[0].new_page()
```

Puppeteer takes the same address: `puppeteer.connect({ browserWSEndpoint, defaultViewport: null })`. Both send commands
that a page can notice, such as `Runtime.enable`. The app filters them, and `evaluate()` then does not see the variables of
the page. `&raw=true` turns the filter off.

The Python library needs no app. Here each start is a new Windows PC, `profile='shop'` keeps one:

```python
from antidetect import AsyncAntidetect

async with AsyncAntidetect(
    os='windows', proxy='user:pass@host:port', headless=True, humanize=True,
) as context:
    page = await context.new_page()
    await page.goto('https://example.com')
```

With the app open, a script can give a task to the AI too, wait for the answer and go on in the same profile:

```python
from antidetect import AiTasks

async with AiTasks() as ai:
    run = await ai.run(
        profile='shop-1',
        prompt='Open https://shop.example and tell the price of {product}',
        values={'product': 'desk lamp'},
    )
    print(run.status, run.result)  # success {'price': '24.90 €'}
```

- **REST API** for any language: make, copy, check and reset profiles, take a new IP, move cookies, start AI tasks.
  `/cdp?os=windows` gives a new PC for one visit. For scripts on another computer start the app with `--token`.
- **Input like a person**: `humanize=True` plans mouse paths, clicks with a hold, the wheel and the keys.
- **Content scripts** that a page cannot see. **HTTP requests** with the cookies, the proxy and the TLS of the browser
  come with `pip install "antidetect[http]"`.
- **Command line**: `antidetect create`, `start`, `cookies export`, `proxies check` and more.
- **An AI agent writes your script?** Give it `http://127.0.0.1:8188/llms.txt`.

Recipes: [Python](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/library.md), [API](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/api.md), [examples](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/tree/main/examples).

## Limits

- The OS of your own computer is the safest choice. Without a proxy, a device of another OS shows in the TCP/IP of the
  connection. Behind one, sites see the TCP/IP of the proxy server.
- Bot protections judge the IP address too. ABS does not repair a bad proxy.
- On one IP Fingerprint Pro usually takes profiles with the same number of CPU cores for one visitor. New profiles take
  another number first, but macOS profiles on one Mac have only 1 to 4 of them, and a PC with an RTX 4060 has 5. For many
  profiles give each one an IP of its own.
- Sites can link macOS and Linux profiles that are open at the same moment: they show one correction of the clock.
- Google can tell ABS from Google Chrome: requests to Google lack five headers, such as `x-browser-validation`.
- AI automation is unsafe for payment cards: a number can be typed wrong or reach the AI. Leave cards out of tasks and
  pay by hand.
- The AI makes mistakes: in our tests it also wrote to a wrong seller. Look at the first runs before you start many.
- Many sites, Instagram among them, restrict automated use in their terms and can limit or close an account for it. What
  your tasks do there is your decision.
- The app and ABS have no signature. Windows 11 with Smart App Control on can refuse to start them.
- We tested ABS on Windows on one desktop PC with an NVIDIA card.
- On Windows all profiles show your real screen. On a Mac macOS profiles with a window do.
- Protected video needs the Widevine module of your own Google Chrome, and on Linux a Linux profile.
- A profile on Google Chrome or Chromium shows your real hardware.

## Docs

[ABS](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/abs.md) · [The app](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md) · [Python library](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/library.md) · [Local API](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/api.md) ·
[For AI agents](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/agents.md) · [Examples](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/tree/main/examples) · [Benchmarks](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/benchmarks.md) · [Changes](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/CHANGELOG.md)

Questions: [Telegram](https://t.me/maestroofautomation). Tests: `pip install -e ".[dev]"`, then `pytest -q && ruff check .`

## License

[MIT](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/LICENSE) for the code of this repository: the app and the library.

ABS is free for any use, commercial work too. Its patches are not published. Do not distribute copies of it yourself:
link to the [releases](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/releases) of this project. These
terms cover the changes of this project. Chromium and the libraries inside it keep their own licenses, listed at
`chrome://credits` in the browser.
