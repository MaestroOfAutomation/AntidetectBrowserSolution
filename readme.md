<p>
<picture>
  <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/brand/header-narrow-dark.svg">
  <source media="(max-width: 600px)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/brand/header-narrow-light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/brand/header-dark.svg">
  <img alt="AntidetectBrowserSolution" src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/brand/header-light.svg">
</picture>
</p>

### Free antidetect browser with AI automation

A separate PC for every account, and AI does the routine work in all of them. Unlimited profiles, no sign-up, no subscription,
no telemetry.

[![ABS](https://img.shields.io/github/v/release/MaestroOfAutomation/AntidetectBrowserSolution?filter=abs*&display_name=release&label=engine&style=flat-square&labelColor=566067&color=0f5c7a)](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/abs.md)
[![PyPI](https://img.shields.io/pypi/v/antidetect?label=pypi&style=flat-square&labelColor=566067&color=0f5c7a)](https://pypi.org/project/antidetect/)
[![App and library: MIT license](https://img.shields.io/badge/app%20and%20library-MIT-0f5c7a?style=flat-square&labelColor=566067)](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/LICENSE)

[Install](#install) · [Move in](#move-in-from-another-browser) · [Detectors](#tests-against-detectors) · [AI automation](#ai-automation) · [AI agents](#ai-agents-in-your-profiles) · [Logins](#logins-2fa-codes-and-passkeys) · [Proxies](#proxies) · [Scripts](#playwright-puppeteer-and-python) · [Everything](#everything-in-it) · [Limits](#limits) · [Telegram](https://t.me/maestroofautomation)

<p>
<picture>
  <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/media/top-narrow-dark.webp">
  <source media="(max-width: 600px)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/media/top-narrow-light.webp">
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/media/top-dark.webp">
  <img alt="The window of the app in motion. In four of 300 profiles the AI replies to new comments, each profile has its own city, IP and device. Watch opens the live screen of a profile. In one of them a person presses Take control, answers a customer and gives the browser back to the AI" src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/media/top-light.webp">
</picture>
</p>

<sub>A drawing of the window, not a recording. The profiles, their addresses and the conversations are made up.</sub>

**New in 7:** a calmer window that says more, the live screen of a profile where you take the mouse from the AI and give it
back, tables with columns of your width, and **Try again** for a run that went wrong. [All changes](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/CHANGELOG.md)

## What it does

<p>
<picture>
  <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/media/mosaic-narrow-dark.webp">
  <source media="(max-width: 600px)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/media/mosaic-narrow-light.webp">
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/media/mosaic-dark.webp">
  <img alt="Unlimited profiles for 0 dollars: no plans, no account, no telemetry. 14 of 14 detector sites and 5 of 5 bot protections passed, Cloudflare and Akamai among them. Works with your AI agent: Claude Code, Codex, Cursor. Move in from Dolphin{anty}, AdsPower, Octo, GoLogin, Multilogin, MoreLogin, Vision and Undetectable, a beta. Sticky IPs from one proxy login, 36 providers, VPN links work too. No leaks: time zone, language, DNS and WebRTC follow the proxy. Automatic warm-up: the profile googles things, reads sites and watches YouTube. Logins, 2FA and SMS codes, typed in any profile. Runs on macOS, Windows, Linux and Docker. Playwright, Puppeteer and Python. 13 languages" src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/media/mosaic-light.webp">
</picture>
</p>

## Install

macOS and Linux:

```bash
curl -LsSf https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/releases/latest/download/install.sh | sh
```

Windows, in PowerShell:

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/releases/latest/download/install.ps1 | iex"
```

Docker, then open http://127.0.0.1:8188:

```bash
docker run -d --name antidetect -p 127.0.0.1:8188:8188 --shm-size 2g -v antidetect-data:/data ghcr.io/maestroofautomation/antidetect-browser-solution
```

ABS, our own build of Chromium, runs on Macs with Apple silicon, on Windows 11 and on x64 Linux. Ubuntu needs
[one file](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/abs.md#install-on-linux) first. [Servers and other ways](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#install)

## Move in from another browser

Profiles come from Dolphin{anty}, AdsPower, Octo Browser, GoLogin, Multilogin, MoreLogin, Vision and Undetectable, with
their names, folders, tags, proxies and cookies. Excel, CSV and files with cookies work too. You see every profile before it
is made, and a second import adds only the new ones.

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-import-dark.png">
  <img alt="The window Import profiles: eight antidetect browsers to choose from, and a place for files" src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-import-light.png">
</picture>
</p>

<sub>Beta: made by the documentation of these browsers, not tried with real accounts yet. [How to import](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#import-profiles)</sub>

## A separate PC for every account

Sites recognize a computer by its graphics card, screen, fonts and sound. Cleared cookies and a new IP do not change that. ABS does.

<p>
<picture>
  <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/media/ten-narrow-dark.webp">
  <source media="(max-width: 600px)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/media/ten-narrow-light.webp">
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/media/ten-dark.webp">
  <img alt="Ten profiles in Chrome are one computer to a site: yours. Ten profiles in ABS are ten computers, each with its own graphics card and screen" src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/media/ten-light.webp">
</picture>
</p>

- **Real hardware:** over 19 000 Windows PCs, 700 Linux PCs and Macs. Pick one or let ABS draw it.
- **No injected scripts:** the change is in the C++ code of the browser, where a page cannot find it.
- **One story:** time zone, language and location match the IP of the proxy.

<sub>Measured with the open source FingerprintJS 5.3 on one Mac on 24 December 2026: ten profiles of ABS got ten visitor numbers, Google
Chrome and its incognito window got one. The computers in the picture are examples from the catalog of ABS, not the ten of this test.
[What a page reads](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/abs.md#what-a-windows-profile-answers)</sub>

## Tests against detectors

| Detector or protection | ABS | Google Chrome | Camoufox | SeleniumBase | Playwright |
|---|:-:|:-:|:-:|:-:|:-:|
| bot.sannysoft.com | ✅ | ✅ | ✅ | ✅ | ❌ |
| CreepJS | ✅ | ✅ | ⚠️ | ✅ | ❌ |
| rebrowser bot-detector | ✅ | ✅ | ✅ | ❌ | ❌ |
| BrowserScan | ✅ | ✅ | ✅ | ✅ | ❌ |
| BrowserScan fingerprint | ✅ | ✅ | ❌ | ✅ | ❌ |
| Pixelscan | ✅ | ✅ | ❌ | ✅ | ❌ |
| Pixelscan bot check | ✅ | ✅ | ✅ | ❌ | ❌ |
| deviceandbrowserinfo.com | ✅ | ✅ | ✅ | ❌ | ❌ |
| Fingerprint Pro | ✅ | ✅ | ✅ | ✅ | ❌ |
| iphey.com | ✅ | ✅ | ✅ | ❌ | ❌ |
| bot.incolumitas.com | ✅ | ✅ | ❌ | ✅ | ❌ |
| Brotector | ✅ | ✅ | ✅ | ❌ | ❌ |
| fingerprint-scan.com | ✅ | ✅ | ✅ | ❌ | ❌ |
| Selenium Detector | ✅ | ✅ | ✅ | ✅ | ✅ |
| **Detectors passed** | **14** | **14** | **10** | **8** | **1** |
| Cloudflare challenge | ✅ | ✅ | ✅ | ✅ | ❌ |
| Cloudflare Turnstile | ✅ | ✅ | ✅ | ✅ | ✅ |
| Akamai | ✅ | ✅ | ✅ | ✅ | ✅ |
| HUMAN | ✅ | ✅ | ✅ | ✅ | ✅ |
| AWS WAF | ✅ | ✅ | ✅ | ✅ | ❌ |
| **Protections passed** | **5** | **5** | **5** | **5** | **3** |
| **Another computer in each profile** | ✅ | ❌ | ✅ | ❌ | ❌ |

Google Chrome passes them too, but every profile shows sites your real computer.

<sub>December 2026, one Mac, no proxy. ABS got the same marks as a Mac, as a Windows PC and as a Linux PC. ⚠️ is a warning. Camoufox
is called Camoucat now. The reason for each ❌ and how to run the tests yourself: [docs/benchmarks.md](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/benchmarks.md)</sub>

## AI automation

Describe the job once. AI does it in every profile you pick and puts the results into one table.

```text
Find a new iPhone 17 with 256 GB at {shop} and write down its price.
```

<p>
<picture>
  <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/media/prices-narrow-dark.webp">
  <source media="(max-width: 600px)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/media/prices-narrow-light.webp">
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/media/prices-dark.webp">
  <img alt="Ask once: what does an iPhone cost? The AI brings prices from 15 countries, from 912 euros in Australia to 1,614 in Turkey. The whole run of 20 shops takes 8 minutes and costs 7 cents" src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/media/prices-light.webp">
</picture>
</p>

<sub>A real run on 24 December 2026, 8 minutes long: 20 shops, here the cheapest one of each country, in euro.</sub>

- **Your AI:** OpenRouter, Venice, any provider with the chat API of OpenAI, or a model on your own computer.
- **SMS verification:** the app rents a number at 5sim with your key and types the code.
- **Schedule:** every 10 minutes or every morning at nine, while the app is open.
- **Like a person:** each profile moves the mouse and types in its own way, and never the same way twice.
- **Cheaper repeats:** a second run makes about half the AI requests.
- **Watch it live:** press **Take control** and the mouse is yours, then give the browser back and the AI goes on.
- **You stay in control:** it asks at a captcha, before a payment that the task does not name, and when a run gets expensive.
- **A verdict for each run:** success, failed or unclear, with the reason.
- **Passwords stay out of the AI:** it gets only the name `{password}`.
- **Results** go to Excel, CSV or JSON. **Share** a task without your keys and accounts.

[More about AI automation](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#ai-automation)

## AI agents in your profiles

Press **AI agents**, then **Connect**. Claude Code, Codex, Cursor, OpenCode or Claude Desktop
opens your profiles, reads pages, clicks and types.

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-agents-dark.png">
  <img alt="Programs with an AI agent on this computer, each with the button Connect" src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-agents-light.png">
</picture>
</p>

- **You see who works where:** the name of the agent stands on the profile.
- **A captcha or a code?** The agent gives you the page and goes on after **Done, go on**.
- **Your files stay yours:** sites get files only out of folders that you have opened to the agent.
- **Disconnect** works at once.

[More about AI agents](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#use-with-your-ai-agent)

## Logins, 2FA codes and passkeys

Save a login once, and any profile signs in with it. Everything is encrypted on your computer.

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-logins-dark.png">
  <img alt="The page Logins: accounts of several profiles with their 2FA codes, each with the button Sign in" src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-logins-light.png">
</picture>
</p>

- **Sign in** types the login, the password and the 2FA code in any profile, and only on the site that they belong to.
- **Save a password in the browser**, and the login is on the page Logins at once, for this profile only.
- **One passkey** signs you in from every profile, a switch on the page Logins turns that on.
- **Move to another computer** with all logins, also from a Mac to Windows: one file under a password.
- **Trash:** a deleted profile, login, task or list waits 30 days.

[More about logins](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#logins)

## Proxies

Paste a proxy in any format. The app checks it and shows its country, IP and speed.

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-proxies-dark.png">
  <img alt="The page Proxies: location, address, speed and profiles of each proxy, one of them gives every profile an IP of its own" src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-proxies-light.png">
</picture>
</p>

- **Sticky IPs from one login:** paste the proxy once, and each profile gets its own port or session. Sessions are experimental.
- **36 providers** built in. HTTP, HTTPS and SOCKS5, with or without a password.
- **Your own VPN server is a proxy too:** paste a `vless://`, `vmess://`, `trojan://`, `ss://` or `hysteria2://` link, a WireGuard
  file or a subscription.
- **A new IP on demand:** one click, cookies stay.
- **Never your own IP:** one switch for the window, scripts and AI tasks.
- **No leaks:** DNS goes through the proxy, and WebRTC never shows your address.

[More about proxies](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#proxies)

## Profiles

Each profile keeps its own cookies, logins, tabs, proxy and device.

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-profiles-dark.png">
  <img alt="The table of profiles with their tags, location and last start" src="https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/docs/screenshots/gui-profiles-light.png">
</picture>
</p>

- **Automatic warm-up:** a cookie robot that needs no list of sites. The profile googles things, reads sites of its
  country and watches YouTube, and gets cookies and history.
- **Check** shows what sites see and links to the setting that fixes a problem.
- **History** names what changed for sites since the last start.
- **Cookies:** import and export as a file. **Browsing history:** import from another browser.
- **One library of extensions** for all profiles, also from the Chrome Web Store. They update by themselves.
- **One-time profile:** a clean browser that vanishes when you close it.
- **Hundreds of profiles at once:** paste a list of proxies, and each new profile takes the next one. Tags with their
  counts find them again.
- **Templates, shared bookmarks, a color for every profile, a wall of live screens** and **Ctrl+K** to find anything.
- **Headless** profiles show sites the same screen as profiles with a window.
- **13 languages:** English, Russian, Ukrainian, Chinese (simplified and traditional), Spanish, Portuguese, French, German,
  Vietnamese, Turkish, Japanese and Korean.

[More about profiles](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#profiles)

## Playwright, Puppeteer and Python

Connect to a profile of the app by its address. Playwright and Puppeteer take the same one:

```python
browser = await playwright.chromium.connect_over_cdp(
    'ws://127.0.0.1:8188/cdp/shop-2?start=true&stop=true', timeout=120_000,
)
page = await browser.contexts[0].new_page()
```

The Python library needs no app: `pip install antidetect`. The first start downloads ABS.

```python
from antidetect import AsyncAntidetect

async with AsyncAntidetect(
    os='windows', proxy='user:pass@host:port', headless=True,
    humanize=True,  # clicks and types like a person
) as context:
    page = await context.new_page()
    await page.goto('https://example.com')
```

Node.js, Go, C#? One container gives a new computer to every connection:

```bash
docker run -d --name browsers -p 127.0.0.1:9222:9222 -e ANTIDETECT_TOKEN=change-me \
  ghcr.io/maestroofautomation/antidetect-browser-solution:server
```

Scripts connect to `http://127.0.0.1:9222?os=windows&token=change-me`. [ABS in your code, also after Camoufox](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/code.md)

Does an AI agent write your scripts? Give it `http://127.0.0.1:8188/llms.txt`.

## Everything in it

| Profiles | AI automation | Proxies | Scripts |
|---|---|---|---|
| [Import](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#import-profiles) | [AI agents](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#use-with-your-ai-agent) | [Formats](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#proxy-formats) | [ABS in your code](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/code.md) |
| [Warm-up](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#warm-up-a-profile) | [Connect an AI](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#connect-an-ai) | [VPN links](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#links-of-your-own-vpn-server) | [Python library](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/library.md) |
| [Devices](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/abs.md#devices), [same devices](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#profiles-with-the-same-device) | [Write a task](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#write-a-task) | [One proxy, many profiles](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#one-proxy-for-many-profiles) | [Local API](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/api.md) |
| [Logins](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#logins), [passkeys](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#passkeys) | [Values from Excel](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#values-for-many-runs) | [Keep one IP](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#keep-one-ip) | [AI tasks from a script](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/library.md#ai-tasks) |
| [Cookies](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#move-cookies), [browsing history](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#import-browsing-history) | [Schedule](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#start-by-a-schedule) | [New IP](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#new-ip) | [Input like a person](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/library.md#input-like-a-person) |
| [Extensions](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#extensions) | [Watch and answer](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#watch-and-answer) | [Never your own IP](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#never-your-own-ip) | [HTTP requests](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/library.md#http-requests-with-the-identity-of-the-browser) |
| [Templates](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#templates), [bookmarks](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#shared-bookmarks) | [SMS codes](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#codes-by-sms) | [Start over](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#start-over-with-a-profile) | [Content scripts](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/library.md#content-scripts) |
| [One-time profile](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#one-time-profile) | [Results](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#compare-the-results) |  | [Without a window](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#start-without-a-window) |
| [Wall of screens](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#wall-of-running-profiles) | [What it learns](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#what-it-learns) |  | [Command line](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#command-line) |
| [Check](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#check-a-profile), [history](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#history-of-a-profile) | [Share a task](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#share-a-task) |  | [For AI agents](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/agents.md) |
| [Trash](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#deleted-profiles) |  |  | [Examples](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/tree/main/examples) |
| [A new computer](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/app.md#move-to-another-computer) |  |  |  |

## Limits

- **A bad proxy stays bad**, a warm-up does not change that. Protections judge the IP address too.
- **One IP can link your profiles.** Fingerprint Pro often takes them for one visitor, so give each its own IP.
- **Without a proxy take the OS of your own computer.** Another one shows in the connection.
- **On Windows** all profiles show your real screen, and we tested ABS on one PC with an NVIDIA card.
- **Google can tell ABS from Google Chrome** by five headers that Chrome sends only to Google.
- **Keep payment cards out of AI tasks**, and look at the first runs before you start many: the AI makes mistakes.
- **Passkeys of the app:** on ABS 159 sites can notice them, so they are off at first. The next ABS, 160, will have them on.
- **Passwords saved in the browser** go to the page Logins only from the next ABS, 160, not from ABS 159, Google Chrome or Chromium.
- **Many sites forbid automation**, Instagram among them, and can close an account for it. What you do there is your decision.
- **The app and ABS have no signature.** Windows 11 with Smart App Control can refuse to start them.

[All limits](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/abs.md#limits) · [Changes](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/CHANGELOG.md) · Questions: [Telegram](https://t.me/maestroofautomation)

## License

[MIT](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/LICENSE) for the code of this repository: the app and the library.

ABS is free for any use, commercial work too. Its patches are not published. Do not distribute copies of it yourself:
link to the [releases](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/releases) of this project. These
terms cover the changes of this project. Chromium and the libraries inside it keep their own licenses, listed at
`chrome://credits` in the browser.

<!-- mcp-name: io.github.MaestroOfAutomation/antidetect-browser-solution -->
