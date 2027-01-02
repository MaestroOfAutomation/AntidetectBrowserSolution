# Python library

No key, no account, no counter: `pip install antidetect` is all it takes, and nothing about your runs is sent to us.

`Antidetect` and `AsyncAntidetect` start a browser for a profile and return its
[patchright](https://github.com/Kaliiiiiiiiii-Vinyzu/patchright-python) context, so the Playwright
API works as is. Scripts in other languages, a browser server, Docker and the move from Camoufox:
[Use ABS in your code](code.md).

- [First steps](#first-steps)
- [Input like a person](#input-like-a-person)
- [Arguments](#arguments)
- [Profiles](#profiles)
- [Warm up profiles](#warm-up-profiles)
- [AI tasks](#ai-tasks)
- [Sticky sessions](#sticky-sessions)
- [Traces of Playwright](#traces-of-playwright)
- [Calls that run in the page](#calls-that-run-in-the-page)
- [Content scripts](#content-scripts)
- [Tabs and focus](#tabs-and-focus)
- [Dialogs](#dialogs)
- [Permission prompts and file dialogs](#permission-prompts-and-file-dialogs)
- [Files that a site gives](#files-that-a-site-gives)
- [Google Chrome and Chromium without a window](#google-chrome-and-chromium-without-a-window)
- [HTTP requests with the identity of the browser](#http-requests-with-the-identity-of-the-browser)

## First steps

```bash
pip install antidetect
antidetect fetch                # ABS ahead of time, else the first start downloads it
antidetect browsers --install   # Chromium, only where ABS has no build and without Google Chrome
```

The library needs Python 3.11 or newer. ABS runs on a Mac with Apple silicon, on Windows 11 and on Linux x64.

A saved profile on ABS behind a proxy, async. It keeps its cookies, logins and device, and the app
shows the same profile:

```python
import asyncio

from antidetect import AsyncAntidetect


async def main():
    async with AsyncAntidetect(profile='work', browser='abs', proxy='user:pass@1.2.3.4:8080') as context:
        page = await context.new_page()
        await page.goto('https://www.browserscan.net')


asyncio.run(main())
```

A Windows or Linux PC, a new one per start, or the same one again. Without `profile` everything is
gone on exit:

```python
with Antidetect(os=['windows', 'linux'], headless=True) as context: ...
with Antidetect(device='windows-rtx-3060', seed=1234) as context: ...

launch = Antidetect(os='windows')
with launch as context:
    print(launch.identity)   # seed, OS, graphics card, cores, memory, screen
```

The tabs of the last run, and one exit IP of a rotating proxy:

```python
with Antidetect(profile='shop', restore_tabs=True, sticky_session=True) as context: ...
```

Google Chrome, here on a Linux server with a virtual screen:

```python
with Antidetect(browser='chrome', proxy='socks5://user:pass@1.2.3.4:1080', headless='virtual') as context: ...
```

## Input like a person

```python
with Antidetect(profile='shop', humanize=True) as context:
    page = context.new_page()
    page.goto('https://example.com')
    page.click('#buy')         # the wheel scrolls it into view, a path, a pause, a press with a hold
    page.fill('#q', 'Hello!')  # a click into the field, then keys with Shift and pauses
```

`locator.drag_to()`, `page.drag_and_drop()`, `set_checked()` and the elements of `query_selector()` move
the mouse the same way. `select_option()` and `set_input_files()` stay those of Playwright.

A click takes 0.8 s on average, a word of ten letters about 2 s. Without `humanize` Playwright does both in
milliseconds: turn it on where a site watches the input, such as a login or a signup.

Every start moves, clicks and types in its own way, with the hand of the profile: some people are quick and press
short, others rest on a button, and a profile stays the same person from day to day. The hand comes from the seed of
the profile, so nothing has to be set. Your settings win over it:

| `humanize=` | Does |
|---|---|
| `{'seed': 7}` | Repeats a start exactly, for a test or to look for an error. Without `profile` give the device a `seed` too: another one has another window |
| `{'settings': {'typing': {'wpm': 70}, 'mouse': {'speed_factor': 1.2}}}` | Sets a habit, the others stay those of the profile |
| `{'settings': {'typing': {'pauses': {'rate': 0}}}}` | No stops while typing and none between two actions |
| `{'settings': {'variation': 0}}` | The average person for every profile |
| `{'scroll': False}` | The wheel stays that of Playwright. `mouse` and `keyboard` turn off the same way |

A click lands where one of Playwright does the same thing: on the same cell of a row and never on the cross of a tab.
A slider, a canvas, a frame and a video are pressed in the middle. `click(position=...)` and `mouse.click(x, y)` press
exactly there, and `delay` holds the button or the key that long. Two actions of one page at once, with
`asyncio.gather`, take turns.

[myuri](https://github.com/JWriter20/Myuri) plans the moves, clicks, wheel turns and keys with the
mouse paths that [cursory](https://github.com/Vinyzu/cursory) took from people, for the OS of the
device. ABS gives each event the shape of a real device: moves faster than the screen merge into one
per frame, a press has the pressure of a mouse, a wheel turn counts notches.

The wheel is the one of the OS that sites see. On Windows and Linux it turns by whole notches of 100 and 120 pixels:
`mouse.wheel(0, 250)` scrolls 300 there on Windows and 240 on Linux, and less than half a notch scrolls exactly that
much. `mouse.wheel(300, 0)` scrolls sideways without Shift, as a wheel that tilts.
`humanize={'settings': {'scroll': {'device': 'trackpad'}}}` scrolls by small steps, to the pixel.

The mouse stands on the pixels of the screen. At 125 % its `clientX` goes by 0.8, and `mouse.click(100, 200)` presses
inside the CSS pixel 100, 200: at 100.0 or 100.8. On a Mac the mouse stands on parts of a pixel.

The keys are those of the layout that the browser names to sites: a German profile types `z` with the key
`KeyY`, a French one `Ctrl+A` with `KeyQ`. A letter that the layout lacks comes from a second one, and on Windows
the page sees its Alt+Shift. Emoji and Chinese are inserted without keys.

Typing makes no typos. `humanize={'settings': {'typing': {'mistake_multiplier': 1}}}` adds them, each with a
Backspace after it. A field that takes only digits drops the wrong letter, and the Backspace deletes a digit then.

Chrome drops keys and clicks that come before a page shows its first text or picture. Keys, clicks
and wheel turns of the library wait for it, at most 3 seconds after the first byte of the page.
Without `humanize` type key by key too: `locator.press_sequentially(text, delay=80)`.

A script that connects to a profile of the running app gets the same input from `attach_humanize`. Take `patchright` for
it, which comes with the library: the input is tested with Patchright only.

```python
import asyncio
import json
from urllib.request import urlopen

from patchright.async_api import async_playwright

from antidetect.humanize import attach_humanize

APP = '127.0.0.1:8188'
PROFILE = 'shop-1'


def read(path=''):
    with urlopen(f'http://{APP}/api/profiles/{PROFILE}{path}') as answer:
        return json.load(answer)


async def main():
    profile = read()
    async with async_playwright() as playwright:
        browser = await playwright.chromium.connect_over_cdp(
            f'ws://{APP}/cdp/{PROFILE}?start=true&stop=true',
            timeout=120_000,
        )
        context = browser.contexts[0]
        attach_humanize(
            context,
            setting=True,
            os=profile['os'] or 'macos',  # without an os it shows the computer: name yours
            seed=profile['seed'],
            languages=read('/identity')['languages'],
            is_abs=profile['browser'] == 'abs',
        )
        page = await context.new_page()
        await page.goto('https://example.com')
        await page.click('a')
        await browser.close()


asyncio.run(main())
```

`setting` is what `humanize` takes above, `os` is `windows`, `macos` or `linux`.

<p align="center">
  <img width="640" alt="humanize on ABS: a test page draws the path of the mouse, a dot per event, the clicks with their hold, the wheel and the keys" src="screenshots/humanize-demo.gif">
</p>

## Arguments

`Antidetect(...)` and `AsyncAntidetect(...)` take the same ones.

| Argument | Meaning |
|---|---|
| `profile` | Name of a saved profile, created on first use. The arguments below update it. Without `profile` the profile is thrown away on exit |
| `proxy` | Any [proxy format](app.md#proxy-formats), a [link of a VPN server](app.md#links-of-your-own-vpn-server) after `antidetect tunnel install`, or the dict of Playwright and Camoufox: `{'server': ..., 'username': ..., 'password': ...}`. The exit IP sets the timezone, languages and geolocation |
| `sticky_session` | Experimental. `True`: keep one exit IP of a rotating proxy, see [Sticky sessions](#sticky-sessions). A string: the login of a provider that the app does not know, `'{user}-session-{session}'`. `False` turns it off for a saved profile |
| `new_ip` | `True`: another sticky session or port of the proxy at this start, so another exit IP. A warning says when the proxy has none |
| `headless` | `True`: no window. ABS shows the screen of its device, see [Headless](abs.md#headless), Google Chrome and Chromium look [almost as with a window](#google-chrome-and-chromium-without-a-window). `'virtual'`: a normal window on an Xvfb screen (Linux, `apt install xvfb`), also the default on Linux without a display |
| `browser` | `abs`, `chrome` or `chromium`. Default: ABS when `os`, `device`, `seed` or `fingerprint_config` is given. Else a new saved profile takes the browser picked in the Settings of the app. When none is picked, and for a start without `profile`, it is ABS if it is installed, else Google Chrome, or Chromium without it. When the computer has none of the three, the library downloads ABS. `browser='chrome'` takes Google Chrome in any case. A saved profile keeps its browser |
| `os` | ABS: `windows`, `macos` or `linux`, the OS of its device, or a list to draw one from on every start. Default: the OS of this computer |
| `device` | ABS: a model, such as `windows-rtx-3060` or `linux-rtx-3060-ryzen-5-5600`, or a list. It sets `os` too. On Windows take a PC with a card of the vendor of yours and not a newer one, see [Devices](abs.md#devices). `'host'`: the real hardware of this computer. Default: drawn from the seed, a saved profile on Windows keeps the PC that it got first |
| `seed` | ABS: the number that draws the device and the noise of canvas and WebGL, where the device has noise. Default: a new one per throwaway profile, kept by a saved profile |
| `timezone`, `language` | Instead of the values of the exit IP: `'Europe/Paris'`, `'fr-FR'` |
| `webrtc` | `proxy_only` (default): no UDP past the proxy. ABS sends WebRTC through a SOCKS5 proxy that carries UDP. Behind another proxy a page gets no IP, as in a network that blocks UDP, and in Chrome no candidates at all. `real`: as is. `disabled`: no candidates even without a proxy |
| `fingerprint_config` | ABS: keys of its identity file over the device and the proxy, `{'device_memory': 32}`. `None` drops a key |
| `start_urls` | Pages to open at the start, `example.com` works too. A saved profile keeps them for its next starts. With `restore_tabs` only when the profile has no saved tabs |
| `restore_tabs` | `True`: open the tabs that a saved profile had at its last stop and keep them at the exit, as the GUI does. Default: `False` |
| `window` | Window size, `(1440, 900)`. Default: a common size, picked once per profile |
| `cdp` | Also open a CDP port. Its address is in `.cdp_url` (async). It has no filter: pages see a plain Playwright or Puppeteer there. The relay of the app has one, see [CDP relay](api.md#cdp-relay) |
| `humanize` | `True`: human mouse paths, clicks, scrolling and typing, others at every start. A dict turns channels off, repeats the same ones with a `seed` or tunes myuri: `{'scroll': False, 'seed': 7, 'settings': {'typing': {'wpm': 70}, 'mouse': {'speed_factor': 1.2}}}` |
| `real_focus` | Real focus and visibility of tabs, see [Tabs and focus](#tabs-and-focus). Default: on without a window or with a virtual one, off with a CDP port or a window on your screen. A window on your screen must stay uncovered |
| `allow_own_ip` | `True`: start a saved profile also when it has lost its proxy and sites would see your own IP. Without it the start raises `LostProxyError`. **Settings → Behaviour → Never open a profile with my own IP** wins over it with `OwnIpForbiddenError`, for throwaway profiles too |
| `allow_older_browser` | `True`: open a saved profile also in a browser older than the one that has written its data. Chrome can delete its cookies and logins then, so without it the start raises `OlderBrowserError` |
| `extension_names` | Unpacked extensions that load: names from [`add_extension`](#profiles), such as `['sample-wallet']`. `[]`: none. Default: a saved profile keeps its choice or loads those of every profile and of its tags, a throwaway one loads none |
| `lean` | Save memory: tabs of one site share a process, and a new profile starts without the payment app of Google. About a fifth less memory with several tabs of a site, pages see no difference |
| `.identity` | After the start: the identity that ABS got, `{'seed': 1234, 'platform': 'windows', ...}` |
| `user_data_dir` | Keep the browser data of a throwaway profile in this folder |
| `abs_version` | Build of ABS, such as `'159.0.8154.113-5'`, downloaded when it is not here yet. Default: the one that is installed, else the one that [fits the package](code.md#get-abs-ahead-of-time) |
| `data_path` | Data folder of the profiles, by default the same as the app |

A saved profile keeps its cookies, logins and device between scripts, logins without an expiry
date too. Its tabs come back only with `restore_tabs=True`.

The library logs nothing until you ask: `from loguru import logger; logger.enable('antidetect')`.

## Profiles

`Antidetect(profile='shop')` makes a profile on its first use. `Profiles` does the rest without a
browser: it finds, changes, copies, resets and deletes the saved profiles, the same ones that the app
shows.

```python
from pathlib import Path

from antidetect.profiles import Profiles

profiles = Profiles()   # the data folder of the app, another one: Profiles(data_path='...')

# Make a profile. A second call changes only the fields that you give.
profiles.save('shop-1', os='windows', proxy='socks5://user:pass@203.0.113.10:1080', tags=['shop'])
profiles.save('shop-1', timezone='Europe/Paris', proxy=None)

# Find one, by name or id. None: there is no such profile.
profile = profiles.find('shop-1')

# Go through all of them.
for profile in profiles:
    if 'shop' in profile.tags:
        print(profile.name, profile.fingerprint_platform, profile.last_started_at)

# What sites saw change from start to start, newest first: country, device, browser.
for event in profiles.history('shop-1'):
    for change in event.changes:
        print(event.at, change.code, '- before:', change.before)

# Copy the settings: another device, no cookies.
profiles.clone('shop-1', 'shop-2')

# Another device, the cookies stay. Only for profiles on ABS.
profiles.renew_fingerprint('shop-2')

# A new visitor: no cookies, another exit IP, another device.
print(profiles.reset('shop-2', new_fingerprint=True).text)

# The cookies as storage_state of Playwright, the profile stays closed.
state = profiles.read_cookies('shop-1', site='shop.example')

# Add the cookies of a file, a text, a list or a storage_state: shop-1.json for the profile shop-1.
for path in Path('old-browser').glob('*.json'):
    saved = profiles.save_cookies(path.stem, path)
    print(path.stem, saved.saved, [(cookie.name, cookie.reason) for cookie in saved.skipped])

# Add the pages that another browser remembers. The profile has to be closed.
print(profiles.import_browsing_history('shop-1', 'places.sqlite').saved)

# Load an extension in one profile only: a folder, a .zip, a .crx or its link in the Chrome Web Store.
wallet = profiles.add_extension('wallet.crx')
profiles.save('shop-1', extension_names=[wallet.name])

# Deleted profiles wait in the trash for 30 days, forever=True deletes one at once.
profiles.delete('shop-2')
print([deleted.name for deleted in profiles.list_deleted()])
restored = profiles.restore('shop-2')
print(restored.profile.name, restored.changes)
```

- `save` takes the fields of the local API: `proxy`, `sticky_session`, `browser`, `os`, `device`, `seed`,
  `fingerprint_config`, `timezone`, `language`, `geolocation`, `webrtc`, `start_urls`, `window`,
  `lean`, `extensions`, `extension_names`, `tags` and `notes`. A name that it does not know is an error.
  Every field is described in [docs/api.md](api.md#profile-fields).
- `reset` takes another session or port of the proxy, `keep_exit=True` keeps the IP. Its answer says in
  `text` whether the next start has another IP.
- `read_cookies` and `save_cookies` know JSON of browser extensions, `storage_state` and `cookies.txt`.
  `replace=True` deletes the old cookies of the same sites first. More in
  [docs/api.md](api.md#move-cookies).
- `import_browsing_history` takes `History` of Chrome, Edge, Brave or Opera, `places.sqlite` of Firefox, and
  the export of Google Takeout or Safari. `chrome://history` lists the pages and the address bar suggests them,
  sites cannot read them. More in [docs/api.md](api.md#import-browsing-history).
- `add_extension` changes nothing when the app has the same files, a script can call it at each start. A link of
  the Chrome Web Store is downloaded over your own IP each time, its signature is checked. It
  puts a new version in place of the old one: the id and the data in the profiles stay, but the profiles
  that load it have to be closed. An extension without a `key` in its manifest is a version of the one
  with the same name, an older one replaces it too. With `every_profile=True` each profile without
  `extension_names` loads it. The app does not update an extension of a script by itself. `list_extensions` shows the name, the id and the permissions of each
  one. More in [docs/app.md](app.md#extensions).
- `history` has the starts of the app and of scripts, 200 events of the last 90 days. Its fields are
  in [docs/api.md](api.md#see-what-sites-saw).
- A profile that is open does not reset and is not deleted: close its browser first.
- The window of the running app shows within two seconds what a script has changed here.

Many profiles at once, three browsers at a time:

```python
async def visit(limit, name):
    async with limit, AsyncAntidetect(profile=name) as context:
        page = await context.new_page()
        await page.goto('https://example.com')
        return await page.title()


async def main():
    limit = asyncio.Semaphore(3)
    names = [profile.name for profile in Profiles() if 'shop' in profile.tags]
    print(await asyncio.gather(*(visit(limit, name) for name in names)))
```

## Warm up profiles

A new profile has no cookies and no history. A [warm-up](app.md#warm-up-a-profile) gives it both: its browser searches
Google, reads sites of its country and watches YouTube, then it closes. The app does not have to run:

```python
from antidetect.profiles import Profiles

for run in Profiles().warm_up('shop-1', 'shop-2', minutes=10, headless=True):
    print(run.profile_name, run.status.value, run.reason)
    for deed in run.deeds:
        print('-', deed.describe())   # - Read chefkoch.de
```

- The call ends with the last profile. Three work at once, `parallel` changes that. Ctrl+C closes their browsers.
- `videos=False` leaves YouTube out. `searches=['desk lamp']` and `sites=['shop.example']` are your own ones, each takes
  about a minute. 10 minutes load about 250 MB, 130 MB without videos.
- `headless=True` is for ABS, on Linux for Google Chrome and Chromium too. On macOS and Windows sites can
  [notice](#google-chrome-and-chromium-without-a-window) that those two have no window.
- A wrong name, an open profile or one that has lost the proxy that sites know it by is an error before the first
  browser starts. What goes wrong later, such as a proxy that does not answer, ends only its own warm-up: `status` is
  `failed`, and `reason` says why. `allow_new_exit=True` goes on without the proxy or from another country.

## AI tasks

`AiTasks` gives tasks in plain words to the [AI automation](app.md#ai-automation) of the app. The app has to run,
`antidetect gui --no-show` starts it without its window, and a person connects an AI there once.

```python
import asyncio

from antidetect import AiTasks


async def main():
    async with AiTasks() as ai:
        run = await ai.run(
            profile='shop-1',
            prompt='Open https://shop.example and tell the price of {product}',
            values={'product': 'desk lamp'},
        )
        print(run.status, run.result)  # success {'price': '24.90 €'}


asyncio.run(main())
```

One task in many profiles, each with its own value:

```python
runs = await ai.start(
    prompt='Log in at https://shop.example with {email} and {password}, write down the balance',
    values_by_profile={
        'shop-1': {'email': 'ann@mail.example', 'password': 'Kq7-violet'},
        'shop-2': {'email': 'bob@mail.example', 'password': 'Tz4-orange'},
    },
    parallel=3,
)
for run in await asyncio.gather(*[ai.wait(run) for run in runs]):
    print(run.profile, run.status, run.result.get('balance'), run.reason)
```

The AI gets a value that is called password, token or key only by its name. The app types it, on the site that the
prompt names.

| Call | Does |
|---|---|
| `run(profile, prompt, values)` | Starts a task in one profile and waits for its end |
| `start(prompt, profiles, values)` | Starts it in several, returns their runs at once |
| `wait(run)` | Waits until a run has ended or needs a person |
| `answer(run, text)` | Answers its question, then `wait` for it again |
| `go_on(run, 'Now open the last order')` | Gives an ended run its next words. `after_run='keep'` at the start leaves the browser open for them |
| `stop(run)`, `delete(run)` | Stops a run, moves it with its screenshots into the trash. `forever=True` deletes it at once |
| `list_steps(run)` | What the run has done, to see why it failed |
| `read_values(run)` | What it has typed, with the passwords that the app has made |
| `save_file(run, name, folder)` | Saves a file that it has downloaded, `run.files` has the names |
| `list_runs(task, status)`, `list_tasks()`, `list_ais()` | What the app has |
| `delete_task(task)` | Moves a task by its name or id with all its runs into the trash, `forever=True` as above |

- `run.status` is `success`, `failed`, `unclear` or `stopped` at the end, `asking` or `paused` when a person has to do
  something. `run.reason` says why.
- `on_question` of `run` and `wait` is an async function: it gets the run and returns the answer to `run.question.text`.
  Without it both return the run with the status `asking`. A question can be about money: let a person decide.
- `task='Check the balance'` in place of `prompt` starts a task of the window by its name or id, with its profiles,
  values, lists and phone numbers.
- `headless`, `ai`, `model`, `parallel` and `after_run` do what the fields of the window do.
- The same prompt is one task in the window. Put what changes into the values, and its next runs repeat the way of the
  last good one: faster, and for less money.
- A refusal is an `AiTaskError` with the text for a person, its `code` is one of the [API errors](api.md#errors).
- `AiTasks('http://192.168.1.20:8188', token='…')` reaches an app on another computer. Without `token` it takes
  `ANTIDETECT_TOKEN`.
- `asyncio.timeout(600)` around `wait` limits the time. The run goes on in the app: `stop` it if you do not need it.

## Sticky sessions

Experimental, the arguments can still change. Residential and mobile providers change the exit IP
with each request or after some minutes, unless the proxy login has a session id. With
`sticky_session=True` the app adds one in the format of the provider:

```python
Antidetect(profile='shop', proxy='http://user:pass@gate.provider.com:7000', sticky_session=True)
Antidetect(profile='shop', new_ip=True)   # a new session id, so another exit IP
```

- A saved profile keeps its session id, so the next start asks the provider for the same IP. A
  throwaway profile gets a new one per start.
- A proxy with a range of ports, `http://user:pass@203.0.113.7:10000-10099`, needs no
  `sticky_session`: a saved profile gets a port of its own and keeps it, throwaway profiles of one
  script take the ports in turn.
- `new_ip` does not open the rotation link of a mobile proxy: its IP is one for all profiles.
- How long an IP stays depends on the provider and on the home connection behind it.
- Known login formats: 2Captcha, 711Proxy, Bright Data, Byteful, Cliproxy, DataImpulse, Decodo,
  Evomi, FloppyData, Geonode, Infatica, IPFoxy, IPRoyal, Kookeey, MarsProxies, Massive, NaProxy,
  NetNut, Nimble, NodeMaven, Novada, Oxylabs, PacketStream, Plain Proxies, Proxidize, Proxy-Seller,
  ProxyEmpire, ProxyRack, ProxyScrape, ProxyWing, PYPROXY, Rayobyte, Shifter, SOAX, Thordata and
  Webshare. Most of them come from the documentation of the providers, not from tests with their
  accounts.
- Another provider: `sticky_session='{user}-session-{session}'`, or
  `'{user}:{password}_session-{session}'` with the id in the password. A saved profile gives this
  template to its saved proxy, so every profile of the proxy gets it.
- A login with a session id of your own stays as it is. A login the app cannot change stays as it is
  too, with a warning.

The same in the GUI, on the command line and over the local API:
[Keep one IP](app.md#keep-one-ip) and [docs/api.md](api.md#sticky-session-experimental).

## Traces of Playwright

The library runs patchright without the traces of Playwright that pages see, in every browser:

- `evaluate` and the other scripts of Playwright give the page no user activation.
- `wait_for_selector`, `locator.wait_for`, `locator.evaluate`, `element_handle`, `bounding_box` and
  actions inside iframes keep the helper script of Playwright in a world the page cannot see.
- `add_init_script` and `expose_function` leave the documents alone: the page keeps its
  `nextHopProtocol`, its iframes and WebSockets to local addresses work. ABS from 159.0.8154.59-5
  keeps them for a document of your own `route.fulfill` too.
- Tabs have real focus without a window, see [Tabs and focus](#tabs-and-focus).
- Pages see the theme, contrast and reduced motion of the system. `page.emulate_media` changes them.
- `context.service_workers` lists only the workers of extensions, and a screenshot keeps the text
  cursor unless you pass `caret='hide'`: a page could notice both.
- `grant_permissions` gives a site the permissions of its list. The command of Playwright takes all
  the other ones away, such as writing to the clipboard, which Chrome allows to every site.

## Calls that run in the page

A few calls run in the page world by design, because they must see the objects of the page. With
an identity of ABS their first call warns with `PageWorldWarning` and names the replacement:

| Instead of | Use |
|---|---|
| `page.wait_for_function(js)` | `antidetect.wait_for_function(page, js)`: polls in the isolated world, sees the DOM and not the JavaScript objects of the page |
| `page.eval_on_selector(selector, js)` | `page.locator(selector).first.evaluate(js)` |
| `add_init_script`, `expose_function`, `add_script_tag` | `antidetect.add_content_script`, below |

`evaluate(..., isolated_context=False)` runs in the page world too, for when the page's own
objects are needed.

## Content scripts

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

## Tabs and focus

Without a window or with a virtual one tabs have real focus: a tab in the background is hidden and one tab has focus, with
`blur` and `visibilitychange` as for a person. An action on a background tab brings it to the front
first, as a person switches tabs, and keeps it there until it ends. The tabs of one browser take
turns, so tabs driven at once all get done; an action that waits for its element keeps its turn
meanwhile. `wait_for_function` polls by time and waits in the background. A covered or minimized
window hides all its tabs, so with a window on your screen or a CDP port Playwright keeps every tab focused and
visible unless `real_focus=True`.

## Dialogs

`alert`, `confirm`, `prompt` and "Leave site?" that no `dialog` listener takes close by themselves
after 1–3 seconds, 4–6 with a CDP port: a page can measure how fast a dialog closes. A listener
answers at once, wait in it as a person does. In the window of a profile started from the app a dialog
stays open until you answer it.

## Permission prompts and file dialogs

Without a window ABS leaves a permission prompt open, as a window in which nobody clicks does: a page
that awaits `Notification.requestPermission()` waits on. The same goes for the location, camera,
clipboard, fonts, MIDI and screens. Answer before the click that asks:

```python
context.grant_permissions(['geolocation', 'notifications'], origin='https://example.com')
```

The location is the one of the exit IP. In a profile without a proxy the page gets the error
`POSITION_UNAVAILABLE`, as from a computer that cannot find its place. An ABS before 159.0.8154.113-2 gives no
answer there. `fingerprint_config={'geolocation': '52.52,13.40'}` gives a place by hand.

To refuse one:

```python
context.new_cdp_session(page).send('Browser.setPermission', {
    'origin': 'https://example.com',
    'permission': {'name': 'notifications'},
    'setting': 'denied',
})
```

Both answers last until the script ends. Chrome counts the pages that a script leaves with an open
prompt: after the fourth one it refuses the site for a week, as it does with a person.

A public page that loads something from `127.0.0.1` or a home network asks for `local-network-access`,
and its `load` event waits for the answer: `page.goto(url, wait_until='domcontentloaded')` goes on
without one. To refuse it, name both `loopback-network` and `local-network`.

A file dialog that no script answers closes by itself after 1.5–4 seconds, as if a person changed
their mind. `page.expect_file_chooser()` and `locator.set_input_files(path)` choose a file.

## Files that a site gives

`page.expect_download()` works as in Playwright: the file is a temporary one without its name and goes away with the
browser. Keep it with `save_as`:

```python
async with page.expect_download() as waiting:
    await page.get_by_text('Export').click()
download = await waiting.value
await download.save_as(Path.home() / 'Downloads' / download.suggested_filename)
```

In a profile that the app has opened files go into the downloads folder of the computer, as for a person.

## Google Chrome and Chromium without a window

With `headless=True` Google Chrome and Chromium from version 136 on show pages and servers the same
User-Agent and client hints as with a window, `Chrome` and not `HeadlessChrome`, also in workers, in
frames of other sites and in `context.browser.new_context()`. They have a monitor with a menu bar or a
taskbar, drawn from the seed of the profile, and a window that fits on it. A profile that runs once with a
window and once without shows two screens: use one way for one account.

What a site can still notice without a window:

- Everywhere Chrome refuses permission prompts at once.
- On Linux there is no WebGL, also on a computer with a graphics card, and the keyboard has one key more
  (`IntlYen`). After a page has called `print()`, new tabs have no focus until the first click, and in
  Google Chrome full screen fails, until the next start.
- On macOS and Windows some requests carry empty `Sec-CH-UA-Arch` and `Sec-CH-UA-Platform-Version` when the
  site asks for them: those that a page sends while it is left (`navigator.sendBeacon`, `fetch` with
  `keepalive`), the first one of a tab that a link with `target=_blank` opens, and those of a service worker
  that runs for more than 20 seconds. The library warns at the start there.
- On macOS and Windows a server gets the files of workers and prefetched pages with `User-Agent` before the
  `Sec-Fetch-*` headers. With a window it comes after them.
- On macOS and Windows the first script of a new tab often sees a window of 0×0 after `new_page()` and
  `goto()`. A tab that the page itself opens has its size.

On macOS and Windows the first start after an update of the browser takes about a second longer: the library
reads the hints of the new version and keeps them for all profiles. With a Chrome before 136 the User-Agent
says `HeadlessChrome` and the screen is 800×600. ABS has none of these traces.

## HTTP requests with the identity of the browser

After `pip install "antidetect[http]"`, `launch.http_identity().session()` gives a
[curl_cffi](https://github.com/lexiforest/curl_cffi) session with the TLS of Chrome, the User-Agent,
Client Hints and languages of the browser, its cookies and its proxy:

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

In a profile with `bound_keys` a site can bind the login to the browser, as it can in Chrome. The cookies of
such a login work outside the browser only for a few minutes: call `http_identity()` again for new ones, while
the browser is open.
